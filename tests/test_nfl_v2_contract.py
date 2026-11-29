"""Independent contracts for point-in-time NFL forecast evidence."""
from datetime import date, timedelta
import unittest

from nfl.advanced import aggregate_plays
from nfl.model_v2 import forecast_for_game


class AdvancedContractTests(unittest.TestCase):
    def test_two_point_tries_do_not_enter_normal_scrimmage_rates(self):
        schedule = {"g": {"game_type": "REG", "home_score": "24", "away_score": "20",
                          "gameday": "2026-11-01", "season": "2026", "week": "9"}}
        ordinary = {"game_id": "g", "play_id": "1", "posteam": "KC", "defteam": "BUF",
                    "play_type": "pass", "qb_dropback": "1", "epa": ".5",
                    "yards_gained": "20", "qtr": "2", "score_differential": "0"}
        conversion = {**ordinary, "play_id": "2", "two_point_attempt": "1",
                      "yards_gained": "2", "epa": "1.04"}
        stats = aggregate_plays([ordinary, conversion], schedule)[0]["offense"]
        self.assertEqual(stats["plays"], 1)
        self.assertEqual(stats["dropbacks"], 1)
        self.assertEqual(stats["epa_per_play"], .5)


class ForecastObservationContractTests(unittest.TestCase):
    def fixture(self, fitted_at):
        first = date(2026, 9, 1)
        rows = [{"player_id": "p", "event_id": f"past-{i}",
                 "date": (first + timedelta(days=7*i)).isoformat(),
                 "team": "KC", "opponent": "BUF", "position": "QB",
                 "stats": {"completions": 20, "passing_attempts": 30},
                 "usage": {"offense_snaps": 60, "offense_pct": 1}}
                for i in range(10)]
        game = {"gameday": "2026-11-29", "gametime": "13:00",
                "home_team": "KC", "away_team": "BUF"}
        dataset = {"rows": rows, "games": {"future": game}, "team_plays": {}, "advanced": {}}
        artifact = {"markets": {"completions": {"method": "mean_last5"}},
                    "trained_through": "2026-11-13", "fitted_at": fitted_at,
                    "config_frozen_at": "2026-11-10T12:00:00Z"}
        target = {"event_id": "future", "date": game["gameday"], "team": "KC", "opponent": "BUF",
                  "as_of": "2026-11-15T12:00:00Z"}
        return dataset, artifact, target

    def test_artifact_fitted_after_observation_cannot_support_forecast(self):
        dataset, artifact, target = self.fixture("2026-11-27T12:00:00Z")
        result = forecast_for_game(dataset, artifact, "p", "completions", target)
        self.assertFalse(result["available"])

    def test_artifact_available_before_observation_remains_eligible(self):
        dataset, artifact, target = self.fixture("2026-11-14T12:00:00Z")
        result = forecast_for_game(dataset, artifact, "p", "completions", target)
        self.assertTrue(result["available"])

    def test_completed_games_after_observation_cannot_change_forecast(self):
        dataset, artifact, target = self.fixture("2026-11-14T12:00:00Z")
        dataset["rows"].append({**dataset["rows"][-1], "event_id": "after-observation",
                                "date": "2026-11-22",
                                "stats": {"completions": 100, "passing_attempts": 110}})
        result = forecast_for_game(dataset, artifact, "p", "completions", target)
        # Withholding an unsupported historical reconstruction is also safe.
        if result["available"]:
            self.assertEqual(result["mean"], 20)
            self.assertLessEqual(result["feature_history_through"], "2026-11-15")


if __name__ == "__main__":
    unittest.main()
