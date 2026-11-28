import json
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from nba.storage import Store
from server import App, Handler, validate_watch


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = Store(Path(cls.tmp.name) / 'db.sqlite3')
        cls.app = App(cls.store)
        cls.handler = type('TestHandler', (Handler,), {'app': cls.app, 'log_message': lambda *args: None})
        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), cls.handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f'http://127.0.0.1:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.tmp.cleanup()

    def request(self, path, method='GET', data=None, headers=None):
        req = urllib.request.Request(self.base + path, method=method,
                                     data=json.dumps(data).encode() if data is not None else None,
                                     headers=headers or {})
        try:
            response = urllib.request.urlopen(req, timeout=3)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.status, json.load(response)

    def test_health_and_invalid_numeric_inputs_without_network(self):
        status, body = self.request('/api/health')
        self.assertEqual(status, 200)
        self.assertTrue(body['ok'])
        status, body = self.request('/api/roster?team=../../bad')
        self.assertEqual(status, 400)
        self.assertIn('numeric', body['error'])
        status, body = self.request('/api/games?date=not-a-date')
        self.assertEqual(status, 400)

    def test_watchlist_full_http_roundtrip(self):
        payload = {'playerId': '1', 'gameId': '2', 'teamId': '3', 'opponentId': '4',
                   'playerName': 'Test Player', 'date': '2026-11-27', 'line': 2.5, 'odds': -110}
        status, body = self.request('/api/watchlist', 'POST', payload, {'Content-Type': 'application/json'})
        self.assertEqual(status, 201)
        item_id = body['id']
        _, listed = self.request('/api/watchlist')
        self.assertEqual(listed['items'][0]['playerName'], 'Test Player')
        status, body = self.request(f'/api/watchlist?id={item_id}', 'DELETE')
        self.assertEqual(status, 200)
        self.assertTrue(body['deleted'])

    def test_cross_origin_and_rebinding_writes_rejected(self):
        status, _ = self.request('/api/watchlist', 'POST', {},
                                 {'Content-Type': 'application/json', 'Origin': 'https://evil.example'})
        self.assertEqual(status, 403)
        status, _ = self.request('/api/health', headers={'Host': 'evil.example'})
        self.assertEqual(status, 403)

    def test_pick_snapshot_and_explicit_refresh_routes(self):
        status, snapshot = self.request('/api/bets')
        self.assertEqual(status, 200)
        self.assertIn('bets', snapshot)
        self.assertIn('summary', snapshot)
        with mock.patch.object(self.app, 'refresh_picks', return_value={**snapshot, 'updated': 0}) as refresh:
            status, result = self.request('/api/bets/refresh', 'POST', {}, {'Content-Type': 'application/json'})
            self.assertEqual(status, 200)
            self.assertEqual(result['updated'], 0)
            refresh.assert_called_once_with()
            status, _ = self.request('/api/bets/refresh', 'POST', {},
                                     {'Content-Type': 'application/json', 'Origin': 'https://evil.example'})
            self.assertEqual(status, 403)
            self.assertEqual(refresh.call_count, 1)
        status, _ = self.request('/api/bets/refresh', 'DELETE')
        self.assertEqual(status, 404)

    def test_watchlist_nan_and_bad_odds_rejected(self):
        payload = {'playerId': '1', 'gameId': '2', 'teamId': '3', 'opponentId': '4', 'line': 'NaN'}
        status, _ = self.request('/api/watchlist', 'POST', payload, {'Content-Type': 'application/json'})
        self.assertEqual(status, 400)
        payload.update(line=2.5, odds=10)
        with self.assertRaises(ValueError):
            validate_watch(payload)

    def test_rotation_context_uses_verified_teams_rosters_and_preserves_warnings(self):
        app = App(self.store)
        app.providers = mock.Mock()
        game = {'id': '222', 'date': '2025-11-28T00:00Z', 'season': 2026,
                'seasonType': 2, 'state': 'post', 'home': {'id': '3'}, 'away': {'id': '4'}}
        app.providers.games.return_value = {'games': [game], 'sources': []}
        app.providers.roster.side_effect = [
            {'players': [{'id': '1'}], 'sources': [], 'warnings': []},
            {'players': [], 'sources': [{'stale': True}], 'warnings': ['Opponent roster unavailable.']}]
        app.providers.player_logs.return_value = {'player': {'id': '1'}, 'games': [], 'sources': []}
        app.providers.context.return_value = {'sources': [], 'warnings': []}
        rotation = {'status': 'partial', 'sources': [], 'warnings': ['Historical archive warning.']}
        with mock.patch('nba.rotation.rotation_context', return_value=rotation) as build:
            result = app.research({'player': '1', 'game': '222', 'team': '3', 'opponent': '4',
                                   'date': '2025-11-27', 'season': '2026'})
        self.assertEqual(build.call_args.args[0], {'id': '222', 'date': game['date'], 'season': 2026,
                                                 'playerId': '1', 'playerName': None, 'teamId': '3', 'opponentId': '4'})
        self.assertEqual(build.call_args.kwargs['roster_ids'], {'3': {'1'}, '4': set()})
        self.assertEqual(result['rotationContext']['status'], 'partial')
        self.assertIn('Opponent roster unavailable.', result['warnings'])
        self.assertIn('Historical archive warning.', result['warnings'])
        self.assertTrue(any('stale source' in text for text in result['warnings']))


if __name__ == '__main__':
    unittest.main()
