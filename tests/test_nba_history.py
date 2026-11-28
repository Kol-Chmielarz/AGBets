import json
from pathlib import Path
import tempfile
import unittest

from nba.history import CollectionError, EmptySeasonResponse, HistoryCollector, atomic_json, parse_opening_box, regular_season_logs, select_cohort


def box_fixture():
    return {"header": {"season": {"year": 2025, "type": 2}, "competitions": [{
        "id": "42", "date": "2024-10-23T02:00Z", "status": {"type": {"completed": True}}}]},
        "boxscore": {"players": [{"team": {"id": str(team)}, "statistics": [{
            "labels": ["MIN", "PTS", "3PT"], "athletes": [{
                "athlete": {"id": str(team * 10 + index), "displayName": f"Player {team}-{index}"},
                "didNotPlay": False, "stats": ["30", "12", f"{index % 3}-{index + 2}"]}
                for index in range(5)]}]} for team in (1, 2)]}}


def log_fixture():
    return {"filters": [{"name": "season", "value": "2025"}], "labels": ["MIN", "3PT", "PTS"],
            "events": {
                "1": {"gameDate": "2024-10-23T02:00Z", "gameResult": "W", "atVs": "vs", "team": {"id": "9"}, "opponent": {"id": "18"}},
                "2": {"gameDate": "2024-10-25T02:00Z", "gameResult": "L", "atVs": "@", "team": {"id": "9"}, "opponent": {"id": "18"}},
                "3": {"gameDate": "2025-04-17T02:00Z", "gameResult": "W", "atVs": "vs"},
                "4": {"gameDate": "2025-04-22T02:00Z", "gameResult": "W", "atVs": "vs"},
            },
            "seasonTypes": [
                {"displayName": "2024-25 Regular Season", "categories": [{"events": [
                    {"eventId": "1", "stats": ["30", "0-7", "12"]},
                    {"eventId": "2", "stats": ["0", "0-0", "0"]}]}]},
                {"displayName": "2024-25 Play In Regular Season", "categories": [{"events": [
                    {"eventId": "3", "stats": ["30", "4-7", "22"]}]}]},
                {"displayName": "2024-25 Postseason", "categories": [{"events": [
                    {"eventId": "4", "stats": ["30", "5-8", "24"]}]}]},
            ]}


class NBAHistoryTests(unittest.TestCase):
    def test_cohort_is_opening_week_attempt_volume_with_numeric_tie_break(self):
        opening = [[{"id": "10", "name": "Ten", "openingWeek3pa": 5},
                    {"id": "2", "name": "Two", "openingWeek3pa": 7}],
                   [{"id": "10", "name": "Ten", "openingWeek3pa": 2},
                    {"id": "3", "name": "Three", "openingWeek3pa": 9}]]
        selected, participants = select_cohort(opening, 2)
        self.assertEqual([p["id"] for p in selected], ["3", "2"])
        self.assertEqual(participants, 3)
        reversed_result, _ = select_cohort(list(reversed(opening)), 2)
        self.assertEqual(selected, reversed_result)
        with self.assertRaises(CollectionError):
            select_cohort(opening, 4)

    def test_cohort_box_uses_eastern_opening_week_and_real_appearances(self):
        data = box_fixture()
        athletes = data["boxscore"]["players"][0]["statistics"][0]["athletes"]
        athletes.append({"athlete": {"id": "99", "displayName": "Did Not Play"},
                         "didNotPlay": True, "stats": []})
        result = parse_opening_box(data, "42")
        self.assertEqual(len(result), 10)
        self.assertNotIn("99", [p["id"] for p in result])
        self.assertEqual(result[0]["openingWeek3pa"], 2)
        # 03:00 UTC Oct 29 is still Oct 28 in New York and belongs to cohort.
        data["header"]["competitions"][0]["date"] = "2024-10-29T03:00Z"
        self.assertEqual(len(parse_opening_box(data, "42")), 10)
        data["header"]["competitions"][0]["date"] = "2024-10-29T23:00Z"
        with self.assertRaisesRegex(CollectionError, "unexpected game date"):
            parse_opening_box(data, "42")

    def test_incomplete_cohort_box_is_rejected_not_silently_reranked(self):
        data = box_fixture()
        data["boxscore"]["players"][0]["statistics"][0]["athletes"][0]["stats"][2] = "--"
        with self.assertRaisesRegex(CollectionError, "missing three-point"):
            parse_opening_box(data, "42")
        data = box_fixture()
        data["header"]["competitions"][0]["status"]["type"]["completed"] = False
        with self.assertRaisesRegex(CollectionError, "not confirmed complete"):
            parse_opening_box(data, "42")

    def test_unreported_minutes_all_zero_row_is_excluded_with_explicit_note(self):
        data = box_fixture()
        athletes = data["boxscore"]["players"][0]["statistics"][0]["athletes"]
        athletes.append({"athlete": {"id": "99", "displayName": "Inactive Row"},
                         "didNotPlay": False, "stats": ["--", "0", "0-0"]})
        notes = []
        result = parse_opening_box(data, "42", notes)
        self.assertEqual(len(result), 10)
        self.assertEqual(len(notes), 1)
        self.assertIn("unreported minutes", notes[0])
        athletes[-1]["stats"][2] = "1-2"
        with self.assertRaisesRegex(CollectionError, "unparseable appearance"):
            parse_opening_box(data, "42", [])

    def test_regular_logs_exclude_playin_postseason_and_dnp_but_keep_zero_makes(self):
        rows = regular_season_logs(log_fixture(), 2025)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], "1")
        self.assertEqual((rows[0]["fg3m"], rows[0]["fg3a"]), (0, 7))
        self.assertEqual(rows[0]["teamId"], "9")

    def test_wrong_or_missing_provider_season_is_rejected(self):
        data = log_fixture()
        with self.assertRaisesRegex(CollectionError, "Requested season 2026"):
            regular_season_logs(data, 2026)
        data["filters"] = []
        with self.assertRaisesRegex(CollectionError, "identified season None"):
            regular_season_logs(data, 2025)

    def test_explicit_empty_season_is_separate_from_malformed_or_wrong_season(self):
        league_only = {"filters": [{"name": "league", "value": "nba"}]}
        with self.assertRaisesRegex(EmptySeasonResponse, "not proof"):
            regular_season_logs(league_only, 2026)
        for malformed in ({}, {"error": "unavailable", **league_only}):
            with self.assertRaises(CollectionError) as context:
                regular_season_logs(malformed, 2026)
            self.assertNotIsInstance(context.exception, EmptySeasonResponse)
        wrong_season = {"filters": [{"name": "league", "value": "nba"},
                                     {"name": "season", "value": "2025"}]}
        with self.assertRaises(CollectionError) as context:
            regular_season_logs(wrong_season, 2026)
        self.assertNotIsInstance(context.exception, EmptySeasonResponse)

    def test_incorrect_game_year_is_rejected(self):
        data = log_fixture()
        data["events"]["1"]["gameDate"] = "2026-10-23T02:00Z"
        with self.assertRaisesRegex(CollectionError, "historical date window"):
            regular_season_logs(data, 2025)

    def test_atomic_write_preserves_previous_dataset_if_serialization_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "out.json"
            atomic_json(target, {"rows": [1]})
            with self.assertRaises(ValueError):
                atomic_json(target, {"bad": float("nan")})
            self.assertEqual(json.loads(target.read_text()), {"rows": [1]})
            atomic_json(target, {"rows": [2]})
            self.assertEqual(json.loads(target.read_text()), {"rows": [2]})

    def test_partial_collection_records_failed_season_and_warmup_separately(self):
        class FakeStore:
            path = Path("unused-cache.sqlite3")

            def get_json(self, url, **kwargs):
                data = log_fixture()
                return {"data": data, "url": url, "source": "ESPN historical player game log",
                        "fetchedAt": "2026-11-27T00:00:00+00:00", "stale": False}

        class FixedCohortCollector(HistoryCollector):
            def build_cohort(self, limit):
                return {"players": [{"id": "90", "name": "Historical Player", "openingWeek3pa": 20}],
                        "openingWeekParticipants": 400, "selectionGames": 52, "asOf": "2024-10-29"}, [], []

        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "data.json"
            collector = FixedCohortCollector(FakeStore(), progress=lambda *args, **kwargs: None)
            collector.limiter.wait = lambda: None
            result = collector.collect(1, [2025, 2026], output)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["counts"]["failedPlayerSeasons"], 1)
            self.assertEqual(result["counts"]["rows"], 1)
            self.assertEqual(result["counts"]["warmupRows"], 1)
            self.assertEqual(result["counts"]["eligibleRows"], 0)
            self.assertEqual(result["failedPlayerSeasons"][0]["season"], 2026)
            self.assertFalse(result["sourceFidelity"]["historicalPregameSnapshots"])
            self.assertEqual(json.loads(output.with_suffix(".checkpoint.json").read_text())["status"], "partial")


if __name__ == "__main__":
    unittest.main()
