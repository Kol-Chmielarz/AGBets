import copy
import csv
import json
from pathlib import Path
import tempfile
import unittest

from nfl.official_context import SOURCE, official_matchup


class OfficialMatchupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.history = self.root / "history"
        self.injury = self.root / "injury"
        self.history.mkdir()
        (self.injury / "official").mkdir(parents=True)
        self.now = "2026-11-28T20:00:00Z"
        self.event = {"id": "123456", "season": 2026, "season_type": 2,
                      "date": "2026-11-29T18:00:00Z", "status_state": "pre", "completed": False,
                      "home": {"abbreviation": "LAR"}, "away": {"abbreviation": "JAC"}}
        self.game = {"game_id": "2026_12_JAX_LA", "season": "2026", "week": "12",
                     "game_type": "REG", "espn": "123456", "home_team": "LA", "away_team": "JAX",
                     "gameday": "2026-11-29", "gametime": "13:00"}
        self.roster = [{"season": "2026", "team": "LA", "gsis_id": "00-0039074", "espn_id": "4426553"}]
        self.entry = {"gsis_id": "00-0039074", "team": "LA", "full_name": "Example Player",
                      "position": "TE", "report_status": "Out", "report_primary_injury": "ankle",
                      "identity_verified": True, "date_modified": "2026-11-28T19:00:00Z"}
        self.report = {"season": 2026, "week": 12, "source": SOURCE,
                       "url": "https://www.nfl.com/news/nfl-week-12-injury-report-2026-season",
                       "published_at": "2026-11-27T18:00:00Z", "modified_at": "2026-11-28T19:00:00Z",
                       "reported_at": "2026-11-28T19:00:00Z", "retrieved_at": "2026-11-28T19:30:00Z",
                       "sha256": "a" * 64,
                       "sections": {"LA": {"entries": [self.entry], "complete": True,
                                            "identities_complete": True, "explicit_none": False, "parse_errors": []},
                                    "JAX": {"entries": [], "complete": True,
                                            "identities_complete": True, "explicit_none": True, "parse_errors": []}}}
        self.write_csv("schedules", [self.game])
        self.write_csv("rosters", self.roster)
        self.write_report()

    def write_csv(self, kind, rows):
        with (self.history / f"2026-{kind}.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
            writer.writeheader()
            writer.writerows(rows)

    def write_report(self):
        (self.injury / "official" / "2026-week-12.json").write_text(json.dumps(self.report))

    def result(self, event=None, now=None):
        return official_matchup(self.event if event is None else event, self.history, self.injury, now or self.now)

    def test_matching_current_game_preserves_evidence_and_exact_identity(self):
        before = (self.injury / "official" / "2026-week-12.json").read_bytes()
        result = self.result()
        self.assertTrue(result["meta"]["available"])
        self.assertFalse(result["meta"]["stale"])
        self.assertEqual(result["meta"]["fetched_at"], self.report["retrieved_at"])
        self.assertEqual(result["meta"]["source_updated_at"], self.report["reported_at"])
        self.assertEqual(result["meta"]["sha256"], "a" * 64)
        self.assertEqual(result["data"]["game_id"], self.game["game_id"])
        self.assertEqual([t["team"] for t in result["data"]["teams"]], ["LA", "JAX"])
        self.assertEqual(result["data"]["teams"][0]["entries"], [{**self.entry, "espn_id": "4426553"}])
        self.assertEqual(result["data"]["teams"][1]["entries"], [])
        self.assertIn("do not establish health", result["data"]["notice"])
        self.assertEqual(before, (self.injury / "official" / "2026-week-12.json").read_bytes())
        equivalent = {**self.event, "date": "2026-11-29T13:00:00-05:00"}
        self.assertTrue(self.result(equivalent)["meta"]["available"])

    def test_schedule_identity_sides_kickoff_and_season_must_match(self):
        variants = [{**self.event, "id": "999"}, {**self.event, "date": "2026-11-29T18:01:00Z"},
                    {**self.event, "home": self.event["away"], "away": self.event["home"]},
                    {**self.event, "season": 2025}, {**self.event, "season_type": 1},
                    {**self.event, "home": "LA"}]
        for event in variants:
            with self.subTest(event=event):
                self.assertFalse(self.result(event)["meta"]["available"])
        self.write_csv("schedules", [self.game, self.game])
        self.assertFalse(self.result()["meta"]["available"])
        self.write_csv("schedules", [{**self.game, "game_type": "POST"}])
        self.assertFalse(self.result()["meta"]["available"])

    def test_past_live_or_unverified_current_event_is_unavailable(self):
        for event in [{**self.event, "status_state": "in"}, {**self.event, "completed": True},
                      {**self.event, "completed": 0}, {**self.event, "status_state": None},
                      {**self.event, "date": "2026-11-28T19:00:00Z"},
                      {**self.event, "date": "2026-11-29T18:00:00"}]:
            with self.subTest(event=event):
                self.assertFalse(self.result(event)["meta"]["available"])
        self.assertFalse(self.result(now=self.event["date"])["meta"]["available"])
        self.assertFalse(self.result(now="invalid")["meta"]["available"])

    def test_missing_source_is_unknown_without_creating_files(self):
        missing = self.root / "does-not-exist"
        result = official_matchup(self.event, missing, missing, self.now)
        self.assertFalse(result["meta"]["available"])
        self.assertFalse(missing.exists())
        (self.injury / "official" / "2026-week-12.json").unlink()
        result = self.result()
        self.assertFalse(result["meta"]["available"])
        self.assertEqual(len(result["data"]["teams"]), 2)
        self.assertTrue(all(not t["available"] for t in result["data"]["teams"]))

    def test_wrong_source_week_and_future_or_invalid_timestamps_are_rejected(self):
        original = copy.deepcopy(self.report)
        variants = [{"source": "ESPN"}, {"url": "https://evil.test/report"}, {"season": 2025}, {"week": 13},
                    {"retrieved_at": "2026-11-28T21:00:00Z"}, {"retrieved_at": "2026-11-28T19:30:00"},
                    {"modified_at": "2026-11-28T21:00:00Z"}, {"published_at": "2026-11-29T18:00:00Z"},
                    {"reported_at": "2026-11-27T18:00:00Z"}, {"retrieved_at": "2026-11-28T18:00:00Z"},
                    {"sections": []}]
        for change in variants:
            with self.subTest(change=change):
                self.report = {**original, **change}
                self.write_report()
                self.assertFalse(self.result()["meta"]["available"])
        self.report = copy.deepcopy(original)
        self.report["sections"]["LA"]["entries"][0]["date_modified"] = "2026-11-28T21:00:00Z"
        self.write_report()
        self.assertFalse(self.result()["meta"]["available"])

    def test_producer_url_variants_are_allowed_but_wrong_identity_is_rejected(self):
        for slug in ["nfl-week-12-injury-report-2026-season",
                     "nfl-week-12-injury-report-player-statuses-2026-season",
                     "nfl-week-12-injury-report-player-statuses-for-all-16-games",
                     "nfl-week-12-injury-report-player-statuses-for-all-16-games-2026-season"]:
            with self.subTest(slug=slug):
                self.report["url"] = "https://www.nfl.com/news/" + slug
                self.write_report()
                self.assertTrue(self.result()["meta"]["available"])
        for url in ["https://www.nfl.com.evil.test/news/nfl-week-12-injury-report-2026-season",
                    "https://evil@www.nfl.com/news/nfl-week-12-injury-report-2026-season",
                    "https://www.nfl.com/news/nfl-week-13-injury-report-2026-season",
                    "https://www.nfl.com/news/nfl-week-12-injury-report-2025-season",
                    "https://www.nfl.com/news/unrelated"]:
            with self.subTest(url=url):
                self.report["url"] = url
                self.write_report()
                self.assertFalse(self.result()["meta"]["available"])

    def test_stale_partial_and_absent_sections_preserve_visible_unknowns(self):
        self.report["sections"].pop("JAX")
        self.report["sections"]["LA"].update(complete=False, identities_complete=False, parse_errors=["Unparsed player"])
        self.write_report()
        result = self.result(now="2026-11-28T20:30:01Z")
        self.assertTrue(result["meta"]["available"])
        self.assertTrue(result["meta"]["stale"])
        home, away = result["data"]["teams"]
        self.assertFalse(home["available"])
        self.assertFalse(home["complete"])
        self.assertFalse(home["identities_complete"])
        self.assertEqual(home["parse_errors"], ["Unparsed player"])
        self.assertEqual(home["entries"][0]["report_status"], "Out")
        self.assertFalse(away["available"])
        self.assertEqual(away["entries"], [])
        for malformed in [None, 1, {}]:
            with self.subTest(entries=malformed):
                self.report["sections"]["LA"]["entries"] = malformed
                self.write_report()
                self.assertFalse(self.result()["data"]["teams"][0]["available"])

    def test_ambiguous_roster_or_report_identity_is_not_linked(self):
        base = self.roster[0]
        variants = [[base, base], [base, {**base, "espn_id": "22"}],
                    [base, {**base, "gsis_id": "00-0000001", "team": "JAX"}],
                    [{**base, "team": "JAX"}], [{**base, "season": "2025"}],
                    [{**base, "espn_id": "bad"}]]
        for roster in variants:
            with self.subTest(roster=roster):
                self.write_csv("rosters", roster)
                self.assertIsNone(self.result()["data"]["teams"][0]["entries"][0]["espn_id"])
        self.write_csv("rosters", [base])
        for change in [{"identity_verified": False}, {"identity_verified": 1}, {"team": "JAX"}, {"gsis_id": None}]:
            with self.subTest(change=change):
                self.report["sections"]["LA"]["entries"] = [{**self.entry, "espn_id": "injected", **change}]
                self.write_report()
                self.assertIsNone(self.result()["data"]["teams"][0]["entries"][0]["espn_id"])
        self.report["sections"]["LA"]["entries"] = [self.entry, self.entry]
        self.write_report()
        self.assertTrue(all(e["espn_id"] is None for e in self.result()["data"]["teams"][0]["entries"]))
        (self.history / "2026-rosters.csv").unlink()
        self.assertTrue(self.result()["meta"]["available"])


if __name__ == "__main__":
    unittest.main()
