import unittest
from datetime import date

from nba.providers import (
    ProviderService, aggregate_team_games, completed_before, made_attempted, minutes, parse_allowed,
    parse_defenders, parse_games, parse_injuries, parse_player_logs, parse_team_game,
    rest_context, season_for, validated_rest_context,
)


class ProviderParsingTests(unittest.TestCase):
    def test_made_attempted_rejects_missing_or_impossible_values(self):
        self.assertEqual(made_attempted("0-6"), (0, 6))
        self.assertEqual(made_attempted("3–9"), (3, 9))
        self.assertEqual(made_attempted("DNP"), (None, None))
        self.assertEqual(made_attempted("5-3"), (None, None))
        self.assertAlmostEqual(minutes("31:30"), 31.5)

    def test_game_log_excludes_dnp_preseason_live_and_missing_threes(self):
        events = {str(i): {"gameDate": f"2026-11-{10+i:02d}T00:30:00Z", "gameResult": "W",
                            "atVs": "vs", "team": {"id": "9"}, "opponent": {"id": "18", "abbreviation": "NY"}}
                  for i in range(1, 7)}
        events["4"]["gameResult"] = ""
        data = {"labels": ["MIN", "3PT", "PTS"], "events": events,
                "seasonTypes": [
                    {"displayName": "2026-27 Regular Season", "categories": [{"events": [
                        {"eventId": "1", "stats": ["31:30", "0-6", "8"]},
                        {"eventId": "2", "stats": ["0", "0-0", "0"]},
                        {"eventId": "3", "stats": ["20", "--", "9"]},
                        {"eventId": "4", "stats": ["12", "1-3", "5"]},
                        {"eventId": "1", "stats": ["31:30", "0-6", "8"]},
                    ]}]},
                    {"displayName": "2026-27 Preseason", "categories": [{"events": [
                        {"eventId": "5", "stats": ["20", "4-5", "20"]}]}]},
                ]}
        games = parse_player_logs(data)
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0]["fg3m"], 0)
        self.assertEqual(games[0]["minutes"], 31.5)
        self.assertTrue(games[0]["home"])

    def test_mislabeled_all_star_and_cup_games_do_not_enter_player_history(self):
        ids = ("ordinary", "allstar", "unknown", "401734908", "401809839")
        events = {key: {"gameDate": "2025-12-17T01:30:00Z", "gameResult": "W", "atVs": "vs",
                        "team": {"id": "9"}, "opponent": {"id": "18"}} for key in ids}
        events['allstar']['team']['id'] = '130579'
        events['unknown']['opponent'] = {}
        data = {"labels": ["MIN", "3PT"], "events": events, "seasonTypes": [
            {"displayName": "2025-26 Regular Season", "categories": [{"events": [
                {"eventId": key, "stats": ["30", "3-8"]} for key in ids]}]}]}
        self.assertEqual([row['id'] for row in parse_player_logs(data)], ['ordinary'])

    def test_rest_uses_eastern_calendar_and_never_selected_game(self):
        def event(game_id, stamp, done):
            return {"id": game_id, "date": stamp, "competitions": [{"status": {"type": {"completed": done}}}]}
        schedule = {"events": [event("old", "2026-11-25T03:00Z", True),
                               event("prev", "2026-11-27T03:30Z", True),
                               event("target", "2026-11-28T00:30Z", True),
                               event("postponed", "2026-11-26T22:00Z", False)]}
        result = rest_context(schedule, date(2026, 11, 27))
        self.assertEqual(result["days"], 0)
        self.assertTrue(result["backToBack"])
        self.assertEqual(result["gamesInLast4Days"], 3)
        self.assertEqual(len(completed_before(schedule, date(2026, 11, 27))), 2)

    def test_allowed_stats_take_scoring_opponent_not_defending_team(self):
        summary = {"header": {"competitions": [{"id": "1", "status": {"type": {"completed": True}},
                    "competitors": [{"id": "18", "score": "100"}, {"id": "9", "score": "110"}]}]},
                   "boxscore": {"teams": [
                    {"team": {"id": "18"}, "statistics": [{"name": "threePointFieldGoalsMade-threePointFieldGoalsAttempted", "displayValue": "9-20"}]},
                    {"team": {"id": "9"}, "statistics": [{"name": "threePointFieldGoalsMade-threePointFieldGoalsAttempted", "displayValue": "15-40"}]},
                   ]}}
        allowed = parse_allowed(summary, "18")
        self.assertEqual((allowed["fg3m"], allowed["fg3a"], allowed["points"]), (15, 40, 110))
        self.assertIsNone(parse_allowed(summary, "29"))
        summary["header"]["competitions"][0]["status"]["type"]["completed"] = False
        self.assertIsNone(parse_allowed(summary, "18"))

    def test_scheduled_scores_remain_unknown(self):
        data = {"events": [{"id": "1", "date": "2026-11-27T23:00Z", "status": {"type": {"state": "pre"}},
                             "competitions": [{"competitors": [
                                 {"homeAway": "home", "score": "0", "team": {"id": "18"}},
                                 {"homeAway": "away", "score": "0", "team": {"id": "9"}},
                             ]}]}]}
        self.assertIsNone(parse_games(data)[0]["home"]["score"])

    def test_api_failure_returns_missing_not_invented_data(self):
        class FailingCache:
            def get_json(self, *args, **kwargs):
                raise TimeoutError("offline")
        result = ProviderService(FailingCache()).games("2026-11-27")
        self.assertEqual(result["games"], [])
        self.assertTrue(result["warnings"])
        self.assertIn("error", result["sources"][0])

    def test_team_game_preserves_home_away_orientation(self):
        summary = {"header": {"competitions": [{"id": "7", "date": "2026-11-26T01:00Z",
                    "status": {"type": {"completed": True}}, "competitors": [
                        {"id": "18", "homeAway": "home", "score": "100", "team": {"abbreviation": "NY"}},
                        {"id": "9", "homeAway": "away", "score": "110", "team": {"abbreviation": "GS"}},
                    ]}]}, "boxscore": {"teams": [{"team": {"id": "9"}, "statistics": [
                        {"name": "threePointFieldGoalsMade-threePointFieldGoalsAttempted", "displayValue": "14-40"}]}]}}
        game = parse_team_game(summary, "9")
        self.assertEqual(game["opponent"], "NY")
        self.assertFalse(game["home"])
        self.assertTrue(game["won"])
        self.assertEqual((game["pointsFor"], game["pointsAgainst"], game["margin"], game["totalPoints"]), (110, 100, 10, 210))
        self.assertEqual(game["fg3m"], 14)
        other = parse_team_game(summary, "18")
        self.assertFalse(other["won"])
        self.assertEqual(other["margin"], -10)
        self.assertIsNone(other["fg3m"])
        self.assertIsNone(parse_team_game(summary, "19"))

    def test_team_aggregate_uses_weighted_shooting_percentage_and_explicit_sample(self):
        rest = {"days": 1, "backToBack": False, "gamesInLast4Days": 2}
        games = [dict(pointsFor=110, pointsAgainst=100, totalPoints=210, margin=10, won=True, fg3m=10, fg3a=20),
                 dict(pointsFor=100, pointsAgainst=110, totalPoints=210, margin=-10, won=False, fg3m=10, fg3a=40),
                 dict(pointsFor=120, pointsAgainst=110, totalPoints=230, margin=10, won=True, fg3m=None, fg3a=None)]
        team = aggregate_team_games("Example", games, rest, date(2026, 11, 27))
        self.assertEqual(team["sampleSize"], 3)
        self.assertEqual(team["shootingSampleSize"], 2)
        self.assertEqual(team["fg3Pct"], 33.33)
        self.assertEqual((team["wins"], team["losses"]), (2, 1))
        self.assertEqual(team["pointsFor"], 110)
        self.assertIsNone(aggregate_team_games("Example", [], rest, date(2026, 11, 27))["wins"])

    def test_matchup_rejects_game_outside_selected_date(self):
        class EmptyCache:
            def get_json(self, url, **kwargs):
                return {"data": {"events": []}, "url": url, "stale": False}
        with self.assertRaisesRegex(ValueError, "Game not found"):
            ProviderService(EmptyCache()).matchup("999", "2026-11-27")

    def test_injury_without_athlete_id_still_marks_defender_out(self):
        feed = {"injuries": [{"id": "2", "displayName": "Boston Celtics", "injuries": [
            {"status": "Out", "date": "2026-11-27T12:00Z", "athlete": {
                "displayName": "Mitchell Robinson", "links": [{"rel": ["playercard"],
                "href": "https://www.espn.com/nba/player/_/id/4263/mitchell-robinson"}]}}
        ]}]}
        injuries = parse_injuries(feed, ["2"])
        self.assertEqual(injuries[0]["playerId"], "4263")
        depth = {"team": {"id": "2"}, "depthchart": [{"positions": {"c": {"athletes": [
            {"id": "4263", "displayName": "Mitchell Robinson"}]}}}]}
        self.assertEqual(parse_defenders(depth, injuries)[0]["status"], "Out")
        injuries[0]["playerId"] = ""
        self.assertEqual(parse_defenders(depth, injuries)[0]["status"], "Out")
        injuries[0]["teamId"] = "18"
        self.assertEqual(parse_defenders(depth, injuries)[0]["status"], "No injury listed")

    def test_rest_withheld_for_postseason_and_intervening_future_games(self):
        def event(game_id, day, completed, season_type=2):
            return {"id": game_id, "date": day + "T23:00Z", "seasonType": {"type": season_type},
                    "competitions": [{"status": {"type": {"completed": completed, "name": "STATUS_FINAL" if completed else "STATUS_SCHEDULED"}}}]}
        schedule = {"events": [event("prior", "2099-11-20", True),
                               event("pending", "2099-11-25", False),
                               event("target", "2099-11-27", False)]}
        rest, warning = validated_rest_context(schedule, date(2099, 11, 27), "target")
        self.assertIsNone(rest["days"])
        self.assertIsNone(rest["backToBack"])
        self.assertIn("intervening", warning)
        schedule["events"].pop(1)
        rest, warning = validated_rest_context(schedule, date(2099, 11, 27), "target")
        self.assertEqual(rest["days"], 6)
        self.assertIsNone(warning)
        schedule["events"][-1]["seasonType"]["type"] = 3
        rest, warning = validated_rest_context(schedule, date(2099, 11, 27), "target")
        self.assertIsNone(rest["days"])
        self.assertIn("playoff", warning)

    def test_season_is_ending_year(self):
        self.assertEqual(season_for("2026-11-27"), 2027)
        self.assertEqual(season_for("2027-04-15"), 2027)


if __name__ == "__main__":
    unittest.main()
