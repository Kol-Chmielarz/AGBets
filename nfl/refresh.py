"""Bounded free-source refresh for the hourly NFL workflow; no model tuning."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from nfl.advanced import AdvancedStore, atomic
from nfl.history import DATASETS, HistoryStore
from nfl.injury_history import InjuryHistory
from nfl.live_context import capture_upcoming
from nfl.providers import NFLProvider
from nfl.opportunities import OpportunityStore
from nfl.reconcile import reconcile
from nfl.storage import Cache
from nfl.weather_history import refresh_historical_weather

ROOT = Path(__file__).resolve().parent.parent


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def due(metadata, seconds, now=None):
    """Local fetch age controls requests; an old upstream timestamp does not."""
    if metadata.get("error") or not metadata.get("fetched_at"):
        return True
    try:
        stamp = datetime.fromisoformat(metadata["fetched_at"].replace("Z", "+00:00"))
        age = (now or datetime.now(timezone.utc)) - stamp
        return age < timedelta(0) or age >= timedelta(seconds=seconds)
    except (ValueError, TypeError):
        return True


def reconciliation_changed(history, overlay, seasons):
    old = {str(Path(r["path"]).resolve()): r.get("sha256") for r in overlay.get("input_files", [])}
    for season in seasons:
        for kind in ("player_stats", "snap_counts", "rosters"):
            path = Path(history) / f"{season}-{kind}.csv"
            if not path.exists() or old.get(str(path.resolve())) != hashlib.sha256(path.read_bytes()).hexdigest():
                return True
    return False


def refresh_sources(data=None, dry_run=False):
    data = Path(data or ROOT / "data")
    now = datetime.now(timezone.utc)
    local = now.astimezone(ZoneInfo("America/New_York"))
    season = local.year - (local.month < 3)
    history = HistoryStore(data / "nfl-history")
    seasons = tuple(sorted({season, season - 1, season - 2}))
    # A missing bootstrap season is downloaded too; existing older seasons stay frozen.
    jobs = [(year, kind) for year in seasons for kind, spec in DATASETS.items()
            if not history._paths(kind, year)[0].exists() or (year == season and due(history._metadata(kind, year), spec[2], now))]
    state_path = data / "nfl-review" / "refresh.json"
    old = read_json(state_path)
    injuries_due = due({"fetched_at": old.get("injuries_attempted_at")}, 3600, now)
    overlay_path = data / "nfl-reconciliation" / "overlay.json"
    result = {"started_at": now.isoformat(), "season": season, "history_jobs": jobs,
              "injuries_due": injuries_due, "paid_calls": 0, "errors": [], "dry_run": dry_run,
              "injuries_attempted_at": old.get("injuries_attempted_at")}
    if dry_run:
        result["reconciliation_needed"] = reconciliation_changed(history.path, read_json(overlay_path), seasons)
        return result
    cache = Cache(data / "nfl.sqlite3")
    provider = NFLProvider(cache)
    def safe(label, fn):
        try:
            return label, fn()
        except Exception as exc:
            return label, {"error": f"{type(exc).__name__}: {exc}"}
    tasks = [("scoreboard", provider.scoreboard), ("injuries", provider.injuries), ("news", provider.news)]
    tasks += [(f"{year}-{kind}", lambda year=year, kind=kind: history._download(kind, year)) for year, kind in jobs]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = dict(pool.map(lambda item: safe(*item), tasks))
    result["sources"] = {k: v.get("meta", v) for k, v in results.items()}
    for label, value in result["sources"].items():
        if value.get("error"):
            result["errors"].append({"source": label, "error": value["error"]})
    if injuries_due:
        result["injuries_attempted_at"] = datetime.now(timezone.utc).isoformat()
        _, injury = safe("dated_injuries", lambda: InjuryHistory(data / "nfl-injuries", history.path).refresh(seasons=(season,)))
        result["dated_injuries"] = {k: v for k, v in injury.items() if k in ("download_errors", "error", "generated_at")}
        result["errors"] += injury.get("download_errors", [])
        if injury.get("error"):
            result["errors"].append({"source": "dated_injuries", "error": injury["error"]})
    _, advanced = safe("advanced", lambda: AdvancedStore(data / "nfl-advanced", history.path).refresh(season, skip_unchanged=True))
    result["advanced"] = advanced
    if advanced.get("error"):
        result["errors"].append({"source": "advanced", "error": advanced["error"]})
    else:
        result["errors"] += [{"source": "advanced", "error": x["error"]} for x in advanced.get("data", {}).get("sources", []) if x.get("error")]
    _, opportunities = safe("opportunities", lambda: OpportunityStore(data / "nfl-opportunities", data / "nfl-advanced", history.path).refresh(season))
    result["opportunities"] = opportunities
    opportunity_error = opportunities.get("error") or opportunities.get("meta", {}).get("error")
    if opportunity_error:
        result["errors"].append({"source": "opportunities", "error": opportunity_error})
    result["reconciliation_needed"] = reconciliation_changed(history.path, read_json(overlay_path), seasons)
    if result["reconciliation_needed"]:
        _, correction = safe("reconciliation", lambda: reconcile(directory=history.path, output=overlay_path.parent, seasons=seasons, cache=cache))
        result["reconciliation"] = {k: correction.get(k) for k in ("summary", "error") if k in correction}
        if correction.get("error"):
            result["errors"].append({"source": "reconciliation", "error": correction["error"]})
    _, context = safe("pregame_context", lambda: capture_upcoming(cache, history.path, data / "nfl-live-context"))
    result["pregame_context"] = {k: context.get(k) for k in ("verified_games", "weather_forecasts", "error") if k in context}
    if context.get("error"):
        result["errors"].append({"source": "pregame_context", "error": context["error"]})
    else:
        for game_id, entry in context.get("entries", {}).items():
            if not entry.get("verified_pre_start"):
                result["errors"].append({"source": "pregame_context", "game_id": game_id, "error": entry.get("error") or "Pregame status, kickoff or teams could not be verified"})
    _, hist_wx = safe(
        "historical_weather",
        lambda: refresh_historical_weather(history.path, data / "nfl-weather" / "historical_weather.json", seasons=seasons),
    )
    result["historical_weather"] = {
        k: hist_wx.get(k) for k in ("games_cached", "newly_fetched", "errors", "error") if k in hist_wx
    }
    if hist_wx.get("error"):
        result["errors"].append({"source": "historical_weather", "error": hist_wx["error"]})
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    result["notice"] = "Free-source refresh only. Frozen model choices are not tuned or promoted by this job."
    state_path.parent.mkdir(parents=True, exist_ok=True)
    atomic(state_path, json.dumps(result, indent=2, allow_nan=False).encode())
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    print(json.dumps(refresh_sources(dry_run=args.dry_run), indent=2))
