"""Descriptive rotation research from prior, team-specific completed box scores.

This module never changes a forecast, estimates an injury boost, or infers a
future starting lineup. Teammate comparisons describe whole games in which the
teammate explicitly played versus was explicitly listed didNotPlay. They are
not court-stint on/off statistics or causal effects.
"""

from collections import Counter, defaultdict
from datetime import date, datetime
from functools import lru_cache
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

from nba.data_quality import CUP_FINALS, NBA_TEAM_IDS

ROOT = Path(__file__).resolve().parents[1]
ET = ZoneInfo("America/New_York")
PLAYER_WINDOW = 20
TEAMMATE_LIMIT = 8
SCOPE = (
    "Prior same-season, same-team completed NBA regular-season games. Role five-game windows use "
    "played appearances within the latest five team games versus the preceding five team games. Teammate splits describe "
    "whole-game associations, not court-stint on/off, injury effects or future lineups."
)
RECONSTRUCTION_WARNING = (
    "Historical reconstruction uses box scores retrieved later and may include corrections; "
    "this is not an archived as-of backtest. Prior starts do not confirm a future lineup."
)


def _day(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(ET).date() if parsed.tzinfo else parsed.date()
    except (ValueError, TypeError):
        return None


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _count(value):
    result = _number(value)
    return result if result is not None and result >= 0 and result.is_integer() else None


def _state(player):
    if not player or player.get("_ambiguous"):
        return "unknown"
    minutes = _number(player.get("minutes"))
    if player.get("didNotPlay") is True:
        # A DNP flag contradicted by positive recorded minutes/counts is unknown.
        if minutes is not None and minutes != 0:
            return "unknown"
        if any((_number(player.get(stat)) or 0) > 0 for stat in ("fg3a", "fg3m", "points")):
            return "unknown"
        return "did_not_play"
    return "played" if minutes is not None and 0 < minutes <= 100 else "unknown"


def _stats(player):
    values = {"minutes": _number(player.get("minutes")),
              "fg3a": _count(player.get("fg3a")), "fg3m": _count(player.get("fg3m")),
              "points": _count(player.get("points"))}
    if values["fg3a"] is not None and values["fg3m"] is not None and values["fg3m"] > values["fg3a"]:
        values["fg3a"] = values["fg3m"] = None
    return values


def _mean(values):
    values = [value for value in values if value is not None]
    return sum(values) / len(values) if values else None


def _id_order(player_id):
    return (0, int(player_id)) if str(player_id).isdigit() else (1, str(player_id))


def _players(game, team_id):
    result = {}
    for player in game.get("players", []):
        if not isinstance(player, dict) or str(player.get("teamId")) != str(team_id):
            continue
        player_id = str(player.get("id", ""))
        if not player_id:
            continue
        if player_id in result:
            fields = ("minutes", "fg3m", "fg3a", "points", "started", "didNotPlay")
            if any(result[player_id].get(key) != player.get(key) for key in fields):
                result[player_id] = {"id": player_id, "teamId": str(team_id), "_ambiguous": True,
                                     "name": player.get("name") or player.get("playerName")}
        else:
            result[player_id] = player
    return result


def _game_signature(game):
    # Retrieval metadata differences do not turn identical outcomes into conflicts.
    relevant = {key: game.get(key) for key in (
        "date", "season", "home", "away", "players", "countsTowardRegularSeason", "qualityIssues",
        "seasonType", "valid", "completed", "state", "status")}
    return json.dumps(relevant, sort_keys=True, separators=(",", ":"), default=str)


def _eligible_games(dataset, target, target_day):
    excluded = Counter({name: 0 for name in (
        "otherSeason", "onOrAfterTarget", "targetGame", "nonRegular", "nonClubTeams",
        "duplicateRecords", "conflictingDuplicateIds", "qualityInvalid", "incomplete",
        "invalidDate", "invalidRecord")})
    by_id = defaultdict(list)
    for game in dataset.get("records", []):
        if not isinstance(game, dict) or not game.get("id"):
            excluded["invalidRecord"] += 1
            continue
        by_id[str(game["id"])].append(game)
    result = []
    target_id = str(target.get("id") or target.get("gameId") or "")
    for game_id, copies in by_id.items():
        if len(copies) > 1:
            excluded["duplicateRecords"] += len(copies) - 1
            if len({_game_signature(game) for game in copies}) > 1:
                excluded["conflictingDuplicateIds"] += 1
                continue
        game = copies[0]
        if not isinstance(game.get("players", []), list):
            excluded["invalidRecord"] += 1
            continue
        if str(game.get("season")) != str(target["season"]):
            excluded["otherSeason"] += 1
            continue
        if game_id == target_id:
            excluded["targetGame"] += 1
            continue
        day = _day(game.get("date"))
        if day is None:
            excluded["invalidDate"] += 1
            continue
        if day >= target_day:
            excluded["onOrAfterTarget"] += 1
            continue
        home, away = game.get("home", {}), game.get("away", {})
        if (not isinstance(home, dict) or not isinstance(away, dict) or
                str(home.get("id")) not in NBA_TEAM_IDS or str(away.get("id")) not in NBA_TEAM_IDS or
                str(home.get("id")) == str(away.get("id"))):
            excluded["nonClubTeams"] += 1
            continue
        raw_season_type = game.get("seasonType", "2")
        if isinstance(raw_season_type, dict):
            raw_season_type = raw_season_type.get("type", raw_season_type.get("name", "unknown"))
        season_type = str(raw_season_type).casefold()
        if (game.get("countsTowardRegularSeason") is False or game_id in CUP_FINALS or
                any(word in season_type for word in ("preseason", "postseason", "playoff", "play-in", "play in", "all-star")) or
                season_type in {"1", "3", "4", "5"}):
            excluded["nonRegular"] += 1
            continue
        if game.get("qualityIssues") or game.get("valid") is False:
            excluded["qualityInvalid"] += 1
            continue
        status = game.get("status")
        completion_evidence = [game]
        if isinstance(status, dict):
            completion_evidence.append(status)
            if isinstance(status.get("type"), dict):
                completion_evidence.append(status["type"])
        if (any(item.get("completed") is False or item.get("state") in {"pre", "in"}
                for item in completion_evidence) or
                isinstance(status, str) and status.casefold() not in {"final", "post", "completed", "status_final"}):
            excluded["incomplete"] += 1
            continue
        # The normalized context archive contains completed games by contract;
        # it does not add a redundant completed=True to every record.
        result.append({**game, "_day": day.isoformat()})
    result.sort(key=lambda game: (game["_day"], str(game.get("date")), str(game["id"])), reverse=True)
    return result, dict(excluded)


def _summary(appearances):
    values = [_stats(player) for game, player in appearances]
    names = {"minutes": "avgMinutes", "fg3a": "avg3pa", "fg3m": "avg3pm", "points": "avgPoints"}
    result = {"games": len(appearances), "samples": {},
              "fromDate": min((game["_day"] for game, player in appearances), default=None),
              "throughDate": max((game["_day"] for game, player in appearances), default=None),
              "gameIds": [str(game["id"]) for game, player in appearances]}
    for stat, label in names.items():
        observed = [value[stat] for value in values if value[stat] is not None]
        result[label] = _mean(observed)
        result["samples"][stat] = len(observed)
    return result


def _roster_mode(roster_ids, team_id):
    if roster_ids is None:
        return "historical_unfiltered", None
    value = roster_ids.get(str(team_id), roster_ids.get(int(team_id)))
    if value is None:
        return "unavailable", set()
    ids = {str(player_id) for player_id in value}
    return ("current_roster", ids) if ids else ("unavailable", set())


def _team_roles(games, team_id, roster_ids, max_games):
    history = [game for game in games if team_id in {str(game["home"]["id"]), str(game["away"]["id"])}]
    recent = history[:max_games]
    mode, current_ids = _roster_mode(roster_ids, team_id)
    observed = {}
    for game in recent:
        for player_id, player in _players(game, team_id).items():
            observed.setdefault(player_id, player.get("name") or player.get("playerName") or f"Player {player_id}")
    ids = set(observed) if current_ids is None else current_ids
    roles = []
    for player_id in ids:
        played = [(game, player) for game in recent
                  if _state(player := _players(game, team_id).get(player_id)) == "played"]
        known = [player["started"] for game, player in played if isinstance(player.get("started"), bool)]
        last_ids = {str(game["id"]) for game in recent[:5]}
        previous_ids = {str(game["id"]) for game in recent[5:10]}
        last5 = [(game, player) for game, player in played if str(game["id"]) in last_ids]
        previous5 = [(game, player) for game, player in played if str(game["id"]) in previous_ids]
        last_mean = _mean([_number(player["minutes"]) for game, player in last5])
        previous_mean = _mean([_number(player["minutes"]) for game, player in previous5])
        last_player = _players(recent[0], team_id).get(player_id) if recent else None
        last_status = _state(last_player)
        shooting = [(value["fg3a"], value["minutes"]) for game, player in played
                    if (value := _stats(player))["fg3a"] is not None and value["minutes"] is not None]
        roles.append({"id": player_id, "name": observed.get(player_id, f"Player {player_id}"),
                      "appearances": len(played), "starts": sum(known), "knownStarts": len(known),
                      "avgMinutes": _mean([_number(player["minutes"]) for game, player in played]),
                      "last5Minutes": last_mean, "previous5Minutes": previous_mean,
                      "minutesChange": last_mean - previous_mean if last_mean is not None and previous_mean is not None else None,
                      "last5Appearances": len(last5), "previous5Appearances": len(previous5),
                      "lastGameMinutes": _number(last_player.get("minutes")) if last_status == "played" else None,
                      "lastGameStarted": last_player.get("started") if last_status == "played" and isinstance(last_player.get("started"), bool) else None,
                      "lastGameStatus": last_status, "lastGameDate": recent[0]["_day"] if recent else None,
                      "lastAppearanceDate": played[0][0]["_day"] if played else None,
                      "fg3aPer36": 36 * sum(attempts for attempts, mins in shooting) / sum(mins for attempts, mins in shooting) if shooting else None,
                      "fg3aSamples": len(shooting), "minutesSamples": len(played),
                      "fromDate": played[-1][0]["_day"] if played else None,
                      "throughDate": played[0][0]["_day"] if played else None})
    roles.sort(key=lambda role: (role["avgMinutes"] is None, -(role["avgMinutes"] or 0), _id_order(role["id"])))
    team_name = next((side.get("name") for game in history for side in (game["home"], game["away"])
                      if str(side["id"]) == team_id and side.get("name")), None)
    return {"id": team_id, "name": team_name, "games": len(recent),
            "fromDate": recent[-1]["_day"] if recent else None,
            "throughDate": recent[0]["_day"] if recent else None,
            "rosterFilter": {"mode": mode, "count": len(current_ids) if current_ids is not None else None},
            "roles": roles}, history


def build_rotation_context(dataset, target, roster_ids=None, max_games=10):
    """Build descriptive research; target performance fields are never read."""
    target_day = _day(target.get("date"))
    if target_day is None:
        raise ValueError("A valid target game date is required.")
    if not isinstance(max_games, int) or isinstance(max_games, bool) or not 1 <= max_games <= 20:
        raise ValueError("max_games must be an integer between 1 and 20.")
    team_id, opponent_id, player_id = (str(target.get(key, "")) for key in ("teamId", "opponentId", "playerId"))
    if team_id not in NBA_TEAM_IDS or opponent_id not in NBA_TEAM_IDS or team_id == opponent_id or not player_id:
        raise ValueError("Target requires distinct NBA club IDs and a selected player ID.")
    if not isinstance(dataset, dict) or not isinstance(dataset.get("records", []), list):
        raise ValueError("Expected a normalized team-context archive.")
    games, exclusions = _eligible_games(dataset, target, target_day)
    team, team_history = _team_roles(games, team_id, roster_ids, max_games)
    opponent, opponent_history = _team_roles(games, opponent_id, roster_ids, max_games)
    appearances, scanned, player_states = [], [], Counter()
    for game in team_history:
        selected = _players(game, team_id).get(player_id)
        state = _state(selected)
        scanned.append(game)
        player_states[state] += 1
        if state == "played":
            appearances.append((game, selected))
        if len(appearances) >= PLAYER_WINDOW:
            break
    started, bench, unknown_starts = [], [], []
    for pair in appearances:
        if pair[1].get("started") is True:
            started.append(pair)
        elif pair[1].get("started") is False:
            bench.append(pair)
        else:
            unknown_starts.append(pair)
    comparisons = []
    for teammate in [role for role in team["roles"] if role["id"] != player_id][:TEAMMATE_LIMIT]:
        buckets = {state: [] for state in ("played", "did_not_play", "unknown")}
        for game, selected in appearances:
            state = _state(_players(game, team_id).get(teammate["id"]))
            buckets[state].append((game, selected))
        comparisons.append({"id": teammate["id"], "name": teammate["name"],
                            "rankAvgMinutes": teammate["avgMinutes"],
                            "played": _summary(buckets["played"]),
                            "didNotPlay": _summary(buckets["did_not_play"]),
                            "unknown": _summary(buckets["unknown"])})
    player_name = next((player.get("name") or player.get("playerName") for game, player in appearances
                        if player.get("name") or player.get("playerName")),
                       target.get("playerName") or f"Player {player_id}")
    archive_day = _day(dataset.get("asOf"))
    archive_complete = dataset.get("status") == "complete"
    if "completedSeasons" in dataset and int(target["season"]) not in dataset["completedSeasons"]:
        archive_complete = False
    archive_current = archive_day is not None and archive_day >= target_day
    warnings = [RECONSTRUCTION_WARNING]
    if not archive_complete:
        warnings.append("The local context archive is incomplete; rotation samples may omit prior games.")
    if not archive_current:
        warnings.append("The local context archive does not reach the target date; recent games may be missing. Refresh the archive before treating these samples as current.")
    for label, result in (("Selected team", team), ("Opponent", opponent)):
        if not result["games"]:
            warnings.append(f"{label}: no eligible prior same-season games are available.")
        if result["rosterFilter"]["mode"] == "unavailable":
            warnings.append(f"{label}: current roster is unavailable; roster-filtered role rows are withheld.")
        elif result["rosterFilter"]["mode"] == "historical_unfiltered":
            warnings.append(f"{label}: showing historical participants without a current-roster filter; players may have changed teams.")
    if roster_ids is not None and archive_day is not None and target_day < archive_day:
        warnings.append("Supplied roster filtering uses the current roster, which may differ from the roster at this historical target date.")
    if not appearances:
        warnings.append("No eligible positive-minute appearances were found for this player on the selected team this season; prior-team games are not substituted.")
    if exclusions["qualityInvalid"] or exclusions["conflictingDuplicateIds"]:
        warnings.append("Quality-flagged games and conflicting duplicate game IDs were excluded; coverage lists the counts.")
    used = {str(game["id"]): game for game in team_history[:max_games] + opponent_history[:max_games] + scanned}
    source_lookup = {str(source.get("url")): source for source in dataset.get("sources", []) if isinstance(source, dict)}
    sources = []
    for game in sorted(used.values(), key=lambda row: (row["_day"], str(row["id"]))):
        url = f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/summary?event={game['id']}"
        source = source_lookup.get(url, {})
        sources.append({"source": source.get("source", "ESPN historical team box score"),
                        "url": url, "gameId": str(game["id"]), "gameDate": game["_day"],
                        "fetchedAt": source.get("fetchedAt") or game.get("sourceFetchedAt"),
                        "stale": bool(source.get("stale")), "publishedAt": source.get("publishedAt")})
    stale_source = any(source["stale"] for source in sources)
    if stale_source:
        warnings.append("At least one included box-score source is a stale cached snapshot.")
    complete = (archive_complete and archive_current and team["games"] and opponent["games"] and appearances and
                not stale_source and all(side["rosterFilter"]["mode"] != "unavailable" for side in (team, opponent)))
    status = "ready" if complete else "partial" if team["games"] or opponent["games"] else "unavailable"
    return {"status": status, "asOf": target_day.isoformat(), "contextAsOf": dataset.get("asOf"),
            "featureThroughDate": max((game["_day"] for game in used.values()), default=None),
            "archiveCreatedAt": dataset.get("createdAt"), "archiveStatus": dataset.get("status"),
            "scope": SCOPE, "team": team, "opponent": opponent,
            "player": {"id": player_id, "name": player_name, "teamId": team_id,
                       "appearances": len(appearances),
                       "startedVsBench": {"starter": _summary(started), "bench": _summary(bench),
                                          "unknown": _summary(unknown_starts)}, "teammates": comparisons},
            "coverage": {"requestedTeamGames": max_games, "teamGames": team["games"],
                         "opponentGames": opponent["games"], "selectedPlayerWindow": PLAYER_WINDOW,
                         "selectedPlayerAppearances": len(appearances), "selectedPlayerGamesChecked": len(scanned),
                         "selectedPlayerExplicitDnpGames": player_states["did_not_play"],
                         "selectedPlayerUnknownGames": player_states["unknown"],
                         "selectedPlayerUnknownStarts": len(unknown_starts),
                         "archiveComplete": archive_complete, "archiveCurrentThroughTarget": archive_current,
                         "excludedGames": exclusions}, "sources": sources, "warnings": warnings}


@lru_cache(maxsize=2)
def _read_archive(path, mtime_ns, size):
    return json.loads(Path(path).read_text())


def rotation_context(target, root=ROOT, roster_ids=None):
    """Read only the local archive; this wrapper performs no network calls."""
    path = Path(root) / "data/history/team_context.json"
    try:
        stat = path.stat()
        dataset = _read_archive(str(path.resolve()), stat.st_mtime_ns, stat.st_size)
        return build_rotation_context(dataset, target, roster_ids)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        result = build_rotation_context({"records": [], "status": "unavailable"}, target, roster_ids)
        result["warnings"].insert(0, f"Local rotation archive unavailable ({type(exc).__name__}); no values were invented.")
        return result
