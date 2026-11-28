import fcntl
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nba.review import review


class ReviewTests(unittest.TestCase):
    def test_overlapping_review_is_rejected_before_collection(self):
        with tempfile.TemporaryDirectory() as tmp, patch('nba.review.ROOT', Path(tmp)):
            lock = Path(tmp)/'data/models/review.lock'
            lock.parent.mkdir(parents=True)
            with lock.open('a') as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                with self.assertRaisesRegex(RuntimeError, 'already running'):
                    review()

    def test_reuse_preserves_original_dataset_and_report_without_rescoring(self):
        with tempfile.TemporaryDirectory() as tmp, patch('nba.review.ROOT', Path(tmp)):
            root = Path(tmp)
            (root/'data/history').mkdir(parents=True)
            (root/'data/backtests').mkdir(parents=True)
            (root/'docs').mkdir()
            frozen = root/'data/history/nba_3pm.json'
            original = json.dumps({'rows': [], 'cohort': {'players': []}})
            frozen.write_text(original)
            report = {'runId': 'unchanged', 'holdoutReused': False, 'selection': {'modelId': 'original'},
                      'decision': {'reason': 'retain'}, 'comparison': {'test': {}},
                      'metrics': {'test': {'baseline': {'appearances': 1, 'brier': .2}, 'candidate': {'brier': .2}}}}
            (root/'data/backtests/latest.json').write_text(json.dumps(report))
            picks = {'bets': [], 'summary': {'counts': {'win': 2, 'loss': 1, 'push': 0, 'pending': 0},
                                          'unitProfit': 100/110}, 'warnings': [], 'updated': 3}
            with patch('nba.review.record_initial_decision', return_value={'id': 'original', 'name': 'Original', 'status': 'Retained'}), \
                    patch('nba.review.backtest', side_effect=AssertionError('Do not repeat exposed test')), \
                    patch('nba.bets.refresh_bets', return_value=picks) as refresh_picks:
                result = review(reuse_history=True, skip_paper=True, reuse_context=True)
            refresh_picks.assert_called_once()
            self.assertEqual(refresh_picks.call_args.kwargs['root'], root)
            self.assertEqual(result['trackedPicks'], picks)
            self.assertIn('2 wins, 1 losses', (root/'docs/NBA-DAILY-REVIEW.md').read_text())
            self.assertEqual(frozen.read_text(), original)
            self.assertEqual(result['reportRunId'], 'unchanged')
            self.assertTrue(result['historicalReportPreserved'])
            self.assertTrue((root/'data/history/nba_3pm_current_clean.json').exists())
