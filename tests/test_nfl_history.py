import csv
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from nfl.history import HistoryStore


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = HistoryStore(self.temp.name)

    def seed(self, dataset, rows):
        csv_path, meta_path = self.store._paths(dataset, 2026)
        fields = sorted(set().union(*(row.keys() for row in rows)))
        with csv_path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows(rows)
        meta_path.write_text(json.dumps({"fetched_at": datetime.now(timezone.utc).isoformat(), "rows": len(rows)}))

    def seed_player(self):
        self.seed("rosters", [{"season": "2026", "team": "BUF", "espn_id": "3918298", "gsis_id": "GSIS1", "pfr_id": "AlleJo02"}])
        self.seed("player_stats", [
            {"season": "2026", "week": "1", "season_type": "REG", "game_id": "2026_01_BUF_NYJ", "player_id": "GSIS1", "player_display_name": "Josh Allen", "team": "BUF", "opponent_team": "NYJ", "completions": "22", "attempts": "30", "carries": "5", "rushing_yards": "0", "target_share": "", "passing_cpoe": "3.5"},
            {"season": "2026", "week": "1", "season_type": "REG", "game_id": "2026_01_BUF_NYJ", "player_id": "GSIS2", "player_display_name": "James Cook", "team": "BUF", "opponent_team": "NYJ", "carries": "15"},
        ])
        self.seed("snap_counts", [{"season": "2026", "game_id": "2026_01_BUF_NYJ", "pfr_player_id": "AlleJo02", "offense_snaps": "60", "offense_pct": "1.0"}])
        self.seed("schedules", [{"season": "2026", "week": "1", "game_id": "2026_01_BUF_NYJ", "gameday": "2026-09-13", "home_team": "NYJ", "away_team": "BUF", "home_score": "17", "away_score": "24", "espn": "12345"}])

    def test_player_joins_ids_preserves_missing_and_derives_opportunity(self):
        self.seed_player()
        result = self.store.player("3918298", "Josh Allen", "BUF", 2026)
        row = result["data"]["rows"][0]
        self.assertEqual(result["data"]["match_method"], "espn_id -> roster gsis_id")
        self.assertEqual(row["event_id"], "12345")
        self.assertEqual(row["home_away"], "away")
        self.assertEqual(row["result"], "W 24-17")
        self.assertEqual(row["stats"]["rushing_yards"], 0)
        self.assertIsNone(row["stats"]["receiving_yards"])
        self.assertIsNone(row["usage"]["target_share"])
        self.assertEqual(row["usage"]["team_rush_share"], 0.25)
        self.assertEqual(row["usage"]["offense_snap_pct"], 1)
        self.assertEqual(row["stats"]["passing_cpoe"], 3.5)

    def test_verified_overlay_recovers_explicit_zero_without_overwriting(self):
        # Use a nested directory so the sibling overlay remains inside this test.
        self.store = HistoryStore(Path(self.temp.name) / "nfl-history")
        self.seed_player()
        self.seed("schedules", [
            {"season":"2026", "week":"1", "game_id":"2026_01_BUF_NYJ", "gameday":"2026-09-13", "home_team":"NYJ", "away_team":"BUF", "home_score":"17", "away_score":"24", "espn":"12345"},
            {"season":"2026", "week":"2", "game_id":"2026_02_BUF_MIA", "gameday":"2026-09-20", "home_team":"MIA", "away_team":"BUF", "home_score":"17", "away_score":"24", "espn":"67890"},
        ])
        proof = {"response_sha256":"verified-source-hash", "zero_inference":False}
        recovery = {"season":2026,"week":2,"player_id":"GSIS1","event_id":"2026_02_BUF_MIA", "name":"Josh Allen","team":"BUF","opponent":"MIA", "completed":True, "stats":{"completions":0,"passing_attempts":0}, "offense_snaps":1,"offense_snap_pct":.02,"reconciliation":proof}
        overlay = Path(self.temp.name) / "nfl-reconciliation" / "overlay.json"
        overlay.parent.mkdir()
        overlay.write_text(json.dumps({"rows":[recovery, {**recovery,"event_id":"2026_01_BUF_NYJ","stats":{"completions":999}}]}))
        result = self.store.player("3918298","Josh Allen","BUF",2026,before="2026-09-21")
        self.assertEqual([r["stats"]["completions"] for r in result["data"]["rows"]], [0,22])
        self.assertEqual(result["data"]["summary"]["verified_recovered_games"],1)
        self.assertEqual(result["data"]["rows"][0]["usage"]["offense_snaps"],1)
        self.assertIsNone(result["data"]["rows"][0]["stats"]["receiving_yards"])
        before = self.store.player("3918298","Josh Allen","BUF",2026,before="2026-09-20")
        self.assertEqual(len(before["data"]["rows"]),1)

    def test_overlay_without_source_evidence_is_not_accepted(self):
        self.store = HistoryStore(Path(self.temp.name) / "nfl-history")
        self.seed_player()
        overlay = Path(self.temp.name) / "nfl-reconciliation" / "overlay.json"
        overlay.parent.mkdir()
        overlay.write_text(json.dumps({"rows":[{"season":2026,"completed":True,"player_id":"GSIS1","event_id":"unknown","stats":{"completions":0},"reconciliation":{"zero_inference":True}}]}))
        result = self.store.player("3918298","Josh Allen","BUF",2026)
        self.assertEqual(result["data"]["summary"]["verified_recovered_games"],0)

    def test_ambiguous_espn_mapping_withholds_history(self):
        self.seed_player()
        self.seed("rosters", [
            {"season": "2026", "team": "BUF", "espn_id": "3918298", "gsis_id": "GSIS1", "pfr_id": "AlleJo02"},
            {"season": "2026", "team": "BUF", "espn_id": "3918298", "gsis_id": "GSIS2", "pfr_id": "Other"},
        ])
        result = self.store.player("3918298", "Josh Allen", "BUF", 2026)
        self.assertEqual(result["data"]["rows"], [])
        self.assertIn("several players", result["data"]["notes"][0])

    def test_unique_name_team_fallback_and_fuzzy_name_refused(self):
        self.seed_player()
        good = self.store.player("unmapped", "Josh Allen", "BUF", 2026)
        self.assertEqual(len(good["data"]["rows"]), 1)
        self.assertIn("exact normalized", good["data"]["match_method"])
        bad = self.store.player("unmapped", "J. Allen", "BUF", 2026)
        self.assertEqual(bad["data"]["rows"], [])

    def test_incomplete_game_is_excluded(self):
        self.seed_player()
        self.seed("schedules", [{"season": "2026", "game_id": "2026_01_BUF_NYJ", "gameday": "2026-09-13", "home_team": "NYJ", "away_team": "BUF", "home_score": "", "away_score": ""}])
        result = self.store.player("3918298", "Josh Allen", "BUF", 2026)
        self.assertEqual(result["data"]["rows"], [])

    def test_before_cutoff_excludes_same_day_and_recomputes_summary(self):
        self.seed_player()
        result = self.store.player("3918298", "Josh Allen", "BUF", 2026, before="2026-09-13T20:00:00-04:00")
        self.assertEqual(result["data"]["before_date_et"], "2026-09-13")
        self.assertEqual(result["data"]["rows"], [])
        self.assertEqual(result["data"]["summary"]["games"], 0)
        self.assertEqual(result["data"]["summary"]["offense_snaps"]["sample_size"], 0)
        self.assertIsNone(result["data"]["summary"]["offense_snaps"]["last5_average"])
        later = self.store.player("3918298", "Josh Allen", "BUF", 2026, before="2026-09-14")
        self.assertEqual(later["data"]["summary"]["games"], 1)
        self.assertEqual(later["data"]["summary"]["offense_snaps"]["last5_average"], 60)

    def test_before_cutoff_converts_utc_to_eastern_date(self):
        self.seed_player()
        result = self.store.player("3918298", "Josh Allen", "BUF", 2026, before="2026-09-14T01:00:00Z")
        self.assertEqual(result["data"]["before_date_et"], "2026-09-13")
        self.assertEqual(result["data"]["rows"], [])
        later = self.store.player("3918298", "Josh Allen", "BUF", 2026, before="2026-09-14T05:00:00Z")
        self.assertEqual(later["data"]["summary"]["games"], 1)

    def test_before_cutoff_excludes_undated_games(self):
        self.seed_player()
        self.seed("schedules", [{"season": "2026", "game_id": "2026_01_BUF_NYJ", "gameday": "", "home_team": "NYJ", "away_team": "BUF", "home_score": "17", "away_score": "24"}])
        result = self.store.player("3918298", "Josh Allen", "BUF", 2026, before="2026-09-14")
        self.assertEqual(result["data"]["rows"], [])

    def test_rejects_invalid_cutoff(self):
        with self.assertRaises(ValueError):
            self.store.player("1", "Player", "BUF", 2026, before="not-a-date")

    def test_failed_refresh_preserves_cached_file_and_marks_stale(self):
        self.seed_player()
        path, _ = self.store._paths("player_stats", 2026)
        before = path.read_bytes()
        with patch("nfl.history.urllib.request.urlopen", side_effect=TimeoutError("source timed out")):
            meta = self.store._download("player_stats", 2026)
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(meta["stale"])
        self.assertTrue(meta["available"])
        self.assertIn("TimeoutError", meta["error"])

    def test_changed_csv_schema_does_not_replace_cache(self):
        self.seed_player()
        path, _ = self.store._paths("player_stats", 2026)
        before = path.read_bytes()

        class Response(io.BytesIO):
            headers = {}

        with patch("nfl.history.urllib.request.urlopen", return_value=Response(b"bad,columns\n1,2\n")):
            meta = self.store._download("player_stats", 2026)
        self.assertEqual(path.read_bytes(), before)
        self.assertIn("columns changed", meta["error"])

    def test_no_data_returns_actionable_gap_without_network(self):
        with patch("nfl.history.urllib.request.urlopen", side_effect=AssertionError("unexpected request")):
            result = self.store.player("1", "Player", "BUF", 2026)
            status = self.store.status(2026)
        self.assertEqual(result["data"]["rows"], [])
        self.assertFalse(status["data"]["downloaded"])

    def test_rejects_invalid_season_paths(self):
        for season in ("../../etc", "2026.0", True, 1998):
            with self.assertRaises(ValueError):
                self.store.refresh(season)


if __name__ == "__main__":
    unittest.main()
