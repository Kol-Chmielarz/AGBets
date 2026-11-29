"""Read-only, current matchup context; separate from frozen forecast inputs."""
from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from nfl.injury_history import kickoff, stamp, team_key

ROOT = Path(__file__).resolve().parent.parent
SOURCE = "NFL.com dated game-status report"
NOTICE = ("Current cached official game-status report for this upcoming matchup only. "
          "Missing players, absent sections, and incomplete reports do not establish health or availability. "
          "This context does not reconstruct historical status or change frozen forecasts.")


def _rows(path):
    with path.open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def _identity_map(history_dir, season):
    try:
        rows = [r for r in _rows(history_dir / f"{season}-rosters.csv") if r.get("season") == str(season)]
    except (OSError, UnicodeError, csv.Error):
        return {}
    gsis_counts = Counter(r.get("gsis_id") for r in rows)
    espn_counts = Counter(r.get("espn_id") for r in rows)
    return {r["gsis_id"]: (r["espn_id"], team_key(r.get("team"))) for r in rows
            if re.fullmatch(r"00-[0-9]{7}", r.get("gsis_id") or "")
            and re.fullmatch(r"[0-9]{1,12}", r.get("espn_id") or "")
            and gsis_counts[r["gsis_id"]] == 1 and espn_counts[r["espn_id"]] == 1}


def _official_url(url, season, week):
    if not isinstance(url, str) or any(c.isspace() or ord(c) < 32 for c in url):
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    suffix = (rf"(?:-{season}-season|-player-statuses-{season}-season|"
              rf"-player-statuses-for-all-(?:[1-9]|1[0-6])-games(?:-{season}-season)?)")
    return (parsed.scheme == "https" and parsed.netloc.lower() in {"nfl.com", "www.nfl.com"}
            and not parsed.query and not parsed.fragment
            and re.fullmatch(rf"/news/nfl-week-{week}-injury-report{suffix}", parsed.path) is not None)


def official_matchup(event, history_dir=None, injury_dir=None, now=None):
    """Return dated local official evidence after exact matchup/time checks.

    `available` on a team requires a complete section. Partial entries remain
    visible, with their original flags, but never establish a player's absence.
    Stale evidence remains visible with `meta.stale`; no network or writes occur.
    """
    data = {"game_id": None, "season": None, "week": None, "teams": [], "notice": NOTICE}
    meta = {"available": False, "source": SOURCE, "url": None, "fetched_at": None,
            "source_updated_at": None, "sha256": None, "stale": True}

    def unavailable(message):
        meta["error"] = message
        return {"data": data, "meta": meta}

    observed = datetime.now(timezone.utc) if now is None else stamp(now)
    if observed is None or not isinstance(event, dict):
        return unavailable("A valid current observation time and event are required.")
    start = stamp(event.get("date"))
    if (start is None or start <= observed or event.get("status_state") != "pre"
            or event.get("completed") is not False):
        return unavailable("Official matchup context is only available before kickoff for a scheduled game.")
    local = observed.astimezone(ZoneInfo("America/New_York"))
    season = local.year - (local.month < 3)
    event_id = str(event.get("id", ""))
    if (not re.fullmatch(r"[0-9]{1,12}", event_id)
            or event.get("season") not in (None, season, str(season))
            or event.get("season_type") not in (None, 2, "2")):
        return unavailable("The event must identify a current-season regular-season game.")
    history_dir = Path(history_dir) if history_dir is not None else ROOT / "data" / "nfl-history"
    injury_dir = Path(injury_dir) if injury_dir is not None else ROOT / "data" / "nfl-injuries"
    try:
        matches = [r for r in _rows(history_dir / f"{season}-schedules.csv")
                   if r.get("season") == str(season) and r.get("game_type") == "REG" and r.get("espn") == event_id]
    except (OSError, UnicodeError, csv.Error):
        return unavailable("The local current-season schedule is missing or unreadable.")
    if len(matches) != 1:
        return unavailable("The ESPN event ID does not resolve to one current-season regular-season game.")
    game = matches[0]
    sides = [team_key(game.get(side + "_team")) for side in ("home", "away")]
    event_sides = [team_key((event.get(side) or {}).get("abbreviation"))
                   if isinstance(event.get(side), dict) else "" for side in ("home", "away")]
    if not all(sides) or sides[0] == sides[1] or event_sides != sides or kickoff(game) != start:
        return unavailable("The event teams or kickoff do not exactly match the local schedule.")
    if not re.fullmatch(r"[0-9]{1,2}", game.get("week") or "") or not 1 <= int(game["week"]) <= 18 or not game.get("game_id"):
        return unavailable("The local regular-season schedule has an invalid week or game ID.")
    week = int(game["week"])
    data.update(game_id=game["game_id"], season=season, week=week,
                teams=[{"team": team, "entries": [], "available": False,
                        "complete": False, "identities_complete": False} for team in sides])
    expected_url = f"https://www.nfl.com/news/nfl-week-{week}-injury-report-{season}-season"
    meta["url"] = expected_url
    try:
        report = json.loads((injury_dir / "official" / f"{season}-week-{week:02d}.json").read_text())
    except (OSError, UnicodeError, ValueError):
        return unavailable("The matching official weekly report is missing or unreadable.")
    if not isinstance(report, dict):
        return unavailable("The cached official weekly report is malformed.")
    meta.update(source=report.get("source"), url=report.get("url"), fetched_at=report.get("retrieved_at"),
                source_updated_at=report.get("reported_at"), sha256=report.get("sha256"))
    if (report.get("season") != season or report.get("week") != week
            or report.get("source") != SOURCE or not _official_url(report.get("url"), season, week)):
        return unavailable("The cached report's source, season, or week does not match this game.")
    reported, retrieved = stamp(report.get("reported_at")), stamp(report.get("retrieved_at"))
    revisions = [stamp(report.get(key)) for key in ("published_at", "modified_at")]
    if (reported is None or retrieved is None or any(t is None for t in revisions)
            or max(revisions) != reported or not reported <= retrieved <= observed
            or not datetime(season, 8, 1, tzinfo=timezone.utc) <= revisions[0] < datetime(season + 1, 3, 1, tzinfo=timezone.utc)
            or any(t >= start for t in [reported, retrieved, *revisions])):
        return unavailable("The official report has unverified, future, or post-kickoff timestamps.")
    sections = report.get("sections")
    if not isinstance(sections, dict):
        return unavailable("The cached official weekly report has malformed team sections.")
    entries = [e for section in sections.values() if isinstance(section, dict)
               for e in (section.get("entries") if isinstance(section.get("entries"), list) else [])
               if isinstance(e, dict)]
    for entry in entries:
        if entry.get("date_modified") is not None:
            modified = stamp(entry["date_modified"])
            if modified is None or modified > reported or modified >= start:
                return unavailable("An official report entry has an unverified or future timestamp.")
    ids = _identity_map(history_dir, season)
    counts = Counter(e.get("gsis_id") for e in entries if isinstance(e.get("gsis_id"), str))
    for target in data["teams"]:
        section = sections.get(target["team"])
        if not isinstance(section, dict):
            continue
        raw_entries = section.get("entries")
        if not isinstance(raw_entries, list):
            continue
        target["complete"] = section.get("complete") is True
        target["identities_complete"] = section.get("identities_complete") is True
        target["available"] = target["complete"] and all(isinstance(e, dict) for e in raw_entries)
        target["explicit_none"] = section.get("explicit_none") is True
        target["parse_errors"] = section.get("parse_errors", [])
        for raw in raw_entries:
            if not isinstance(raw, dict):
                continue
            entry = {**raw, "espn_id": None}
            gsis = raw.get("gsis_id")
            identity = ids.get(gsis) if isinstance(gsis, str) else None
            if (raw.get("identity_verified") is True and identity and counts[gsis] == 1
                    and identity[1] == target["team"] and team_key(raw.get("team")) == target["team"]):
                entry["espn_id"] = identity[0]
            target["entries"].append(entry)
    meta.update(available=True, stale=(observed - retrieved).total_seconds() > 3600)
    if meta["stale"] or not all(team["available"] for team in data["teams"]):
        meta["notice"] = "Cached evidence is stale or matchup coverage is incomplete; missing entries remain unknown."
    return {"data": data, "meta": meta}
