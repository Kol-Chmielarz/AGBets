"""Prior-appearance features and a serializable ridge model for NBA minutes.

This module does not infer injuries from absence or turn DNP/missing rows into
zero-minute games. Historical features use only positive-minute appearances
strictly before the target's Eastern calendar day, in its September–August
season. Dates with an explicit season ID must also match that ending year.
The caller must pass one player's completed historical appearances; explicit
incomplete/preseason rows are rejected even if they contain recorded minutes.

``fit_minutes`` accepts rows ``{'features': {...}, 'targetMinutes': number}``
(also ``minutes`` or ``target`` as label aliases). Normalization, median
imputation and missingness indicators are fitted on those training rows only.
``predict_minutes`` returns a float clipped to [0, 48]; training labels retain
observed overtime minutes. This is an expected regulation-minutes convention,
not an overtime model or a calibrated prediction interval.
"""

from datetime import date, datetime, time
import math
from statistics import fmean, median, pstdev
from zoneinfo import ZoneInfo

import numpy as np


EASTERN = ZoneInfo('America/New_York')
WINDOWS = (1, 3, 5, 10, 20)
MODEL_SCHEMA_VERSION = 1

# These are inputs to a learned model, never hand-coded minutes adjustments.
# An explicit archived point-in-time snapshot and a pre-tipoff asOf are required.
INJURY_FEATURES = (
    'injury_player_out', 'injury_player_questionable', 'injury_player_probable',
    'injury_teammates_out', 'injury_teammates_questionable',
    'injury_teammate_prior_minutes_out',
)


def _number(value, *, allow_bool=False):
    if isinstance(value, bool) and not allow_bool:
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _instant(value):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, date):
        return datetime.combine(value, time.min, tzinfo=EASTERN)
    else:
        try:
            parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        except (ValueError, TypeError):
            return None
    # A date or naive timestamp is interpreted in the NBA's Eastern date zone.
    return parsed.replace(tzinfo=EASTERN) if parsed.tzinfo is None else parsed


def _day(value):
    stamp = _instant(value)
    return stamp.astimezone(EASTERN).date() if stamp is not None else None


def _season(day):
    return day.year + (day.month >= 9)


def _boolean(value):
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)) and value in (0, 1):
        return float(value)
    return None


def _completed(row):
    """No completion field means the caller's completed-appearance contract."""
    if row.get('didNotPlay') is True or row.get('completed') is False:
        return False
    if row.get('state') in ('pre', 'in'):
        return False
    status = row.get('status')
    if isinstance(status, dict):
        status = status.get('type', status)
        if isinstance(status, dict):
            if status.get('completed') is False or status.get('state') in ('pre', 'in'):
                return False
        elif isinstance(status, str) and status.lower() in ('scheduled', 'in progress', 'live'):
            return False
    elif isinstance(status, str) and status.lower() in ('scheduled', 'in progress', 'live'):
        return False
    return 'preseason' not in str(row.get('seasonType', '')).lower()


def _quantile(values, probability):
    ordered = sorted(values)
    index = (len(ordered) - 1) * probability
    lower = math.floor(index)
    upper = math.ceil(index)
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (index - lower)


def _trend(values):
    if len(values) < 2:
        return None
    chronological = values[::-1]
    middle = (len(values) - 1) / 2
    average = fmean(chronological)
    return sum((i - middle) * (v - average) for i, v in enumerate(chronological)) / sum(
        (i - middle) ** 2 for i in range(len(values)))


def _asof_context(context, target_day):
    if not isinstance(context, dict):
        return {}, None
    values = context.get('features', context)
    if not isinstance(values, dict):
        return {}, 'Context features are not a mapping.'
    through = context.get('featureThroughDate', values.get('featureThroughDate'))
    asof = context.get('asOfDate', values.get('asOfDate'))
    if through is not None and (_day(through) is None or _day(through) >= target_day):
        return {}, 'Context includes an invalid or non-prior featureThroughDate; all context withheld.'
    if asof is not None and (_day(asof) is None or _day(asof) > target_day):
        return {}, 'Context asOfDate is after the target date or invalid; all context withheld.'
    return values, None


def _injuries_asof(injuries, cutoff):
    """Only consume explicitly archived numeric features, never today's list."""
    if injuries is None:
        return {}, None
    if not isinstance(injuries, dict) or injuries.get('pointInTime') is not True:
        return {}, 'Injury input is not an explicitly archived point-in-time snapshot; injury features withheld.'
    observed = _instant(injuries.get('asOf'))
    if observed is None or observed >= cutoff:
        return {}, 'Injury snapshot asOf is missing or not strictly before the target cutoff; injury features withheld.'
    features = injuries.get('features')
    if not isinstance(features, dict):
        return {}, 'Archived injury snapshot has no numeric feature mapping; injury features withheld.'
    result = {}
    for key in INJURY_FEATURES:
        value = _number(features.get(key), allow_bool=True)
        if value is not None and value >= 0 and (not key.startswith('injury_player_') or value <= 1):
            result[key] = value
    return result, None


def minutes_features(history, target_date, target_team_id=None, context=None, injuries=None):
    """Return ``{features, availability, warnings}`` from strictly prior games.

    Window statistics use up to N observed appearances, never synthetic DNPs.
    EWM half-life is measured in appearances; ``minutes_below20_fraction_N``
    uses a disclosed fixed 20-minute threshold. Winsorized means clip the prior
    window at its own 10th/90th percentiles. Starts fractions divide by known
    starts only and include a separate known-coverage fraction.

    ``games_since_team_change`` counts observed consecutive appearances in the
    target's current stint only when an actual team transition is observable.
    It is unknown if the entire history is one team. ``same_team_run_length``
    still exposes the censored run, with censoring metadata in availability.
    A target team different from the latest known prior team has zero observed
    appearances in the target stint. Missing historical team IDs are not filled
    using the current roster.

    Context can be a flat camelCase map or ``{'features': map}``. Source-provided
    ``featureThroughDate`` must precede the target day. An injury feature map
    additionally requires ``pointInTime=True, asOf=<pre-tipoff>, features={...}``.
    For a date-only target, the injury cutoff is midnight Eastern, deliberately
    withholding same-day reports whose relationship to tipoff is unknown.
    """
    cutoff = _instant(target_date)
    if cutoff is None:
        raise ValueError('target_date must be a valid ISO date or datetime.')
    target_day = cutoff.astimezone(EASTERN).date()
    target_season = _season(target_day)
    counts = dict(excludedOnOrAfterTarget=0, excludedOtherSeason=0,
                  excludedIncomplete=0, excludedInvalid=0, duplicateRows=0)
    valid = []
    for raw in history or []:
        if not isinstance(raw, dict):
            counts['excludedInvalid'] += 1
            continue
        day = _day(raw.get('date', raw.get('gameDateET')))
        if day is None:
            counts['excludedInvalid'] += 1
            continue
        if day >= target_day:
            counts['excludedOnOrAfterTarget'] += 1
            continue
        reported_season = raw.get('season')
        if _season(day) != target_season or (reported_season is not None and str(reported_season) != str(target_season)):
            counts['excludedOtherSeason'] += 1
            continue
        if not _completed(raw):
            counts['excludedIncomplete'] += 1
            continue
        minutes = _number(raw.get('minutes'))
        if minutes is None or not 0 < minutes <= 100:
            counts['excludedInvalid'] += 1
            continue
        valid.append({**raw, '_day': day, '_minutes': minutes})
    player_ids = {str(row['playerId']) for row in valid if row.get('playerId') not in (None, '')}
    if len(player_ids) > 1:
        raise ValueError('Minutes history must contain only one player.')
    valid.sort(key=lambda row: (row['_day'], str(row.get('date', ''))), reverse=True)
    rows, seen = [], set()
    for row in valid:
        identity = str(row.get('gameId') or row.get('id') or row['_day'].isoformat())
        if identity in seen:
            counts['duplicateRows'] += 1
            continue
        seen.add(identity)
        rows.append(row)
    values = [r['_minutes'] for r in rows]
    features = {'history_appearances': float(len(rows))}
    for window in WINDOWS:
        sample = values[:window]
        for stat, operation in (('mean', fmean), ('median', median), ('std', pstdev), ('min', min), ('max', max)):
            features[f'minutes_{stat}_{window}'] = float(operation(sample)) if sample else None
        features[f'minutes_count_{window}'] = float(len(sample))
        known_starts = [_boolean(r.get('started')) for r in rows[:window]]
        known_starts = [value for value in known_starts if value is not None]
        features[f'starts_fraction_{window}'] = fmean(known_starts) if known_starts else None
        features[f'starts_known_fraction_{window}'] = len(known_starts) / len(sample) if sample else None
    features['minutes_last_1'] = values[0] if values else None
    for half_life in (3, 5):
        weights = [2 ** (-i / half_life) for i in range(len(values))]
        features[f'minutes_ewm_hl{half_life}'] = sum(v * w for v, w in zip(values, weights)) / sum(weights) if values else None
    for window in (5, 10, 20):
        sample = values[:window]
        features[f'minutes_trend_{window}'] = _trend(sample)
        features[f'minutes_below20_fraction_{window}'] = sum(v < 20 for v in sample) / len(sample) if sample else None
        if sample:
            low, high = _quantile(sample, .1), _quantile(sample, .9)
            features[f'minutes_winsorized_mean_{window}'] = fmean(min(high, max(low, v)) for v in sample)
        else:
            features[f'minutes_winsorized_mean_{window}'] = None
    features['minutes_delta_3_10'] = fmean(values[:3]) - fmean(values[:10]) if values else None
    features['minutes_below_role_fraction_10'] = sum(v < .75 * median(values[:20]) for v in values[:10]) / len(values[:10]) if values else None
    features['days_since_appearance'] = float((target_day - rows[0]['_day']).days) if rows else None

    ids = [str(r['teamId']) if r.get('teamId') not in (None, '') else None for r in rows]
    target_team = str(target_team_id) if target_team_id not in (None, '') else (ids[0] if ids else None)
    run, transition, censored = None, None, True
    if ids and ids[0] is not None and target_team is not None:
        run = 0
        for team_id in ids:
            if team_id is None:
                break
            if team_id != target_team:
                transition, censored = True, False
                break
            run += 1
        else:
            transition = False
    features['same_team_run_length'] = float(run) if run is not None else None
    features['games_since_team_change'] = float(run) if transition is True else None
    features['team_change_observed'] = float(transition) if transition is not None else None

    ctx, context_warning = _asof_context(context, target_day)
    context_mapping = {
        'home': ('home', 'isHome', 'targetHome'),
        'team_rest_days': ('teamRestDays', 'restDays'),
        'team_days_since_game': ('teamDaysSinceGame',),
        'team_back_to_back': ('teamBackToBack', 'backToBack'),
        'team_games_in_4_days': ('teamGamesIn4Days', 'gamesIn4Days'),
        'opponent_rest_days': ('opponentRestDays',),
        'opponent_back_to_back': ('opponentBackToBack',),
        'opponent_games_in_4_days': ('opponentGamesIn4Days',),
        'minutes_competitive_mean_5': ('playerLast5CompetitiveMinutes',),
        'minutes_per48_mean_5': ('playerLast5MinutesPer48',),
        'prior_game_overtime': ('playerPriorGameOvertime',),
    }
    boolean_keys = {'home', 'team_back_to_back', 'opponent_back_to_back', 'prior_game_overtime'}
    for key, aliases in context_mapping.items():
        raw = next((ctx[name] for name in aliases if name in ctx), None)
        features[key] = _boolean(raw) if key in boolean_keys else _number(raw)
    for window in (1, 5, 10):
        alias = 'playerLastStart' if window == 1 else f'playerLast{window}StartRate'
        value = _number(ctx.get(alias), allow_bool=True)
        if features[f'starts_fraction_{window}'] is None and value is not None and 0 <= value <= 1:
            features[f'starts_fraction_{window}'] = value
            # Coverage denominator remains unknown; do not pretend all starts are observed.
            features[f'starts_known_fraction_{window}'] = None
    injury_values, injury_warning = _injuries_asof(injuries, cutoff)
    features.update({key: injury_values.get(key) for key in INJURY_FEATURES})
    warnings = [warning for warning in (context_warning, injury_warning) if warning]
    if not rows:
        warnings.append('No eligible prior same-season appearances; minutes history is unknown, not zero.')
    availability = {
        **counts, 'historyAppearances': len(rows), 'targetDate': target_day.isoformat(),
        'targetSeason': target_season, 'featureThroughDate': rows[0]['_day'].isoformat() if rows else None,
        'knownStarts': sum(_boolean(r.get('started')) is not None for r in rows),
        'knownHistoricalTeamIds': sum(value is not None for value in ids),
        'teamChangeObserved': transition, 'sameTeamRunCensored': censored,
        'contextAvailable': bool(ctx), 'injuriesAsOfAccepted': bool(injury_values),
        'missingFeatures': [key for key, value in features.items() if value is None],
        'conditioning': 'Observed positive-minute appearances; gaps do not identify injury or DNP.',
    }
    return {'features': features, 'availability': availability, 'warnings': warnings}


def fit_minutes(train_rows, feature_names, alpha=10.0):
    """Fit ridge regression without consulting validation/test observations.

    Every named feature receives a separate missingness indicator. All-missing
    training columns use a computational sentinel 0 with indicator 1; they are
    explicitly reported in ``allMissingFeatures`` and never treated as measured
    zero. Intercept is unpenalized; numeric coefficients and missing-indicator
    coefficients share the L2 penalty. No holdout information tunes ``alpha``.
    """
    names = list(feature_names)
    if not names or any(not isinstance(name, str) or not name for name in names) or len(set(names)) != len(names):
        raise ValueError('feature_names must be nonempty, unique feature names.')
    penalty = _number(alpha)
    if penalty is None or penalty < 0:
        raise ValueError('alpha must be finite and nonnegative.')
    rows = list(train_rows)
    if not rows:
        raise ValueError('At least one training observation is required.')
    x, y = [], []
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or not isinstance(row.get('features'), dict):
            raise ValueError(f'Training row {index} requires a features mapping.')
        target = next((row[key] for key in ('targetMinutes', 'minutes', 'target') if key in row), None)
        target = _number(target)
        if target is None or not 0 <= target <= 100:
            raise ValueError(f'Training row {index} requires a finite minutes target between 0 and 100.')
        x.append([_number(row['features'].get(name), allow_bool=True) for name in names])
        y.append(target)
    raw = np.asarray([[np.nan if value is None else value for value in row] for row in x], dtype=float)
    missing = np.isnan(raw)
    with np.errstate(over='ignore', invalid='ignore'):
        imputation = np.array([float(np.median(raw[~missing[:, i], i])) if (~missing[:, i]).any() else 0.0
                               for i in range(len(names))])
    if not np.isfinite(imputation).all():
        raise ValueError('Training features exceed finite numerical preprocessing limits.')
    filled = np.where(missing, imputation, raw)
    with np.errstate(over='ignore', invalid='ignore'):
        means = filled.mean(axis=0)
        scales = filled.std(axis=0)
    if not np.isfinite(means).all() or not np.isfinite(scales).all():
        raise ValueError('Training features exceed finite numerical preprocessing limits.')
    scales = np.where(scales > 1e-12, scales, 1.0)
    design = np.concatenate(((filled - means) / scales, missing.astype(float)), axis=1)
    center = design.mean(axis=0)
    centered = design - center
    target = np.asarray(y, dtype=float)
    target_mean = float(target.mean())
    if penalty:
        gram = centered.T @ centered + penalty * np.eye(design.shape[1])
        coefficients = np.linalg.solve(gram, centered.T @ (target - target_mean))
    else:
        coefficients = np.linalg.lstsq(centered, target - target_mean, rcond=None)[0]
    intercept = target_mean - float(center @ coefficients)
    if not np.isfinite(coefficients).all() or not math.isfinite(intercept):
        raise ValueError('Minutes fitting produced nonfinite parameters.')
    size = len(names)
    return {
        'schemaVersion': MODEL_SCHEMA_VERSION, 'kind': 'ridge_minutes', 'featureNames': names,
        'imputationValues': dict(zip(names, imputation.tolist())),
        'featureMeans': dict(zip(names, means.tolist())),
        'featureScales': dict(zip(names, scales.tolist())),
        'coefficients': dict(zip(names, coefficients[:size].tolist())),
        'missingCoefficients': dict(zip(names, coefficients[size:].tolist())),
        'intercept': intercept, 'alpha': penalty, 'trainingRows': len(rows),
        'trainingMissingRates': {name: float(missing[:, i].mean()) for i, name in enumerate(names)},
        'allMissingFeatures': [name for i, name in enumerate(names) if missing[:, i].all()],
        'clip': [0.0, 48.0],
        'targetConvention': 'Expected minutes clipped to 0..48; observed overtime targets retained during fitting.',
        'preprocessing': 'Training-only median imputation and standardization; separate missing indicators; unpenalized intercept.',
    }


def predict_minutes(model, features):
    """Return a clipped expected-minutes float without changing fitted state."""
    if not isinstance(model, dict) or model.get('kind') != 'ridge_minutes' or model.get('schemaVersion') != MODEL_SCHEMA_VERSION:
        raise ValueError('Unsupported minutes model schema.')
    if not isinstance(features, dict):
        raise ValueError('features must be a mapping.')
    if isinstance(features.get('features'), dict):
        features = features['features']
    result = _number(model.get('intercept'))
    names = model.get('featureNames')
    if (result is None or not isinstance(names, list) or not names or
            any(not isinstance(name, str) or not name for name in names) or len(names) != len(set(names))):
        raise ValueError('Invalid fitted minutes model.')
    for name in names:
        try:
            parameters = {key: _number(model[key][name]) for key in (
                'imputationValues', 'featureMeans', 'featureScales', 'coefficients', 'missingCoefficients')}
        except (KeyError, TypeError):
            raise ValueError(f'Missing fitted parameters for {name}.') from None
        if any(value is None for value in parameters.values()) or parameters['featureScales'] <= 0:
            raise ValueError(f'Invalid fitted parameters for {name}.')
        value = _number(features.get(name), allow_bool=True)
        is_missing = value is None
        if is_missing:
            value = parameters['imputationValues']
        standardized = (value - parameters['featureMeans']) / parameters['featureScales']
        result += standardized * parameters['coefficients'] + float(is_missing) * parameters['missingCoefficients']
    if not math.isfinite(result):
        raise ValueError('Minutes prediction is not finite.')
    return max(0.0, min(48.0, float(result)))
