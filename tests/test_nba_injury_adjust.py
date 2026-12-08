import json
import tempfile
from pathlib import Path
import unittest

from nba.injury_adjust import (
    apply_injury_adjustment,
    classify_team_absences,
    evaluate_injury_adjustment,
    extract_boxscore_players,
    load_team_injuries,
)


def _game(game_id, day, players):
    return {"id": game_id, "date": day, "players": players}


def _player(pid, name, minutes, fg3a=4.0, did_not_play=False):
    return {
        "id": pid,
        "name": name,
        "minutes": minutes,
        "fg3a": fg3a,
        "didNotPlay": did_not_play,
    }


class InjuryAdjustTests(unittest.TestCase):
    def test_new_vs_ongoing_absence_catches_kd_vanvleet_under_trap(self):
        # Fred VanVleet played 4 of Houston's last 5 games (~34m) and is newly Out.
        # Steven Adams missed all 5 recent games -> ongoing.
        recent_games = [
            _game("g5", "2026-11-30", [
                _player("1", "Fred VanVleet", 35.0, 7.0),
                _player("2", "Kevin Durant", 32.0, 5.0),
                _player("3", "Alperen Sengun", 33.0, 1.0),
                _player("4", "Amen Thompson", 31.0, 2.0),
                _player("5", "Jabari Smith Jr.", 30.0, 5.0),
                _player("6", "Tari Eason", 24.0, 4.0),
                _player("7", "Reed Sheppard", 18.0, 4.0),
            ]),
            _game("g4", "2026-11-28", [
                _player("1", "Fred VanVleet", 33.0, 6.0),
                _player("2", "Kevin Durant", 31.0, 4.0),
                _player("3", "Alperen Sengun", 34.0, 1.0),
                _player("4", "Amen Thompson", 30.0, 1.0),
                _player("5", "Jabari Smith Jr.", 29.0, 4.0),
                _player("6", "Tari Eason", 23.0, 3.0),
            ]),
            _game("g3", "2026-11-26", [
                _player("1", "Fred VanVleet", 34.0, 8.0),
                _player("2", "Kevin Durant", 33.0, 5.0),
                _player("3", "Alperen Sengun", 32.0, 1.0),
                _player("4", "Amen Thompson", 32.0, 2.0),
                _player("5", "Jabari Smith Jr.", 28.0, 4.0),
            ]),
            _game("g2", "2026-11-24", [
                _player("1", "Fred VanVleet", 34.0, 6.0),
                _player("2", "Kevin Durant", 32.0, 4.0),
                _player("3", "Alperen Sengun", 31.0, 1.0),
                _player("4", "Amen Thompson", 31.0, 2.0),
                _player("5", "Jabari Smith Jr.", 30.0, 5.0),
            ]),
            _game("g1", "2026-11-22", [
                _player("1", "Fred VanVleet", 0.0, 0.0, did_not_play=True),
                _player("2", "Kevin Durant", 32.0, 5.0),
                _player("3", "Alperen Sengun", 33.0, 1.0),
                _player("4", "Amen Thompson", 30.0, 2.0),
                _player("5", "Jabari Smith Jr.", 30.0, 4.0),
            ]),
        ]
        snapshot = {
            "teamId": "10",
            "source": "official_nba",
            "officialSubmitted": True,
            "publishedAt": "2026-12-01T23:30:00+00:00",
            "entries": [
                {"player": "Fred VanVleet", "playerId": "1", "status": "Out", "detail": "Ankle"},
                {"player": "Steven Adams", "playerId": "9", "status": "Out", "detail": "Knee"},
            ],
        }
        absences = classify_team_absences("10", snapshot, recent_games)
        self.assertEqual([p["name"] for p in absences["newOut"]], ["Fred VanVleet"])
        self.assertEqual([p["name"] for p in absences["ongoingOut"]], ["Steven Adams"])

        adj = evaluate_injury_adjustment("2", "Kevin Durant", 32.0, absences)
        self.assertEqual(adj["playerStatus"], "Healthy")
        self.assertFalse(adj["withhold"])
        self.assertTrue(adj["newAbsenceUnderTrap"])
        self.assertGreaterEqual(adj["minutesBump"], 1.0)
        self.assertLessEqual(adj["minutesBump"], 2.0)
        self.assertEqual(adj["vacatedNewMinutes"], 34.0)

        pred = {"expectedMinutes": 32.0, "expectedThrees": 1.45, "distribution": "negative_binomial", "dispersion": 10.0}
        bumped = apply_injury_adjustment(pred, adj)
        self.assertGreater(bumped["expectedMinutes"], 33.0)
        self.assertGreater(bumped["expectedThrees"], pred["expectedThrees"])

    def test_position_mismatch_blocks_center_out_from_bumping_guard(self):
        absences = {
            "officialSubmitted": True,
            "activeRotationMinutes": 190.0,
            "newOut": [
                {"id": "10", "normName": "center a", "name": "Center A", "position": "C", "avgMinutes": 34.0, "avgFg3a": 3.0, "gamesInLast5": 4},
                {"id": "11", "normName": "center b", "name": "Center B", "position": "C", "avgMinutes": 14.0, "avgFg3a": 0.0, "gamesInLast5": 3},
            ],
            "ongoingOut": [],
            "questionable": [],
            "doubtful": [],
            "byId": {},
            "byName": {},
        }
        guard_adj = evaluate_injury_adjustment("2", "Guard Wing", 29.0, absences, player_position="PG")
        self.assertEqual(guard_adj["minutesBump"], 0.0)
        self.assertTrue(guard_adj["newAbsenceUnderTrap"])

        big_adj = evaluate_injury_adjustment("3", "Backup Big", 24.0, absences, player_position="C")
        self.assertGreater(big_adj["minutesBump"], 1.0)
        self.assertLessEqual(big_adj["minutesBump"], 2.0)

    def test_ongoing_absence_does_not_trigger_trap_or_double_count_bump(self):
        recent_games = [
            _game("g5", "2026-11-30", [_player("2", "Teammate A", 32.0), _player("3", "Teammate B", 30.0)]),
            _game("g4", "2026-11-28", [_player("2", "Teammate A", 31.0), _player("3", "Teammate B", 31.0)]),
            _game("g3", "2026-11-26", [_player("2", "Teammate A", 33.0), _player("3", "Teammate B", 29.0)]),
            _game("g2", "2026-11-24", [_player("2", "Teammate A", 32.0), _player("3", "Teammate B", 30.0)]),
            _game("g1", "2026-11-22", [_player("2", "Teammate A", 32.0), _player("3", "Teammate B", 30.0)]),
        ]
        snapshot = {
            "teamId": "1",
            "source": "official_nba",
            "officialSubmitted": True,
            "entries": [{"player": "Long Term Out", "playerId": "99", "status": "Out"}],
        }
        absences = classify_team_absences("1", snapshot, recent_games)
        self.assertEqual(absences["newOut"], [])
        self.assertEqual(len(absences["ongoingOut"]), 1)

        adj = evaluate_injury_adjustment("2", "Teammate A", 32.0, absences)
        self.assertFalse(adj["newAbsenceUnderTrap"])
        self.assertEqual(adj["minutesBump"], 0.0)

    def test_own_out_doubtful_and_heavy_minute_caps(self):
        absences = {
            "officialSubmitted": True,
            "activeRotationMinutes": 190.0,
            "newOut": [{"id": "1", "normName": "starp", "name": "Star P", "avgMinutes": 36.0, "avgFg3a": 6.0, "gamesInLast5": 4}],
            "ongoingOut": [],
            "questionable": [],
            "doubtful": [],
            "byId": {"10": {"status": "Out", "detail": "Knee"}, "11": {"status": "Doubtful", "detail": "Ankle"}},
            "byName": {},
        }
        out_adj = evaluate_injury_adjustment("10", "Out Guy", 30.0, absences)
        self.assertTrue(out_adj["withhold"])
        self.assertEqual(out_adj["minutesBump"], 0.0)

        doubtful_adj = evaluate_injury_adjustment("11", "Doubtful Guy", 30.0, absences)
        self.assertTrue(doubtful_adj["withhold"])

        heavy_adj = evaluate_injury_adjustment("12", "Iron Man", 38.5, absences)
        self.assertLessEqual(heavy_adj["adjustedMinutes"], 40.0)
        self.assertLessEqual(heavy_adj["minutesBump"], 2.5)

    def test_official_report_precedence_and_not_yet_submitted_fallback(self):
        payload = {
            "records": [
                {
                    "publishedAt": "2026-12-02T16:30:00+00:00",
                    "gameDate": "2026-12-02",
                    "teamId": "10",
                    "player": "Fred VanVleet",
                    "status": "Out",
                    "reason": "Injury",
                    "teamReportSubmitted": True,
                },
                {
                    "publishedAt": "2026-12-02T22:30:00+00:00",
                    "gameDate": "2026-12-02",
                    "teamId": "10",
                    "player": "Alperen Sengun",
                    "status": "Available",
                    "reason": "",
                    "teamReportSubmitted": True,
                },
                {
                    "publishedAt": "2026-12-02T22:30:00+00:00",
                    "gameDate": "2026-12-02",
                    "teamId": "14",
                    "player": None,
                    "status": "NOT YET SUBMITTED",
                    "teamReportSubmitted": False,
                },
            ]
        }
        espn_inj = [
            {"teamId": "10", "player": "Old ESPN Row", "playerId": "1", "status": "Out", "detail": "Old"},
            {"teamId": "14", "player": "Tyler Herro", "playerId": "4395725", "status": "Questionable", "detail": "Ankle"},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "nba_injuries.json"
            path.write_text(json.dumps(payload))
            snaps = load_team_injuries("2026-12-02", team_ids=["10", "14"], espn_injuries=espn_inj, official_path=path)
            self.assertEqual(snaps["10"]["source"], "official_nba")
            self.assertTrue(snaps["10"]["officialSubmitted"])
            self.assertEqual([e["player"] for e in snaps["10"]["entries"]], ["Alperen Sengun"])
            self.assertEqual(snaps["14"]["source"], "espn_fallback")
            self.assertFalse(snaps["14"]["officialSubmitted"])
            self.assertEqual([e["player"] for e in snaps["14"]["entries"]], ["Tyler Herro"])

    def test_extract_boxscore_players(self):
        summary = {
            "boxscore": {
                "players": [
                    {
                        "team": {"id": "26"},
                        "statistics": [{
                            "labels": ["MIN", "PTS", "3PT"],
                            "athletes": [
                                {"athlete": {"id": "1", "displayName": "Lauri Markkanen"}, "starter": True, "didNotPlay": False, "stats": ["32", "31", "3-9"]},
                                {"athlete": {"id": "2", "displayName": "Bench DNP"}, "starter": False, "didNotPlay": True, "stats": []},
                            ],
                        }],
                    }
                ]
            }
        }
        rows = extract_boxscore_players(summary, "26")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["minutes"], 32.0)
        self.assertEqual(rows[0]["fg3a"], 9.0)
        self.assertFalse(rows[0]["didNotPlay"])
        self.assertTrue(rows[1]["didNotPlay"])

    def test_detect_returning_stars_flags_active_scorer_and_ignores_out_or_traded(self):
        season_games = [
            {
                "day": f"2026-11-0{i + 1}",
                "players": [
                    {"id": "30", "teamId": "9", "name": "Stephen Curry", "minutes": 32.0, "points": 26.0, "didNotPlay": False},
                    {"id": "99", "teamId": "9", "name": "Still Out Star", "minutes": 33.0, "points": 21.0, "didNotPlay": False},
                    {"id": "88", "teamId": "9", "name": "Traded Scorer", "minutes": 30.0, "points": 19.0, "didNotPlay": False},
                    {"id": "23", "teamId": "9", "name": "Active Wing", "minutes": 30.0, "points": 18.0, "didNotPlay": False},
                ],
            }
            for i in range(4)
        ]
        recent_games = [
            {
                "date": f"2026-12-0{i + 1}",
                "players": [
                    {"id": "23", "name": "Active Wing", "minutes": 31.0, "points": 19.0, "fg3a": 6.0, "didNotPlay": False},
                ],
            }
            for i in range(5)
        ]
        snapshot = {
            "source": "official_nba",
            "officialSubmitted": True,
            "entries": [
                {"playerId": "99", "player": "Still Out Star", "status": "Out", "detail": "Knee"},
            ],
        }
        absences = classify_team_absences(
            "9",
            snapshot,
            recent_games,
            season_games=season_games,
            active_roster_ids={"30", "99", "23"},
        )
        ret_names = [r["name"] for r in absences["returningStars"]]
        self.assertEqual(ret_names, ["Stephen Curry"])
        self.assertEqual(absences["returningStars"][0]["gamesInLast5"], 0)
        self.assertEqual(absences["returningStars"][0]["status"], "Healthy")


if __name__ == "__main__":
    unittest.main()
