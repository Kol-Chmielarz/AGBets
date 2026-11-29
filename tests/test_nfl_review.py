from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nfl.paper import PaperJournal
from nfl.review import Archive, collect, upcoming_games, completed_confirmation
from nfl.refresh import due, reconciliation_changed
from nfl.storage import Cache
from nfl.live_context import valid_confirmation


class ReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.now = datetime(2026, 11, 27, 20, tzinfo=timezone.utc)
        self.game = {"game_id": "2026_12_NO_CIN", "season": "2026", "week": "12", "game_type": "REG",
                     "gameday": "2026-11-29", "gametime": "13:00", "home_team": "CIN", "away_team": "NO",
                     "home_score": "", "away_score": "", "espn": "123"}

    def tearDown(self):
        self.temp.cleanup()

    def test_upcoming_excludes_finished_past_and_unknown_time(self):
        games = {"ok": self.game, "past": {**self.game, "gameday": "2026-11-26"},
                 "done": {**self.game, "home_score": "24", "away_score": "7"},
                 "unknown": {**self.game, "gametime": ""}}
        self.assertEqual(upcoming_games(games, self.now), [self.game])

    def test_archive_detects_changed_input_and_damaged_receipt(self):
        archive = Archive(self.root / "archive")
        saved = archive.put(b"evidence")
        with self.assertRaises(ValueError):
            archive.put(b"changed", expected=saved["sha256"])
        Path(saved["path"]).write_bytes(b"tampered")
        with self.assertRaises(ValueError):
            archive.put(b"evidence")

    def test_collect_pairs_are_frozen_and_same_batch_is_idempotent(self):
        archive = Archive(self.root / "archive")
        journal = PaperJournal(self.root / "journal.db", clock=lambda: self.now)
        dataset = {"games": {self.game["game_id"]: self.game}, "player_ids": {
            "player": {"season": "2026", "team": "NO", "position": "QB", "full_name": "Fixture QB", "status": "ACT"}}}
        artifact = {"model_version": "fixture", "fitted_at": "2026-11-27T19:00:00+00:00", "trained_through": "2026-11-26"}
        baseline = {"version": "fixture", "frozen_at": "2026-11-27T19:00:00+00:00"}
        manifest = archive.json({"sources": ["fixture"]})
        preview = {"available": True, "mean": 22, "baseline_mean5": 20, "features": {"mean5": 20}, "feature_metadata": {}}
        args = (dataset, artifact, json.dumps(artifact).encode(), None, journal, archive, baseline, manifest)
        with patch("nfl.review.forecast_for_game", return_value=preview) as forecast:
            first = collect(*args)
            before = journal.forecasts()
            second = collect(*args)
            self.assertEqual(forecast.call_count, 2)  # two QB markets, only the first run
        self.assertEqual(first["inserted_forecasts"], 4)
        self.assertEqual(second["already_recorded_pairs"], 2)
        self.assertEqual(before, journal.forecasts())
        self.assertEqual({r["data_hashes"]["input_manifest"] for r in before}, {manifest["sha256"]})
        self.assertEqual({r["prediction"] for r in before}, {20, 22})

    def test_known_out_and_inactive_roster_are_not_recorded_as_zero(self):
        archive = Archive(self.root / "archive")
        journal = PaperJournal(self.root / "journal.db", clock=lambda: self.now)
        dataset = {"games": {self.game["game_id"]: self.game}, "player_ids": {
            "out": {"season": "2026", "team": "NO", "position": "QB", "status": "ACT"},
            "reserve": {"season": "2026", "team": "NO", "position": "QB", "status": "RES"}}}
        with patch("nfl.review.forecast_for_game", return_value={"available": False, "availability": "reported_out"}):
            result = collect(dataset, {}, b"{}", None, journal, archive, {"frozen_at": self.now.isoformat()}, archive.json({"s": 1}))
        self.assertEqual(journal.status()["n"], 0)
        self.assertEqual(result["skipped"]["reported_out"], 2)
        self.assertEqual(result["skipped"]["roster_not_active"], 1)

    def test_final_confirmation_requires_status_identity_date_and_scores(self):
        cache, archive = Cache(self.root / "cache.db"), Archive(self.root / "archive")
        game = {**self.game, "home_score": "24", "away_score": "10"}
        header = {"id": "123", "date": "2026-11-29T18:00:00Z", "competitions": [{
            "status": {"type": {"completed": True}}, "competitors": [
                {"homeAway": "home", "score": "24", "team": {"abbreviation": "CIN"}},
                {"homeAway": "away", "score": "10", "team": {"abbreviation": "NO"}}]}]}
        def save():
            with cache.db() as db:
                db.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?,?,?,?)", ("k", "ESPN", "https://site.api.espn.com/summary?event=123", json.dumps({"header": header}), 0, "2026-11-29T22:00:00Z"))
        save()
        self.assertIsNotNone(completed_confirmation(game, cache, archive))
        header["competitions"][0]["status"]["type"]["completed"] = False
        save()
        self.assertIsNone(completed_confirmation(game, cache, archive))
        header["competitions"][0]["status"]["type"]["completed"] = True
        header["competitions"][0]["competitors"][0]["team"]["abbreviation"] = "BUF"
        save()
        self.assertIsNone(completed_confirmation(game, cache, archive))

    def test_download_due_uses_local_age_not_old_upstream_date(self):
        meta = {"fetched_at": self.now.isoformat(), "last_modified": "Mon, 01 Jan 2024 00:00:00 GMT", "stale": True}
        self.assertFalse(due(meta, 3600, self.now + timedelta(minutes=5)))
        self.assertTrue(due(meta, 3600, self.now + timedelta(hours=2)))
        self.assertTrue(due({**meta, "error": "failed"}, 3600, self.now))

    def test_pregame_gate_rejects_stale_started_or_rescheduled_game(self):
        entry = {"game_id": self.game["game_id"], "espn_event_id": "123", "observed_at": self.now.isoformat(),
                 "summary_meta": {"fetched_at": self.now.isoformat(), "stale": False},
                 "kickoff": "2026-11-29T18:00:00Z", "status_state": "pre", "completed": False,
                 "home_team": "CIN", "away_team": "NO"}
        self.assertTrue(valid_confirmation(self.game, entry, self.now))
        self.assertFalse(valid_confirmation(self.game, entry, self.now + timedelta(hours=1)))
        self.assertFalse(valid_confirmation(self.game, {**entry, "status_state": "in"}, self.now))
        self.assertFalse(valid_confirmation(self.game, {**entry, "kickoff": "2026-11-29T21:00:00Z"}, self.now))
        self.assertFalse(valid_confirmation(self.game, {**entry, "away_team": "BUF"}, self.now))
        self.assertFalse(valid_confirmation(self.game, {**entry, "summary_meta": {**entry["summary_meta"], "stale": True}}, self.now))

    def test_reconciliation_is_triggered_by_changed_rows_not_clock(self):
        inputs = []
        for name in ("player_stats", "snap_counts", "rosters"):
            path = self.root / f"2026-{name}.csv"
            path.write_text(name)
            inputs.append({"path": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
        self.assertFalse(reconciliation_changed(self.root, {"input_files": inputs}, [2026]))
        (self.root / "2026-player_stats.csv").write_text("new outcomes")
        self.assertTrue(reconciliation_changed(self.root, {"input_files": inputs}, [2026]))


if __name__ == "__main__":
    unittest.main()
