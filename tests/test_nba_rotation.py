from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from nba.rotation import build_rotation_context, rotation_context, _read_archive


TARGET = {"id": "9999", "date": "2026-11-21T01:00:00Z", "season": 2027,
          "teamId": "1", "opponentId": "2", "playerId": "100", "playerName": "Selected"}
ROSTERS = {"1": {"100", "101"}, "2": {"201"}}


def player(player_id="100", team="1", minutes=30, started=True, **kwargs):
    return {"id": player_id, "name": {"100": "Selected", "101": "Teammate", "201": "Opponent"}.get(player_id, player_id),
            "teamId": team, "minutes": minutes, "started": started, "didNotPlay": False,
            "fg3m": 2, "fg3a": 6, "points": 18, **kwargs}


def game(game_id, day, selected=None, teammate=None, home="1", away="2", season=2027):
    return {"id": str(game_id), "date": day + "T23:00:00Z", "day": day, "season": season,
            "home": {"id": home, "name": "Team " + home, "points": 110},
            "away": {"id": away, "name": "Team " + away, "points": 100},
            "countsTowardRegularSeason": True, "qualityIssues": [],
            "sourceFetchedAt": "2026-11-28T12:00:00Z",
            "players": [selected or player(), teammate or player("101", minutes=20), player("201", team="2", minutes=32)]}


def archive(games, **kwargs):
    return {"status": "complete", "asOf": "2026-11-21", "completedSeasons": [2027],
            "createdAt": "2026-11-28T12:00:00Z", "records": games, "sources": [], **kwargs}


def role(result, player_id="100", side="team"):
    return next(row for row in result[side]["roles"] if row["id"] == player_id)


class RotationTests(unittest.TestCase):
    def test_strict_eastern_cutoff_and_explicit_target_exclusion(self):
        prior = game("1", "2026-11-19")
        prior["date"] = "2026-11-20T02:00:00Z"  # Nov19 Eastern, included.
        same_day = game("2", "2026-11-20", selected=player(minutes=60))
        same_day["date"] = "2026-11-21T02:00:00Z"  # Target Eastern date, excluded.
        target = game(TARGET["id"], "2026-11-18", selected=player(minutes=99))
        future = game("4", "2026-11-22", selected=player(minutes=60))
        result = build_rotation_context(archive([prior, same_day, target, future]), TARGET, ROSTERS)
        self.assertEqual(role(result)["avgMinutes"], 30)
        self.assertEqual(result["featureThroughDate"], "2026-11-19")
        self.assertEqual(result["coverage"]["excludedGames"]["onOrAfterTarget"], 2)
        self.assertEqual(result["coverage"]["excludedGames"]["targetGame"], 1)

    def test_trade_history_is_team_specific_before_appearance_limit(self):
        current = game("1", "2026-11-01", selected=player(minutes=20))
        previous_team = [game(str(i + 10), f"2026-11-{i+2:02d}",
                             selected=player(team="3", minutes=45), home="3") for i in range(15)]
        result = build_rotation_context(archive([current] + previous_team), TARGET, ROSTERS)
        self.assertEqual(result["player"]["appearances"], 1)
        self.assertEqual(result["player"]["startedVsBench"]["starter"]["avgMinutes"], 20)
        self.assertEqual(role(result)["avgMinutes"], 20)

    def test_teammate_explicit_dnp_is_separate_from_missing_zero_and_conflicts(self):
        games = []
        for i, state in enumerate(("played", "dnp", "missing", "zero", "missing_minutes", "conflict_minutes", "conflict_points"), 1):
            g = game(str(i), f"2026-11-{i:02d}")
            teammate = g["players"][1]
            if state == "dnp":
                teammate.update(didNotPlay=True, minutes=None, fg3m=None, fg3a=None, points=None)
            elif state == "missing":
                g["players"].pop(1)
            elif state == "zero":
                teammate.update(minutes=0)
            elif state == "missing_minutes":
                teammate.update(minutes=None)
            elif state == "conflict_minutes":
                teammate.update(didNotPlay=True, minutes=10)
            elif state == "conflict_points":
                teammate.update(didNotPlay=True, minutes=0, fg3m=0, fg3a=0, points=2)
            games.append(g)
        result = build_rotation_context(archive(games), TARGET, ROSTERS)
        split = result["player"]["teammates"][0]
        self.assertEqual((split["played"]["games"], split["didNotPlay"]["games"], split["unknown"]["games"]), (1, 1, 5))
        self.assertEqual(split["didNotPlay"]["avgMinutes"], 30)

    def test_stats_have_separate_denominators_and_per36_uses_paired_minutes(self):
        a = game("1", "2026-11-01", selected=player(minutes=30, fg3a=6, points=None))
        b = game("2", "2026-11-02", selected=player(minutes=10, fg3a=None, fg3m=None, points=8))
        result = build_rotation_context(archive([a, b]), TARGET, ROSTERS)
        selected = role(result)
        self.assertEqual(selected["appearances"], 2)
        self.assertEqual(selected["fg3aSamples"], 1)
        self.assertAlmostEqual(selected["fg3aPer36"], 7.2)
        summary = result["player"]["startedVsBench"]["starter"]
        self.assertEqual(summary["samples"], {"minutes": 2, "fg3a": 1, "fg3m": 1, "points": 1})
        self.assertEqual(summary["avgPoints"], 8)
        self.assertEqual(summary["avg3pa"], 6)

    def test_recent_minutes_windows_are_team_games_without_dnp_zeros(self):
        games = []
        for i in range(1, 11):
            selected = player(minutes=10 if i <= 5 else 40)
            if i >= 8:
                selected.update(didNotPlay=True, minutes=None, fg3m=None, fg3a=None, points=None)
            games.append(game(str(i), f"2026-11-{i:02d}", selected=selected))
        result = build_rotation_context(archive(games), TARGET, ROSTERS)
        selected = role(result)
        self.assertEqual((selected["last5Minutes"], selected["last5Appearances"]), (40, 2))
        self.assertEqual((selected["previous5Minutes"], selected["previous5Appearances"]), (10, 5))
        self.assertEqual(selected["minutesChange"], 30)
        self.assertEqual(selected["lastGameStatus"], "did_not_play")
        self.assertIsNone(selected["lastGameMinutes"])
        self.assertIsNone(selected["lastGameStarted"])
        self.assertEqual(selected["lastAppearanceDate"], "2026-11-07")

    def test_roster_filter_keeps_newcomer_unknown_and_withholds_unavailable(self):
        games = [game("1", "2026-11-01")]
        result = build_rotation_context(archive(games), TARGET, {"1": {"100", "999"}, "2": set()})
        self.assertEqual({p["id"] for p in result["team"]["roles"]}, {"100", "999"})
        newcomer = role(result, "999")
        self.assertEqual(newcomer["appearances"], 0)
        self.assertIsNone(newcomer["avgMinutes"])
        self.assertIsNone(newcomer["fg3aPer36"])
        self.assertEqual(newcomer["lastGameStatus"], "unknown")
        self.assertEqual(result["opponent"]["roles"], [])
        self.assertEqual(result["opponent"]["rosterFilter"]["mode"], "unavailable")
        self.assertEqual(result["status"], "partial")
        unfiltered = build_rotation_context(archive(games), TARGET)
        self.assertEqual(unfiltered["team"]["rosterFilter"]["mode"], "historical_unfiltered")

    def test_season_cup_nonclub_quality_and_incomplete_games_excluded(self):
        records = [game("1", "2026-11-01")]
        other_season = game("2", "2025-11-01", season=2026)
        cup = game("401809839", "2026-11-02")
        nonclub = game("4", "2026-11-03", home="130579")
        quality = game("5", "2026-11-04"); quality["qualityIssues"] = [{"kind": "disagreement"}]
        incomplete = game("6", "2026-11-05"); incomplete["completed"] = False
        postseason = game("7", "2026-11-06"); postseason["seasonType"] = {"type": 3}
        result = build_rotation_context(archive(records + [other_season, cup, nonclub, quality, incomplete, postseason]), TARGET, ROSTERS)
        self.assertEqual(result["team"]["games"], 1)
        exclusions = result["coverage"]["excludedGames"]
        self.assertEqual((exclusions["otherSeason"], exclusions["nonRegular"], exclusions["nonClubTeams"],
                          exclusions["qualityInvalid"], exclusions["incomplete"]), (1, 2, 1, 1, 1))

    def test_identical_game_duplicates_dedupe_and_conflicting_duplicates_exclude(self):
        first = game("1", "2026-11-01")
        duplicate = deepcopy(first); duplicate["sourceFetchedAt"] = "2026-11-29T00:00Z"
        conflict = game("2", "2026-11-02")
        changed = deepcopy(conflict); changed["players"][0]["minutes"] = 45
        result = build_rotation_context(archive([first, duplicate, conflict, changed]), TARGET, ROSTERS)
        self.assertEqual(role(result)["appearances"], 1)
        self.assertEqual(result["coverage"]["excludedGames"]["duplicateRecords"], 2)
        self.assertEqual(result["coverage"]["excludedGames"]["conflictingDuplicateIds"], 1)

    def test_nested_explicit_incomplete_status_is_excluded(self):
        valid = game("1", "2026-11-01")
        unfinished = game("2", "2026-11-02")
        unfinished["status"] = {"type": {"completed": False, "state": "in"}}
        result = build_rotation_context(archive([valid, unfinished]), TARGET, ROSTERS)
        self.assertEqual(result["team"]["games"], 1)
        self.assertEqual(result["coverage"]["excludedGames"]["incomplete"], 1)

    def test_duplicate_eligibility_conflicts_are_order_independent(self):
        valid = game("1", "2026-11-01")
        for field, value in (("completed", False), ("state", "pre"),
                             ("status", {"type": {"completed": False, "state": "in"}}),
                             ("seasonType", {"type": 3}), ("valid", False)):
            conflict = deepcopy(valid)
            conflict[field] = value
            for records in ([valid, conflict], [conflict, valid]):
                with self.subTest(field=field, first=records[0].get(field)):
                    result = build_rotation_context(archive(records), TARGET, ROSTERS)
                    self.assertEqual(result["team"]["games"], 0)
                    self.assertEqual(result["coverage"]["excludedGames"]["conflictingDuplicateIds"], 1)

    def test_unknown_start_and_selected_player_participation_have_explicit_counts(self):
        played = game("1", "2026-11-01", selected=player(started=None))
        dnp = game("2", "2026-11-02", selected=player(didNotPlay=True, minutes=None, fg3a=None, fg3m=None, points=None))
        missing = game("3", "2026-11-03"); missing["players"].pop(0)
        result = build_rotation_context(archive([played, dnp, missing]), TARGET, ROSTERS)
        self.assertEqual(result["coverage"]["selectedPlayerGamesChecked"], 3)
        self.assertEqual(result["coverage"]["selectedPlayerExplicitDnpGames"], 1)
        self.assertEqual(result["coverage"]["selectedPlayerUnknownGames"], 1)
        self.assertEqual(result["player"]["startedVsBench"]["unknown"]["games"], 1)
        self.assertEqual(role(result)["knownStarts"], 0)

    def test_teammates_rank_by_role_minutes_and_are_capped_at_eight(self):
        g = game("1", "2026-11-01")
        g["players"] = [player()] + [player(str(i), minutes=i-100) for i in range(101, 112)] + [player("201", team="2")]
        result = build_rotation_context(archive([g]), TARGET)
        comparisons = result["player"]["teammates"]
        self.assertEqual(len(comparisons), 8)
        self.assertEqual([row["id"] for row in comparisons], [str(i) for i in range(111, 103, -1)])

    def test_stale_partial_archive_warns_and_sources_are_attached(self):
        d = archive([game("1", "2026-11-01")], status="partial", asOf="2026-11-02")
        result = build_rotation_context(d, TARGET, ROSTERS)
        self.assertEqual(result["status"], "partial")
        self.assertFalse(result["coverage"]["archiveComplete"])
        self.assertFalse(result["coverage"]["archiveCurrentThroughTarget"])
        self.assertTrue(any("not an archived as-of backtest" in warning for warning in result["warnings"]))
        self.assertEqual(result["sources"][0]["gameId"], "1")
        self.assertEqual(result["sources"][0]["fetchedAt"], "2026-11-28T12:00:00Z")

    def test_wrapper_missing_malformed_and_mtime_cached_updates(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result = rotation_context(TARGET, root, ROSTERS)
            self.assertEqual(result["status"], "unavailable")
            self.assertIsInstance(result["sources"], list)
            path = root / "data/history/team_context.json"
            path.parent.mkdir(parents=True)
            for invalid in ("{broken", "[]", '{"records":null}'):
                path.write_text(invalid)
                result = rotation_context(TARGET, root, ROSTERS)
                self.assertEqual(result["status"], "unavailable")
                self.assertIsInstance(result["warnings"], list)
            path.write_text(json.dumps(archive([game("1", "2026-11-01")]), sort_keys=True))
            self.assertEqual(role(rotation_context(TARGET, root, ROSTERS))["avgMinutes"], 30)
            path.write_text(json.dumps(archive([game("1", "2026-11-01", selected=player(minutes=37))]), sort_keys=True))
            self.assertEqual(role(rotation_context(TARGET, root, ROSTERS))["avgMinutes"], 37)
            self.assertLessEqual(_read_archive.cache_info().currsize, 2)


if __name__ == "__main__":
    unittest.main()
