"""Descriptive NFL research helpers. No fitted model or predictive probabilities.

All rates are fractions in [0, 1]. Historical hit rates are not fair betting
probabilities. Missing observations, explicit DNPs, and unfinished games are
excluded, never silently imputed as zero.
"""

from __future__ import annotations

from datetime import datetime, timezone
import math
import statistics
from typing import Any
from zoneinfo import ZoneInfo


MARKETS = {
    "completions": {"label": "Passes completed", "unit": "completions"},
    "passing_attempts": {"label": "Passing attempts", "unit": "attempts"},
    "passing_yards": {"label": "Passing yards", "unit": "yards"},
    "passing_tds": {"label": "Passing touchdowns", "unit": "touchdowns"},
    "interceptions": {"label": "Interceptions thrown", "unit": "interceptions"},
    "rushing_yards": {"label": "Rushing yards", "unit": "yards"},
    "rushing_attempts": {"label": "Rushing attempts", "unit": "attempts"},
    "rushing_tds": {"label": "Rushing touchdowns", "unit": "touchdowns"},
    "receptions": {"label": "Receptions", "unit": "receptions"},
    "receiving_yards": {"label": "Receiving yards", "unit": "yards"},
    "receiving_tds": {"label": "Receiving touchdowns", "unit": "touchdowns"},
    "targets": {"label": "Targets", "unit": "targets"},
    "rushing_receiving_yards": {"label": "Rushing + receiving yards", "unit": "yards"},
    "anytime_td": {"label": "Rushing/receiving TD (anytime TD proxy)", "unit": "indicator"},
}

_ALIASES = {
    "passing_completions": "completions",
    "passes_completed": "completions",
    "passing_touchdowns": "passing_tds",
    "rushing_touchdowns": "rushing_tds",
    "receiving_touchdowns": "receiving_tds",
}
_MISSING = {"", "--", "—", "-", "n/a", "na", "null", "none", "dnp"}
_UNPLAYED = {"scheduled", "pre", "in", "in progress", "in_progress", "live", "postponed", "canceled", "cancelled", "dnp", "inactive", "did not play", "did_not_play"}


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        if value.strip().lower() in _MISSING:
            return None
        value = value.strip().replace(",", "")
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _required_number(value: Any, name: str) -> float:
    result = _number(value)
    if result is None:
        raise ValueError(f"{name} must be a finite number")
    return result


def _datetime(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError):
        return None


def _played(row: dict) -> bool:
    if row.get("played") is False or row.get("did_not_play") is True or row.get("completed") is False:
        return False
    status = row.get("status", "")
    if isinstance(status, dict):
        status = status.get("type", status)
        if isinstance(status, dict):
            if status.get("completed") is False:
                return False
            status = status.get("state", status.get("name", ""))
    return str(status).strip().lower() not in _UNPLAYED


def _stat(row: dict, market: str) -> float | None:
    stats = row.get("stats") or {}
    if not isinstance(stats, dict):
        return None
    if market == "rushing_receiving_yards":
        values = [_number(stats.get(key)) for key in ("rushing_yards", "receiving_yards")]
        return sum(values) if all(value is not None for value in values) else None
    if market == "anytime_td":
        # Passing TDs do not count as a scorer TD. Return/special-teams TDs are
        # intentionally not guessed from offensive logs; callers show a caveat.
        values = [_number(stats.get(key)) for key in ("rushing_tds", "receiving_tds")]
        if any(value is not None and value > 0 for value in values):
            return 1.0
        return 0.0 if all(value is not None for value in values) else None
    return _number(stats.get(market))


def _wilson(successes: int, n: int) -> list[float] | None:
    """95% Wilson interval for the observed frequency, not a future forecast."""
    if n == 0:
        return None
    z = 1.959963984540054
    p = successes / n
    denominator = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denominator
    radius = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n) / denominator
    return [max(0.0, center - radius), min(1.0, center + radius)]


def _summary(games: list[dict], line: float) -> dict:
    values = [game["value"] for game in games]
    n = len(values)
    overs = sum(value > line for value in values)
    unders = sum(value < line for value in values)
    pushes = n - overs - unders
    settled = overs + unders
    return {
        "n": n,
        "mean": statistics.fmean(values) if n else None,
        "median": statistics.median(values) if n else None,
        "stddev": statistics.stdev(values) if n > 1 else None,
        "min": min(values) if n else None,
        "max": max(values) if n else None,
        "overs": overs,
        "unders": unders,
        "pushes": pushes,
        "over_rate": overs / n if n else None,
        "under_rate": unders / n if n else None,
        "settled_over_rate": overs / settled if settled else None,
        "settled_under_rate": unders / settled if settled else None,
        "historical_over_interval_95": _wilson(overs, settled),
        "descriptive_only": True,
    }


def american_to_decimal(odds: Any) -> float:
    """Convert American odds. Values between -100 and +100 are invalid."""
    value = _required_number(odds, "American odds")
    if abs(value) < 100:
        raise ValueError("American odds must be <= -100 or >= +100")
    return 1 + (value / 100 if value > 0 else 100 / abs(value))


def implied_probability(odds: Any) -> float:
    """Break-even probability before pushes; includes the bookmaker margin."""
    return 1 / american_to_decimal(odds)


def break_even(odds: Any) -> float:
    return implied_probability(odds)


def no_vig_probabilities(over_odds: Any, under_odds: Any) -> dict:
    """Proportional removal of margin from matching sides of the same line.

    Assumes the same sportsbook, market, line, and observation time. These are
    market-implied values, not estimated true probabilities or model forecasts.
    """
    over, under = implied_probability(over_odds), implied_probability(under_odds)
    total = over + under
    return {
        "over": over / total,
        "under": under / total,
        "overround": total - 1,
        "method": "proportional",
        "assumption": "Same sportsbook, market, line, and observation time; conditional on no push.",
    }


def _odds_details(odds: Any, side: str = "over", opposite_odds: Any = None) -> dict | None:
    if odds is None or odds == "":
        return None
    if isinstance(odds, dict):
        result = {}
        for s in ("over", "under"):
            if odds.get(s) not in (None, ""):
                result[s] = {
                    "american": _required_number(odds[s], "American odds"),
                    "decimal": american_to_decimal(odds[s]),
                    "break_even": implied_probability(odds[s]),
                }
        if "over" in result and "under" in result:
            result["no_vig"] = no_vig_probabilities(odds["over"], odds["under"])
        return result or None
    details: dict[str, Any] = {
        "side": side,
        "american": _required_number(odds, "American odds"),
        "decimal": american_to_decimal(odds),
        "break_even": implied_probability(odds),
    }
    if opposite_odds not in (None, ""):
        opp_dec = american_to_decimal(opposite_odds)
        opp_imp = implied_probability(opposite_odds)
        over_o, under_o = (odds, opposite_odds) if side == "over" else (opposite_odds, odds)
        nv = no_vig_probabilities(over_o, under_o)
        nv["selected"] = nv[side]
        details["opposite"] = {
            "american": _required_number(opposite_odds, "Opposite American odds"),
            "decimal": opp_dec,
            "break_even": opp_imp,
        }
        details["no_vig"] = nv
    return details


def analyze_player(rows: list[dict], market: str, line: Any, odds: Any = None, window: int = 10,
                   side: str = "over", opposite_odds: Any = None) -> dict:
    """Compare completed player-game stats against a user-entered prop line.

    ``season`` summarizes all supplied valid games. Callers should supply one
    season and filter postseason when the desired comparison requires it.
    ``last5`` and ``last10`` refer to valid observations, not team appearances.
    Explicit inactive, unplayed, and unfinished games are excluded. Unknown
    participation is not invented: valid numeric log entries remain eligible.
    """
    market = _ALIASES.get(market, market)
    if market not in MARKETS:
        raise ValueError(f"Unsupported NFL market: {market}")
    side = str(side or "over").lower()
    if side not in {"over", "under"}:
        raise ValueError("Side must be over or under")
    line = _required_number(line, "Line")
    if isinstance(window, bool) or not isinstance(window, int) or not 1 <= window <= 100:
        raise ValueError("Window must be an integer from 1 to 100")
    if market == "anytime_td" and line != 0.5:
        raise ValueError("The anytime touchdown proxy uses line 0.5")

    games, exclusions, seen = [], {"missing_stat": 0, "unplayed_or_unfinished": 0, "duplicate": 0, "invalid_row": 0}, set()
    for row in rows:
        if not isinstance(row, dict):
            exclusions["invalid_row"] += 1
            continue
        if not _played(row):
            exclusions["unplayed_or_unfinished"] += 1
            continue
        value = _stat(row, market)
        if value is None:
            exclusions["missing_stat"] += 1
            continue
        event_id = row.get("event_id") or row.get("game_id")
        if event_id is not None and str(event_id) in seen:
            exclusions["duplicate"] += 1
            continue
        if event_id is not None:
            seen.add(str(event_id))
        games.append({
            "event_id": event_id,
            "date": row.get("date"),
            "opponent": row.get("opponent"),
            "home_away": row.get("home_away"),
            "result": row.get("result"),
            "season_type": row.get("season_type"),
            "value": value,
            "outcome": "over" if value > line else "under" if value < line else "push",
            "stats": row.get("stats") or {},
        })
    games.sort(key=lambda game: _datetime(game["date"]) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)

    # Missing dates cannot establish recent-game order. Such observations remain
    # in the full-sample summary but are excluded from recent windows/streaks.
    dated_games = [game for game in games if _datetime(game["date"]) is not None]
    streak = {"outcome": None, "count": 0, "push_breaks_streak": True}
    if dated_games:
        streak["outcome"] = dated_games[0]["outcome"]
        for game in dated_games:
            if game["outcome"] != streak["outcome"]:
                break
            streak["count"] += 1

    warnings = [
        "Historical hit rates describe this sample; they are not a forecast or a measured betting edge.",
        "Recent windows include available completed player games; missing stats and DNPs are excluded rather than counted as zero.",
        "Current line comparisons do not show results against each game's historical sportsbook line.",
    ]
    if len(games) < 10:
        warnings.append(f"Small sample: {len(games)} valid game(s). Opponent, role, injuries, and game script may differ next game.")
    if len(dated_games) < len(games):
        warnings.append("Undated observations appear only in the full-sample summary; recent windows and streaks need game dates.")
    if any(game.get("season_type") in (3, "3", "postseason", "post") for game in games):
        warnings.append("Sample includes postseason games; separate them when comparing regular-season usage.")
    if market == "anytime_td":
        warnings.append("Touchdown proxy counts rushing/receiving scores and excludes passing scores. Return/fumble TDs and sportsbook-specific settlement are not covered.")
    if sum(exclusions.values()):
        warnings.append(f"Excluded {sum(exclusions.values())} input row(s); see exclusion counts.")
    return {
        "market": market,
        "label": MARKETS[market]["label"],
        "unit": MARKETS[market]["unit"],
        "line": line,
        "window": window,
        "season": _summary(games, line),
        "last5": _summary(dated_games[:5], line),
        "last10": _summary(dated_games[:10], line),
        "selected": _summary(dated_games[:window], line),
        "recent_games": dated_games[:max(window, 10)],
        "all_games": games,
        "streak": streak,
        "odds": _odds_details(odds, side=side, opposite_odds=opposite_odds),
        "exclusions": exclusions,
        "warnings": warnings,
        "model_probability": None,
        "estimated_edge": None,
    }


def analyze_spread(rows: list[dict], line: Any, window: int = 10) -> dict:
    """Compare team score margins with a signed line from that team's view.

    Input rows: {date, team_score, opponent_score, opponent, completed?, ...}.
    A favorite laying 3 points uses line=-3; an underdog getting 3 uses +3.
    Results are comparisons with today's entered spread, not historical ATS.
    """
    line = _required_number(line, "Spread")
    if isinstance(window, bool) or not isinstance(window, int) or not 1 <= window <= 100:
        raise ValueError("Window must be an integer from 1 to 100")
    games, seen = [], set()
    for row in rows:
        if not isinstance(row, dict) or not _played(row):
            continue
        own, opposing = _number(row.get("team_score")), _number(row.get("opponent_score"))
        if own is None or opposing is None:
            continue
        event_id = row.get("event_id") or row.get("game_id")
        if event_id is not None and str(event_id) in seen:
            continue
        if event_id is not None:
            seen.add(str(event_id))
        adjusted = own - opposing + line
        games.append({
            "event_id": event_id,
            "date": row.get("date"),
            "opponent": row.get("opponent"),
            "team_score": own,
            "opponent_score": opposing,
            "margin": own - opposing,
            "value": adjusted,
            "outcome": "cover" if adjusted > 0 else "no_cover" if adjusted < 0 else "push",
        })
    games.sort(key=lambda game: _datetime(game["date"]) or datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    dated_games = [game for game in games if _datetime(game["date"]) is not None]

    def summarize(sample: list[dict]) -> dict:
        result = _summary(sample, 0)
        result["covers"] = result.pop("overs")
        result["non_covers"] = result.pop("unders")
        result["cover_rate"] = result.pop("over_rate")
        result["non_cover_rate"] = result.pop("under_rate")
        result["settled_cover_rate"] = result.pop("settled_over_rate")
        result["settled_non_cover_rate"] = result.pop("settled_under_rate")
        result["historical_cover_interval_95"] = result.pop("historical_over_interval_95")
        result["mean_margin"] = statistics.fmean(game["margin"] for game in sample) if sample else None
        return result

    return {
        "line": line,
        "season": summarize(games),
        "last5": summarize(dated_games[:5]),
        "last10": summarize(dated_games[:10]),
        "selected": summarize(dated_games[:window]),
        "recent_games": dated_games[:max(window, 10)],
        "warnings": [
            "Uses the entered spread for every past game; this is not historical against-the-spread performance.",
            "Historical margins do not adjust for opponent strength, injuries, venue, or current line value.",
        ],
        "model_probability": None,
        "estimated_edge": None,
    }


def rest_context(previous_kickoff: Any, next_kickoff: Any, timezone_name: str = "America/New_York") -> dict:
    """Calendar rest context, explicitly separated from actual elapsed hours."""
    previous, upcoming = _datetime(previous_kickoff), _datetime(next_kickoff)
    if previous is None or upcoming is None:
        return {"days_between_games": None, "full_calendar_days_off": None, "hours_between_kickoffs": None, "short_week": None, "extended_rest": None}
    if upcoming <= previous:
        raise ValueError("Next kickoff must be after previous kickoff")
    tz = ZoneInfo(timezone_name)
    days = (upcoming.astimezone(tz).date() - previous.astimezone(tz).date()).days
    return {
        "days_between_games": days,
        "full_calendar_days_off": max(0, days - 1),
        "hours_between_kickoffs": (upcoming - previous).total_seconds() / 3600,
        "short_week": days < 7,
        "extended_rest": days >= 10,
        "timezone": timezone_name,
        "note": "Short week means fewer than seven calendar days between games; extended rest means at least ten. NFL workload uses snaps/routes/touches, not playing minutes.",
    }
