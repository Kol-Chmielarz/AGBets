"""Leakage, cohort, freezing, and missingness tests for experimental forecasts."""
from datetime import date, timedelta
import copy
import unittest

from nfl.model import CANDIDATES, SPECS, evaluate, forecast, game_day, point_prediction, walk_forward


def row(day, value=20, player="qb", position="QB", season=2025, week=1, volume=30):
    return {"date": str(day), "event_id": f"{player}-{day}", "player_id": player, "position": position,
            "season": season, "week": week, "name": "Test Player",
            "stats": {"completions": value, "passing_attempts": volume, "passing_yards": value * 10,
                      "rushing_attempts": volume, "rushing_yards": value, "targets": volume,
                      "receptions": value, "receiving_yards": value * 10}}


def config(method="mean_last5", trained="2026-01-05", **extra):
    return {"method": method, "trained_through": trained, "min_games": 5, **extra}


class ForecastTests(unittest.TestCase):
    def test_excludes_target_day_future_missing_and_duplicates(self):
        rows = [row(f"2026-10-{day:02d}", day) for day in range(1, 7)]
        rows += [row("2026-10-07T00:00:00-04:00", 999), row("2026-10-08", 999), row("2026-10-06", 6)]
        rows += [{"date": "2026-10-05", "stats": {"completions": None}}]
        result = forecast(rows, "completions", before="2026-10-07T23:00:00-04:00", config=config())
        self.assertTrue(result["eligible"])
        self.assertEqual(result["mean"], 4)
        self.assertEqual(result["n"], 5)

    def test_insufficient_history_and_wrong_prior_role_withhold(self):
        rows = [row(f"2026-10-{day:02d}") for day in range(1, 5)]
        self.assertIsNone(forecast(rows, "completions", before="2026-10-20", config=config())["mean"])
        rows.append(row("2026-10-05", position="WR"))
        self.assertIsNone(forecast(rows, "completions", before="2026-10-20", config=config())["mean"])
        rows = [row(f"2026-10-{day:02d}", volume=5) for day in range(1, 6)]
        self.assertIsNone(forecast(rows, "completions", before="2026-10-20", config=config())["mean"])

    def test_hindsight_selected_model_is_withheld_for_historical_kickoff(self):
        rows = [row(f"2025-10-{day:02d}") for day in range(1, 6)]
        result = forecast(rows, "completions", before="2025-10-20", config=config())
        self.assertIsNone(result["mean"])
        self.assertTrue(any("predates" in warning for warning in result["warnings"]))

    def test_receiving_live_forecasts_withheld_for_missing_appearance_bias(self):
        rows = [row(f"2026-10-{day:02d}", position="WR", volume=6) for day in range(1, 6)]
        result = forecast(rows, "receiving_yards", before="2026-10-20", config=config())
        self.assertIsNone(result["mean"])
        self.assertFalse(result["eligible"])
        self.assertTrue(any("omit" in warning for warning in result["warnings"]))

    def test_methods_use_only_supplied_prior_features(self):
        rows = [row(f"2026-10-{day:02d}", value=day, volume=10) for day in range(1, 11)]
        self.assertEqual(point_prediction(rows, "completions", "mean_last5"), 8)
        self.assertEqual(point_prediction(rows, "completions", "mean_last10"), 5.5)
        self.assertEqual(point_prediction(rows, "completions", "volume_efficiency"), 5.5)
        self.assertGreater(point_prediction(rows, "completions", "ewma_half3"), 5.5)

    def test_date_only_and_timestamp_calendar_boundaries(self):
        self.assertEqual(game_day("2026-11-23"), date(2026, 11, 23))
        self.assertEqual(game_day("2026-11-23T01:20:00Z"), date(2026, 11, 22))
        with self.assertRaises(ValueError):
            forecast([], "completions", before="bad")


class WalkForwardTests(unittest.TestCase):
    def test_zero_target_outcome_and_no_target_volume_filter(self):
        rows = [row(f"2024-12-{day:02d}", season=2024) for day in range(1, 6)]
        target = row("2025-09-01", value=0, volume=0, position="WR")
        rows.append(target)
        predictions = walk_forward(rows)
        completion = next(item for item in predictions if item["market"] == "completions")
        self.assertEqual(completion["actual"], 0)
        self.assertEqual(completion["position_from_prior_game"], "QB")
        self.assertEqual(completion["predictions"]["mean_last5"], 20)

    def test_same_day_result_never_enters_another_target_prediction(self):
        rows = [row(f"2024-12-{day:02d}", season=2024) for day in range(1, 6)]
        target_a = row("2025-09-01", value=999)
        target_b = row("2025-09-01", value=0)
        target_b["event_id"] = "second-same-day"
        predictions = [p for p in walk_forward(rows + [target_a, target_b]) if p["market"] == "completions"]
        self.assertEqual(len(predictions), 2)
        self.assertTrue(all(p["predictions"]["mean_last5"] == 20 for p in predictions))
        self.assertTrue(all(p["last_history_date"] < p["date"] for p in predictions))

    def test_current_game_cannot_make_prior_ineligible_role_eligible(self):
        rows = [row(f"2024-12-{day:02d}", season=2024, volume=1) for day in range(1, 6)]
        rows.append(row("2025-09-01", volume=50))
        self.assertEqual(walk_forward(rows), [])

    def prediction_fixture(self):
        result = []
        for market in SPECS:
            for season, week, day in ((2025, 1, "2025-09-01"), (2025, 13, "2025-12-01"), (2026, 1, "2026-09-01")):
                result.append({"market": market, "season": season, "week": week, "date": day, "actual": 10,
                               "predictions": {candidate: 10 if candidate == "mean_last10" else 20 for candidate in CANDIDATES}})
        return result

    def test_heldout_labels_cannot_change_selected_methods_or_calibration(self):
        predictions = self.prediction_fixture()
        selected, _ = evaluate(predictions)
        changed = copy.deepcopy(predictions)
        for item in changed:
            if item["season"] == 2026:
                item["actual"] = 100000
        again, _ = evaluate(changed)
        self.assertEqual(selected, again)
        self.assertTrue(all(item["method"] == "mean_last10" for item in selected["markets"].values()))

    def test_frozen_choices_are_not_reselected_after_development_changes(self):
        predictions = self.prediction_fixture()
        frozen, _ = evaluate(predictions)
        changed = copy.deepcopy(predictions)
        for item in changed:
            if item["season"] == 2025:
                item["predictions"]["mean_last5"] = 10
                item["predictions"]["mean_last10"] = 100
        reused, _ = evaluate(changed, frozen=frozen)
        self.assertEqual(reused, frozen)


if __name__ == "__main__":
    unittest.main()
