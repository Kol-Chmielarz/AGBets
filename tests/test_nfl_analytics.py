"""Meaningful settlement, missing-data, chronology, and odds checks."""

import math
import unittest

from nfl.analytics import (
    analyze_player,
    analyze_spread,
    american_to_decimal,
    implied_probability,
    no_vig_probabilities,
    rest_context,
)


def game(day, value, **extra):
    return {"date": f"2026-11-{day:02d}T18:00:00Z", "event_id": str(day), "stats": {"completions": value}, **extra}


class PlayerAnalysisTests(unittest.TestCase):
    def test_pushes_have_separate_denominator_and_chronological_streak(self):
        rows = [game(3, 20), game(1, 24), game(5, 22), game(2, 18), game(4, 25)]
        result = analyze_player(rows, "completions", 20, {"over": -110, "under": -110})
        summary = result["season"]
        self.assertEqual((summary["overs"], summary["unders"], summary["pushes"]), (3, 1, 1))
        self.assertAlmostEqual(summary["over_rate"], 3 / 5)
        self.assertAlmostEqual(summary["settled_over_rate"], 3 / 4)
        self.assertEqual([row["event_id"] for row in result["recent_games"]], ["5", "4", "3", "2", "1"])
        self.assertEqual(result["streak"]["outcome"], "over")
        self.assertEqual(result["streak"]["count"], 2)
        self.assertEqual(summary["mean"], 21.8)
        self.assertEqual(summary["median"], 22)
        self.assertIsNone(result["model_probability"])
        self.assertIsNone(result["estimated_edge"])

    def test_missing_inactive_and_unfinished_are_not_zeros(self):
        rows = [game(1, 0), game(2, None), game(3, "--"), game(4, 100, played=False),
                game(5, 100, completed=False), game(6, 100, status="in_progress"),
                game(7, 10), game(8, 100, status={"type": {"completed": False}})]
        result = analyze_player(rows, "completions", 5)
        self.assertEqual(result["season"]["n"], 2)
        self.assertEqual(result["season"]["mean"], 5)
        self.assertEqual(result["exclusions"]["missing_stat"], 2)
        self.assertEqual(result["exclusions"]["unplayed_or_unfinished"], 4)

    def test_combined_market_requires_both_components(self):
        rows = [
            {"date": "2026-11-01", "stats": {"rushing_yards": 50}},
            {"date": "2026-11-02", "stats": {"rushing_yards": 50, "receiving_yards": 0}},
            {"date": "2026-11-03", "stats": {"rushing_yards": 20, "receiving_yards": 45}},
        ]
        result = analyze_player(rows, "rushing_receiving_yards", 60.5)
        self.assertEqual(result["season"]["n"], 2)
        self.assertEqual(result["season"]["overs"], 1)
        self.assertEqual(result["season"]["unders"], 1)

    def test_anytime_td_does_not_count_passed_touchdowns(self):
        rows = [
            {"date": "2026-11-01", "stats": {"passing_tds": 5, "rushing_tds": 0, "receiving_tds": 0}},
            {"date": "2026-11-02", "stats": {"rushing_tds": 1}},
            {"date": "2026-11-03", "stats": {"receiving_tds": 0}},
        ]
        result = analyze_player(rows, "anytime_td", .5)
        self.assertEqual(result["season"]["n"], 2)
        self.assertEqual(result["season"]["overs"], 1)
        self.assertEqual(result["season"]["unders"], 1)
        self.assertTrue(any("Return/fumble" in warning for warning in result["warnings"]))
        with self.assertRaises(ValueError):
            analyze_player(rows, "anytime_td", 1)

    def test_duplicates_excluded_and_undated_not_assigned_to_recency(self):
        rows = [game(1, 20), game(1, 20), game(2, 30), {"stats": {"completions": 100}}]
        result = analyze_player(rows, "completions", 25)
        self.assertEqual(result["season"]["n"], 3)
        self.assertEqual(result["last5"]["n"], 2)
        self.assertEqual(result["exclusions"]["duplicate"], 1)
        self.assertEqual(result["streak"]["count"], 1)

    def test_empty_and_all_push_samples_do_not_create_forecasts(self):
        result = analyze_player([], "completions", 20)
        self.assertIsNone(result["season"]["mean"])
        self.assertIsNone(result["season"]["settled_over_rate"])
        self.assertIsNone(result["season"]["historical_over_interval_95"])
        result = analyze_player([game(1, 20), game(2, 20)], "completions", 20)
        self.assertEqual(result["season"]["pushes"], 2)
        self.assertIsNone(result["season"]["settled_over_rate"])
        self.assertEqual(result["streak"]["outcome"], "push")

    def test_windows_take_latest_valid_values(self):
        result = analyze_player([game(day, day) for day in range(1, 16)], "completions", 10, window=3)
        self.assertEqual(result["season"]["n"], 15)
        self.assertEqual(result["last5"]["mean"], 13)
        self.assertEqual(result["last10"]["mean"], 10.5)
        self.assertEqual(result["selected"]["mean"], 14)
        self.assertEqual(result["selected"]["n"], 3)

    def test_aliases_finite_values_and_bad_inputs(self):
        result = analyze_player([game(1, "1,000"), game(2, math.nan), game(3, math.inf), game(4, True)], "passes_completed", 20)
        self.assertEqual(result["market"], "completions")
        self.assertEqual(result["season"]["n"], 1)
        self.assertEqual(result["season"]["mean"], 1000)
        for bad_line in (None, "", "hello", math.nan, math.inf):
            with self.assertRaises(ValueError):
                analyze_player([], "completions", bad_line)
        for bad_window in (0, -1, 101, 2.5, True, "5"):
            with self.assertRaises(ValueError):
                analyze_player([], "completions", 20, window=bad_window)
        with self.assertRaises(ValueError):
            analyze_player([], "minutes", 20)

    def test_under_side_and_opposite_odds_no_vig(self):
        rows = [game(1, 18), game(2, 22)]
        res = analyze_player(rows, "completions", 20.5, odds=-120, side="under", opposite_odds=100)
        self.assertEqual(res["odds"]["side"], "under")
        self.assertAlmostEqual(res["odds"]["break_even"], 120 / 220)
        nv = res["odds"]["no_vig"]
        imp_u, imp_o = 120 / 220, 0.5
        self.assertAlmostEqual(nv["selected"], imp_u / (imp_u + imp_o))
        self.assertAlmostEqual(nv["over"] + nv["under"], 1.0)
        with self.assertRaises(ValueError):
            analyze_player(rows, "completions", 20.5, side="both")


class OddsTests(unittest.TestCase):
    def test_american_odds_break_even_and_margin(self):
        self.assertAlmostEqual(american_to_decimal(-110), 1 + 100 / 110)
        self.assertAlmostEqual(american_to_decimal("+150"), 2.5)
        self.assertAlmostEqual(implied_probability(-110), 110 / 210)
        self.assertAlmostEqual(implied_probability(150), .4)
        pair = no_vig_probabilities(-110, -110)
        self.assertAlmostEqual(pair["over"], .5)
        self.assertAlmostEqual(pair["under"], .5)
        self.assertAlmostEqual(pair["overround"], 10 / 210)
        pair = no_vig_probabilities(-150, 130)
        self.assertAlmostEqual(pair["over"] + pair["under"], 1)

    def test_invalid_odds_are_rejected(self):
        for odds in (0, 99, -99, math.inf, math.nan, "", None, True):
            with self.assertRaises(ValueError):
                american_to_decimal(odds)


class TeamContextTests(unittest.TestCase):
    def test_spread_sign_and_push_settlement(self):
        rows = [
            {"date": "2026-11-01", "team_score": 24, "opponent_score": 20},
            {"date": "2026-11-08", "team_score": 23, "opponent_score": 20},
            {"date": "2026-11-15", "team_score": 19, "opponent_score": 20},
            {"date": "2026-11-22", "team_score": 0, "opponent_score": 0, "completed": False},
        ]
        result = analyze_spread(rows, -3)
        summary = result["season"]
        self.assertEqual((summary["covers"], summary["non_covers"], summary["pushes"]), (1, 1, 1))
        self.assertEqual(summary["mean_margin"], 2)
        self.assertEqual(analyze_spread(rows, 3)["season"]["covers"], 3)

    def test_rest_uses_eastern_calendar_dates_and_elapsed_hours(self):
        result = rest_context("2026-11-23T01:20:00Z", "2026-11-26T21:30:00Z")
        self.assertEqual(result["days_between_games"], 4)
        self.assertEqual(result["full_calendar_days_off"], 3)
        self.assertAlmostEqual(result["hours_between_kickoffs"], 92 + 10 / 60)
        self.assertTrue(result["short_week"])
        self.assertFalse(result["extended_rest"])
        self.assertEqual(rest_context("2026-11-12", "2026-11-22")["days_between_games"], 10)
        self.assertIsNone(rest_context(None, "2026-11-22")["days_between_games"])
        with self.assertRaises(ValueError):
            rest_context("2026-11-22", "2026-11-20")


if __name__ == "__main__":
    unittest.main()
