from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from nfl.paper import PaperJournal


A = "a" * 64
B = "b" * 64
C = "c" * 64
D = "d" * 64


def forecast(model=A, value=20, market="completions", batch="2026-11-27T15:00:00Z"):
    return {"game_id": "2026_12_NO_CIN", "player_id": "00-player", "market": market,
            "model_hash": model, "model_name": "test model", "model_frozen_at": "2026-11-27T14:00:00Z",
            "trained_through": "2026-11-26", "features_hash": C, "data_hashes": {"stats": D},
            "source_as_of": {"stats": "2026-11-27T13:00:00Z"}, "source_artifacts": ["/tmp/stats.json"],
            "kickoff": "2026-11-29T18:00:00Z", "prediction": value, "batch_id": batch}


def outcome(value=21, market="completions", source_hash=D):
    return {"game_id": "2026_12_NO_CIN", "player_id": "00-player", "market": market,
            "completed": True, "verified": True, "actual": value,
            "source": {"sha256": source_hash, "path": "/tmp/verified-outcomes.json",
                       "fetched_at": "2026-11-30T12:00:00Z", "as_of": "2026-11-29T22:00:00Z"},
            "completed_at": "2026-11-29T21:30:00Z"}


class PaperJournalTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.now = datetime.fromisoformat("2026-11-27T15:00:00+00:00")
        self.journal = PaperJournal(Path(self.directory.name) / "paper.sqlite3", clock=lambda: self.now)

    def tearDown(self):
        self.directory.cleanup()

    def after_game(self):
        self.now = datetime.fromisoformat("2026-11-30T15:00:00+00:00")

    def test_future_forecast_records_server_time_and_hashes(self):
        result = self.journal.record_forecast(forecast())
        self.assertTrue(result["inserted"])
        self.assertEqual(result["observed_at"], self.now.isoformat())
        self.assertEqual(result["horizon"], "24-72h")
        self.assertEqual(result["data_hashes"], {"stats": D})
        self.assertEqual(len(result["body_hash"]), 64)

    def test_historical_and_same_kickoff_forecasts_rejected(self):
        for instant in ("2026-11-29T18:00:00+00:00", "2026-11-30T15:00:00+00:00"):
            self.now = datetime.fromisoformat(instant)
            with self.assertRaisesRegex(ValueError, "before kickoff"):
                self.journal.record_forecast(forecast())
        self.assertEqual(self.journal.status()["n"], 0)

    def test_backdated_observation_payload_cannot_create_prospective_record(self):
        self.after_game()
        payload = {**forecast(), "observed_at": "2026-11-27T15:00:00Z"}
        with self.assertRaisesRegex(ValueError, "assigned by the server"):
            self.journal.record_forecast(payload)

    def test_future_sources_freezing_training_rejected(self):
        payloads = [
            {**forecast(), "source_as_of": {"stats": "2026-11-27T16:00:00Z"}},
            {**forecast(), "model_frozen_at": "2026-11-27T16:00:00Z"},
            {**forecast(), "trained_through": "2026-11-28"},
        ]
        for payload in payloads:
            with self.subTest(payload=payload), self.assertRaises(ValueError):
                self.journal.record_forecast(payload)

    def test_naive_timestamps_bad_hashes_and_nonfinite_predictions_rejected(self):
        for field, value in (("kickoff", "2026-11-29T18:00:00"), ("model_hash", "not-a-hash"),
                             ("features_hash", "a" * 63), ("prediction", float("nan")), ("prediction", True)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.journal.record_forecast({**forecast(), field: value})

    def test_duplicate_batch_idempotent_but_changed_content_rejected(self):
        first = self.journal.record_forecast(forecast())
        self.now = datetime.fromisoformat("2026-11-27T15:01:00+00:00")
        second = self.journal.record_forecast(forecast())
        self.assertFalse(second["inserted"])
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(first["observed_at"], second["observed_at"])
        with self.assertRaisesRegex(ValueError, "already frozen"):
            self.journal.record_forecast(forecast(value=25))

    def test_new_hourly_batches_preserve_each_forecast(self):
        self.journal.record_forecast(forecast())
        self.now = datetime.fromisoformat("2026-11-27T16:00:00+00:00")
        self.journal.record_forecast(forecast(value=23, batch="2026-11-27T16:00:00Z"))
        self.assertEqual(self.journal.status()["n"], 2)

    def test_sqlite_rejects_mutation_of_forecasts_and_outcomes(self):
        self.journal.record_forecast(forecast())
        self.after_game()
        self.journal.record_outcome(outcome())
        for table in ("forecasts", "outcomes"):
            for statement in (f"DELETE FROM {table}", f"UPDATE {table} SET market='other'"):
                with self.subTest(statement=statement), self.assertRaises(sqlite3.IntegrityError):
                    with self.journal.db() as db:
                        db.execute(statement)

    def test_future_unverified_and_missing_outcomes_never_grade(self):
        self.journal.record_forecast(forecast())
        with self.assertRaises(ValueError):
            self.journal.record_outcome(outcome())
        self.after_game()
        for change in ({"actual": None}, {"completed": False}, {"verified": False}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.journal.record_outcome({**outcome(), **change})
        self.assertEqual(self.journal.status()["graded_player_game_markets"], 0)

    def test_outcome_timestamp_before_kickoff_or_after_observation_rejected(self):
        self.journal.record_forecast(forecast())
        self.after_game()
        for source_time in ("2026-11-27T15:00:00Z", "2026-12-01T15:00:00Z"):
            payload = outcome()
            payload["source"]["as_of"] = source_time
            with self.assertRaises(ValueError):
                self.journal.record_outcome(payload)

    def test_explicit_zero_is_graded_and_revisions_are_append_only(self):
        self.journal.record_forecast(forecast())
        self.after_game()
        first = self.journal.record_outcome(outcome(0))
        self.assertTrue(first["inserted"])
        self.assertFalse(self.journal.record_outcome(outcome(0))["inserted"])
        correction = self.journal.record_outcome(outcome(1, source_hash=C))
        self.assertTrue(correction["inserted"])
        self.assertEqual(self.journal.status()["outcome_revisions"], 2)

    def test_grade_rows_requires_unique_explicit_completed_rows(self):
        self.journal.record_forecast(forecast())
        self.after_game()
        row = {"event_id": "2026_12_NO_CIN", "player_id": "00-player", "completed": True, "stats": {"completions": None}}
        result = self.journal.grade_rows([row], outcome()["source"])
        self.assertEqual(result["reasons"], {"missing_outcome": 1})
        row["stats"]["completions"] = 0
        result = self.journal.grade_rows([row, row], outcome()["source"])
        self.assertEqual(result["reasons"], {"ambiguous_player_game_rows": 1})
        result = self.journal.grade_rows([row], outcome()["source"])
        self.assertEqual(result["graded"], 1)

    def test_matched_comparison_uses_latest_verified_outcome(self):
        self.journal.record_forecast(forecast(A, 20))
        self.journal.record_forecast(forecast(B, 23))
        self.after_game()
        self.journal.record_outcome(outcome(21))
        report = self.journal.compare_models(A, B)
        metric = report["markets"]["completions"]
        self.assertEqual(metric["model_a"]["mae"], 1)
        self.assertEqual(metric["model_b"]["mae"], 2)
        self.journal.record_outcome(outcome(23, source_hash=C))
        metric = self.journal.compare_models(A, B)["markets"]["completions"]
        self.assertEqual(metric["model_a"]["mae"], 3)
        self.assertEqual(metric["model_b"]["mae"], 0)
        self.assertEqual(metric["mae_change_b_minus_a"], -3)

    def test_different_snapshots_or_observation_windows_not_compared(self):
        self.journal.record_forecast(forecast(A))
        changed = forecast(B)
        changed["data_hashes"] = {"stats": C}
        self.journal.record_forecast(changed)
        self.after_game()
        self.journal.record_outcome(outcome())
        report = self.journal.compare_models(A, B)
        self.assertEqual(report["markets"], {})
        self.assertEqual(report["excluded_pairs"], {"different_input_snapshot": 1})

    def test_ungraded_future_results_never_enter_comparison(self):
        self.journal.record_forecast(forecast(A))
        self.journal.record_forecast(forecast(B))
        report = self.journal.compare_models(A, B)
        self.assertEqual(report["markets"], {})
        self.assertEqual(report["excluded_pairs"], {"ungraded_outcome": 1})

    def test_primary_comparison_counts_latest_eligible_pair_once(self):
        for instant, batch, prediction in [("2026-11-28T20:00:00+00:00", "early", 30),
                                           ("2026-11-29T10:00:00+00:00", "late", 21),
                                           ("2026-11-29T17:00:00+00:00", "too-close", 50)]:
            self.now = datetime.fromisoformat(instant)
            self.journal.record_forecast(forecast(A, 20, batch=batch))
            self.journal.record_forecast(forecast(B, prediction, batch=batch))
        self.after_game()
        self.journal.record_outcome(outcome(21))
        report = self.journal.compare_models(A, B, horizon="6-24h", latest_per_target=True, game_ids={"2026_12_NO_CIN"})
        self.assertEqual(report["markets"]["completions"]["model_b"]["n"], 1)
        self.assertEqual(report["markets"]["completions"]["model_b"]["mae"], 0)
        self.assertEqual(report["excluded_pairs"]["earlier_hourly_pairs"], 1)
        self.assertEqual(self.journal.compare_models(A, B, game_ids={"different-game"})["markets"], {})


if __name__ == "__main__":
    unittest.main()
