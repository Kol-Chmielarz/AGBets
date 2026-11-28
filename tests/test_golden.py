import json
from pathlib import Path
import unittest

from nba.analytics import analyze
from nba.context_experiment import predict_bundle
from nba.game_experiment import TARGETS, predict_model
from nba.models import CANDIDATES, market_probabilities, predict

FIXTURE = Path(__file__).resolve().parent / "fixtures/golden.json"


class GoldenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.golden = json.loads(FIXTURE.read_text())

    def _assert_close_tree(self, expected, actual, path="root"):
        if isinstance(expected, dict):
            self.assertIsInstance(actual, dict, msg=path)
            for key, exp_val in expected.items():
                self.assertIn(key, actual, msg=f"{path}.{key}")
                self._assert_close_tree(exp_val, actual[key], f"{path}.{key}")
        elif isinstance(expected, list):
            self.assertIsInstance(actual, list, msg=path)
            self.assertEqual(len(expected), len(actual), msg=path)
            for i, (exp_item, act_item) in enumerate(zip(expected, actual)):
                self._assert_close_tree(exp_item, act_item, f"{path}[{i}]")
        elif isinstance(expected, float):
            self.assertIsInstance(actual, (int, float), msg=path)
            self.assertAlmostEqual(expected, actual, delta=1e-9, msg=path)
        else:
            self.assertEqual(expected, actual, msg=path)

    def test_base_models_and_analyze_match_golden(self):
        lines = self.golden["lines"]
        for case in self.golden["baseCases"]:
            history = case["history"]
            for cfg in CANDIDATES:
                expected_cfg = case["candidates"][cfg.id]
                pred = predict(history, cfg)
                self._assert_close_tree(expected_cfg["prediction"], pred, f"{case['playerId']}.{cfg.id}.pred")
                for line in lines:
                    probs = market_probabilities(pred, line)
                    self._assert_close_tree(
                        expected_cfg["probabilities"][str(line)],
                        probs,
                        f"{case['playerId']}.{cfg.id}.p({line})",
                    )
            actual_analyze = analyze(history, 2.5, -110)
            actual_analyze.pop("eligibleGames", None)
            self._assert_close_tree(case["analyze"], actual_analyze, f"{case['playerId']}.analyze")

    def test_context_v2_bundle_matches_golden(self):
        bundle = self.golden["contextV2"]["bundle"]
        for case in self.golden["contextV2"]["cases"]:
            actual = predict_bundle(bundle, case["example"])
            self._assert_close_tree(case["prediction"], actual, f"contextV2.{case['playerId']}.{case['gameId']}")

    def test_game_v1_bundle_matches_golden(self):
        bundle = self.golden["gameV1"]["bundle"]
        for case in self.golden["gameV1"]["cases"]:
            for target in TARGETS:
                actual = predict_model(bundle["models"][target], case["example"])
                self.assertAlmostEqual(case["predictions"][target], actual, delta=1e-9)
