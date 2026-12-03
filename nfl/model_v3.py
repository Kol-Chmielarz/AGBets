"""NFL Model v3: Vegas lines, roof/dome, QB continuity, and calibrated Over/Under probabilities.

Walk-forward comparison against V2 on identical player-game rows.
V2 artifacts in data/nfl-model-v2/ remain untouched.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import statistics

from nfl.analytics import american_to_decimal, implied_probability, no_vig_probabilities
from nfl.environment import classify_roof
from nfl.model import SPECS, game_day, num
from nfl.model_v2 import (
    ADVANCED,
    CORE,
    DEFENSE,
    MARKETS,
    ROOT,
    WORKLOAD,
    RidgeAccumulator,
    build_examples,
    live_as_of,
    load_dataset,
    paired_week_bootstrap,
    predict,
    recorded_team_totals,
    score,
    team_key,
    build_features,
)

VERSION = "nfl-env-v3.0"
ALPHAS = (0.03, 0.3, 3.0, 15.0, 50.0)
ENV_FEATURES = (
    "vegas_total",
    "vegas_team_spread",
    "vegas_implied_team_total",
    "vegas_implied_opp_total",
    "vegas_abs_spread",
    "is_indoor",
    "is_div_game",
    "qb_changed",
    "pass_script",
)
V2_SELECTED_BLOCKS = {
    "completions": CORE + DEFENSE,
    "passing_yards": CORE + WORKLOAD + DEFENSE,
    "rushing_yards": CORE + WORKLOAD + DEFENSE,
    "receptions": CORE + WORKLOAD,
    "receiving_yards": CORE + WORKLOAD,
}
V2_FROZEN_METHODS = {
    "completions": ("defense", 0.03),
    "passing_yards": ("workload_defense", 3.0),
    "rushing_yards": ("workload_defense", 3.0),
    "receptions": ("workload", 0.03),
    "receiving_yards": ("workload", 0.03),
}


def build_qb_history(games):
    """Map (event_id, team) -> qb_changed (1.0/0.0/None) strictly from prior regular-season games."""
    team_games = defaultdict(list)
    for g in (games or {}).values():
        if g.get("game_type") != "REG":
            continue
        day = game_day(g.get("gameday"))
        if day is None:
            continue
        home, away = team_key(g.get("home_team")), team_key(g.get("away_team"))
        team_games[home].append((day, g["game_id"], g.get("home_qb_id") or None))
        team_games[away].append((day, g["game_id"], g.get("away_qb_id") or None))

    qb_changed_map = {}
    for team, entries in team_games.items():
        entries.sort(key=lambda item: (item[0], item[1]))
        last_qb = None
        for _, gid, qb_id in entries:
            if qb_id and last_qb:
                qb_changed_map[(gid, team)] = float(qb_id != last_qb)
            else:
                qb_changed_map[(gid, team)] = None
            if qb_id:
                last_qb = qb_id
    return qb_changed_map


def env_features_for_game(game, team, qb_changed=None):
    """Strictly pregame schedule/Vegas/roof/QB-continuity features."""
    if not game:
        return {k: None for k in ENV_FEATURES}
    team = team_key(team)
    is_home = team == team_key(game.get("home_team"))
    total_line = num(game.get("total_line"))
    # In nflverse schedules.csv, positive spread_line = home team favored by X points.
    raw_spread = num(game.get("spread_line"))
    team_spread = (-raw_spread if is_home else raw_spread) if raw_spread is not None else None
    imp_own = (total_line - team_spread) / 2.0 if (total_line is not None and team_spread is not None) else None
    imp_opp = (total_line + team_spread) / 2.0 if (total_line is not None and team_spread is not None) else None
    roof_raw = str(game.get("roof") or "").strip().lower()
    if roof_raw in {"dome", "closed"}:
        is_indoor = 1.0
    elif roof_raw in {"outdoors", "open"}:
        is_indoor = 0.0
    else:
        inferred = classify_roof({"fullName": game.get("stadium")}, game.get("home_team"))
        is_indoor = 1.0 if inferred == "dome" else 0.0 if inferred == "outdoors" else None
    div_raw = str(game.get("div_game") or "").strip()
    is_div = 1.0 if div_raw == "1" else 0.0 if div_raw == "0" else None
    pass_script = (team_spread * total_line / 45.0) if (team_spread is not None and total_line is not None) else None
    return {
        "vegas_total": total_line,
        "vegas_team_spread": team_spread,
        "vegas_implied_team_total": imp_own,
        "vegas_implied_opp_total": imp_opp,
        "vegas_abs_spread": abs(team_spread) if team_spread is not None else None,
        "is_indoor": is_indoor,
        "is_div_game": is_div,
        "qb_changed": qb_changed,
        "pass_script": pass_script,
    }


def augment_examples(examples, games, qb_changed_map=None):
    qb_map = qb_changed_map if qb_changed_map is not None else build_qb_history(games)
    for ex in examples:
        gid = ex.get("event_id")
        team = team_key(ex.get("team"))
        game = games.get(gid)
        env = env_features_for_game(game, team, qb_map.get((gid, team)))
        ex["features"] = {**ex["features"], **env}
    return examples


def prop_probabilities(mean_val, line, residuals):
    """Calibrated Over/Under/Push probabilities from empirical out-of-fold residuals."""
    mean_f = num(mean_val)
    line_f = num(line)
    if mean_f is None or line_f is None:
        raise ValueError("Mean and line must be finite numbers.")
    if not residuals:
        raise ValueError("At least one residual is required for empirical probability estimation.")
    over = under = push = 0
    for r in residuals:
        outcome = max(0, round(mean_f + r))
        if outcome > line_f:
            over += 1
        elif outcome < line_f:
            under += 1
        else:
            push += 1
    n = len(residuals)
    return {
        "over_probability": over / n,
        "under_probability": under / n,
        "push_probability": push / n,
        "n_residuals": n,
    }


def v3_candidate_blocks(market, injury_names=(), has_advanced=False):
    v2_base = V2_SELECTED_BLOCKS[market]
    blocks = {
        "v2_selected": v2_base,
        "v2_plus_env": v2_base + ENV_FEATURES,
        "workload_defense_env": CORE + WORKLOAD + DEFENSE + ENV_FEATURES,
    }
    if has_advanced:
        blocks["all_env"] = CORE + WORKLOAD + DEFENSE + tuple(injury_names) + ADVANCED + ENV_FEATURES
    return blocks


def evaluate_walk_forward_v3(examples, alphas=ALPHAS):
    injury_names = sorted({k for row in examples for k in row["features"] if k.startswith("inj_")})
    has_advanced = any(any(k.startswith("advanced_") for k in r["features"]) for r in examples)
    blocks_by_market = {m: v3_candidate_blocks(m, injury_names, has_advanced) for m in MARKETS}
    pools = {(m, b): RidgeAccumulator(names) for m, blks in blocks_by_market.items() for b, names in blks.items()}
    v2_pools = {m: RidgeAccumulator(V2_SELECTED_BLOCKS[m]) for m in MARKETS}

    by_week = defaultdict(list)
    for row in examples:
        by_week[(row["season"], row["week"])].append(row)

    predictions = []
    for week in sorted(by_week):
        current = sorted(by_week[week], key=lambda r: r["date"])
        first_date = min(r["date"] for r in current)
        models = {(m, b, a): pool.fit(a) for (m, b), pool in pools.items() for a in alphas}
        v2_models = {m: pool.fit(V2_FROZEN_METHODS[m][1]) for m, pool in v2_pools.items()}
        for row in current:
            market, features = row["market"], row["features"]
            candidates = {"mean_last5": row["baseline"], "weighted": row["weighted_baseline"]}
            v2_m = v2_models[market]
            candidates["v2_control"] = max(0.0, features["base"] + predict(v2_m, features))
            if v2_m and v2_m["trained_through"] >= first_date:
                raise AssertionError("V2 control training reached target week")
            for block in blocks_by_market[market]:
                for alpha in alphas:
                    model = models[(market, block, alpha)]
                    if model and model["trained_through"] >= first_date:
                        raise AssertionError("Model training reached target week")
                    candidates[f"{block}@{alpha}"] = max(0.0, features["base"] + predict(model, features))
            predictions.append({**row, "predictions": candidates})
        for row in current:
            market = row["market"]
            residual_target = row["actual"] - row["features"]["base"]
            v2_pools[market].add(row["features"], residual_target, row["date"])
            for block in blocks_by_market[market]:
                pools[(market, block)].add(row["features"], residual_target, row["date"])
    return predictions, pools, v2_pools, blocks_by_market


def _score_probabilities(rows, v3_method, v3_res, v2_res):
    sigma = statistics.pstdev(v2_res) if len(v2_res) > 1 else 1.0
    v3_brier, v2_brier, v3_ll, v2_ll = [], [], [], []
    bins = [{"lower": i / 5, "upper": (i + 1) / 5, "n": 0, "p_sum": 0.0, "y_sum": 0.0} for i in range(5)]
    for row in rows:
        v2_mean = row["predictions"]["v2_control"]
        v3_mean = row["predictions"][v3_method]
        actual = row["actual"]
        thresholds = sorted({
            max(0.5, round(v2_mean - 0.5 * sigma) + 0.5),
            max(0.5, round(v2_mean) + 0.5),
            max(0.5, round(v2_mean + 0.5 * sigma) + 0.5),
        })
        for line in thresholds:
            y = 1.0 if actual > line else 0.0
            p3 = max(1e-6, min(1 - 1e-6, prop_probabilities(v3_mean, line, v3_res)["over_probability"]))
            p2 = max(1e-6, min(1 - 1e-6, prop_probabilities(v2_mean, line, v2_res)["over_probability"]))
            v3_brier.append((p3 - y) ** 2)
            v2_brier.append((p2 - y) ** 2)
            v3_ll.append(-(y * math.log(p3) + (1 - y) * math.log(1 - p3)))
            v2_ll.append(-(y * math.log(p2) + (1 - y) * math.log(1 - p2)))
            b = bins[min(4, max(0, int(p3 * 5)))]
            b["n"] += 1
            b["p_sum"] += p3
            b["y_sum"] += y
    return {
        "thresholdsScored": len(v3_brier),
        "v3Brier": statistics.fmean(v3_brier) if v3_brier else None,
        "v2Brier": statistics.fmean(v2_brier) if v2_brier else None,
        "v3LogLoss": statistics.fmean(v3_ll) if v3_ll else None,
        "v2LogLoss": statistics.fmean(v2_ll) if v2_ll else None,
        "v3Calibration5Bin": [
            {
                "range": f"{b['lower']:.1f}-{b['upper']:.1f}",
                "n": b["n"],
                "predicted": b["p_sum"] / b["n"] if b["n"] else None,
                "observed": b["y_sum"] / b["n"] if b["n"] else None,
            }
            for b in bins
        ],
    }


def _atomic_write(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def run(data_dir=None, overlay_path=None, out_dir=None, as_of=None):
    data_dir = Path(data_dir or ROOT / "data" / "nfl-history")
    overlay_path = Path(overlay_path or ROOT / "data" / "nfl-reconciliation" / "overlay.json")
    out_dir = Path(out_dir or ROOT / "data" / "nfl-model-v3")
    dataset = load_dataset(data_dir, overlay_path=overlay_path if overlay_path.exists() else None, as_of=as_of)
    qb_map = build_qb_history(dataset["games"])
    examples = augment_examples(build_examples(dataset), dataset["games"], qb_map)
    predictions, pools, v2_pools, blocks_by_market = evaluate_walk_forward_v3(examples)

    report_markets = {}
    model_markets = {}
    for market in MARKETS:
        rows = [r for r in predictions if r["market"] == market]
        dev = [r for r in rows if r["season"] == 2025 and r["week"] <= 12]
        val = [r for r in rows if r["season"] == 2025 and r["week"] >= 13]
        ref = [r for r in rows if r["season"] == 2026]
        if not dev:
            raise ValueError(f"No development rows for {market}")
        methods = sorted(set(m for r in dev for m in r["predictions"] if "@" in m))
        selected = min(methods, key=lambda m: (score(dev, m)["mae"], m))
        block_name, alpha_str = selected.split("@")
        alpha = float(alpha_str)

        dev_val_2025 = [r for r in rows if r["season"] == 2025]
        v3_res_2025 = [r["actual"] - r["predictions"][selected] for r in dev_val_2025]
        v2_res_2025 = [r["actual"] - r["predictions"]["v2_control"] for r in dev_val_2025]

        ablations = {}
        for block in blocks_by_market[market]:
            cands = [m for m in methods if m.startswith(block + "@")]
            best_b = min(cands, key=lambda m: (score(dev, m)["mae"], m))
            ablations[block] = {
                "method": best_b,
                "dev": score(dev, best_b),
                "val": score(val, best_b),
                "ref_2026": score(ref, best_b),
            }

        prob_eval = _score_probabilities(ref, selected, v3_res_2025, v2_res_2025)
        ref_base = score(ref, "mean_last5")
        ref_v2 = score(ref, "v2_control")
        ref_v3 = score(ref, selected)

        report_markets[market] = {
            "selectedMethod": selected,
            "v2ControlMethod": f"{V2_FROZEN_METHODS[market][0]}@{V2_FROZEN_METHODS[market][1]}",
            "dev": {"v2_control": score(dev, "v2_control"), "selected": score(dev, selected)},
            "val": {"v2_control": score(val, "v2_control"), "selected": score(val, selected)},
            "reference_2026": {
                "baseline_mean5": ref_base,
                "v2_control": ref_v2,
                "v3_selected": ref_v3,
                "v3VsBaselineMaePct": 100 * (ref_base["mae"] - ref_v3["mae"]) / ref_base["mae"] if ref_base["mae"] else None,
                "v3VsV2MaePct": 100 * (ref_v2["mae"] - ref_v3["mae"]) / ref_v2["mae"] if ref_v2["mae"] else None,
                "v3VsBaselineUncertainty": paired_week_bootstrap(ref, selected, baseline="mean_last5"),
                "v3VsV2Uncertainty": paired_week_bootstrap(ref, selected, baseline="v2_control"),
            },
            "probabilityCalibration_2026": prob_eval,
            "ablations": ablations,
        }

        fitted_reg = pools[(market, block_name)].fit(alpha)
        model_markets[market] = {
            "method": selected,
            "block": block_name,
            "alpha": alpha,
            "supported_positions": SPECS[market]["supported_positions"],
            "regression": fitted_reg,
            "residuals_2025": [round(float(x), 4) for x in v3_res_2025],
            "residual_sigma": statistics.pstdev(v3_res_2025) if len(v3_res_2025) > 1 else None,
        }

    now_iso = datetime.now(timezone.utc).isoformat()
    trained_through = max((m["regression"]["trained_through"] for m in model_markets.values() if m["regression"]), default=None)
    artifact = {
        "schema_version": 3,
        "model_version": VERSION,
        "fitted_at": now_iso,
        "trained_through": trained_through,
        "markets": model_markets,
    }
    report = {
        "created_at": now_iso,
        "model_version": VERSION,
        "trained_through": trained_through,
        "total_examples": len(examples),
        "markets": report_markets,
        "notes": [
            "Walk-forward evaluation uses expanding fits strictly before each target week; 2026 is an observed retrospective reference.",
            "Out-of-fold 2025 residuals calibrate Over/Under/Push probabilities without peeking at 2026 outcomes.",
            "Conditional on playing and continuing role; not a standalone betting guarantee.",
        ],
    }
    _atomic_write(out_dir / "model.json", artifact)
    _atomic_write(out_dir / "latest.json", report)
    return artifact, report


def forecast_v3(player_id, market, event_id, team=None, line=None, side="over", odds=None, opposite_odds=None,
                data_dir=None, model_path=None, overlay_path=None,
                dataset=None, artifact=None, totals=None, qb_map=None):
    """Live pregame research forecast using Model v3 + calibrated Over/Under/Push probabilities."""
    data_dir = Path(data_dir or ROOT / "data" / "nfl-history")
    overlay_path = Path(overlay_path or ROOT / "data" / "nfl-reconciliation" / "overlay.json")
    model_path = Path(model_path or ROOT / "data" / "nfl-model-v3" / "model.json")
    resp = {
        "available": False, "model_version": VERSION, "market": market, "mean": None,
        "notes": ["V3 research preview (Vegas lines, dome/roof, QB continuity); conditional on playing."],
    }
    if artifact is None:
        if not model_path.exists():
            resp["notes"].append("No fitted v3 artifact available.")
            return resp
        artifact = json.loads(model_path.read_text())
    cfg = artifact.get("markets", {}).get(market)
    if not cfg:
        resp["notes"].append("Unsupported V3 market.")
        return resp
    if dataset is None:
        dataset = load_dataset(data_dir, overlay_path=overlay_path if overlay_path.exists() else None)
    game = dataset["games"].get(str(event_id))
    if not game:
        matches = [g for g in dataset["games"].values() if str(g.get("espn")) == str(event_id)]
        game = matches[0] if len(matches) == 1 else None
    if not game:
        resp["notes"].append("Game not matched in nflverse schedule.")
        return resp
    if game_day(game["gameday"]) <= game_day(artifact["trained_through"]):
        resp["notes"].append("Withheld: model trained_through reaches this game date.")
        return resp
    roster = dataset["player_ids"].get(player_id, {})
    team = team_key(team or roster.get("team"))
    if team not in (game["home_team"], game["away_team"]):
        resp["notes"].append("Player team does not match this game.")
        return resp
    opponent = game["away_team"] if team == game["home_team"] else game["home_team"]
    target = {
        "player_id": player_id, "event_id": game["game_id"], "date": game["gameday"],
        "team": team, "opponent": opponent, "home": float(team == game["home_team"]),
        "as_of": live_as_of(game),
    }
    if totals is None:
        totals = recorded_team_totals(dataset["rows"], dataset["team_plays"])
    features, meta = build_features(
        [r for r in dataset["rows"] if r["player_id"] == player_id], target, market,
        [r for r in totals if r["team"] == team],
        [r for r in totals if r["opponent"] == opponent],
        totals, None, dataset.get("advanced"),
    )
    if features is None:
        resp["notes"].append(meta.get("reason", "Insufficient prior history."))
        return resp
    if qb_map is None:
        qb_map = build_qb_history(dataset["games"])
    env = env_features_for_game(game, team, qb_map.get((game["game_id"], team)))
    features.update(env)
    mean_est = max(0.0, features["base"] + predict(cfg["regression"], features))
    resp.update({
        "available": True,
        "method": cfg["method"],
        "trained_through": artifact["trained_through"],
        "feature_history_through": meta["last_history_date"],
        "mean": mean_est,
        "baseline_mean5": features["mean5"],
        "baseline_weighted": features["base"],
        "residual_sigma": cfg.get("residual_sigma"),
        "env_features": env,
    })
    if line is not None:
        side = str(side or "over").lower()
        if side not in {"over", "under"}:
            raise ValueError("Side must be over or under")
        probs = prop_probabilities(mean_est, line, cfg["residuals_2025"])
        p_side = probs["over_probability"] if side == "over" else probs["under_probability"]
        p_other = probs["under_probability"] if side == "over" else probs["over_probability"]
        settled = 1.0 - probs["push_probability"]
        p_no_push = (p_side / settled) if settled > 0 else None
        resp.update({
            "line": float(line),
            "side": side,
            **probs,
            "side_probability": p_side,
            "side_probability_no_push": p_no_push,
        })
        if odds is not None and str(odds).strip() != "":
            imp = implied_probability(odds)
            dec = american_to_decimal(odds)
            resp["break_even"] = imp
            resp["model_edge"] = (p_no_push - imp) if p_no_push is not None else None
            resp["expected_value"] = p_side * (dec - 1.0) - p_other
            if opposite_odds is not None and str(opposite_odds).strip() != "":
                over_o, under_o = (odds, opposite_odds) if side == "over" else (opposite_odds, odds)
                nv = no_vig_probabilities(over_o, under_o)
                resp["no_vig_probability"] = nv[side]
                resp["market_hold"] = nv["overround"]
                resp["model_vs_market"] = (p_no_push - nv[side]) if p_no_push is not None else None
    return resp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--as-of", default=None)
    args = parser.parse_args()
    _, report = run(as_of=args.as_of)
    summary = {
        m: {
            "selected": r["selectedMethod"],
            "n2026": r["reference_2026"]["v3_selected"]["n"],
            "baseMae": round(r["reference_2026"]["baseline_mean5"]["mae"], 3),
            "v2Mae": round(r["reference_2026"]["v2_control"]["mae"], 3),
            "v3Mae": round(r["reference_2026"]["v3_selected"]["mae"], 3),
            "v3VsV2Pct": round(r["reference_2026"]["v3VsV2MaePct"], 2),
            "v3VsV2CI": r["reference_2026"]["v3VsV2Uncertainty"]["relative_mae_improvement_pct_95"],
            "v2Brier": round(r["probabilityCalibration_2026"]["v2Brier"], 4),
            "v3Brier": round(r["probabilityCalibration_2026"]["v3Brier"], 4),
            "v2LogLoss": round(r["probabilityCalibration_2026"]["v2LogLoss"], 4),
            "v3LogLoss": round(r["probabilityCalibration_2026"]["v3LogLoss"], 4),
        }
        for m, r in report["markets"].items()
    }
    print(json.dumps({"trained_through": report["trained_through"], "markets": summary}, indent=2))


if __name__ == "__main__":
    main()
