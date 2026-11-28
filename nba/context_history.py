"""Historical NBA team/rotation context, with strictly prior-day feature joins.

python3 -m nba.context_history --seasons 2025 2026 2027

Output is published after each season and every 100 new games. The append-only
records journal and raw SQLite cache make interrupted downloads resumable.
Estimated possessions are FGA - OREB + total TOV + 0.44 * FTA. Game possessions
average the two team estimates; pace48 adjusts that estimate for overtime.
These are box-score estimates, not possession-level tracking measurements.
"""

import argparse
from bisect import bisect_left
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
import json
import math
from pathlib import Path
import statistics

from nba.history import HistoryCollector, CollectionError, atomic_json
from nba.providers import BASE, EASTERN, athlete_id, local_day, made_attempted, minutes, number, source_meta
from nba.storage import Store, utcnow

SCHEMA_VERSION = 2
HISTORY_TTL = 7 * 24 * 3600
CURRENT_TTL = 6 * 3600
LIMITATIONS = [
    "Historical box scores were retrieved retrospectively and can include later corrections; retrieval times are not original pregame publication times.",
    "Possessions and pace are box-score estimates: mean of each team's FGA - OREB + total TOV + 0.44*FTA; pace48 adjusts for known overtime duration.",
    "Features exclude the entire target Eastern calendar date and reset by season. Actual target totals, starters, minutes and lineups are never features.",
    "Historical starting status describes prior games only. No historical injury status, unavailable teammate inference or confirmed target-game rotation is imputed.",
    "Rest and prior player workload include completed regular-season games plus explicitly flagged NBA Cup finals; Cup finals are excluded from team/league regular-season statistical averages. Future scheduled rest is not established.",
    "Blowout features describe prior final margins of at least 20 points. They do not identify garbage-time minutes or predict a target-game blowout directly.",
    "Games with team/player three-point-total disagreements are omitted from shooting, possession-rate and pace feature averages; dates, scores and prior roles remain available. Raw figures and per-window exclusion counts are retained.",
]


def estimated_possessions(team):
    fields = [number(team.get(k)) for k in ("fga", "oreb", "turnovers", "fta")]
    if any(value is None or value < 0 for value in fields):
        return None
    fga, oreb, turnovers, fta = fields
    result = fga - oreb + turnovers + .44 * fta
    return round(result, 4) if result > 0 else None


def shooting_quality_issues(record):
    """Keep source disagreement visible; never guess which figure is correct."""
    issues = []
    for side in ("home", "away"):
        team = record[side]
        players = [p for p in record.get("players", [])
                   if str(p.get("teamId")) == str(team["id"]) and p.get("didNotPlay") is not True]
        if len(players) < 5:
            continue
        for key in ("fg3m", "fg3a"):
            if team.get(key) is None or any(p.get(key) is None for p in players):
                continue
            total = sum(p[key] for p in players)
            if total != team[key]:
                issues.append({"kind": "team_player_shooting_disagreement", "teamId": str(team["id"]),
                               "stat": key, "teamValue": team[key], "playerSum": total})
    return issues


def normalize_summary(data, expected_id=None, expected_season=None, counts_toward_regular_season=True):
    header = data.get("header", {})
    competition = (header.get("competitions") or [{}])[0]
    status = competition.get("status", {}).get("type", {})
    if not status.get("completed"):
        raise CollectionError("Game is not completed.")
    game_id = str(competition.get("id", header.get("id", "")))
    if not game_id or (expected_id is not None and game_id != str(expected_id)):
        raise CollectionError("Summary game identity mismatch.")
    season = header.get("season", {})
    if str(season.get("type")) != "2":
        raise CollectionError("Summary is not regular-season basketball.")
    season_year = int(season.get("year", 0))
    if expected_season is not None and season_year != int(expected_season):
        raise CollectionError("Summary season identity mismatch.")
    stamp = competition.get("date")
    day = local_day(stamp)
    if day is None or not date(season_year - 1, 9, 1) <= day <= date(season_year, 8, 31):
        raise CollectionError("Summary date is outside its declared season.")
    boxes = {str(box.get("team", {}).get("id", "")): box for box in data.get("boxscore", {}).get("teams", [])}
    sides, periods = {}, []
    for competitor in competition.get("competitors", []):
        side = competitor.get("homeAway")
        if side not in {"home", "away"}:
            continue
        team_id = str(competitor.get("id", competitor.get("team", {}).get("id", "")))
        if not team_id.isdigit() or not 1 <= int(team_id) <= 30:
            raise CollectionError("Non-NBA-club team identity (for example an All-Star team) is not eligible.")
        if team_id not in boxes:
            raise CollectionError(f"Missing team box score for {team_id}.")
        stats = {s.get("name"): s.get("displayValue") for s in boxes[team_id].get("statistics", [])}
        fgm, fga = made_attempted(stats.get("fieldGoalsMade-fieldGoalsAttempted"))
        fg3m, fg3a = made_attempted(stats.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted"))
        ftm, fta = made_attempted(stats.get("freeThrowsMade-freeThrowsAttempted"))
        turnovers = number(stats.get("totalTurnovers"))
        turnover_source = "totalTurnovers"
        if turnovers is None:
            player_tov, team_tov = number(stats.get("turnovers")), number(stats.get("teamTurnovers"))
            turnovers = player_tov + team_tov if player_tov is not None and team_tov is not None else None
            turnover_source = "turnovers+teamTurnovers" if turnovers is not None else "unavailable"
        points = number(competitor.get("score"))
        if points is None:
            raise CollectionError("Completed team score is missing.")
        team = {"id": team_id, "name": competitor.get("team", {}).get("displayName"),
                "points": points, "fgm": fgm, "fga": fga, "fg3m": fg3m, "fg3a": fg3a,
                "ftm": ftm, "fta": fta, "oreb": number(stats.get("offensiveRebounds")),
                "rebounds": number(stats.get("totalRebounds")), "assists": number(stats.get("assists")),
                "turnovers": turnovers, "turnoverSource": turnover_source}
        team["estimatedPossessions"] = estimated_possessions(team)
        sides[side] = team
        lines = competitor.get("linescores", [])
        if len(lines) >= 4:
            periods.append(len(lines))
    if set(sides) != {"home", "away"} or sides["home"]["id"] == sides["away"]["id"]:
        raise CollectionError("Summary needs two distinct home and away teams.")
    overtime = max(periods) - 4 if periods else None
    possessions = [team["estimatedPossessions"] for team in sides.values()]
    game_possessions = sum(possessions) / 2 if all(p is not None for p in possessions) else None
    duration = 48 + 5 * overtime if overtime is not None else None
    players, seen = [], set()
    for box in data.get("boxscore", {}).get("players", []):
        team_id = str(box.get("team", {}).get("id", ""))
        if team_id not in {sides["home"]["id"], sides["away"]["id"]}:
            continue
        for group in box.get("statistics", []):
            labels = group.get("labels", [])
            for appearance in group.get("athletes", []):
                athlete = appearance.get("athlete", {})
                player_id = athlete_id(athlete)
                identity = (team_id, player_id)
                if not player_id or identity in seen:
                    continue
                seen.add(identity)
                stats = dict(zip(labels, appearance.get("stats", [])))
                fg3m, fg3a = made_attempted(stats.get("3PT"))
                started = appearance.get("starter") if isinstance(appearance.get("starter"), bool) else None
                dnp = appearance.get("didNotPlay") if isinstance(appearance.get("didNotPlay"), bool) else None
                players.append({"id": player_id, "teamId": team_id, "started": started,
                                "name": athlete.get("displayName"), "playerName": athlete.get("displayName"),
                                "teamName": next(team["name"] for team in sides.values() if team["id"] == team_id),
                                "minutes": minutes(stats.get("MIN")), "fg3m": fg3m, "fg3a": fg3a,
                                "points": number(stats.get("PTS")), "didNotPlay": dnp})
    record = {"id": game_id, "date": stamp, "day": day.isoformat(), "season": season_year,
            "countsTowardRegularSeason": bool(counts_toward_regular_season),
            **sides, "estimatedPossessions": round(game_possessions, 4) if game_possessions is not None else None,
            "pace48": round(game_possessions * 48 / duration, 4) if game_possessions is not None and duration else None,
            "overtimePeriods": overtime, "players": players}
    record["qualityIssues"] = shooting_quality_issues(record)
    return record


def _mean(values):
    values = [v for v in values if v is not None and math.isfinite(v)]
    return sum(values) / len(values) if values else None


def _ratio(numerators, denominators, scale=1):
    paired = [(n, d) for n, d in zip(numerators, denominators) if n is not None and d is not None and d > 0]
    return scale * sum(n for n, d in paired) / sum(d for n, d in paired) if paired else None


def _trusted_possessions(game):
    return None if game.get("qualityIssues") else game.get("estimatedPossessions")


def _trusted_pace(game):
    return None if game.get("qualityIssues") else game.get("pace48")


class ContextIndex:
    """Immutable game index; every query slices strictly before target ET date."""
    def __init__(self, records, as_of=None):
        self.as_of = as_of
        self.records = sorted(({**game, "qualityIssues": game.get("qualityIssues") or shooting_quality_issues(game)}
                               for game in records), key=lambda game: (game["day"], game["id"]))
        self.by_team, self.by_player, self.by_season = defaultdict(list), defaultdict(list), defaultdict(list)
        seen = set()
        for game in self.records:
            identity = (int(game["season"]), str(game["id"]))
            if identity in seen:
                raise ValueError(f"Duplicate context game {identity}")
            seen.add(identity)
            season = int(game["season"])
            if game.get("countsTowardRegularSeason", True):
                self.by_season[season].append(game)
            for side, other in (("home", "away"), ("away", "home")):
                self.by_team[(season, str(game[side]["id"]))].append((game, game[side], game[other]))
            for player in game.get("players", []):
                if player.get("didNotPlay") is True or player.get("minutes") is None or player["minutes"] <= 0:
                    continue
                own = game["home"] if str(player["teamId"]) == str(game["home"]["id"]) else game["away"]
                other = game["away"] if own is game["home"] else game["home"]
                self.by_player[(season, str(player["id"]))].append((game, player, own, other))
        self.team_days = {key: [item[0]["day"] for item in values] for key, values in self.by_team.items()}
        self.player_days = {key: [item[0]["day"] for item in values] for key, values in self.by_player.items()}
        self.season_days = {key: [game["day"] for game in values] for key, values in self.by_season.items()}

    def _team_before(self, season, team_id, day):
        key = season, str(team_id)
        rows = self.by_team.get(key, [])
        return rows[:bisect_left(self.team_days.get(key, []), day)]

    def prior_player_history(self, team_id, player_id, target_date, season):
        day = local_day(target_date)
        if day is None:
            raise ValueError("Target date is required.")
        key = int(season), str(player_id)
        rows = self.by_player.get(key, [])[:bisect_left(self.player_days.get(key, []), day.isoformat())]
        return [{**player, "gameId": game["id"], "date": game["date"], "day": game["day"],
                 "overtimePeriods": game.get("overtimePeriods"), "teamMargin": own["points"] - other["points"]}
                for game, player, own, other in rows if str(player["teamId"]) == str(team_id)]

    def prior_team_players(self, team_id, target_date, season):
        """Players in the last ten prior team boxes; not a confirmed target roster."""
        day = local_day(target_date)
        if day is None:
            raise ValueError("Target date is required.")
        history = self._team_before(int(season), team_id, day.isoformat())
        if not history:
            return []
        latest_by_player = {}
        for game, own, other in history[-10:]:
            for player in game.get("players", []):
                if str(player.get("teamId")) == str(team_id):
                    latest_by_player[str(player["id"])] = (game, player)
        players = []
        for latest, player in latest_by_player.values():
            prior = self.prior_player_history(team_id, player["id"], target_date, season)
            recent = prior[-10:]
            players.append({"id": player["id"], "name": player.get("name"), "playerName": player.get("name"),
                            "teamId": str(team_id), "teamName": player.get("teamName"), "priorGames": len(prior),
                            "recentMeanMinutes": _mean([p["minutes"] for p in recent]),
                            "recentMean3pa": _mean([p.get("fg3a") for p in recent]),
                            "lastAppearanceDate": prior[-1]["day"] if prior else None,
                            "rosterObservedAtGame": latest["id"], "rosterObservedDate": latest["day"],
                            "targetRosterConfirmed": False})
        return players

    def features_for(self, row):
        target_day = local_day(row.get("date"))
        if target_day is None:
            raise ValueError("Target date is required for a prior-only context join.")
        day = target_day.isoformat()
        season = int(row["season"])
        team_id, opponent_id = str(row.get("teamId", "")), str(row.get("opponentId", ""))
        if not team_id or not opponent_id or team_id == opponent_id:
            raise ValueError("Distinct target teamId and opponentId are required.")
        team = self._team_before(season, team_id, day)
        opponent = self._team_before(season, opponent_id, day)
        league = self.by_season.get(season, [])[:bisect_left(self.season_days.get(season, []), day)]
        feature_dates = [item[0]["day"] for item in team + opponent]
        result = {"asOfDate": day, "featureThroughDate": max(feature_dates) if feature_dates else None,
                  "contextAvailable": bool(team and opponent),
                  "teamPriorGames": sum(g.get("countsTowardRegularSeason", True) for g, own, other in team),
                  "opponentPriorGames": sum(g.get("countsTowardRegularSeason", True) for g, own, other in opponent),
                  "teamPriorWorkloadGames": len(team), "opponentPriorWorkloadGames": len(opponent),
                  "leaguePriorGames": len(league),
                  "targetHome": row.get("home") if isinstance(row.get("home"), bool) else None,
                  "futureScheduleNotModeled": bool(self.as_of and day > self.as_of)}
        for name, history in (("team", team), ("opponent", opponent)):
            regular_history = [item for item in history if item[0].get("countsTowardRegularSeason", True)]
            recent = regular_history[-10:]
            previous = history[-1][0] if history else None
            elapsed = (target_day - date.fromisoformat(previous["day"])).days if previous else None
            result.update({
                name + "DaysSinceGame": elapsed,
                name + "RestDays": max(0, elapsed - 1) if elapsed is not None else None,
                name + "BackToBack": elapsed == 1 if elapsed is not None else None,
                name + "GamesIn4Days": 1 + sum(0 < (target_day - date.fromisoformat(g["day"])).days < 4 for g, own, other in history) if history else None,
                name + "PriorGameOvertime": previous["overtimePeriods"] > 0 if previous and previous.get("overtimePeriods") is not None else None,
                name + "PriorGameOvertimePeriods": previous.get("overtimePeriods") if previous else None,
                name + "Last10Pace48": _mean([_trusted_pace(g) for g, own, other in recent]),
                name + "Last10Margin": _mean([own["points"] - other["points"] for g, own, other in recent]),
                name + "Last10AbsMargin": _mean([abs(own["points"] - other["points"]) for g, own, other in recent]),
                name + "Last10BlowoutRate": _mean([int(abs(own["points"] - other["points"]) >= 20) for g, own, other in recent]),
                name + "Last10NetRating": _ratio([own["points"] - other["points"] for g, own, other in recent], [_trusted_possessions(g) for g, own, other in recent], 100),
            })
            for window, selected in (("Last10", recent), ("Season", regular_history)):
                prefix = name + window
                result[prefix + "ThreeAttemptsAllowedPer100"] = _ratio(
                    [other.get("fg3a") for g, own, other in selected], [_trusted_possessions(g) for g, own, other in selected], 100)
                result[prefix + "ThreePctAllowed"] = _ratio(
                    [other.get("fg3m") if not g.get("qualityIssues") else None for g, own, other in selected],
                    [other.get("fg3a") if not g.get("qualityIssues") else None for g, own, other in selected])
                result[prefix + "PointsAllowedPer100"] = _ratio(
                    [other.get("points") for g, own, other in selected], [_trusted_possessions(g) for g, own, other in selected], 100)
                result[prefix + "PossessionSamples"] = sum(_trusted_possessions(g) is not None for g, own, other in selected)
                result[prefix + "ExcludedQualityGames"] = sum(bool(g.get("qualityIssues")) for g, own, other in selected)
        league_three_attempts, league_possessions = [], []
        for game in league:
            for side in ("home", "away"):
                league_three_attempts.append(game[side].get("fg3a"))
                league_possessions.append(_trusted_possessions(game))
        result["leagueSeasonThreeAttemptsPer100"] = _ratio(league_three_attempts, league_possessions, 100)
        result["leagueSeasonPace48"] = _mean([_trusted_pace(game) for game in league])
        key = season, str(row.get("playerId", ""))
        appearances = self.by_player.get(key, [])[:bisect_left(self.player_days.get(key, []), day)]
        provenance_days = feature_dates + ([league[-1]["day"]] if league else []) + ([appearances[-1][0]["day"]] if appearances else [])
        result["featureThroughDate"] = max(provenance_days) if provenance_days else None
        last5, last10 = appearances[-5:], appearances[-10:]
        starts5 = [int(p["started"]) for g, p, own, other in last5 if p.get("started") is not None]
        starts10 = [int(p["started"]) for g, p, own, other in last10 if p.get("started") is not None]
        last = appearances[-1] if appearances else None
        competitive = [(g, p) for g, p, own, other in last10 if abs(own["points"] - other["points"]) < 20][-5:]
        result.update({
            "playerPriorAppearances": len(appearances), "playerLast5StartRate": _mean(starts5),
            "playerLast10StartRate": _mean(starts10), "playerLast5StartSamples": len(starts5),
            "playerLast10StartSamples": len(starts10), "playerLastStart": last[1].get("started") if last else None,
            "playerLast5Minutes": _mean([p["minutes"] for g, p, own, other in last5]),
            "playerLast10Minutes": _mean([p["minutes"] for g, p, own, other in last10]),
            "playerLast5MinutesStd": statistics.pstdev([p["minutes"] for g, p, own, other in last5]) if len(last5) >= 2 else None,
            "playerLast5MinutesPer48": _mean([p["minutes"] * 48 / (48 + 5 * g["overtimePeriods"]) for g, p, own, other in last5 if g.get("overtimePeriods") is not None]),
            "playerLast5CompetitiveMinutes": _mean([p["minutes"] for g, p in competitive]),
            "playerCompetitiveMinuteSamples": len(competitive),
            "playerDaysSinceAppearance": (target_day - date.fromisoformat(last[0]["day"])).days if last else None,
            "playerPriorGameOvertime": last[0]["overtimePeriods"] > 0 if last and last[0].get("overtimePeriods") is not None else None,
            "playerPriorGameOvertimePeriods": last[0].get("overtimePeriods") if last else None,
            "playerPriorGameBlowout": abs(last[2]["points"] - last[3]["points"]) >= 20 if last else None,
        })
        return result


def build_context_index(dataset_or_records):
    if isinstance(dataset_or_records, dict):
        return ContextIndex(dataset_or_records.get("records", []), dataset_or_records.get("asOf"))
    return ContextIndex(dataset_or_records)


def features_for(row, index):
    return index.features_for(row)


class ContextCollector(HistoryCollector):
    def collect_context(self, seasons, output, as_of=None, refresh=False):
        output = Path(output)
        journal = output.with_suffix(".records.jsonl")
        checkpoint = output.with_suffix(".checkpoint.json")
        as_of = as_of or datetime.now(EASTERN).date().isoformat()
        Date = date.fromisoformat(as_of)
        records, sources, failures, warnings = {}, {}, [], []
        output.parent.mkdir(parents=True, exist_ok=True)
        if journal.exists() and not refresh:
            with journal.open() as stream:
                for line_number, line in enumerate(stream, 1):
                    try:
                        saved = json.loads(line)
                        record = saved["record"]
                        if saved.get("schemaVersion") == SCHEMA_VERSION and record["season"] in seasons and record["day"] < as_of:
                            record.setdefault("countsTowardRegularSeason", True)
                            record["qualityIssues"] = shooting_quality_issues(record)
                            records[record["id"]] = record
                            source = saved.get("source", {})
                            if source.get("url"):
                                sources[source["url"]] = source
                    except (ValueError, KeyError, TypeError):
                        warnings.append(f"Ignored invalid journal line {line_number}; its game will be reloaded if present in schedules.")
        if refresh:
            journal.write_text("")
        started = utcnow()
        schedules_loaded, expected_ids, seasons_complete = 0, set(), []

        def publish(status, phase):
            ordered = sorted(records.values(), key=lambda game: (game["day"], game["id"]))
            counts = {"games": len(ordered), "schedulesLoaded": schedules_loaded,
                      "regularSeasonGames": sum(game.get("countsTowardRegularSeason", True) for game in ordered),
                      "workloadOnlyGames": sum(not game.get("countsTowardRegularSeason", True) for game in ordered),
                      "scheduledCompletedGames": len(expected_ids), "failedRequests": len(failures),
                      "gamesBySeason": {str(season): sum(game["season"] == season for game in ordered) for season in seasons},
                      "playerRows": sum(len(game.get("players", [])) for game in ordered),
                      "gamesWithPossessions": sum(game.get("estimatedPossessions") is not None for game in ordered),
                      "gamesWithPace": sum(game.get("pace48") is not None for game in ordered),
                      "gamesWithShootingDisagreement": sum(bool(game.get("qualityIssues")) for game in ordered)}
            payload = {"schemaVersion": SCHEMA_VERSION, "createdAt": utcnow(), "startedAt": started,
                       "asOf": as_of, "status": status, "phase": phase, "seasons": seasons,
                       "completedSeasons": seasons_complete, "records": ordered,
                       "sources": sorted(sources.values(), key=lambda source: source.get("url", "")),
                       "failures": failures, "warnings": list(dict.fromkeys(warnings)),
                       "counts": counts, "limitations": LIMITATIONS}
            atomic_json(output, payload)
            atomic_json(checkpoint, {key: value for key, value in payload.items() if key not in {"records", "sources"}})
            return payload

        atomic_json(checkpoint, {"status": "running", "phase": "team_lookup", "startedAt": started,
                                 "resumedGames": len(records)})
        teams_env = self.fetch(f"{BASE}/teams?limit=100", HISTORY_TTL, "ESPN team directory")
        sources[teams_env["url"]] = source_meta(teams_env)
        team_ids = sorted({str(entry.get("team", {}).get("id"))
                           for sport in teams_env["data"].get("sports", [])
                           for league in sport.get("leagues", []) for entry in league.get("teams", [])}, key=int)
        if len(team_ids) != 30:
            raise CollectionError(f"Team directory returned {len(team_ids)} teams; expected 30.")
        current_season = Date.year + (Date.month >= 9)
        self.progress(f"Resumed {len(records):,} normalized games; collecting {len(seasons)} seasons, all 30 teams.", flush=True)
        for season in seasons:
            ttl = CURRENT_TTL if season >= current_season else HISTORY_TTL
            season_ids, cup_ids = set(), set()
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                futures = {pool.submit(self.fetch, f"{BASE}/teams/{team_id}/schedule?season={season}&seasontype=2",
                                       ttl, "ESPN historical team schedule"): team_id for team_id in team_ids}
                for future in as_completed(futures):
                    team_id = futures[future]
                    try:
                        envelope = future.result()
                        sources[envelope["url"]] = source_meta(envelope)
                        data = envelope["data"]
                        if str(data.get("requestedSeason", {}).get("year")) != str(season):
                            raise CollectionError("Requested schedule season not confirmed by provider.")
                        schedules_loaded += 1
                        for event in data.get("events", []):
                            day = local_day(event.get("date"))
                            competition = (event.get("competitions") or [{}])[0]
                            status = (competition.get("status") or event.get("status") or {}).get("type", {})
                            cup_final = any("cup championship" in str(note.get("headline", "")).casefold()
                                            for note in competition.get("notes", []))
                            if (day is not None and day < Date and status.get("completed") and
                                    str(event.get("season", {}).get("year")) == str(season) and
                                    str(event.get("seasonType", {}).get("type")) == "2"):
                                season_ids.add(str(event["id"]))
                                if cup_final:
                                    cup_ids.add(str(event["id"]))
                        if envelope.get("stale"):
                            warnings.append(f"Team {team_id}, season {season}: stale schedule snapshot.")
                    except Exception as exc:
                        failures.append({"kind": "schedule", "teamId": team_id, "season": season, "error": str(exc)})
            expected_ids.update(season_ids)
            todo = sorted(season_ids - set(records), key=int)
            self.progress(f"Season {season}: {len(season_ids):,} completed games in schedules; {len(todo):,} summaries to collect.", flush=True)
            publish("running", f"season_{season}_summaries")
            with ThreadPoolExecutor(max_workers=self.workers) as pool, journal.open("a", encoding="utf-8") as journal_stream:
                futures = {pool.submit(self.fetch, f"{BASE}/summary?event={game_id}", HISTORY_TTL,
                                       "ESPN historical team box score"): game_id for game_id in todo}
                for done, future in enumerate(as_completed(futures), 1):
                    game_id = futures[future]
                    try:
                        envelope = future.result()
                        source = source_meta(envelope)
                        sources[envelope["url"]] = source
                        record = normalize_summary(envelope["data"], game_id, season,
                                                   counts_toward_regular_season=game_id not in cup_ids)
                        if record["day"] >= as_of:
                            raise CollectionError("Game is outside requested collection cutoff.")
                        record["sourceFetchedAt"] = envelope.get("fetchedAt")
                        records[game_id] = record
                        journal_stream.write(json.dumps({"schemaVersion": SCHEMA_VERSION, "record": record, "source": source}, separators=(",", ":"), allow_nan=False) + "\n")
                        journal_stream.flush()
                        if envelope.get("stale"):
                            warnings.append(f"Game {game_id}: stale cached box-score snapshot.")
                    except Exception as exc:
                        failures.append({"kind": "summary", "gameId": game_id, "season": season, "error": str(exc)})
                    if done % 100 == 0 or done == len(todo):
                        self.progress(f"Season {season}: {done:,}/{len(todo):,} summaries processed; total normalized {len(records):,}; failures {len(failures)}.", flush=True)
                        publish("running", f"season_{season}_summaries")
            if not any(failure["season"] == season for failure in failures) and season_ids <= set(records):
                seasons_complete.append(season)
            publish("running", f"season_{season}_finished")
        result = publish("partial" if failures else "complete", "finished")
        self.progress(f"Saved {len(records):,} games to {output}; status {result['status']}.", flush=True)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seasons", type=int, nargs="+", default=[2025, 2026, 2027])
    parser.add_argument("--output", type=Path, default=Path("data/history/team_context.json"))
    parser.add_argument("--cache", type=Path, default=Path("data/history/cache.sqlite3"))
    parser.add_argument("--as-of", default=None, help="Only completed games strictly before this Eastern date")
    parser.add_argument("--refresh", action="store_true", help="Reparse all summaries instead of resuming the normalized journal")
    args = parser.parse_args(argv)
    as_of = args.as_of or datetime.now(EASTERN).date().isoformat()
    date.fromisoformat(as_of)
    seasons = sorted(set(args.seasons))
    if any(season < 2020 or season > int(as_of[:4]) + 1 for season in seasons):
        parser.error("Invalid requested season ending year.")
    result = ContextCollector(Store(args.cache)).collect_context(seasons, args.output, as_of, args.refresh)
    print(json.dumps(result["counts"], indent=2))
    return 0 if result["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
