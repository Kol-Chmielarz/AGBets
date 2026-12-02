#!/usr/bin/env python3
"""Run with python3 server.py. Serves the research desk on loopback only."""
import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import mimetypes
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from nba.analytics import analyze, finite_number
from nba.odds import OddsService
from nba.storage import Store, utcnow
from nba.model_registry import active_model, model_status, read_json
from nba.data_quality import appearance_exclusion
from nba.live_injuries import refresh_official

ROOT = Path(__file__).resolve().parent
WEB = ROOT / 'web'
ET = ZoneInfo('America/New_York')
LOG_PATH = ROOT / 'data' / 'logs' / 'server.log'


def configure_logging(log_path=LOG_PATH):
    logger = logging.getLogger('courtside.server')
    if not logger.handlers:
        log_path = Path(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(log_path, maxBytes=5 * 1024 * 1024, backupCount=3)
        handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


logger = configure_logging()


def load_env():
    path = ROOT / '.env'
    if path.is_file():
        for raw in path.read_text().splitlines():
            line = raw.strip()
            if line and not line.startswith('#') and '=' in line:
                key, value = line.split('=', 1)
                if re.fullmatch(r'[A-Z_][A-Z0-9_]*', key.strip()):
                    os.environ.setdefault(key.strip(), value.strip().strip('\"\''))


def selected_date(value=None):
    return date.fromisoformat(value).isoformat() if value else datetime.now(ET).date().isoformat()


def identifier(value, field='id'):
    if not value or not re.fullmatch(r'\d{1,15}', str(value)):
        raise ValueError(f'{field} must be a numeric provider identifier.')
    return str(value)


def number(value, default, low, high, name):
    parsed = finite_number(default if value in (None, '') else value)
    if parsed is None or not low <= parsed <= high:
        raise ValueError(f'{name} must be between {low} and {high}.')
    return parsed


class App:
    def __init__(self, store):
        from nba.providers import ProviderService
        from nba.bets import UserBetLedger
        self.store = store
        self.providers = ProviderService(store)
        self.odds = OddsService(store)
        self.bets = UserBetLedger(store.path.with_name('user-bets.sqlite3'))

    def refresh_picks(self):
        from nba.bets import refresh_bets
        return refresh_bets(root=ROOT, store=self.store, ledger=self.bets)

    def research(self, q):
        player = identifier(q.get('player'), 'player')
        game_id = identifier(q.get('game'), 'game')
        team = identifier(q.get('team'), 'team')
        opponent = identifier(q.get('opponent'), 'opponent')
        day = selected_date(q.get('date'))
        day_obj = date.fromisoformat(day)
        season = int(number(q.get('season'), day_obj.year + (day_obj.month >= 10), 2000, 2100, 'Season'))
        line = number(q.get('line'), 2.5, 0, 30, 'Three-point line')
        side = str(q.get('side') or 'over').lower()
        if side not in {'over', 'under'}:
            raise ValueError('Side must be over or under.')
        odds = number(q.get('odds'), -110, -100000, 100000, 'Side odds')
        raw_opp = q.get('oppositeOdds')
        opposite_odds = None if raw_opp in (None, '') else number(raw_opp, None, -100000, 100000, 'Opposite odds')
        minutes = None if q.get('minutes') in (None, '') else number(q['minutes'], None, .1, 60, 'Minutes')
        # Selected event identity is verified before joining player and opponent context.
        slate = self.providers.games(day)
        game = next((g for g in slate['games'] if str(g['id']) == game_id), None)
        if not game or {str(game['home']['id']), str(game['away']['id'])} != {team, opponent} or team == opponent:
            raise ValueError('The selected game and teams do not match this date. Refresh the game list.')
        roster = self.providers.roster(team)
        if not any(str(p['id']) == player for p in roster['players']):
            raise ValueError('Player is not on the selected team roster. Refresh the player list.')
        with ThreadPoolExecutor(max_workers=4) as pool:
            logs_future = pool.submit(self.providers.player_logs, player, season)
            context_future = pool.submit(self.providers.context, game_id, team, opponent, day)
            opponent_roster_future = pool.submit(self.providers.roster, opponent)
            official_future = pool.submit(refresh_official) if day == datetime.now(ET).date().isoformat() and game.get('state') == 'pre' else None
            logs = logs_future.result()
            opponent_roster = opponent_roster_future.result()
            try:
                context = context_future.result()
            except (RuntimeError, ValueError, KeyError) as exc:
                context = {'injuries': [], 'news': [], 'rest': {}, 'opponent': {}, 'defenders': [],
                           'sources': [], 'warnings': [f'Matchup context unavailable: {exc}']}
            official_refresh = official_future.result() if official_future else None
        model_games = [g for g in logs['games'] if g.get('seasonType') == f'{season - 1}-{str(season)[-2:]} Regular Season']
        active = active_model()
        analysis = analyze(model_games, line, odds, minutes, opponent, before_date=day, model_id=active['id'],
                           side=side, opposite_odds=opposite_odds)
        if analysis.get('projection'):
            analysis['projection']['evidenceStatus'] = active['status']
        if str(game.get('seasonType')) != '2' or appearance_exclusion({'id': game_id, 'teamId': team, 'opponentId': opponent}):
            analysis['projection'] = None
            analysis['warnings'].append('Model projection withheld: this event is outside the confirmed regular-season scope evaluated by Model lab.')
        eligible = analysis.pop('eligibleGames')
        sources = logs.get('sources', []) + context.get('sources', []) + slate.get('sources', [])
        warnings = logs.get('warnings', []) + context.get('warnings', []) + analysis['warnings']
        if official_refresh:
            warnings += official_refresh.get('warnings', [])
        if any(s.get('stale') for s in sources):
            warnings.append('At least one data source failed to refresh. Cached results are explicitly marked stale.')
        today = datetime.now(ET).date().isoformat()
        if day < today:
            warnings.append('Historical matchup: injury, news, and roster context is current, not what was known before this game. This is not a historical backtest.')
        if game.get('state') != 'pre':
            warnings.append('This game has started or finished. The projection is a pregame baseline and does not model remaining live-game outcomes.')
        result = {'player': logs['player'], 'game': game, 'games': eligible, 'analysis': analysis,
                  'context': context, 'sources': sources, 'warnings': list(dict.fromkeys(warnings)),
                  'retrievedAt': utcnow(), 'date': day, 'season': season,
                  'inputs': {'line': line, 'side': side, 'odds': odds, 'oppositeOdds': opposite_odds, 'minutes': minutes},
                  'historicalBacktest': False}
        result['officialReportRefresh'] = official_refresh
        from nba.rotation import rotation_context
        rotation = rotation_context(
            {'id': game_id, 'date': game['date'], 'season': season, 'playerId': player,
             'playerName': logs['player'].get('name'), 'teamId': team, 'opponentId': opponent}, root=ROOT,
            roster_ids={team: {str(p['id']) for p in roster['players']},
                        opponent: {str(p['id']) for p in opponent_roster['players']}})
        for side, current_roster in (('team', roster), ('opponent', opponent_roster)):
            names = {str(p['id']): p.get('name') for p in current_roster['players']}
            for row in rotation.get(side, {}).get('roles', []):
                if names.get(row['id']):
                    row['name'] = names[row['id']]
        rotation['sources'] += roster.get('sources', []) + opponent_roster.get('sources', [])
        rotation['warnings'] += roster.get('warnings', []) + opponent_roster.get('warnings', [])
        if any(s.get('stale') for s in rotation['sources']):
            rotation['warnings'].append('Rotation context includes a stale source; check roster and archive timestamps.')
        result['rotationContext'] = rotation
        result['sources'] += rotation['sources']
        result['warnings'] = list(dict.fromkeys(result['warnings'] + rotation['warnings']))
        if game.get('state') == 'pre' and str(game.get('seasonType')) == '2':
            from nba.experimental import research_context
            candidate = research_context(model_games, {'id': game_id, 'date': game['date'], 'season': season,
                        'playerId': player, 'playerName': logs['player'].get('name'), 'teamId': team,
                        'opponentId': opponent, 'home': str(game['home']['id']) == team}, line, minutes)
            candidate['injuryInputs'] = {key.removeprefix('I.'): value for key, value in
                                        candidate.get('_features', {}).items() if key.startswith('I.')}
            result['contextualModel'] = {key: value for key, value in candidate.items() if not key.startswith('_')}
            if candidate.get('playerStatus') == 'Out':
                result['analysis']['projection'] = None
                result['warnings'].append('The selected official NBA report lists this player Out; the active projection is withheld. Historical game statistics remain available.')
        else:
            result['contextualModel'] = {'available': False, 'warnings': ['Experimental comparisons require a pregame regular-season matchup.']}
        self.store.record_research(result)
        return result

    def get(self, path, q):
        if path == '/api/health':
            return {'ok': True, 'version': '0.1.0'}
        if path == '/api/model-status':
            return model_status()
        if path == '/api/model-report':
            report = read_json(ROOT / 'data/backtests/latest.json')
            if report is None:
                raise FileNotFoundError('No completed historical model evaluation yet.')
            return report
        if path == '/api/status':
            configured = bool(os.getenv('ODDS_API_KEY', '').strip())
            return {'updatedAt': utcnow(), 'timezone': 'America/New_York', 'counts': self.store.counts(),
                    'providers': [
                        {'name': 'ESPN public data', 'status': 'available', 'detail': 'No key required. Unofficial endpoints; per-response timestamps and failure warnings are shown.'},
                        {'name': 'Kalshi public markets', 'status': 'available',
                         'detail': 'Free game-winner contract snapshots, loaded on request. Fees and executable depth are not modeled.'},
                        {'name': 'The Odds API', 'status': 'configured' if configured else 'not_configured',
                         'detail': 'Hard Rock FL, DraftKings, Bovada and listed exchanges. Loaded only on request.' if configured else 'Optional ODDS_API_KEY needed for sportsbook quotes.'},
                        {'name': 'Defender tracking / confirmed lineups', 'status': 'not_connected',
                         'detail': 'Current opponent roster candidates only. No confirmed defensive assignments.'}]}
        if path == '/api/games':
            return self.providers.games(selected_date(q.get('date')))
        if path == '/api/roster':
            return self.providers.roster(identifier(q.get('team'), 'team'))
        if path == '/api/matchup':
            result = self.providers.matchup(identifier(q.get('game'), 'game'), selected_date(q.get('date')))
            if selected_date(q.get('date')) == datetime.now(ET).date().isoformat() and result['game'].get('state') == 'pre':
                result['officialReportRefresh'] = refresh_official()
                result['warnings'] += result['officialReportRefresh'].get('warnings', [])
            from nba.game_research import game_projection
            result['gameProjection'] = game_projection(result['game'])
            return result
        if path == '/api/research':
            return self.research(q)
        if path == '/api/odds':
            game_id = identifier(q.get('game'), 'game')
            slate = self.providers.games(selected_date(q.get('date')))
            game = next((g for g in slate['games'] if str(g['id']) == game_id), None)
            if not game:
                raise ValueError('Game not found for selected date.')
            return self.odds.for_game(game)
        if path == '/api/free-props':
            from nba.free_props import fetch_free_props
            return fetch_free_props(self.store, identifier(q.get('game'), 'game'))
        if path == '/api/prediction':
            from nba.prediction import PredictionService
            game_id = identifier(q.get('game'), 'game')
            slate = self.providers.games(selected_date(q.get('date')))
            game = next((g for g in slate['games'] if str(g['id']) == game_id), None)
            if not game:
                raise ValueError('Game not found for selected date.')
            return PredictionService(self.store).for_game(game)
        if path == '/api/watchlist':
            return {'items': self.store.watchlist()}
        if path == '/api/bets':
            return {'bets': self.bets.list(), 'summary': self.bets.summary()}
        raise FileNotFoundError('API route not found')


def validate_watch(payload):
    clean = {key: identifier(payload.get(key), key) for key in ('playerId', 'gameId', 'teamId', 'opponentId')}
    clean['playerName'] = str(payload.get('playerName') or 'Player')[:150]
    clean['date'] = selected_date(payload.get('date'))
    clean['line'] = number(payload.get('line'), 2.5, 0, 30, 'Line')
    side = str(payload.get('side') or 'over').lower()
    if side not in {'over', 'under'}:
        raise ValueError('Side must be over or under.')
    clean['side'] = side
    clean['odds'] = number(payload.get('odds'), -110, -100000, 100000, 'Odds')
    if abs(clean['odds']) < 100:
        raise ValueError('American odds must be at least +100 or at most -100.')
    clean['minutes'] = None if payload.get('minutes') in (None, '') else number(payload['minutes'], None, .1, 60, 'Minutes')
    return clean


class Handler(BaseHTTPRequestHandler):
    app = None
    server_version = 'CourtSide/0.1'

    def log_message(self, fmt, *args):
        # Do not log query strings, keys, or watchlist contents.
        print(f'{self.log_date_time_string()} {self.command} {urlparse(self.path).path}', flush=True)

    def respond(self, status, body, content_type='application/json; charset=utf-8'):
        raw = json.dumps(body, allow_nan=False).encode() if isinstance(body, (dict, list)) else body
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.end_headers()
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def route(self):
        parsed = urlparse(self.path)
        q = {k: v[-1] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
        host = self.headers.get('Host', '').split(':')[0]
        if host not in {'localhost', '127.0.0.1'}:
            return self.respond(403, {'error': 'Local access only.'})
        try:
            if self.command == 'GET':
                if parsed.path.startswith('/api/'):
                    return self.respond(200, self.app.get(parsed.path, q))
                target = (WEB / (parsed.path.lstrip('/') or 'index.html')).resolve()
                if not target.is_relative_to(WEB) or not target.is_file():
                    raise FileNotFoundError('File not found')
                return self.respond(200, target.read_bytes(), mimetypes.guess_type(target)[0] or 'application/octet-stream')
            origin = self.headers.get('Origin')
            if origin and origin != f'http://{self.headers.get("Host")}':
                return self.respond(403, {'error': 'Cross-origin writes are disabled.'})
            if parsed.path not in ('/api/watchlist', '/api/bets', '/api/bets/close', '/api/bets/refresh'):
                raise FileNotFoundError('API route not found')
            if self.command == 'POST':
                if self.headers.get('Content-Type', '').split(';')[0] != 'application/json':
                    raise ValueError('Content-Type must be application/json.')
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 16384:
                    raise ValueError('Request body is empty or too large.')
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError('Expected an object.')
                if parsed.path == '/api/bets/refresh':
                    return self.respond(200, self.app.refresh_picks())
                if parsed.path == '/api/bets':
                    return self.respond(201, self.app.bets.record(body))
                if parsed.path == '/api/bets/close':
                    return self.respond(200, self.app.bets.record_close(
                        body.get('id'), body.get('closingLine'), body.get('closingOdds'), body.get('closingOppositeOdds')))
                item = validate_watch(body)
                return self.respond(201, {'id': self.app.store.save_watch(item)})
            if self.command == 'DELETE' and parsed.path == '/api/watchlist':
                return self.respond(200, {'deleted': self.app.store.delete_watch(int(identifier(q.get('id'))))})
            raise FileNotFoundError('API route not found')
        except (ValueError, TypeError) as exc:
            return self.respond(400, {'error': str(exc)})
        except (FileNotFoundError, KeyError) as exc:
            return self.respond(404, {'error': str(exc)})
        except RuntimeError as exc:
            return self.respond(502, {'error': str(exc)})
        except Exception as exc:
            logger.exception('Unhandled error handling %s %s', self.command, parsed.path)
            print(f'Internal error: {type(exc).__name__}', file=sys.stderr, flush=True)
            return self.respond(500, {'error': 'Unexpected server error. Refresh and check the local terminal.'})

    do_GET = route
    do_POST = route
    do_DELETE = route


def main():
    load_env()
    parser = argparse.ArgumentParser(description='Local NBA research desk')
    parser.add_argument('--port', type=int, default=int(os.getenv('PORT', '8775')))
    parser.add_argument('--open', action='store_true', help='Open the research desk in your default browser')
    args = parser.parse_args()
    Handler.app = App(Store(ROOT / 'data' / 'courtside.sqlite3'))
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    print(f'CourtSide is running at http://127.0.0.1:{args.port} (Ctrl-C to stop)', flush=True)
    if args.open:
        import threading
        import webbrowser
        threading.Timer(.5, lambda: webbrowser.open(f'http://127.0.0.1:{args.port}')).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
