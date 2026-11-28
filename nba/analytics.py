"""Transparent descriptive stats and an explicitly unvalidated 3PM baseline."""
import math
from datetime import date, datetime
from zoneinfo import ZoneInfo
from nba.models import ORIGINAL_ID, market_probabilities, predict


def game_day(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if stamp.tzinfo:
            return stamp.astimezone(ZoneInfo('America/New_York')).date().isoformat()
        return stamp.date().isoformat()
    except (ValueError, TypeError):
        return None


def finite_number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def american_implied(odds):
    odds = finite_number(odds)
    if odds is None or abs(odds) < 100:
        raise ValueError('American odds must be at least +100 or at most -100.')
    return 100 / (odds + 100) if odds > 0 else -odds / (-odds + 100)


def poisson_market(mean, line):
    if not math.isfinite(mean) or mean < 0 or not math.isfinite(line) or line < 0:
        raise ValueError('Mean and line must be finite and nonnegative.')
    # P(X < line), P(X = line), P(X > line), including integer-line refunds.
    term = math.exp(-mean)
    probabilities = [term]
    for k in range(1, math.floor(line) + 1):
        term *= mean / k
        probabilities.append(term)
    integer_line = float(line).is_integer()
    push = probabilities[-1] if integer_line else 0.0
    under = sum(probabilities[:-1] if integer_line else probabilities)
    return {'overProbability': max(0, 1 - under - push),
            'underProbability': min(1, under), 'pushProbability': push}


def summarize(games, line):
    n = len(games)
    if not n:
        return {'games': 0, 'threes': None, 'attempts': None, 'minutes': None,
                'hitRate': None, 'over': 0, 'pushes': 0, 'under': 0}
    over = sum(g['fg3m'] > line for g in games)
    under = sum(g['fg3m'] < line for g in games)
    return {'games': n, 'threes': sum(g['fg3m'] for g in games) / n,
            'attempts': sum(g['fg3a'] for g in games) / n,
            'minutes': sum(g['minutes'] for g in games) / n,
            'hitRate': over / n, 'over': over, 'under': under, 'pushes': n - over - under}


def analyze(raw_games, line=2.5, odds=-110, minutes=None, opponent_id=None, before_date=None, model_id=ORIGINAL_ID):
    line = finite_number(line)
    if line is None or line < 0 or line > 30:
        raise ValueError('Three-point line must be between 0 and 30.')
    implied = american_implied(odds)
    if minutes is not None:
        minutes = finite_number(minutes)
        if minutes is None or not 0 < minutes <= 60:
            raise ValueError('Projected minutes must be greater than 0 and at most 60.')
    valid = []
    seen = set()
    excluded = 0
    for raw in raw_games:
        # UTC timestamps converted to the NBA calendar date in New York where possible.
        day = game_day(raw.get('date'))
        if before_date and (not day or day >= before_date):
            excluded += 1
            continue
        values = {k: finite_number(raw.get(k)) for k in ('minutes', 'fg3m', 'fg3a')}
        if any(v is None for v in values.values()) or values['minutes'] <= 0:
            continue
        if not 0 <= values['fg3m'] <= values['fg3a'] or values['fg3a'] > 60:
            continue
        identity = raw.get('id') or (day, raw.get('opponent'))
        if identity in seen:
            continue
        seen.add(identity)
        valid.append({**raw, **values})
    valid.sort(key=lambda g: str(g.get('date', '')), reverse=True)
    warnings = []
    if len(valid) < 20:
        warnings.append(f'Only {len(valid)} eligible appearances available; small samples are unstable.')
    if excluded:
        warnings.append(f'{excluded} game(s) on or after the selected date excluded from player calculations.')
    windows = {name: summarize(valid[:size] if size else valid, line)
               for name, size in [('last5', 5), ('last10', 10), ('last20', 20), ('season', None)]}
    splits = {
        'home': summarize([g for g in valid if g.get('home') is True], line),
        'away': summarize([g for g in valid if g.get('home') is False], line),
        'vsOpponent': summarize([g for g in valid if opponent_id and str(g.get('opponentId')) == str(opponent_id)], line),
    }
    direction = None
    streak = 0
    for g in valid:
        side = 'over' if g['fg3m'] > line else 'under' if g['fg3m'] < line else 'push'
        if direction is None:
            direction = side
        if side != direction:
            break
        streak += 1
    projection = None
    if len(valid) >= 5:
        prediction = predict(valid, model_id, minutes_override=minutes)
        probs = market_probabilities(prediction, line)
        profit = float(odds) / 100 if float(odds) > 0 else 100 / -float(odds)
        settled = 1 - probs['pushProbability']
        projection = {
            **prediction, **probs, 'impliedProbability': implied,
            'modelEdge': probs['overProbability'] / settled - implied if settled > 0 else None,
            'expectedValue': probs['overProbability'] * profit - probs['underProbability'],
            'method': prediction['method'] + ' The probability gap compares Over conditional on no push with the entered Over price; it is not a measured betting advantage.',
            'validated': False,
        }
        warnings.append('Experimental model: historical hit rates and model-price gaps do not establish a profitable edge. See Model lab for historical evaluation.')
    else:
        warnings.append('Projection withheld until at least five eligible appearances are available.')
    return {'sampleSize': len(valid), 'windows': windows, 'splits': splits,
            'streak': {'direction': direction, 'count': streak}, 'projection': projection,
            'warnings': warnings, 'eligibleGames': valid}
