from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sqlite3
import tempfile
import unittest

from nba.bets import UserBetLedger, grade_bet, refresh_bets, unit_profit


NOW = datetime(2026, 11, 29, 3, 0, tzinfo=timezone.utc)


def pick(**changes):
    return {"gameId": "123", "date": "2026-11-28", "gameStart": "2026-11-28T22:00:00Z",
            "homeTeamId": "1", "awayTeamId": "2", "market": "player_threes", "side": "over",
            "line": 2.5, "playerId": "100", "teamId": "1", "label": "Player over2.5 threes",
            "odds": -110, "reportedAt": "2026-11-28T18:00:00Z", **changes}


def envelope(**changes):
    return {"fetchedAt": "2026-11-29T02:59:00Z", "stale": False, "source": "ESPN final game summary",
            "url": "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event=123",
            "data": {"header": {"id": "123", "competitions": [
                {"id": "123", "date": "2026-11-28T22:00:00Z",
                 "status": {"type": {"completed": True, "state": "post", "name": "STATUS_FINAL"}, "period": 4},
                 "competitors": [{"id": "1", "homeAway": "home", "score": "110", "team": {"id": "1", "displayName": "Home"}},
                                 {"id": "2", "homeAway": "away", "score": "104", "team": {"id": "2", "displayName": "Away"}}]}]},
                     "boxscore": {"players": [{"team": {"id": "1"}, "statistics": [
                         {"labels": ["MIN", "3PT"], "athletes": [
                             {"athlete": {"id": "100", "displayName": "Player"}, "stats": ["30", "3-6"], "didNotPlay": False}]}]}]}},
            **changes}


def competition(env):
    return env["data"]["header"]["competitions"][0]


def appearance(env):
    return env["data"]["boxscore"]["players"][0]["statistics"][0]["athletes"][0]


class BetGradingTests(unittest.TestCase):
    def test_player_final_and_unit_results(self):
        result = grade_bet(pick(), envelope(), NOW)
        self.assertEqual((result["status"], result["actualValue"], result["playerMinutes"]), ("win", 3, 30))
        self.assertTrue(result["identityVerified"])
        self.assertAlmostEqual(unit_profit("win", -110), 100 / 110)
        self.assertEqual(unit_profit("win", 100), 1)
        self.assertEqual(unit_profit("loss", 100), -1)
        self.assertIsNone(unit_profit("pending", -110))
        self.assertIsNone(unit_profit("needs_review", -110))

    def test_full_game_total_includes_overtime_and_integer_push(self):
        e = envelope(); competition(e)["status"]["period"] = 5
        for line, side, expected in ((214, "over", "push"), (213.5, "over", "win"), (213.5, "under", "loss")):
            with self.subTest(line=line, side=side):
                result = grade_bet(pick(market="game_total", line=line, side=side), e, NOW)
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["actualValue"], 214)
                self.assertTrue(result["includesOvertime"])

    def test_spread_selected_team_signed_line_and_push(self):
        for team, line, status, actual in (("1", -6, "push", 6), ("1", -5.5, "win", 6),
                                          ("2", 6, "push", -6), ("2", 5.5, "loss", -6)):
            result = grade_bet(pick(market="spread", side="team", teamId=team, line=line), envelope(), NOW)
            self.assertEqual(result["status"], status)
            self.assertEqual(result["actualValue"], actual)
            self.assertEqual(result["adjustedValue"], actual + line)

    def test_positive_minutes_zero_threes_is_actual_loss_not_missing(self):
        e = envelope(); appearance(e)["stats"] = ["0:12", "0-0"]
        self.assertEqual(grade_bet(pick(), e, NOW)["status"], "loss")

    def test_pre_live_missing_final_and_future_receipts_do_not_settle(self):
        before = datetime(2026, 11, 28, 21, tzinfo=timezone.utc)
        self.assertEqual(grade_bet(pick(), envelope(), before)["status"], "pending")
        for state, completed in (("pre", False), ("in", False), ("post", False), ("in", True)):
            e = envelope(); competition(e)["status"]["type"].update(state=state, completed=completed)
            self.assertEqual(grade_bet(pick(), e, NOW)["status"], "pending")
        e = envelope(); competition(e)["status"] = {}
        self.assertEqual(grade_bet(pick(), e, NOW)["status"], "pending")
        self.assertEqual(grade_bet(pick(), envelope(fetchedAt="2026-11-29T04:00Z"), NOW)["status"], "pending")

    def test_stale_failed_and_pre_tipoff_sources_cannot_settle(self):
        for changes in ({"stale": True}, {"error": "refresh failed"}, {"fetchedAt": None},
                        {"fetchedAt": "2026-11-28T20:00:00Z"}, {"fetchedAt": "2026-11-29T02:00Z"}, {"url": None}):
            with self.subTest(changes=changes):
                self.assertEqual(grade_bet(pick(), envelope(**changes), NOW)["status"], "pending")

    def test_exact_game_team_player_and_eastern_date_guards(self):
        for mutate in (lambda e: e["data"]["header"].update(id="999"),
                       lambda e: competition(e).update(id="999"),
                       lambda e: competition(e).update(date="2026-11-29T05:30Z"),
                       lambda e: competition(e)["competitors"][0]["team"].update(id="3"),
                       lambda e: appearance(e)["athlete"].update(id="999"),
                       lambda e: e["data"]["boxscore"]["players"][0]["team"].update(id="2")):
            e = envelope(); mutate(e)
            self.assertEqual(grade_bet(pick(), e, NOW)["status"], "needs_review")
        e = envelope(); competition(e)["date"] = "2026-11-29T01:00Z"  # Same recorded ET date, later scheduled start.
        self.assertEqual(grade_bet(pick(), e, NOW)["status"], "win")

    def test_dnp_missing_zero_minutes_invalid_shooting_never_inferred(self):
        for stats, dnp in ((["0", "0-0"], False), (["--", "--"], True),
                           (["30", "3-6"], True), (["30", "--"], False), (["30", "6-3"], False)):
            e = envelope(); appearance(e).update(stats=stats, didNotPlay=dnp)
            self.assertEqual(grade_bet(pick(), e, NOW)["status"], "needs_review")
        e = envelope(); e["data"].pop("boxscore")
        self.assertEqual(grade_bet(pick(), e, NOW)["status"], "needs_review")

    def test_conflicting_duplicate_player_rows_are_ambiguous(self):
        e = envelope(); group = e["data"]["boxscore"]["players"][0]["statistics"][0]
        group["athletes"].append(deepcopy(group["athletes"][0]))
        self.assertEqual(grade_bet(pick(), e, NOW)["status"], "win")
        group["athletes"][1]["stats"] = ["30", "2-6"]
        self.assertEqual(grade_bet(pick(), e, NOW)["status"], "needs_review")

    def test_cancel_postponed_suspended_and_tied_final_require_review(self):
        for name in ("STATUS_CANCELED", "STATUS_POSTPONED", "STATUS_SUSPENDED", "STATUS_FORFEIT"):
            e = envelope(); competition(e)["status"]["type"]["name"] = name
            self.assertEqual(grade_bet(pick(), e, NOW)["status"], "needs_review")
        e = envelope(); competition(e)["competitors"][1]["score"] = "110"
        self.assertEqual(grade_bet(pick(), e, NOW)["status"], "needs_review")

    def test_malformed_contradictory_status_and_minutes_are_not_final_performance(self):
        e = envelope(); e["data"]["status"] = "STATUS_IN_PROGRESS"
        self.assertEqual(grade_bet(pick(), e, NOW)["status"], "needs_review")
        e = envelope(); competition(e)["status"]["period"] = 2
        self.assertEqual(grade_bet(pick(), e, NOW)["status"], "needs_review")
        for invalid in ("00:60", "30:-1", "-1:30", "1:2", True):
            e = envelope(); appearance(e)["stats"][0] = invalid
            self.assertEqual(grade_bet(pick(), e, NOW)["status"], "needs_review")


class BetLedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ledger = UserBetLedger(self.root / "data/user-bets.sqlite3")

    def tearDown(self):
        self.temp.cleanup()

    def test_record_idempotency_persists_and_price_cannot_change(self):
        first = self.ledger.record(pick(odds=100), "first")
        again = self.ledger.record(pick(odds=100), "first")
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(len(self.ledger.audit()), 1)
        with self.assertRaises(ValueError):
            self.ledger.record(pick(odds=-110), "first")
        restored = UserBetLedger(self.ledger.path)
        self.assertEqual(restored.list()[0]["odds"], 100)
        self.assertIsNone(restored.list()[0]["unitProfit"])

    def test_concurrent_idempotent_record_adds_one_selection(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            rows = list(pool.map(lambda _: self.ledger.record(pick(), "same"), range(12)))
        self.assertEqual(len({row["id"] for row in rows}), 1)
        self.assertEqual(len(self.ledger.list()), 1)
        self.assertEqual(len(self.ledger.audit()), 1)

    def test_metadata_changes_are_audited_but_selection_locked(self):
        row = self.ledger.record(pick(), "one")
        changed = self.ledger.update_metadata(row["id"], {"label": "Corrected name"})
        self.assertEqual(changed["label"], "Corrected name")
        self.assertEqual([a["action"] for a in self.ledger.audit()], ["record", "metadata"])
        for field, value in (("odds", 100), ("line", 3.5), ("units", 2), ("teamId", "2")):
            with self.assertRaises(ValueError):
                self.ledger.update_metadata(row["id"], {field: value})
        with sqlite3.connect(self.ledger.path) as db:
            for statement in ("DELETE FROM user_bet_audit", "UPDATE user_bet_audit SET reason='changed'",
                              "DELETE FROM user_bets", "UPDATE user_bets SET selection='{}'"):
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(statement)

    def test_unit_summary_excludes_unresolved_and_push_from_hit_rate(self):
        self.assertIsNone(self.ledger.summary()["unitProfit"])
        for key, changes in (("win", {"odds": 100}), ("loss", {"side": "under"}), ("push", {"line": 3}), ("pending", {})):
            row = self.ledger.record(pick(**changes), key)
            if key != "pending":
                self.ledger.apply_grade(row["id"], grade_bet(row, envelope(), NOW), now=NOW)
        s = self.ledger.summary()
        self.assertEqual((s["wins"], s["losses"], s["counts"]["push"], s["counts"]["pending"]), (1, 1, 1, 1))
        self.assertEqual((s["riskedUnits"], s["settledUnits"], s["pendingUnits"]), (4, 3, 1))
        self.assertEqual(s["hitRate"], .5)
        self.assertEqual(s["unitProfit"], 0)

    def test_repeat_grade_is_no_op_and_concurrent_live_cannot_undo_final(self):
        row = self.ledger.record(pick(), "one")
        grade = grade_bet(row, envelope(), NOW)
        settled = self.ledger.apply_grade(row["id"], grade, now=NOW)
        changed_time = {**grade, "checkedAt": "2026-11-29T03:01Z"}
        self.assertEqual(self.ledger.apply_grade(row["id"], changed_time, now="2026-11-29T03:01Z"), settled)
        pending = {**grade, "status": "pending", "reason": "late live response"}
        self.assertEqual(self.ledger.apply_grade(row["id"], pending), settled)
        self.assertEqual(len(self.ledger.audit()), 2)

    def test_changed_final_statistics_flag_preserved_grade_for_review(self):
        row = self.ledger.record(pick(), "one")
        first = grade_bet(row, envelope(), NOW)
        self.ledger.apply_grade(row["id"], first, now=NOW)
        e = envelope(); appearance(e)["stats"] = ["30", "2-6"]
        second = grade_bet(row, e, NOW)
        changed = self.ledger.apply_grade(row["id"], second, now=NOW)
        self.assertEqual(changed["status"], "needs_review")
        self.assertEqual(changed["grading"]["actualValue"], 3)
        self.assertEqual(changed["correctionReview"]["candidate"]["actualValue"], 2)
        self.assertIsNone(changed["unitProfit"])
        self.assertEqual(self.ledger.apply_grade(row["id"], second, now=NOW), changed)

    def test_resolved_grade_boundary_requires_exact_selection_and_complete_evidence(self):
        row = self.ledger.record(pick(), "one")
        with self.assertRaises(ValueError):
            self.ledger.apply_grade(row["id"], {"status": "win", "identityVerified": True}, now=NOW)
        good = grade_bet(row, envelope(), NOW)
        for changes in ({"identityVerified": 1}, {"final": False}, {"selectionFingerprint": "wrong"},
                        {"status": "loss"}, {"playerMinutes": 0}, {"actualValue": 99},
                        {"homeScore": None}, {"source": {}}, {"includesOvertime": False}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.ledger.apply_grade(row["id"], {**good, **changes}, now=NOW)
        other = self.ledger.record(pick(line=3.5), "two")
        with self.assertRaises(ValueError):
            self.ledger.apply_grade(other["id"], good, now=NOW)
        self.assertEqual(self.ledger.summary()["counts"]["pending"], 2)

    def test_invalid_scope_prices_teams_and_nonflat_units_are_rejected(self):
        for changes in ({"scope": "first_half"}, {"includesOvertime": False}, {"units": 2},
                        {"trackingMode": "cash"}, {"odds": 0}, {"odds": float("nan")},
                        {"teamId": "3"}, {"homeTeamId": "2"}, {"date": "2026-11-29"}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.ledger.record(pick(**changes))

    def test_empty_and_pregame_refresh_skip_network_and_are_idempotent(self):
        class NoNetwork:
            def get_json(self, *args, **kwargs):
                raise AssertionError("No fetch expected")
        self.assertEqual(refresh_bets(self.root, NoNetwork(), self.ledger)["bets"], [])
        self.ledger.record(pick(date="2100-11-28", gameStart="2100-11-28T22:00Z"), "future")
        first = refresh_bets(self.root, NoNetwork(), self.ledger)
        second = refresh_bets(self.root, NoNetwork(), self.ledger)
        self.assertEqual(first["summary"]["counts"]["pending"], 1)
        self.assertEqual(second["updated"], 0)
        self.assertIsNone(second["summary"]["unitProfit"])

    def test_refresh_fetches_exact_summary_once_and_skips_settled(self):
        p = pick(date="2020-11-28", gameStart="2020-11-28T22:00Z")
        self.ledger.record(p, "one")
        self.ledger.record({**p, "side": "under"}, "two")
        class Cached:
            calls = 0
            def get_json(inner, url, **kwargs):
                inner.calls += 1
                self.assertTrue(url.endswith("summary?event=123"))
                self.assertEqual(kwargs["ttl"], 30)
                e = envelope(fetchedAt=datetime.now(timezone.utc).isoformat())
                competition(e)["date"] = "2020-11-28T22:00Z"
                return e
        store = Cached()
        first = refresh_bets(self.root, store, self.ledger)
        second = refresh_bets(self.root, store, self.ledger)
        self.assertEqual(store.calls, 1)
        self.assertEqual(first["summary"]["wins"], 1)
        self.assertEqual(first["summary"]["losses"], 1)
        self.assertEqual(second["updated"], 0)

    def test_record_close_and_clv_math(self):
        # Same line with opposite odds -> no-vig CLV
        b1 = self.ledger.record(pick(odds=110), "b1")
        closed1 = self.ledger.record_close(b1["id"], 2.5, -110, -110, observed_at="2026-11-28T21:55:00Z")
        self.assertEqual(closed1["clv"]["clvBasis"], "no_vig")
        self.assertAlmostEqual(closed1["clv"]["clvProb"], 0.5 - 100 / 210)
        with self.assertRaises(ValueError):
            self.ledger.record_close(b1["id"], 2.5, -115)

        # Same line without opposite odds -> with-vig CLV (negative example)
        b2 = self.ledger.record(pick(odds=-130), "b2")
        closed2 = self.ledger.record_close(b2["id"], 2.5, 100)
        self.assertEqual(closed2["clv"]["clvBasis"], "with_vig")
        self.assertAlmostEqual(closed2["clv"]["clvProb"], 0.5 - 130 / 230)

        # Line movement signs for over, under, spread
        b_over = self.ledger.record(pick(side="over", line=2.5, odds=-110), "bo")
        c_over = self.ledger.record_close(b_over["id"], 3.5, -110)
        self.assertEqual(c_over["clv"]["clvBasis"], "line_moved")
        self.assertAlmostEqual(c_over["clv"]["lineMove"], 1.0)

        b_under = self.ledger.record(pick(side="under", line=2.5, odds=-110), "bu")
        c_under = self.ledger.record_close(b_under["id"], 1.5, -110)
        self.assertAlmostEqual(c_under["clv"]["lineMove"], 1.0)

        b_spread = self.ledger.record(pick(market="spread", side="team", line=-2.5, playerId=None), "bs")
        c_spread = self.ledger.record_close(b_spread["id"], -4.5, -110)
        self.assertAlmostEqual(c_spread["clv"]["lineMove"], 2.0)

        s = self.ledger.summary()
        self.assertEqual(s["clvCount"], 2)
        self.assertAlmostEqual(s["positiveClvRate"], 0.5)
        self.assertEqual(self.ledger.audit(b1["id"])[-1]["action"], "close")


if __name__ == "__main__":
    unittest.main()
