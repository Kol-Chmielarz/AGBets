import os
import unittest
from unittest.mock import patch

from nfl.providers import NFLProvider, _player, normalize_event, normalize_game_log, current_player_availability


class Cache:
    def __init__(self, data):
        self.data = data
        self.calls = []

    def fetch_json(self, url, source, ttl=60, headers=None):
        self.calls.append((url, source, ttl, headers))
        return {"data": self.data, "meta": {"source": source, "fetched_at": "2026-11-27T20:00:00Z", "stale": False}}


class ProviderTests(unittest.TestCase):
    def test_current_availability_never_confirms_selected_game(self):
        report = {"player": {"id": "12", "name": "Fixture Player"}, "status": "Out", "description": "Reported unavailable."}
        envelope = {"data": {"teams": [{"team": {"id": "1"}, "injuries": [report]}]}, "meta": {"fetched_at": "2026-11-28T17:00:00Z", "stale": True}}
        result = current_player_availability(envelope, "12")
        self.assertEqual(result["data"]["status"], "Out")
        self.assertFalse(result["data"]["game_specific_confirmation"])
        self.assertTrue(result["meta"]["stale"])
        self.assertIsNone(current_player_availability(envelope, "13")["data"]["status"])
        envelope["data"]["teams"][0]["injuries"].append({**report, "status": "Active"})
        ambiguous = current_player_availability(envelope, "12")
        self.assertEqual(ambiguous["data"]["match_count"], 2)
        self.assertIsNone(ambiguous["data"]["report"])

    def test_gamelog_uses_names_not_duplicate_labels(self):
        raw = {"names": ["passingYards", "rushingYards", "completions", "receivingTargets"],
               "labels": ["YDS", "YDS", "CMP", "TGTS"],
               "events": {"123": {"gameDate": "2026-11-22T18:00:00Z", "atVs": "@", "gameResult": "W", "opponent": {"abbreviation": "DEN"}}},
               "seasonTypes": [{"displayName": "2026 Regular Season", "categories": [{"type": "event", "splitType": "2", "events": [{"eventId": "123", "stats": ["256", "-2", "0", "--"]}]}]}]}
        row = normalize_game_log(raw, "42", 2026)["events"][0]
        self.assertEqual(row["stats"], {"passing_yards": 256, "rushing_yards": -2, "completions": 0, "targets": None})
        self.assertEqual(row["home_away"], "away")
        self.assertTrue(row["completed"])
        self.assertEqual(row["season_type"], 2)

    def test_scores_accept_schedule_objects_and_no_unknown_zero(self):
        event = {"id": "123", "competitions": [{"status": {"type": {"completed": False, "state": "pre"}}, "competitors": [
            {"homeAway": "home", "team": {"id": "12"}, "score": {"value": 27}},
            {"homeAway": "away", "team": {"id": "7"}, "score": "--"}]}]}
        actual = normalize_event(event)
        self.assertEqual(actual["home"]["score"], 27)
        self.assertIsNone(actual["away"]["score"])

    def test_opponent_statistics_are_not_own_statistics(self):
        cache = Cache({"results": {"stats": {"categories": [{"name": "passing", "stats": [{"name": "passingYards", "value": 3000}]}]},
                                   "opponent": [{"name": "passing", "stats": [{"name": "passingYards", "value": 2000, "perGameValue": 200}]}]}})
        data = NFLProvider(cache).team_stats(12, 2026)["data"]
        self.assertEqual(data["own"][0]["stats"][0]["value"], 3000)
        self.assertEqual(data["opponent"][0]["stats"][0]["per_game"], 200)

    def test_no_api_key_does_not_request_odds(self):
        cache = Cache({})
        with patch.dict(os.environ, {}, clear=True):
            result = NFLProvider(cache).odds()
        self.assertFalse(result["data"]["configured"])
        self.assertEqual(cache.calls, [])

    def test_odds_reject_espn_event_id(self):
        with patch.dict(os.environ, {"ODDS_API_KEY": "test"}, clear=True):
            with self.assertRaisesRegex(ValueError, "not an ESPN"):
                NFLProvider(Cache({})).odds_props("401873083", "player_pass_completions")

    def test_odds_requests_only_selected_bookmakers(self):
        cache = Cache([])
        with patch.dict(os.environ, {"ODDS_API_KEY": "test", "ODDS_BOOKMAKERS": "hardrockbet_fl,draftkings,bovada"}, clear=True):
            result = NFLProvider(cache).odds_props("a" * 32, "player_pass_completions")
        self.assertTrue(result["data"]["configured"])
        self.assertIn("bookmakers=hardrockbet_fl%2Cdraftkings%2Cbovada", cache.calls[0][0])
        self.assertNotIn("regions=", cache.calls[0][0])
        self.assertNotIn("apiKey=", cache.calls[0][0])
        self.assertNotIn("test", cache.calls[0][0])
        self.assertEqual(cache.calls[0][3], {"x-api-key": "test"})
        self.assertIn("markets=player_pass_completions", cache.calls[0][0])

    def test_bad_ids_never_make_requests(self):
        cache = Cache({})
        with self.assertRaises(ValueError):
            NFLProvider(cache).roster("../../evil")
        self.assertEqual(cache.calls, [])

    def test_stale_source_metadata_preserved(self):
        class StaleCache(Cache):
            def fetch_json(self, *args, **kwargs):
                return {"data": {"timestamp": "2026-11-26T00:00:00Z", "injuries": []},
                        "meta": {"stale": True, "error": "Network unavailable", "age_seconds": 80000}}
        result = NFLProvider(StaleCache({})).injuries()
        self.assertTrue(result["meta"]["stale"])
        self.assertEqual(result["meta"]["age_seconds"], 80000)
        self.assertEqual(result["meta"]["source_updated_at"], "2026-11-26T00:00:00Z")

    def test_injury_entries_recover_distinct_athlete_ids_not_injury_ids_or_names(self):
        raw = {"injuries": [{"id": "24", "displayName": "Fixture Team", "injuries": [
            {"id": "9001", "status": "Out", "athlete": {"displayName": "J. Smith", "links": [
                {"href": "https://www.espn.com/nfl/player/_/id/123/j-smith"},
                {"href": "https://www.espn.com/nfl/player/stats/_/id/123/j-smith"}]}},
            {"id": "9002", "status": "Questionable", "athlete": {"displayName": "J. Smith", "links": [
                {"href": "https://espn.com/nfl/player/_/id/456/j-smith"}]}},
            {"id": "9003", "status": "Doubtful", "athlete": {"displayName": "Unknown Player"}},
        ]}]}
        entries = NFLProvider(Cache(raw)).injuries()["data"]["teams"][0]["injuries"]
        self.assertEqual([entry["player"]["id"] for entry in entries], ["123", "456", ""])
        self.assertEqual([entry["status"] for entry in entries], ["Out", "Questionable", "Doubtful"])

    def test_direct_and_link_player_id_conflicts_remain_unresolved(self):
        self.assertEqual(_player({"id": 123})["id"], "123")
        self.assertEqual(_player({"id": "123", "links": [{"href": "https://www.espn.com/nfl/player/_/id/123"}]})["id"], "123")
        self.assertEqual(_player({"id": "123", "links": [{"href": "https://www.espn.com/nfl/player/_/id/456"}]})["id"], "")
        self.assertEqual(_player({"links": [{"href": "https://espn.com/nfl/player/_/id/123"},
                                           {"href": "https://espn.com/nfl/player/stats/_/id/456"}]})["id"], "")

    def test_untrusted_malformed_and_non_nfl_links_do_not_supply_player_ids(self):
        links = ["https://evil.test/nfl/player/_/id/123", "https://www.espn.com.evil.test/nfl/player/_/id/123",
                 "https://www.espn.com@evil.test/nfl/player/_/id/123", "https://evil@www.espn.com/nfl/player/_/id/123",
                 "https://www.espn.com:444/nfl/player/_/id/123", "https://www.espn.com/nba/player/_/id/123",
                 "https://www.espn.com/nfl/player/_/id/123/id/456", "https://www.espn.com/nfl/player/_/id/123abc",
                 "https://www.espn.com/nfl/player/_/id/1234567890123", "https://www.espn.com/nfl/player/_/id/%31%32%33",
                 "https://www.espn.com/nfl/player/_/id/123\n", "/nfl/player/_/id/123",
                 "javascript:https://www.espn.com/nfl/player/_/id/123", "https://[invalid/nfl/player/_/id/123"]
        for href in links:
            with self.subTest(href=href):
                self.assertEqual(_player({"links": [{"href": href}]})["id"], "")
        for direct in (None, True, 123.5, " 123", "injury-123"):
            with self.subTest(direct=direct):
                self.assertEqual(_player({"id": direct})["id"], "")
        self.assertEqual(_player({"links": [None, "bad", {}, {"href": None}]})["id"], "")

    def test_season_mismatch_is_exposed(self):
        result = NFLProvider(Cache({"filters": [{"name": "season", "value": "2025"}]})).player_log(42, 2026)
        self.assertEqual(result["data"]["season"], "2025")
        self.assertIn("2025", result["meta"]["warning"])

    def test_free_props_uses_limit_1000_and_prefers_half_lines(self):
        calls = []

        class RecordingCache:
            def fetch_json(self, url, ttl=60, source="", headers=None):
                calls.append(url)
                return {
                    "data": {
                        "pageCount": 1,
                        "items": [
                            {
                                "type": {"id": "12", "name": "Total Rushing Yards"},
                                "athlete": {"$ref": "http://sports.core.api.espn.com/v2/.../athletes/999"},
                                "current": {"target": {"value": 50.0}},
                                "open": {"target": {"value": 50.0}},
                            },
                            {
                                "type": {"id": "12", "name": "Total Rushing Yards"},
                                "athlete": {"$ref": "http://sports.core.api.espn.com/v2/.../athletes/999"},
                                "current": {"target": {"value": 72.5}},
                                "open": {"target": {"value": 69.5}},
                            },
                        ],
                    },
                    "meta": {"source": source, "stale": False},
                }

        out = NFLProvider(RecordingCache()).free_props("401873085")
        self.assertIn("limit=1000", calls[0])
        self.assertEqual(out["data"]["by_player"]["999"]["rushing_yards"]["line"], 72.5)
        self.assertEqual(out["data"]["by_player"]["999"]["rushing_yards"]["move"], 3.0)


if __name__ == "__main__":
    unittest.main()
