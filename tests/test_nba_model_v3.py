import unittest

from nba.model_v3 import ewma_minutes, predict_v3, prior_season_stats


class ModelV3Tests(unittest.TestCase):
    def test_ewma_minutes_half_life_5_weights(self):
        # Most recent index 0 has weight 1.0; index 5 has weight 0.5
        rows = [{"minutes": 40.0}] + [{"minutes": 20.0}] * 4 + [{"minutes": 20.0}]
        expected = (40.0 + sum((0.5 ** (i / 5.0)) * 20.0 for i in range(1, 6))) / sum(0.5 ** (i / 5.0) for i in range(6))
        self.assertAlmostEqual(ewma_minutes(rows), expected)

    def test_prior_season_weights_and_fallback(self):
        prior_map = {
            2025: [{"minutes": 100.0, "fg3a": 20.0, "fg3m": 8.0}],
            2024: [{"minutes": 100.0, "fg3a": 10.0, "fg3m": 2.0}],
        }
        stats = prior_season_stats(prior_map, 2026)
        self.assertTrue(stats["hasPriorSeason"])
        # s-1 weight 1.0, s-2 weight 0.5 -> (20 + 5) / (100 + 50) = 25/150
        self.assertAlmostEqual(stats["priorRate"], 25.0 / 150.0)
        # makes: 8 + 1 = 9, attempts: 20 + 5 = 25 -> (9 + 36) / (25 + 100) = 45 / 125
        self.assertAlmostEqual(stats["priorCenter"], 45.0 / 125.0)

        empty = prior_season_stats({}, 2026)
        self.assertFalse(empty["hasPriorSeason"])
        self.assertIsNone(empty["priorRate"])
        self.assertAlmostEqual(empty["priorCenter"], 0.36)

    def test_predict_v3_requires_five_appearances_and_blends_priors(self):
        hist = [
            {"id": str(i), "day": f"2025-11-{i + 1:02d}", "minutes": 30.0, "fg3a": 6.0, "fg3m": 3.0}
            for i in range(4)
        ]
        self.assertIsNone(predict_v3(hist, {}, 2026))
        hist.append({"id": "5", "day": "2025-11-05", "minutes": 30.0, "fg3a": 6.0, "fg3m": 3.0})
        prior_map = {2025: [{"minutes": 1000.0, "fg3a": 100.0, "fg3m": 40.0}]}
        pred = predict_v3(hist, prior_map, 2026, m0=150.0, p0=250.0, dist=10)
        self.assertEqual(pred["distribution"], "negative_binomial")
        self.assertEqual(pred["dispersion"], 10.0)
        self.assertAlmostEqual(pred["expectedMinutes"], 30.0)
        # current: 30/150 = 0.20, prior: 100/1000 = 0.10 -> (30 + 150*0.1)/(150+150) = 45/300 = 0.15
        self.assertAlmostEqual(pred["attemptsPerMinute"], 0.15)
        # prior_center = (40 + 36) / (100 + 100) = 0.38; current: 15/30 -> (15 + 250*0.38)/(30+250) = 110/280
        self.assertAlmostEqual(pred["shootingPct"], 110.0 / 280.0)
        self.assertAlmostEqual(pred["expectedThrees"], 30.0 * 0.15 * (110.0 / 280.0))


if __name__ == "__main__":
    unittest.main()
