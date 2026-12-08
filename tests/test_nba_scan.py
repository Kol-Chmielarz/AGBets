import unittest
from unittest.mock import patch

from nba.free_props import parse_free_3pm_props, parse_pickcenter_odds
from nba.injury_adjust import evaluate_injury_adjustment
from nba.scan import MARGIN_BIAS, TOTAL_BIAS, enrich_qualified_with_hardrock, evaluate_game_lines, evaluate_player_prop
import server
from nba.storage import Store
import tempfile
from pathlib import Path


def _logs(minutes=32.0, fg3a=7.0, fg3m=3.0, n=10):
    return [
        {
            "id": f"g{i}",
            "date": f"2026-11-{10 + i:02d}T00:00Z",
            "seasonType": "2026-27 Regular Season",
            "minutes": minutes,
            "fg3a": fg3a,
            "fg3m": fg3m,
            "home": True,
        }
        for i in range(n)
    ]


class FreePropsTests(unittest.TestCase):
    def test_parse_free_3pm_props_disambiguates_reversed_order_with_milestones(self):
        # Put UNDER first and OVER second; milestone 3 (2.5 -> 3) is -140 so -136 MUST resolve as Over.
        payload = {
            "items": [
                {
                    "type": {"id": "4", "name": "Total 3-Point Field Goals"},
                    "athlete": {"$ref": "http://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/seasons/2027/athletes/101"},
                    "current": {"target": {"value": 2.5}},
                    "open": {"target": {"value": 2.5}},
                    "odds": {"american": {"value": "+105", "open": "+110"}},
                    "lastUpdated": "2026-12-02T12:00Z",
                },
                {
                    "type": {"id": "4", "name": "Total 3-Point Field Goals"},
                    "athlete": {"$ref": "http://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/seasons/2027/athletes/101"},
                    "current": {"target": {"value": 2.5}},
                    "open": {"target": {"value": 2.5}},
                    "odds": {"american": {"value": "-136", "open": "-142"}},
                    "lastUpdated": "2026-12-02T12:00Z",
                },
                {
                    "type": {"id": "4", "name": "Total 3-Point Field Goals"},
                    "athlete": {"$ref": "http://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/seasons/2027/athletes/101"},
                    "current": {"target": {"value": 3.0}},
                    "open": {"target": {"value": 3.0}},
                    "odds": {"american": {"value": "-140", "open": "-140"}},
                },
                # Team-level milestone with no athlete ref must be ignored
                {
                    "type": {"id": "4", "name": "Total 3-Point Field Goals"},
                    "current": {"target": {"value": 12.0}},
                    "odds": {"american": {"value": "-110"}},
                },
            ]
        }
        props = parse_free_3pm_props(payload)
        self.assertEqual(len(props), 1)
        p = props[0]
        self.assertEqual(p["athleteId"], "101")
        self.assertEqual(p["line"], 2.5)
        self.assertEqual(p["overOdds"], -136)
        self.assertEqual(p["underOdds"], 105)
        self.assertGreater(p["noVigOver"], 0.5)
        self.assertAlmostEqual(p["noVigOver"] + p["noVigUnder"], 1.0, places=5)

    def test_parse_free_3pm_props_disambiguates_using_line_movement(self):
        # Line moved UP 0.5 -> 1.5; Over implied probability dropped (+160 vs open -238).
        payload = {
            "items": [
                {
                    "type": {"id": "4", "name": "Total 3-Point Field Goals"},
                    "athlete": {"$ref": ".../athletes/202?lang=en"},
                    "current": {"target": {"value": 1.5}},
                    "open": {"target": {"value": 0.5}},
                    "odds": {"american": {"value": "-214", "open": "+178"}},
                },
                {
                    "type": {"id": "4", "name": "Total 3-Point Field Goals"},
                    "athlete": {"$ref": ".../athletes/202?lang=en"},
                    "current": {"target": {"value": 1.5}},
                    "open": {"target": {"value": 0.5}},
                    "odds": {"american": {"value": "+160", "open": "-238"}},
                },
            ]
        }
        props = parse_free_3pm_props(payload)
        self.assertEqual(len(props), 1)
        self.assertEqual(props[0]["overOdds"], 160)
        self.assertEqual(props[0]["underOdds"], -214)
        self.assertTrue(props[0]["lineMoved"])

    def test_parse_pickcenter_odds_prefers_draftkings(self):
        summary = {
            "pickcenter": [
                {"provider": {"id": "58", "name": "ESPN BET"}, "spread": -6.5, "overUnder": 215.5},
                {
                    "provider": {"id": "100", "name": "DraftKings"},
                    "details": "DET -7.5",
                    "spread": -7.5,
                    "overUnder": 216.5,
                    "overOdds": -115,
                    "underOdds": -105,
                    "homeTeamOdds": {"moneyLine": -263, "spreadOdds": -106},
                    "awayTeamOdds": {"moneyLine": 216, "spreadOdds": -114},
                },
            ]
        }
        pk = parse_pickcenter_odds(summary)
        self.assertEqual(pk["provider"], "DraftKings")
        self.assertEqual(pk["homeSpread"], -7.5)
        self.assertEqual(pk["overUnder"], 216.5)
        self.assertEqual(pk["homeMoneyline"], -263)


class ScanGateTests(unittest.TestCase):
    def test_qualified_over_and_heavy_juice_and_trap_rejections(self):
        logs_hot = _logs(minutes=34.0, fg3a=9.0, fg3m=4.0, n=10)
        healthy_abs = {"officialSubmitted": True, "activeRotationMinutes": 210.0, "newOut": [], "ongoingOut": [], "questionable": [], "doubtful": [], "byId": {}, "byName": {}}
        healthy_adj = evaluate_injury_adjustment("1", "Shooter", 34.0, healthy_abs)
        prop_good = {"athleteId": "1", "line": 2.5, "openLine": 2.5, "lineMoved": False, "overOdds": 110, "underOdds": -140, "noVigOver": 0.45, "noVigUnder": 0.55}
        res_ok = evaluate_player_prop(
            {"id": "1", "name": "Shooter", "team": "MIA", "teamId": "14", "gameId": "100", "matchup": "ATL @ MIA"},
            prop_good,
            logs_hot,
            {},
            2027,
            "2026-12-02",
            healthy_adj,
            opp_context={"opp3paPer100": 40.0, "league3paPer100": 37.5},
            vegas_spread=-3.5,
        )
        self.assertEqual(res_ok["status"], "QUALIFIED")
        self.assertEqual(res_ok["bestSide"], "over")
        self.assertEqual(res_ok["suggestedUnits"], 1.0)

        # Heavy juice -202 must fail Gate 4
        prop_juice = {**prop_good, "overOdds": -202}
        res_juice = evaluate_player_prop(
            {"id": "1", "name": "Shooter", "team": "MIA", "teamId": "14", "gameId": "100", "matchup": "ATL @ MIA"},
            prop_juice,
            logs_hot,
            {},
            2027,
            "2026-12-02",
            healthy_adj,
        )
        self.assertEqual(res_juice["status"], "REJECTED")
        self.assertIn("heavy_juice(-202)", res_juice["rejectReasons"])

        # Under with a newly Out starter must hit new_absence_under_trap
        logs_low = _logs(minutes=32.0, fg3a=3.0, fg3m=1.0, n=10)
        trap_abs = {
            "officialSubmitted": True,
            "activeRotationMinutes": 200.0,
            "newOut": [{"id": "99", "normName": "pgstar", "name": "PG Star", "avgMinutes": 34.0, "avgFg3a": 6.0, "gamesInLast5": 4}],
            "ongoingOut": [],
            "questionable": [],
            "doubtful": [],
            "byId": {},
            "byName": {},
        }
        trap_adj = evaluate_injury_adjustment("2", "KD", 32.0, trap_abs)
        prop_under = {"athleteId": "2", "line": 1.5, "overOdds": -155, "underOdds": 120, "noVigOver": 0.57, "noVigUnder": 0.43}
        res_trap = evaluate_player_prop(
            {"id": "2", "name": "KD", "team": "HOU", "teamId": "10", "gameId": "101", "matchup": "TOR @ HOU"},
            prop_under,
            logs_low,
            {},
            2027,
            "2026-12-02",
            trap_adj,
        )
        self.assertEqual(res_trap["status"], "REJECTED")
        self.assertIn("new_absence_under_trap", res_trap["rejectReasons"])

    def test_evaluate_game_lines_preserves_l10_baseline_formula(self):
        game = {"id": "401", "date": "2026-12-02T23:00Z", "state": "pre", "home": {"id": "8", "abbreviation": "DET"}, "away": {"id": "29", "abbreviation": "MEM"}}
        home_stats = {"sampleSize": 10, "pointsFor": 116.0, "pointsAgainst": 110.0}
        away_stats = {"sampleSize": 10, "pointsFor": 112.0, "pointsAgainst": 118.0}
        pickcenter = {"homeSpread": -4.5, "overUnder": 224.5}
        kalshi = {"contracts": [{"ticker": "KXNBAGAME-26DEC02MEMDET-DET", "yesAsk": 0.65, "noAsk": 0.36}]}
        absences = {"newOut": [], "doubtful": [], "questionable": []}
        res = evaluate_game_lines(game, home_stats, away_stats, pickcenter, kalshi, absences, absences)
        raw_home = (116.0 + 118.0) / 2.0
        raw_away = (112.0 + 110.0) / 2.0
        self.assertAlmostEqual(res["projMargin"], round((raw_home - raw_away) + MARGIN_BIAS, 2), places=2)
        self.assertAlmostEqual(res["projTotal"], round((raw_home + raw_away) + TOTAL_BIAS, 2), places=2)
        self.assertIn("DET -4.5", res["spreadLean"])
        self.assertEqual(res["kalshi"]["DET"]["yesAsk"], 0.65)

        v2_pred = {
            "projHomePts": 118.0, "projAwayPts": 110.0, "projMargin": 8.0, "projTotal": 228.0, "projPoss": 99.5,
            "homeB2B": False, "awayB2B": False,
            "injuryAdj": {"waitForOfficialReport": False, "questionableStars": 0, "defensiveAbsenceFlag": False},
        }
        res_v2 = evaluate_game_lines(game, home_stats, away_stats, pickcenter, kalshi, absences, absences, v2_pred=v2_pred)
        self.assertEqual(res_v2["v2Total"], 228.0)
        self.assertGreater(res_v2["v2Probs"]["homeCoverProb"], 0.50)
        self.assertGreater(res_v2["v2Probs"]["overProb"], 0.55)
        self.assertIn("DET", res_v2["kalshiEdge"])
        self.assertEqual(res_v2["spreadNote"], "research_only_injury_sensitive")

        # Extreme >8.5 pt / >14% disagreement with Vegas total must be flagged, not auto-qualified
        v2_extreme = {**v2_pred, "projTotal": 212.0}
        res_ext = evaluate_game_lines(game, home_stats, away_stats, pickcenter, kalshi, absences, absences, v2_pred=v2_extreme)
        self.assertFalse(res_ext["v2TotalQualified"])
        self.assertIn("market_disagreement_audit", res_ext["v2TotalRejectReasons"])
        self.assertNotIn("no_l10_consensus", res_ext["v2TotalRejectReasons"])

        # Returning star must block Unders but NOT Overs
        v2_under_ret = {
            **v2_pred,
            "projTotal": 219.0,
            "injuryAdj": {
                "waitForOfficialReport": False,
                "questionableStars": 0,
                "defensiveAbsenceFlag": False,
                "returningStarFlag": True,
                "returningStars": [{"team": "away", "name": "Stephen Curry", "avgPoints": 25.0, "avgMinutes": 31.0}],
            },
        }
        res_ret_u = evaluate_game_lines(game, home_stats, away_stats, pickcenter, kalshi, absences, absences, v2_pred=v2_under_ret)
        self.assertFalse(res_ret_u["v2TotalQualified"])
        self.assertIn("returning_star_under", res_ret_u["v2TotalRejectReasons"])

        v2_over_ret = {**v2_under_ret, "projTotal": 230.0}
        res_ret_o = evaluate_game_lines(game, home_stats, away_stats, pickcenter, kalshi, absences, absences, v2_pred=v2_over_ret)
        self.assertTrue(res_ret_o["v2TotalQualified"])
        self.assertNotIn("returning_star_under", res_ret_o["v2TotalRejectReasons"])

        # Blowout starter Over must be rejected if 6-minute blowout stress turns negative
        logs_borderline = _logs(minutes=33.0, fg3a=7.0, fg3m=2.6, n=10)
        healthy_abs = {"officialSubmitted": True, "activeRotationMinutes": 210.0, "newOut": [], "ongoingOut": [], "questionable": [], "doubtful": [], "byId": {}, "byName": {}}
        healthy_adj = evaluate_injury_adjustment("5", "Blowout Starter", 33.0, healthy_abs)
        prop_blow = {"athleteId": "5", "line": 2.5, "overOdds": 135, "underOdds": -165, "noVigOver": 0.40, "noVigUnder": 0.60}
        res_blow = evaluate_player_prop(
            {"id": "5", "name": "Blowout Starter", "team": "CHA", "teamId": "30", "gameId": "102", "matchup": "CHA @ BOS"},
            prop_blow, logs_borderline, {}, 2027, "2026-12-02", healthy_adj, vegas_spread=12.5,
        )
        self.assertEqual(res_blow["status"], "REJECTED")
        self.assertIn("blowout_starter_over", res_blow["rejectReasons"])

    def test_hardrock_enrichment_only_queries_qualified_games(self):
        class FakeStore:
            def __init__(self):
                self.urls = []

            def get_json(self, url, ttl=300, source="The Odds API", headers=None):
                self.urls.append(url)
                if url.endswith("/events"):
                    return {
                        "data": [
                            {"id": "ev_qual", "home_team": "Miami Heat", "away_team": "Atlanta Hawks", "commence_time": "2026-12-02T23:30:00Z"},
                            {"id": "ev_skip", "home_team": "Detroit Pistons", "away_team": "Memphis Grizzlies", "commence_time": "2026-12-02T23:30:00Z"},
                        ],
                        "quota": {"x-requests-remaining": "500", "x-requests-used": "0"},
                    }
                return {
                    "data": {
                        "bookmakers": [
                            {
                                "key": "hardrockbet_fl",
                                "markets": [{
                                    "key": "player_threes",
                                    "outcomes": [
                                        {"description": "Shooter", "name": "Over", "point": 2.5, "price": 115},
                                        {"description": "Shooter", "name": "Under", "point": 2.5, "price": -145},
                                    ],
                                }],
                            }
                        ]
                    },
                    "quota": {"x-requests-remaining": "499", "x-requests-used": "1"},
                }

        store = FakeStore()
        games_by_id = {
            "100": {"id": "100", "date": "2026-12-02T23:30Z", "home": {"name": "Miami Heat"}, "away": {"name": "Atlanta Hawks"}},
            "101": {"id": "101", "date": "2026-12-02T23:30Z", "home": {"name": "Detroit Pistons"}, "away": {"name": "Memphis Grizzlies"}},
        }
        qualified = [{"gameId": "100", "player": "Shooter", "bestSide": "over", "expectedThreesAdj": 3.1, "adjModelMean": 3.1}]
        quota = enrich_qualified_with_hardrock(store, games_by_id, qualified, "test-key")
        self.assertEqual(len(store.urls), 2)
        self.assertIn("ev_qual", store.urls[1])
        self.assertNotIn("ev_skip", store.urls[1])
        self.assertEqual(quota["gamesQueried"], 1)
        self.assertEqual(quota["requestsRemaining"], "499")
        self.assertEqual(qualified[0]["hardRockFl"]["odds"], 115)
        self.assertGreater(qualified[0]["hardRockFl"]["edge"], 0.05)

    def test_server_free_props_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = server.App(Store(Path(tmp) / "test.sqlite3"))
            with self.assertRaises(ValueError):
                app.get("/api/free-props", {"game": "not-an-id"})
            with patch("nba.free_props.fetch_free_props", return_value={"eventId": "401910076", "count": 0, "props": []}) as mocked:
                out = app.get("/api/free-props", {"game": "401910076"})
                mocked.assert_called_once()
                self.assertEqual(out["eventId"], "401910076")


if __name__ == "__main__":
    unittest.main()
