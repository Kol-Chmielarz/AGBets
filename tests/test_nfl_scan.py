import unittest

from nfl.scan import enrich_nfl_with_hardrock, evaluate_nfl_prop_gates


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


if __name__ == "__main__":
    unittest.main()
