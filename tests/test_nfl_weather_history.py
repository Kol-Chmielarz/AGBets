import unittest

from nfl.features_v4 import game_env_v4
from nfl.model_v4 import anchored_prior
from nfl.weather_history import (
    classify_target_condition,
    classify_weather_condition,
    condition_similarity_weight,
)


class NflWeatherHistoryTests(unittest.TestCase):
    def test_classify_weather_condition_buckets(self):
        # Dome / indoor always returns indoor with 0 severity regardless of outside weather
        cond, sev = classify_weather_condition(True, wind_mph=25.0, gust_mph=45.0, precip_in=0.5)
        self.assertEqual(cond, "indoor")
        self.assertEqual(sev, 0.0)

        # Week 12 KC @ BUF storm: 35.9F, 18.8 mph wind, 44.7 mph gusts, 0.552 in precip -> outdoor_severe
        cond, sev = classify_weather_condition(
            False, wind_mph=18.8, gust_mph=44.7, precip_in=0.552, snow_in=0.0, temp_f=35.9
        )
        self.assertEqual(cond, "outdoor_severe")
        self.assertEqual(sev, 1.0)

        # Moderate outdoor weather (e.g., 13 mph breeze or 33F chill)
        cond, sev = classify_weather_condition(False, wind_mph=13.0, gust_mph=20.0, precip_in=0.0, temp_f=48.0)
        self.assertEqual(cond, "outdoor_moderate")
        self.assertEqual(sev, 0.5)

        # Clean outdoor weather
        cond, sev = classify_weather_condition(False, wind_mph=6.0, gust_mph=11.0, precip_in=0.0, temp_f=64.0)
        self.assertEqual(cond, "outdoor_clean")
        self.assertEqual(sev, 0.0)

    def test_condition_similarity_weights_deweight_storm_outliers_and_upweight_matches(self):
        # Severe storm moving indoors for receiving/passing should be strongly downweighted
        w_severe_to_dome = condition_similarity_weight("outdoor_severe", "indoor", "receiving_yards")
        w_dome_to_dome = condition_similarity_weight("indoor", "indoor", "receiving_yards")
        w_clean_to_dome = condition_similarity_weight("outdoor_clean", "indoor", "receiving_yards")
        self.assertLessEqual(w_severe_to_dome, 0.30)
        self.assertGreater(w_dome_to_dome, w_clean_to_dome)
        self.assertGreater(w_clean_to_dome, w_severe_to_dome)

        # Matching severe-to-severe should upweight past storm performance
        w_severe_to_severe = condition_similarity_weight("outdoor_severe", "outdoor_severe", "passing_yards")
        w_dome_to_severe = condition_similarity_weight("indoor", "outdoor_severe", "passing_yards")
        self.assertGreater(w_severe_to_severe, 1.2)
        self.assertLess(w_dome_to_severe, 1.0)

        # Rushing has milder condition penalty than passing/receiving
        w_rush_severe = condition_similarity_weight("outdoor_severe", "indoor", "rushing_yards")
        self.assertGreater(w_rush_severe, w_severe_to_dome)
        self.assertLess(w_rush_severe, 1.0)

    def test_anchored_prior_downweights_recent_storm_outlier_for_dome_game(self):
        # Mimic a receiver with strong clean/dome production (88, 53, 49, 82, 53) followed by a Week 12 blizzard dud (19)
        history = [
            {"season": 2026, "weather_condition": "indoor", "stats": {"receiving_yards": 88.0}},
            {"season": 2026, "weather_condition": "outdoor_clean", "stats": {"receiving_yards": 53.0}},
            {"season": 2026, "weather_condition": "outdoor_clean", "stats": {"receiving_yards": 49.0}},
            {"season": 2026, "weather_condition": "indoor", "stats": {"receiving_yards": 82.0}},
            {"season": 2026, "weather_condition": "outdoor_clean", "stats": {"receiving_yards": 53.0}},
            {"season": 2026, "weather_condition": "outdoor_severe", "stats": {"receiving_yards": 19.0}},
        ]
        unweighted = anchored_prior(history, "receiving_yards", 2026)
        dome_weighted = anchored_prior(
            history, "receiving_yards", 2026, target_condition="indoor", market="receiving_yards"
        )
        storm_weighted = anchored_prior(
            history, "receiving_yards", 2026, target_condition="outdoor_severe", market="receiving_yards"
        )
        # Moving into a dome should recover significantly above the unweighted average
        self.assertGreater(dome_weighted, unweighted + 5.0)
        # Conversely, staying in another severe storm should lean lower than unweighted
        self.assertLess(storm_weighted, unweighted)

    def test_game_env_v4_backfills_missing_schedule_weather_from_history(self):
        game = {
            "home_team": "BUF",
            "away_team": "KC",
            "gameday": "2026-11-29",
            "roof": "outdoors",
            "spread_line": "-1.5",
            "total_line": "47.5",
            "div_game": "0",
            "wind": "",
            "temp": "",
        }
        hist = {
            "temp_f": 35.9,
            "wind_mph": 18.8,
            "gust_mph": 44.7,
            "precip_in": 0.552,
            "condition": "outdoor_severe",
        }
        env = game_env_v4(game, "KC", hist_weather=hist)
        self.assertEqual(env["is_indoor"], 0.0)
        self.assertAlmostEqual(env["effective_wind"], 18.8)
        self.assertEqual(env["high_wind"], 1.0)
        self.assertEqual(env["weather_severity"], 1.0)
        self.assertEqual(env["target_condition"], "outdoor_severe")

        # Live forecast overrides historical/schedule values for upcoming games
        live = {
            "roof_type": "dome",
            "forecast": {"values": {"wind_speed_10m": 20.0, "temperature_2m": 30.0}},
        }
        dome_game = {
            "home_team": "LA",
            "away_team": "KC",
            "gameday": "2026-12-03",
            "roof": "dome",
            "stadium": "SoFi Stadium",
            "spread_line": "-3.0",
            "total_line": "46.5",
        }
        self.assertEqual(classify_target_condition(dome_game, live_weather=live), "indoor")
        env_dome = game_env_v4(dome_game, "KC", live_weather=live)
        self.assertEqual(env_dome["target_condition"], "indoor")
        self.assertEqual(env_dome["weather_severity"], 0.0)
        self.assertEqual(env_dome["effective_wind"], 0.0)


if __name__ == "__main__":
    unittest.main()
