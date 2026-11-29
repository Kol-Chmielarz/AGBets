import unittest
import csv
import gzip
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
from datetime import datetime, timezone
from nfl.advanced import AdvancedStore, aggregate_plays, prior_games
from nfl.environment import select_location, kickoff_forecast, game_weather


class AdvancedTests(unittest.TestCase):
    def setUp(self):
        self.schedule = {"g": {"game_type":"REG", "home_score":"14", "away_score":"10", "gameday":"2026-11-01", "season":"2026", "week":"9"}}

    def play(self, ident, **overrides):
        return {"game_id":"g", "play_id":str(ident), "posteam":"KC", "defteam":"BUF", "play_type":"pass", "qb_dropback":"1", "epa":"0.5", "yards_gained":"20", "qtr":"2", "score_differential":"0", **overrides}

    def test_scrimmage_definition_sacks_missing_epa_and_duplicates(self):
        rows = [self.play(1), self.play(1), self.play(2, sack="1", epa="-1", yards_gained="-5"), self.play(3, play_type="run", qb_dropback="0", epa="", yards_gained="10"), self.play(4, no_play="1"), self.play(5, qb_spike="1"), self.play(6, qb_kneel="1")]
        result = aggregate_plays(rows, self.schedule)[0]["offense"]
        self.assertEqual(result["plays"], 3)
        self.assertEqual(result["epa_sample"], 2)
        self.assertEqual(result["epa_per_play"], -.25)
        self.assertEqual(result["success_rate"], .5)
        self.assertEqual(result["sack_rate"], .5)
        self.assertAlmostEqual(result["neutral_pass_rate"], 2/3)

    def test_opposing_offense_is_defense_allowed(self):
        result = aggregate_plays([self.play(1), self.play(2, posteam="BUF", defteam="KC", epa="-2")], self.schedule)
        kc = next(r for r in result if r["team"] == "KC")
        self.assertEqual(kc["offense"]["epa_per_play"], .5)
        self.assertEqual(kc["defense"]["epa_per_play"], -2)

    def test_same_day_and_unfinished_games_excluded(self):
        rows = aggregate_plays([self.play(1)], self.schedule)
        self.assertEqual(prior_games(rows, "KC", "2026-11-01T23:59:00-05:00"), [])
        self.assertEqual(len(prior_games(rows, "KC", "2026-11-02")), 1)
        self.schedule["g"]["home_score"] = ""
        self.assertEqual(aggregate_plays([self.play(1)], self.schedule), [])

    def test_unchanged_derived_snapshot_is_not_rewritten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            store = AdvancedStore(path / "advanced", path / "history")
            store.history_dir.mkdir()
            game = {"game_id": "g", **self.schedule["g"]}
            with (store.history_dir / "2026-schedules.csv").open("w") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(game)); writer.writeheader(); writer.writerow(game)
            play = self.play(1)
            with gzip.open(store.path / "2026-pbp.csv.gz", "wt") as handle:
                writer = csv.DictWriter(handle, fieldnames=list(play)); writer.writeheader(); writer.writerow(play)
            with patch.object(store, "_download", return_value={"fetched_at": "2026-11-27T18:00:00Z"}):
                first = store.refresh(2026, skip_unchanged=True)
                snapshot = (store.path / "2026-team-games.json").read_bytes()
                second = store.refresh(2026, skip_unchanged=True)
            self.assertTrue(first["data"]["derived_regenerated"])
            self.assertFalse(second["data"]["derived_regenerated"])
            self.assertEqual(snapshot, (store.path / "2026-team-games.json").read_bytes())


class EnvironmentTests(unittest.TestCase):
    def test_city_state_country_match_must_be_unique(self):
        rows = [{"name":"Cincinnati", "admin1":"Ohio", "country_code":"US", "latitude":39}]
        address = {"city":"Cincinnati", "state":"OH", "country":"USA"}
        self.assertEqual(select_location(rows, address)["latitude"],39)
        self.assertIsNone(select_location(rows*2, address))
        self.assertIsNone(select_location(rows, {**address, "state":"CA"}))

    def test_nearest_hour_preserves_units_and_missing_values(self):
        kickoff = datetime(2026,11,29,18,30,tzinfo=timezone.utc)
        raw = {"hourly":{"time":[kickoff.timestamp()-1800, kickoff.timestamp()+1800], "temperature_2m":[50,None]}, "hourly_units":{"temperature_2m":"°F"}}
        result = kickoff_forecast(raw,kickoff)
        self.assertEqual(result["values"]["temperature_2m"],50)
        self.assertEqual(result["units"]["temperature_2m"],"°F")
        self.assertIsNone(kickoff_forecast(raw,datetime(2026,12,10,tzinfo=timezone.utc)))

    def test_city_and_same_name_neighborhood_are_distinguished(self):
        address = {"city": "Miami Gardens", "state": "FL", "country": "USA"}
        city = {"name": "Miami Gardens", "admin1": "Florida", "country_code": "US", "feature_code": "PPL"}
        neighborhood = {**city, "feature_code": "PPLX"}
        self.assertEqual(select_location([city, neighborhood], address), city)
        self.assertIsNone(select_location([city, {**city, "id": "second city"}], address))

    def test_past_weather_does_not_fetch_current_forecast(self):
        class Never:
            def fetch_json(self,*args,**kwargs):
                raise AssertionError("must not fetch")
        result = game_weather(Never(),{"date":"2025-01-01T18:00Z"},now=datetime(2026,11,27,tzinfo=timezone.utc))
        self.assertIsNone(result["data"]["forecast"])
        self.assertIn("past-game",result["data"]["unavailable_reason"])


if __name__ == '__main__':
    unittest.main()
