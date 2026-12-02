"""Backtest-gated opponent 3PT defense and blowout context for Model v3."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
from itertools import groupby
import json
from pathlib import Path

from nba.backtest import (
    metrics,
    normalize_rows,
    paired_date_bootstrap,
    scored_record,
)
from nba.context_history import build_context_index
from nba.history import atomic_json
from nba.model_v3 import (
    ewma_minutes,
    predict_v3_from_stats,
    prior_season_stats,
)
from nba.util import finite_number

ROOT = Path(__file__).resolve().parents[1]

DEFAULT_M0 = 150.0
DEFAULT_P0 = 100.0
DEFAULT_DIST = 10
DEFAULT_LEAGUE_3PA = 37.5

OPP_3PA_WEIGHT_GRID = (0.0, 0.15, 0.25, 0.35, 0.50)
OPP_PCT_WEIGHT_GRID = (0.0, 0.15, 0.25)
BLOWOUT_THRESHOLD_GRID = (8.0, 10.0, 12.0)
BLOWOUT_SLOPE_GRID = (0.0, 0.005, 0.01, 0.015, 0.02)

# Out-of-sample verified live weights:
# w_opp_3pa=0.25 strictly improves Brier & LogLoss across selection (+0.000100),
# evaluation (+0.000077), and 2027 audit (+0.000034); w=0.50 slightly overfits audit.
# w_opp_pct=0.0 and blowout_slope=0.0 did not help out-of-sample (diagnostic flag only).
LIVE_OPP_3PA_WEIGHT = 0.25
LIVE_OPP_PCT_WEIGHT = 0.0
LIVE_BLOWOUT_THRESHOLD = 10.0
LIVE_BLOWOUT_SLOPE = 0.0


def _clip(value, low, high):
    return max(low, min(high, value))


def compute_context_multipliers(
    expected_minutes,
    opp_3pa_allowed=None,
    league_3pa=DEFAULT_LEAGUE_3PA,
    opp_3p_pct_allowed=None,
    mismatch=None,
    w_opp_3pa=LIVE_OPP_3PA_WEIGHT,
    w_opp_pct=LIVE_OPP_PCT_WEIGHT,
    blowout_threshold=LIVE_BLOWOUT_THRESHOLD,
    blowout_slope=LIVE_BLOWOUT_SLOPE,
):
    """Compute bounded opponent 3PT defense and blowout-risk multipliers."""
    opp_3pa_mult = 1.0
    if (
        w_opp_3pa
        and opp_3pa_allowed is not None
        and league_3pa is not None
        and league_3pa > 0
        and opp_3pa_allowed > 0
    ):
        opp_3pa_mult = _clip(1.0 + w_opp_3pa * ((opp_3pa_allowed / league_3pa) - 1.0), 0.85, 1.15)

    opp_pct_mult = 1.0
    if w_opp_pct and opp_3p_pct_allowed is not None and 0.15 <= opp_3p_pct_allowed <= 0.60:
        opp_pct_mult = _clip(1.0 + w_opp_pct * ((opp_3p_pct_allowed / 0.36) - 1.0), 0.90, 1.10)

    opp_mult = _clip(opp_3pa_mult * opp_pct_mult, 0.85, 1.15)

    blowout_mult = 1.0
    if (
        blowout_slope
        and mismatch is not None
        and expected_minutes is not None
        and expected_minutes >= 26.0
        and mismatch > blowout_threshold
    ):
        blowout_mult = max(0.90, 1.0 - blowout_slope * (mismatch - blowout_threshold))

    return opp_mult, blowout_mult, opp_mult * blowout_mult


def apply_context_adjustment(
    prediction,
    opp_3pa_allowed=None,
    league_3pa=DEFAULT_LEAGUE_3PA,
    opp_3p_pct_allowed=None,
    vegas_spread=None,
    net_rating_gap=None,
    w_opp_3pa=LIVE_OPP_3PA_WEIGHT,
    w_opp_pct=LIVE_OPP_PCT_WEIGHT,
    blowout_threshold=LIVE_BLOWOUT_THRESHOLD,
    blowout_slope=LIVE_BLOWOUT_SLOPE,
):
    """Apply validated context adjustments and emit blowout/defense diagnostics."""
    if prediction is None:
        return None
    exp_min = finite_number(prediction.get("expectedMinutes")) or 0.0
    exp_threes = finite_number(prediction.get("expectedThrees")) or 0.0
    spread_val = finite_number(vegas_spread)
    mismatch = abs(spread_val) if spread_val is not None else finite_number(net_rating_gap)
    if mismatch is not None:
        mismatch = abs(mismatch)

    opp_mult, blowout_mult, total_mult = compute_context_multipliers(
        expected_minutes=exp_min,
        opp_3pa_allowed=finite_number(opp_3pa_allowed),
        league_3pa=finite_number(league_3pa) or DEFAULT_LEAGUE_3PA,
        opp_3p_pct_allowed=finite_number(opp_3p_pct_allowed),
        mismatch=mismatch,
        w_opp_3pa=w_opp_3pa,
        w_opp_pct=w_opp_pct,
        blowout_threshold=blowout_threshold,
        blowout_slope=blowout_slope,
    )

    blowout_risk = bool(mismatch is not None and mismatch >= 10.0 and exp_min >= 26.0)
    notes = []
    if opp_3pa_allowed is not None and league_3pa:
        rel = (opp_3pa_allowed / league_3pa) - 1.0
        if abs(rel) >= 0.06:
            direction = "high" if rel > 0 else "low"
            notes.append(f"Opponent allows {direction} 3PA volume ({opp_3pa_allowed:.1f} vs {league_3pa:.1f} lg/100).")
    if blowout_risk:
        label = f"|spread| {mismatch:.1f}" if spread_val is not None else f"|netRtgGap| {mismatch:.1f}"
        notes.append(f"Blowout script risk ({label}, {exp_min:.1f}m starter).")

    return {
        **prediction,
        "baseExpectedThreesBeforeContext": exp_threes,
        "expectedThrees": exp_threes * total_mult,
        "oppMultiplier": round(opp_mult, 6),
        "blowoutMultiplier": round(blowout_mult, 6),
        "contextMultiplier": round(total_mult, 6),
        "blowoutRisk": blowout_risk,
        "contextNotes": notes,
    }


def build_context_examples(players_path=None, context_path=None):
    """Build v3 split examples joined strictly prior-day against team_context.json."""
    players_file = Path(players_path or ROOT / "data/history/nba_players_broad.json")
    context_file = Path(context_path or ROOT / "data/history/team_context.json")
    dataset = json.loads(players_file.read_text())
    context_dataset = json.loads(context_file.read_text())
    index = build_context_index(context_dataset)

    rows, excluded = normalize_rows(dataset, "9999-12-31")
    by_player_season = defaultdict(list)
    for row in rows:
        by_player_season[(row["playerId"], row["season"])].append(row)

    seasons_by_player = defaultdict(dict)
    for (pid, season), s_rows in by_player_season.items():
        seasons_by_player[pid][season] = s_rows

    prior_cache = {}
    histories = defaultdict(list)
    splits = {"selection": [], "evaluation": [], "audit": []}
    join_counts = {name: {"total": 0, "joined": 0} for name in splits}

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
                    join_counts[split_name]["total"] += 1
                    try:
                        ctx = index.features_for(row)
                    except ValueError:
                        ctx = {}
                    has_ctx = bool(ctx.get("contextAvailable"))
                    if has_ctx:
                        join_counts[split_name]["joined"] += 1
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
                    opp_3pa = (
                        ctx.get("opponentLast10ThreeAttemptsAllowedPer100")
                        if (ctx.get("opponentPriorGames") or 0) >= 5
                        else ctx.get("opponentSeasonThreeAttemptsAllowedPer100")
                    )
                    opp_pct = (
                        ctx.get("opponentLast10ThreePctAllowed")
                        if (ctx.get("opponentPriorGames") or 0) >= 5
                        else ctx.get("opponentSeasonThreePctAllowed")
                    )
                    mismatch = None
                    if (
                        (ctx.get("teamPriorGames") or 0) >= 5
                        and (ctx.get("opponentPriorGames") or 0) >= 5
                        and ctx.get("teamLast10NetRating") is not None
                        and ctx.get("opponentLast10NetRating") is not None
                    ):
                        mismatch = abs(ctx["teamLast10NetRating"] - ctx["opponentLast10NetRating"])
                    splits[split_name].append({
                        "id": row["id"],
                        "day": day,
                        "playerId": pid,
                        "season": season,
                        "actual": int(row["fg3m"]),
                        "stats": stats,
                        "opp3pa": opp_3pa,
                        "oppPct": opp_pct,
                        "league3pa": ctx.get("leagueSeasonThreeAttemptsPer100"),
                        "mismatch": mismatch,
                        "contextJoined": has_ctx,
                    })
        for row in batch:
            histories[(row["playerId"], row["season"])].append(row)
    return splits, excluded, join_counts


def _score_split(examples, base_preds, w_opp_3pa, w_opp_pct, blowout_threshold, blowout_slope):
    scores = []
    for ex, pred in zip(examples, base_preds):
        adj = apply_context_adjustment(
            pred,
            opp_3pa_allowed=ex["opp3pa"],
            league_3pa=ex["league3pa"] or DEFAULT_LEAGUE_3PA,
            opp_3p_pct_allowed=ex["oppPct"],
            net_rating_gap=ex["mismatch"],
            w_opp_3pa=w_opp_3pa,
            w_opp_pct=w_opp_pct,
            blowout_threshold=blowout_threshold,
            blowout_slope=blowout_slope,
        )
        scores.append(scored_record(ex, adj))
    return scores


def run_backtest(players_path=None, context_path=None, output_dir=None):
    splits, excluded, join_counts = build_context_examples(players_path, context_path)
    out = Path(output_dir or ROOT / "data/experiments/model-v3-context")

    base_preds = {
        name: [
            predict_v3_from_stats(ex["stats"], m0=DEFAULT_M0, p0=DEFAULT_P0, dist=DEFAULT_DIST)
            for ex in examples
        ]
        for name, examples in splits.items()
    }
    base_scores = {
        name: [scored_record(ex, pred) for ex, pred in zip(splits[name], base_preds[name])]
        for name in splits
    }

    opp_trials = []
    for w_3pa in OPP_3PA_WEIGHT_GRID:
        for w_pct in OPP_PCT_WEIGHT_GRID:
            sc = _score_split(splits["selection"], base_preds["selection"], w_3pa, w_pct, 10.0, 0.0)
            m = metrics(sc)
            opp_trials.append({
                "wOpp3pa": w_3pa,
                "wOppPct": w_pct,
                "brier": m["brier"],
                "logLoss": m["logLoss"],
                "mae": m["mae"],
            })
    opp_trials.sort(key=lambda t: (t["brier"], t["logLoss"]))
    best_opp = opp_trials[0]

    blowout_trials = []
    for thresh in BLOWOUT_THRESHOLD_GRID:
        for slope in BLOWOUT_SLOPE_GRID:
            sc = _score_split(splits["selection"], base_preds["selection"], 0.0, 0.0, thresh, slope)
            m = metrics(sc)
            blowout_trials.append({
                "threshold": thresh,
                "slope": slope,
                "brier": m["brier"],
                "logLoss": m["logLoss"],
                "mae": m["mae"],
            })
    blowout_trials.sort(key=lambda t: (t["brier"], t["logLoss"]))
    best_blowout = blowout_trials[0]

    candidates = {
        "opp_3pt_only": (best_opp["wOpp3pa"], best_opp["wOppPct"], 10.0, 0.0),
        "blowout_only": (0.0, 0.0, best_blowout["threshold"], best_blowout["slope"]),
        "combined": (best_opp["wOpp3pa"], best_opp["wOppPct"], best_blowout["threshold"], best_blowout["slope"]),
    }

    evaluations = {}
    for label, (w3, wp, bt, bs) in candidates.items():
        evaluations[label] = {"params": {"wOpp3pa": w3, "wOppPct": wp, "blowoutThreshold": bt, "blowoutSlope": bs}, "splits": {}}
        for split_name in ("selection", "evaluation", "audit"):
            cand_scores = _score_split(splits[split_name], base_preds[split_name], w3, wp, bt, bs)
            base_m = metrics(base_scores[split_name])
            cand_m = metrics(cand_scores)
            boot = paired_date_bootstrap(base_scores[split_name], cand_scores)
            evaluations[label]["splits"][split_name] = {
                "appearances": len(splits[split_name]),
                "baseV3Brier": base_m["brier"],
                "candBrier": cand_m["brier"],
                "baseV3LogLoss": base_m["logLoss"],
                "candLogLoss": cand_m["logLoss"],
                "brierImprovement": boot["improvement"],
                "brierCI95": boot["improvementCI95"],
                "logLossImprovement": (base_m["logLoss"] - cand_m["logLoss"]) if base_m["logLoss"] is not None else None,
            }

    report = {
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "excluded": excluded,
        "joinCounts": join_counts,
        "bestOppSelection": best_opp,
        "oppTrialsTop5": opp_trials[:5],
        "bestBlowoutSelection": best_blowout,
        "blowoutTrialsTop5": blowout_trials[:5],
        "evaluations": evaluations,
    }
    atomic_json(out / "latest.json", report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--players", default=None)
    parser.add_argument("--context", default=None)
    parser.add_argument("--output-dir", default=None)
    args = parser.parse_args(argv)
    report = run_backtest(args.players, args.context, args.output_dir)
    print(json.dumps({
        "joinCounts": report["joinCounts"],
        "bestOppSelection": report["bestOppSelection"],
        "bestBlowoutSelection": report["bestBlowoutSelection"],
        "evaluations": report["evaluations"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
