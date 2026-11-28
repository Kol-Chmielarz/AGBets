import copy
import json
import unittest

from nba.minutes_experiment import (
    COMPACT_FEATURES, STRATEGIES, build_examples, evaluate_strategy,
    fit_strategy, predict_strategy, select_strategy, split_examples,
)


def trial(name, mae, count=500, brier=.2):
    return {'id': name, 'status': 'evaluated', 'validation': {
        'appearances': count, 'minutesMae': mae,
        'secondaryThrees': {'brier': brier}},
        'reference': {'minutesMae': 0}}


def history_row(day, minutes=30, game_id=None, team='1', opponent='2'):
    return {'id': game_id or day, 'gameId': game_id or day,
            'date': f'2024-11-{day:02d}T23:00:00Z', 'playerId': '10',
            'season': 2025, 'teamId': team, 'opponentId': opponent,
            'minutes': minutes, 'fg3m': 2, 'fg3a': 5, 'home': True,
            'seasonType': 'regular'}


class StrategySelectionTests(unittest.TestCase):
    def test_only_validation_minutes_mae_selects_strategy(self):
        a = trial('accurate_minutes', 4.0, brier=.4)
        b = trial('better_count_score', 5.0, brier=.1)
        a['reference']['minutesMae'] = 100
        self.assertEqual(select_strategy([a, b]), 'accurate_minutes')
        b['reference']['minutesMae'] = -100
        self.assertEqual(select_strategy([a, b]), 'accurate_minutes')

    def test_at_least_500_validation_appearances_required(self):
        with self.assertRaisesRegex(ValueError, '500'):
            select_strategy([trial('small', .1, 499)])
        self.assertEqual(select_strategy([trial('small', .1, 499), trial('large', 4, 500)]), 'large')

    def test_different_eligible_sample_counts_are_rejected(self):
        with self.assertRaisesRegex(ValueError, 'counts differ'):
            select_strategy([trial('a', 3, 500), trial('b', 4, 501)])

    def test_fixed_order_breaks_exact_ties_not_count_metrics(self):
        self.assertEqual(select_strategy([trial('first', 4, brier=.4), trial('second', 4, brier=.1)]), 'first')

    def test_registry_is_fixed_and_minute_only(self):
        self.assertEqual(len(STRATEGIES), 13)
        self.assertEqual(len(COMPACT_FEATURES), 15)
        self.assertTrue(all('fg3' not in key and 'shooting' not in key for key in COMPACT_FEATURES))


class StrategyPredictionTests(unittest.TestCase):
    def test_rules_do_not_fit_targets_and_support_prefixed_features(self):
        artifact = fit_strategy([], 'last10_median')
        self.assertIsNone(artifact['model'])
        self.assertEqual(predict_strategy(artifact, {'minutes_median_10': 31}), 31)
        self.assertEqual(predict_strategy(artifact, {'features': {'M.minutes_median_10': 31}, 'targetMinutes': 99}), 31)
        with self.assertRaisesRegex(ValueError, 'insufficient'):
            predict_strategy(artifact, {'minutes_median_10': None})

    def test_rules_clip_expected_minutes_but_not_features(self):
        artifact = fit_strategy([], 'last5_mean')
        example = {'minutes_mean_5': 55}
        self.assertEqual(predict_strategy(artifact, example), 48)
        self.assertEqual(example['minutes_mean_5'], 55)
        self.assertEqual(predict_strategy(artifact, {'minutes_mean_5': -5}), 0)

    def test_residual_ridge_preserves_positive_and_negative_corrections(self):
        rows = [{'features': {'minutes_mean_5': x, 'minutes_median_5': 20},
                 'targetMinutes': target} for x, target in [(10, 10)] * 10 + [(30, 30)] * 10]
        artifact = fit_strategy(rows, 'median_residual_ridge_a10')
        low = predict_strategy(artifact, {'minutes_mean_5': 10, 'minutes_median_5': 20})
        high = predict_strategy(artifact, {'minutes_mean_5': 30, 'minutes_median_5': 20})
        self.assertLess(low, 20)
        self.assertGreater(high, 20)
        self.assertGreater(high - low, 10)

    def test_learned_strategies_are_serializable_and_train_only(self):
        rows = [{'features': {'minutes_mean_5': x, 'minutes_median_5': x}, 'targetMinutes': x + 3}
                for x in range(10, 31)]
        for strategy in ('compact_ridge_a10', 'median_residual_ridge_a100'):
            artifact = fit_strategy(rows, strategy)
            restored = json.loads(json.dumps(artifact, allow_nan=False))
            original = copy.deepcopy(restored)
            expected = predict_strategy(restored, {'minutes_mean_5': 20, 'minutes_median_5': 20})
            self.assertTrue(0 <= expected <= 48)
            predict_strategy(restored, {'minutes_mean_5': 1000, 'minutes_median_5': 50})
            self.assertEqual(restored, original)

    def test_unknown_or_modified_artifacts_rejected(self):
        with self.assertRaises(ValueError):
            fit_strategy([], 'not_registered')
        with self.assertRaises(ValueError):
            fit_strategy([], 'compact_ridge_a10')
        artifact = fit_strategy([], 'last5_mean')
        artifact['feature'] = 'targetMinutes'
        with self.assertRaisesRegex(ValueError, 'fixed registered'):
            predict_strategy(artifact, {'targetMinutes': 40})


class HistoricalExampleTests(unittest.TestCase):
    def test_target_outcomes_are_not_features_and_seasons_reset(self):
        rows = [history_row(day, 20 + day) for day in range(1, 8)]
        data = {'cohort': {'asOf': '2024-10-29'}, 'rows': rows}
        first, _ = build_examples(data, as_of='2024-12-01')
        target = next(row for row in first if row['id'] == '6')
        self.assertEqual(target['featureThroughDate'], '2024-11-05')
        altered = copy.deepcopy(data)
        altered['rows'][5]['minutes'] = 99
        altered['rows'][5]['fg3m'] = 5
        later, _ = build_examples(altered, as_of='2024-12-01')
        changed = next(row for row in later if row['id'] == '6')
        self.assertEqual(target['features'], changed['features'])
        self.assertEqual(target['baseline'], changed['baseline'])
        self.assertNotEqual(target['targetMinutes'], changed['targetMinutes'])

    def test_non_nba_and_cup_rows_excluded_before_histories(self):
        clean = [history_row(day, 20 + day) for day in range(1, 8)]
        bad = [history_row(2, 99, game_id='allstar', team='130579'),
               history_row(3, 99, game_id='allstar-opponent', opponent='130580'),
               history_row(4, 99, game_id='401734908'),
               history_row(5, 99, game_id='401809839')]
        a, _ = build_examples({'cohort': {'asOf': '2024-10-29'}, 'rows': clean}, '2024-12-01')
        b, excluded = build_examples({'cohort': {'asOf': '2024-10-29'}, 'rows': clean + bad}, '2024-12-01')
        self.assertEqual(a, b)
        self.assertEqual(excluded['nonNbaTeamIdentity'], 2)
        self.assertEqual(excluded['cupChampionship'], 2)

    def test_same_day_rows_cannot_feed_each_other(self):
        data = {'cohort': {'asOf': '2024-10-29'}, 'rows':
                [history_row(day) for day in range(1, 7)] + [history_row(6, 99, game_id='same-day-second')]}
        examples, _ = build_examples(data, '2024-12-01')
        last_day = [row for row in examples if row['day'] == '2024-11-06']
        self.assertEqual(len(last_day), 2)
        self.assertEqual(last_day[0]['features'], last_day[1]['features'])
        self.assertEqual(last_day[0]['features']['history_appearances'], 5)

    def test_chronological_splits_are_disjoint(self):
        rows = [{'day': day} for day in ('2024-12-31', '2025-01-01', '2025-07-01', '2026-07-01')]
        for split, expected in [('train', '2024-12-31'), ('validation', '2025-01-01'),
                                ('reference', '2025-07-01'), ('audit', '2026-07-01')]:
            self.assertEqual(split_examples(rows, split), [{'day': expected}])

    def test_secondary_scores_do_not_replace_primary_minutes_error(self):
        data = {'cohort': {'asOf': '2024-10-29'}, 'rows': [history_row(day) for day in range(1, 8)]}
        examples, _ = build_examples(data, '2024-12-01')
        result = evaluate_strategy(fit_strategy([], 'last5_mean'), examples)
        self.assertEqual(result['minutesMae'], 0)
        self.assertIn('brier', result['secondaryThrees'])
        self.assertEqual(result['appearances'], 2)


if __name__ == '__main__':
    unittest.main()
