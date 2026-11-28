"""Read-only, no-key NBA adapters for ESPN's public (undocumented) JSON feeds.

These feeds have no contractual latency or availability guarantee. A retrieval
timestamp is not an assertion that the underlying reporting is current.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date as Date, datetime, timezone
from zoneinfo import ZoneInfo
import math
import re
import unicodedata
from nba.data_quality import appearance_exclusion, CUP_FINALS

BASE = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba"
WEB = "https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba"
EASTERN = ZoneInfo("America/New_York")
def injury_report_url():
    """NBA uses a season-specific official injury-report landing page."""
    today = datetime.now(EASTERN)
    start_year = today.year if today.month >= 9 else today.year - 1
    return f"https://official.nba.com/nba-injury-report-{start_year}-{str(start_year + 1)[-2:]}-season/"


def number(value):
    if isinstance(value, dict):
        value = value.get("value", value.get("displayValue"))
    try:
        result = float(str(value).replace(",", ""))
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def minutes(value):
    if isinstance(value, str) and ":" in value:
        parts = value.split(":")
        if len(parts) == 2 and all(number(p) is not None for p in parts):
            return number(parts[0]) + number(parts[1]) / 60
        return None
    return number(value)


def made_attempted(value):
    match = re.fullmatch(r"\s*(\d+)\s*[-–]\s*(\d+)\s*", str(value))
    if not match:
        return None, None
    made, attempted = map(int, match.groups())
    return (made, attempted) if made <= attempted else (None, None)


def instant(value):
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return result if result.tzinfo else result.replace(tzinfo=EASTERN)
    except (TypeError, ValueError):
        return None


def local_day(value):
    dt = instant(value)
    return dt.astimezone(EASTERN).date() if dt else None


def season_for(day):
    d = Date.fromisoformat(str(day)[:10])
    return d.year + (d.month >= 9)


def source_meta(envelope):
    data = envelope.get("data") or {}
    result = {k: envelope.get(k) for k in ("source", "url", "fetchedAt", "stale")}
    result["stale"] = bool(envelope.get("stale"))
    result["publishedAt"] = data.get("timestamp") if isinstance(data, dict) else None
    if envelope.get("error"):
        result["error"] = envelope["error"]
    return result


def warnings_for(envelopes):
    out = []
    for env in envelopes:
        if env.get("error"):
            out.append(f"{env.get('source', 'Data source')}: {env['error']}")
        if env.get("stale"):
            out.append(f"Cached data is stale: {env.get('source', 'data source')}.")
    return list(dict.fromkeys(out))


def parse_games(data):
    result = []
    for event in data.get("events", []):
        competition = (event.get("competitions") or [{}])[0]
        sides = {}
        state = (event.get("status") or competition.get("status") or {}).get("type", {})
        for competitor in competition.get("competitors", []):
            team = competitor.get("team", {})
            sides[competitor.get("homeAway")] = {
                "id": str(team.get("id", competitor.get("id", ""))),
                "name": team.get("displayName", team.get("name", "Unknown team")),
                "abbreviation": team.get("abbreviation", ""),
                "score": number(competitor.get("score")) if state.get("state") != "pre" else None,
                "logo": team.get("logo"),
            }
        if "home" not in sides or "away" not in sides:
            continue
        result.append({
            "id": str(event.get("id", "")), "date": event.get("date"),
            "status": state.get("detail", state.get("description", "Unknown")),
            "state": state.get("state", "unknown"), "home": sides["home"], "away": sides["away"],
            "venue": competition.get("venue", {}).get("fullName"),
            "season": event.get("season", {}).get("year"),
            "seasonType": event.get("season", {}).get("type"),
        })
    return sorted(result, key=lambda g: g.get("date") or "")


def parse_roster(data):
    athletes = data.get("athletes", [])
    # Some ESPN sports wrap athletes in position groups.
    if athletes and "items" in athletes[0]:
        athletes = [a for group in athletes for a in group.get("items", [])]
    return [{"id": str(a.get("id", "")), "name": a.get("displayName", a.get("fullName", "Unknown")),
             "position": a.get("position", {}).get("abbreviation", ""), "jersey": a.get("jersey"),
             "headshot": a.get("headshot", {}).get("href")}
            for a in athletes if a.get("id")]


def parse_player_logs(data):
    labels = data.get("labels", [])
    events = data.get("events", {})
    results, seen = [], set()
    for season_type in data.get("seasonTypes", []):
        type_name = season_type.get("displayName", "")
        if "preseason" in type_name.lower() or "all-star" in type_name.lower():
            continue
        for category in season_type.get("categories", []):
            for row in category.get("events", []):
                event_id = str(row.get("eventId", ""))
                event = events.get(event_id, {})
                stats = dict(zip(labels, row.get("stats", [])))
                mins = minutes(stats.get("MIN"))
                made, attempted = made_attempted(stats.get("3PT"))
                # ESPN gamelog uses W/L and a final score for completed games;
                # never include a scheduled/live game or DNP as a zero outcome.
                if (event_id in seen or not event.get("gameDate") or
                        event.get("gameResult") not in ("W", "L") or
                        mins is None or mins <= 0 or made is None):
                    continue
                seen.add(event_id)
                opp = event.get("opponent", {})
                parsed = {
                    "id": event_id, "date": event["gameDate"],
                    "opponent": opp.get("abbreviation", opp.get("displayName", "Unknown")),
                    "opponentId": str(opp.get("id", "")),
                    "teamId": str(event.get("team", {}).get("id", "")),
                    "home": event.get("atVs") == "vs", "minutes": round(mins, 2),
                    "fg3m": made, "fg3a": attempted, "points": number(stats.get("PTS")),
                    "rebounds": number(stats.get("REB")), "assists": number(stats.get("AST")),
                    "started": None, "seasonType": type_name, "result": event.get("gameResult"),
                }
                if appearance_exclusion(parsed) is None:
                    results.append(parsed)
    return sorted(results, key=lambda g: g["date"], reverse=True)


def completed_before(schedule, target_day):
    result = []
    for event in schedule.get("events", []):
        competition = (event.get("competitions") or [{}])[0]
        status = (competition.get("status") or event.get("status") or {}).get("type", {})
        d = local_day(event.get("date"))
        if status.get("completed") and d and d < target_day:
            result.append(event)
    return sorted(result, key=lambda e: e.get("date", ""), reverse=True)


def rest_context(schedule, target_day):
    history = completed_before(schedule, target_day)
    if not history:
        return {"days": None, "backToBack": None, "previousGame": None, "gamesInLast4Days": None}
    elapsed = (target_day - local_day(history[0]["date"])).days
    return {"days": max(0, elapsed - 1), "backToBack": elapsed == 1,
            "previousGame": history[0]["date"],
            "gamesInLast4Days": 1 + sum(0 < (target_day - local_day(e["date"])).days < 4 for e in history)}


def validated_rest_context(schedule, target_day, game_id):
    """Withhold rest when regular-season history cannot establish the schedule."""
    result = rest_context(schedule, target_day)
    events = schedule.get("events", [])
    selected = next((event for event in events if str(event.get("id")) == str(game_id)), None)
    type_value = (selected or {}).get("seasonType", {}).get("type")
    reason = None
    if selected is None or (type_value is not None and str(type_value) != "2"):
        reason = "Rest is unavailable because the selected event is not in the retrieved regular-season schedule; playoff and other game types need their own schedule history."
    elif target_day > datetime.now(EASTERN).date():
        previous_day = local_day(result["previousGame"]) if result["previousGame"] else None
        for event in events:
            day = local_day(event.get("date"))
            competition = (event.get("competitions") or [{}])[0]
            status = (competition.get("status") or event.get("status") or {}).get("type", {})
            name = str(status.get("name", "")).upper()
            canceled = "CANCEL" in name or "POSTPONE" in name
            if day and day < target_day and (previous_day is None or day >= previous_day) and not status.get("completed") and not canceled:
                reason = "Rest is unavailable for this future matchup because intervening scheduled games have not finished. Refresh closer to tipoff."
                break
    if reason:
        result.update(days=None, backToBack=None, gamesInLast4Days=None)
    return result, reason


def athlete_id(athlete):
    if athlete.get("id"):
        return str(athlete["id"])
    # The injury feed often omits id/uid while retaining the ESPN player URL.
    for link in athlete.get("links", []):
        match = re.search(r"/id/(\d+)(?:/|$)", str(link.get("href", "")))
        if match:
            return match.group(1)
    return ""


def normalized_name(name):
    return " ".join("".join(c for c in unicodedata.normalize("NFKD", str(name)).casefold()
                            if not unicodedata.combining(c)).split())


def parse_injuries(data, team_ids):
    wanted, result = {str(t) for t in team_ids}, []
    for group in data.get("injuries", []):
        team = group.get("team", {})
        team_id = str(group.get("id", team.get("id", "")))
        if team_id not in wanted:
            continue
        for item in group.get("injuries", []):
            athlete = item.get("athlete", {})
            # Concise factual update; the UI links to the underlying report.
            detail = item.get("shortComment") or item.get("details", {}).get("type") or "No further detail reported"
            result.append({"player": athlete.get("displayName", "Unknown player"),
                           "playerId": athlete_id(athlete),
                           "team": group.get("displayName", team.get("displayName", "")), "teamId": team_id,
                           "status": item.get("status", "Unknown"), "detail": detail,
                           "updatedAt": item.get("date"),
                           "url": next((link["href"] for link in athlete.get("links", [])
                                        if "playercard" in link.get("rel", [])), "https://www.espn.com/nba/injuries")})
    return result


def parse_allowed(summary, defending_team_id):
    competition = (summary.get("header", {}).get("competitions") or [{}])[0]
    if not competition.get("status", {}).get("type", {}).get("completed"):
        return None
    teams = summary.get("boxscore", {}).get("teams", [])
    if not any(str(t.get("team", {}).get("id")) == str(defending_team_id) for t in teams):
        return None
    attacking = next((t for t in teams if str(t.get("team", {}).get("id")) != str(defending_team_id)), None)
    if not attacking:
        return None
    stats = {s.get("name"): s.get("displayValue") for s in attacking.get("statistics", [])}
    made, attempted = made_attempted(stats.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted"))
    if made is None:
        return None
    team_id = str(attacking.get("team", {}).get("id"))
    if appearance_exclusion({'id': competition.get('id'), 'teamId': str(defending_team_id), 'opponentId': team_id}):
        return None
    competitor = next((c for c in competition.get("competitors", []) if str(c.get("id")) == team_id), {})
    return {"fg3m": made, "fg3a": attempted, "points": number(competitor.get("score")),
            "date": competition.get("date"), "id": str(competition.get("id", ""))}


def parse_team_game(summary, team_id):
    """Normalize a completed team's box score without inventing absent stats."""
    competition = (summary.get("header", {}).get("competitions") or [{}])[0]
    if not competition.get("status", {}).get("type", {}).get("completed"):
        return None
    competitors = competition.get("competitors", [])
    own = next((c for c in competitors if str(c.get("id")) == str(team_id)), None)
    other = next((c for c in competitors if str(c.get("id")) != str(team_id)), None)
    if not own or not other:
        return None
    if appearance_exclusion({'id': competition.get('id'), 'teamId': str(team_id), 'opponentId': str(other.get('id'))}):
        return None
    scored, allowed = number(own.get("score")), number(other.get("score"))
    if scored is None or allowed is None or scored == allowed:
        return None
    box = next((t for t in summary.get("boxscore", {}).get("teams", [])
                if str(t.get("team", {}).get("id")) == str(team_id)), {})
    stats = {s.get("name"): s.get("displayValue") for s in box.get("statistics", [])}
    made, attempted = made_attempted(stats.get("threePointFieldGoalsMade-threePointFieldGoalsAttempted"))
    opponent = other.get("team", {})
    return {"id": str(competition.get("id", "")), "date": competition.get("date"),
            "opponent": opponent.get("abbreviation", opponent.get("displayName", "Unknown")),
            "opponentId": str(other.get("id", "")), "home": own.get("homeAway") == "home",
            "pointsFor": scored, "pointsAgainst": allowed, "margin": scored - allowed,
            "totalPoints": scored + allowed, "won": scored > allowed,
            "fg3m": made, "fg3a": attempted}


def aggregate_team_games(team_name, games, rest, target_day):
    n = len(games)
    shooting = [g for g in games if g.get("fg3m") is not None and g.get("fg3a") is not None]
    made = sum(g["fg3m"] for g in shooting)
    attempted = sum(g["fg3a"] for g in shooting)
    avg = lambda key: round(sum(g[key] for g in games) / n, 2) if n else None
    return {"name": team_name, "sampleSize": n,
            "wins": sum(g["won"] for g in games) if n else None,
            "losses": sum(not g["won"] for g in games) if n else None,
            "pointsFor": avg("pointsFor"), "pointsAgainst": avg("pointsAgainst"),
            "totalPoints": avg("totalPoints"), "margin": avg("margin"),
            "fg3m": round(made / len(shooting), 2) if shooting else None,
            "fg3a": round(attempted / len(shooting), 2) if shooting else None,
            "fg3Pct": round(100 * made / attempted, 2) if attempted else None,
            "shootingSampleSize": len(shooting), "games": games,
            "restDays": rest["days"], "backToBack": rest["backToBack"],
            "gamesIn4Days": rest["gamesInLast4Days"],
            "window": f"Last {n} available completed regular-season games before {target_day}"}


def parse_defenders(depth, injuries):
    injury_map = {i["playerId"]: i["status"] for i in injuries if i.get("playerId")}
    depth_team = str(depth.get("team", {}).get("id", ""))
    injury_names = {normalized_name(i["player"]): i["status"] for i in injuries
                    if depth_team and str(i.get("teamId")) == depth_team}
    result, seen = [], set()
    for chart in depth.get("depthchart", []):
        for position, group in chart.get("positions", {}).items():
            for index, athlete in enumerate(group.get("athletes", [])[:2]):
                player_id = str(athlete.get("id", ""))
                if not player_id or player_id in seen:
                    continue
                seen.add(player_id)
                result.append({"id": player_id, "name": athlete.get("displayName", "Unknown"),
                               "position": position.upper(), "status": injury_map.get(player_id,
                                   injury_names.get(normalized_name(athlete.get("displayName", "")), "No injury listed")),
                               "depth": index + 1, "assignmentConfirmed": False})
    return sorted(result, key=lambda candidate: candidate["depth"])


class ProviderService:
    def __init__(self, cache):
        self.cache = cache

    def _fetch(self, url, ttl=300, source="ESPN"):
        try:
            env = self.cache.get_json(url, ttl=ttl, source=source)
            if not isinstance(env.get("data"), dict):
                env = {**env, "data": {}, "error": env.get("error") or "Unexpected response shape"}
            return env
        except Exception as exc:
            return {"data": {}, "fetchedAt": None, "source": source, "url": url, "stale": False,
                    "error": f"Feed unavailable ({type(exc).__name__})"}

    def games(self, date):
        Date.fromisoformat(date)
        env = self._fetch(f"{BASE}/scoreboard?dates={date.replace('-', '')}&limit=100", 30, "ESPN scoreboard")
        warnings = warnings_for([env])
        games = parse_games(env["data"])
        if not games and not env.get("error"):
            warnings.append("No NBA games returned for this date. The schedule may be empty or not yet published.")
        return {"games": games, "sources": [source_meta(env)], "warnings": warnings}

    def roster(self, team_id):
        env = self._fetch(f"{BASE}/teams/{team_id}/roster", 900, "ESPN current roster")
        return {"players": parse_roster(env["data"]), "sources": [source_meta(env)], "warnings": warnings_for([env])}

    def player_logs(self, player_id, season):
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self._fetch, f"{WEB}/athletes/{player_id}/gamelog?season={season}", 300, "ESPN player game log"),
                       pool.submit(self._fetch, f"{WEB}/athletes/{player_id}", 900, "ESPN player profile")]
            log, profile = [f.result() for f in futures]
        athlete = profile["data"].get("athlete", {})
        team = athlete.get("team", {})
        warnings = warnings_for([log, profile])
        games = parse_player_logs(log["data"])
        reported_season = next((f.get("value") for f in log["data"].get("filters", [])
                                if f.get("name") == "season"), None)
        if reported_season is not None and str(reported_season) != str(season):
            games = []
            warnings.append("The provider returned a different season than requested; its game logs were excluded.")
        if not games:
            warnings.append("No completed non-preseason appearances with minutes and three-point stats were returned for this season.")
        return {"player": {"id": str(player_id), "name": athlete.get("displayName", f"Player {player_id}"),
                           "teamId": str(team.get("id", "")), "teamName": team.get("displayName"),
                           "position": athlete.get("position", {}).get("abbreviation"),
                           "headshot": athlete.get("headshot", {}).get("href")},
                "games": games, "sources": [source_meta(log), source_meta(profile)], "warnings": warnings}

    def matchup(self, game_id, date):
        target_day = Date.fromisoformat(str(date)[:10])
        season = season_for(date)
        slate = self.games(str(target_day))
        game = next((g for g in slate["games"] if str(g["id"]) == str(game_id)), None)
        if not game:
            raise ValueError("Game not found on the selected date. Refresh the schedule.")
        sides = ["home", "away"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            schedules = list(pool.map(lambda side: self._fetch(
                f"{BASE}/teams/{game[side]['id']}/schedule?season={season}&seasontype=2",
                300, "ESPN team schedule"), sides))
        histories = [[e for e in completed_before(env["data"], target_day) if str(e.get('id')) not in CUP_FINALS][:10] for env in schedules]
        # Shared games are fetched once and reused for both team's perspectives.
        event_ids = list(dict.fromkeys(str(e["id"]) for history in histories for e in history))
        with ThreadPoolExecutor(max_workers=4) as pool:
            boxes = list(pool.map(lambda event_id: self._fetch(
                f"{BASE}/summary?event={event_id}", 21600, "ESPN completed box score"), event_ids))
        by_id = dict(zip(event_ids, boxes))
        warnings = slate.get("warnings", []) + warnings_for(schedules + boxes)
        result = {"game": game}
        for side, schedule, history in zip(sides, schedules, histories):
            team_id = game[side]["id"]
            rows = [parse_team_game(by_id[str(e["id"])]["data"], team_id) for e in history]
            rows = [row for row in rows if row]
            rest, rest_warning = validated_rest_context(schedule["data"], target_day, game_id)
            result[side] = aggregate_team_games(game[side]["name"], rows, rest, target_day)
            if rest_warning:
                warnings.append(f"{game[side]['name']}: {rest_warning}")
            if len(rows) < len(history):
                warnings.append(f"{game[side]['name']}: scoring history covers {len(rows)} of the latest {len(history)} completed games; some box scores are missing.")
            if result[side]["shootingSampleSize"] < len(rows):
                warnings.append(f"{game[side]['name']}: three-point averages use {result[side]['shootingSampleSize']} games with complete shooting data.")
            if not rows:
                warnings.append(f"{game[side]['name']}: no completed regular-season box scores were available before the selected date.")
        if target_day > datetime.now(EASTERN).date():
            warnings.append("Future matchup: rest and recent form use completed games only. Intervening scheduled games are not included, so the displayed rest may differ at tipoff.")
        warnings.append("Team samples contain completed regular-season games only. Rest is full off-days between Eastern game dates; no pace estimate or injury adjustment is applied.")
        result.update(sources=slate.get("sources", []) + [source_meta(e) for e in schedules + boxes],
                      warnings=list(dict.fromkeys(warnings)))
        return result

    def context(self, game_id, team_id, opponent_id, date):
        target_day = Date.fromisoformat(str(date)[:10])
        season = season_for(date)
        specs = [
            (f"{BASE}/teams/{team_id}/schedule?season={season}&seasontype=2", 300, "ESPN team schedule"),
            (f"{BASE}/teams/{opponent_id}/schedule?season={season}&seasontype=2", 300, "ESPN opponent schedule"),
            (f"{BASE}/injuries", 60, "ESPN injury updates"),
            (f"{BASE}/teams/{opponent_id}/depthcharts", 300, "ESPN opponent depth chart"),
            (f"{BASE}/news?limit=30", 180, "ESPN NBA headlines"),
        ]
        with ThreadPoolExecutor(max_workers=5) as pool:
            envelopes = list(pool.map(lambda spec: self._fetch(*spec), specs))
        team_env, opp_env, injury_env, depth_env, news_env = envelopes
        team_rest, team_rest_warning = validated_rest_context(team_env["data"], target_day, game_id)
        opp_rest, opp_rest_warning = validated_rest_context(opp_env["data"], target_day, game_id)
        injuries = parse_injuries(injury_env["data"], [team_id, opponent_id])
        history = [e for e in completed_before(opp_env["data"], target_day) if str(e.get('id')) not in CUP_FINALS][:10]
        with ThreadPoolExecutor(max_workers=4) as pool:
            boxes = list(pool.map(lambda event: self._fetch(f"{BASE}/summary?event={event['id']}", 21600, "ESPN completed box score"), history))
        allowed = [row for row in (parse_allowed(env["data"], opponent_id) for env in boxes) if row]
        n = len(allowed)
        made = sum(g["fg3m"] for g in allowed)
        attempted = sum(g["fg3a"] for g in allowed)
        point_values = [g["points"] for g in allowed if g["points"] is not None]
        team_set = {str(team_id), str(opponent_id)}
        news = []
        for article in news_env["data"].get("articles", []):
            tags = {str(c.get("teamId", c.get("team", {}).get("id", "")))
                    for c in article.get("categories", []) if c.get("type") == "team"}
            if tags & team_set:
                news.append({"title": article.get("headline", "NBA update"),
                             "url": article.get("links", {}).get("web", {}).get("href"),
                             "publishedAt": article.get("published"), "scope": "Team-related headline"})
        warnings = warnings_for(envelopes + boxes)
        warnings.extend(w for w in [team_rest_warning, opp_rest_warning] if w)
        if n < len(history):
            warnings.append(f"Opponent shooting sample covers {n} of the last {len(history)} completed games; some box scores are missing.")
        if not n:
            warnings.append("Opponent three-point allowance is unavailable; no complete recent box scores were returned.")
        if target_day != datetime.now(EASTERN).date():
            warnings.append("Injuries, depth chart and news are current reports, not historical snapshots for the selected date.")
        if target_day > datetime.now(EASTERN).date():
            warnings.append("Future matchup: rest uses completed games only and may omit intervening scheduled games; it is not a reliable projected rest schedule.")
        warnings.append("Defender names come from the opponent depth chart; assignments, switches and starting lineups are not confirmed.")
        return {"injuries": injuries, "news": news[:8],
                "rest": {"teamDays": team_rest["days"], "opponentDays": opp_rest["days"],
                         "teamBackToBack": team_rest["backToBack"], "opponentBackToBack": opp_rest["backToBack"],
                         "teamPreviousGame": team_rest["previousGame"], "opponentPreviousGame": opp_rest["previousGame"],
                         "teamGamesIn4Days": team_rest["gamesInLast4Days"], "opponentGamesIn4Days": opp_rest["gamesInLast4Days"],
                         "definition": "Full off-days between game dates in America/New_York; current regular-season schedule only."},
                "opponent": {"name": opp_env["data"].get("team", {}).get("displayName"),
                             "sampleSize": n, "fg3mAllowed": round(made / n, 2) if n else None,
                             "fg3aAllowed": round(attempted / n, 2) if n else None,
                             "fg3PctAllowed": round(100 * made / attempted, 2) if attempted else None,
                             "pointsAllowed": round(sum(point_values) / len(point_values), 2) if point_values else None,
                             "window": f"Last {n} available completed regular-season games before {target_day}",
                             "games": allowed},
                "defenders": [{**candidate, "status": "Injury status unavailable"}
                              if injury_env.get("error") and not injury_env["data"] else candidate
                              for candidate in parse_defenders(depth_env["data"], injuries)],
                "lineupNote": "Depth-chart candidates only, not confirmed assignments. Cross-matches and switching are not modeled.",
                "sources": [source_meta(env) for env in envelopes + boxes],
                "officialInjuryReportUrl": injury_report_url(), "warnings": list(dict.fromkeys(warnings))}

    def sources(self):
        return [
            {"name": "ESPN public JSON", "url": "https://www.espn.com/nba/", "status": "connected",
             "coverage": "Schedule, scores, player logs, team rosters, injury updates, headlines, depth charts and completed box scores",
             "latency": "Polling: scoreboard 30s; injuries 60s; game logs/context 5m. Upstream delay unknown.",
             "limitations": "Undocumented public endpoints; no delivery guarantee. Check terms before redistribution."},
            {"name": "Official NBA injury reports", "url": injury_report_url(), "status": "reference",
             "coverage": "Official published injury-report PDFs", "latency": "Publication schedule set by NBA",
             "limitations": "Reference link only; official PDFs are not yet parsed or reconciled automatically."},
        ]
