import unittest

from nfl.game_v2 import (
    calibrated_nfl_game_probs,
    fit_nfl_team_ratings,
    predict_nfl_game_v2,
)


class NflGameV2Tests(unittest.TestCase):
    def test_ratings_enforce_strict_prior_day_and_rank_stronger_team_higher(self):
        games = [
            {"game_id": "g1", "season": 2026, "week": 1, "gameday": "2026-09-10", "home_team": "KC", "away_team": "LV", "home_score": 31.0, "away_score": 13.0},
            {"game_id": "g2", "season": 2026, "week": 2, "gameday": "2026-09-17", "home_team": "KC", "away_team": "DEN", "home_score": 28.0, "away_score": 14.0},
            {"game_id": "g3", "season": 2026, "week": 3, "gameday": "2026-09-24", "home_team": "LV", "away_team": "KC", "home_score": 45.0, "away_score": 0.0},
        ]
        adv = {
            ("g1", "KC"): {"offense": {"plays": 64, "epa_per_play": 0.22}},
            ("g1", "LV"): {"offense": {"plays": 58, "epa_per_play": -0.18}},
            ("g2", "KC"): {"offense": {"plays": 65, "epa_per_play": 0.18}},
            ("g2", "DEN"): {"offense": {"plays": 60, "epa_per_play": -0.10}},
            ("g3", "LV"): {"offense": {"plays": 70, "epa_per_play": 0.45}},
            ("g3", "KC"): {"offense": {"plays": 55, "epa_per_play": -0.50}},
        }
        # Cutoff 2026-09-24 must strictly exclude g3
        ratings = fit_nfl_team_ratings(games, adv, 2026, "2026-09-24")
        self.assertEqual(ratings["games_used"], 2)
        self.assertGreater(ratings["off"]["KC"], ratings["off"]["LV"])

        pred_clean = predict_nfl_game_v2(ratings, "KC", "LV", game_meta={"roof": "dome", "home_rest": 7, "away_rest": 7})
        self.assertGreater(pred_clean["projMargin"], 0.0)

        pred_qb_out = predict_nfl_game_v2(
            ratings, "KC", "LV",
            game_meta={"roof": "outdoors", "wind": 20.0, "home_rest": 7, "away_rest": 7},
            home_abs={"qbOut": True, "olOutCount": 0, "newOutWrTe": [], "newOutRb": []},
        )
        self.assertLess(pred_qb_out["projHomePts"], pred_clean["projHomePts"] - 4.0)
        self.assertLess(pred_qb_out["projTotal"], pred_clean["projTotal"] - 5.0)

    def test_calibrated_game_probs_sum_to_one_with_key_number_push(self):
        cal = {
            "marginResiduals": [-14, -7, -3, -3, 0, 3, 3, 7, 10, 14] * 4,
            "totalResiduals": [-10, -6, -3, 0, 0, 3, 6, 10] * 5,
            "sigmaMargin": 13.0,
            "sigmaTotal": 13.5,
        }
        p = calibrated_nfl_game_probs(3.0, 44.0, vegas_home_spread=-3.0, vegas_total=44.0, calibration=cal)
        self.assertAlmostEqual(p["homeCoverProb"] + p["awayCoverProb"] + p["spreadPushProb"], 1.0, places=4)
        self.assertAlmostEqual(p["overProb"] + p["underProb"] + p["totalPushProb"], 1.0, places=4)
        self.assertGreater(p["spreadPushProb"], 0.0)
        self.assertGreater(p["totalPushProb"], 0.0)

    def test_fit_ratings_downweights_mismatched_qb_offensive_games(self):
        games = [
            {"game_id": "g1", "season": 2026, "week": 1, "gameday": "2026-09-10", "home_team": "SEA", "away_team": "LV",
             "home_score": 35.0, "away_score": 14.0, "home_actual_qb_id": "qb_starter", "away_actual_qb_id": "qb_lv"},
            {"game_id": "g2", "season": 2026, "week": 2, "gameday": "2026-09-17", "home_team": "SEA", "away_team": "LV",
             "home_score": 34.0, "away_score": 14.0, "home_actual_qb_id": "qb_starter", "away_actual_qb_id": "qb_lv"},
            {"game_id": "g3", "season": 2026, "week": 3, "gameday": "2026-09-24", "home_team": "SEA", "away_team": "LV",
             "home_score": 6.0, "away_score": 14.0, "home_actual_qb_id": "qb_backup", "away_actual_qb_id": "qb_lv"},
            {"game_id": "g4", "season": 2026, "week": 4, "gameday": "2026-10-01", "home_team": "SEA", "away_team": "LV",
             "home_score": 7.0, "away_score": 14.0, "home_actual_qb_id": "qb_backup", "away_actual_qb_id": "qb_lv"},
        ]
        r_starter = fit_nfl_team_ratings(games, {}, 2026, "2026-10-10", expected_qbs={"SEA": "qb_starter", "LV": "qb_lv"})
        r_backup = fit_nfl_team_ratings(games, {}, 2026, "2026-10-10", expected_qbs={"SEA": "qb_backup", "LV": "qb_lv"})
        self.assertGreater(r_starter["off"]["SEA"], r_backup["off"]["SEA"])


if __name__ == "__main__":
    unittest.main()
