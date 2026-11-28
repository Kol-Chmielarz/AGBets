from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from nba.experimental import frozen_bundle, research_context


class ExperimentalTests(unittest.TestCase):
    def test_changed_inference_dependency_withholds_frozen_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'nba').mkdir()
            source = root/'nba/models.py'
            source.write_text('original')
            model = root/'data/experiments/context-v2/selected-model.json'
            model.parent.mkdir(parents=True)
            model.write_text(json.dumps({'codeHashes': {'models.py': hashlib.sha256(source.read_bytes()).hexdigest()}}))
            bundle = frozen_bundle(root)
            self.assertIsNotNone(bundle)
            self.assertNotIn('_implementationChanged', bundle)
            source.write_text('modified')
            changed_bundle = frozen_bundle(root)
            self.assertEqual(changed_bundle['_implementationChanged'], ['models.py'])

    def test_missing_fingerprints_are_not_trusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = Path(tmp)/'data/experiments/context-v2/selected-model.json'
            model.parent.mkdir(parents=True)
            model.write_text('{}')
            with self.assertRaisesRegex(ValueError, 'fingerprints'):
                frozen_bundle(tmp)

    def test_live_comparison_withheld_after_tipoff_and_on_future_day(self):
        now = datetime.now(timezone.utc)
        result = research_context([], {'date': (now-timedelta(seconds=1)).isoformat()}, observed_at=now)
        self.assertFalse(result['available'])
        self.assertIn('started', result['warnings'][0])
        result = research_context([], {'date': (now+timedelta(days=2)).isoformat()}, observed_at=now)
        self.assertFalse(result['available'])
        self.assertIn('today', result['warnings'][0])
