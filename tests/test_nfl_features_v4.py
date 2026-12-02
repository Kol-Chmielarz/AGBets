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


if __name__ == "__main__":
    unittest.main()
