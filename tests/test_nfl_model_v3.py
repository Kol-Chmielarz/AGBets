import unittest

from nfl.model_v3 import build_qb_history, env_features_for_game, prop_probabilities


class NFLModelV3Tests(unittest.TestCase):
    def test_env_features_spread_sign_and_implied_totals(self):
        game = {
            "game_id": "2026_12_NO_CIN",
            "game_type": "REG",
            "gameday": "2026-11-29",
            "home_team": "CIN",
            "away_team": "NO",
            "spread_line": "9.5",
            "total_line": "47.5",
            "roof": "outdoors",
            "div_game": "0",
        }
        home = env_features_for_game(game, "CIN", qb_changed=0.0)
        away = env_features_for_game(game, "NO", qb_changed=1.0)
        self.assertEqual(home["vegas_team_spread"], -9.5)
        self.assertEqual(away["vegas_team_spread"], 9.5)
        self.assertAlmostEqual(home["vegas_implied_team_total"], 28.5)
        self.assertAlmostEqual(away["vegas_implied_team_total"], 19.0)
        self.assertEqual(home["is_indoor"], 0.0)
        self.assertEqual(away["qb_changed"], 1.0)

    def test_qb_history_detects_change_strictly_chronologically(self):
        games = {
            "g1": {"game_id": "g1", "game_type": "REG", "gameday": "2026-11-01", "home_team": "BAL", "away_team": "CIN", "home_qb_id": "qb1", "away_qb_id": "qb2"},
            "g2": {"game_id": "g2", "game_type": "REG", "gameday": "2026-11-08", "home_team": "CLE", "away_team": "BAL", "home_qb_id": "qb3", "away_qb_id": "qb1"},
            "g3": {"game_id": "g3", "game_type": "REG", "gameday": "2026-11-29", "home_team": "HOU", "away_team": "BAL", "home_qb_id": "qb4", "away_qb_id": "qb9"},
        }
        qb_map = build_qb_history(games)
        self.assertIsNone(qb_map[("g1", "BAL")])
        self.assertEqual(qb_map[("g2", "BAL")], 0.0)
        self.assertEqual(qb_map[("g3", "BAL")], 1.0)

    def test_prop_probabilities_and_integer_pushes(self):
        residuals = [-5, -1, 0, 1, 5]
        p_int = prop_probabilities(20.0, 20.0, residuals)
        self.assertAlmostEqual(p_int["over_probability"], 0.4)
        self.assertAlmostEqual(p_int["under_probability"], 0.4)
        self.assertAlmostEqual(p_int["push_probability"], 0.2)
        p_half = prop_probabilities(20.0, 20.5, residuals)
        self.assertAlmostEqual(p_half["over_probability"], 0.4)
        self.assertAlmostEqual(p_half["under_probability"], 0.6)
        self.assertEqual(p_half["push_probability"], 0.0)


if __name__ == "__main__":
    unittest.main()
