import os
import unittest
from unittest.mock import patch
from nba.odds import OddsService


class FakeCache:
    def __init__(self, ambiguous=False):
        self.calls = []
        self.ambiguous = ambiguous

    def get_json(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url.endswith('/events'):
            event = {'id': 'odds-id', 'home_team': 'Los Angeles Clippers', 'away_team': 'Boston Celtics',
                     'commence_time': '2026-11-28T03:00:00Z'}
            data = [event, event] if self.ambiguous else [event]
        else:
            data = {'bookmakers': [{'key': 'hardrockbet_fl', 'title': 'Hard Rock Bet (Florida)',
                    'markets': [{'key': 'player_threes', 'last_update': '2026-11-27T20:00:00Z',
                                 'outcomes': [{'name': 'Over', 'description': 'Player Name', 'price': -110, 'point': 2.5}]}]},
                    {'key': 'kalshi', 'title': 'Kalshi', 'markets': [{'key': 'h2h',
                     'outcomes': [{'name': 'Boston Celtics', 'price': 130}]}]}]}
        return {'data': data, 'fetchedAt': '2026-11-27T20:01:00Z', 'source': 'The Odds API',
                'url': url, 'stale': False}


GAME = {'date': '2026-11-28T03:00:00Z', 'home': {'name': 'LA Clippers'}, 'away': {'name': 'Boston Celtics'}}


class OddsTests(unittest.TestCase):
    def test_no_key_no_network_no_fake_quotes(self):
        cache = FakeCache()
        with patch.dict(os.environ, {'ODDS_API_KEY': ''}):
            result = OddsService(cache).for_game(GAME)
        self.assertFalse(result['configured'])
        self.assertEqual(result['consensus'], [])
        self.assertEqual(cache.calls, [])

    def test_header_auth_florida_identity_alias_and_exchange_separation(self):
        cache = FakeCache()
        with patch.dict(os.environ, {'ODDS_API_KEY': 'private', 'ODDS_BOOKMAKERS': 'hardrockbet_fl,draftkings,kalshi'}):
            result = OddsService(cache).for_game(GAME)
        self.assertEqual(len(cache.calls), 2)
        self.assertNotIn('private', cache.calls[1][0])
        self.assertIn('hardrockbet_fl', cache.calls[1][0])
        self.assertEqual(cache.calls[1][1]['headers']['x-api-key'], 'private')
        self.assertEqual(result['markets'][0]['outcomes'][0]['player'], 'Player Name')
        self.assertEqual(result['markets'][1]['pricingType'], 'prediction_market')
        self.assertTrue(result['markets'][1]['stale'])
        self.assertIn('draftkings', result['missingBooks'])

    def test_ambiguous_identity_never_requests_event_prices(self):
        cache = FakeCache(ambiguous=True)
        with patch.dict(os.environ, {'ODDS_API_KEY': 'private', 'ODDS_BOOKMAKERS': 'hardrockbet_fl'}):
            result = OddsService(cache).for_game(GAME)
        self.assertEqual(result['markets'], [])
        self.assertEqual(len(cache.calls), 1)


if __name__ == '__main__':
    unittest.main()
