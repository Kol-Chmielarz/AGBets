"""Local NFL integration checks using fixtures, without external network calls."""

from datetime import datetime, timezone
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
from urllib.error import URLError

from nfl.context import allowed_from_boxscore, summarize_schedule, team_context
from nfl.providers import NFLProvider
from nfl.storage import Cache
from run_nfl import Application, Handler


def fixture_event(ident, date, complete=True, own_score=24, other_score=17):
    return {
        "id": str(ident), "date": date,
        "competitions": [{
            "status": {"type": {"completed": complete}},
            "competitors": [
                {"team": {"id": "1", "abbreviation": "OWN"}, "homeAway": "home", "score": {"value": own_score}},
                {"team": {"id": "2", "abbreviation": "OPP"}, "homeAway": "away", "score": {"value": other_score}},
            ],
        }],
    }


def fixture_boxscore(own_yards=400, other_yards=200):
    return {"boxscore": {"teams": [
        {"team": {"id": "1"}, "statistics": [
            {"name": "netPassingYards", "displayValue": str(own_yards)},
            {"name": "completionAttempts", "displayValue": "30-40"},
        ]},
        {"team": {"id": "2"}, "statistics": [
            {"name": "netPassingYards", "displayValue": str(other_yards)},
            {"name": "completionAttempts", "displayValue": "18-25"},
            {"name": "rushingYards", "displayValue": "--"},
        ]},
    ]}}


class ScheduleContextTests(unittest.TestCase):
    def test_cutoff_excludes_future_same_kickoff_and_unfinished_games(self):
        raw = {"events": [
            fixture_event(1, "2026-11-15T18:00:00Z"),
            fixture_event(2, "2026-11-22T18:00:00Z"),
            fixture_event(3, "2026-11-26T21:30:00Z"),
            fixture_event(4, "2026-11-23T18:00:00Z", complete=False),
            fixture_event(5, "2026-12-01T18:00:00Z"),
        ]}
        result = summarize_schedule(raw, "1", "2026-11-26T21:30:00Z")
        self.assertEqual([game["event_id"] for game in result["games"]], ["2", "1"])
        self.assertEqual(result["days_between_games"], 4)
        self.assertTrue(result["short_week"])
        self.assertEqual(result["previous_game"]["points_for"], 24)
        self.assertEqual(result["previous_game"]["points_allowed"], 17)

    def test_recency_compares_actual_instants_not_timestamp_strings(self):
        raw = {"events": [
            fixture_event(1, "2026-11-23T00:30:00+02:00"),  # 22:30 UTC
            fixture_event(2, "2026-11-22T23:30:00Z"),      # one hour later
        ]}
        result = summarize_schedule(raw, "1", "2026-11-26T18:00:00Z")
        self.assertEqual(result["previous_game"]["event_id"], "2")

    def test_defense_allowed_reads_opposing_offense(self):
        result = allowed_from_boxscore(fixture_boxscore(), "1")
        self.assertEqual(result["net_passing_yards"], 200)
        self.assertEqual(result["completions"], 18)
        self.assertEqual(result["passing_attempts"], 25)
        self.assertNotIn("rushing_yards", result)
        self.assertEqual(allowed_from_boxscore(fixture_boxscore(), "2")["net_passing_yards"], 400)

    def test_unknown_defending_team_is_not_assigned_arbitrary_stats(self):
        self.assertEqual(allowed_from_boxscore(fixture_boxscore(), "999"), {})

    def test_live_espn_slash_completion_format(self):
        body = fixture_boxscore()
        for team in body["boxscore"]["teams"]:
            for stat in team["statistics"]:
                if stat["name"] == "completionAttempts":
                    stat["displayValue"] = "18/25"
        result = allowed_from_boxscore(body, "1")
        self.assertEqual(result["completions"], 18)
        self.assertEqual(result["passing_attempts"], 25)

    def test_nonfinite_source_stats_stay_missing(self):
        result = allowed_from_boxscore(fixture_boxscore(other_yards="NaN"), "1")
        self.assertNotIn("net_passing_yards", result)

    def test_context_propagates_stale_source_and_per_metric_sample_size(self):
        cache = Mock()
        schedule = {"events": [fixture_event(1, "2026-11-01T18:00:00Z"), fixture_event(2, "2026-11-08T18:00:00Z", other_score=21)]}

        def fetch(url, source, ttl):
            body = schedule if "/schedule?" in url else fixture_boxscore(other_yards=100 if "event=1" in url else 300)
            return {"data": body, "meta": {"source": source, "url": url, "stale": "event=1" in url, "fetched_at": "2026-11-27T18:00:00Z"}}

        cache.fetch_json.side_effect = fetch
        result = team_context(cache, "1", 2026, "2026-11-15T18:00:00Z")
        self.assertEqual(result["data"]["allowed_per_game"]["net_passing_yards"], {"mean": 200, "n": 2})
        self.assertEqual(result["data"]["allowed_per_game"]["points"], {"mean": 19, "n": 2})
        self.assertTrue(result["meta"]["stale"])
        self.assertEqual(len(result["meta"]["sources"]), 3)
        self.assertNotIn("rushing_yards", result["data"]["allowed_per_game"])


class FakeResponse(io.BytesIO):
    headers = {"x-requests-remaining": "499"}

    def __init__(self, data):
        super().__init__(json.dumps(data).encode())


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.cache = Cache(Path(self.temp.name) / "nfl.sqlite3")
        self.url = "https://example.test/odds?apiKey=highly-secret-value&market=spreads"

    def tearDown(self):
        self.temp.cleanup()

    def test_cache_hit_stale_fallback_and_credentials_never_persist(self):
        with patch("nfl.storage.urllib.request.urlopen", return_value=FakeResponse({"value": 12})) as fetch:
            first = self.cache.fetch_json(self.url, "Fixture source", ttl=60)
            second = self.cache.fetch_json(self.url, "Fixture source", ttl=60)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(first["data"], second["data"])
            self.assertEqual(first["meta"]["fetched_at"], second["meta"]["fetched_at"])
            self.assertFalse(second["meta"]["stale"])
        with patch("nfl.storage.urllib.request.urlopen", side_effect=URLError(self.url)):
            stale = self.cache.fetch_json(self.url, "Fixture source", ttl=0)
        self.assertTrue(stale["meta"]["stale"])
        self.assertEqual(stale["data"], {"value": 12})
        self.assertEqual(stale["meta"]["fetched_at"], first["meta"]["fetched_at"])
        self.assertIn("error", stale["meta"])
        self.assertNotIn("highly-secret-value", json.dumps(stale))
        with self.cache.db() as db:
            dump = "\n".join(db.iterdump())
        self.assertNotIn("highly-secret-value", dump)
        self.assertIn("REDACTED", dump)

    def test_failure_without_cache_is_explicitly_unavailable(self):
        with patch("nfl.storage.urllib.request.urlopen", side_effect=URLError(self.url)):
            result = self.cache.fetch_json(self.url, "Fixture source")
        self.assertIsNone(result["data"])
        self.assertTrue(result["meta"]["stale"])
        self.assertIsNone(result["meta"]["fetched_at"])
        self.assertIsNone(result["meta"]["age_seconds"])
        self.assertNotIn("highly-secret-value", json.dumps(result))

    def test_changed_response_snapshots_are_preserved_without_claiming_history(self):
        for body in ({"line": 20.5}, {"line": 20.5}, {"line": 21.5}):
            with patch("nfl.storage.urllib.request.urlopen", return_value=FakeResponse(body)):
                self.cache.fetch_json(self.url, "Fixture source", ttl=0)
        status = self.cache.status()
        self.assertEqual(status["snapshot_count"], 2)
        self.assertIn("not the provider's update time", status["notice"])
        self.assertIn("start when you use", status["notice"])
        with self.cache.db() as db:
            rows = db.execute("SELECT body FROM snapshots ORDER BY id").fetchall()
        self.assertEqual([json.loads(row[0])["line"] for row in rows], [20.5, 21.5])

    def test_invalid_json_number_does_not_poison_cache(self):
        with patch("nfl.storage.urllib.request.urlopen", return_value=FakeResponse({"value": float("nan")})):
            result = self.cache.fetch_json(self.url, "Fixture source")
        self.assertIsNone(result["data"])
        self.assertTrue(result["meta"]["stale"])
        self.assertEqual(self.cache.status()["snapshot_count"], 0)


class AppRouteTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.app = object.__new__(Application)
        self.app.cache = Cache(Path(self.temp.name) / "nfl.sqlite3")
        self.app.provider = NFLProvider(self.app.cache)
        self.app.history = None

    def tearDown(self):
        self.temp.cleanup()

    def player_fixture(self):
        rows = [
            {"date": "2026-11-01T18:00:00Z", "event_id": "1", "season_type": 2, "stats": {"completions": 20}},
            {"date": "2026-11-08T18:00:00Z", "event_id": "2", "season_type": 2, "stats": {"completions": 30}},
            {"date": "2026-11-15T18:00:00Z", "event_id": "3", "season_type": 2, "stats": {"completions": 50}},
            {"date": "2026-01-15T18:00:00Z", "event_id": "4", "season_type": 3, "stats": {"completions": 100}},
            {"date": None, "event_id": "5", "season_type": 2, "stats": {"completions": 100}},
        ]
        self.app.provider = Mock()
        self.app.provider.game.return_value = {"data": {"event": {"date": "2026-11-29T18:00:00Z", "home": {"id": "2", "abbreviation": "MIN"}, "away": {"id": "1", "abbreviation": "ATL"}}}}
        self.app.provider.player_log.return_value = {"data": {"events": rows}, "meta": {"fetched_at": "2026-11-27T18:00:00Z", "stale": False}}
        self.app.provider.player_availability.return_value = {"data": {"status": None, "report": None}, "meta": {}}

    def test_player_analysis_filters_actual_date_and_regular_season(self):
        self.player_fixture()
        result = self.app.get("/api/player", {"id": ["1"], "season": ["2026"], "before": ["2026-11-08T18:00:00Z"], "line": ["20.5"]})
        self.assertEqual(result["analysis"]["season"]["n"], 1)
        self.assertEqual(result["analysis"]["season"]["mean"], 20)
        self.assertEqual(result["cutoff"], "2026-11-08T18:00:00Z")
        # Retrieval time remains current, even when the performance cutoff is old.
        self.assertEqual(result["log"]["meta"]["fetched_at"], "2026-11-27T18:00:00Z")

    def test_known_out_withholds_legacy_estimate_but_keeps_history(self):
        self.player_fixture()
        self.app.history = Mock()
        self.app.history.player.return_value = {"data": {"gsis_id": "fixture-player"}}
        with patch("nfl.model.forecast", return_value={"mean": 22, "interval": {"lower": 15, "upper": 30}, "eligible": True}), \
             patch("nfl.model_v2.forecast_v2", return_value={"available": False, "availability": "reported_out"}), \
             patch("nfl.model_v3.forecast_v3", return_value={"available": True, "mean": 22.4}):
            result = self.app.get("/api/player", {"id": ["1"], "season": ["2026"], "game": ["123"], "before": ["2026-11-29T18:00:00Z"], "line": ["20.5"]})
        self.assertIsNone(result["forecast"]["mean"])
        self.assertIsNone(result["forecast"]["interval"])
        self.assertEqual(result["forecast"]["availability"], "reported_out")
        self.assertFalse(result["v3_forecast"]["available"])
        self.assertIsNone(result["v3_forecast"]["mean"])
        self.assertEqual(result["v3_forecast"]["availability"], "reported_out")
        self.assertEqual(result["analysis"]["season"]["n"], 3)

    def test_invalid_cutoff_is_rejected_instead_of_ignoring_filter(self):
        self.player_fixture()
        with self.assertRaises(ValueError):
            self.app.get("/api/player", {"id": ["1"], "season": ["2026"], "before": ["not-a-date"]})

    def test_opportunities_use_matched_identity_and_selected_cutoff(self):
        self.player_fixture()
        self.app.history = Mock()
        self.app.history.player.return_value = {"data": {"gsis_id": "00-0039074"}}
        self.app.opportunities = Mock()
        expected = {"data": {"rows": []}, "meta": {"stale": True, "error": "Source expired"}}
        self.app.opportunities.player.return_value = expected
        result = self.app.get("/api/player", {"id": ["1"], "season": ["2026"], "before": ["2026-11-29T18:00:00Z"]})
        self.app.opportunities.player.assert_called_once_with("00-0039074", 2026, "2026-11-29T18:00:00Z")
        self.assertEqual(result["opportunities"], expected)
        self.app.history.player.return_value = {"data": {"gsis_id": None}}
        self.app.opportunities.reset_mock()
        result = self.app.get("/api/player", {"id": ["1"], "season": ["2026"]})
        self.assertIsNone(result["opportunities"])
        self.app.opportunities.player.assert_not_called()

    def test_current_roster_gate_withholds_only_unconfirmed_upcoming_previews(self):
        for status in ("listed_active", "not_listed", "listed_inactive", "unknown"):
            with self.subTest(status=status):
                self.player_fixture()
                self.app.provider.player_roster_status.return_value = {"data": {"status": status}, "meta": {}}
                self.app.history = Mock()
                self.app.history.player.return_value = {"data": {"gsis_id": "00-0036212"}}
                with patch("run_nfl.datetime", wraps=datetime) as clock, \
                     patch("nfl.model.forecast", return_value={"mean": 20, "eligible": True}), \
                     patch("nfl.model_v2.forecast_v2", return_value={"available": True, "mean": 21, "projected_snaps": 50, "features": {"projected_snaps": 50}, "baseline_mean5": 20}), \
                     patch("nfl.model_v3.forecast_v3", return_value={"available": True, "mean": 21.5, "over_probability": 0.58}):
                    clock.now.return_value = datetime(2026, 11, 28, tzinfo=timezone.utc)
                    result = self.app.get("/api/player", {"id": ["1"], "season": ["2026"], "game": ["123"], "team_id": ["1"], "before": ["2026-11-29T18:00:00Z"]})
                self.app.provider.player_roster_status.assert_called_once_with("1", "1")
                self.assertEqual(result["analysis"]["season"]["n"], 3)
                self.assertEqual(result["current_roster"]["data"]["status"], status)
                if status == "listed_active":
                    self.assertEqual(result["forecast"]["mean"], 20)
                    self.assertEqual(result["candidate_forecast"]["mean"], 21)
                    self.assertTrue(result["v3_forecast"]["available"])
                    self.assertEqual(result["v3_forecast"]["mean"], 21.5)
                else:
                    self.assertIsNone(result["forecast"]["mean"])
                    self.assertFalse(result["candidate_forecast"]["available"])
                    self.assertIsNone(result["candidate_forecast"]["mean"])
                    self.assertIsNone(result["candidate_forecast"]["projected_snaps"])
                    self.assertTrue(result["candidate_forecast"]["operational_withheld"])
                    self.assertNotIn("features", result["candidate_forecast"])
                    self.assertNotIn("baseline_mean5", result["candidate_forecast"])
                    self.assertFalse(result["v3_forecast"]["available"])
                    self.assertIsNone(result["v3_forecast"]["mean"])
                    self.assertTrue(result["v3_forecast"]["operational_withheld"])

    def test_current_roster_is_not_applied_to_a_past_kickoff(self):
        self.player_fixture()
        self.app.provider.game.return_value["data"]["event"]["date"] = "2026-11-08T18:00:00Z"
        with patch("run_nfl.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 28, tzinfo=timezone.utc)
            result = self.app.get("/api/player", {"id": ["1"], "season": ["2026"], "game": ["123"], "team_id": ["1"], "before": ["2026-11-08T18:00:00Z"]})
        self.app.provider.player_roster_status.assert_not_called()
        self.assertIsNone(result["current_roster"])
        self.assertEqual(result["analysis"]["season"]["mean"], 20)

    def test_roster_lookup_resolves_team_from_selected_game_if_team_id_omitted(self):
        self.player_fixture()
        self.app.provider.player_roster_status.return_value = {"data": {"status": "not_listed"}, "meta": {}}
        with patch("run_nfl.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 28, tzinfo=timezone.utc)
            result = self.app.get("/api/player", {"id": ["1"], "season": ["2026"], "game": ["123"], "team": ["ATL"], "before": ["2026-11-29T18:00:00Z"]})
        self.app.provider.player_roster_status.assert_called_once_with("1", "1")
        self.assertTrue(result["forecast"]["operational_withheld"])

    def test_game_roster_guard_cannot_be_bypassed_by_missing_cutoff_or_wrong_team(self):
        self.player_fixture()
        self.app.provider.player_roster_status.return_value = {"data": {"status": "listed_active"}, "meta": {}}
        with patch("run_nfl.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 11, 28, tzinfo=timezone.utc)
            result = self.app.get("/api/player", {"id": ["1"], "season": ["2026"], "game": ["123"], "team": ["ATL"], "team_id": ["99"]})
        self.app.provider.player_roster_status.assert_not_called()
        self.assertEqual(result["current_roster"]["data"]["status"], "unknown")
        self.assertTrue(result["forecast"]["operational_withheld"])
        self.assertEqual(result["cutoff"], "2026-11-29T18:00:00+00:00")

    def test_game_kickoff_conflict_rejects_stale_or_backdated_request(self):
        self.player_fixture()
        with self.assertRaisesRegex(ValueError, "does not match"):
            self.app.get("/api/player", {"id": ["1"], "season": ["2026"], "game": ["123"], "team_id": ["1"], "before": ["2026-11-08T18:00:00Z"]})
        self.app.provider.player_log.assert_not_called()

    def test_advanced_sync_derives_opportunities_after_source_refresh(self):
        calls = []
        self.app.advanced = Mock()
        self.app.opportunities = Mock()
        self.app.advanced.refresh.side_effect = lambda season: calls.append("source") or {"data": {"season": season}, "meta": {"stale": False}}
        self.app.opportunities.refresh.side_effect = lambda season: calls.append("derived") or {"data": {}, "meta": {"stale": True, "error": "Bad source"}}
        result = self.app.post("/api/advanced/refresh", {"season": 2026})
        self.assertEqual(calls, ["source", "derived"])
        self.assertTrue(result["meta"]["stale"])
        self.assertEqual(result["data"]["opportunities"]["meta"]["error"], "Bad source")

    def test_v3_report_route_returns_valid_payload(self):
        result = self.app.get("/api/model/v3/report", {})
        self.assertIn("available", result)
        if result["available"]:
            self.assertIn("markets", result["report"])

    def test_free_props_parses_multipage_dedupes_and_handles_empty(self):
        page1 = {
            "pageCount": 2,
            "items": [
                {
                    "type": {"id": "12", "name": "Total Rushing Yards (incl. overtime)"},
                    "athlete": {"$ref": "http://sports.core.api.espn.com/v2/sports/football/leagues/nfl/seasons/2026/athletes/4426385?lang=en"},
                    "current": {"target": {"value": 77.5}},
                    "open": {"target": {"value": 75.5}},
                    "lastUpdated": "2026-11-29T15:00Z",
                },
                {
                    "type": {"id": "12", "name": "Total Rushing Yards (incl. overtime)"},
                    "athlete": {"$ref": "http://sports.core.api.espn.com/v2/sports/football/leagues/nfl/seasons/2026/athletes/4426385?lang=en"},
                    "current": {"target": {"value": 90.0}},  # alt line duplicate should be ignored
                },
                {
                    "type": {"id": "31", "name": "Anytime Touchdown Scorer"},  # unmapped type ignored
                    "athlete": {"$ref": "http://sports.core.api.espn.com/v2/sports/football/leagues/nfl/seasons/2026/athletes/4426385?lang=en"},
                    "current": {},
                },
            ],
        }
        page2 = {
            "pageCount": 2,
            "items": [
                {
                    "type": {"id": "13", "name": "Total Receiving Yards (incl. overtime)"},
                    "athlete": {"$ref": "http://sports.core.api.espn.com/v2/sports/football/leagues/nfl/seasons/2026/athletes/4262921?lang=en"},
                    "current": {"target": {"value": 86.5}},
                    "open": {"target": {"value": 85.5}},
                }
            ],
        }
        with patch.object(self.app.provider, "_fetch", side_effect=[(page1, {"stale": False}), (page2, {"stale": False})]):
            out = self.app.get("/api/free-props", {"id": ["401873084"]})
        self.assertEqual(len(out["data"]["props"]), 2)
        bijan = out["data"]["by_player"]["4426385"]["rushing_yards"]
        self.assertEqual(bijan["line"], 77.5)
        self.assertEqual(bijan["move"], 2.0)
        self.assertEqual(out["data"]["by_player"]["4262921"]["receiving_yards"]["line"], 86.5)

        with patch.object(self.app.provider, "_fetch", return_value=({}, {"stale": True, "error": "404"})):
            empty = self.app.get("/api/free-props", {"id": ["401873084"]})
        self.assertEqual(empty["data"]["props"], [])
        self.assertEqual(empty["data"]["by_player"], {})

        with self.assertRaises(ValueError):
            self.app.get("/api/free-props", {"id": ["../bad"]})

    def test_invalid_route_identifiers_do_not_reach_network(self):
        with patch.object(self.app.cache, "fetch_json") as fetch:
            for path, params in (("/api/game", {"id": ["../bad"]}), ("/api/spread", {"team": ["../bad"]}), ("/api/game", {"id": ["1"], "season": ["1700"]})):
                with self.subTest(path=path, params=params), self.assertRaises(ValueError):
                    self.app.get(path, params)
            fetch.assert_not_called()


class QuietHandler(Handler):
    def log_message(self, *args):
        pass


class HttpBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        app = object.__new__(Application)
        app.cache = Cache(Path(self.temp.name) / "nfl.sqlite3")
        app.provider = NFLProvider(app.cache)
        app.history = None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
        self.server.app = app
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=1)
        self.temp.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=3)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_external_host_and_origin_cannot_read_or_write(self):
        status, _, _ = self.request("GET", "/api/status", headers={"Host": "attacker.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.request("POST", "/api/notes", body='{"notes":"bad"}', headers={"Origin": "https://attacker.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/api/odds", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        self.assertEqual(self.server.app.cache.notes(), [])

    def test_unknown_paths_traversal_and_nonobject_body_rejected(self):
        self.assertEqual(self.request("GET", "/api/not-real")[0], 404)
        self.assertEqual(self.request("GET", "/../run_nfl.py")[0], 404)
        self.assertEqual(self.request("POST", "/api/notes", body='["not-an-object"]')[0], 400)

    def test_note_roundtrip_csv_and_invalid_american_odds(self):
        body = json.dumps({"player": "Example Player", "market": "completions", "line": 20.5, "odds": -110, "notes": "=1+1"})
        status, _, raw = self.request("POST", "/api/notes", body=body)
        self.assertEqual(status, 200)
        ident = json.loads(raw)["id"]
        status, headers, csv = self.request("GET", "/api/notes.csv")
        self.assertEqual(status, 200)
        self.assertIn("text/csv", headers["Content-Type"])
        self.assertIn("'=1+1", csv.decode())
        self.assertEqual(self.request("POST", "/api/notes", body='{"odds":0}')[0], 400)
        self.assertEqual(self.request("DELETE", f"/api/notes?id={ident}")[0], 200)
        self.assertEqual(self.server.app.cache.notes(), [])


if __name__ == "__main__":
    unittest.main()
