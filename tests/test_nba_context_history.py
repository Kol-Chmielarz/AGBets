from copy import deepcopy
import unittest

from nba.context_history import build_context_index, estimated_possessions, normalize_summary, shooting_quality_issues
from nba.history import CollectionError


def summary_fixture():
    def statistics(fga, oreb, tov, fta, threes):
        return [{"name": "fieldGoalsMade-fieldGoalsAttempted", "displayValue": f"40-{fga}"},
                {"name": "threePointFieldGoalsMade-threePointFieldGoalsAttempted", "displayValue": threes},
                {"name": "freeThrowsMade-freeThrowsAttempted", "displayValue": f"15-{fta}"},
                {"name": "offensiveRebounds", "displayValue": str(oreb)},
                {"name": "totalTurnovers", "displayValue": str(tov)},
                {"name": "turnovers", "displayValue": str(tov - 2)},
                {"name": "teamTurnovers", "displayValue": "2"}]
    return {"header": {"season": {"year": 2027, "type": 2}, "competitions": [{
        "id": "7", "date": "2026-11-10T02:00Z", "status": {"type": {"completed": True}},
        "competitors": [{"id": "1", "homeAway": "home", "score": "111", "team": {"displayName": "Team One"},
                         "linescores": [{"displayValue": "20"}] * 5},
                        {"id": "2", "homeAway": "away", "score": "99", "team": {"displayName": "Team Two"},
                         "linescores": [{"displayValue": "20"}] * 5}]}]},
        "boxscore": {"teams": [{"team": {"id": "1"}, "statistics": statistics(90, 10, 12, 20, "10-30")},
                               {"team": {"id": "2"}, "statistics": statistics(85, 8, 15, 25, "9-28")}],
                     "players": [{"team": {"id": "1"}, "statistics": [{"labels": ["MIN", "3PT", "PTS"],
                        "athletes": [{"athlete": {"id": "100", "displayName": "Historical Player"},
                                      "starter": True, "didNotPlay": False, "stats": ["30:30", "3-8", "20"]}]}]}]}}


def game(game_id, day, home_id="1", away_id="2", home_attempts=30, away_attempts=40,
         player_minutes=30, started=True, season=2027):
    return {"id": str(game_id), "date": day + "T23:00:00Z", "day": day, "season": season,
            "home": {"id": home_id, "name": "Home", "points": 110, "fg3m": 10, "fg3a": home_attempts},
            "away": {"id": away_id, "name": "Away", "points": 100, "fg3m": 12, "fg3a": away_attempts},
            "estimatedPossessions": 100, "pace48": 100, "overtimePeriods": 0,
            "players": [{"id": "100", "name": "Historical Player", "teamId": home_id, "teamName": "Home",
                         "minutes": player_minutes, "fg3m": 3, "fg3a": 8,
                         "started": started, "didNotPlay": player_minutes == 0}]}


class NBAContextHistoryTests(unittest.TestCase):
    def test_possession_formula_and_missing_fields(self):
        self.assertAlmostEqual(estimated_possessions({"fga": 90, "oreb": 10, "turnovers": 12, "fta": 20}), 100.8)
        self.assertIsNone(estimated_possessions({"fga": 90, "oreb": 10, "fta": 20}))
        self.assertIsNone(estimated_possessions({"fga": 1, "oreb": 10, "turnovers": 0, "fta": 0}))

    def test_summary_preserves_names_starts_minutes_and_overtime_adjusted_pace(self):
        result = normalize_summary(summary_fixture(), "7", 2027)
        self.assertEqual(result["day"], "2026-11-09")
        self.assertEqual(result["overtimePeriods"], 1)
        self.assertAlmostEqual(result["estimatedPossessions"], 101.9)
        self.assertAlmostEqual(result["pace48"], 101.9 * 48 / 53, places=4)
        self.assertEqual(result["players"][0]["name"], "Historical Player")
        self.assertEqual(result["players"][0]["teamName"], "Team One")
        self.assertEqual(result["players"][0]["minutes"], 30.5)
        self.assertTrue(result["players"][0]["started"])
        self.assertEqual(result["home"]["turnovers"], 12)
        self.assertEqual(result["home"]["turnoverSource"], "totalTurnovers")

    def test_wrong_season_nonfinal_and_nonregular_summaries_rejected(self):
        with self.assertRaisesRegex(CollectionError, "season identity"):
            normalize_summary(summary_fixture(), "7", 2026)
        data = summary_fixture()
        data["header"]["season"]["type"] = 3
        with self.assertRaisesRegex(CollectionError, "not regular"):
            normalize_summary(data)
        data = summary_fixture()
        data["header"]["competitions"][0]["status"]["type"]["completed"] = False
        with self.assertRaisesRegex(CollectionError, "not completed"):
            normalize_summary(data)
        data = summary_fixture()
        data["header"]["competitions"][0]["competitors"][0]["id"] = "130579"
        with self.assertRaisesRegex(CollectionError, "Non-NBA-club"):
            normalize_summary(data)

    def test_turnover_fallback_requires_player_plus_team_totals(self):
        data = summary_fixture()
        stats = data["boxscore"]["teams"][0]["statistics"]
        stats[:] = [item for item in stats if item["name"] != "totalTurnovers"]
        result = normalize_summary(data)
        self.assertEqual(result["home"]["turnovers"], 12)
        self.assertEqual(result["home"]["turnoverSource"], "turnovers+teamTurnovers")
        stats[:] = [item for item in stats if item["name"] != "teamTurnovers"]
        self.assertIsNone(normalize_summary(data)["estimatedPossessions"])

    def test_target_and_same_day_outcomes_cannot_change_features(self):
        prior = game("1", "2026-11-08")
        target = game("2", "2026-11-10", player_minutes=60, started=False)
        same_day = game("3", "2026-11-10", home_attempts=60)
        later = game("4", "2026-11-12", away_attempts=60)
        row = {"playerId": "100", "teamId": "1", "opponentId": "2", "season": 2027,
               "date": "2026-11-11T02:00:00Z", "home": True}
        before = build_context_index([prior]).features_for(row)
        after = build_context_index([prior, target, same_day, later]).features_for(row)
        self.assertEqual(before, after)
        self.assertEqual(after["asOfDate"], "2026-11-10")
        self.assertEqual(after["featureThroughDate"], "2026-11-08")
        self.assertEqual(after["playerLast5Minutes"], 30)
        self.assertEqual(after["playerLast5StartRate"], 1)

    def test_opponent_defense_uses_what_other_team_scored(self):
        # Team 2 attempted only 5 threes, but ALLOWED its opponent 40 attempts.
        opponent_game = game("1", "2026-11-08", home_id="2", away_id="3", home_attempts=5, away_attempts=40)
        team_game = game("2", "2026-11-09", home_id="1", away_id="4", away_attempts=20)
        row = {"playerId": "100", "teamId": "1", "opponentId": "2", "season": 2027, "date": "2026-11-10"}
        features = build_context_index([opponent_game, team_game]).features_for(row)
        self.assertEqual(features["opponentLast10ThreeAttemptsAllowedPer100"], 40)
        self.assertEqual(features["teamLast10ThreeAttemptsAllowedPer100"], 20)
        self.assertEqual(features["opponentLast10ThreePctAllowed"], .3)
        self.assertEqual(features["teamRestDays"], 0)
        self.assertTrue(features["teamBackToBack"])
        self.assertEqual(features["opponentRestDays"], 1)

    def test_player_history_preserves_trade_and_excludes_dnp_and_target_roster(self):
        previous_team = game("1", "2026-11-01", home_id="9", away_id="8", player_minutes=35)
        new_team = game("2", "2026-11-05", home_id="1", away_id="2", player_minutes=20)
        dnp = game("3", "2026-11-07", home_id="1", away_id="2", player_minutes=0)
        target = game("4", "2026-11-10", home_id="1", away_id="2", player_minutes=45)
        index = build_context_index([previous_team, new_team, dnp, target])
        history = index.prior_player_history("1", "100", "2026-11-10", 2027)
        self.assertEqual([row["gameId"] for row in history], ["2"])
        roster = index.prior_team_players("1", "2026-11-10", 2027)
        self.assertEqual(roster[0]["recentMeanMinutes"], 20)
        self.assertEqual(roster[0]["rosterObservedDate"], "2026-11-07")
        self.assertFalse(roster[0]["targetRosterConfirmed"])

    def test_prior_season_excluded_and_missing_context_remains_unknown(self):
        record = game("1", "2025-11-08", season=2026)
        row = {"playerId": "100", "teamId": "1", "opponentId": "2", "season": 2027, "date": "2026-11-10"}
        features = build_context_index([record]).features_for(row)
        self.assertFalse(features["contextAvailable"])
        self.assertIsNone(features["teamRestDays"])
        self.assertIsNone(features["playerLast5StartRate"])
        self.assertIsNone(features["opponentLast10ThreeAttemptsAllowedPer100"])

    def test_cup_final_workload_affects_rest_but_not_regular_stat_averages(self):
        regular = game("1", "2026-11-01", player_minutes=30)
        cup_final = game("2", "2026-11-09", home_attempts=60, away_attempts=60, player_minutes=50)
        cup_final["countsTowardRegularSeason"] = False
        cup_final["pace48"] = 200
        row = {"playerId": "100", "teamId": "1", "opponentId": "2", "season": 2027, "date": "2026-11-10"}
        features = build_context_index([regular, cup_final]).features_for(row)
        self.assertEqual(features["teamPriorGames"], 1)
        self.assertEqual(features["teamPriorWorkloadGames"], 2)
        self.assertEqual(features["teamRestDays"], 0)
        self.assertEqual(features["teamLast10Pace48"], 100)
        self.assertEqual(features["opponentLast10ThreeAttemptsAllowedPer100"], 30)
        self.assertEqual(features["leaguePriorGames"], 1)
        self.assertEqual(features["playerLast5Minutes"], 40)

    def test_shooting_reconciliation_keeps_rounded_zero_minutes_and_flags_real_disagreement(self):
        record = game("1", "2026-11-01", home_attempts=30)
        record["players"] = [{"id": str(i), "teamId": "1", "minutes": 0 if i == 0 else 30,
                              "fg3m": 2, "fg3a": 6, "didNotPlay": False} for i in range(5)]
        self.assertEqual(shooting_quality_issues(record), [])
        record["players"][0]["fg3a"] = 7
        issues = shooting_quality_issues(record)
        self.assertEqual(issues, [{"kind": "team_player_shooting_disagreement", "teamId": "1",
                                  "stat": "fg3a", "teamValue": 30, "playerSum": 31}])
        self.assertEqual(record["home"]["fg3a"], 30)

    def test_source_disagreement_withholds_stat_ratios_but_preserves_dates_and_roles(self):
        record = game("1", "2026-11-09")
        record["qualityIssues"] = [{"kind": "team_player_shooting_disagreement", "teamId": "1", "stat": "fg3a"}]
        row = {"playerId": "100", "teamId": "1", "opponentId": "2", "season": 2027, "date": "2026-11-10"}
        result = build_context_index([record]).features_for(row)
        self.assertIsNone(result["opponentLast10ThreeAttemptsAllowedPer100"])
        self.assertIsNone(result["opponentLast10ThreePctAllowed"])
        self.assertIsNone(result["leagueSeasonPace48"])
        self.assertEqual(result["opponentLast10ExcludedQualityGames"], 1)
        self.assertEqual(result["opponentLast10PossessionSamples"], 0)
        self.assertEqual(result["teamRestDays"], 0)
        self.assertEqual(result["playerLast5StartRate"], 1)
        self.assertEqual(result["playerLast5Minutes"], 30)


if __name__ == "__main__":
    unittest.main()
