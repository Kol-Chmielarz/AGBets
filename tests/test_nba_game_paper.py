import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from nba.game_paper import GameLedger


class GamePaperTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = GameLedger(Path(self.tmp.name)/'games.sqlite3')
        self.now = datetime.now(timezone.utc)
        self.start = self.now+timedelta(hours=1)
        self.after = self.start+timedelta(hours=4)
        self.day = self.start.astimezone(ZoneInfo('America/New_York')).date()
        self.season = self.day.year+(self.day.month>=9)
        self.game = {'id': 'test', 'date': self.start.isoformat(), 'season': self.season,
                     'home': {'id': '1'}, 'away': {'id': '2'}}
        self.pred = {'available': True, 'observedAt': self.now.isoformat(), 'version': 'v1',
                     'featureThroughDate': (self.day-timedelta(days=1)).isoformat(),
                     'baseline': {'margin': 3, 'total': 220}, 'experimental': {'margin': 4, 'total': 221}}
        self.actual = {'id': 'test', 'date': self.start.isoformat(), 'season': self.season,
                       'completed': True, 'countsTowardRegularSeason': True,
                       'home': {'id': '1', 'points': 110}, 'away': {'id': '2', 'points': 108},
                       'sourceFetchedAt': (self.start+timedelta(hours=3)).isoformat()}

    def tearDown(self):
        self.tmp.cleanup()

    def settle(self, records):
        with patch('nba.game_paper.datetime') as clock:
            clock.now.return_value = self.after
            return self.ledger.settle(records)

    def test_actual_receipt_and_feature_cutoff_are_enforced(self):
        game = copy.deepcopy(self.game)
        game['date'] = (self.now-timedelta(seconds=1)).isoformat()
        with self.assertRaises(ValueError):
            self.ledger.record(game, self.pred)
        for changed in [{'featureThroughDate': self.day.isoformat()},
                        {'observedAt': (self.now+timedelta(minutes=1)).isoformat()},
                        {'available': False}]:
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                self.ledger.record(self.game, {**self.pred, **changed})

    def test_immutable_pairs_missing_outcomes_and_completed_grading_once(self):
        self.assertTrue(self.ledger.record(self.game, self.pred))
        self.pred['baseline']['margin'] = 99
        self.assertFalse(self.ledger.record(self.game, self.pred))
        self.assertEqual(self.settle([]), 0)
        self.assertEqual(self.ledger.settle([self.actual]), 0)
        self.assertEqual(self.settle([self.actual]), 1)
        self.assertEqual(self.settle([self.actual]), 0)
        metrics = self.ledger.summary()['byVersion']['v1']['metrics']
        self.assertEqual(metrics['margin'], {'baselineMae': 1, 'experimentalMae': 2})
        self.assertEqual(metrics['total'], {'baselineMae': 2, 'experimentalMae': 3})

    def test_missing_or_false_completion_does_not_grade(self):
        self.ledger.record(self.game, self.pred)
        missing = copy.deepcopy(self.actual)
        missing.pop('completed')
        for actual in [missing, dict(self.actual, completed=False), dict(self.actual, completed='true')]:
            with self.subTest(actual=actual):
                self.assertEqual(self.settle([actual]), 0)
        self.assertEqual(self.ledger.summary()['gradedGames'], 0)

    def test_wrong_game_team_date_or_optional_season_does_not_grade(self):
        self.ledger.record(self.game, self.pred)
        variants = [dict(self.actual, id='other'),
                    dict(self.actual, home={'id': '3', 'points': 110}),
                    dict(self.actual, away={'id': '3', 'points': 108}),
                    dict(self.actual, date=(self.start+timedelta(days=1)).isoformat()),
                    dict(self.actual, season=self.season+1),
                    dict(self.actual, countsTowardRegularSeason=False)]
        for actual in variants:
            with self.subTest(actual=actual):
                self.assertEqual(self.settle([actual]), 0)
        self.assertEqual(self.ledger.summary()['gradedGames'], 0)
        valid = copy.deepcopy(self.actual)
        valid.pop('season')
        self.assertEqual(self.settle([valid]), 1)

    def test_missing_pretipoff_or_future_source_receipt_does_not_grade(self):
        self.ledger.record(self.game, self.pred)
        for fetched in [None, 'invalid', (self.start-timedelta(seconds=1)).isoformat(),
                        (self.after+timedelta(seconds=1)).isoformat()]:
            with self.subTest(fetched=fetched):
                self.assertEqual(self.settle([dict(self.actual, sourceFetchedAt=fetched)]), 0)
        self.assertEqual(self.ledger.summary()['gradedGames'], 0)

    def test_source_receipt_must_follow_tipoff_but_can_equal_grading_time(self):
        for index, (fetched, expected) in enumerate([(self.start, 0), (self.after, 1)]):
            with self.subTest(fetched=fetched):
                ledger = GameLedger(Path(self.tmp.name)/f'boundary-{index}.sqlite3')
                ledger.record(self.game, self.pred)
                with patch('nba.game_paper.datetime') as clock:
                    clock.now.return_value = self.after
                    self.assertEqual(ledger.settle([dict(self.actual, sourceFetchedAt=fetched.isoformat())]), expected)

    def test_equivalent_timestamp_timezones_match_the_same_eastern_game_day(self):
        self.ledger.record(self.game, self.pred)
        actual = dict(self.actual, date=self.start.astimezone(timezone(timedelta(hours=13))).isoformat())
        self.assertEqual(self.settle([actual]), 1)

    def test_versions_do_not_double_count_unique_completed_games(self):
        self.ledger.record(self.game, self.pred)
        self.pred['version'] = 'v2'
        self.ledger.record(self.game, self.pred)
        self.assertEqual(self.settle([self.actual]), 2)
        summary = self.ledger.summary()
        self.assertEqual(summary['gradedGames'], 1)
        self.assertEqual(summary['gradedForecastPairs'], 2)
        self.assertEqual(len(summary['byVersion']), 2)


if __name__ == '__main__':
    unittest.main()
