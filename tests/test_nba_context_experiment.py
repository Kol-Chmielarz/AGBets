from copy import deepcopy
import unittest

from nba.context_experiment import make_features, fit_bundle, predict_bundle, feature_names


def history():
    return [dict(id=str(i), playerId='100', teamId='1', opponentId='2', season=2025,
                 date=f'2024-11-{i:02d}T23:00:00Z', minutes=30+i%4, fg3m=2, fg3a=6,
                 home=True) for i in range(1, 11)]


def target():
    return dict(id='target', playerId='100', playerName='Example', teamId='1', opponentId='2',
                season=2025, date='2024-11-15T23:00:00Z', home=True)


class ContextExperimentTests(unittest.TestCase):
    def test_target_outcomes_and_future_rows_cannot_change_features(self):
        base = make_features(history(), target())
        changed = {**target(), 'minutes': 50, 'fg3m': 15, 'fg3a': 30, 'started': True}
        contaminated = history() + [dict(history()[0], date=target()['date'], minutes=50),
                                     dict(history()[0], date='2024-11-16T23:00:00Z', fg3a=50),
                                     dict(history()[0], playerId='other', minutes=48),
                                     dict(history()[0], id='401734908', minutes=48),
                                     dict(history()[0], teamId='130579', minutes=5)]
        self.assertEqual(base, make_features(contaminated, changed))

    def test_unknowns_do_not_become_healthy_or_context_zeros(self):
        example = make_features(history(), target())
        self.assertFalse(example['coverage']['context'])
        self.assertFalse(example['coverage']['injuryTeam'])
        self.assertIsNone(example['playerStatus'])
        self.assertFalse(any(k.startswith('I.') for k in example['features']))

    def test_archived_absent_teammate_role_weights_are_model_inputs(self):
        class Injuries:
            def features_for(self, row, context_index=None):
                return {'values': {'teamOutCount': 2}, 'features': {
                    'injury_teammate_prior_minutes_out': 62,
                    'injury_teammate_prior_3pa_out': 14},
                    'availability': {'teamReportKnown': True}}
        example = make_features(history(), target(), injury_index=Injuries())
        self.assertEqual(example['features']['I.teamOutCount'], 2)
        self.assertEqual(example['features']['I.role.injury_teammate_prior_minutes_out'], 62)
        self.assertEqual(example['features']['I.role.injury_teammate_prior_3pa_out'], 14)

    def test_training_feature_selection_ignores_all_missing_columns(self):
        rows = [{'features': {'M.minutes_mean_5': 30, 'C.pace': 100, 'I.out': None}}]
        self.assertEqual(feature_names(rows, 'minutes'), ['M.minutes_mean_5'])
        self.assertNotIn('I.out', feature_names(rows, 'injury_context'))

    def test_context_minutes_correction_is_training_only_and_serializable(self):
        import json
        rows = []
        for i in range(40):
            row = make_features(history(), target())
            row['features']['C.rest'] = i % 2
            row.update(targetMinutes=25+8*(i%2), targetAttempts=6, actual=2, day='2024-11-15')
            rows.append(row)
        fitted = json.loads(json.dumps(fit_bundle(rows, 'minutes_context', 10)))
        example = deepcopy(rows[0])
        before = predict_bundle(fitted, example)
        example.update(targetMinutes=99, targetAttempts=45, actual=30)
        self.assertEqual(before, predict_bundle(fitted, example))
        self.assertGreater(predict_bundle(fitted, rows[1])['expectedMinutes'], before['expectedMinutes'])
        self.assertEqual(predict_bundle(fitted, example, minutes_override=34)['expectedMinutes'], 34)
        self.assertFalse(before['validated'])


if __name__ == '__main__':
    unittest.main()
