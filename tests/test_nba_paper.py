import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from nba.paper import PaperLedger

ET = ZoneInfo('America/New_York')


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'paper.sqlite3'
        self.ledger = PaperLedger(self.path)
        self.now = datetime.now(timezone.utc)
        self.start = self.now + timedelta(hours=1)
        self.after = self.start + timedelta(hours=4)
        self.day = self.start.astimezone(ET).date()
        self.season = self.day.year + (self.day.month >= 9)
        self.row = {
            'gameId': '1', 'playerId': '2', 'modelId': 'test', 'date': self.day.isoformat(),
            'season': self.season, 'observedAt': self.now.isoformat(),
            'gameStart': self.start.isoformat(),
            'prediction': {'expectedThrees': 2, 'featureThroughDate': (self.day-timedelta(days=1)).isoformat()},
            'thresholds': [{'line': 2.5, 'overProbability': .4}],
        }
        self.actual = {
            'id': '1', 'playerId': '2', 'date': self.start.isoformat(), 'season': self.season,
            'minutes': 30., 'fg3m': 3, 'fg3a': 7, 'result': 'W',
            'source': {'fetchedAt': (self.start+timedelta(hours=3)).isoformat()},
        }

    def tearDown(self):
        self.tmp.cleanup()

    def pending(self):
        return self.ledger.pending((self.day+timedelta(days=1)).isoformat())

    def settle(self, forecast_id, actual):
        with patch('nba.paper.datetime') as clock:
            clock.now.return_value = self.after
            return self.ledger.settle(forecast_id, actual)

    def pair(self):
        features = {'M.minutes_mean_5': 30., 'I.teamOutCount': 1.}
        fingerprint = hashlib.sha256(json.dumps(features, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        common = {**copy.deepcopy(self.row), 'modelVersion': 'v1',
                  'experimentRunId': 'fixture-run-1', 'features': features,
                  'featuresFingerprint': fingerprint,
                  'modelConfig': {'experimentVersion': 'v1', 'active': False}}
        reference = {**copy.deepcopy(common), 'modelId': 'contextual_reference'}
        candidate = {**copy.deepcopy(common), 'modelId': 'contextual_shadow'}
        candidate['prediction']['expectedThrees'] = 2.5
        return reference, candidate

    def test_forecasts_are_immutable_when_repeated(self):
        self.assertIs(self.ledger.record(self.row), True)
        self.row['prediction']['expectedThrees'] = 99
        self.assertIs(self.ledger.record(self.row), False)
        self.assertEqual(self.pending()[0][1]['prediction']['expectedThrees'], 2)

    def test_after_tipoff_future_observation_and_future_features_are_rejected(self):
        variants = []
        after_tip = copy.deepcopy(self.row)
        after_tip['gameStart'] = after_tip['observedAt']
        variants.append(after_tip)
        future_observation = copy.deepcopy(self.row)
        future_observation['observedAt'] = (self.now+timedelta(minutes=10)).isoformat()
        variants.append(future_observation)
        future_features = copy.deepcopy(self.row)
        future_features['prediction']['featureThroughDate'] = self.day.isoformat()
        variants.append(future_features)
        for row in variants:
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.ledger.record(row)

    def test_backdated_insertion_after_real_tipoff_is_rejected(self):
        self.row['observedAt'] = (self.now-timedelta(hours=2)).isoformat()
        self.row['gameStart'] = (self.now-timedelta(hours=1)).isoformat()
        with self.assertRaises(ValueError):
            self.ledger.record(self.row)

    def test_settlement_before_scheduled_tipoff_is_rejected(self):
        self.ledger.record(self.row)
        forecast_id = self.pending()[0][0]
        with self.assertRaises(ValueError):
            self.ledger.settle(forecast_id, self.actual)
        self.assertEqual(self.ledger.summary()['gradedAppearances'], 0)

    def test_missing_outcome_never_becomes_zero_or_loss(self):
        self.ledger.record(self.row)
        forecast_id = self.pending()[0][0]
        self.settle(forecast_id, None)
        self.assertEqual(self.ledger.summary()['gradedAppearances'], 0)
        self.assertIsNone(self.ledger.summary()['brier'])
        self.assertEqual(len(self.pending()), 1)
        self.settle(forecast_id, self.actual)
        result = self.ledger.summary()
        self.assertEqual(result['gradedAppearances'], 1)
        self.assertEqual(result['mae'], 1)
        self.assertAlmostEqual(result['brier'], .36)

    def test_outcome_identity_date_and_optional_season_must_match(self):
        self.ledger.record(self.row)
        forecast_id = self.pending()[0][0]
        variants = [dict(self.actual, id='other-game'), dict(self.actual, playerId='other-player'),
                    dict(self.actual, date=(self.start+timedelta(days=1)).isoformat()),
                    dict(self.actual, season=self.season+1)]
        for actual in variants:
            with self.subTest(actual=actual), self.assertRaises(ValueError):
                self.settle(forecast_id, actual)
            self.assertEqual(self.ledger.summary()['gradedForecasts'], 0)
        without_optional_season = copy.deepcopy(self.actual)
        without_optional_season.pop('season')
        self.settle(forecast_id, without_optional_season)
        self.assertEqual(self.ledger.summary()['gradedForecasts'], 1)

    def test_dnp_nonpositive_minutes_and_explicit_incomplete_outcomes_rejected(self):
        self.ledger.record(self.row)
        forecast_id = self.pending()[0][0]
        variants = [dict(self.actual, minutes=value) for value in (0, -1, None, float('nan'))]
        variants += [dict(self.actual, didNotPlay=True), dict(self.actual, completed=False),
                     dict(self.actual, status={'type': {'completed': False}}),
                     dict(self.actual, state='in'), dict(self.actual, result='LIVE')]
        for actual in variants:
            with self.subTest(actual=actual), self.assertRaises(ValueError):
                self.settle(forecast_id, actual)
        self.assertEqual(self.ledger.summary()['gradedForecasts'], 0)

    def test_malformed_three_point_counts_rejected(self):
        self.ledger.record(self.row)
        forecast_id = self.pending()[0][0]
        for made, attempts in [(-1, 4), (1.5, 4), (2, 1), (2, -1), (2, 4.5),
                               (True, 4), (2, None), (float('nan'), 4), (2, float('inf'))]:
            with self.subTest(made=made, attempts=attempts), self.assertRaises(ValueError):
                self.settle(forecast_id, dict(self.actual, fg3m=made, fg3a=attempts))
        self.assertEqual(self.ledger.summary()['gradedForecasts'], 0)

    def test_valid_numeric_strings_are_normalized_before_summary(self):
        self.ledger.record(self.row)
        forecast_id = self.pending()[0][0]
        self.settle(forecast_id, dict(self.actual, minutes='30.5', fg3m='3', fg3a='7'))
        self.assertEqual(self.ledger.summary()['mae'], 1)
        with sqlite3.connect(self.path) as db:
            saved = json.loads(db.execute('SELECT payload FROM outcomes WHERE forecast_id=?', (forecast_id,)).fetchone()[0])
        self.assertEqual(saved['minutes'], 30.5)
        self.assertIsInstance(saved['fg3m'], int)

    def test_graded_outcome_cannot_be_silently_replaced(self):
        self.ledger.record(self.row)
        forecast_id = self.pending()[0][0]
        self.assertTrue(self.settle(forecast_id, self.actual))
        self.assertFalse(self.settle(forecast_id, dict(self.actual, fg3m=0)))
        self.assertEqual(self.ledger.summary()['mae'], 1)

    def test_missing_pretipoff_or_future_outcome_receipts_rejected(self):
        self.ledger.record(self.row)
        forecast_id = self.pending()[0][0]
        sources = [{}, {'fetchedAt': 'not-a-timestamp'},
                   {'fetchedAt': (self.start-timedelta(seconds=1)).isoformat()},
                   {'fetchedAt': (self.after+timedelta(seconds=1)).isoformat()}]
        for source in sources:
            with self.subTest(source=source), self.assertRaises(ValueError):
                self.settle(forecast_id, dict(self.actual, source=source))
        self.assertEqual(self.ledger.summary()['gradedForecasts'], 0)

    def test_multiple_models_do_not_pool_or_double_count_appearances(self):
        self.ledger.record(self.row)
        other = copy.deepcopy(self.row)
        other['modelId'] = 'challenger'
        other['prediction']['expectedThrees'] = 4
        self.ledger.record(other)
        for forecast_id, _ in self.pending():
            self.settle(forecast_id, dict(self.actual, fg3m=2))
        result = self.ledger.summary()
        self.assertEqual(result['gradedAppearances'], 1)
        self.assertEqual(result['gradedForecasts'], 2)
        self.assertIsNone(result['mae'])
        self.assertEqual(self.ledger.summary('test')['mae'], 0)
        self.assertEqual(self.ledger.summary('challenger')['mae'], 2)

    def test_shadow_reference_stages_only_then_matching_candidate_inserts_two(self):
        reference, candidate = self.pair()
        self.assertEqual(self.ledger.record(reference), 0)
        self.assertEqual(self.ledger.summary()['forecasts'], 0)
        self.assertEqual(PaperLedger(self.path).pending('2999-01-01'), [])
        self.assertEqual(self.ledger.record(candidate), 2)
        self.assertEqual(self.ledger.summary()['forecasts'], 2)
        for forecast_id, _ in self.pending():
            self.settle(forecast_id, self.actual)
        comparison = self.ledger.summary()['pairedShadow']['v1']
        self.assertEqual(comparison['appearances'], 1)
        self.assertFalse(comparison['deploymentAllowed'])

    def test_shadow_snapshot_mismatches_leave_no_partial_pair(self):
        for field, value in [('observedAt', (self.now-timedelta(seconds=1)).isoformat()),
                             ('featuresFingerprint', 'wrong-fingerprint'),
                             ('experimentRunId', 'different-run'),
                             ('features', {'M.minutes_mean_5': 99.}), ('modelVersion', 'v2')]:
            with self.subTest(field=field):
                ledger = PaperLedger(Path(self.tmp.name)/(field+'.sqlite3'))
                reference, candidate = self.pair()
                self.assertEqual(ledger.record(reference), 0)
                candidate[field] = value
                with self.assertRaises(ValueError):
                    ledger.record(candidate)
                self.assertEqual(ledger.summary()['forecasts'], 0)

    def test_shadow_candidate_without_reference_is_rejected(self):
        _, candidate = self.pair()
        with self.assertRaises(ValueError):
            self.ledger.record(candidate)
        self.assertEqual(self.ledger.summary()['forecasts'], 0)

    def test_shadow_candidate_received_after_tipoff_cannot_leave_orphan(self):
        reference, candidate = self.pair()
        self.assertEqual(self.ledger.record(reference), 0)
        with patch('nba.paper.datetime') as clock:
            clock.now.return_value = self.after
            with self.assertRaises(ValueError):
                self.ledger.record(candidate)
        self.assertEqual(self.ledger.summary()['forecasts'], 0)

    def test_existing_complete_shadow_pair_is_immutable(self):
        reference, candidate = self.pair()
        self.ledger.record(reference)
        self.ledger.record(candidate)
        reference['prediction']['expectedThrees'] = 99
        candidate['prediction']['expectedThrees'] = 100
        self.assertEqual(self.ledger.record(reference), 0)
        self.assertEqual(self.ledger.record(candidate), 0)
        predictions = {r['modelId']: r['prediction']['expectedThrees'] for _, r in self.pending()}
        self.assertEqual(predictions, {'contextual_reference': 2, 'contextual_shadow': 2.5})

    def test_legacy_orphan_cannot_join_a_different_snapshot(self):
        reference, candidate = self.pair()
        orphan = copy.deepcopy(reference)
        orphan['observedAt'] = (self.now-timedelta(minutes=2)).isoformat()
        db = self.ledger.connect()
        try:
            with db:
                db.execute('INSERT INTO forecasts(game_id,player_id,model_id,game_date,game_start,observed_at,payload) VALUES(?,?,?,?,?,?,?)',
                           (orphan['gameId'], orphan['playerId'], 'contextual_reference@v1',
                            orphan['date'], orphan['gameStart'], orphan['observedAt'], json.dumps(orphan)))
        finally:
            db.close()
        with self.assertRaises(ValueError):
            self.ledger.record(reference)
            self.ledger.record(candidate)
        rows = self.pending()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1]['observedAt'], orphan['observedAt'])

    def test_second_pair_insert_failure_rolls_back_both_rows(self):
        reference, candidate = self.pair()
        db = self.ledger.connect()
        try:
            with db:
                db.execute("CREATE TRIGGER fail_candidate BEFORE INSERT ON forecasts WHEN NEW.model_id LIKE 'contextual_shadow@%' BEGIN SELECT RAISE(ABORT, 'fixture insert failure'); END")
        finally:
            db.close()
        self.assertEqual(self.ledger.record(reference), 0)
        with self.assertRaises(sqlite3.IntegrityError):
            self.ledger.record(candidate)
        self.assertEqual(self.ledger.summary()['forecasts'], 0)

    def test_corrupt_saved_snapshot_or_different_actual_cannot_count_as_independent_pair(self):
        for corruption in ('snapshot', 'actual'):
            with self.subTest(corruption=corruption):
                ledger = PaperLedger(Path(self.tmp.name)/(corruption+'-summary.sqlite3'))
                reference, candidate = self.pair()
                ledger.record(reference)
                ledger.record(candidate)
                saved = ledger.pending('2999-01-01')
                with patch('nba.paper.datetime') as clock:
                    clock.now.return_value = self.after
                    for forecast_id, _ in saved:
                        ledger.settle(forecast_id, self.actual)
                candidate_id = next(fid for fid, row in saved if row['modelId']=='contextual_shadow')
                db = ledger.connect()
                try:
                    with db:
                        if corruption=='snapshot':
                            candidate['featuresFingerprint'] = 'corrupt-fingerprint'
                            db.execute('UPDATE forecasts SET payload=? WHERE id=?', (json.dumps(candidate), candidate_id))
                        else:
                            db.execute('UPDATE outcomes SET payload=? WHERE forecast_id=?',
                                       (json.dumps(dict(self.actual, fg3m=4)), candidate_id))
                finally:
                    db.close()
                result = ledger.summary()
                self.assertEqual(result['pairedShadow'], {})
                self.assertEqual(result['invalidShadowPairs'], 1)


if __name__ == '__main__':
    unittest.main()
