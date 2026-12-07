import gzip
import tempfile
from pathlib import Path
import unittest

from nfl.features_v4 import (
    PositionDefenseIndex,
    QbProfileIndex,
    game_env_v4,
    load_ngs_data,
    ngs_features_before,
)


class NflFeaturesV4Tests(unittest.TestCase):
    def test_ngs_excludes_week_zero_and_enforces_strict_prior_weeks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ngs_rushing.csv.gz"
            with gzip.open(path, "wt") as handle:
                handle.write("season,season_type,week,player_gsis_id,rush_yards_over_expected_per_att,percent_attempts_gte_eight_defenders,efficiency\n")
                handle.write("2026,REG,0,00-1,9.99,99.0,9.99\n")
                handle.write("2026,REG,1,00-1,1.20,25.0,3.80\n")
                handle.write("2026,REG,2,00-1,0.80,35.0,4.20\n")
                handle.write("2026,REG,3,00-1,5.00,50.0,2.00\n")
            ngs = load_ngs_data(tmp, seasons=(2026,))
            self.assertEqual(len(ngs["rushing"]["00-1"]), 3)
            before_w3 = ngs_features_before(ngs, "rushing", "00-1", 2026, 3)
            self.assertAlmostEqual(before_w3["ngs_ryoe_per_att"], 1.0, places=4)
            self.assertAlmostEqual(before_w3["ngs_eight_box_pct"], 30.0, places=4)

    def test_position_defense_excludes_qb_scrambles_from_rb_rushing(self):
        rows = [
            {"event_id": "g1", "date": "2026-10-01", "opponent": "NYG", "position": "RB", "pos_bucket": "RB",
             "stats": {"rushing_yards": 110.0, "rushing_attempts": 22.0, "receiving_yards": 15.0, "receptions": 2.0}},
            {"event_id": "g1", "date": "2026-10-01", "opponent": "NYG", "position": "QB", "pos_bucket": "QB",
             "stats": {"rushing_yards": 75.0, "rushing_attempts": 9.0, "passing_yards": 240.0, "completions": 20.0, "passing_attempts": 30.0}},
            {"event_id": "g2", "date": "2026-10-15", "opponent": "NYG", "position": "RB", "pos_bucket": "RB",
             "stats": {"rushing_yards": 200.0, "rushing_attempts": 25.0}},
        ]
        idx = PositionDefenseIndex(rows)
        # Cutoff 2026-10-10 must ONLY see g1 (110 RB rush yds, NOT 185 including QB scrambles, and NOT g2!)
        feats = idx.features_before("NYG", "RB", "2026-10-10")
        self.assertAlmostEqual(feats["opp_rb_rush_yds5"], 110.0, places=4)
        self.assertAlmostEqual(feats["opp_rb_ypc_allowed5"], 5.0, places=4)

    def test_game_env_v4_indoor_wind_zero_and_qb_profile(self):
        qb_rows = [
            {"player_id": "qb1", "date": "2026-10-01", "position": "QB", "pos_bucket": "QB",
             "stats": {"passing_attempts": 25.0, "passing_yards": 210.0, "rushing_yards": 52.0}},
        ]
        qb_idx = QbProfileIndex(qb_rows)
        dome_game = {
            "home_team": "IND", "away_team": "NYG", "gameday": "2026-11-29",
            "roof": "closed", "spread_line": "3.5", "total_line": "44.5",
            "div_game": "0", "wind": "", "temp": "", "home_qb_id": "qb1",
        }
        env = game_env_v4(dome_game, "IND", qb_changed=1.0, qb_index=qb_idx)
        self.assertEqual(env["is_indoor"], 1.0)
        self.assertEqual(env["effective_wind"], 0.0)
        self.assertEqual(env["high_wind"], 0.0)
        self.assertAlmostEqual(env["vegas_team_spread"], -3.5)
        self.assertAlmostEqual(env["qb_prior_rush_ypg"], 52.0)

    def test_qb_map_overrides_stale_schedule_and_similarity_weights(self):
        from nfl.features_v4 import build_team_game_qb_map, is_backup_qb_before, qb_similarity_weight

        rows = [
            {"event_id": "2026_03_WAS_SEA", "team": "SEA", "player_id": "qb_starter", "pos_bucket": "QB",
             "stats": {"passing_attempts": 35.0, "passing_yards": 310.0}},
            {"event_id": "2026_09_ARI_SEA", "team": "SEA", "player_id": "qb_backup", "pos_bucket": "QB",
             "stats": {"passing_attempts": 28.0, "passing_yards": 175.0}},
            {"event_id": "2026_01_NE_SEA", "team": "SEA", "player_id": "qb_starter", "pos_bucket": "QB",
             "stats": {"passing_attempts": 2.0, "passing_yards": 13.0}},
            {"event_id": "2026_01_NE_SEA", "team": "SEA", "player_id": "qb_backup", "pos_bucket": "QB",
             "stats": {"passing_attempts": 22.0, "passing_yards": 187.0}},
        ]
        games = {
            "2026_03_WAS_SEA": {"season": "2026", "gameday": "2026-09-20", "home_team": "SEA", "away_team": "WAS", "home_qb_id": "qb_backup"},
            "2026_09_ARI_SEA": {"season": "2026", "gameday": "2026-11-01", "home_team": "SEA", "away_team": "ARI", "home_qb_id": "qb_backup"},
            "2026_01_NE_SEA": {"season": "2026", "gameday": "2026-09-06", "home_team": "SEA", "away_team": "NE", "home_qb_id": "qb_starter"},
        }
        qmap = build_team_game_qb_map(rows, games)
        self.assertEqual(qmap[("2026_03_WAS_SEA", "SEA")], "qb_starter")
        self.assertEqual(qmap[("2026_01_NE_SEA", "SEA")], "qb_backup")
        self.assertTrue(is_backup_qb_before(qmap, games, "SEA", "qb_starter", 2026, "2026-11-15"))
        self.assertFalse(is_backup_qb_before(qmap, games, "SEA", "qb_backup", 2026, "2026-11-15"))

        self.assertEqual(qb_similarity_weight({"game_qb_id": "qb_starter"}, "qb_starter", "receptions", False), 1.0)
        self.assertEqual(qb_similarity_weight({"game_qb_id": "qb_backup"}, "qb_starter", "receptions", False), 0.40)
        self.assertEqual(qb_similarity_weight({"game_qb_id": "qb_backup"}, "qb_backup", "receptions", True), 1.35)
        self.assertEqual(qb_similarity_weight({"qb_is_primary_passer": True}, "qb_starter", "completions"), 1.0)
        self.assertEqual(qb_similarity_weight({"qb_is_primary_passer": False}, "qb_starter", "completions"), 0.15)


if __name__ == "__main__":
    unittest.main()
