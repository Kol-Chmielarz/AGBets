"""Freeze pregame forecasts and grade observed appearances without wagering.

Only forecasts actually recorded before tipoff enter this prospective ledger.
Historical diagnostic thresholds are never presented as sportsbook prices.
"""
import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import hashlib
import math
import re
from pathlib import Path
import sqlite3
import time
from zoneinfo import ZoneInfo

from nba.history import regular_season_logs
from nba.models import ORIGINAL_ID, game_day, market_probabilities, predict, resolve_config
from nba.providers import ProviderService, WEB, instant
from nba.storage import Store, utcnow
from nba.data_quality import appearance_exclusion

ROOT = Path(__file__).resolve().parents[1]
LINES = (.5, 1.5, 2.5, 3.5, 4.5)
ET = ZoneInfo('America/New_York')
SHADOW_MODELS = ('contextual_reference', 'contextual_shadow')


def pair_snapshot(row):
    """Identity of the shared forecast snapshot, excluding model predictions."""
    required = ('modelVersion', 'experimentRunId', 'featuresFingerprint', 'features', 'observedAt')
    if any(row.get(key) is None for key in required):
        raise ValueError('Contextual pairs require a complete shared snapshot identity.')
    keys = required + ('gameId', 'playerId', 'gameStart', 'date', 'season', 'teamId', 'opponentId',
                       'coverage', 'playerStatus', 'sources', 'modelConfig')
    payload = {key: row.get(key) for key in keys}
    payload['thresholdLines'] = [p['line'] for p in row['thresholds']]
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), allow_nan=False)


def validate_receipt(row, received):
    observed, start = instant(row.get('observedAt')), instant(row.get('gameStart'))
    if observed is None or start is None or not observed <= received < start:
        raise ValueError('Prospective forecasts must be observed strictly before tipoff.')
    if game_day(row['gameStart']) != row['date']:
        raise ValueError('Forecast date does not match the scheduled game date.')
    if row['prediction'].get('featureThroughDate', row['date']) >= row['date']:
        raise ValueError('Features include the selected game date or a later date.')


def validate_outcome(forecast, actual, now):
    start = instant(forecast.get('gameStart'))
    if start is None or now <= start:
        raise ValueError('Cannot grade a forecast before its scheduled tipoff.')
    if actual is None:
        return
    if str(actual.get('id', actual.get('gameId'))) != str(forecast['gameId']):
        raise ValueError('Outcome game identity differs from its forecast.')
    if str(actual.get('playerId')) != str(forecast['playerId']):
        raise ValueError('Outcome player identity differs from its forecast.')
    actual_start = instant(actual.get('date'))
    if actual_start is None or actual_start >= now or game_day(actual['date']) != forecast['date']:
        raise ValueError('Outcome date differs from its forecast or is not past.')
    if actual.get('season') is not None and forecast.get('season') is not None and str(actual['season']) != str(forecast['season']):
        raise ValueError('Outcome season differs from its forecast.')
    for key in ('teamId', 'opponentId'):
        if forecast.get(key) is not None and str(actual.get(key)) != str(forecast[key]):
            raise ValueError('Outcome team identity differs from its forecast.')
    status = actual.get('status') or {}
    status_type = status.get('type', status) if isinstance(status, dict) else {}
    if not isinstance(status_type, dict):
        raise ValueError('Outcome completion status is malformed.')
    if (actual.get('didNotPlay') is True or actual.get('completed') is False or
            status_type.get('completed') is False or status_type.get('state') in ('pre', 'in') or
            actual.get('state') in ('pre', 'in') or
            (actual.get('result') not in ('W', 'L') and actual.get('completed') is not True)):
        raise ValueError('Outcome is not a confirmed completed appearance.')
    values = []
    for key in ('minutes', 'fg3m', 'fg3a'):
        value = actual.get(key)
        if isinstance(value, bool):
            raise ValueError('Invalid appearance statistics.')
        try:
            value = float(value)
        except (ValueError, TypeError):
            raise ValueError('Missing appearance statistics.') from None
        if not math.isfinite(value):
            raise ValueError('Nonfinite appearance statistics.')
        values.append(value)
    minutes, made, attempted = values
    if not (0 < minutes <= 100 and 0 <= made <= attempted <= 60 and made.is_integer() and attempted.is_integer()):
        raise ValueError('Only eligible positive-minute appearances can be graded.')
    source = actual.get('source') or {}
    fetched = instant(source.get('fetchedAt'))
    if fetched is None or not max(start, actual_start) < fetched <= now or source.get('stale') or source.get('error'):
        raise ValueError('Outcome needs a fresh source receipt after tipoff and no later than grading.')
    endpoint = re.search(r'/athletes/([^/]+)/gamelog', str(source.get('url', '')))
    if endpoint and endpoint[1] != str(forecast['playerId']):
        raise ValueError('Outcome source endpoint belongs to another player.')


class PaperLedger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._staged_pairs = {}
        db = self.connect()
        try:
            with db:
                db.executescript('''
                    PRAGMA journal_mode=WAL;
                    CREATE TABLE IF NOT EXISTS forecasts (
                        id INTEGER PRIMARY KEY, game_id TEXT, player_id TEXT, model_id TEXT,
                        game_date TEXT, game_start TEXT, observed_at TEXT, payload TEXT,
                        UNIQUE(game_id, player_id, model_id));
                    CREATE TABLE IF NOT EXISTS outcomes (
                        forecast_id INTEGER PRIMARY KEY, observed_at TEXT,
                        status TEXT, payload TEXT);
                ''')
        finally:
            db.close()

    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        return db

    def record(self, row):
        validate_receipt(row, datetime.now(timezone.utc))
        if row['modelId'] in SHADOW_MODELS:
            return self._record_pair_member(row)
        db = self.connect()
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                received = datetime.now(timezone.utc)
                validate_receipt(row, received)
                # Preserve forecasts written by the initial ledger version. Their
                # stored modelConfig already identifies the exact frozen model.
                legacy = db.execute('SELECT payload FROM forecasts WHERE game_id=? AND player_id=? AND model_id=?',
                                    (row['gameId'], row['playerId'], row['modelId'])).fetchone()
                if legacy and json.loads(legacy['payload']).get('modelConfig') == row.get('modelConfig'):
                    return False
                row = {**row, 'recordedAt': received.isoformat()}
                return bool(db.execute('INSERT OR IGNORE INTO forecasts(game_id,player_id,model_id,game_date,game_start,observed_at,payload) VALUES(?,?,?,?,?,?,?)',
                    (row['gameId'], row['playerId'], row['modelId'] + '@' + row.get('modelVersion', 'unversioned'), row['date'], row['gameStart'], row['observedAt'], json.dumps(row, allow_nan=False))).rowcount)
        finally:
            db.close()

    def _record_pair_member(self, row):
        signature = pair_snapshot(row)
        key = (row['modelVersion'], row['gameId'], row['playerId'])
        if row['modelId'] == 'contextual_reference':
            # Preserve the frozen caller's two record() calls, but do not write
            # either forecast until both predictions from one snapshot exist.
            self._staged_pairs[key] = json.loads(json.dumps(row, allow_nan=False))
            return 0
        control = self._staged_pairs.pop(key, None)
        if control is None or pair_snapshot(control) != signature:
            raise ValueError('Contextual pair predictions do not share the same staged snapshot.')
        db = self.connect()
        try:
            with db:
                db.execute('BEGIN IMMEDIATE')
                versions = [name + '@' + row['modelVersion'] for name in SHADOW_MODELS]
                existing = db.execute('SELECT payload FROM forecasts WHERE game_id=? AND player_id=? AND model_id IN (?,?)',
                                      (row['gameId'], row['playerId'], *versions)).fetchall()
                if existing:
                    prior = [json.loads(item['payload']) for item in existing]
                    if len(prior) != 2 or pair_snapshot(prior[0]) != pair_snapshot(prior[1]):
                        raise ValueError('Existing incomplete or mismatched contextual pair retained; cannot append a different snapshot.')
                    return 0
                received = datetime.now(timezone.utc)
                for member in (control, row):
                    validate_receipt(member, received)
                    payload = {**member, 'recordedAt': received.isoformat()}
                    db.execute('INSERT INTO forecasts(game_id,player_id,model_id,game_date,game_start,observed_at,payload) VALUES(?,?,?,?,?,?,?)',
                        (member['gameId'], member['playerId'], member['modelId']+'@'+member['modelVersion'],
                         member['date'], member['gameStart'], member['observedAt'], json.dumps(payload, allow_nan=False)))
                return 2
        finally:
            db.close()

    def pending(self, before):
        db = self.connect()
        try:
            return [(r['id'], json.loads(r['payload'])) for r in db.execute('''
                SELECT f.id, f.payload FROM forecasts f LEFT JOIN outcomes o ON f.id=o.forecast_id
                WHERE f.game_date < ? AND (o.status IS NULL OR o.status != 'graded') ORDER BY f.id''', (before,))]
        finally:
            db.close()

    def settle(self, forecast_id, actual):
        db = self.connect()
        try:
            with db:
                saved = db.execute('SELECT payload FROM forecasts WHERE id=?', (forecast_id,)).fetchone()
                if saved is None:
                    raise ValueError('Cannot grade an unknown forecast.')
                forecast = json.loads(saved['payload'])
                validate_outcome(forecast, actual, datetime.now(timezone.utc))
                existing = db.execute('SELECT status FROM outcomes WHERE forecast_id=?', (forecast_id,)).fetchone()
                if existing and existing['status'] == 'graded':
                    return False
                if actual is None:
                    status, payload = 'ungraded_missing_appearance', {'note': 'No eligible completed appearance observed; not treated as a zero or settled loss.'}
                else:
                    status, payload = 'graded', {**actual, 'minutes': float(actual['minutes']),
                        'fg3m': int(float(actual['fg3m'])), 'fg3a': int(float(actual['fg3a']))}
                db.execute('INSERT OR REPLACE INTO outcomes VALUES(?,?,?,?)',
                           (forecast_id, utcnow(), status, json.dumps(payload, allow_nan=False)))
                return actual is not None
        finally:
            db.close()

    def summary(self, model_id=None):
        db = self.connect()
        try:
            count = db.execute('SELECT COUNT(*) FROM forecasts').fetchone()[0]
            rows = db.execute('SELECT f.payload forecast,o.payload outcome FROM forecasts f JOIN outcomes o ON f.id=o.forecast_id WHERE o.status="graded"').fetchall()
            grouped, unique, shadow_pairs = {}, set(), {}
            for r in rows:
                forecast, outcome = json.loads(r['forecast']), json.loads(r['outcome'])
                version = forecast.get('modelVersion')
                if not version and forecast.get('modelConfig'):
                    version = hashlib.sha256(json.dumps(forecast['modelConfig'], sort_keys=True).encode()).hexdigest()[:16]
                key = forecast['modelId'] + '@' + (version or 'unversioned')
                bucket = grouped.setdefault(key, {'modelId': forecast['modelId'], 'errors': [], 'briers': []})
                bucket['errors'].append(abs(forecast['prediction']['expectedThrees'] - outcome['fg3m']))
                bucket['briers'].append(sum((p['overProbability'] - (outcome['fg3m'] > p['line'])) ** 2 for p in forecast['thresholds']) / len(forecast['thresholds']))
                unique.add((forecast['gameId'], forecast['playerId']))
                if forecast['modelId'] in ('contextual_reference', 'contextual_shadow'):
                    pair_key = (version, forecast['gameId'], forecast['playerId'])
                    try:
                        snapshot = pair_snapshot(forecast)
                    except (ValueError, KeyError, TypeError):
                        snapshot = None
                    shadow_pairs.setdefault(pair_key, {})[forecast['modelId']] = {
                        'brier': bucket['briers'][-1], 'mae': bucket['errors'][-1], 'date': forecast['date'],
                        'snapshot': snapshot, 'actual': outcome['fg3m']}
            metrics = {key: {'modelId': b['modelId'], 'appearances': len(b['errors']),
                              'mae': sum(b['errors']) / len(b['errors']), 'brier': sum(b['briers']) / len(b['briers'])}
                       for key, b in grouped.items()}
            selected = [m for m in metrics.values() if model_id is None or m['modelId'] == model_id]
            single = selected[0] if len(selected) == 1 else {}
            paired = {}; invalid_pairs = 0
            for (version, game_id, player_id), pair in shadow_pairs.items():
                if len(pair) != 2:
                    continue
                control, candidate = pair['contextual_reference'], pair['contextual_shadow']
                if control['snapshot'] is None or control['snapshot'] != candidate['snapshot'] or control['actual'] != candidate['actual']:
                    invalid_pairs += 1
                    continue
                paired.setdefault(version, []).append(pair)
            comparison = {}
            for version, pairs in paired.items():
                base_brier = sum(p['contextual_reference']['brier'] for p in pairs)/len(pairs)
                candidate_brier = sum(p['contextual_shadow']['brier'] for p in pairs)/len(pairs)
                dates = len({p['contextual_reference']['date'] for p in pairs})
                comparison[version] = {'appearances': len(pairs), 'dates': dates,
                    'baselineBrier': base_brier, 'candidateBrier': candidate_brier,
                    'relativeBrierImprovement': 1-candidate_brier/base_brier if base_brier else None,
                    'independent': True, 'deploymentAllowed': False,
                    'evaluationStatus': 'Minimum sample reached; dated paired uncertainty and quality review required.' if len(pairs)>=500 and dates>=20 else 'Collecting at least 500 paired appearances across at least 20 game dates before assessment.'}
            return {'forecasts': count, 'gradedForecasts': len(rows), 'gradedAppearances': len(unique), 'ungraded': count - len(rows),
                    'mae': single.get('mae'), 'brier': single.get('brier'), 'byModelVersion': metrics,
                    'pairedShadow': comparison,
                    'invalidShadowPairs': invalid_pairs,
                    'scope': 'Pregame forecasts saved before tipoff, conditional on an observed eligible appearance. Fixed diagnostic thresholds; no sportsbook ROI.'}
        finally:
            db.close()


def fresh_logs(cache, player_id, season):
    env = cache.get_json(f'{WEB}/athletes/{player_id}/gamelog?season={season}', ttl=300, source='ESPN prospective game log')
    if env.get('stale') or env.get('error'):
        raise RuntimeError('Stale or failed game-log source; forecast withheld.')
    return regular_season_logs(env['data'], season), {k: v for k, v in env.items() if k != 'data'}


def run_paper(dataset_path, ledger_path=None, cache=None, model_id=ORIGINAL_ID, collect=True):
    dataset = json.loads(Path(dataset_path).read_text())
    cohort = {str(p['id']): p for p in dataset['cohort']['players']}
    ledger = PaperLedger(ledger_path or ROOT / 'data/models/paper.sqlite3')
    cache = cache or Store(ROOT / 'data/history/cache.sqlite3')
    providers = ProviderService(cache)
    today = datetime.now(ET).date().isoformat()
    errors, memo, graded, saved, shadow_saved = [], {}, 0, 0, 0
    config = resolve_config(model_id)

    def logs(player_id, season):
        key = player_id, season
        if key not in memo:
            time.sleep(.25)
            memo[key] = fresh_logs(cache, player_id, season)
        return memo[key]

    for forecast_id, forecast in ledger.pending(today):
        try:
            rows, source = logs(forecast['playerId'], forecast['season'])
            actual = next((r for r in rows if str(r['id']) == forecast['gameId']), None)
            graded += ledger.settle(forecast_id, dict(actual, playerId=forecast['playerId'], season=forecast['season'], source=source) if actual else None)
        except (RuntimeError, ValueError) as exc:
            errors.append(f"Outcome {forecast['playerName']}: {exc}")

    if collect:
        slate = providers.games(today)
        if slate.get('warnings') and not slate['games']:
            errors.extend(slate['warnings'])
        if any(s.get('stale') or s.get('error') for s in slate.get('sources', [])):
            errors.append('Schedule is stale or unavailable; new prospective forecasts withheld.')
            return {**ledger.summary(model_id), 'newForecasts': 0, 'newlyGraded': graded, 'warnings': errors}
        for game in slate['games']:
            if game.get('state') != 'pre' or instant(game['date']) <= datetime.now(timezone.utc):
                continue
            if str(game.get('seasonType')) != '2' or appearance_exclusion({'id': game['id'], 'teamId': game['home']['id'], 'opponentId': game['away']['id']}):
                errors.append(f"Game {game['id']}: regular-season scope unconfirmed; forecast withheld.")
                continue
            for team in (game['away'], game['home']):
                roster = providers.roster(team['id'])
                if any(s.get('stale') or s.get('error') for s in roster.get('sources', [])):
                    errors.append(f"{team['name']}: roster unavailable; forecasts withheld.")
                    continue
                for player in roster['players']:
                    if player['id'] not in cohort:
                        continue
                    try:
                        season = int(game.get('season') or int(today[:4]) + (int(today[5:7]) >= 10))
                        rows, source = logs(player['id'], season)
                        history = [r for r in rows if game_day(r['date']) < today]
                        prediction = predict(history, config)
                        if prediction is None:
                            continue
                        row = {'gameId': game['id'], 'gameStart': game['date'], 'date': today,
                               'teamId': team['id'], 'opponentId': (game['away'] if str(team['id']) == str(game['home']['id']) else game['home'])['id'],
                               'season': season, 'playerId': player['id'], 'playerName': player['name'],
                               'modelId': config.id, 'modelConfig': asdict(config),
                               'modelVersion': hashlib.sha256(json.dumps(asdict(config), sort_keys=True).encode()).hexdigest()[:16],
                               'observedAt': utcnow(), 'prediction': prediction,
                               'thresholds': [{'line': line, **market_probabilities(prediction, line)} for line in LINES],
                               'sources': [source] + roster.get('sources', []) + slate.get('sources', []),
                               'limitations': 'Conditional on playing; no injury/lineup adjustment or actual sportsbook prices.'}
                        saved += ledger.record(row)
                        from nba.experimental import record_shadow
                        opponent = game['away'] if str(team['id']) == str(game['home']['id']) else game['home']
                        shadow = record_shadow(ledger, row, history, {'id': game['id'], 'date': game['date'],
                            'season': season, 'teamId': team['id'], 'opponentId': opponent['id'],
                            'home': str(team['id']) == str(game['home']['id']),
                            'playerId': player['id'], 'playerName': player['name']})
                        shadow_saved += shadow['saved']
                        errors.extend(f"Shadow {player['name']}: {w}" for w in shadow['warnings'])
                    except (RuntimeError, ValueError) as exc:
                        errors.append(f"Forecast {player['name']}: {exc}")
    return {**ledger.summary(model_id), 'newForecasts': saved + shadow_saved,
            'newShadowForecasts': shadow_saved, 'newlyGraded': graded, 'warnings': list(dict.fromkeys(errors))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', default=str(ROOT / 'data/history/nba_3pm.json'))
    parser.add_argument('--model', default=ORIGINAL_ID)
    parser.add_argument('--settle-only', action='store_true')
    args = parser.parse_args()
    print(json.dumps(run_paper(args.data, model_id=args.model, collect=not args.settle_only), indent=2))


if __name__ == '__main__':
    main()
