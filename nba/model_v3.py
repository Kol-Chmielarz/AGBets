"""Model v3 experiment: multi-season decayed priors for attempt rate and 3P% + EWMA minutes.

Research-only evaluation on data/history/nba_players_broad.json.
Does not modify active production predictions or UI.
"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
from itertools import groupby
import json
from pathlib import Path

from nba.backtest import (
    DIAGNOSTIC_LINES,
    metrics,
    normalize_rows,
    paired_date_bootstrap,
    scored_record,
)
from nba.history import atomic_json
from nba.models import ORIGINAL_ID, predict as base_predict

ROOT = Path(__file__).resolve().parents[1]
M0_GRID = (0.0, 150.0, 400.0)
P0_GRID = (100.0, 250.0, 500.0)
DIST_GRID = (5, 10, 20, "poisson")
HALF_LIFE = 5.0
PRIOR_CENTER = 0.36
PRIOR_STRENGTH = 100.0


def ewma_minutes(history_desc, half_life=HALF_LIFE):
    """EWMA over current-season appearances sorted most-recent-first (weight 1 for latest)."""
    if not history_desc:
        raise ValueError("At least one appearance is required for EWMA minutes.")
    weights = [0.5 ** (i / half_life) for i in range(len(history_desc))]
    return sum(w * row["minutes"] for w, row in zip(weights, history_desc)) / sum(weights)


def prior_season_stats(prior_by_season, target_season):
    """Aggregate weighted prior-season sums (s-1 weight 1.0, s-2 weight 0.5)."""
    weighted_min = 0.0
    weighted_fg3a = 0.0
    weighted_fg3m = 0.0
    for offset, weight in ((1, 1.0), (2, 0.5)):
        rows = prior_by_season.get(target_season - offset) or []
        if not rows:
            continue
        weighted_min += weight * sum(r["minutes"] for r in rows)
        weighted_fg3a += weight * sum(r["fg3a"] for r in rows)
        weighted_fg3m += weight * sum(r["fg3m"] for r in rows)
    prior_rate = (weighted_fg3a / weighted_min) if weighted_min > 0 else None
    if weighted_fg3a > 0:
        prior_center = (weighted_fg3m + PRIOR_CENTER * PRIOR_STRENGTH) / (weighted_fg3a + PRIOR_STRENGTH)
    else:
        prior_center = PRIOR_CENTER
    return {
        "hasPriorSeason": weighted_min > 0,
        "priorRate": prior_rate,
        "priorCenter": prior_center,
        "weightedMinutes": weighted_min,
        "weightedAttempts": weighted_fg3a,
        "weightedMakes": weighted_fg3m,
    }


def predict_v3_from_stats(stats, m0=150.0, p0=250.0, dist=10):
    """Compute a v3 prediction dictionary from precomputed sufficient statistics."""
    mins = stats["ewmaMinutes"]
    if stats["priorRate"] is not None and (stats["minCur"] + m0) > 0:
        rate = (stats["aCur"] + m0 * stats["priorRate"]) / (stats["minCur"] + m0)
    else:
        rate = stats["aCur"] / stats["minCur"]
    pct = (stats["seasonMakes"] + p0 * stats["priorCenter"]) / (stats["seasonAttempts"] + p0)
    mean = mins * rate * pct
    distribution = "poisson" if dist == "poisson" else "negative_binomial"
    dispersion = None if dist == "poisson" else float(dist)
    return {
        "modelId": f"v3_m{int(m0)}_p{int(p0)}_{'pois' if dist == 'poisson' else f'nb{int(dist)}'}",
        "label": "Model v3 multi-season prior",
        "expectedMinutes": mins,
        "attemptsPerMinute": rate,
        "shootingPct": pct,
        "expectedThrees": mean,
        "distribution": distribution,
        "dispersion": dispersion,
    }


def predict_v3(history, prior_by_season, target_season, m0=150.0, p0=250.0, dist=10):
    """Predict 3PM from current-season history (<5 returns None) and prior-season map."""
    if len(history) < 5:
        return None
    desc = sorted(history, key=lambda r: (str(r.get("day") or r.get("date")), str(r.get("id") or "")), reverse=True)
    recent20 = desc[:20]
    prior = prior_season_stats(prior_by_season, int(target_season))
    stats = {
        "ewmaMinutes": ewma_minutes(desc),
        "aCur": sum(r["fg3a"] for r in recent20),
        "minCur": sum(r["minutes"] for r in recent20),
        "seasonMakes": sum(r["fg3m"] for r in desc),
        "seasonAttempts": sum(r["fg3a"] for r in desc),
        "priorRate": prior["priorRate"],
        "priorCenter": prior["priorCenter"],
    }
    return predict_v3_from_stats(stats, m0=m0, p0=p0, dist=dist)


def build_examples(dataset_path=None):
    path = Path(dataset_path or ROOT / "data/history/nba_players_broad.json")
    dataset = json.loads(path.read_text())
    rows, excluded = normalize_rows(dataset, "9999-12-31")
    by_player_season = defaultdict(list)
    for row in rows:
        by_player_season[(row["playerId"], row["season"])].append(row)

    # Pre-index complete prior seasons per player (season s-1, s-2 are strictly prior seasons).
    prior_cache = {}
    seasons_by_player = defaultdict(dict)
    for (pid, season), s_rows in by_player_season.items():
        seasons_by_player[pid][season] = s_rows

    histories = defaultdict(list)
    splits = {"selection": [], "evaluation": [], "audit": []}
    for day, day_group in groupby(rows, key=lambda r: r["day"]):
        batch = list(day_group)
        for row in batch:
            season = row["season"]
            pid = row["playerId"]
            hist = histories[(pid, season)]
            if len(hist) >= 5:
                split_name = None
                if season == 2026 and day < "2026-02-01":
                    split_name = "selection"
                elif season == 2026 and "2026-02-01" <= day < "2026-07-01":
                    split_name = "evaluation"
                elif season == 2027:
                    split_name = "audit"
                if split_name is not None:
                    orig = base_predict(hist, ORIGINAL_ID)
                    nb10 = base_predict(hist, "opportunity_nb10")
                    if orig is not None and nb10 is not None:
                        desc = sorted(hist, key=lambda r: (r["day"], r["id"]), reverse=True)
                        recent20 = desc[:20]
                        key = (pid, season)
                        if key not in prior_cache:
                            prior_cache[key] = prior_season_stats(seasons_by_player[pid], season)
                        prior = prior_cache[key]
                        stats = {
                            "ewmaMinutes": ewma_minutes(desc),
                            "aCur": sum(r["fg3a"] for r in recent20),
                            "minCur": sum(r["minutes"] for r in recent20),
                            "seasonMakes": sum(r["fg3m"] for r in desc),
                            "seasonAttempts": sum(r["fg3a"] for r in desc),
                            "priorRate": prior["priorRate"],
                            "priorCenter": prior["priorCenter"],
                            "hasPriorSeason": prior["hasPriorSeason"],
                        }
                        splits[split_name].append({
                            "id": row["id"],
                            "day": day,
                            "playerId": pid,
                            "season": season,
                            "actual": int(row["fg3m"]),
                            "historyAppearances": len(hist),
                            "stats": stats,
                            "orig": orig,
                            "nb10": nb10,
                        })
        for row in batch:
            histories[(row["playerId"], row["season"])].append(row)
    return splits, excluded


def _evaluate_split(examples, m0, p0, dist):
    v3_scores, orig_scores, nb10_scores = [], [], []
    for ex in examples:
        v3_pred = predict_v3_from_stats(ex["stats"], m0=m0, p0=p0, dist=dist)
        v3_scores.append(scored_record(ex, v3_pred))
        orig_scores.append(scored_record(ex, ex["orig"]))
        nb10_scores.append(scored_record(ex, ex["nb10"]))
    return v3_scores, orig_scores, nb10_scores


def run(dataset_path=None, output_dir=None):
    splits, excluded = build_examples(dataset_path)
    out = Path(output_dir or ROOT / "data/experiments/model-v3")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    archive = out / "runs" / run_id

    grid = [(m0, p0, dist) for m0 in M0_GRID for p0 in P0_GRID for dist in DIST_GRID]
    trials = []
    sel_examples = splits["selection"]
    for m0, p0, dist in grid:
        sel_v3 = [scored_record(ex, predict_v3_from_stats(ex["stats"], m0=m0, p0=p0, dist=dist)) for ex in sel_examples]
        m = metrics(sel_v3)
        trials.append({
            "id": predict_v3_from_stats(sel_examples[0]["stats"], m0, p0, dist)["modelId"],
            "m0": m0,
            "p0": p0,
            "dist": dist,
            "brier": m["brier"],
            "logLoss": m["logLoss"],
            "mae": m["mae"],
        })
    trials.sort(key=lambda t: (t["brier"], t["logLoss"]))
    winner = trials[0]

    audit_first15 = [ex for ex in splits["audit"] if ex["historyAppearances"] < 15]
    eval_splits = {
        "selection": splits["selection"],
        "evaluation": splits["evaluation"],
        "audit": splits["audit"],
        "audit_first15": audit_first15,
    }

    split_reports = {}
    for name, examples in eval_splits.items():
        v3_scores, orig_scores, nb10_scores = _evaluate_split(examples, winner["m0"], winner["p0"], winner["dist"])
        split_reports[name] = {
            "appearances": len(examples),
            "priorSeasonCoverage": sum(1 for ex in examples if ex["stats"]["hasPriorSeason"]),
            "v3": metrics(v3_scores),
            "original": metrics(orig_scores),
            "nb10": metrics(nb10_scores),
            "v3VsOriginal": paired_date_bootstrap(orig_scores, v3_scores),
            "v3VsNb10": paired_date_bootstrap(nb10_scores, v3_scores),
        }

    report = {
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "runId": run_id,
        "dataset": str(dataset_path or ROOT / "data/history/nba_players_broad.json"),
        "excluded": excluded,
        "diagnosticLines": list(DIAGNOSTIC_LINES),
        "exposureNote": "Splits use previously exposed historical dates for exploratory research only; no active model or UI change.",
        "gridSize": len(grid),
        "selected": winner,
        "top5Trials": trials[:5],
        "splits": split_reports,
    }
    atomic_json(archive / "report.json", report)
    atomic_json(out / "latest.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", default=None)
    parser.add_argument("--output-dir", default=None)
    args = parser.parse_args()
    report = run(args.data, args.output_dir)
    print(json.dumps({
        "runId": report["runId"],
        "selected": report["selected"],
        "summary": {
            name: {
                "appearances": data["appearances"],
                "priorCoverage": data["priorSeasonCoverage"],
                "origBrier": data["original"]["brier"],
                "nb10Brier": data["nb10"]["brier"],
                "v3Brier": data["v3"]["brier"],
                "v3VsOrigCI95": data["v3VsOriginal"]["improvementCI95"],
            }
            for name, data in report["splits"].items()
        },
    }, indent=2))


if __name__ == "__main__":
    main()
