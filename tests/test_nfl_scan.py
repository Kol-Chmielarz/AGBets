from pathlib import Path
import json
import tempfile
import unittest
from unittest import mock

import nfl.scan as scan_mod
from nfl.scan import enrich_nfl_with_hardrock, evaluate_nfl_prop_gates, format_scan_text, run_scan


def _var_model():
    return {
        "gamma": 0.4,
        "c0": 4.2,
        "floor": 12.0,
        "bias": 0.0,
        "z_residuals": [-1.2, -0.8, -0.4, -0.1, 0.1, 0.4, 0.8, 1.3],
    }


def _meta(name="Bijan Robinson", team="ATL", pos="RB"):
    return {
        "gsis_id": "00-1",
        "espn_id": "101",
        "name": name,
        "team": team,
        "position": pos,
        "game_id": "2026_12_ATL_MIN",
        "espn_event_id": "401873090",
        "matchup": "ATL @ MIN",
    }


class NflScanGateTests(unittest.TestCase):
    def test_qualified_over_survives_all_four_gates(self):
        v4 = {
            "available": True,
            "mean": 96.0,
            "vol_eff_mean": 92.0,
            "projected_volume": 20.0,
            "variance_model": _var_model(),
            "prob_family": "scaled_empirical",
        }
        inj = {"playerStatus": "Healthy", "withhold": False, "volumeMultiplier": 1.0, "newAbsenceUnderTrap": False, "qbOut": False, "olInjuryAlert": False, "warnings": []}
        res = evaluate_nfl_prop_gates(
            _meta(), "rushing_yards", {"line": 77.5, "open_line": 75.5, "move": 2.0},
            v4, v2_mean=90.0, v3_mean=91.0, inj_adj=inj, weather_flags_list=[],
        )
        self.assertEqual(res["status"], "QUALIFIED")
        self.assertEqual(res["bestSide"], "over")
        self.assertGreaterEqual(res["suggestedUnits"], 0.75)

    def test_fading_sharp_steam_blocks_taylor_under_trap(self):
        # Model projects 56 yds on a 72.5 line, but DraftKings steamed UP +3.0 yds (69.5 -> 72.5)
        v4 = {
            "available": True,
            "mean": 56.0,
            "vol_eff_mean": 58.0,
            "projected_volume": 14.0,
            "variance_model": _var_model(),
            "prob_family": "scaled_empirical",
        }
        inj = {"playerStatus": "Healthy", "withhold": False, "volumeMultiplier": 1.0, "newAbsenceUnderTrap": False, "qbOut": False, "olInjuryAlert": False, "warnings": []}
        res = evaluate_nfl_prop_gates(
            _meta("Jonathan Taylor", "IND", "RB"),
            "rushing_yards",
            {"line": 72.5, "open_line": 69.5, "move": 3.0},
            v4, v2_mean=55.0, v3_mean=53.3, inj_adj=inj, weather_flags_list=[],
        )
        self.assertEqual(res["status"], "REJECTED")
        self.assertTrue(any(r.startswith("fading_sharp_steam") for r in res["rejectReasons"]))

    def test_high_wind_blocks_passing_over_and_new_absence_blocks_under(self):
        v4_pass = {
            "available": True,
            "mean": 285.0,
            "vol_eff_mean": 280.0,
            "projected_volume": 36.0,
            "variance_model": {"gamma": 0.0, "c0": 55.0, "floor": 35.0, "bias": 0.0, "z_residuals": [-1.0, -0.5, 0.0, 0.5, 1.0]},
            "prob_family": "scaled_empirical",
        }
        inj_ok = {"playerStatus": "Healthy", "withhold": False, "volumeMultiplier": 1.0, "newAbsenceUnderTrap": False, "qbOut": False, "olInjuryAlert": False, "warnings": []}
        res_wind = evaluate_nfl_prop_gates(
            _meta("QB1", "CIN", "QB"), "passing_yards", {"line": 245.5, "open_line": 245.5, "move": 0.0},
            v4_pass, v2_mean=275.0, v3_mean=278.0, inj_adj=inj_ok, weather_flags_list=["high_wind"],
        )
        self.assertEqual(res_wind["status"], "REJECTED")
        self.assertIn("high_wind_pass_over", res_wind["rejectReasons"])

        v4_rb = {
            "available": True,
            "mean": 45.0,
            "vol_eff_mean": 46.0,
            "projected_volume": 11.0,
            "variance_model": _var_model(),
            "prob_family": "scaled_empirical",
        }
        inj_trap = {"playerStatus": "Healthy", "withhold": False, "volumeMultiplier": 1.0, "newAbsenceUnderTrap": True, "qbOut": False, "olInjuryAlert": False, "warnings": []}
        res_trap = evaluate_nfl_prop_gates(
            _meta("RB2", "NYJ", "RB"), "rushing_yards", {"line": 62.5, "open_line": 62.5, "move": 0.0},
            v4_rb, v2_mean=44.0, v3_mean=45.0, inj_adj=inj_trap, weather_flags_list=[],
        )
        self.assertEqual(res_trap["status"], "REJECTED")
        self.assertIn("new_absence_under_trap", res_trap["rejectReasons"])

    def test_hardrock_enrichment_only_queries_shortlisted_games(self):
        class FakeCache:
            def __init__(self):
                self.urls = []

            def fetch_json(self, url, ttl=60, source="", headers=None):
                self.urls.append(url)
                if url.endswith("/events"):
                    return {
                        "data": [
                            {"id": "ev_qual", "home_team": "Minnesota Vikings", "away_team": "Atlanta Falcons"},
                            {"id": "ev_skip", "home_team": "Miami Dolphins", "away_team": "New York Jets"},
                        ],
                        "meta": {"quota": {"x-requests-remaining": "500", "x-requests-used": "0"}},
                    }
                return {
                    "data": {
                        "bookmakers": [{
                            "key": "hardrockbet_fl",
                            "markets": [{
                                "key": "player_rush_yds",
                                "outcomes": [
                                    {"description": "Bijan Robinson", "name": "Over", "point": 77.5, "price": -108},
                                    {"description": "Bijan Robinson", "name": "Under", "point": 77.5, "price": -118},
                                ],
                            }],
                        }]
                    },
                    "meta": {"quota": {"x-requests-remaining": "499", "x-requests-used": "1"}},
                }

        cache = FakeCache()
        games_by_id = {
            "401873090": {"id": "401873090", "home": {"name": "Minnesota Vikings"}, "away": {"name": "Atlanta Falcons"}},
            "401873091": {"id": "401873091", "home": {"name": "Miami Dolphins"}, "away": {"name": "New York Jets"}},
        }
        qualified = [{
            "espnEventId": "401873090",
            "player": "Bijan Robinson",
            "market": "rushing_yards",
            "bestSide": "over",
            "v4Mean": 95.0,
            "varModel": _var_model(),
            "probFamily": "scaled_empirical",
        }]
        quota = enrich_nfl_with_hardrock(cache, games_by_id, qualified, "test-key")
        self.assertEqual(len(cache.urls), 2)
        self.assertIn("ev_qual", cache.urls[1])
        self.assertNotIn("ev_skip", cache.urls[1])
        self.assertEqual(quota["gamesQueried"], 1)
        self.assertEqual(qualified[0]["hardRockFl"]["odds"], -108)
        self.assertFalse(qualified[0]["hardRockFl"]["juiceWarning"])

    def test_hardrock_enrichment_matches_across_name_suffix_and_formats_warnings(self):
        class FakeCache:
            def fetch_json(self, url, ttl=60, source="", headers=None):
                if url.endswith("/events"):
                    return {
                        "data": [{"id": "ev1", "home_team": "Los Angeles Rams", "away_team": "Kansas City Chiefs"}],
                        "meta": {"quota": {"x-requests-remaining": "498", "x-requests-used": "2"}},
                    }
                return {
                    "data": {
                        "bookmakers": [{
                            "key": "hardrockbet_fl",
                            "markets": [{
                                "key": "player_receptions",
                                "outcomes": [
                                    {"description": "Kenneth Walker", "name": "Over", "point": 2.5, "price": -155},
                                    {"description": "Kenneth Walker", "name": "Under", "point": 2.5, "price": 120},
                                ],
                            }],
                        }]
                    },
                    "meta": {"quota": {"x-requests-remaining": "497", "x-requests-used": "3"}},
                }

        games_by_id = {"401873096": {"id": "401873096", "home": {"name": "Los Angeles Rams"}, "away": {"name": "Kansas City Chiefs"}}}
        qualified = [{
            "espnEventId": "401873096",
            "player": "Kenneth Walker III",
            "team": "KC",
            "position": "RB",
            "matchup": "KC @ LA",
            "market": "receptions",
            "line": 2.5,
            "openLine": 2.5,
            "move": 0.0,
            "bestSide": "over",
            "suggestedUnits": 0.50,
            "v4Mean": 4.2,
            "probV4": 0.65,
            "edgeV4": 0.126,
            "stressEdge": 0.02,
            "weatherFlags": [],
            "warnings": ["2 OL listed Out/Doubtful; rushing/protection risk."],
            "varModel": {"gamma": 0.5, "c0": 0.9, "floor": 1.0, "bias": 0.0, "z_residuals": [-1.0, 0.0, 1.0]},
            "probFamily": "negative_binomial",
        }]
        enrich_nfl_with_hardrock(FakeCache(), games_by_id, qualified, "test-key", max_juice=-145)
        self.assertIsNotNone(qualified[0]["hardRockFl"])
        self.assertEqual(qualified[0]["hardRockFl"]["odds"], -155)
        self.assertTrue(qualified[0]["hardRockFl"]["juiceWarning"])

        text = format_scan_text({
            "season": 2026,
            "week": 13,
            "gamesScanned": 1,
            "oddsApiQuota": None,
            "qualifiedProps": qualified,
            "rejectedEdgeProps": [],
            "gameContext": [{"matchup": "KC @ LA", "roof": None, "propsCount": 10, "weatherFlags": [], "homeQbOut": False, "awayQbOut": False, "homeOlOut": 1, "awayOlOut": 2}],
        })
        self.assertIn("[HEAVY_JUICE]", text)
        self.assertIn("2 OL listed Out/Doubtful", text)
        self.assertIn("OL_OUT(2/1)", text)
        self.assertIn("Roof:unknown", text)

    def test_run_scan_reads_status_state_current_week_and_nested_espn_injuries(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data" / "nfl-model-v4").mkdir(parents=True)
            (root / "data" / "nfl-model-v3").mkdir(parents=True)
            (root / "data" / "nfl-injuries" / "official").mkdir(parents=True)
            (root / "data" / "nfl-model-v4" / "model.json").write_text(json.dumps({"trained_through": "2026-11-30", "markets": {}}))
            (root / "data" / "nfl-model-v3" / "model.json").write_text(json.dumps({"trained_through": "2026-11-30", "markets": {}}))
            (root / "data" / "nfl-injuries" / "official" / "2026-week-13.json").write_text(json.dumps({
                "season": 2026,
                "week": 13,
                "sections": {
                    "KC": {"entries": [
                        {"position": "G", "full_name": "Trey Smith", "report_status": "Out", "report_primary_injury": "ankle", "gsis_id": "00-ol1"},
                    ]}
                },
            }))

            scoreboard_calls = []

            class FakeProvider:
                def __init__(self, _cache):
                    pass

                def scoreboard(self, week=None, season=None):
                    scoreboard_calls.append((week, season))
                    return {
                        "data": {
                            "season": 2026,
                            "week": 13,
                            "events": [
                                {
                                    "id": "401873096",
                                    "date": "2026-12-04T01:15Z",
                                    "status_state": "pre",
                                    "home": {"abbreviation": "LAR", "name": "Los Angeles Rams"},
                                    "away": {"abbreviation": "KC", "name": "Kansas City Chiefs"},
                                },
                                {
                                    "id": "401873001",
                                    "date": "2026-11-29T18:00Z",
                                    "status_state": "post",
                                    "home": {"abbreviation": "BUF", "name": "Buffalo Bills"},
                                    "away": {"abbreviation": "KC", "name": "Kansas City Chiefs"},
                                },
                            ],
                        }
                    }

                def injuries(self):
                    return {
                        "data": {
                            "teams": [
                                {
                                    "team": {"id": "12", "name": "Kansas City Chiefs", "abbreviation": None},
                                    "injuries": [
                                        {"player": {"id": "9001", "name": "Jaylon Moore", "position": "OT"}, "status": "Out", "description": "Ankle"},
                                    ],
                                }
                            ]
                        }
                    }

                def free_props(self, eid, provider_id=100):
                    return {
                        "data": {
                            "props": [
                                {"athlete_id": "15847", "market": "receptions", "line": 4.5, "open_line": 4.5, "move": 0.0},
                            ]
                        }
                    }

            fake_dataset = {
                "rows": [],
                "games": {
                    "2026_13_KC_LA": {
                        "game_id": "2026_13_KC_LA",
                        "espn": "401873096",
                        "gameday": "2026-12-03",
                        "home_team": "LA",
                        "away_team": "KC",
                        "season": "2026",
                        "week": "13",
                    }
                },
                "team_plays": {},
                "espn_to_gsis": {"15847": "00-0030506"},
                "player_ids": {"00-0030506": {"full_name": "Travis Kelce", "team": "KC", "position": "TE"}},
            }

            v3_kwargs_seen = []

            def fake_forecast_v3(*args, **kwargs):
                v3_kwargs_seen.append(kwargs)
                return {"available": True, "mean": 6.4}

            fake_v4_resp = {
                "available": True,
                "mean": 6.6,
                "vol_eff_mean": 6.5,
                "projected_volume": 8.5,
                "variance_model": {"gamma": 0.5, "c0": 0.85, "floor": 1.0, "bias": 0.0, "z_residuals": [-1.0, 0.0, 1.0]},
                "prob_family": "negative_binomial",
            }

            with mock.patch.object(scan_mod, "ROOT", root), \
                 mock.patch.object(scan_mod, "NFLProvider", FakeProvider), \
                 mock.patch.object(scan_mod, "load_rich_nfl_data", return_value=fake_dataset), \
                 mock.patch.object(scan_mod, "game_weather", return_value={"data": {"roof_type": "dome", "weather_flags": []}}), \
                 mock.patch.object(scan_mod, "forecast_v4", return_value=fake_v4_resp), \
                 mock.patch.object(scan_mod, "forecast_v3", side_effect=fake_forecast_v3):
                res = run_scan(week=None, season=2026, use_kalshi=False, refresh_official_report=False, db_path=root / "test.sqlite3")

            self.assertEqual(scoreboard_calls, [(None, None)])
            self.assertEqual(res["week"], 13)
            self.assertEqual(res["gamesScanned"], 1)
            self.assertEqual(res["gameContext"][0]["awayOlOut"], 2)
            self.assertEqual(len(res["qualifiedProps"]), 1)
            # Capped to 0.50u because 2 KC OL (Trey Smith official + Jaylon Moore ESPN) are Out
            self.assertEqual(res["qualifiedProps"][0]["suggestedUnits"], 0.50)
            self.assertTrue(any("2 OL listed Out" in w for w in res["qualifiedProps"][0]["warnings"]))
            # forecast_v3 reused preloaded dataset and artifact instead of reloading from disk
            self.assertIs(v3_kwargs_seen[0]["dataset"], fake_dataset)
            self.assertIsNotNone(v3_kwargs_seen[0]["artifact"])

    def test_backup_qb_starter_under_trap_and_returning_starter_over_trap_block_plays(self):
        v4_qb = {
            "available": True,
            "mean": 9.0,
            "vol_eff_mean": 9.2,
            "projected_volume": 14.0,  # mop-up backup pass-attempt prior
            "env_features": {"qb_changed": 1.0},
            "variance_model": {"gamma": 0.0, "c0": 4.5, "floor": 3.0, "bias": 0.0, "z_residuals": [-1.0, -0.4, 0.0, 0.4, 1.0]},
            "prob_family": "scaled_empirical",
        }
        inj_qb = {"playerStatus": "Healthy", "withhold": False, "volumeMultiplier": 1.0, "teamQbOut": True, "qbOut": False, "olInjuryAlert": False, "warnings": []}
        res_qb = evaluate_nfl_prop_gates(
            _meta("Joe Milton III", "PHI", "QB"), "completions", {"line": 19.5, "open_line": 20.5, "move": -1.0},
            v4_qb, v2_mean=9.5, v3_mean=9.5, inj_adj=inj_qb, weather_flags_list=[],
        )
        self.assertEqual(res_qb["status"], "REJECTED")
        self.assertIn("backup_qb_starter_trap", res_qb["rejectReasons"])

        v4_rb = {
            "available": True,
            "mean": 4.5,
            "vol_eff_mean": 4.4,
            "projected_volume": 5.5,
            "variance_model": {"gamma": 0.4, "c0": 0.85, "floor": 1.0, "bias": 0.0, "z_residuals": [-1.0, -0.3, 0.0, 0.3, 1.0]},
            "prob_family": "scaled_empirical",
        }
        inj_ret = {"playerStatus": "Healthy", "withhold": False, "volumeMultiplier": 1.0, "returningStarterOverTrap": True, "qbOut": False, "olInjuryAlert": False, "warnings": []}
        res_rb = evaluate_nfl_prop_gates(
            _meta("Emmett Johnson", "KC", "RB"), "receptions", {"line": 2.5, "open_line": 2.5, "move": 0.0},
            v4_rb, v2_mean=4.2, v3_mean=4.2, inj_adj=inj_ret, weather_flags_list=[],
        )
        self.assertEqual(res_rb["status"], "REJECTED")
        self.assertIn("returning_starter_over_trap", res_rb["rejectReasons"])


if __name__ == "__main__":
    unittest.main()
