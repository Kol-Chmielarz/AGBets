import copy
import unittest
from urllib.parse import parse_qs, urlparse

from nba.prediction import PredictionService, event_identity, price


GAME = {'date': '2026-11-28T01:00:00Z', 'state': 'pre',
        'away': {'id': '1', 'name': 'Atlanta Hawks'}, 'home': {'id': '2', 'name': 'Boston Celtics'}}
EVENT = 'KXNBAGAME-26NOV27ATLBOS'
MARKET = {'ticker': EVENT + '-BOS', 'event_ticker': EVENT, 'market_type': 'binary',
          'status': 'active', 'title': 'Boston wins', 'yes_sub_title': 'Boston',
          'yes_ask_dollars': '0.7700', 'no_ask_dollars': '0.2400',
          'yes_ask_size_fp': '100.00', 'yes_bid_size_fp': '200.00',
          'last_price_dollars': '0.7600', 'volume_fp': '2345.00', 'open_interest_fp': '125.00',
          'updated_time': '2026-11-20T20:35:56Z', 'rules_primary': 'Boston must win.',
          'rules_secondary': 'See official settlement rules.'}


class Cache:
    def __init__(self, markets=None, stale=False, pages=None):
        self.markets = [copy.deepcopy(MARKET)] if markets is None else markets
        self.stale = stale
        self.pages = pages
        self.urls = []

    def get_json(self, url, **kwargs):
        self.urls.append(url)
        self.kwargs = kwargs
        data = self.pages[len(self.urls) - 1] if self.pages else {'markets': self.markets, 'cursor': ''}
        return {'data': data, 'source': 'Kalshi public markets', 'url': url,
                'fetchedAt': '2026-11-27T20:00:00Z', 'stale': self.stale}


class PredictionTests(unittest.TestCase):
    def test_exact_eastern_date_and_team_identity(self):
        self.assertEqual(event_identity(GAME), (EVENT, {'ATL', 'BOS'}))
        cache = Cache()
        result = PredictionService(cache).for_game(GAME)
        self.assertEqual(len(result['contracts']), 1)
        params = parse_qs(urlparse(cache.urls[0]).query)
        self.assertEqual(params['event_ticker'], [EVENT])
        self.assertEqual(cache.kwargs, {'ttl': 60, 'source': 'Kalshi public markets'})
        quote = result['contracts'][0]
        self.assertEqual((quote['yesAsk'], quote['noAsk']), (.77, .24))
        self.assertIsNone(quote['updatedAt'])
        self.assertEqual(quote['marketUpdatedAt'], MARKET['updated_time'])
        self.assertEqual(quote['observedAt'], '2026-11-27T20:00:00Z')

    def test_wrong_date_or_matchup_cannot_match(self):
        wrong = {**MARKET, 'event_ticker': 'KXNBAGAME-26NOV28ATLBOS'}
        result = PredictionService(Cache([wrong])).for_game(GAME)
        self.assertFalse(result['contracts'])

    def test_unknown_team_does_not_guess(self):
        cache = Cache()
        result = PredictionService(cache).for_game({**GAME, 'away': {'id': '999'}})
        self.assertFalse(result['contracts'])
        self.assertFalse(cache.urls)

    def test_missing_ask_never_uses_last_price(self):
        missing = {**MARKET, 'yes_ask_dollars': None, 'no_ask_dollars': '0.00'}
        quote = PredictionService(Cache([missing])).for_game(GAME)['contracts'][0]
        self.assertIsNone(quote['yesAsk'])
        self.assertIsNone(quote['noAsk'])
        self.assertEqual(quote['lastPrice'], .76)
        self.assertIsNone(price('NaN'))
        self.assertIsNone(price('52'))

    def test_no_liquidity_suppresses_ask_and_no_trade_suppresses_last(self):
        empty = {**MARKET, 'yes_ask_size_fp': '0', 'yes_bid_size_fp': '0',
                 'volume_fp': '0', 'last_price_dollars': '0'}
        quote = PredictionService(Cache([empty])).for_game(GAME)['contracts'][0]
        self.assertIsNone(quote['yesAsk'])
        self.assertIsNone(quote['noAsk'])
        self.assertIsNone(quote['lastPrice'])

    def test_closed_suspended_final_and_stale_prices_withheld(self):
        for state in ('closed', 'settled', 'inactive', 'initialized', 'suspended'):
            result = PredictionService(Cache([{**MARKET, 'status': state}])).for_game(GAME)
            self.assertFalse(result['contracts'])
        self.assertFalse(PredictionService(Cache(stale=True)).for_game(GAME)['contracts'])
        self.assertFalse(PredictionService(Cache()).for_game({**GAME, 'state': 'post'})['contracts'])

    def test_duplicate_contracts_withhold_ambiguous_response(self):
        result = PredictionService(Cache([MARKET, MARKET])).for_game(GAME)
        self.assertFalse(result['contracts'])
        self.assertIn('ambiguous', ' '.join(result['warnings']))

    def test_pagination_and_incomplete_pages(self):
        other = {**MARKET, 'ticker': EVENT + '-ATL'}
        cache = Cache(pages=[{'markets': [MARKET], 'cursor': 'page2'},
                             {'markets': [other], 'cursor': ''}])
        self.assertEqual(len(PredictionService(cache).for_game(GAME)['contracts']), 2)
        self.assertEqual(parse_qs(urlparse(cache.urls[1]).query)['cursor'], ['page2'])
        repeated = Cache(pages=[{'markets': [MARKET], 'cursor': 'again'},
                               {'markets': [], 'cursor': 'again'}])
        result = PredictionService(repeated).for_game(GAME)
        self.assertFalse(result['contracts'])
        self.assertIn('incomplete', ' '.join(result['warnings']))


if __name__ == '__main__':
    unittest.main()
