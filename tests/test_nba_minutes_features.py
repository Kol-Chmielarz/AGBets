import copy
import json
import math
import unittest

from nba.minutes_features import fit_minutes, minutes_features, predict_minutes


def appearance(day, minutes, team='A', started=None, **extra):
    return {'id': day, 'date': day + 'T23:00:00Z', 'minutes': minutes,
            'teamId': team, 'started': started, 'season': 2025, **extra}


class MinutesFeatureTests(unittest.TestCase):
    def test_target_and_future_minutes_cannot_enter_features(self):
        past = [appearance('2024-11-01', 20), appearance('2024-11-03', 30)]
        target = appearance('2024-11-05', 99, started=True)
        future = appearance('2024-11-06', 1)
        plain = minutes_features(past, '2024-11-05')
        expanded = minutes_features(past + [target, future], '2024-11-05')
        self.assertEqual(plain['features'], expanded['features'])
        self.assertEqual(expanded['availability']['excludedOnOrAfterTarget'], 2)
        self.assertEqual(expanded['availability']['featureThroughDate'], '2024-11-03')

    def test_timezone_cutoff_uses_eastern_day_not_utc(self):
        # 00:30 UTC on Nov 5 is still a Nov 4 NBA appearance in New York.
        history = [{'id': 'prior', 'date': '2024-11-05T00:30:00Z', 'minutes': 32},
                   {'id': 'target', 'date': '2024-11-05T23:00:00Z', 'minutes': 48}]
        result = minutes_features(history, '2024-11-05T23:30:00Z')
        self.assertEqual(result['features']['minutes_mean_5'], 32)
        self.assertEqual(result['features']['days_since_appearance'], 1)

    def test_same_season_and_explicit_season_identity_enforced(self):
        history = [appearance('2024-04-01', 48, season=2024),
                   appearance('2024-10-23', 40, season=2024),
                   appearance('2024-10-25', 20)]
        result = minutes_features(history, '2024-10-29')
        self.assertEqual(result['features']['history_appearances'], 1)
        self.assertEqual(result['features']['minutes_mean_20'], 20)
        self.assertEqual(result['availability']['excludedOtherSeason'], 2)

    def test_missing_minutes_and_dnps_are_not_zero_observations(self):
        history = [appearance('2024-11-01', None), appearance('2024-11-02', 0),
                   appearance('2024-11-03', 25), appearance('2024-11-04', 15, didNotPlay=True)]
        result = minutes_features(history, '2024-11-06')
        self.assertEqual(result['features']['minutes_mean_5'], 25)
        self.assertEqual(result['features']['history_appearances'], 1)
        self.assertIsNone(result['features']['starts_fraction_5'])
        self.assertEqual(result['features']['starts_known_fraction_5'], 0)

    def test_incomplete_and_preseason_rows_excluded(self):
        history = [appearance('2024-11-01', 30, completed=False),
                   appearance('2024-11-02', 30, state='in'),
                   appearance('2024-11-03', 30, status={'type': {'completed': False}}),
                   appearance('2024-11-04', 30, seasonType='2024-25 Preseason'),
                   appearance('2024-11-05', 12, completed=True)]
        result = minutes_features(history, '2024-11-07')
        self.assertEqual(result['features']['minutes_mean_10'], 12)
        self.assertEqual(result['availability']['excludedIncomplete'], 4)

    def test_deduplicates_game_identity(self):
        row = appearance('2024-11-01', 25, gameId='123')
        result = minutes_features([row, copy.deepcopy(row)], '2024-11-02')
        self.assertEqual(result['features']['history_appearances'], 1)
        self.assertEqual(result['availability']['duplicateRows'], 1)

    def test_window_features_and_trend_are_in_chronological_direction(self):
        history = [appearance(f'2024-11-0{i}', i * 10) for i in (1, 2, 3)]
        f = minutes_features(history, '2024-11-05')['features']
        self.assertEqual(f['minutes_last_1'], 30)
        self.assertEqual(f['minutes_mean_3'], 20)
        self.assertEqual(f['minutes_median_5'], 20)
        self.assertEqual(f['minutes_min_5'], 10)
        self.assertEqual(f['minutes_max_5'], 30)
        self.assertAlmostEqual(f['minutes_std_3'], math.sqrt(200 / 3))
        self.assertAlmostEqual(f['minutes_trend_5'], 10)
        self.assertGreater(f['minutes_ewm_hl3'], 20)
        self.assertLess(f['minutes_ewm_hl3'], 30)
        self.assertAlmostEqual(f['minutes_below20_fraction_5'], 1 / 3)

    def test_winsorization_uses_only_prior_window(self):
        history = [appearance(f'2024-11-{i:02d}', m) for i, m in enumerate([30] * 9 + [60], 1)]
        f = minutes_features(history, '2024-11-15')['features']
        self.assertAlmostEqual(f['minutes_mean_10'], 33)
        self.assertAlmostEqual(f['minutes_winsorized_mean_10'], 30.3)
        mutated = history + [appearance('2024-11-15', 100)]
        self.assertEqual(f, minutes_features(mutated, '2024-11-15')['features'])

    def test_unknown_starts_not_counted_as_bench(self):
        history = [appearance('2024-11-01', 30, started=True),
                   appearance('2024-11-02', 30, started=None),
                   appearance('2024-11-03', 30, started=False)]
        f = minutes_features(history, '2024-11-05')['features']
        self.assertEqual(f['starts_fraction_5'], .5)
        self.assertAlmostEqual(f['starts_known_fraction_5'], 2 / 3)

    def test_trade_is_based_on_historical_team_ids(self):
        history = [appearance('2024-11-01', 30, team='A'),
                   appearance('2024-11-02', 31, team='A'),
                   appearance('2024-11-03', 32, team='B'),
                   appearance('2024-11-04', 33, team='B')]
        result = minutes_features(history, '2024-11-06', target_team_id='B')
        self.assertEqual(result['features']['games_since_team_change'], 2)
        self.assertTrue(result['availability']['teamChangeObserved'])
        self.assertFalse(result['availability']['sameTeamRunCensored'])
        new_team = minutes_features(history, '2024-11-06', target_team_id='C')
        self.assertEqual(new_team['features']['games_since_team_change'], 0)

    def test_unknown_trade_date_and_missing_team_stay_unknown(self):
        stable = [appearance('2024-11-01', 30), appearance('2024-11-02', 30)]
        result = minutes_features(stable, '2024-11-04')
        self.assertIsNone(result['features']['games_since_team_change'])
        self.assertEqual(result['features']['same_team_run_length'], 2)
        self.assertTrue(result['availability']['sameTeamRunCensored'])
        missing = [appearance('2024-11-01', 30), appearance('2024-11-02', 30, team=None)]
        self.assertIsNone(minutes_features(missing, '2024-11-04', target_team_id='A')['features']['games_since_team_change'])

    def test_absence_does_not_imply_injury_or_team_rest(self):
        f = minutes_features([appearance('2024-11-01', 30)], '2024-11-20')['features']
        self.assertEqual(f['days_since_appearance'], 19)
        self.assertIsNone(f['injury_player_out'])
        self.assertIsNone(f['team_rest_days'])
        self.assertIsNone(f['team_back_to_back'])

    def test_context_is_optional_and_prior_context_can_supply_starts(self):
        context = {'featureThroughDate': '2024-11-03', 'asOfDate': '2024-11-05',
                   'home': True, 'teamRestDays': 1, 'teamBackToBack': False,
                   'teamGamesIn4Days': 2, 'playerLast5StartRate': .8,
                   'playerLast5CompetitiveMinutes': 34}
        result = minutes_features([appearance('2024-11-03', 30)], '2024-11-05', context=context)
        f = result['features']
        self.assertEqual(f['home'], 1)
        self.assertEqual(f['team_back_to_back'], 0)
        self.assertEqual(f['team_rest_days'], 1)
        self.assertEqual(f['starts_fraction_5'], .8)
        self.assertIsNone(f['starts_known_fraction_5'])
        self.assertEqual(f['minutes_competitive_mean_5'], 34)

    def test_context_including_target_day_is_withheld(self):
        result = minutes_features([], '2024-11-05', context={
            'featureThroughDate': '2024-11-05', 'home': True, 'playerLast5CompetitiveMinutes': 48})
        self.assertIsNone(result['features']['home'])
        self.assertIsNone(result['features']['minutes_competitive_mean_5'])
        self.assertTrue(any('non-prior' in w for w in result['warnings']))

    def test_current_or_posttip_injury_data_is_withheld(self):
        current = [{'status': 'Out', 'updatedAt': '2024-11-01'}]
        result = minutes_features([], '2024-11-05T23:00:00Z', injuries=current)
        self.assertIsNone(result['features']['injury_player_out'])
        archived = {'pointInTime': True, 'asOf': '2024-11-05T23:00:01Z',
                    'features': {'injury_player_out': 1}}
        result = minutes_features([], '2024-11-05T23:00:00Z', injuries=archived)
        self.assertIsNone(result['features']['injury_player_out'])

    def test_archived_injury_features_are_inputs_not_adjustments(self):
        history = [appearance('2024-11-01', 30)]
        baseline = minutes_features(history, '2024-11-05T23:00:00Z')
        archived = {'pointInTime': True, 'asOf': '2024-11-05T20:00:00Z',
                    'features': {'injury_player_questionable': 1, 'injury_teammates_out': 2}}
        result = minutes_features(history, '2024-11-05T23:00:00Z', injuries=archived)
        self.assertEqual(result['features']['injury_player_questionable'], 1)
        self.assertEqual(result['features']['injury_teammates_out'], 2)
        self.assertEqual(result['features']['minutes_mean_5'], baseline['features']['minutes_mean_5'])
        self.assertIsNone(minutes_features(history, '2024-11-05', injuries=archived)['features']['injury_player_questionable'])

    def test_empty_and_invalid_inputs_are_explicit(self):
        result = minutes_features([], '2024-11-05')
        self.assertEqual(result['features']['history_appearances'], 0)
        self.assertIsNone(result['features']['minutes_mean_5'])
        self.assertIsNone(result['features']['minutes_trend_5'])
        self.assertTrue(result['warnings'])
        json.dumps(result, allow_nan=False)
        with self.assertRaises(ValueError):
            minutes_features([], 'not-a-date')

    def test_input_history_is_not_mutated(self):
        history = [appearance('2024-11-01', 30)]
        original = copy.deepcopy(history)
        minutes_features(history, '2024-11-03')
        self.assertEqual(history, original)

    def test_mixed_player_histories_are_rejected(self):
        history = [appearance('2024-11-01', 30, playerId='one'),
                   appearance('2024-11-02', 30, playerId='two')]
        with self.assertRaisesRegex(ValueError, 'one player'):
            minutes_features(history, '2024-11-04')


class RidgeMinutesTests(unittest.TestCase):
    def test_training_only_imputation_and_normalization_do_not_change_at_prediction(self):
        rows = [{'features': {'x': x}, 'targetMinutes': y} for x, y in [(10, 15), (20, 25), (None, 20)]]
        model = fit_minutes(rows, ['x'], alpha=1)
        self.assertEqual(model['imputationValues']['x'], 15)
        self.assertEqual(model['featureMeans']['x'], 15)
        self.assertAlmostEqual(model['featureScales']['x'], math.sqrt(50 / 3))
        saved = copy.deepcopy(model)
        predict_minutes(model, {'x': 10000})
        predict_minutes(model, {})
        self.assertEqual(saved, model)

    def test_missing_indicator_is_distinct_from_observed_zero(self):
        rows = [{'features': {'x': 0}, 'targetMinutes': 10}] * 8 + [
            {'features': {'x': None}, 'targetMinutes': 30}] * 8
        model = fit_minutes(rows, ['x'], alpha=.01)
        missing = predict_minutes(model, {'x': None})
        zero = predict_minutes(model, {'x': 0})
        self.assertGreater(missing - zero, 19)
        self.assertGreater(model['missingCoefficients']['x'], 19)

    def test_all_missing_column_is_explicit_and_serializable(self):
        model = fit_minutes([{'features': {}, 'minutes': 20}, {'features': {}, 'minutes': 30}], ['missing'])
        self.assertEqual(model['allMissingFeatures'], ['missing'])
        self.assertEqual(model['trainingMissingRates']['missing'], 1)
        self.assertEqual(predict_minutes(model, {}), 25)
        self.assertEqual(predict_minutes(json.loads(json.dumps(model, allow_nan=False)), {}), 25)

    def test_learns_signal_and_json_round_trip(self):
        rows = [{'features': {'recent': float(x)}, 'targetMinutes': 5 + x} for x in range(10, 31)]
        model = fit_minutes(rows, ['recent'], alpha=0)
        restored = json.loads(json.dumps(model, allow_nan=False))
        self.assertAlmostEqual(predict_minutes(restored, {'recent': 23}), 28, places=9)
        self.assertAlmostEqual(predict_minutes(restored, {'features': {'recent': 23}}), 28, places=9)

    def test_clamp_is_explicit_and_overtime_labels_remain_in_training(self):
        model = fit_minutes([{'features': {'x': 1}, 'targetMinutes': 60}], ['x'])
        self.assertEqual(model['intercept'], 60)
        self.assertEqual(model['clip'], [0, 48])
        self.assertEqual(predict_minutes(model, {'x': 1}), 48)
        model['intercept'] = -5
        self.assertEqual(predict_minutes(model, {'x': 1}), 0)

    def test_invalid_targets_features_and_models_fail_clearly(self):
        with self.assertRaises(ValueError):
            fit_minutes([], ['x'])
        with self.assertRaises(ValueError):
            fit_minutes([{'features': {'x': 1}, 'targetMinutes': float('nan')}], ['x'])
        with self.assertRaises(ValueError):
            fit_minutes([{'features': {'x': 1}, 'targetMinutes': True}], ['x'])
        with self.assertRaises(ValueError):
            fit_minutes([{'features': {}, 'targetMinutes': 20}], ['x', 'x'])
        with self.assertRaises(ValueError):
            fit_minutes([{'features': {}, 'targetMinutes': 20}], ['x'], alpha=-1)
        with self.assertRaises(ValueError):
            predict_minutes({}, {'x': 1})
        model = fit_minutes([{'features': {'x': 1}, 'targetMinutes': 30}], ['x'])
        model['featureScales']['x'] = 0
        with self.assertRaises(ValueError):
            predict_minutes(model, {'x': 1})

    def test_nonfinite_covariates_are_missing_not_training_poison(self):
        rows = [{'features': {'x': math.inf}, 'targetMinutes': 20},
                {'features': {'x': 30}, 'targetMinutes': 30}]
        model = fit_minutes(rows, ['x'])
        self.assertEqual(model['imputationValues']['x'], 30)
        self.assertEqual(model['trainingMissingRates']['x'], .5)
        self.assertTrue(math.isfinite(predict_minutes(model, {'x': math.nan})))

    def test_extreme_finite_inputs_cannot_create_nonfinite_model_artifact(self):
        rows = [{'features': {'x': 1e308}, 'targetMinutes': 20},
                {'features': {'x': 1e308}, 'targetMinutes': 30}]
        with self.assertRaisesRegex(ValueError, 'numerical preprocessing'):
            fit_minutes(rows, ['x'])


if __name__ == '__main__':
    unittest.main()
