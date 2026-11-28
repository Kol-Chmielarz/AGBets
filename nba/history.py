"""Collect reproducible NBA 3PM history without selecting today's surviving roster.

    python3 -m nba.history --players 90 --seasons 2025 2026 2027 \
        --output data/history/nba_3pm.json

ESPN season identifiers are the ending year. The cohort is selected only from
the first week of the 2024-25 regular season; all scored validation observations
must be on or after cohort.asOf. Historical endpoints are retrieved NOW, so
these are revised historical outcomes, not point-in-time pregame snapshots.
"""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import re
import threading
import time

from nba.providers import (
    BASE, WEB, EASTERN, athlete_id, instant, local_day, made_attempted,
    minutes, parse_player_logs, source_meta,
)
from nba.storage import Store, utcnow

COHORT_START = date(2024, 10, 22)
COHORT_END = date(2024, 10, 28)
COHORT_ASOF = "2024-10-29"
COMPLETE_SEASON_TTL = 7 * 24 * 3600
CURRENT_SEASON_TTL = 6 * 3600
FIDELITY_LIMITATIONS = [
    "Historical outcomes were retrieved from ESPN now and may include later statistical corrections; fetchedAt is not when the data first became known.",
    "No archived pregame injury reports, projected minutes, sportsbook lines, odds, or defensive assignments are present. Backtests cannot claim betting profitability from this dataset alone.",
    "The cohort is fixed from October 22–28, 2024 appearances. It excludes players who missed that week and later debutants; it is an opening-week high-volume-shooter cohort, not the entire NBA.",
    "Opening-week cohort-selection rows are retained only as warm-up history. Scored validation must start on or after 2024-10-29.",
    "Only completed regular-season appearances with positive recorded minutes and valid three-point counts are included. DNPs and missing games are not zero outcomes.",
]


class CollectionError(RuntimeError):
    pass


class EmptySeasonResponse(CollectionError):
    """An explicit but unconfirmed absence of season data, not an API outage."""


def atomic_json(path, payload):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        stream.write("\n")
    temporary.replace(target)


class RateLimiter:
    """Reserve request-start slots globally across workers, at most four/second."""
    def __init__(self, requests_per_second=4):
        self.interval = 1 / requests_per_second
        self.next_start = 0.0
        self.lock = threading.Lock()

    def wait(self):
        with self.lock:
            now = time.monotonic()
            scheduled = max(now, self.next_start)
            self.next_start = scheduled + self.interval
        time.sleep(max(0, scheduled - time.monotonic()))


def parse_opening_box(data, event_id, notes=None):
    """Read every actual appearance; incomplete selection data is fatal."""
    header = data.get("header", {})
    competition = (header.get("competitions") or [{}])[0]
    season = header.get("season", {})
    if not competition.get("status", {}).get("type", {}).get("completed"):
        raise CollectionError(f"Opening game {event_id} is not confirmed complete.")
    day = local_day(competition.get("date"))
    if day is None or not COHORT_START <= day <= COHORT_END:
        raise CollectionError(f"Opening game {event_id} has an unexpected game date.")
    if str(season.get("year")) != "2025" or str(season.get("type")) != "2":
        raise CollectionError(f"Opening game {event_id} is not the 2024-25 regular season.")
    players, seen = [], set()
    teams = data.get("boxscore", {}).get("players", [])
    if len(teams) != 2:
        raise CollectionError(f"Opening game {event_id} is missing a team's player box score.")
    for team in teams:
        team_players = 0
        for group in team.get("statistics", []):
            labels = group.get("labels", [])
            if "MIN" not in labels or "3PT" not in labels:
                raise CollectionError(f"Opening game {event_id} is missing minutes/three-point labels.")
            for appearance in group.get("athletes", []):
                athlete = appearance.get("athlete", {})
                stats = dict(zip(labels, appearance.get("stats", [])))
                mins = minutes(stats.get("MIN"))
                if appearance.get("didNotPlay") or mins == 0:
                    continue
                player_id = athlete_id(athlete)
                # ESPN sometimes inserts an all-zero inactive row with MIN='--'
                # but didNotPlay=False. It is not an observed appearance or a
                # zero outcome. Its zero attempts cannot affect the top cohort.
                other_stats = [str(value).strip() for key, value in stats.items() if key != "MIN"]
                if mins is None and other_stats and all(value in {"0", "0-0", "0.0", "+0", "-0"} for value in other_stats):
                    if notes is not None:
                        notes.append(f"Opening game {event_id}: excluded all-zero row for {athlete.get('displayName', player_id)} with unreported minutes; not counted as an appearance.")
                    continue
                if not player_id.isdigit() or mins is None or mins < 0:
                    raise CollectionError(f"Opening game {event_id} contains an unparseable appearance.")
                if player_id in seen:
                    continue
                made, attempted = made_attempted(stats.get("3PT"))
                if made is None:
                    raise CollectionError(f"Opening game {event_id}, player {player_id}, has missing three-point stats.")
                seen.add(player_id)
                team_players += 1
                players.append({"id": player_id, "name": athlete.get("displayName", f"Player {player_id}"),
                                "openingWeek3pa": attempted})
        if team_players < 5:
            raise CollectionError(f"Opening game {event_id} has fewer than five played athletes for a team.")
    return players


def select_cohort(box_players, limit):
    totals = {}
    for players in box_players:
        for player in players:
            player_id = str(player["id"])
            if player_id not in totals:
                totals[player_id] = dict(player)
            else:
                totals[player_id]["openingWeek3pa"] += player["openingWeek3pa"]
    selected = sorted(totals.values(), key=lambda p: (-p["openingWeek3pa"], int(p["id"])))[:limit]
    if len(selected) < limit:
        raise CollectionError(f"Only {len(selected)} opening-week participants are available; requested {limit}.")
    return selected, len(totals)


def regular_season_logs(data, season):
    """Require exact season identity and exclude play-in mislabeled as 'regular'."""
    reported = next((f.get("value") for f in data.get("filters", []) if f.get("name") == "season"), None)
    league_only = (reported is None and any(f.get("name") == "league" and f.get("value") == "nba"
                                           for f in data.get("filters", []))
                   and not data.get("events") and not data.get("seasonTypes")
                   and set(data).issubset({"filters", "labels", "names", "displayNames", "events", "seasonTypes", "glossary"}))
    if league_only:
        raise EmptySeasonResponse("ESPN returned an NBA league filter but no season identity or game rows. Empty or unconfirmed season coverage; not proof of a DNP or league absence.")
    if str(reported) != str(season):
        raise CollectionError(f"Requested season {season}, provider identified season {reported!r}; excluded response.")
    expected = f"{season - 1}-{str(season)[-2:]} Regular Season".casefold()
    groups = [group for group in data.get("seasonTypes", [])
              if str(group.get("displayName", "")).casefold().strip() == expected]
    if any(category.get("events") for group in groups for category in group.get("categories", [])):
        if not {"MIN", "3PT"}.issubset(data.get("labels", [])) or not isinstance(data.get("events"), dict):
            raise CollectionError("Player-season game rows are present but required labels or event metadata are missing.")
    filtered = {**data, "seasonTypes": groups}
    rows = parse_player_logs(filtered)
    lower, upper = date(season - 1, 9, 1), date(season, 8, 31)
    now = datetime.now(timezone.utc)
    for row in rows:
        day, stamp = local_day(row["date"]), instant(row["date"])
        if day is None or not lower <= day <= upper or stamp is None or stamp > now:
            raise CollectionError(f"Season {season} contains a game outside its historical date window.")
    return rows


class HistoryCollector:
    def __init__(self, store, workers=4, requests_per_second=4, progress=print):
        self.store = store
        self.workers = min(4, max(1, int(workers)))
        self.limiter = RateLimiter(min(4, requests_per_second))
        self.progress = progress

    def fetch(self, url, ttl, source):
        fresh_cache = False
        # Read-only check avoids spending network-rate slots reprocessing cached
        # historical payloads. The Store still owns expiry and the actual read.
        if hasattr(self.store, "connect"):
            with self.store.connect() as database:
                cached = database.execute("SELECT fetched_epoch FROM cache WHERE url=? ORDER BY fetched_epoch DESC LIMIT 1", (url,)).fetchone()
            fresh_cache = bool(cached and time.time() - cached["fetched_epoch"] < ttl - 2)
        if not fresh_cache:
            self.limiter.wait()
        envelope = self.store.get_json(url, ttl=ttl, source=source)
        if not isinstance(envelope.get("data"), dict):
            raise CollectionError(f"{source} returned an unexpected response shape.")
        return envelope

    def build_cohort(self, limit):
        dates = [COHORT_START + timedelta(days=n) for n in range((COHORT_END - COHORT_START).days + 1)]
        boards, sources, warnings = [], [], []
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(self.fetch, f"{BASE}/scoreboard?dates={day:%Y%m%d}&limit=100",
                                   COMPLETE_SEASON_TTL, "ESPN historical scoreboard"): day for day in dates}
            for future in as_completed(futures):
                day = futures[future]
                try:
                    envelope = future.result()
                except Exception as exc:
                    raise CollectionError(f"Cohort selection incomplete: scoreboard {day}: {exc}") from exc
                sources.append(source_meta(envelope))
                if envelope.get("stale"):
                    warnings.append(f"Opening-week scoreboard {day} uses a stale cached snapshot.")
                if "events" not in envelope["data"]:
                    raise CollectionError(f"Cohort selection incomplete: scoreboard {day} has no events field.")
                boards.extend(envelope["data"]["events"])
        event_ids, team_ids = set(), set()
        for event in boards:
            day = local_day(event.get("date"))
            if day is None or not COHORT_START <= day <= COHORT_END:
                continue
            competition = (event.get("competitions") or [{}])[0]
            status = (event.get("status") or competition.get("status") or {}).get("type", {})
            if not status.get("completed"):
                raise CollectionError(f"Cohort selection incomplete: historical game {event.get('id')} not complete.")
            season = event.get("season", {})
            if str(season.get("year")) != "2025" or str(season.get("type")) != "2":
                continue
            event_ids.add(str(event["id"]))
            team_ids.update(str(c.get("team", {}).get("id", c.get("id"))) for c in competition.get("competitors", []))
        if len(team_ids) != 30:
            raise CollectionError(f"Cohort selection covers only {len(team_ids)} teams; expected all 30 in opening week.")
        box_players = []
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(self.fetch, f"{BASE}/summary?event={event_id}", COMPLETE_SEASON_TTL,
                                   "ESPN historical opening-week box score"): event_id for event_id in sorted(event_ids)}
            for future in as_completed(futures):
                event_id = futures[future]
                try:
                    envelope = future.result()
                    box_players.append(parse_opening_box(envelope["data"], event_id, warnings))
                except Exception as exc:
                    raise CollectionError(f"Cohort selection incomplete: box score {event_id}: {exc}") from exc
                sources.append(source_meta(envelope))
                if envelope.get("stale"):
                    warnings.append(f"Opening-week box score {event_id} uses a stale cached snapshot.")
        players, participants = select_cohort(box_players, limit)
        cohort = {"definition": f"Top {limit} players by cumulative three-point attempts in completed NBA regular-season games on Oct 22–28, 2024 (America/New_York). Ties sort by numeric ESPN player ID.",
                  "asOf": COHORT_ASOF, "selectionStart": str(COHORT_START), "selectionEnd": str(COHORT_END),
                  "season": 2025, "players": players, "selectionGames": len(event_ids),
                  "selectionTeams": len(team_ids), "openingWeekParticipants": participants,
                  "complete": True, "usesCurrentRoster": False}
        return cohort, sources, warnings

    def collect(self, limit, seasons, output):
        output = Path(output)
        checkpoint = output.with_suffix(".checkpoint.json")
        started = utcnow()
        atomic_json(checkpoint, {"status": "selecting_cohort", "startedAt": started, "output": str(output)})
        self.progress("Selecting cohort from Oct 22–28, 2024 completed box scores…", flush=True)
        try:
            cohort, sources, warnings = self.build_cohort(limit)
        except Exception as exc:
            atomic_json(checkpoint, {"status": "failed_cohort_selection", "startedAt": started,
                                     "updatedAt": utcnow(), "error": str(exc), "output": str(output)})
            raise
        self.progress(f"Cohort frozen: {len(cohort['players'])} of {cohort['openingWeekParticipants']} opening-week participants; {cohort['selectionGames']} games, all 30 teams.", flush=True)
        jobs = [(player, season) for player in cohort["players"] for season in seasons]
        rows, completed, failed, empty = [], [], [], []
        current_year = datetime.now(EASTERN).year
        current_month = datetime.now(EASTERN).month
        current_season = current_year + (current_month >= 9)

        def fetch_player(job):
            player, season = job
            ttl = CURRENT_SEASON_TTL if season >= current_season else COMPLETE_SEASON_TTL
            envelope = self.fetch(f"{WEB}/athletes/{player['id']}/gamelog?season={season}", ttl,
                                  "ESPN historical player game log")
            try:
                parsed = regular_season_logs(envelope["data"], season)
            except EmptySeasonResponse as exc:
                return [], envelope, {"kind": "empty_or_unconfirmed_season", "reason": str(exc)}
            except Exception as exc:
                kind = "mismatched_season" if "provider identified season" in str(exc) else "schema_validation_error"
                return [], envelope, {"kind": kind, "error": str(exc)}
            normalized = [{**game, "playerId": player["id"], "playerName": player["name"], "season": season,
                           "gameId": game["id"], "gameDateET": str(local_day(game["date"])),
                           "cohortEligible": str(local_day(game["date"])) >= COHORT_ASOF,
                           "sourceFetchedAt": envelope.get("fetchedAt")}
                          for game in parsed]
            return normalized, envelope, None

        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            futures = {pool.submit(fetch_player, job): job for job in jobs}
            for number, future in enumerate(as_completed(futures), 1):
                player, season = futures[future]
                pair = {"playerId": player["id"], "playerName": player["name"], "season": season}
                try:
                    parsed, envelope, diagnostic = future.result()
                    sources.append(source_meta(envelope))
                    if diagnostic and diagnostic["kind"] != "empty_or_unconfirmed_season":
                        failed.append({**pair, **diagnostic})
                    else:
                        rows.extend(parsed)
                        completed.append({**pair, "rows": len(parsed)})
                        if not parsed:
                            empty.append({**pair, **(diagnostic or {"kind": "no_eligible_appearances",
                                "reason": "No completed regular-season appearances with valid minutes and three-point stats returned; absence from the league is not established."})})
                    if envelope.get("stale"):
                        warnings.append(f"{player['name']} season {season} uses a stale cached snapshot.")
                except Exception as exc:
                    failed.append({**pair, "kind": "transport_or_response_failure", "error": str(exc)})
                    sources.append({"source": "ESPN historical player game log",
                                    "url": f"{WEB}/athletes/{player['id']}/gamelog?season={season}",
                                    "fetchedAt": None, "stale": False, "error": str(exc)})
                if number % 25 == 0 or number == len(jobs):
                    self.progress(f"Historical player seasons: {number}/{len(jobs)}; rows {len(rows):,}; failures {len(failed)}; empty {len(empty)}.", flush=True)
                    atomic_json(checkpoint, {"status": "collecting", "startedAt": started, "updatedAt": utcnow(),
                                             "cohort": cohort, "seasons": seasons, "completed": completed,
                                             "failed": failed, "empty": empty, "rowsCollected": len(rows),
                                             "cache": str(self.store.path),
                                             "resume": "Rerun the same command; successful raw responses are persisted in the SQLite cache."})
        rows.sort(key=lambda row: (row["gameDateET"], row["date"], int(row["playerId"]), row["gameId"]))
        seen = set()
        for row in rows:
            identity = (row["playerId"], row["season"], row["gameId"])
            if identity in seen:
                raise CollectionError(f"Duplicate normalized player/game outcome: {identity}")
            seen.add(identity)
        if failed:
            warnings.append(f"{len(failed)} player-season requests failed validation or retrieval; see failedPlayerSeasons. Their missing games are not zero outcomes.")
        if empty:
            warnings.append(f"{len(empty)} player-season responses have empty or unconfirmed appearance coverage; see emptyPlayerSeasons. These are separate from retrieval/validation failures and are not proof of DNPs or absence from the league.")
        counts = {"cohortPlayers": len(cohort["players"]), "playersWithRows": len({r["playerId"] for r in rows}),
                  "rows": len(rows), "eligibleRows": sum(r["cohortEligible"] for r in rows),
                  "warmupRows": sum(not r["cohortEligible"] for r in rows), "uniqueGames": len({r["gameId"] for r in rows}),
                  "rowsBySeason": {str(season): sum(r["season"] == season for r in rows) for season in seasons},
                  "requestedPlayerSeasons": len(jobs), "successfulPlayerSeasons": len(completed),
                  "failedPlayerSeasons": len(failed), "emptyPlayerSeasons": len(empty),
                  "playerSeasonsWithRows": sum(item["rows"] > 0 for item in completed),
                  "failuresByKind": {kind: sum(item["kind"] == kind for item in failed)
                                     for kind in sorted({item["kind"] for item in failed})},
                  "emptyByKind": {kind: sum(item["kind"] == kind for item in empty)
                                  for kind in sorted({item["kind"] for item in empty})}}
        result = {"createdAt": utcnow(), "collectionStartedAt": started,
                  "status": "partial" if failed else "complete", "cohort": cohort,
                  "seasons": seasons, "rows": rows,
                  "sources": sorted(sources, key=lambda source: source.get("url", "")),
                  "warnings": list(dict.fromkeys(warnings)), "counts": counts,
                  "failedPlayerSeasons": sorted(failed, key=lambda item: (int(item["playerId"]), item["season"])),
                  "emptyPlayerSeasons": sorted(empty, key=lambda item: (int(item["playerId"]), item["season"])),
                  "sourceFidelity": {"historicalPregameSnapshots": False, "originalPublicationTimesKnown": False,
                                     "limitations": FIDELITY_LIMITATIONS},
                  "cache": str(self.store.path)}
        atomic_json(output, result)
        atomic_json(checkpoint, {"status": result["status"], "updatedAt": utcnow(), "output": str(output),
                                 "counts": counts, "failedPlayerSeasons": result["failedPlayerSeasons"]})
        self.progress(f"Saved {len(rows):,} historical appearances to {output}", flush=True)
        return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--players", type=int, default=90, help="Opening-week cohort size (default 90; max 500)")
    parser.add_argument("--seasons", type=int, nargs="+", default=[2025, 2026, 2027], help="ESPN ending years")
    parser.add_argument("--output", type=Path, default=Path("data/history/nba_3pm.json"))
    parser.add_argument("--cache", type=Path, default=Path("data/history/cache.sqlite3"))
    args = parser.parse_args(argv)
    if not 1 <= args.players <= 500:
        parser.error("--players must be between 1 and 500")
    if any(season < 2025 or season > datetime.now(EASTERN).year + 1 for season in args.seasons):
        parser.error("--seasons must be ending years from 2025 through the current NBA season")
    seasons = sorted(set(args.seasons))
    try:
        result = HistoryCollector(Store(args.cache)).collect(args.players, seasons, args.output)
    except (CollectionError, RuntimeError, OSError) as exc:
        parser.exit(2, f"NBA history collection failed: {exc}\n")
    print(json.dumps(result["counts"], indent=2))
    return 0 if result["status"] == "complete" else 1


if __name__ == "__main__":
    raise SystemExit(main())
