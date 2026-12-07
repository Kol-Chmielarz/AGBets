import unittest

from nfl.model_v4 import (
    anchored_prior,
    calibrated_prop_probabilities,
    fit_variance_curve,
    forecast_v4,
    sigma_for_mean,
)


class NflModelV4Tests(unittest.TestCase):
    def test_anchored_prior_shrinks_early_season_toward_prior_season(self):
        hist = [
            {"season": 2025, "stats": {"rushing_yards": 90.0}},
            {"season": 2025, "stats": {"rushing_yards": 85.0}},
            {"season": 2025, "stats": {"rushing_yards": 95.0}},
            {"season": 2025, "stats": {"rushing_yards": 90.0}},
            {"season": 2026, "stats": {"rushing_yards": 20.0}},
        ]
        val = anchored_prior(hist, "rushing_yards", 2026, k0=4.0)
        # Should NOT collapse to 20 after 1 bad game!
        self.assertGreater(val, 70.0)
        self.assertLess(val, 92.0)

    def test_heteroscedastic_variance_scales_with_mean(self):
        preds = [20.0, 25.0, 30.0, 80.0, 90.0, 100.0] * 10
        actuals = [15.0, 30.0, 22.0, 45.0, 125.0, 60.0] * 10
        vm = fit_variance_curve(preds, actuals, "rushing_yards")
        self.assertGreater(sigma_for_mean(90.0, vm), sigma_for_mean(20.0, vm))

    def test_gamma_and_nb_and_scaled_empirical_probabilities_are_valid(self):
        vm = {"gamma": 0.5, "c0": 3.5, "floor": 12.0, "bias": 0.0, "z_residuals": [-1.2, -0.5, 0.0, 0.5, 1.3]}
        for fam in ("scaled_empirical", "gamma"):
            p = calibrated_prop_probabilities(70.0, 70.5, vm, family=fam)
            self.assertAlmostEqual(p["over_probability"] + p["under_probability"] + p["push_probability"], 1.0, places=5)
            self.assertGreater(p["over_probability"], 0.25)
            self.assertLess(p["over_probability"], 0.75)

        vm_cnt = {"gamma": 0.5, "c0": 0.9, "floor": 1.0, "bias": 0.0, "z_residuals": [-1.0, 0.0, 1.0]}
        p_nb = calibrated_prop_probabilities(5.0, 4.5, vm_cnt, family="negative_binomial")
        self.assertAlmostEqual(p_nb["over_probability"] + p_nb["under_probability"] + p_nb["push_probability"], 1.0, places=5)
        self.assertGreater(p_nb["over_probability"], 0.45)

        p_int = calibrated_prop_probabilities(5.0, 5.0, vm_cnt, family="negative_binomial")
        self.assertGreater(p_int["push_probability"], 0.05)

        p_neg = calibrated_prop_probabilities(5.0, -0.5, vm_cnt, family="negative_binomial")
        self.assertEqual(p_neg["over_probability"], 1.0)
        self.assertEqual(p_neg["under_probability"], 0.0)
        self.assertEqual(p_neg["push_probability"], 0.0)

    def test_forecast_v4_withholds_when_trained_through_reaches_game_date(self):
        dataset = {
            "games": {
                "2026_12_KC_BUF": {
                    "game_id": "2026_12_KC_BUF",
                    "espn": "401873001",
                    "gameday": "2026-11-26",
                    "home_team": "BUF",
                    "away_team": "KC",
                    "season": "2026",
                    "week": "12",
                }
            },
            "player_ids": {"00-1": {"team": "KC"}},
            "rows": [],
            "team_plays": {},
        }
        artifact = {"trained_through": "2026-11-30", "markets": {"receptions": {"method": "v4_ridge@0.5"}}}
        resp = forecast_v4("00-1", "receptions", "401873001", team="KC", dataset=dataset, artifact=artifact)
        self.assertFalse(resp["available"])
        self.assertTrue(any("trained_through" in n for n in resp["notes"]))

    def test_anchored_prior_weights_same_qb_and_downweights_relief(self):
        from nfl.model_v4 import anchored_prior

        wr_hist = [
            {"season": 2026, "game_qb_id": "qb_starter", "stats": {"receptions": 8.0}},
            {"season": 2026, "game_qb_id": "qb_starter", "stats": {"receptions": 8.0}},
            {"season": 2026, "game_qb_id": "qb_backup", "stats": {"receptions": 2.0}},
            {"season": 2026, "game_qb_id": "qb_backup", "stats": {"receptions": 2.0}},
        ]
        p_starter = anchored_prior(wr_hist, "receptions", 2026, market="receptions", target_qb_id="qb_starter", target_qb_is_backup=False)
        p_backup = anchored_prior(wr_hist, "receptions", 2026, market="receptions", target_qb_id="qb_backup", target_qb_is_backup=True)
        self.assertGreater(p_starter, 5.5)
        self.assertLess(p_backup, 4.0)

        qb_hist = [
            {"season": 2026, "qb_is_primary_passer": False, "stats": {"completions": 2.0, "passing_attempts": 4.0}},
            {"season": 2026, "qb_is_primary_passer": True, "stats": {"completions": 20.0, "passing_attempts": 30.0}},
            {"season": 2026, "qb_is_primary_passer": True, "stats": {"completions": 22.0, "passing_attempts": 32.0}},
        ]
        p_qb_w = anchored_prior(qb_hist, "completions", 2026, market="completions", target_qb_id="qb1")
        p_qb_unw = anchored_prior(qb_hist, "completions", 2026)
        self.assertGreater(p_qb_w, p_qb_unw + 2.0)


if __name__ == "__main__":
    unittest.main()
