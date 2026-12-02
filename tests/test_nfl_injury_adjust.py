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


if __name__ == "__main__":
    unittest.main()
