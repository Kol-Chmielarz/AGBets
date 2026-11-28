from dataclasses import asdict
import json
from pathlib import Path
import tempfile
import unittest

from nba.model_registry import active_model, record_initial_decision
from nba.models import ORIGINAL_ID, resolve_config


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.report = {'runId': 'fixture', 'holdoutReused': False,
                       'selection': {'modelId': 'recent_season_blend'},
                       'decision': {'gates': {'sample': True, 'confidence': True},
                                    'recommendation': 'candidate_passes_predeclared_gate', 'reason': 'Fixture only'}}

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_first_unexposed_passing_report_can_promote(self):
        result = record_initial_decision(self.report, self.root)
        self.assertEqual(result['id'], 'recent_season_blend')
        self.report['selection']['modelId'] = 'season_mean'
        self.assertEqual(record_initial_decision(self.report, self.root)['id'], 'recent_season_blend')

    def test_reused_report_cannot_initialize_promotion(self):
        self.report['holdoutReused'] = True
        self.assertEqual(record_initial_decision(self.report, self.root)['id'], ORIGINAL_ID)

    def test_failed_gate_keeps_original(self):
        self.report['decision']['gates']['confidence'] = False
        self.assertEqual(record_initial_decision(self.report, self.root)['id'], ORIGINAL_ID)

    def test_changed_implementation_invalidates_nonoriginal_evidence(self):
        record_initial_decision(self.report, self.root)
        path = self.root / 'data/models/active.json'
        saved = json.loads(path.read_text())
        saved['modelSourceHash'] = 'changed'
        path.write_text(json.dumps(saved))
        self.assertEqual(active_model(self.root)['id'], ORIGINAL_ID)


if __name__ == '__main__':
    unittest.main()
