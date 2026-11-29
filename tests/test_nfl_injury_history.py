import csv
import io
import json
from pathlib import Path
import tempfile
import unittest

from nfl.injury_history import InjuryHistory, parse_official_report, FEATURE_NAMES


def csv_file(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def article(body, published="2025-11-14T18:00:00Z", modified="2025-11-15T20:00:00Z", week=11):
    meta = {"@type": "NewsArticle", "datePublished": published, "dateModified": modified, "headline": f"NFL Week {week} injury report"}
    return '<script type="application/ld+json">' + json.dumps(meta) + '</script>' + body


class OfficialReportTests(unittest.TestCase):
    def test_nested_status_lists_and_position_prefixes(self):
        body = '<h3>BILLS</h3><ul><li><strong>OUT:</strong> CB <a>Taron Johnson</a> (back), OLB Test Player (knee)</li></ul><h3>CHIEFS</h3><p>No injury designations.</p>'
        roster = [{"full_name": "Taron Johnson", "team": "BUF", "gsis_id": "a"}, {"full_name": "Test Player", "team": "BUF", "gsis_id": "b"}]
        result = parse_official_report(article(body), "https://www.nfl.com/report", 2025, 11, roster)
        self.assertEqual([r["position"] for r in result["sections"]["BUF"]["entries"]], ["CB", "OLB"])
        self.assertTrue(result["sections"]["BUF"]["identities_complete"])
        self.assertTrue(result["sections"]["KC"]["complete"])
        self.assertEqual(result["reported_at"], "2025-11-15T20:00:00+00:00")

    def test_latest_revision_required_and_wrong_season_rejected(self):
        body = '<h3>BILLS</h3><p>No injury designations.</p>'
        with self.assertRaises(ValueError):
            parse_official_report(article(body, modified=None), "url", 2025, 11, [])
        with self.assertRaises(ValueError):
            parse_official_report(article(body), "url", 2026, 11, [])
        with self.assertRaises(ValueError):
            parse_official_report(article(body), "url", 2025, 12, [])

    def test_missing_injury_description_does_not_merge_two_players(self):
        body = '<h3>BILLS</h3><li>OUT: LB One Player, S Two Player (concussion)</li>'
        roster = [{"full_name": name, "team": "BUF", "gsis_id": key} for name, key in (("One Player", "a"), ("Two Player", "b"))]
        report = parse_official_report(article(body), "url", 2025, 11, roster)
        entries = report["sections"]["BUF"]["entries"]
        self.assertEqual([r["full_name"] for r in entries], ["One Player", "Two Player"])
        self.assertTrue(report["sections"]["BUF"]["complete"])

    def test_roster_aliases_are_exact_and_ambiguity_is_withheld(self):
        body = '<h3>BRONCOS</h3><li>QUESTIONABLE: CB Patrick Surtain II (knee)</li>'
        roster = [{"full_name": "Pat Surtain II", "first_name": "Patrick", "last_name": "Surtain", "team": "DEN", "gsis_id": "a"}]
        report = parse_official_report(article(body), "url", 2025, 11, roster)
        self.assertEqual(report["sections"]["DEN"]["entries"][0]["gsis_id"], "a")
        roster.append({**roster[0], "gsis_id": "b"})
        report = parse_official_report(article(body), "url", 2025, 11, roster)
        self.assertIsNone(report["sections"]["DEN"]["entries"][0]["gsis_id"])

    def test_partial_parse_never_claims_complete_team_report(self):
        body = '<h3>BILLS</h3><li>OUT: QB Known Player (knee), undeciphered other injury</li>'
        report = parse_official_report(article(body), "url", 2025, 11, [])
        self.assertFalse(report["sections"]["BUF"]["complete"])


class InjuryFeatureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.injuries = self.base / "injuries"
        self.history = self.base / "history"
        self.injuries.mkdir()
        csv_file(self.history / "2025-schedules.csv", [{"game_id": "2025_11_KC_BUF", "season": "2025", "week": "11", "game_type": "REG", "home_team": "BUF", "away_team": "KC", "gameday": "2025-11-16", "gametime": "16:25", "home_score": "20", "away_score": "17"}])

    def tearDown(self):
        self.temp.cleanup()

    def store(self):
        return InjuryHistory(self.injuries, self.history)

    def raw(self, stamp=None, player="target", status="Questionable", team="BUF", position="QB"):
        return {"season": "2025", "week": "11", "game_type": "REG", "team": team, "gsis_id": player, "position": position, "full_name": player, "report_status": status,
                "practice_status": "Limited Participation in Practice", "date_modified": stamp or ""}

    def test_undated_weekly_rows_unknown_in_strict_mode(self):
        csv_file(self.injuries / "2025-injuries.csv", [self.raw()])
        result = self.store().features("2025_11_KC_BUF", "target", "BUF")
        self.assertEqual(result["features"], dict.fromkeys(FEATURE_NAMES))
        self.assertEqual(result["meta"]["usable_reports"], 0)
        proxy = self.store().features("2025_11_KC_BUF", "target", "BUF", mode="final_week_report")
        self.assertEqual(proxy["features"]["injury_player_questionable"], 1)
        self.assertFalse(proxy["meta"]["strict"])

    def test_late_rows_and_partial_absence_never_mean_healthy(self):
        csv_file(self.injuries / "2025-injuries.csv", [self.raw("2025-11-16T22:00:00Z"), self.raw("2025-11-15T18:00:00Z", player="teammate", position="OL", status="Out")])
        result = self.store().features("2025_11_KC_BUF", "target", "BUF")
        self.assertIsNone(result["features"]["injury_player_listed"])
        self.assertIsNone(result["features"]["injury_team_ol_out"])
        self.assertFalse(result["meta"]["team_complete"])

    def test_timestamped_player_and_teammate_defense_features(self):
        csv_file(self.injuries / "2025-injuries.csv", [self.raw("2025-11-15T18:00:00Z"), self.raw("2025-11-15T18:00:00Z", player="ol", position="G", status="Out"), self.raw("2025-11-15T18:00:00Z", player="cb", position="CB", status="Doubtful", team="KC")])
        store = self.store()
        result = store.features("2025_11_KC_BUF", "target", "BUF")
        self.assertEqual(result["features"]["injury_player_questionable"], 1)
        self.assertEqual(result["features"]["injury_practice_limited"], 1)
        self.assertEqual(result["features"]["injury_team_qb_uncertain"], 0)  # excludes target
        self.assertEqual(result["features"]["injury_team_ol_out"], 1)
        self.assertEqual(result["features"]["injury_opponent_defense_uncertain"], 1)
        result["features"]["injury_player_questionable"] = 99
        self.assertEqual(store.features("2025_11_KC_BUF", "target", "BUF")["features"]["injury_player_questionable"], 1)

    def test_article_revision_after_cutoff_is_not_backdated_to_publication(self):
        parsed = parse_official_report(article('<h3>BILLS</h3><p>No injury designations.</p>', modified="2025-11-16T22:00:00Z"), "url", 2025, 11, [])
        InjuryHistory._write(self.injuries / "official" / "2025-week-11.json", parsed)
        result = self.store().features("2025_11_KC_BUF", "target", "BUF")
        self.assertFalse(result["meta"]["player_status_known"])
        self.assertIsNone(result["features"]["injury_player_out"])

    def test_official_explicit_empty_report_means_not_listed_not_medical_healthy(self):
        parsed = parse_official_report(article('<h3>BILLS</h3><p>No injury designations.</p>'), "url", 2025, 11, [])
        InjuryHistory._write(self.injuries / "official" / "2025-week-11.json", parsed)
        result = self.store().features("2025_11_KC_BUF", "target", "BUF")
        self.assertEqual(result["features"]["injury_player_listed"], 0)
        self.assertIsNone(result["features"]["injury_practice_full"])
        self.assertTrue(result["meta"]["team_complete"])

    def test_latest_partial_revision_overrides_older_complete_report(self):
        old = parse_official_report(article('<h3>BILLS</h3><p>No injury designations.</p>'), "old", 2025, 11, [])
        newer = parse_official_report(article('<h3>BILLS</h3><li>QUESTIONABLE: QB Target Player (knee), malformed other information</li>', modified="2025-11-16T19:00:00Z"), "new", 2025, 11, [{"full_name": "Target Player", "team": "BUF", "gsis_id": "target"}])
        InjuryHistory._write(self.injuries / "official" / "old.json", old)
        InjuryHistory._write(self.injuries / "official" / "new.json", newer)
        result = self.store().features("2025_11_KC_BUF", "target", "BUF")
        self.assertEqual(result["features"]["injury_player_questionable"], 1)
        self.assertFalse(result["meta"]["team_complete"])
        self.assertIsNone(result["features"]["injury_team_qb_uncertain"])

    def test_explicit_cutoff_after_game_cannot_import_later_injury_updates(self):
        csv_file(self.injuries / "2025-injuries.csv", [self.raw("2025-11-16T22:00:00Z")])
        result = self.store().features("2025_11_KC_BUF", "target", "BUF", cutoff="2026-11-20T12:00:00Z")
        self.assertIsNone(result["features"]["injury_player_questionable"])
        self.assertEqual(result["meta"]["cutoff"], "2025-11-16T16:25:00-05:00")

    def test_local_snapshot_only_applies_after_observation(self):
        csv_file(self.injuries / "snapshots" / "2025-example.csv", [self.raw()])
        InjuryHistory._write(self.injuries / "snapshots" / "2025-example.json", {"observed_at": "2025-11-16T20:00:00Z", "url": "source"})
        store = self.store()
        earlier = store.features("2025_11_KC_BUF", "target", "BUF", cutoff="2025-11-16T19:00:00Z")
        later = store.features("2025_11_KC_BUF", "target", "BUF")
        self.assertIsNone(earlier["features"]["injury_player_questionable"])
        self.assertEqual(later["features"]["injury_player_questionable"], 1)
        self.assertEqual(later["meta"]["sources"][0]["timestamp_kind"], "local_observation")

    def test_invalid_cutoff_and_mode(self):
        with self.assertRaises(ValueError):
            self.store().features("2025_11_KC_BUF", "target", "BUF", cutoff="2025-11-16")
        with self.assertRaises(ValueError):
            self.store().features("2025_11_KC_BUF", "target", "BUF", mode="future")


if __name__ == "__main__":
    unittest.main()
