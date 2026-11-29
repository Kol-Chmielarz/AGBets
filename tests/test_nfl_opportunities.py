import csv
from datetime import datetime, timedelta, timezone
import gzip
import json
from pathlib import Path
import tempfile
import unittest

from nfl.opportunities import OpportunityStore, aggregate as raw_aggregate


def end_row(game):
    return {"game_id": game["game_id"], "play_id": "999999", "play_type": "", "desc": "END GAME", "play_deleted": "0",
            "season": game["season"], "season_type": "REG", "total_home_score": game["home_score"], "total_away_score": game["away_score"]}


def aggregate(rows, schedules):
    return raw_aggregate([*rows, *(end_row(game) for game in schedules.values())], schedules)


class OpportunityTests(unittest.TestCase):
    def setUp(self):
        self.games = {"g": {"game_id": "g", "season": "2026", "week": "9", "game_type": "REG", "gameday": "2026-11-01", "home_team": "A", "away_team": "B", "home_score": "21", "away_score": "10"}}

    def play(self, ident, **changes):
        return {"game_id": "g", "play_id": str(ident), "season": "2026", "season_type": "REG", "play_type": "pass",
                "posteam": "A", "defteam": "B", "yardline_100": "20", "pass_attempt": "1", "rush_attempt": "0",
                "qb_dropback": "1", "qb_scramble": "0", "sack": "0", "qb_hit": "0", "receiver_player_id": "00-0000001",
                "rusher_player_id": "", "passer_player_id": "00-0000009", "play_deleted": "0", "two_point_attempt": "0",
                "qb_kneel": "0", "qb_spike": "0", "aborted_play": "0", "desc": "", "total_home_score": "", "total_away_score": "", **changes}

    def rush(self, ident, **changes):
        return self.play(ident, **{"play_type": "run", "pass_attempt": "0", "rush_attempt": "1", "qb_dropback": "0",
                                  "passer_player_id": "", "receiver_player_id": "", "rusher_player_id": "00-0000002", **changes})

    def receiver(self, result, ident="00-0000001"):
        return next(r for r in result["player_games"] if r["player_id"] == ident)

    def test_named_target_shares_use_identified_team_denominator(self):
        rows = [self.play(i) for i in range(1, 4)] + [self.play(4, receiver_player_id="00-0000003"), self.play(5, receiver_player_id="")]
        result = aggregate(rows, self.games)
        own = self.receiver(result)
        self.assertEqual(own["counts"]["named_targets"], 3)
        self.assertEqual(own["shares"]["named_target_share"], .75)
        self.assertEqual(own["team_counts"]["pass_attempts_without_named_receiver"], 1)
        self.assertNotIn("pass_attempts_without_named_receiver", own["counts"])
        self.assertNotIn("carries_without_named_rusher", own["counts"])
        self.assertNotIn("", [r["player_id"] for r in result["player_games"]])

    def test_carry_partition_is_exclusive_and_missing_flags_unclassified(self):
        rows = [self.rush(1), self.rush(2, qb_scramble="1", qb_dropback="1"),
                self.rush(3, qb_scramble="1", aborted_play="1"), self.rush(4, aborted_play="")]
        own = self.receiver(aggregate(rows, self.games), "00-0000002")
        for name in ("designed_carries", "scramble_carries", "aborted_carries", "unclassified_carries"):
            self.assertEqual(own["counts"][name], 1)
        self.assertEqual(own["counts"]["carries"], 4)
        self.assertEqual(own["shares"]["carry_share"], 1)

    def test_no_play_deleted_conversions_spikes_kneels_and_unknown_flag_excluded(self):
        rows = [self.play(1, play_type="no_play"), self.play(2, play_deleted="1"), self.play(3, two_point_attempt="1"),
                self.play(4, qb_spike="1"), self.rush(5, qb_kneel="1"), self.play(6, play_deleted=""),
                self.play(7, penalty="1", penalty_type="Roughing the Passer")]
        result = aggregate(rows, self.games)
        self.assertEqual(result["audit"]["eligible_scrimmage_plays"], 1)
        self.assertEqual(self.receiver(result)["counts"]["named_targets"], 1)

    def test_zone_boundaries_and_unknown_yardline_are_not_zero(self):
        result = aggregate([self.play(i, yardline_100=str(x)) for i, x in enumerate((20, 20.5, 5, 5.5), 1)], self.games)
        own = self.receiver(result)
        self.assertEqual(own["counts"]["redzone_targets"], 3)
        self.assertEqual(own["counts"]["inside5_targets"], 1)
        for invalid in ("", "0", "-1", "101", "NaN"):
            with self.subTest(invalid=invalid):
                result = aggregate([self.play(1), self.play(2, yardline_100=invalid)], self.games)
                own = self.receiver(result)
                self.assertIsNone(own["counts"]["redzone_targets"])
                self.assertIsNone(own["shares"]["redzone_target_share"])
                self.assertEqual(own["counts"]["targets_unknown_yardline"], 1)

    def test_contact_union_and_missing_values(self):
        rows = [self.play(1, sack="1", qb_hit="1", receiver_player_id=""),
                self.play(2, sack="1", qb_hit="", receiver_player_id=""),
                self.play(3, sack="0", qb_hit=""), self.play(4)]
        result = aggregate(rows, self.games)
        team = result["team_games"][0]
        self.assertEqual(team["counts"]["dropbacks"], 4)
        self.assertIsNone(team["counts"]["contact_events"])
        self.assertEqual(team["counts"]["known_contact_events"], 2)
        self.assertEqual(team["counts"]["contact_known_dropbacks"], 3)
        self.assertAlmostEqual(team["contact_proxy_rate"], 2/3)

    def test_scramble_actor_uses_exact_rusher_id_when_passer_missing(self):
        row = self.rush(1, qb_scramble="1", qb_dropback="1", rusher_player_id="00-0000009")
        result = aggregate([row], self.games)
        self.assertEqual(len(result["player_games"]), 1)
        own = self.receiver(result, "00-0000009")
        self.assertEqual(own["counts"]["dropbacks"], 1)
        self.assertEqual(own["counts"]["scramble_carries"], 1)

    def test_exact_ids_teams_and_no_fabricated_absent_players(self):
        result = aggregate([self.play(1, receiver_player_id="wrong"), self.rush(2, rusher_player_id="wrong"), self.play(3, defteam="C")], self.games)
        self.assertEqual([r["player_id"] for r in result["player_games"]], ["00-0000009"])
        team = result["team_games"][0]["counts"]
        self.assertEqual(team["pass_attempts_without_named_receiver"], 1)
        self.assertEqual(team["carries_without_named_rusher"], 1)
        self.assertIsNone(result["player_games"][0]["shares"]["named_target_share"])

    def test_duplicate_plays_are_not_double_counted_or_arbitrarily_chosen(self):
        result = aggregate([self.play(1), self.play(1), self.play(2), self.play(2, receiver_player_id="00-0000003")], self.games)
        self.assertEqual(self.receiver(result)["counts"]["named_targets"], 1)
        self.assertEqual(result["audit"]["identical_duplicate_rows"], 1)
        self.assertEqual(result["audit"]["conflicting_duplicate_plays"], 1)
        self.assertNotIn("00-0000003", [r["player_id"] for r in result["player_games"]])

    def test_unfinished_and_wrong_season_excluded(self):
        games = {"g": {**self.games["g"], "home_score": ""}}
        self.assertEqual(aggregate([self.play(1)], games)["player_games"], [])
        self.assertEqual(aggregate([self.play(1, season_type="POST")], self.games)["player_games"], [])

    def make_store(self, folder):
        root = Path(folder)
        store = OpportunityStore(root / "out", root / "pbp", root / "history")
        store.advanced.mkdir(); store.history.mkdir()
        with (store.history / "2026-schedules.csv").open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(self.games["g"])); writer.writeheader(); writer.writerows(self.games.values())
        row = self.play(1)
        with gzip.open(store.advanced / "2026-pbp.csv.gz", "wt", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(row)); writer.writeheader(); writer.writerows([row, end_row(self.games["g"])])
        for path in (store.advanced / "2026-pbp.csv.gz.json", store.history / "2026-schedules.json"):
            path.write_text(json.dumps({"fetched_at": datetime.now(timezone.utc).isoformat(), "available": True}))
        return store

    def test_build_skip_unchanged_then_fail_closed_on_corrupt_gzip(self):
        with tempfile.TemporaryDirectory() as folder:
            store = self.make_store(folder)
            self.assertTrue(store.refresh(2026)["data"]["regenerated"])
            target = store.path / "2026-opportunities.json"
            original = target.read_bytes()
            self.assertFalse(store.refresh(2026)["data"]["regenerated"])
            self.assertEqual(target.read_bytes(), original)
            (store.advanced / "2026-pbp.csv.gz").write_bytes(b"corrupted")
            result = store.refresh(2026)
            self.assertTrue(result["meta"]["stale"])
            self.assertEqual(target.read_bytes(), original)
            self.assertTrue(store.player("00-0000001", 2026, "2026-11-02")["meta"]["stale"])

    def test_prior_day_cutoff_sample_caveat_and_absence(self):
        with tempfile.TemporaryDirectory() as folder:
            store = self.make_store(folder); store.refresh(2026)
            self.assertEqual(store.player("00-0000001", 2026, "2026-11-02T01:00:00Z")["data"]["n_games"], 0)
            result = store.player("00-0000001", 2026, "2026-11-02T06:00:00Z")["data"]
            self.assertEqual(result["n_games"], 1)
            self.assertEqual(result["summary"]["redzone_targets"]["mean"], 1)
            self.assertIn("not necessarily consecutive", result["notice"])
            missing = store.player("00-0000999", 2026, "2026-11-03")["data"]
            self.assertEqual(missing["rows"], [])
            self.assertIsNone(missing["summary"]["carries"]["total"])

    def test_input_schedule_change_triggers_regeneration(self):
        with tempfile.TemporaryDirectory() as folder:
            store = self.make_store(folder); store.refresh(2026)
            path = store.history / "2026-schedules.csv"
            path.write_text(path.read_text().replace("2026-11-01", "2026-10-31"))
            self.assertTrue(store.refresh(2026)["data"]["regenerated"])

    def test_malformed_schedule_keeps_existing_dataset(self):
        with tempfile.TemporaryDirectory() as folder:
            store = self.make_store(folder); store.refresh(2026)
            path = store.path / "2026-opportunities.json"
            original = path.read_bytes()
            (store.history / "2026-schedules.csv").write_text("unexpected,columns\n2026,1\n")
            self.assertTrue(store.refresh(2026)["meta"]["stale"])
            self.assertEqual(path.read_bytes(), original)

    def test_corrupt_compressed_payload_keeps_existing_dataset(self):
        with tempfile.TemporaryDirectory() as folder:
            store = self.make_store(folder); store.refresh(2026)
            target = store.path / "2026-opportunities.json"
            original = target.read_bytes()
            pbp = store.advanced / "2026-pbp.csv.gz"
            compressed = bytearray(gzip.compress(gzip.decompress(pbp.read_bytes())))
            compressed[10] ^= 255
            pbp.write_bytes(compressed)
            result = store.refresh(2026)
            self.assertTrue(result["meta"]["stale"])
            self.assertEqual(target.read_bytes(), original)
            self.assertTrue(store.player("00-0000001", 2026, "2026-11-02")["meta"]["stale"])

    def test_completion_requires_matching_end_game_marker_and_no_future_date(self):
        self.assertEqual(raw_aggregate([self.play(1)], self.games)["player_games"], [])
        wrong_score = {**end_row(self.games["g"]), "total_home_score": "20"}
        self.assertEqual(raw_aggregate([self.play(1), wrong_score], self.games)["player_games"], [])
        future_games = {"g": {**self.games["g"], "gameday": "2099-01-01"}}
        self.assertEqual(aggregate([self.play(1)], future_games)["player_games"], [])

    def test_query_freshness_checks_source_ttl_error_and_changed_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            store = self.make_store(folder); store.refresh(2026)
            query = lambda: store.player("00-0000001", 2026, "2026-11-02")["meta"]
            self.assertFalse(query()["stale"])
            path = store.advanced / "2026-pbp.csv.gz.json"
            path.write_text(json.dumps({"fetched_at": (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()}))
            self.assertTrue(query()["stale"])
            self.assertTrue(any("older than six hours" in reason for reason in query()["stale_reasons"]))
            path.write_text(json.dumps({"fetched_at": datetime.now(timezone.utc).isoformat(), "error": "upstream failed"}))
            self.assertTrue(store.refresh(2026)["meta"]["stale"])
            path.write_text(json.dumps({"fetched_at": datetime.now(timezone.utc).isoformat()}))
            schedule = store.history / "2026-schedules.csv"
            schedule.write_text(schedule.read_text().replace("2026-11-01", "2026-10-31"))
            self.assertTrue(query()["stale"])
            self.assertFalse(query()["inputs_match_build"])

    def test_same_content_fetch_metadata_updates_without_rewriting_artifact(self):
        with tempfile.TemporaryDirectory() as folder:
            store = self.make_store(folder); store.refresh(2026)
            target = store.path / "2026-opportunities.json"
            original = target.read_bytes()
            later = (datetime.now(timezone.utc) + timedelta(seconds=1)).isoformat()
            (store.advanced / "2026-pbp.csv.gz.json").write_text(json.dumps({"fetched_at": later}))
            refreshed = store.refresh(2026)
            self.assertFalse(refreshed["data"]["regenerated"])
            self.assertEqual(refreshed["meta"]["fetched_at"], later)
            self.assertEqual(target.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
