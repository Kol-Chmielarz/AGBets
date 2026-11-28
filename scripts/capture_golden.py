"""Capture golden numerical outputs from the unmodified CourtSide NBA codebase.

Run once before modifying nba/ so tests/test_golden.py can pin exact outputs
without needing data/ in CI.
"""
import json
from collections import defaultdict
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nba.analytics import analyze
from nba.context_experiment import load_indexes, make_features, predict_bundle
from nba.context_history import build_context_index
from nba.game_experiment import TARGETS, build_examples as build_game_examples, predict_model
from nba.injury_history import build_injury_index
from nba.models import CANDIDATES, market_probabilities, predict

LINES = (0.5, 1.5, 2.5, 3.5, 4.5)


def main():
    broad = json.loads((ROOT / "data/history/nba_players_broad.json").read_text())
    by_player = defaultdict(list)
    for row in broad["rows"]:
        if str(row.get("season")) == "2026":
            by_player[str(row["playerId"])].append(row)

    eligible_ids = sorted(pid for pid, rows in by_player.items() if len(rows) >= 25)[:30]
    base_cases = []
    context_inputs = []
    for pid in eligible_ids:
        ordered = sorted(by_player[pid], key=lambda r: (str(r["date"]), str(r["id"])))
        history = ordered[:24]
        target = ordered[24]
        if len(context_inputs) < 20:
            context_inputs.append((history, target))
        candidate_outputs = {}
        for cfg in CANDIDATES:
            pred = predict(history, cfg)
            probs = {str(line): market_probabilities(pred, line) for line in LINES}
            candidate_outputs[cfg.id] = {"prediction": pred, "probabilities": probs}
        analyzed = analyze(history, 2.5, -110)
        analyzed.pop("eligibleGames", None)
        base_cases.append({
            "playerId": pid,
            "history": history,
            "candidates": candidate_outputs,
            "analyze": analyzed,
        })

    team_context_raw = json.loads((ROOT / "data/history/team_context.json").read_text())
    injuries_raw = json.loads((ROOT / "data/injuries/nba_injuries.json").read_text())

    ctx_bundle = json.loads((ROOT / "data/experiments/context-v2/selected-model.json").read_text())
    ctx_index, inj_index = load_indexes(
        ROOT / "data/history/team_context.json",
        ROOT / "data/injuries/nba_injuries.json",
    )
    context_cases = []
    for history, target in context_inputs:
        ex = make_features(history, target, ctx_index, inj_index)
        if ex is None:
            continue
        slim_ex = {
            "features": ex["features"],
            "baseline": ex["baseline"],
            "featureThroughDate": ex["featureThroughDate"],
        }
        context_cases.append({
            "playerId": str(target["playerId"]),
            "gameId": str(target["id"]),
            "example": slim_ex,
            "prediction": predict_bundle(ctx_bundle, slim_ex),
        })

    game_bundle = json.loads((ROOT / "data/experiments/game-v1/selected-models.json").read_text())
    game_ctx = build_context_index(team_context_raw)
    game_inj = build_injury_index(injuries_raw)
    game_examples = build_game_examples(team_context_raw, game_ctx, game_inj)[:20]
    game_cases = []
    for ex in game_examples:
        slim_ex = {
            "id": ex["id"],
            "day": ex["day"],
            "features": ex["features"],
            "rawMargin": ex["rawMargin"],
            "rawTotal": ex["rawTotal"],
        }
        preds = {target: predict_model(game_bundle["models"][target], slim_ex) for target in TARGETS}
        game_cases.append({"example": slim_ex, "predictions": preds})

    out_path = ROOT / "tests/fixtures/golden.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "lines": list(LINES),
        "baseCases": base_cases,
        "contextV2": {
            "bundle": ctx_bundle,
            "cases": context_cases,
        },
        "gameV1": {
            "bundle": game_bundle,
            "cases": game_cases,
        },
    }
    out_path.write_text(json.dumps(payload, separators=(",", ":"), allow_nan=False))
    size_mb = out_path.stat().st_size / (1024 * 1024)
    print(f"Wrote {out_path} ({size_mb:.2f} MB): {len(base_cases)} base, {len(context_cases)} context-v2, {len(game_cases)} game-v1")


if __name__ == "__main__":
    main()
