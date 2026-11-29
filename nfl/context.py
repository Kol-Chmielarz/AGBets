"""Observed opponent results and schedule context, computed without projections."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from statistics import mean
import math
import re
from zoneinfo import ZoneInfo

BASE = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"


def parse_date(value):
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt
    except (ValueError, TypeError):
        return None


def number(value):
    try:
        val = float(str(value).replace(",", ""))
        return val if math.isfinite(val) else None
    except (TypeError, ValueError):
        return None


def summarize_schedule(raw, team_id, before):
    cutoff = parse_date(before) or datetime.now(timezone.utc)
    games = []
    for event in (raw or {}).get("events", []):
        comps = event.get("competitions", [])
        if not comps:
            continue
        comp = comps[0]
        status = comp.get("status", event.get("status", {})).get("type", {})
        date = parse_date(event.get("date"))
        if not date or date >= cutoff or not status.get("completed"):
            continue
        competitors = comp.get("competitors", [])
        own = next((x for x in competitors if str(x.get("team", {}).get("id")) == str(team_id)), None)
        opp = next((x for x in competitors if str(x.get("team", {}).get("id")) != str(team_id)), None)
        if not own or not opp:
            continue
        def score(item):
            value = item.get("score")
            return number(value.get("value", value.get("displayValue"))) if isinstance(value, dict) else number(value)
        games.append({"event_id": event.get("id"), "date": event.get("date"),
                      "opponent": opp["team"].get("abbreviation"), "home_away": own.get("homeAway"),
                      "points_for": score(own), "points_allowed": score(opp),
                      "opponent_id": opp["team"].get("id")})
    games.sort(key=lambda r: parse_date(r["date"]), reverse=True)
    previous = parse_date(games[0]["date"]) if games else None
    gap = (cutoff.astimezone(ZoneInfo("America/New_York")).date() - previous.astimezone(ZoneInfo("America/New_York")).date()).days if previous else None
    return {"games": games, "previous_game": games[0] if games else None,
            "days_between_games": gap, "short_week": gap is not None and gap < 7,
            "extended_rest": gap is not None and gap >= 10,
            "notice": "Calendar days between kickoffs, using completed games before the selected game."}


def allowed_from_boxscore(raw, defending_team_id):
    boxscore = (raw or {}).get("boxscore", {})
    if not any(str(t.get("team", {}).get("id")) == str(defending_team_id) for t in boxscore.get("teams", [])):
        return {}
    opposition = next((t for t in boxscore.get("teams", []) if str(t.get("team", {}).get("id")) != str(defending_team_id)), None)
    if not opposition:
        return {}
    stats = {s.get("name"): s.get("displayValue") for s in opposition.get("statistics", [])}
    result = {}
    mapping = {"netPassingYards": "net_passing_yards", "rushingYards": "rushing_yards", "totalYards": "total_yards", "rushingAttempts": "rushing_attempts", "totalOffensivePlays": "offensive_plays"}
    for key, dest in mapping.items():
        value = number(stats.get(key))
        if value is not None:
            result[dest] = value
    ca = re.split(r"\s*[-/]\s*", str(stats.get("completionAttempts", "")))
    if len(ca) == 2:
        for key, value in zip(("completions", "passing_attempts"), ca):
            val = number(value)
            if val is not None:
                result[key] = val
    return result


def team_context(cache, team_id, season, before):
    if not re.fullmatch(r"[0-9]{1,12}", str(team_id)):
        raise ValueError("Invalid team ID")
    if before is not None and parse_date(before) is None:
        raise ValueError("Invalid kickoff timestamp")
    response = cache.fetch_json(f"{BASE}/teams/{team_id}/schedule?season={season}&seasontype=2", "ESPN team schedule", ttl=900)
    data = summarize_schedule(response["data"], team_id, before)
    rows = data["games"][:5]
    sources = [response["meta"]]

    def fetch(game):
        result = cache.fetch_json(f"{BASE}/summary?event={game['event_id']}", "ESPN game summary", ttl=3600)
        return {**game, "allowed": allowed_from_boxscore(result["data"], team_id)}, result["meta"]

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(fetch, rows))
    data["recent_defense"] = [r[0] for r in results]
    sources += [r[1] for r in results]
    metrics = set(k for r in data["recent_defense"] for k in r["allowed"])
    data["allowed_per_game"] = {key: {"mean": round(mean(vals), 2), "n": len(vals)}
                                for key in sorted(metrics)
                                if (vals := [r["allowed"][key] for r in data["recent_defense"] if key in r["allowed"]])}
    points = [r["points_allowed"] for r in rows if r["points_allowed"] is not None]
    if points:
        data["allowed_per_game"]["points"] = {"mean": round(mean(points), 2), "n": len(points)}
    data["team_id"] = str(team_id)
    data["sample_notice"] = "Last five completed regular-season games before kickoff. Observed totals, not opponent-adjusted; net passing yards includes sack yardage and differs from a QB passing-yards prop."
    return {"data": data, "meta": {"sources": sources, "stale": any(s.get("stale") for s in sources)}}
