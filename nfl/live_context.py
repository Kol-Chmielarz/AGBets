"""Archive upcoming-game status and weather as actually observed before kickoff."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

from nfl.advanced import atomic
from nfl.environment import game_weather
from nfl.injury_history import kickoff
from nfl.model_v2 import team_key
from nfl.paper import canonical, timestamp
from nfl.providers import NFLProvider


def valid_confirmation(game, entry, now):
    """A fresh matching pre-start observation is needed for new paper forecasts."""
    if not entry or entry.get("game_id") != game.get("game_id") or entry.get("espn_event_id") != str(game.get("espn")):
        return False
    try:
        observed = timestamp(entry["observed_at"])
        fetched = timestamp(entry["summary_meta"]["fetched_at"])
        confirmed = timestamp(entry["kickoff"])
        expected = kickoff(game)
        return (expected is not None and confirmed == expected and confirmed > now
                and timedelta(0) <= now - observed < timedelta(hours=1)
                and timedelta(0) <= now - fetched < timedelta(hours=1)
                and not entry["summary_meta"].get("stale") and entry.get("status_state") == "pre"
                and entry.get("completed") is False and entry.get("home_team") == game.get("home_team")
                and entry.get("away_team") == game.get("away_team"))
    except (KeyError, TypeError, ValueError):
        return False


def capture_upcoming(cache, history_dir, output, days=7):
    now = datetime.now(timezone.utc)
    games = {}
    for path in Path(history_dir).glob("*-schedules.csv"):
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for game in csv.DictReader(handle):
                start = kickoff(game)
                if game.get("game_type") == "REG" and start and now < start <= now + timedelta(days=days) and game.get("espn"):
                    games[game["game_id"]] = game
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    provider = NFLProvider(cache)
    def capture(game):
        try:
            summary = provider.game(str(game["espn"]))
            event = summary["data"]["event"]
            weather = game_weather(cache, event)
            entry = {"game_id": game["game_id"], "espn_event_id": event.get("id"),
                     "observed_at": datetime.now(timezone.utc).isoformat(), "kickoff": event.get("date"),
                     "scheduled_kickoff": kickoff(game).isoformat(), "status_state": event.get("status_state"),
                     "completed": event.get("completed"), "home_team": team_key((event.get("home") or {}).get("abbreviation")),
                     "away_team": team_key((event.get("away") or {}).get("abbreviation")), "summary_meta": summary["meta"],
                     "venue": event.get("venue"), "weather": weather,
                     "notice": "Observed context for future research. Weather is not currently a fitted forecast feature."}
            raw = canonical(entry).encode()
            digest = hashlib.sha256(raw).hexdigest()
            path = output / f"{game['game_id']}-{digest}.json"
            if not path.exists():
                atomic(path, raw)
            return game["game_id"], {**entry, "path": str(path.resolve()), "sha256": digest,
                                     "verified_pre_start": valid_confirmation(game, entry, datetime.now(timezone.utc))}
        except Exception as exc:
            return game["game_id"], {"game_id": game["game_id"], "error": f"{type(exc).__name__}: {exc}", "verified_pre_start": False}
    with ThreadPoolExecutor(max_workers=4) as pool:
        entries = dict(pool.map(capture, games.values()))
    report = {"observed_at": datetime.now(timezone.utc).isoformat(), "entries": entries,
              "verified_games": sum(v.get("verified_pre_start") is True for v in entries.values()),
              "weather_forecasts": sum(bool(v.get("weather", {}).get("data", {}).get("forecast")) for v in entries.values())}
    atomic(output / "index.json", json.dumps(report, indent=2, allow_nan=False).encode())
    return report
