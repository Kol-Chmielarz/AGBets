"""Recorded production allowed by opposing player position, before kickoff."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import statistics

from nfl.model import game_day, num
from nfl.model_v2 import load_dataset, team_key

ROOT = Path(__file__).resolve().parent.parent
POSITION_STATS = {
    "QB": ("completions", "passing_attempts", "passing_yards", "rushing_yards"),
    "RB": ("rushing_attempts", "rushing_yards", "targets", "receptions", "receiving_yards"),
    "WR": ("targets", "receptions", "receiving_yards"),
    "TE": ("targets", "receptions", "receiving_yards"),
}


def position_splits(rows, games, defense, before, window=5):
    defense, cutoff = team_key(defense), game_day(before)
    if cutoff is None or not 1 <= window <= 20:
        raise ValueError("A game-date cutoff and a window of one to twenty games are required")
    prior = [g for g in games.values() if g.get("game_type") == "REG" and defense in (g.get("home_team"), g.get("away_team"))
             and game_day(g.get("gameday")) and game_day(g["gameday"]) < cutoff
             and num(g.get("home_score")) is not None and num(g.get("away_score")) is not None]
    prior.sort(key=lambda g: (g["gameday"], g["game_id"]), reverse=True)
    prior = prior[:window]
    selected = {g["game_id"]: g for g in prior}
    groups = {}
    seen = set()
    ambiguous = set()
    # Duplicate identities are excluded in full rather than double counted.
    for row in rows:
        key = (row.get("event_id"), row.get("player_id"))
        if key in seen:
            ambiguous.add(key)
        seen.add(key)
    for row in rows:
        game = selected.get(row.get("event_id"))
        if not game or (row.get("event_id"), row.get("player_id")) in ambiguous:
            continue
        offense = game["away_team"] if defense == game["home_team"] else game["home_team"]
        position = "RB" if row.get("position") == "HB" else row.get("position")
        if team_key(row.get("team")) != offense or team_key(row.get("opponent")) != defense or position not in POSITION_STATS:
            continue
        groups.setdefault((game["game_id"], position), []).append(row)
    positions = {}
    for position, stats in POSITION_STATS.items():
        game_rows = []
        for game in prior:
            found = groups.get((game["game_id"], position), [])
            values, incomplete = {}, []
            for stat in stats:
                observations = [num(r.get("stats", {}).get(stat)) for r in found]
                known = [n for n in observations if n is not None]
                # Partial positional sums stay unknown, rather than understate allowed production.
                values[stat] = sum(known) if known and len(known) == len(observations) else None
                if not found or len(known) != len(observations):
                    incomplete.append(stat)
            game_rows.append({"game_id": game["game_id"], "date": game["gameday"],
                              "opponent": game["away_team"] if defense == game["home_team"] else game["home_team"],
                              "recorded_players": len(found), "verified_recovered_players": sum(bool(r.get("verified_overlay")) for r in found),
                              "stats": values, "missing_or_partial": incomplete})
        summary = {}
        for stat in stats:
            values = [r["stats"][stat] for r in game_rows if r["stats"][stat] is not None]
            summary[stat] = {"mean": statistics.fmean(values) if values else None, "games": len(values), "scheduled_games": len(prior)}
        positions[position] = {"games": game_rows, "summary": summary}
    return {"team": defense, "before": str(before), "window": window, "games": len(prior), "positions": positions,
            "notice": "Recorded opposing-position totals per game, not per player. Coverage gaps stay unknown; omitted source appearances can still affect coverage. Opponent quality, coverage assignments and scheme are not adjusted. This is descriptive context, not a fitted forecast adjustment."}


@lru_cache(maxsize=3)
def cached_dataset(directory, overlay, season, signature):
    return load_dataset(directory, overlay_path=overlay, seasons=(season,))


def defense_positions(team, season, before, data=None):
    data = Path(data or ROOT / "data")
    history, overlay = data / "nfl-history", data / "nfl-reconciliation" / "overlay.json"
    files = [history / f"{int(season)}-{kind}.csv" for kind in ("player_stats", "snap_counts", "rosters", "schedules")]
    if not all(p.exists() for p in files):
        return {"data": {"positions": {}, "games": 0}, "meta": {"available": False, "source": "nflverse", "notice": "Sync season history to view positional defense."}}
    if overlay.exists():
        files.append(overlay)
    signature = tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files)
    dataset = cached_dataset(str(history), str(overlay), int(season), signature)
    return {"data": position_splits(dataset["rows"], dataset["games"], team, before),
            "meta": {"available": True, "source": "nflverse + verified ESPN outcomes", "input_files": dataset["inputs"]}}
