import unittest

from nba.game_v2 import (
    fit_efficiency_ratings,
    game_injury_adjustment,
    game_probabilities,
    predict_game_v2,
)


class NbaGameV2Tests(unittest.TestCase):
    def test_efficiency_solver_ranks_strong_team_above_weak_team_and_respects_cutoff(self):
        games = [
            {"id": "1", "day": "2026-10-25", "countsTowardRegularSeason": True, "estimatedPossessions": 100.0, "pace48": 100.0,
             "home": {"id": "1", "points": 120.0}, "away": {"id": "2", "points": 100.0}},
            {"id": "2", "day": "2026-10-27", "countsTowardRegularSeason": True, "estimatedPossessions": 100.0, "pace48": 100.0,
             "home": {"id": "2", "points": 102.0}, "away": {"id": "1", "points": 118.0}},
            # Future game on cutoff date must be excluded
            {"id": "3", "day": "2026-10-30", "countsTowardRegularSeason": True, "estimatedPossessions": 100.0, "pace48": 100.0,
             "home": {"id": "2", "points": 150.0}, "away": {"id": "1", "points": 80.0}},
        ]
        ratings = fit_efficiency_ratings(games, "2026-10-30")
        self.assertEqual(ratings["games"], 2)
        self.assertGreater(ratings["off"]["1"] - ratings["def"]["1"], ratings["off"]["2"] - ratings["def"]["2"])

        pred = predict_game_v2(ratings, "1", "2")
        self.assertGreater(pred["projMargin"], 5.0)
        self.assertGreater(pred["projTotal"], 200.0)

    def test_new_injury_adjustment_ignores_ongoing_and_caps_shift(self):
        home_abs = {
            "newOut": [{"name": "Star A", "avgMinutes": 35.0, "avgPoints": 26.0}],
            "ongoingOut": [{"name": "Long Term Out", "avgMinutes": 34.0, "avgPoints": 22.0}],
            "questionable": [{"name": "GTD 1", "avgMinutes": 30.0}, {"name": "GTD 2", "avgMinutes": 28.0}],
        }
        away_abs = {"newOut": [], "ongoingOut": [], "questionable": []}
        adj = game_injury_adjustment(home_abs, away_abs)
        self.assertGreater(adj["homeInjuryPenalty"], 1.5)
        self.assertLessEqual(adj["homeInjuryPenalty"], 5.5)
        self.assertLess(adj["marginShift"], 0.0)
        self.assertLess(adj["totalShift"], 0.0)
        self.assertTrue(adj["waitForOfficialReport"])

        def_abs = {
            "newOut": [{"name": "Defensive Wing", "avgMinutes": 29.0, "avgPoints": 9.5}],
            "ongoingOut": [],
            "questionable": [],
        }
        def_adj = game_injury_adjustment(def_abs, away_abs)
        self.assertTrue(def_adj["defensiveAbsenceFlag"])
        self.assertEqual(def_adj["totalShift"], 0.0)

        ret_abs = {
            "newOut": [],
            "ongoingOut": [],
            "questionable": [],
            "returningStars": [{"name": "Stephen Curry", "avgMinutes": 31.0, "avgPoints": 25.5}],
        }
        ret_adj = game_injury_adjustment(ret_abs, away_abs)
        self.assertTrue(ret_adj["returningStarFlag"])
        self.assertGreater(ret_adj["totalShift"], 0.0)
        self.assertEqual(ret_adj["returningStars"][0]["name"], "Stephen Curry")

    def test_separate_pace_and_total_efficiency_ratings_populated(self):
        games = [
            {"id": "1", "day": "2026-10-25", "countsTowardRegularSeason": True, "estimatedPossessions": 108.0, "pace48": 108.0,
             "home": {"id": "1", "points": 124.0}, "away": {"id": "2", "points": 120.0}},
            {"id": "2", "day": "2026-10-27", "countsTowardRegularSeason": True, "estimatedPossessions": 94.0, "pace48": 94.0,
             "home": {"id": "3", "points": 100.0}, "away": {"id": "4", "points": 98.0}},
        ]
        ratings = fit_efficiency_ratings(games, "2026-10-30")
        self.assertIn("totalOff", ratings)
        self.assertIn("totalDef", ratings)
        self.assertGreater(ratings["pace"]["1"], ratings["pace"]["3"])
        fast_pred = predict_game_v2(ratings, "1", "2")
        slow_pred = predict_game_v2(ratings, "3", "4")
        self.assertGreater(fast_pred["projPoss"], slow_pred["projPoss"] + 5.0)
        self.assertGreater(fast_pred["projTotal"], slow_pred["projTotal"] + 10.0)

    def test_calibrated_spread_total_and_win_probabilities_sum_to_one(self):
        probs = game_probabilities(proj_margin=6.0, proj_total=225.0, home_spread=-4.5, market_total=220.5)
        self.assertAlmostEqual(probs["homeCoverProb"] + probs["awayCoverProb"] + probs["spreadPushProb"], 1.0, places=4)
        self.assertAlmostEqual(probs["overProb"] + probs["underProb"] + probs["totalPushProb"], 1.0, places=4)
        self.assertGreater(probs["homeCoverProb"], 0.50)
        self.assertGreater(probs["homeWinProb"], 0.65)
        self.assertGreater(probs["overProb"], 0.55)

        int_probs = game_probabilities(proj_margin=5.0, proj_total=220.0, home_spread=-5.0, market_total=220.0)
        self.assertGreater(int_probs["spreadPushProb"], 0.01)
        self.assertGreater(int_probs["totalPushProb"], 0.01)


if __name__ == "__main__":
    unittest.main()
