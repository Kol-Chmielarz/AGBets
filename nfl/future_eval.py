"""Register a fixed future period; count at most one pregame pair per target."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

from nfl.advanced import atomic
from nfl.injury_history import kickoff


def register(games, baseline_hash, candidate_hash, path, now=None):
    path = Path(path)
    if path.exists():
        return json.loads(path.read_text())
    now = now or datetime.now(timezone.utc)
    weeks = {}
    for game in games.values():
        start = kickoff(game)
        if game.get("game_type") == "REG" and start:
            weeks.setdefault((int(game["season"]), int(game["week"])), []).append(game)
    complete_future_weeks = sorted((key for key, group in weeks.items() if min(kickoff(g) for g in group) > now), key=lambda key: min(kickoff(g) for g in weeks[key]))[:4]
    if len(complete_future_weeks) != 4:
        raise ValueError("Four fully future regular-season weeks are required to register this protocol")
    selected = [g for key in complete_future_weeks for g in weeks[key]]
    result = {"version": 1, "registered_at": now.isoformat(), "baseline_hash": baseline_hash, "candidate_hash": candidate_hash,
              "weeks": [{"season": season, "week": week} for season, week in complete_future_weeks],
              "game_ids": sorted(g["game_id"] for g in selected), "horizon": "6-24h", "latest_per_target": True,
              "last_scheduled_kickoff": max(kickoff(g) for g in selected).isoformat(),
              "minimum_player_game_markets": {"completions": 60, "passing_yards": 60, "rushing_yards": 100, "receptions": 200, "receiving_yards": 200},
              "minimum_unique_games_per_market": 40,
              "primary_metric": "Paired MAE change, candidate minus five-game mean; lower is better.",
              "rule": "Use only the latest matched snapshot pair in the 6-24h pregame bucket for each player/game/market. Explicit completed outcomes only. No automatic promotion; thresholds permit review, not a significance or profitability claim.",
              "evaluation_code_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic(path, json.dumps(result, indent=2, allow_nan=False).encode())
    return result


def evaluate(journal, protocol):
    comparison = journal.compare_models(protocol["baseline_hash"], protocol["candidate_hash"], horizon=protocol["horizon"],
                                        latest_per_target=True, game_ids=set(protocol["game_ids"]))
    minimums = protocol["minimum_player_game_markets"]
    coverage = {market: {"pairs": comparison["markets"].get(market, {}).get("model_b", {}).get("n", 0),
                         "required_pairs": minimum, "unique_games": comparison["markets"].get(market, {}).get("unique_games", 0)}
                for market, minimum in minimums.items()}
    for value in coverage.values():
        value["enough_for_review"] = value["pairs"] >= value["required_pairs"] and value["unique_games"] >= protocol["minimum_unique_games_per_market"]
    scheduled_end = datetime.fromisoformat(protocol["last_scheduled_kickoff"]) + timedelta(hours=12)
    return {"protocol": protocol, "comparison": comparison, "coverage": coverage,
            "scheduled_period_elapsed": journal.now() >= scheduled_end,
            "automatic_promotion": False,
            "notice": "The period and snapshot horizon were fixed before these games. Each player/game/market counts once. Schedule delays, missing outcomes and correlated games still require review."}
