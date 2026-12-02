import unittest

from nba.model_v3_context import (
    LIVE_BLOWOUT_SLOPE,
    LIVE_OPP_3PA_WEIGHT,
    LIVE_OPP_PCT_WEIGHT,
    apply_context_adjustment,
    compute_context_multipliers,
)


class ModelV3ContextTests(unittest.TestCase):
    def test_verified_live_weights(self):
        self.assertEqual(LIVE_OPP_3PA_WEIGHT, 0.25)
        self.assertEqual(LIVE_OPP_PCT_WEIGHT, 0.0)
        self.assertEqual(LIVE_BLOWOUT_SLOPE, 0.0)

    def test_missing_context_is_strictly_neutral(self):
        pred = {"expectedMinutes": 32.0, "expectedThrees": 2.4, "distribution": "negative_binomial", "dispersion": 10.0}
        adj = apply_context_adjustment(pred)
        self.assertEqual(adj["expectedThrees"], 2.4)
        self.assertEqual(adj["contextMultiplier"], 1.0)
        self.assertFalse(adj["blowoutRisk"])

    def test_opp_3pa_shrinkage_and_clipping_bounds(self):
        opp_mult, blowout_mult, total = compute_context_multipliers(
            expected_minutes=30.0,
            opp_3pa_allowed=45.0,
            league_3pa=37.5,
            w_opp_3pa=0.25,
            blowout_slope=0.0,
        )
        # +20% opponent 3PA * 0.25 = +5% multiplier
        self.assertAlmostEqual(opp_mult, 1.05, places=6)
        self.assertEqual(blowout_mult, 1.0)
        self.assertAlmostEqual(total, 1.05, places=6)

        extreme_high, _, _ = compute_context_multipliers(
            expected_minutes=30.0, opp_3pa_allowed=100.0, league_3pa=37.5, w_opp_3pa=0.5
        )
        self.assertEqual(extreme_high, 1.15)
        extreme_low, _, _ = compute_context_multipliers(
            expected_minutes=30.0, opp_3pa_allowed=5.0, league_3pa=37.5, w_opp_3pa=0.5
        )
        self.assertEqual(extreme_low, 0.85)

    def test_blowout_risk_flag_is_starter_gated_without_skewing_mean(self):
        starter = {"expectedMinutes": 33.0, "expectedThrees": 2.5}
        bench = {"expectedMinutes": 19.0, "expectedThrees": 1.1}

        adj_starter = apply_context_adjustment(starter, opp_3pa_allowed=37.5, league_3pa=37.5, vegas_spread=-12.5)
        self.assertTrue(adj_starter["blowoutRisk"])
        self.assertEqual(adj_starter["blowoutMultiplier"], 1.0)
        self.assertAlmostEqual(adj_starter["expectedThrees"], 2.5, places=6)

        adj_bench = apply_context_adjustment(bench, opp_3pa_allowed=37.5, league_3pa=37.5, vegas_spread=-12.5)
        self.assertFalse(adj_bench["blowoutRisk"])


if __name__ == "__main__":
    unittest.main()
