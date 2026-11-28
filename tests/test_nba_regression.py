import json
import math
import unittest
from nba.regression import fit_transformer, transform, fit_poisson, fit_binomial, predict_glm


class RegressionTests(unittest.TestCase):
    def test_training_only_scaling_and_missing_indicators(self):
        fitted = fit_transformer([{'x': 1}, {'x': 3}, {'x': None}], ['x'])
        before = json.dumps(fitted)
        out = transform([{'x': 2000}, {'x': None}], fitted)
        self.assertEqual(fitted['means'], [2])
        self.assertEqual(out[1].tolist(), [1, 0, 1])
        self.assertEqual(json.dumps(fitted), before)

    def test_poisson_exposure_learns_rate_and_serializes(self):
        rows = [{'x': i % 2} for i in range(100)]
        minutes = [20 + i % 2 * 10 for i in range(100)]
        targets = [m * .2 for m in minutes]
        model = fit_poisson(rows, targets, ['x'], alpha=10, exposures=minutes)
        restored = json.loads(json.dumps(model))
        self.assertAlmostEqual(predict_glm(restored, {'x': 0}, exposure=30), 6, places=4)
        self.assertAlmostEqual(predict_glm(restored, {'x': 1}, exposure=15), 3, places=4)

    def test_binomial_offset_and_probability_bounds(self):
        rows = [{'x': 0} for _ in range(50)]
        model = fit_binomial(rows, [3] * 50, [10] * 50, ['x'], base_probabilities=[.3] * 50)
        self.assertAlmostEqual(predict_glm(model, {'x': 0}, base_probability=.3), .3, places=5)
        self.assertTrue(0 < predict_glm(model, {'x': 500}, base_probability=.9) < 1)
        with self.assertRaises(ValueError):
            predict_glm(model, {'x': 0})

    def test_exposure_added_before_numerical_clipping(self):
        rows = [{'x': 0}] * 30
        model = fit_poisson(rows, [50] * 30, ['x'], exposures=[math.exp(20)] * 30)
        self.assertAlmostEqual(predict_glm(model, {'x': 0}, exposure=math.exp(20)), 50, places=3)
        self.assertTrue(math.isfinite(predict_glm(model, {'x': 0}, exposure=1e308)))
        self.assertEqual(predict_glm(model, {'x': 0}, exposure=0), 0)
        self.assertAlmostEqual(predict_glm(model, {'x': 0}, exposure='30'), predict_glm(model, {'x': 0}, exposure=30))

    def test_invalid_training_data_rejected(self):
        rows = [{'x': 1}] * 20
        with self.assertRaises(ValueError):
            fit_poisson(rows, [2] * 20, ['x'], exposures=[0] * 20)
        with self.assertRaises(ValueError):
            fit_binomial(rows, [3] * 20, [2] * 20, ['x'])
        with self.assertRaises(ValueError):
            fit_transformer(rows, ['x', 'x'])


if __name__ == '__main__':
    unittest.main()
