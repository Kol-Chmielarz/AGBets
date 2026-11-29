import unittest
from nfl.matchups import position_splits


class PositionSplitsTests(unittest.TestCase):
    def setUp(self):
        self.game = {"game_id": "g", "game_type": "REG", "home_team": "CIN", "away_team": "NO", "home_score": "20", "away_score": "17", "gameday": "2026-11-22"}

    def row(self, player, position="WR", **stats):
        return {"event_id": "g", "player_id": player, "position": position, "team": "NO", "opponent": "CIN", "stats": stats}

    def test_totals_separate_positions_and_retain_verified_zero(self):
        rows = [self.row("a", targets=7, receptions=5, receiving_yards=60),
                {**self.row("b", targets=0, receptions=0, receiving_yards=0), "verified_overlay": True},
                self.row("c", position="TE", targets=4, receptions=3, receiving_yards=25)]
        result = position_splits(rows, {"g": self.game}, "CIN", "2026-11-29")
        self.assertEqual(result["positions"]["WR"]["summary"]["receiving_yards"]["mean"], 60)
        self.assertEqual(result["positions"]["TE"]["summary"]["receiving_yards"]["mean"], 25)
        self.assertEqual(result["positions"]["WR"]["games"][0]["verified_recovered_players"], 1)
        self.assertIsNone(result["positions"]["RB"]["summary"]["rushing_yards"]["mean"])

    def test_partial_stats_not_understated_and_duplicates_excluded(self):
        a = self.row("a", targets=5, receptions=2, receiving_yards=30)
        b = self.row("b", targets=2, receptions=1)
        result = position_splits([a, b], {"g": self.game}, "CIN", "2026-11-29")
        self.assertIsNone(result["positions"]["WR"]["summary"]["receiving_yards"]["mean"])
        result = position_splits([a, a], {"g": self.game}, "CIN", "2026-11-29")
        self.assertEqual(result["positions"]["WR"]["games"][0]["recorded_players"], 0)

    def test_future_same_day_unfinished_and_wrong_direction_excluded(self):
        rows = [self.row("a", targets=5, receptions=2, receiving_yards=30)]
        self.assertEqual(position_splits(rows, {"g": self.game}, "CIN", "2026-11-22")["games"], 0)
        incomplete = {**self.game, "away_score": ""}
        self.assertEqual(position_splits(rows, {"g": incomplete}, "CIN", "2026-11-29")["games"], 0)
        wrong = {**rows[0], "team": "CIN", "opponent": "NO"}
        result = position_splits([wrong], {"g": self.game}, "CIN", "2026-11-29")
        self.assertIsNone(result["positions"]["WR"]["summary"]["receiving_yards"]["mean"])
