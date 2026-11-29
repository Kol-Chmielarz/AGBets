import copy
import json
from pathlib import Path
import tempfile
import unittest

from nfl.reconcile import candidate_rows, eastern_day, load_overlay, verify_log_row, verify_alias_profiles


def fixtures():
    return {
        "player_stats": [],
        "rosters": [{"season": "2026", "gsis_id": "00-001", "pfr_id": "Player00", "espn_id": "123.0", "full_name": "Test Receiver"}],
        "schedules": [{"season": "2026", "game_type": "REG", "game_id": "2026_01_SF_LA", "espn": "401234567", "gameday": "2026-09-10", "week": "1", "home_team": "LA", "away_team": "SF", "home_score": "7", "away_score": "27"}],
        "snap_counts": [{"season": "2026", "game_type": "REG", "game_id": "2026_01_SF_LA", "pfr_player_id": "Player00", "position": "WR", "offense_snaps": "21", "offense_pct": ".4", "team": "SF", "player": "Test Receiver"}],
    }


def response():
    return {"data": {"season": 2026, "athlete_id": "123", "events": [{
        "event_id": "401234567", "date": "2026-09-11T00:35:00Z", "opponent": "LAR", "season_type": 2,
        "completed": True, "stats": {"receptions": 0, "targets": 0, "receiving_yards": 0, "rushing_yards": None},
    }]}, "meta": {"url": "https://example.test/player/123", "fetched_at": "2026-11-27T20:00:00Z", "response_sha256": "abc", "response_file": "sample.json"}}


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.tables = fixtures()
        self.candidate = candidate_rows(self.tables, 2026, "2026-11-27")[0][0]

    def test_explicit_zero_preserved_missing_fields_stay_absent(self):
        row, error = verify_log_row(self.candidate, response())
        self.assertIsNone(error)
        self.assertEqual(row["stats"]["receptions"], 0)
        self.assertNotIn("rushing_yards", row["stats"])
        self.assertFalse(row["reconciliation"]["zero_inference"])
        self.assertEqual(row["home_away"], "away")

    def test_absent_event_is_not_a_zero(self):
        source = response()
        source["data"]["events"] = []
        row, error = verify_log_row(self.candidate, source)
        self.assertIsNone(row)
        self.assertEqual(error, "source_event_absent")

    def test_receiver_requires_targets_receptions_and_yards(self):
        for missing in ("targets", "receptions", "receiving_yards"):
            with self.subTest(missing=missing):
                source = response()
                del source["data"]["events"][0]["stats"][missing]
                row, error = verify_log_row(self.candidate, source)
                self.assertIsNone(row)
                self.assertEqual(error, "source_missing_position_outcomes")

    def test_exact_identity_season_date_opponent_and_completion_required(self):
        changes = [
            ("season", 2025, "source_season_mismatch"),
            ("athlete_id", "999", "source_player_mismatch"),
            ("date", "2026-09-12T00:35:00Z", "source_date_mismatch"),
            ("opponent", "KC", "source_opponent_mismatch"),
            ("completed", False, "source_not_completed_regular_season"),
            ("season_type", 1, "source_not_completed_regular_season"),
        ]
        for key, value, expected in changes:
            with self.subTest(key=key):
                source = response()
                obj = source["data"] if key in {"season", "athlete_id"} else source["data"]["events"][0]
                obj[key] = value
                self.assertEqual(verify_log_row(self.candidate, source), (None, expected))

    def test_conflicting_espn_ids_are_unresolved_and_no_name_fallback(self):
        self.tables["rosters"].append({**self.tables["rosters"][0], "espn_id": "456"})
        candidates, _ = candidate_rows(self.tables, 2026, "2026-11-27")
        self.assertEqual(candidates[0]["candidate_issue"], "missing_or_ambiguous_gsis_espn_identity")
        self.assertIsNone(candidates[0]["espn_player_id"])

    def test_conflicting_pfr_mapping_is_excluded(self):
        self.tables["rosters"].append({**self.tables["rosters"][0], "gsis_id": "00-002"})
        candidates, excluded = candidate_rows(self.tables, 2026, "2026-11-27")
        self.assertEqual(candidates, [])
        self.assertEqual(excluded["missing_or_ambiguous_pfr_gsis_identity"], 1)

    def test_cross_season_static_ids_recover_missing_mapping(self):
        original = copy.deepcopy(self.tables["rosters"][0])
        self.tables["rosters"][0]["pfr_id"] = ""
        previous = {**original, "season": "2025"}
        candidates, excluded = candidate_rows(self.tables, 2026, "2026-11-27", identity_rows=self.tables["rosters"] + [previous])
        self.assertEqual(candidates[0]["player_id"], "00-001")
        self.assertEqual(candidates[0]["espn_player_id"], "123")
        self.assertIsNone(candidates[0]["candidate_issue"])

    def test_ambiguous_cross_season_identity_fails_closed(self):
        conflicting = {**self.tables["rosters"][0], "season": "2025", "gsis_id": "00-OTHER"}
        candidates, excluded = candidate_rows(self.tables, 2026, "2026-11-27", identity_rows=self.tables["rosters"] + [conflicting])
        self.assertEqual(candidates, [])
        self.assertEqual(excluded["missing_or_ambiguous_pfr_gsis_identity"], 1)

    def test_espn_alias_requires_exact_name_birthdate_and_unique_season_id(self):
        roster = [{"full_name": "Chris Manhertz", "birth_date": "1992-04-10", "espn_id": "123"}]
        profiles = {ident: {"data": {"id": ident, "fullName": "Chris Manhertz", "dateOfBirth": "1992-04-10T07:00Z"}, "meta": {}}
                    for ident in ("123", "456")}
        self.assertEqual(verify_alias_profiles(roster, profiles), "123")
        profiles["456"]["data"]["dateOfBirth"] = "1992-10-04T07:00Z"
        self.assertIsNone(verify_alias_profiles(roster, profiles))
        profiles["456"]["data"]["dateOfBirth"] = "1992-04-10T07:00Z"
        profiles["456"]["data"]["fullName"] = "Chris M. Manhertz"
        self.assertIsNone(verify_alias_profiles(roster, profiles))

    def test_existing_rows_and_unplayed_games_are_not_reconciled(self):
        self.tables["player_stats"] = [{"season": "2026", "season_type": "REG", "player_id": "00-001", "game_id": "2026_01_SF_LA"}]
        self.assertEqual(candidate_rows(self.tables, 2026, "2026-11-27")[0], [])
        self.tables["player_stats"] = []
        self.tables["schedules"][0]["away_score"] = ""
        self.assertEqual(candidate_rows(self.tables, 2026, "2026-11-27")[0], [])

    def test_source_error_and_duplicate_events_fail_closed(self):
        source = response()
        source["meta"]["error"] = "HTTP 503"
        self.assertEqual(verify_log_row(self.candidate, source), (None, "source_error"))
        source = response()
        source["data"]["events"] *= 2
        self.assertEqual(verify_log_row(self.candidate, source), (None, "ambiguous_source_event"))

    def test_invalid_counts_and_inconsistent_attempts_rejected(self):
        for stats, reason in (({"receptions": -1}, "invalid_count_stat"), ({"targets": 1.5}, "invalid_count_stat"), ({"receptions": 1, "targets": 0}, "inconsistent_success_attempt_counts")):
            source = response()
            source["data"]["events"][0]["stats"].update(stats)
            self.assertEqual(verify_log_row(self.candidate, source), (None, reason))

    def test_eastern_calendar_matching_handles_evening_kickoff(self):
        self.assertEqual(eastern_day("2026-09-11T00:35:00Z"), "2026-09-10")
        self.assertIsNone(eastern_day("2026-09-11T00:35:00"))

    def test_overlay_schema_load_and_missing_path(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "overlay.json"
            self.assertEqual(load_overlay(path), [])
            path.write_text(json.dumps({"schema_version": 1, "rows": [self.candidate]}))
            self.assertEqual(load_overlay(path), [self.candidate])
            path.write_text(json.dumps({"schema_version": 2, "rows": []}))
            with self.assertRaises(ValueError):
                load_overlay(path)


if __name__ == "__main__":
    unittest.main()
