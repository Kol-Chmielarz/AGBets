import math
import unittest
from nba.analytics import analyze, american_implied, poisson_market


def games(count=25):
    return [{'id': str(i), 'date': f'2026-11-{i+1:02d}T20:00:00Z', 'minutes': 30,
             'fg3m': i % 5, 'fg3a': 8, 'home': i % 2 == 0, 'opponentId': '4'} for i in range(count)]


class AnalyticsTests(unittest.TestCase):
    def test_american_implied(self):
        self.assertAlmostEqual(american_implied(-110), 110 / 210)
        self.assertAlmostEqual(american_implied(200), 1 / 3)
        for bad in (0, -99, 99, 'NaN', 'inf', None):
            with self.assertRaises(ValueError):
                american_implied(bad)

    def test_half_lines_integer_pushes_and_zero_mean(self):
        half = poisson_market(3, 2.5)
        integer = poisson_market(3, 3)
        self.assertEqual(half['pushProbability'], 0)
        self.assertAlmostEqual(integer['pushProbability'], math.exp(-3) * 3**3 / math.factorial(3))
        for market in (half, integer, poisson_market(0, 0), poisson_market(0, .5)):
            self.assertAlmostEqual(sum(market.values()), 1)
            self.assertTrue(all(0 <= p <= 1 for p in market.values()))
        self.assertEqual(poisson_market(0, 0)['pushProbability'], 1)

    def test_excludes_lookahead_and_keeps_previous_eastern_evening(self):
        rows = games(5) + [
            {'id': 'previous-night', 'date': '2026-11-27T02:00:00Z', 'minutes': 30, 'fg3m': 3, 'fg3a': 8},
            {'id': 'selected', 'date': '2026-11-28T00:30:00Z', 'minutes': 30, 'fg3m': 9, 'fg3a': 10},
            {'id': 'later', 'date': '2026-11-29T20:00:00Z', 'minutes': 30, 'fg3m': 9, 'fg3a': 10},
        ]
        result = analyze(rows, before_date='2026-11-27')
        self.assertEqual(result['sampleSize'], 6)
        self.assertEqual(result['eligibleGames'][0]['id'], 'previous-night')

    def test_dnp_missing_nan_duplicates_and_impossible_stats_excluded(self):
        rows = games(5)
        rows += [rows[0], {'id': 'dnp', 'minutes': 0, 'fg3m': 0, 'fg3a': 0},
                 {'id': 'missing', 'minutes': 30, 'fg3a': 3},
                 {'id': 'bad', 'minutes': 30, 'fg3m': 5, 'fg3a': 3},
                 {'id': 'nan', 'minutes': 30, 'fg3m': float('nan'), 'fg3a': 3}]
        self.assertEqual(analyze(rows)['sampleSize'], 5)

    def test_hit_rates_splits_and_streak_use_correct_denominators(self):
        result = analyze(games(), line=2, opponent_id='4')
        self.assertEqual(result['windows']['last5']['over'], 2)
        self.assertEqual(result['windows']['last5']['pushes'], 1)
        self.assertEqual(result['windows']['last5']['hitRate'], .4)
        self.assertEqual(result['windows']['last10']['games'], 10)
        self.assertEqual(result['splits']['home']['games'], 13)
        self.assertEqual(result['splits']['away']['games'], 12)
        self.assertEqual(result['splits']['vsOpponent']['games'], 25)
        self.assertEqual(result['streak'], {'direction': 'over', 'count': 2})

    def test_missing_split_is_unknown_not_zero(self):
        result = analyze(games(5), opponent_id='999')
        self.assertIsNone(result['splits']['vsOpponent']['hitRate'])
        self.assertIsNone(result['splits']['vsOpponent']['minutes'])

    def test_projection_needs_five_games_and_minutes_scenario_is_monotonic(self):
        self.assertIsNone(analyze(games(4))['projection'])
        low = analyze(games(), minutes=20)['projection']
        high = analyze(games(), minutes=40)['projection']
        self.assertAlmostEqual(high['expectedThrees'], low['expectedThrees'] * 2)
        self.assertGreater(high['overProbability'], low['overProbability'])
        self.assertFalse(high['validated'])

    def test_expected_value_refunds_push_and_edge_conditions_on_no_push(self):
        result = analyze(games(), line=2, odds=150)['projection']
        self.assertAlmostEqual(result['expectedValue'], result['overProbability'] * 1.5 - result['underProbability'])
        self.assertAlmostEqual(result['modelEdge'], result['overProbability'] / (1 - result['pushProbability']) - .4)

    def test_invalid_scenario_inputs_are_rejected(self):
        for kw in ({'line': -1}, {'line': 'NaN'}, {'minutes': 'inf'}, {'minutes': 0}, {'odds': 0},
                   {'side': 'both'}, {'opposite_odds': 50}):
            with self.assertRaises(ValueError):
                analyze(games(), **kw)

    def test_under_side_and_no_vig_market_math(self):
        over = analyze(games(), line=2, odds=120, side='over', opposite_odds=-140)['projection']
        under = analyze(games(), line=2, odds=-140, side='under', opposite_odds=120)['projection']
        self.assertEqual(over['side'], 'over')
        self.assertEqual(under['side'], 'under')
        self.assertAlmostEqual(under['sideProbability'], under['underProbability'])
        settled = 1 - under['pushProbability']
        self.assertAlmostEqual(under['sideProbabilityNoPush'], under['underProbability'] / settled)
        self.assertAlmostEqual(under['expectedValue'], under['underProbability'] * (100 / 140) - under['overProbability'])
        imp_over = american_implied(120)
        imp_under = american_implied(-140)
        expected_hold = imp_over + imp_under - 1
        self.assertAlmostEqual(under['marketHold'], expected_hold)
        self.assertAlmostEqual(under['noVigProbability'], imp_under / (imp_over + imp_under))
        self.assertAlmostEqual(under['modelVsMarket'], under['sideProbabilityNoPush'] - under['noVigProbability'])
        self.assertAlmostEqual(over['noVigProbability'] + under['noVigProbability'], 1.0)


if __name__ == '__main__':
    unittest.main()
