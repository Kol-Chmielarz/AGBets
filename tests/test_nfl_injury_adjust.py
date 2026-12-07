import unittest

from nfl.injury_adjust import (
    classify_nfl_team_absences,
    evaluate_nfl_injury_adjustment,
    load_nfl_team_injuries,
)


class NflInjuryAdjustTests(unittest.TestCase):
    def test_rb1_newly_out_blocks_rb2_under_and_caps_bump(self):
        recent = [
            {"date": "2026-11-22", "player_id": "rb1", "name": "Breece Hall", "position": "RB", "stats": {"rushing_attempts": 18.0}, "usage": {"offense_pct": 0.72}},
            {"date": "2026-11-15", "player_id": "rb1", "name": "Breece Hall", "position": "RB", "stats": {"rushing_attempts": 16.0}, "usage": {"offense_pct": 0.70}},
            {"date": "2026-11-22", "player_id": "rb2", "name": "Braelon Allen", "position": "RB", "stats": {"rushing_attempts": 9.0}, "usage": {"offense_pct": 0.30}},
            {"date": "2026-11-15", "player_id": "rb2", "name": "Braelon Allen", "position": "RB", "stats": {"rushing_attempts": 8.0}, "usage": {"offense_pct": 0.28}},
        ]
        entries = load_nfl_team_injuries(
            espn_injuries=[{"team": "NYJ", "player": "Breece Hall", "position": "RB", "status": "Out", "detail": "Knee"}],
            teams=["NYJ"],
        )["NYJ"]
        absences = classify_nfl_team_absences("NYJ", entries, recent)
        self.assertEqual(len(absences["newOutRb"]), 1)

        adj = evaluate_nfl_injury_adjustment("rb2", "Braelon Allen", "RB", "rushing_yards", 8.5, absences)
        self.assertTrue(adj["newAbsenceUnderTrap"])
        self.assertGreater(adj["volumeMultiplier"], 1.10)
        self.assertLessEqual(adj["volumeMultiplier"], 1.22)

    def test_wr1_newly_out_blocks_wr2_under_and_qb_ol_flags_work(self):
        recent = [
            {"date": "2026-11-22", "player_id": "wr1", "name": "Ja'Marr Chase", "position": "WR", "stats": {"targets": 11.0}, "usage": {"offense_pct": 0.90}},
            {"date": "2026-11-15", "player_id": "wr1", "name": "Ja'Marr Chase", "position": "WR", "stats": {"targets": 9.0}, "usage": {"offense_pct": 0.88}},
            {"date": "2026-11-22", "player_id": "qb1", "name": "Joe Burrow", "position": "QB", "stats": {"passing_attempts": 35.0}, "usage": {"offense_pct": 1.0}},
        ]
        entries = load_nfl_team_injuries(
            official_entries=[
                {"team": "CIN", "player": "Ja'Marr Chase", "position": "WR", "status": "Out"},
                {"team": "CIN", "player": "Joe Burrow", "position": "QB", "status": "Out"},
                {"team": "CIN", "player": "Orlando Brown", "position": "OT", "status": "Out"},
                {"team": "CIN", "player": "Ted Karras", "position": "C", "status": "Out"},
            ],
            teams=["CIN"],
        )["CIN"]
        absences = classify_nfl_team_absences("CIN", entries, recent)
        self.assertTrue(absences["qbOut"])
        self.assertEqual(absences["olOutCount"], 2)

        adj = evaluate_nfl_injury_adjustment("wr2", "Tee Higgins", "WR", "receiving_yards", 7.0, absences)
        self.assertTrue(adj["newAbsenceUnderTrap"])
        self.assertTrue(adj["qbOut"])
        self.assertTrue(adj["olInjuryAlert"])
        self.assertGreater(adj["volumeMultiplier"], 1.05)
        self.assertLessEqual(adj["volumeMultiplier"], 1.18)

    def test_ongoing_absence_does_not_double_count(self):
        recent = [
            {"date": "2026-11-22", "player_id": "rb2", "name": "Active RB", "position": "RB", "stats": {"rushing_attempts": 15.0}, "usage": {"offense_pct": 0.65}},
        ]
        entries = load_nfl_team_injuries(
            espn_injuries=[{"team": "SF", "player": "Long Term Out RB", "position": "RB", "status": "Out"}],
            teams=["SF"],
        )["SF"]
        absences = classify_nfl_team_absences("SF", entries, recent)
        self.assertEqual(absences["newOutRb"], [])
        adj = evaluate_nfl_injury_adjustment("rb2", "Active RB", "RB", "rushing_yards", 15.0, absences)
        self.assertFalse(adj["newAbsenceUnderTrap"])
        self.assertEqual(adj["volumeMultiplier"], 1.0)

    def test_espn_nested_teams_and_official_nfl_schema_merge_and_dedup(self):
        espn_payload = {
            "teams": [
                {
                    "team": {"id": "12", "name": "Kansas City Chiefs", "abbreviation": None},
                    "injuries": [
                        {"player": {"id": "1001", "name": "Trey Smith", "position": "G"}, "status": "Out", "description": "Ankle"},
                        {"player": {"id": "1002", "name": "Jaylon Moore", "position": "OT"}, "status": "Out", "description": "Ankle"},
                        {"player": {"id": "1003", "name": "Joshua Ezeudu", "position": "G"}, "status": "Out", "description": "Foot"},
                        {"player": {"id": "1004", "name": "Kenneth Walker III", "position": "RB"}, "status": "Questionable", "description": "Groin"},
                    ],
                },
                {
                    "team": {"id": "14", "name": "Los Angeles Rams", "abbreviation": None},
                    "injuries": [
                        {"player": {"id": "2001", "name": "Coleman Shelton", "position": "C"}, "status": "Out", "description": "Hamstring"},
                    ],
                },
            ]
        }
        official_entries = [
            {"team": "KC", "full_name": "Josh Ezeudu", "position": "OL", "report_status": "Questionable", "report_primary_injury": "foot", "gsis_id": "00-0037807"},
            {"team": "LA", "full_name": "Coleman Shelton", "position": "OL", "report_status": "Out", "report_primary_injury": "hamstring", "gsis_id": "00-0034114"},
        ]
        by_team = load_nfl_team_injuries(
            espn_injuries=espn_payload,
            official_entries=official_entries,
            teams=["KC", "LAR"],
            espn_to_gsis={"1003": "00-0037807", "2001": "00-0034114", "1004": "00-0038134"},
        )
        self.assertIn("KC", by_team)
        self.assertIn("LA", by_team)
        # Official Questionable overrides ESPN Out for Ezeudu via shared gsis_id, so only 2 KC OL are Out (not 3).
        kc_abs = classify_nfl_team_absences("KC", by_team["KC"], [])
        self.assertEqual(kc_abs["olOutCount"], 2)
        la_abs = classify_nfl_team_absences("LA", by_team["LA"], [])
        self.assertEqual(la_abs["olOutCount"], 1)

        # Suffix-stripped fallback and ID matching both find Kenneth Walker III -> Questionable
        adj_name = evaluate_nfl_injury_adjustment("", "Kenneth Walker", "RB", "rushing_yards", 14.0, kc_abs)
        self.assertEqual(adj_name["playerStatus"], "Questionable")
        self.assertTrue(adj_name["olInjuryAlert"])
        adj_id = evaluate_nfl_injury_adjustment("00-0038134", "K. Walker", "RB", "rushing_yards", 14.0, kc_abs)
        self.assertEqual(adj_id["playerStatus"], "Questionable")

    def test_roster_reserves_catches_recent_ir_wr_without_inflating_ol_count(self):
        # WR1 played 2 of LA's last 4 games (15.5 tgt/gm) and is on roster RES, missing from ESPN's 25-item feed.
        recent = [
            {"date": "2026-11-26", "player_id": "wr2", "name": "Konata Mumpfield", "position": "WR", "stats": {"targets": 5.0}, "usage": {"offense_pct": 0.90}},
            {"date": "2026-11-15", "player_id": "wr2", "name": "Konata Mumpfield", "position": "WR", "stats": {"targets": 4.0}, "usage": {"offense_pct": 0.63}},
            {"date": "2026-11-08", "player_id": "wr1", "name": "Puka Nacua", "position": "WR", "stats": {"targets": 19.0}, "usage": {"offense_pct": 0.93}},
            {"date": "2026-11-01", "player_id": "wr1", "name": "Puka Nacua", "position": "WR", "stats": {"targets": 12.0}, "usage": {"offense_pct": 0.96}},
        ]
        reserves = [
            {"team": "LA", "full_name": "Puka Nacua", "position": "WR", "status": "RES", "gsis_id": "wr1"},
            {"team": "LA", "full_name": "Preseason OL", "position": "OL", "status": "RES", "gsis_id": "ol_old"},
            {"team": "LA", "full_name": "Long Term WR", "position": "WR", "status": "RES", "gsis_id": "wr_old"},
        ]
        by_team = load_nfl_team_injuries(espn_injuries=[], teams=["LA"], roster_reserves=reserves)
        la_abs = classify_nfl_team_absences("LA", by_team["LA"], recent)
        self.assertEqual(la_abs["olOutCount"], 0)
        self.assertEqual([r["player"] for r in la_abs["newOutWrTe"]], ["Puka Nacua"])
        adj = evaluate_nfl_injury_adjustment("wr2", "Konata Mumpfield", "WR", "receptions", 3.5, la_abs)
        self.assertTrue(adj["newAbsenceUnderTrap"])

    def test_returning_starter_flags_backup_over_trap(self):
        season_rows = [
            # Starter Kenneth Walker III played Weeks 6-8 (18 car/gm) then missed Weeks 10-12
            {"date": "2026-10-11", "player_id": "rb1", "name": "Kenneth Walker III", "position": "RB", "stats": {"rushing_attempts": 18.0}, "usage": {"offense_pct": 0.70}},
            {"date": "2026-10-18", "player_id": "rb1", "name": "Kenneth Walker III", "position": "RB", "stats": {"rushing_attempts": 20.0}, "usage": {"offense_pct": 0.72}},
            {"date": "2026-10-25", "player_id": "rb1", "name": "Kenneth Walker III", "position": "RB", "stats": {"rushing_attempts": 17.0}, "usage": {"offense_pct": 0.68}},
            # Backup Emmett Johnson carried the load in Weeks 10-12
            {"date": "2026-11-12", "player_id": "rb2", "name": "Emmett Johnson", "position": "RB", "stats": {"rushing_attempts": 16.0}, "usage": {"offense_pct": 0.65}},
            {"date": "2026-11-19", "player_id": "rb2", "name": "Emmett Johnson", "position": "RB", "stats": {"rushing_attempts": 18.0}, "usage": {"offense_pct": 0.70}},
            {"date": "2026-11-26", "player_id": "rb2", "name": "Emmett Johnson", "position": "RB", "stats": {"rushing_attempts": 17.0}, "usage": {"offense_pct": 0.72}},
        ]
        # Walker is Active/cleared today (not Out/Doubtful)
        kc_abs = classify_nfl_team_absences("KC", [{"player": "Kenneth Walker III", "position": "RB", "status": "Active"}], season_rows)
        self.assertEqual([r["player"] for r in kc_abs["returningRb"]], ["Kenneth Walker III"])

        # Backup Emmett Johnson gets returningStarterOverTrap; Walker himself does not
        adj_backup = evaluate_nfl_injury_adjustment("rb2", "Emmett Johnson", "RB", "receptions", 3.0, kc_abs)
        self.assertTrue(adj_backup["returningStarterOverTrap"])
        adj_starter = evaluate_nfl_injury_adjustment("rb1", "Kenneth Walker III", "RB", "receptions", 3.0, kc_abs)
        self.assertFalse(adj_starter["returningStarterOverTrap"])

    def test_backup_qb_on_ir_does_not_trip_qb_out_when_starter_healthy(self):
        recent = [
            {"date": "2026-11-29", "player_id": "qb_starter", "name": "Sam Darnold", "position": "QB",
             "stats": {"passing_attempts": 27.0}, "usage": {"offense_pct": 1.0}},
            {"date": "2026-11-15", "player_id": "qb_backup", "name": "Drew Lock", "position": "QB",
             "stats": {"passing_attempts": 17.0}, "usage": {"offense_pct": 1.0}},
            {"date": "2026-11-08", "player_id": "qb_backup", "name": "Drew Lock", "position": "QB",
             "stats": {"passing_attempts": 28.0}, "usage": {"offense_pct": 1.0}},
        ]
        injuries = [{"player": "Drew Lock", "playerId": "qb_backup", "position": "QB", "status": "Out"}]
        sea_abs = classify_nfl_team_absences("SEA", injuries, recent, expected_qb_id="qb_starter")
        self.assertFalse(sea_abs["qbOut"])

        sea_abs_starter_out = classify_nfl_team_absences(
            "SEA",
            [{"player": "Sam Darnold", "playerId": "qb_starter", "position": "QB", "status": "Out"}],
            recent,
            expected_qb_id="qb_starter",
        )
        self.assertTrue(sea_abs_starter_out["qbOut"])


if __name__ == "__main__":
    unittest.main()
