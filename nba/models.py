"""Preregistered NBA 3PM baselines; no fitting or contextual multipliers.

predict(history, config, minutes_override=None) returns a prediction dictionary,
or None with fewer than five valid prior appearances. The caller must supply
only the target player's target-season appearances before the target ET date.
market_probabilities(prediction, line) supports Poisson and negative binomial
predictions and returns overProbability, underProbability, pushProbability.
"""
from dataclasses import asdict, dataclass
from datetime import datetime
import math
from zoneinfo import ZoneInfo


def finite_number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def game_day(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return (stamp.astimezone(ZoneInfo('America/New_York')).date() if stamp.tzinfo else stamp.date()).isoformat()
    except (ValueError, TypeError):
        return None


@dataclass(frozen=True)
class ModelConfig:
    id: str
    label: str
    mean_kind: str = 'opportunity'
    minutes_window: int = 5
    attempts_window: int = 20
    distribution: str = 'poisson'
    dispersion: float | None = None


ORIGINAL_ID = 'opportunity_m5_a20'
CANDIDATES = (
    ModelConfig(ORIGINAL_ID, 'Original opportunity Poisson'),
    ModelConfig('opportunity_m10_a20', '10-game minutes opportunity Poisson', minutes_window=10),
    ModelConfig('opportunity_m5_a10', '10-game attempt-rate opportunity Poisson', attempts_window=10),
    ModelConfig('recent20_mean', 'Last-20 made-threes mean Poisson', mean_kind='recent20'),
    ModelConfig('season_mean', 'Season made-threes mean Poisson', mean_kind='season'),
    ModelConfig('recent_season_blend', 'Equal recent-20 / season mean blend Poisson', mean_kind='blend'),
    ModelConfig('opportunity_nb4', 'Original mean, negative binomial shape 4', distribution='negative_binomial', dispersion=4),
    ModelConfig('opportunity_nb10', 'Original mean, negative binomial shape 10', distribution='negative_binomial', dispersion=10),
)
CONFIG_BY_ID = {config.id: config for config in CANDIDATES}


def resolve_config(config=ORIGINAL_ID):
    if isinstance(config, ModelConfig):
        if CONFIG_BY_ID.get(config.id) != config:
            raise ValueError('Configuration is not in the preregistered candidate grid.')
        return config
    if isinstance(config, dict):
        known = CONFIG_BY_ID.get(config.get('id'))
        if known is None or any(asdict(known).get(k) != v for k, v in config.items()):
            raise ValueError('Configuration differs from the preregistered candidate grid.')
        return known
    if config not in CONFIG_BY_ID:
        raise ValueError('Unknown preregistered model configuration.')
    return CONFIG_BY_ID[config]


def predict(history, config=ORIGINAL_ID, minutes_override=None):
    config = resolve_config(config)
    rows, seen = [], set()
    for raw in history:
        day = game_day(raw.get('date'))
        stats = {k: finite_number(raw.get(k)) for k in ('minutes', 'fg3m', 'fg3a')}
        if (day is None or any(v is None for v in stats.values()) or stats['minutes'] <= 0 or
                not 0 <= stats['fg3m'] <= stats['fg3a'] <= 60):
            continue
        identity = str(raw.get('gameId') or raw.get('id') or raw.get('date'))
        if identity in seen:
            continue
        seen.add(identity)
        rows.append({**raw, **stats, '_day': day})
    rows.sort(key=lambda r: (r['_day'], str(r.get('date'))), reverse=True)
    if len(rows) < 5:
        return None
    projected_minutes = sum(r['minutes'] for r in rows[:config.minutes_window]) / len(rows[:config.minutes_window])
    default_minutes = projected_minutes
    if minutes_override is not None:
        projected_minutes = finite_number(minutes_override)
        if projected_minutes is None or not 0 < projected_minutes <= 60:
            raise ValueError('Minutes override must be greater than 0 and at most 60.')
    volume = rows[:config.attempts_window]
    rate = sum(r['fg3a'] for r in volume) / sum(r['minutes'] for r in volume)
    shooting = (sum(r['fg3m'] for r in rows) + 36) / (sum(r['fg3a'] for r in rows) + 100)
    if config.mean_kind == 'opportunity':
        mean = projected_minutes * rate * shooting
        method = (f'Last-{config.minutes_window} mean minutes × last-{config.attempts_window} 3PA/min '
                  '× same-season 3P% shrunk toward 36% with 100 prior attempts.')
    else:
        recent = sum(r['fg3m'] for r in rows[:20]) / len(rows[:20])
        season = sum(r['fg3m'] for r in rows) / len(rows)
        mean = {'recent20': recent, 'season': season, 'blend': (recent + season) / 2}[config.mean_kind]
        if minutes_override is not None:
            mean *= projected_minutes / default_minutes
        method = config.label + '; a minutes override scales the mean relative to last-five minutes.'
    return {'modelId': config.id, 'label': config.label, 'expectedThrees': mean,
            'expectedMinutes': projected_minutes, 'minutesOverridden': minutes_override is not None,
            'attemptsPerMinute': rate if config.mean_kind == 'opportunity' else None,
            'shootingPct': shooting if config.mean_kind == 'opportunity' else None,
            'distribution': config.distribution, 'dispersion': config.dispersion,
            'historyAppearances': len(rows), 'featureThroughDate': rows[0]['_day'],
            'method': method + ' No injury, defender, opponent, or live-game adjustment.', 'validated': False}


def market_probabilities(prediction, line):
    mean = finite_number(prediction.get('expectedThrees'))
    line = finite_number(line)
    if mean is None or mean < 0 or line is None or not 0 <= line <= 100:
        raise ValueError('Invalid mean or market line.')
    distribution = prediction.get('distribution', 'poisson')
    shape = finite_number(prediction.get('dispersion'))
    if distribution == 'poisson':
        term = math.exp(-mean)
    elif distribution == 'negative_binomial' and shape is not None and shape > 0:
        term = (shape / (shape + mean)) ** shape
    else:
        raise ValueError('Invalid prediction distribution.')
    probabilities = [term]
    for k in range(1, math.floor(line) + 1):
        term *= mean / k if distribution == 'poisson' else ((k - 1 + shape) / k) * (mean / (shape + mean))
        probabilities.append(term)
    push = probabilities[-1] if line.is_integer() else 0.0
    under = sum(probabilities[:-1] if line.is_integer() else probabilities)
    return {'overProbability': max(0.0, min(1.0, 1 - under - push)),
            'underProbability': max(0.0, min(1.0, under)), 'pushProbability': push}


def count_log_probability(prediction, count):
    mean = prediction['expectedThrees']
    if count < 0 or int(count) != count:
        raise ValueError('Count must be a nonnegative integer.')
    if mean == 0:
        return 0.0 if count == 0 else -math.inf
    if prediction.get('distribution') == 'negative_binomial':
        shape = prediction['dispersion']
        return (math.lgamma(count + shape) - math.lgamma(shape) - math.lgamma(count + 1) +
                shape * math.log(shape / (shape + mean)) + count * math.log(mean / (shape + mean)))
    return -mean + count * math.log(mean) - math.lgamma(count + 1)
