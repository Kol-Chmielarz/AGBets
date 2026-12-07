from datetime import datetime, timezone
import unittest

from nfl.consensus import implied, no_vig, scan_events
from nfl.environment import classify_roof, weather_flags


class NFLConsensusAndEnvTests(unittest.TestCase):
    def test_scan_events_handles_props_and_spreads_and_skips_exchanges(self):
        now = datetime(2026, 11, 29, 17, 0, tzinfo=timezone.utc)
        fresh = "2026-11-29T16:59:00Z"
        stale = "2026-11-29T16:00:00Z"
        events = [{
            "id": "e1",
            "away_team": "New Orleans Saints",
            "home_team": "Cincinnati Bengals",
            "bookmakers": [
                {
                    "key": "hardrockbet_fl",
                    "markets": [
                        {"key": "player_pass_yds", "last_update": fresh, "outcomes": [
                            {"name": "Over", "description": "Joe Burrow", "price": 115, "point": 265.5},
                            {"name": "Under", "description": "Joe Burrow", "price": -145, "point": 265.5},
                        ]},
                        {"key": "spreads", "last_update": fresh, "outcomes": [
                            {"name": "Cincinnati Bengals", "price": -108, "point": -9},
                            {"name": "New Orleans Saints", "price": -112, "point": 9},
                        ]},
                    ],
                },
                {
                    "key": "pinnacle",
                    "markets": [
                        {"key": "player_pass_yds", "last_update": fresh, "outcomes": [
                            {"name": "Over", "description": "Joe Burrow", "price": -105, "point": 265.5},
                            {"name": "Under", "description": "Joe Burrow", "price": -105, "point": 265.5},
                        ]},
                        {"key": "spreads", "last_update": fresh, "outcomes": [
                            {"name": "Cincinnati Bengals", "price": -105, "point": -9},
                            {"name": "New Orleans Saints", "price": -105, "point": 9},
                        ]},
                    ],
                },
                {
                    "key": "draftkings",
                    "markets": [
                        {"key": "player_pass_yds", "last_update": fresh, "outcomes": [
                            {"name": "Over", "description": "Joe Burrow", "price": -102, "point": 265.5},
                            {"name": "Under", "description": "Joe Burrow", "price": -110, "point": 265.5},
                        ]},
                        {"key": "spreads", "last_update": fresh, "outcomes": [
                            {"name": "Cincinnati Bengals", "price": -110, "point": -9},
                            {"name": "New Orleans Saints", "price": -110, "point": 9},
                        ]},
                    ],
                },
                {
                    "key": "bovada",
                    "markets": [{"key": "player_pass_yds", "last_update": stale, "outcomes": [
                        {"name": "Over", "description": "Joe Burrow", "price": -400, "point": 265.5},
                        {"name": "Under", "description": "Joe Burrow", "price": 300, "point": 265.5},
                    ]}],
                },
                {
                    "key": "kalshi",
                    "markets": [{"key": "player_pass_yds", "last_update": fresh, "outcomes": [
                        {"name": "Over", "description": "Joe Burrow", "price": -400, "point": 265.5},
                        {"name": "Under", "description": "Joe Burrow", "price": 300, "point": 265.5},
                    ]}],
                },
            ],
        }]
        res = scan_events(events, now=now)
        self.assertEqual(len(res), 4)
        top = res[0]
        self.assertEqual(top["player"], "Joe Burrow")
        self.assertEqual(top["booksUsed"], ["draftkings", "pinnacle"])
        self.assertTrue(top["flag"])
        self.assertGreater(top["ev"], 0.05)
        spread_rows = [r for r in res if r["market"] == "spreads"]
        self.assertTrue(all(r["warning"] is not None for r in spread_rows))
        a, b = no_vig(implied(-110), implied(-110))
        self.assertAlmostEqual(a + b, 1.0)

    def test_roof_classification_and_weather_flags(self):
        self.assertEqual(classify_roof({"fullName": "U.S. Bank Stadium", "indoor": True}, "MIN"), "dome")
        self.assertEqual(classify_roof({"fullName": "Lucas Oil Stadium"}, "IND"), "retractable")
        self.assertEqual(classify_roof({"fullName": "Huntington Bank Field"}, "CLE"), "outdoors")
        fc = {"values": {"wind_speed_10m": 18, "wind_gusts_10m": 28, "precipitation_probability": 70, "precipitation": 0.05, "temperature_2m": 28}}
        self.assertEqual(weather_flags(fc, "dome"), [])
        self.assertEqual(weather_flags(fc, "outdoors"), ["high_wind", "precipitation", "cold"])
        self.assertEqual(weather_flags({"values": {"wind_speed_10m": 12, "wind_gusts_10m": 29}}, "outdoors"), [])
        self.assertEqual(weather_flags({"values": {"wind_speed_10m": 12, "wind_gusts_10m": 30}}, "outdoors"), ["high_wind"])
        self.assertEqual(weather_flags({"values": {"wind_speed_10m": 15, "wind_gusts_10m": 20}}, "outdoors"), ["high_wind"])


if __name__ == "__main__":
    unittest.main()
