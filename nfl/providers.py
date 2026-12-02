"""NFL source adapters. Public ESPN endpoints are unofficial and have no SLA.

All methods preserve the cache envelope {data, meta}. `fetched_at` describes our
retrieval, not when a reporter, bookmaker, or scorekeeper updated the content.
"""
from __future__ import annotations

import math
import os
import re
from urllib.parse import urlencode, urlsplit

from nfl.consensus import scan_events

SITE = "https://site.api.espn.com/apis/site/v2/sports/football/nfl"
COMMON = "https://site.web.api.espn.com/apis/common/v3/sports/football/nfl"
CORE = "https://sports.core.api.espn.com/v2/sports/football/leagues/nfl"
ODDS = "https://api.the-odds-api.com/v4/sports/americanfootball_nfl"
DEFAULT_BOOKS = "hardrockbet_fl,draftkings,fanduel,betmgm,williamhill_us,pinnacle,bovada,kalshi,polymarket_us,polymarket"
ESPN_PROP_TYPE_MAP = {
    "8": "passing_yards",
    "9": "completions",
    "10": "passing_tds",
    "11": "rushing_attempts",
    "12": "rushing_yards",
    "13": "receiving_yards",
    "14": "receptions",
    "15": "interceptions",
    "16": "passing_attempts",
    "20": "rushing_receiving_yards",
}

STAT_NAMES = {
    "completions": "completions", "passingAttempts": "passing_attempts",
    "passingYards": "passing_yards", "passingTouchdowns": "passing_tds",
    "interceptions": "interceptions", "rushingAttempts": "rushing_attempts",
    "rushingYards": "rushing_yards", "rushingTouchdowns": "rushing_tds",
    "receptions": "receptions", "receivingYards": "receiving_yards",
    "receivingTouchdowns": "receiving_tds", "receivingTargets": "targets",
    "targets": "targets", "completionPct": "completion_pct",
    "yardsPerPassAttempt": "yards_per_pass_attempt", "sacks": "sacks",
    "QBRating": "passer_rating", "adjQBR": "qbr",
    "yardsPerRushAttempt": "yards_per_rush_attempt",
    "yardsPerReception": "yards_per_reception", "fumbles": "fumbles",
    "fumblesLost": "fumbles_lost", "longRushing": "longest_rush",
    "longReceiving": "longest_reception", "longPassing": "longest_pass",
}
PROP_MARKETS = {
    "player_pass_completions", "player_pass_attempts", "player_pass_yds",
    "player_pass_tds", "player_pass_interceptions", "player_rush_yds",
    "player_rush_attempts", "player_rush_tds", "player_receptions",
    "player_reception_yds", "player_reception_tds",
}


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = float(str(value).replace(",", "").strip())
        return number if math.isfinite(number) else None
    except (ValueError, TypeError):
        return None


def _id(value, label="ID"):
    value = str(value)
    if not re.fullmatch(r"[0-9]{1,12}", value):
        raise ValueError(f"Invalid {label}")
    return value


def _season(value):
    year = int(value)
    if not 1999 <= year <= 2100:
        raise ValueError("Season must be between 1999 and 2100")
    return year


def _snake(value):
    return STAT_NAMES.get(value, re.sub(r"(?<!^)(?=[A-Z])", "_", value).lower())


def _team(team):
    team = team or {}
    logos = team.get("logos") or []
    return {
        "id": str(team.get("id", "")), "name": team.get("displayName") or team.get("name"),
        "abbreviation": team.get("abbreviation"), "logo": team.get("logo") or (logos[0].get("href") if logos else None),
        "color": team.get("color"),
    }


def _player_id(player):
    """Use numeric athlete IDs or consistent IDs in official ESPN player links.

    Injury feeds may omit athlete.id. Names and the injury record's own ID are
    never substitutes. Conflicting trusted identities remain unresolved.
    """
    identities = set()
    direct = str(player.get("id", ""))
    if re.fullmatch(r"[0-9]{1,12}", direct):
        identities.add(direct)
    links = player.get("links") or []
    if not isinstance(links, list):
        links = []
    for link in links:
        href = link.get("href") if isinstance(link, dict) else None
        if not isinstance(href, str) or any(char.isspace() or ord(char) < 32 for char in href):
            continue
        try:
            parsed = urlsplit(href)
        except ValueError:
            continue
        if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() not in {"espn.com", "www.espn.com"}:
            continue
        match = re.fullmatch(r"/nfl/player/(?:[A-Za-z_-]+/)*id/([0-9]{1,12})(?:/[A-Za-z0-9_-]+)?/?", parsed.path)
        if match and parsed.path.split("/").count("id") == 1:
            identities.add(match.group(1))
    return next(iter(identities)) if len(identities) == 1 else ""


def _player(player):
    return {
        "id": _player_id(player),
        "name": player.get("displayName") or player.get("fullName"),
        "position": (player.get("position") or {}).get("abbreviation"),
        "jersey": player.get("jersey"),
        "status": (player.get("status") or {}).get("name"),
        "headshot": (player.get("headshot") or {}).get("href"),
        "injuries": player.get("injuries", []),
    }


def normalize_event(event):
    competitions = event.get("competitions") or [{}]
    competition = competitions[0]
    status = competition.get("status") or event.get("status") or {}
    state = status.get("type") or {}
    teams = {}
    for competitor in competition.get("competitors", []):
        t = _team(competitor.get("team", {}))
        score = competitor.get("score")
        if isinstance(score, dict):
            score = score.get("value", score.get("displayValue"))
        t.update(score=_number(score), winner=competitor.get("winner"),
                 record=next((r.get("summary") or r.get("displayValue") for r in competitor.get("records", competitor.get("record", [])) if r.get("type") == "total"), None))
        teams[competitor.get("homeAway", "unknown")] = t
    week = event.get("week")
    season = event.get("season") or {}
    return {
        "id": str(event.get("id", "")), "date": event.get("date") or competition.get("date"),
        "name": event.get("name"), "short_name": event.get("shortName"),
        "status": state.get("detail") or state.get("description"),
        "status_state": state.get("state"), "completed": state.get("completed", False),
        "clock": status.get("displayClock"), "period": status.get("period"),
        "season": season.get("year"), "season_type": season.get("type") or (event.get("seasonType") or {}).get("type"),
        "week": week.get("number") if isinstance(week, dict) else week,
        "home": teams.get("home"), "away": teams.get("away"),
        "venue": competition.get("venue"), "weather": event.get("weather") or competition.get("weather"),
        "broadcasts": competition.get("broadcasts", []),
        "situation": competition.get("situation"), "odds": competition.get("odds", []),
        "url": f"https://www.espn.com/nfl/game/_/gameId/{event.get('id', '')}",
    }


def normalize_game_log(raw, athlete_id, season):
    names = raw.get("names") or []
    details = raw.get("events") or {}
    rows = []
    seen = set()
    for season_type in raw.get("seasonTypes", []):
        for category in season_type.get("categories", []):
            if category.get("type") != "event":
                continue
            split = str(category.get("splitType", ""))
            for item in category.get("events", []):
                event_id = str(item.get("eventId", ""))
                if not event_id or event_id in seen:
                    continue
                seen.add(event_id)
                event = details.get(event_id) or {}
                stats = {_snake(name): _number(value) for name, value in zip(names, item.get("stats", []))}
                opponent = event.get("opponent") or {}
                at_vs = event.get("atVs")
                result = event.get("gameResult")
                rows.append({
                    "event_id": event_id, "date": event.get("gameDate"), "week": event.get("week"),
                    "opponent": opponent.get("abbreviation") or opponent.get("displayName"),
                    "opponent_id": str(opponent.get("id", "")),
                    "team_id": str((event.get("team") or {}).get("id", "")),
                    "home_away": "home" if at_vs == "vs" else "away" if at_vs == "@" else None,
                    "result": result, "score": event.get("score"),
                    "completed": result in ("W", "L", "T"),
                    "season_type": int(split) if split.isdigit() else None,
                    "season_type_label": season_type.get("displayName"), "stats": stats,
                })
    rows.sort(key=lambda row: row.get("date") or "", reverse=True)
    return {"athlete_id": str(athlete_id), "season": season, "events": rows,
            "labels": [{"key": _snake(name), "label": label} for name, label in zip(names, raw.get("displayNames", names))],
            "available_seasons": [o.get("value") for f in raw.get("filters", []) if f.get("name") == "season" for o in f.get("options", [])],
            "notice": None if rows else "No game-log rows returned for this athlete and season; missing data is not zero."}


def _injury(injury):
    athlete = injury.get("athlete") or {}
    details = injury.get("details") or {}
    return {"player": _player(athlete), "status": injury.get("status"),
            "date": injury.get("date"), "description": injury.get("shortComment"),
            "detail": injury.get("longComment"), "type": details.get("type"),
            "location": details.get("location"), "return_date": details.get("returnDate"),
            "fantasy_status": details.get("fantasyStatus"),
            "url": next((link.get("href") for link in athlete.get("links", []) if "playercard" in link.get("rel", [])), None)}


def _injury_teams(teams):
    return [{"team": _team(item.get("team") or item),
             "injuries": [_injury(injury) for injury in item.get("injuries", [])]} for item in teams]


def current_player_availability(envelope, athlete_id):
    """Current reporting only; it cannot confirm a future game's designation."""
    athlete_id = _id(athlete_id, "athlete ID")
    matches = [{**entry, "team": team["team"]} for team in envelope.get("data", {}).get("teams", [])
               for entry in team.get("injuries", []) if entry.get("player", {}).get("id") == athlete_id]
    report = matches[0] if len(matches) == 1 else None
    return {"data": {"athlete_id": athlete_id, "match_count": len(matches), "report": report,
                     "status": report.get("status") if report else None, "game_specific_confirmation": False,
                     "notice": "Current reporting, not a reconstructed historical status or confirmation for the selected game. Missing or ambiguous reports do not establish availability."},
            "meta": dict(envelope.get("meta") or {})}


def current_roster_status(envelope, athlete_id):
    """Classify an exact athlete against a healthy, current roster envelope.

    Freshness is the cache's explicit stale flag; this pure function does not
    reconstruct eligibility at any historical or future game time.
    """
    athlete_id = _id(athlete_id, "athlete ID")
    envelope = envelope if isinstance(envelope, dict) else {}
    data = envelope.get("data")
    data = data if isinstance(data, dict) else {}
    meta = envelope.get("meta")
    meta = dict(meta) if isinstance(meta, dict) else {}
    team = data.get("team")
    team = dict(team) if isinstance(team, dict) else None
    players = data.get("players")
    rows = players if isinstance(players, list) else []
    matches = [p for p in rows if isinstance(p, dict)
               and isinstance(p.get("id"), (str, int))
               and not isinstance(p.get("id"), bool) and str(p["id"]) == athlete_id]
    player = dict(matches[0]) if len(matches) == 1 else None
    ids = [str(p.get("id", "")) for p in rows if isinstance(p, dict)]
    valid_roster = (bool(rows) and len(ids) == len(rows)
                    and all(re.fullmatch(r"[0-9]{1,12}", value) for value in ids)
                    and len(set(ids)) == len(ids) and team is not None
                    and re.fullmatch(r"[0-9]{1,12}", str(team.get("id", ""))))
    healthy = (valid_roster and meta.get("stale") is False and not meta.get("error")
               and isinstance(meta.get("fetched_at"), str) and bool(meta["fetched_at"].strip())
               and not data.get("roster_error"))
    status = "unknown"
    if healthy:
        if not matches:
            status = "not_listed"
        elif player is not None:
            source_status = player.get("status")
            if isinstance(source_status, str) and source_status.strip():
                status = "listed_active" if source_status.strip().casefold() == "active" else "listed_inactive"
    return {"data": {"athlete_id": athlete_id, "team": team, "match_count": len(matches),
                     "player": player, "status": status,
                     "notice": "Current roster snapshot only; listed active does not confirm a starting role, playing time, or selected-game availability. Not listed does not establish a release or injury. Stale, failed, missing, malformed, or ambiguous roster evidence remains unknown."},
            "meta": meta}


def _articles(articles):
    return [{"id": str(item.get("id", "")), "headline": item.get("headline"),
             "description": item.get("description"), "published": item.get("published"),
             "updated": item.get("lastModified"),
             "url": ((item.get("links") or {}).get("web") or {}).get("href"),
             "categories": [{"type": c.get("type"), "athlete_id": c.get("athleteId"), "team_id": c.get("teamId")} for c in item.get("categories", [])]}
            for item in articles]


class NFLProvider:
    def __init__(self, cache):
        self.cache = cache

    def _fetch(self, path, ttl=60, params=None, base=SITE, source="ESPN (unofficial)", headers=None):
        url = base + path
        if params:
            url += "?" + urlencode({k: v for k, v in params.items() if v is not None})
        kwargs = {"source": source, "ttl": ttl}
        if headers is not None:
            kwargs["headers"] = headers
        envelope = self.cache.fetch_json(url, **kwargs)
        raw = envelope.get("data")
        meta = dict(envelope.get("meta") or {})
        if isinstance(raw, dict) and raw.get("timestamp"):
            meta["source_updated_at"] = raw["timestamp"]
        return raw or {}, meta

    def scoreboard(self, dates=None, week=None, season=None):
        if dates and not re.fullmatch(r"\d{8}(?:-\d{8})?", str(dates)):
            raise ValueError("dates must be YYYYMMDD or YYYYMMDD-YYYYMMDD")
        if week is not None and not 1 <= int(week) <= 22:
            raise ValueError("Invalid NFL week")
        params = {"limit": 1000, "dates": dates, "week": week}
        if season is not None:
            params["dates"] = dates or _season(season)
        raw, meta = self._fetch("/scoreboard", ttl=30, params=params)
        return {"data": {"events": [normalize_event(e) for e in raw.get("events", [])],
                         "season": (raw.get("season") or {}).get("year"),
                         "week": (raw.get("week") or {}).get("number"),
                         "calendar": (raw.get("leagues") or [{}])[0].get("calendar", [])}, "meta": meta}

    def game(self, event_id):
        raw, meta = self._fetch("/summary", ttl=30, params={"event": _id(event_id, "event ID")})
        event = normalize_event(raw.get("header") or {})
        info = raw.get("gameInfo") or {}
        event["venue"] = info.get("venue") or event.get("venue")
        event["weather"] = info.get("weather") or event.get("weather")
        drives = raw.get("drives") or {}
        plays = [p for d in drives.get("previous", []) for p in d.get("plays", [])]
        plays += (drives.get("current") or {}).get("plays", [])
        articles = (raw.get("news") or {}).get("articles", []) if isinstance(raw.get("news"), dict) else []
        return {"data": {"event": event, "teams": (raw.get("boxscore") or {}).get("teams", []),
                         "leaders": raw.get("leaders", []), "injuries": _injury_teams(raw.get("injuries", [])),
                         "drives": drives, "plays": plays[-30:], "boxscore": raw.get("boxscore", {}),
                         "news": _articles(articles), "odds": raw.get("pickcenter") or raw.get("odds") or [],
                         "predictor": raw.get("predictor"), "officials": info.get("officials", [])}, "meta": meta}

    def roster(self, team_id):
        raw, meta = self._fetch(f"/teams/{_id(team_id, 'team ID')}/roster", ttl=900)
        players = []
        try:
            groups = raw.get("athletes")
            if not isinstance(groups, list) or raw.get("status", "success") != "success":
                raise TypeError("Invalid roster response")
            for group in groups:
                if not isinstance(group, dict) or not isinstance(group.get("items"), list):
                    raise TypeError("Invalid roster group")
                for athlete in group["items"]:
                    if not isinstance(athlete, dict):
                        raise TypeError("Invalid roster athlete")
                    player = _player(athlete)
                    player["unit"] = group.get("position")
                    players.append(player)
            data = {"team": _team(raw.get("team")), "players": players, "season": raw.get("season")}
        except (AttributeError, TypeError):
            data = {"team": None, "players": [], "season": None,
                    "roster_error": "Malformed roster response; current eligibility is unknown."}
        return {"data": data, "meta": meta}

    def player_roster_status(self, athlete_id, team_id):
        athlete_id = _id(athlete_id, "athlete ID")
        team_id = _id(team_id, "team ID")
        envelope = self.roster(team_id)
        result = current_roster_status(envelope, athlete_id)
        if str((result["data"]["team"] or {}).get("id", "")) != team_id:
            result["data"]["status"] = "unknown"
        return result

    def player_log(self, athlete_id, season):
        athlete_id, season = _id(athlete_id, "athlete ID"), _season(season)
        raw, meta = self._fetch(f"/athletes/{athlete_id}/gamelog", ttl=300, params={"season": season}, base=COMMON)
        data = normalize_game_log(raw, athlete_id, season)
        actual = next((f.get("value") for f in raw.get("filters", []) if f.get("name") == "season"), None)
        if actual is not None and str(actual) != str(season):
            meta["warning"] = f"Source returned season {actual} when {season} was requested"
            data["season"] = actual
        return {"data": data, "meta": meta}

    def injuries(self, team_id=None):
        raw, meta = self._fetch("/injuries", ttl=180)
        teams = _injury_teams(raw.get("injuries", []))
        if team_id is not None:
            team_id = _id(team_id, "team ID")
            teams = [t for t in teams if t["team"]["id"] == team_id]
        return {"data": {"teams": teams, "season": raw.get("season"),
                         "notice": "A missing injury entry does not confirm availability. Confirm official game-day inactives."}, "meta": meta}

    def player_availability(self, athlete_id):
        return current_player_availability(self.injuries(), athlete_id)

    def news(self):
        raw, meta = self._fetch("/news", ttl=180, params={"limit": 30})
        return {"data": {"articles": _articles(raw.get("articles", []))}, "meta": meta}

    def weather(self, event_id):
        result = self.game(event_id)
        event = result["data"]["event"]
        return {"data": {"venue": event.get("venue"), "weather": event.get("weather"),
                         "notice": "Weather shown as supplied by ESPN; source observation time and wind units may be unavailable."}, "meta": result["meta"]}

    def team_schedule(self, team_id, season):
        raw, meta = self._fetch(f"/teams/{_id(team_id, 'team ID')}/schedule", ttl=300, params={"season": _season(season)})
        return {"data": {"team": _team(raw.get("team")), "events": [normalize_event(e) for e in raw.get("events", [])],
                         "season": raw.get("season"), "bye_week": raw.get("byeWeek")}, "meta": meta}

    def team_stats(self, team_id, season):
        raw, meta = self._fetch(f"/teams/{_id(team_id, 'team ID')}/statistics", ttl=900, params={"season": _season(season)})
        result = raw.get("results") or {}
        def categories(part):
            # Opponent categories measure what this defense allowed, not its offense.
            source_categories = part if isinstance(part, list) else (part or {}).get("categories", [])
            return [{"name": c.get("name"), "label": c.get("displayName"),
                     "stats": [{"key": _snake(s.get("name", "")), "label": s.get("displayName"),
                                "value": s.get("value"), "display": s.get("displayValue"),
                                "per_game": s.get("perGameValue"), "rank": s.get("rank")}
                               for s in c.get("stats", [])]} for c in source_categories]
        return {"data": {"team": _team(raw.get("team")), "season": raw.get("season"),
                         "own": categories(result.get("stats")), "opponent": categories(result.get("opponent"))}, "meta": meta}

    def depth_chart(self, team_id):
        raw, meta = self._fetch(f"/teams/{_id(team_id, 'team ID')}/depthcharts", ttl=900)
        units = []
        for unit in raw.get("depthchart", []):
            positions = []
            for key, position in (unit.get("positions") or {}).items():
                detail = position.get("position") or {}
                positions.append({"key": key, "label": detail.get("displayName"),
                                  "abbreviation": detail.get("abbreviation"),
                                  "players": [_player(p) for p in position.get("athletes", [])]})
            units.append({"name": unit.get("name"), "positions": positions})
        return {"data": {"team": _team(raw.get("team")), "units": units,
                         "notice": "Depth-chart order is a personnel guide, not a confirmed shadow-coverage assignment or snap projection."}, "meta": meta}

    def odds(self, event_id=None):
        """On-demand sportsbook game lines. event_id must be The Odds API ID."""
        return self._odds_request(event_id, "h2h,spreads,totals")

    def odds_props(self, event_id, market):
        if market not in PROP_MARKETS:
            raise ValueError("Unsupported player prop market")
        return self._odds_request(event_id, market)

    def _odds_request(self, event_id, markets):
        key = os.environ.get("THE_ODDS_API_KEY") or os.environ.get("ODDS_API_KEY")
        if not key:
            return {"data": {"events": [], "consensus": [], "configured": False,
                             "notice": "Add THE_ODDS_API_KEY (or ODDS_API_KEY) to enable on-demand sportsbook lines. Manual lines work without a paid feed."},
                    "meta": {"source": "The Odds API", "url": "https://the-odds-api.com/", "stale": False, "fetched_at": None}}
        if event_id is not None and not re.fullmatch(r"[a-fA-F0-9]{32}", str(event_id)):
            raise ValueError("Use The Odds API 32-character event ID, not an ESPN event ID")
        path = f"/events/{event_id}/odds" if event_id else "/odds"
        bookmakers = os.environ.get("ODDS_BOOKMAKERS", DEFAULT_BOOKS)
        if not re.fullmatch(r"[a-z0-9_]+(?:,[a-z0-9_]+)*", bookmakers):
            raise ValueError("ODDS_BOOKMAKERS must be comma-separated provider bookmaker keys")
        params = {"bookmakers": bookmakers, "markets": markets, "oddsFormat": "american", "dateFormat": "iso"}
        raw, meta = self._fetch(path, ttl=60, params=params, base=ODDS, source="The Odds API", headers={"x-api-key": key})
        events = raw if isinstance(raw, list) else [raw] if isinstance(raw, dict) and raw.get("id") else []
        consensus = scan_events(events)
        return {"data": {"events": events, "consensus": consensus, "configured": True,
                         "bookmakers": bookmakers.split(","),
                         "notice": "Book, market and state coverage varies; compare bookmaker last_update with your ticket. Calls consume provider credits. Exchange contract prices and settlement rules require separate interpretation."}, "meta": meta}

    def free_props(self, event_id, provider_id=100):
        """Free public DraftKings player prop lines from ESPN Core API (main O/U lines)."""
        event_id = _id(event_id, "event ID")
        provider_id = _id(provider_id, "provider ID")
        by_player = {}
        meta = {"source": "ESPN Core / DraftKings props (unofficial)", "stale": False}
        for page in range(1, 5):
            raw, page_meta = self._fetch(
                f"/events/{event_id}/competitions/{event_id}/odds/{provider_id}/propBets",
                ttl=120,
                params={"limit": 1000, "page": page},
                base=CORE,
                source="ESPN Core / DraftKings props (unofficial)",
            )
            meta = page_meta or meta
            if not isinstance(raw, dict) or not raw.get("items"):
                break
            for item in raw.get("items", []):
                if not isinstance(item, dict):
                    continue
                type_id = str((item.get("type") or {}).get("id") or "")
                market = ESPN_PROP_TYPE_MAP.get(type_id)
                if not market:
                    continue
                cur_val = _number(((item.get("current") or {}).get("target") or {}).get("value"))
                if cur_val is None:
                    continue
                aref = str((item.get("athlete") or {}).get("$ref") or "")
                match = re.search(r"/athletes/([0-9]{1,12})", aref)
                if not match:
                    continue
                athlete_id = match.group(1)
                is_half = abs((cur_val % 1.0) - 0.5) < 1e-6
                existing = by_player.get(athlete_id, {}).get(market)
                if existing is not None:
                    existing_half = abs((existing["line"] % 1.0) - 0.5) < 1e-6
                    if existing_half or not is_half:
                        continue
                open_val = _number(((item.get("open") or {}).get("target") or {}).get("value"))
                move = round(cur_val - open_val, 2) if open_val is not None else None
                entry = {
                    "athlete_id": athlete_id,
                    "market": market,
                    "line": cur_val,
                    "open_line": open_val,
                    "move": move,
                    "last_updated": item.get("lastUpdated"),
                }
                by_player.setdefault(athlete_id, {})[market] = entry
            if int(raw.get("pageCount") or 1) <= page:
                break
        props = [entry for markets in by_player.values() for entry in markets.values()]
        return {
            "data": {
                "event_id": event_id,
                "provider": "DraftKings (ESPN Core)",
                "props": props,
                "by_player": by_player,
                "notice": "Reference lines from ESPN Core (DraftKings); verify exact price and line on Hard Rock Florida before betting.",
            },
            "meta": meta,
        }
