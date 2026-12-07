"""NFL Model v4: orthogonal features, Volume x Efficiency challenger, and heteroscedastic calibration.

Walk-forward evaluation strictly before each target NFL week.
Does not modify frozen V2 or V3 artifacts.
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
from nfl.features_v4 import (
    QB_PASSING_MARKETS,
    PositionDefenseIndex,
    QbProfileIndex,
    build_team_game_qb_map,
    game_env_v4,
    is_backup_qb_before,
    load_rich_nfl_data,
    ngs_features_before,
    normalize_pos_bucket,
    qb_similarity_weight,
    resolve_target_qb,
)
from nfl.model import SPECS, game_day, num
from nfl.model_v2 import (
    MARKETS,
    ROOT,
    RidgeAccumulator,
    build_examples,
    build_features,
    live_as_of,
    paired_week_bootstrap,
    predict,
    recorded_team_totals,
    score,
    team_key,
)
from nfl.model_v3 import V2_FROZEN_METHODS, V2_SELECTED_BLOCKS, build_qb_history, prop_probabilities as v3_prop_probabilities
from nfl.weather_history import condition_similarity_weight

VERSION = "nfl-v4.0"
# Note: RidgeAccumulator normalizes covariance to a correlation matrix (diag=1.0),
# so alpha=0.1..3.0 provides moderate-to-strong shrinkage (alpha=15+ shrinks >93%).
ALPHAS = (0.05, 0.15, 0.5, 1.5, 5.0)
VOL_ALPHA = 0.3
GAMMA_GRID = (0.0, 0.25, 0.4, 0.5, 0.65, 0.8)

YARDS_MARKETS = {"rushing_yards", "receiving_yards", "passing_yards"}
COUNT_MARKETS = {"receptions", "completions"}

SIGMA_FLOOR = {
    "rushing_yards": 12.0,
    "receiving_yards": 10.0,
    "passing_yards": 35.0,
    "receptions": 1.0,
    "completions": 3.0,
}

EFF_PRIOR = {
    "rushing_yards": (4.25, 45.0),
    "receiving_yards": (7.8, 30.0),
    "passing_yards": (7.0, 90.0),
    "receptions": (0.65, 30.0),
    "completions": (0.645, 90.0),
}

V4_FEATURES = {
    "rushing_yards": (
        "anchored_base", "volume5", "snap_share5", "share5", "efficiency10",
        "ngs_ryoe_per_att", "ngs_eight_box_pct", "opp_rb_rush_yds_ratio", "opp_rb_ypc_allowed5",
        "advanced_defense_rush_epa_per_play", "vegas_team_spread", "vegas_implied_team_total",
        "vegas_total", "qb_prior_rush_ypg", "home", "effective_wind", "weather_severity",
    ),
    "passing_yards": (
        "anchored_base", "volume5", "efficiency10", "ngs_cpoe", "ngs_intended_air_yards",
        "ngs_time_to_throw", "opp_pass_yds_ratio", "advanced_defense_pass_epa_per_play",
        "advanced_defense_sack_rate", "vegas_total", "vegas_team_spread",
        "vegas_implied_team_total", "is_indoor", "effective_wind", "high_wind", "weather_severity",
    ),
    "completions": (
        "anchored_base", "volume5", "efficiency10", "ngs_cpoe", "ngs_intended_air_yards",
        "opp_comp_ratio", "advanced_defense_pass_epa_per_play", "vegas_total",
        "vegas_team_spread", "vegas_implied_team_total", "is_indoor",
        "effective_wind", "high_wind", "weather_severity", "home",
    ),
    "receiving_yards": (
        "anchored_base", "volume5", "snap_share5", "share5", "air_yards_share5", "wopr5",
        "efficiency10", "ngs_separation", "ngs_yac_above_exp", "opp_pos_rec_yds_ratio",
        "vegas_total", "vegas_implied_team_total", "vegas_team_spread",
        "qb_prior_pass_ypg", "qb_changed", "is_indoor", "high_wind", "weather_severity",
    ),
    "receptions": (
        "anchored_base", "volume5", "snap_share5", "share5", "air_yards_share5",
        "efficiency10", "ngs_separation", "ngs_cushion", "opp_pos_rec_ratio",
        "vegas_total", "vegas_implied_team_total", "vegas_team_spread",
        "qb_prior_pass_ypg", "qb_changed", "is_indoor", "high_wind", "weather_severity",
    ),
}

VOLUME_FEATURES = {
    "rushing_yards": (
        "anchored_volume", "snap_share5", "share5", "vegas_team_spread",
        "vegas_implied_team_total", "vegas_total", "opp_rb_rush_yds_ratio",
        "qb_prior_rush_ypg", "home", "effective_wind", "weather_severity",
    ),
    "passing_yards": (
        "anchored_volume", "vegas_total", "vegas_team_spread",
        "vegas_implied_team_total", "is_indoor", "effective_wind", "high_wind", "weather_severity", "home",
    ),
    "completions": (
        "anchored_volume", "vegas_total", "vegas_team_spread",
        "vegas_implied_team_total", "is_indoor", "effective_wind", "high_wind", "weather_severity", "home",
    ),
    "receiving_yards": (
        "anchored_volume", "snap_share5", "share5", "air_yards_share5",
        "vegas_total", "vegas_implied_team_total", "vegas_team_spread",
        "qb_prior_pass_ypg", "qb_changed", "is_indoor", "high_wind", "weather_severity",
    ),
    "receptions": (
        "anchored_volume", "snap_share5", "share5", "air_yards_share5",
        "vegas_total", "vegas_implied_team_total", "vegas_team_spread",
        "qb_prior_pass_ypg", "qb_changed", "is_indoor", "high_wind", "weather_severity",
    ),
}

OPP_RATIO_KEY = {
    "rushing_yards": "opp_rb_rush_yds_ratio",
    "passing_yards": "opp_pass_yds_ratio",
    "completions": "opp_comp_ratio",
    "receiving_yards": "opp_pos_rec_yds_ratio",
    "receptions": "opp_pos_rec_ratio",
}


def _mean(values):
    clean = [v for v in values if v is not None]
    return statistics.fmean(clean) if clean else None


def _clip(value, low, high):
    return max(low, min(high, value))


def _weighted_mean(values, weights):
    pairs = [(v, max(1e-6, float(w))) for v, w in zip(values, weights) if v is not None]
    if not pairs:
        return None
    total_w = sum(w for _, w in pairs)
    return sum(v * w for v, w in pairs) / total_w if total_w > 0 else None


def _ewma(values, half_life=5.0, weights_mult=None):
    if not values:
        return None
    n = len(values)
    mults = weights_mult if weights_mult is not None else [1.0] * n
    weights = [(0.5 ** ((n - 1 - i) / half_life)) * max(1e-6, float(mults[i])) for i in range(n)]
    total_w = sum(weights)
    return sum(w * v for w, v in zip(weights, values)) / total_w if total_w > 0 else None


def anchored_prior(
    history,
    stat_key,
    target_season,
    k0=4.0,
    target_condition=None,
    market=None,
    target_qb_id=None,
    target_qb_is_backup=False,
):
    """Smooth multi-window + prior-season shrinkage anchor weighted by weather and QB-situation similarity."""
    all_items = []
    cur_items = []
    prev_items = []
    t_season = int(target_season)
    for r in history:
        val = num(r.get("stats", {}).get(stat_key))
        if val is None:
            continue
        cw = (
            condition_similarity_weight(r.get("weather_condition"), target_condition, market)
            if target_condition
            else 1.0
        )
        qbw = (
            qb_similarity_weight(r, target_qb_id, market, target_qb_is_backup=target_qb_is_backup)
            if market and (target_qb_id is not None or market in QB_PASSING_MARKETS)
            else 1.0
        )
        w = cw * qbw
        all_items.append((val, w))
        s = int(r.get("season", 0))
        if s == t_season:
            cur_items.append((val, w))
        elif s == t_season - 1:
            prev_items.append((val, w))

    if not all_items:
        return None

    tail12 = all_items[-12:]
    tail10 = all_items[-10:]
    ew5 = _ewma([v for v, _ in tail12], half_life=5.0, weights_mult=[w for _, w in tail12])
    l10 = _weighted_mean([v for v, _ in tail10], [w for _, w in tail10])
    recent_blend = 0.60 * ew5 + 0.40 * l10

    if len(prev_items) >= 3:
        prev_mean = _weighted_mean([v for v, _ in prev_items], [w for _, w in prev_items])
        n_cur = sum(w for _, w in cur_items)
        w_cur = n_cur / (n_cur + k0)
        return w_cur * recent_blend + (1.0 - w_cur) * prev_mean
    return recent_blend


def _regularized_gamma_p(a, x):
    """Lower regularized incomplete gamma P(a, x) using series / Lentz continued fraction."""
    if x <= 0.0:
        return 0.0
    if a <= 0.0:
        return 1.0
    lg = math.lgamma(a)
    if x < a + 1.0:
        ap = a
        term = 1.0 / a
        total = term
        for _ in range(200):
            ap += 1.0
            term *= x / ap
            total += term
            if abs(term) < abs(total) * 1e-12:
                break
        return _clip(total * math.exp(-x + a * math.log(x) - lg), 0.0, 1.0)
    b = x + 1.0 - a
    c = 1.0 / 1e-30
    d = 1.0 / b
    h = d
    for i in range(1, 200):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < 1e-30:
            d = 1e-30
        c = b + an / c
        if abs(c) < 1e-30:
            c = 1e-30
        d = 1.0 / d
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-12:
            break
    q = math.exp(-x + a * math.log(x) - lg) * h
    return _clip(1.0 - q, 0.0, 1.0)


def fit_variance_curve(preds, actuals, market):
    """Fit 2-parameter heteroscedastic sigma(mu) = max(floor, c0 * max(mu, 1)^gamma) on 2025 OOF."""
    floor = SIGMA_FLOOR[market]
    pairs = [(max(float(p), 1.0), float(a) - float(p)) for p, a in zip(preds, actuals)]
    if not pairs:
        return {"gamma": 0.0, "c0": floor, "floor": floor, "bias": 0.0, "z_residuals": [0.0]}
    bias = _mean([r for _, r in pairs]) or 0.0
    best = None
    for gamma in GAMMA_GRID:
        scaled_sq = [(r / (mu ** gamma)) ** 2 for mu, r in pairs]
        c0 = math.sqrt(max(1e-6, _mean(scaled_sq)))
        nll = 0.0
        for mu, r in pairs:
            sig = max(floor, c0 * (mu ** gamma))
            nll += math.log(sig) + 0.5 * ((r / sig) ** 2)
        if best is None or nll < best[0]:
            best = (nll, gamma, c0)
    _, gamma, c0 = best
    z_res = [
        round(r / max(floor, c0 * (mu ** gamma)), 4)
        for mu, r in pairs
    ]
    return {
        "gamma": gamma,
        "c0": round(c0, 6),
        "floor": floor,
        "bias": round(bias, 4),
        "z_residuals": z_res,
    }


def sigma_for_mean(mean_val, var_model):
    mu = max(float(mean_val), 1.0)
    return max(float(var_model["floor"]), float(var_model["c0"]) * (mu ** float(var_model["gamma"])))


def calibrated_prop_probabilities(mean_val, line, var_model, family="scaled_empirical"):
    """Compute heteroscedastic Over/Under/Push probabilities for yards or count props."""
    mu = num(mean_val)
    line_f = num(line)
    if mu is None or line_f is None:
        raise ValueError("Mean and line must be finite numbers.")
    mu = max(0.0, mu)
    sig = sigma_for_mean(mu, var_model)

    if family == "gamma":
        mu_adj = max(0.25, mu)
        var = max(sig * sig, 1e-4)
        shape = (mu_adj * mu_adj) / var
        scale = var / mu_adj
        if float(line_f).is_integer():
            under = _regularized_gamma_p(shape, max(0.0, line_f - 0.5) / scale)
            le_line = _regularized_gamma_p(shape, (line_f + 0.5) / scale)
            push = max(0.0, le_line - under)
            over = max(0.0, 1.0 - le_line)
        else:
            under = _regularized_gamma_p(shape, max(0.0, line_f) / scale)
            push = 0.0
            over = max(0.0, 1.0 - under)
        return {"over_probability": over, "under_probability": under, "push_probability": push, "sigma": sig, "family": "gamma"}

    if family == "negative_binomial":
        if line_f < 0.0:
            return {"over_probability": 1.0, "under_probability": 0.0, "push_probability": 0.0, "sigma": sig, "family": "negative_binomial"}
        mu_adj = max(0.05, mu)
        var = max(mu_adj * 1.02, sig * sig)
        r = (mu_adj * mu_adj) / (var - mu_adj)
        p_term = (r / (r + mu_adj)) ** r
        probs = [p_term]
        for k in range(1, math.floor(line_f) + 1):
            p_term *= ((k - 1.0 + r) / k) * (mu_adj / (r + mu_adj))
            probs.append(p_term)
        is_int = float(line_f).is_integer()
        push = probs[-1] if is_int else 0.0
        under = sum(probs[:-1] if is_int else probs)
        over = max(0.0, min(1.0, 1.0 - under - push))
        return {"over_probability": over, "under_probability": max(0.0, min(1.0, under)), "push_probability": push, "sigma": sig, "family": "negative_binomial"}

    z_list = var_model.get("z_residuals") or [0.0]
    over = under = push = 0
    for z in z_list:
        outcome = max(0, round(mu + sig * z))
        if outcome > line_f:
            over += 1
        elif outcome < line_f:
            under += 1
        else:
            push += 1
    n = len(z_list)
    return {
        "over_probability": over / n,
        "under_probability": under / n,
        "push_probability": push / n,
        "sigma": sig,
        "family": "scaled_empirical",
    }


def augment_examples_v4(examples, dataset):
    """Attach anchored priors, NGS, position-specific defense, weather, and QB profile strictly prior-only."""
    pos_def = PositionDefenseIndex(dataset["rows"])
    qb_idx = QbProfileIndex(dataset["rows"])
    qb_changed_map = build_qb_history(dataset["games"])
    ngs = dataset.get("ngs") or {}

    rows_by_player = defaultdict(list)
    for r in dataset["rows"]:
        rows_by_player[r["player_id"]].append(r)
    for pid in rows_by_player:
        rows_by_player[pid].sort(key=lambda r: r["date"])

    weather_hist = dataset.get("weather_history") or {}
    team_game_qb = dataset.get("team_game_qb") or build_team_game_qb_map(dataset["rows"], dataset["games"])
    for ex in examples:
        market = ex["market"]
        pid = ex["player_id"]
        gid = ex["event_id"]
        team = team_key(ex["team"])
        opp = team_key(ex["opponent"])
        cutoff = game_day(ex["date"])
        season = int(ex["season"])
        week = int(ex["week"])
        role = SPECS[market]["role_stat"]

        prior_rows = [r for r in rows_by_player[pid] if game_day(r["date"]) < cutoff]
        pos_bucket = prior_rows[-1].get("pos_bucket") if prior_rows else normalize_pos_bucket(ex.get("meta", {}).get("position"))

        game_row = dataset["games"].get(gid)
        target_qb_id = resolve_target_qb(game_row, team, team_game_qb)
        target_qb_is_backup = is_backup_qb_before(team_game_qb, dataset["games"], team, target_qb_id, season, cutoff)

        env_feats = game_env_v4(
            game_row,
            team,
            qb_changed_map.get((gid, team)),
            qb_idx,
            hist_weather=weather_hist.get(gid),
            target_qb_id=target_qb_id,
        )
        target_cond = env_feats.get("target_condition")

        anc_base = anchored_prior(
            prior_rows, market, season, target_condition=target_cond, market=market,
            target_qb_id=target_qb_id, target_qb_is_backup=target_qb_is_backup,
        )
        if anc_base is None:
            anc_base = ex["features"]["base"]
        anc_vol = anchored_prior(
            prior_rows, role, season, target_condition=target_cond, market=market,
            target_qb_id=target_qb_id, target_qb_is_backup=target_qb_is_backup,
        )
        if anc_vol is None:
            anc_vol = ex["features"].get("volume5") or 0.0

        recent5 = prior_rows[-5:]
        cws5 = [
            (condition_similarity_weight(r.get("weather_condition"), target_cond, market) if target_cond else 1.0)
            * qb_similarity_weight(r, target_qb_id, market, target_qb_is_backup=target_qb_is_backup)
            for r in recent5
        ]
        recent5_extra = [r.get("extra") or {} for r in recent5]
        cond_vol5 = _weighted_mean([num(r.get("stats", {}).get(role)) for r in recent5], cws5)
        air_yards_share5 = _weighted_mean([e.get("air_yards_share") for e in recent5_extra], cws5)
        wopr5 = _weighted_mean([e.get("wopr") for e in recent5_extra], cws5)

        # Condition- and QB-situation-weighted shrunk efficiency for Volume x Efficiency challenger
        recent10 = prior_rows[-10:]
        cws10 = [
            (condition_similarity_weight(r.get("weather_condition"), target_cond, market) if target_cond else 1.0)
            * qb_similarity_weight(r, target_qb_id, market, target_qb_is_backup=target_qb_is_backup)
            for r in recent10
        ]
        prior_eff, k_eff = EFF_PRIOR[market]
        sum_stat = sum(((num(r.get("stats", {}).get(market)) or 0.0) * cw) for r, cw in zip(recent10, cws10))
        sum_vol = sum(((num(r.get("stats", {}).get(role)) or 0.0) * cw) for r, cw in zip(recent10, cws10))
        shrunk_eff = (sum_stat + k_eff * prior_eff) / (sum_vol + k_eff) if (sum_vol + k_eff) > 0 else prior_eff
        cond_eff10 = (sum_stat / sum_vol) if sum_vol > 0 else ex["features"].get("efficiency10")

        ngs_kind = "rushing" if market == "rushing_yards" else "passing" if market in ("passing_yards", "completions") else "receiving"
        ngs_feats = ngs_features_before(ngs, ngs_kind, pid, season, week)
        def_feats = pos_def.features_before(opp, pos_bucket, cutoff)

        ex["pos_bucket"] = pos_bucket
        ex["shrunk_eff"] = shrunk_eff
        ex["features"] = {
            **ex["features"],
            "volume5": cond_vol5 if cond_vol5 is not None else ex["features"].get("volume5"),
            "efficiency10": cond_eff10,
            "anchored_base": anc_base,
            "anchored_volume": anc_vol,
            "air_yards_share5": air_yards_share5,
            "wopr5": wopr5,
            **ngs_feats,
            **def_feats,
            **env_feats,
        }
    return examples


def evaluate_walk_forward_v4(examples, alphas=ALPHAS):
    """Expanding walk-forward fits for V4 Ridge, Volume x Efficiency, V2 control, and V3 control."""
    v4_pools = {m: RidgeAccumulator(V4_FEATURES[m]) for m in MARKETS}
    vol_pools = {m: RidgeAccumulator(VOLUME_FEATURES[m]) for m in MARKETS}
    v2_pools = {m: RidgeAccumulator(V2_SELECTED_BLOCKS[m]) for m in MARKETS}

    by_week = defaultdict(list)
    for row in examples:
        by_week[(row["season"], row["week"])].append(row)

    predictions = []
    for week in sorted(by_week):
        current = sorted(by_week[week], key=lambda r: r["date"])
        first_date = min(r["date"] for r in current)
        v4_models = {(m, a): pool.fit(a) for m, pool in v4_pools.items() for a in alphas}
        vol_models = {m: pool.fit(VOL_ALPHA) for m, pool in vol_pools.items()}
        v2_models = {m: pool.fit(V2_FROZEN_METHODS[m][1]) for m, pool in v2_pools.items()}

        for row in current:
            market = row["market"]
            feats = row["features"]
            anc = feats["anchored_base"]
            cands = {
                "mean_last5": row["baseline"],
                "anchored_base": anc,
                "v2_control": max(0.0, feats["base"] + predict(v2_models[market], feats)),
            }
            if v2_models[market] and v2_models[market]["trained_through"] >= first_date:
                raise AssertionError("V2 control training reached target week")

            # Volume x Efficiency challenger
            vol_m = vol_models[market]
            proj_vol = max(0.0, feats["anchored_volume"] + predict(vol_m, feats)) if vol_m else feats["anchored_volume"]
            opp_ratio = feats.get(OPP_RATIO_KEY[market])
            def_mult = _clip(1.0 + 0.25 * (opp_ratio - 1.0), 0.88, 1.12) if opp_ratio is not None else 1.0
            vol_eff = max(0.0, proj_vol * row["shrunk_eff"] * def_mult)
            cands["vol_eff"] = vol_eff

            for alpha in alphas:
                model = v4_models[(market, alpha)]
                if model and model["trained_through"] >= first_date:
                    raise AssertionError("V4 training reached target week")
                pred_ridge = max(0.0, anc + predict(model, feats))
                cands[f"v4_ridge@{alpha}"] = pred_ridge
                cands[f"v4_blend@{alpha}"] = 0.65 * pred_ridge + 0.35 * vol_eff

            predictions.append({**row, "predictions": cands, "projected_volume_v4": proj_vol})

        for row in current:
            m = row["market"]
            feats = row["features"]
            v2_pools[m].add(feats, row["actual"] - feats["base"], row["date"])
            v4_pools[m].add(feats, row["actual"] - feats["anchored_base"], row["date"])
            if row.get("actual_volume") is not None:
                vol_pools[m].add(feats, row["actual_volume"] - feats["anchored_volume"], row["date"])

    return predictions, v4_pools, vol_pools


def _eval_prob_family(rows, method, var_model, family):
    brier, ll = [], []
    bins = [{"lower": i / 5, "upper": (i + 1) / 5, "n": 0, "p_sum": 0.0, "y_sum": 0.0} for i in range(5)]
    for row in rows:
        mu = row["predictions"][method]
        actual = row["actual"]
        sig = sigma_for_mean(mu, var_model)
        thresholds = sorted({
            max(0.5, round(mu - 0.5 * sig) + 0.5),
            max(0.5, round(mu) + 0.5),
            max(0.5, round(mu + 0.5 * sig) + 0.5),
        })
        for line in thresholds:
            y = 1.0 if actual > line else 0.0
            p = _clip(calibrated_prop_probabilities(mu, line, var_model, family)["over_probability"], 1e-6, 1.0 - 1e-6)
            brier.append((p - y) ** 2)
            ll.append(-(y * math.log(p) + (1.0 - y) * math.log(1.0 - p)))
            b = bins[min(4, max(0, int(p * 5)))]
            b["n"] += 1
            b["p_sum"] += p
            b["y_sum"] += y
    total_n = sum(b["n"] for b in bins) or 1
    ece = sum(abs((b["p_sum"] / b["n"]) - (b["y_sum"] / b["n"])) * (b["n"] / total_n) for b in bins if b["n"])
    return {
        "thresholdsScored": len(brier),
        "brier": statistics.fmean(brier) if brier else None,
        "logLoss": statistics.fmean(ll) if ll else None,
        "ece": ece,
        "calibration5Bin": [
            {
                "range": f"{b['lower']:.1f}-{b['upper']:.1f}",
                "n": b["n"],
                "predicted": round(b["p_sum"] / b["n"], 4) if b["n"] else None,
                "observed": round(b["y_sum"] / b["n"], 4) if b["n"] else None,
            }
            for b in bins
        ],
    }


def _eval_additive_control(rows, method, additive_res):
    sigma = statistics.pstdev(additive_res) if len(additive_res) > 1 else 1.0
    brier, ll = [], []
    bins = [{"lower": i / 5, "upper": (i + 1) / 5, "n": 0, "p_sum": 0.0, "y_sum": 0.0} for i in range(5)]
    for row in rows:
        mu = row["predictions"][method]
        actual = row["actual"]
        thresholds = sorted({
            max(0.5, round(mu - 0.5 * sigma) + 0.5),
            max(0.5, round(mu) + 0.5),
            max(0.5, round(mu + 0.5 * sigma) + 0.5),
        })
        for line in thresholds:
            y = 1.0 if actual > line else 0.0
            p = _clip(v3_prop_probabilities(mu, line, additive_res)["over_probability"], 1e-6, 1.0 - 1e-6)
            brier.append((p - y) ** 2)
            ll.append(-(y * math.log(p) + (1.0 - y) * math.log(1.0 - p)))
            b = bins[min(4, max(0, int(p * 5)))]
            b["n"] += 1
            b["p_sum"] += p
            b["y_sum"] += y
    total_n = sum(b["n"] for b in bins) or 1
    ece = sum(abs((b["p_sum"] / b["n"]) - (b["y_sum"] / b["n"])) * (b["n"] / total_n) for b in bins if b["n"])
    return {"brier": statistics.fmean(brier), "logLoss": statistics.fmean(ll), "ece": ece}


def _atomic_write(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2, allow_nan=False) + "\n")
    tmp.replace(path)


def run(data_dir=None, advanced_dir=None, overlay_path=None, out_dir=None, as_of=None):
    data_dir = Path(data_dir or ROOT / "data" / "nfl-history")
    out_dir = Path(out_dir or ROOT / "data" / "nfl-model-v4")
    dataset = load_rich_nfl_data(data_dir, advanced_dir=advanced_dir, overlay_path=overlay_path, as_of=as_of)
    examples = augment_examples_v4(build_examples(dataset), dataset)
    predictions, v4_pools, vol_pools = evaluate_walk_forward_v4(examples)

    report_markets = {}
    model_markets = {}
    for market in MARKETS:
        rows = [r for r in predictions if r["market"] == market]
        dev = [r for r in rows if r["season"] == 2025 and r["week"] <= 12]
        val = [r for r in rows if r["season"] == 2025 and r["week"] >= 13]
        ref = [r for r in rows if r["season"] == 2026]
        if not dev:
            raise ValueError(f"No development rows for {market}")

        candidates = [m for m in dev[0]["predictions"] if m.startswith("v4_") or m == "vol_eff"]
        selected = min(candidates, key=lambda m: (score(dev, m)["mae"], m))

        dev_2025 = [r for r in rows if r["season"] == 2025]
        var_model_dev = fit_variance_curve([r["predictions"][selected] for r in dev], [r["actual"] for r in dev], market)
        if market == "receiving_yards":
            families = ["gamma"]
        elif market in YARDS_MARKETS:
            families = ["scaled_empirical", "gamma"]
        else:
            families = ["scaled_empirical", "negative_binomial"]
        fam_val_scores = {f: _eval_prob_family(val, selected, var_model_dev, f) for f in families}
        best_family = min(families, key=lambda f: (fam_val_scores[f]["logLoss"], fam_val_scores[f]["brier"]))

        var_model_2025 = fit_variance_curve([r["predictions"][selected] for r in dev_2025], [r["actual"] for r in dev_2025], market)
        additive_2025 = [r["actual"] - r["predictions"]["v2_control"] for r in dev_2025]

        prob_2026 = _eval_prob_family(ref, selected, var_model_2025, best_family)
        prob_add_2026 = _eval_additive_control(ref, "v2_control", additive_2025)

        ref_base = score(ref, "mean_last5")
        ref_v2 = score(ref, "v2_control")
        ref_v4 = score(ref, selected)
        ref_ve = score(ref, "vol_eff")

        report_markets[market] = {
            "selectedMethod": selected,
            "selectedProbFamily": best_family,
            "varianceModel": {k: v for k, v in var_model_2025.items() if k != "z_residuals"},
            "dev": {"v2_control": score(dev, "v2_control"), "selected": score(dev, selected)},
            "val": {"v2_control": score(val, "v2_control"), "selected": score(val, selected)},
            "reference_2026": {
                "baseline_mean5": ref_base,
                "v2_control": ref_v2,
                "v4_selected": ref_v4,
                "vol_eff": ref_ve,
                "v4VsBaselineMaePct": 100 * (ref_base["mae"] - ref_v4["mae"]) / ref_base["mae"] if ref_base["mae"] else None,
                "v4VsV2MaePct": 100 * (ref_v2["mae"] - ref_v4["mae"]) / ref_v2["mae"] if ref_v2["mae"] else None,
                "v4VsV2Uncertainty": paired_week_bootstrap(ref, selected, baseline="v2_control"),
            },
            "probabilityCalibration_2026": {
                "v4": prob_2026,
                "v2AdditiveControl": prob_add_2026,
            },
        }

        alpha = float(selected.split("@")[1]) if "@" in selected else VOL_ALPHA
        fitted_ridge = v4_pools[market].fit(alpha)
        fitted_vol = vol_pools[market].fit(VOL_ALPHA)
        model_markets[market] = {
            "method": selected,
            "alpha": alpha,
            "prob_family": best_family,
            "supported_positions": SPECS[market]["supported_positions"],
            "regression": fitted_ridge,
            "volume_regression": fitted_vol,
            "variance_model": var_model_2025,
        }

    now_iso = datetime.now(timezone.utc).isoformat()
    trained_through = max((m["regression"]["trained_through"] for m in model_markets.values() if m["regression"]), default=None)
    artifact = {
        "schema_version": 4,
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
    }
    _atomic_write(out_dir / "model.json", artifact)
    _atomic_write(out_dir / "latest.json", report)
    return artifact, report


def forecast_v4(
    player_id,
    market,
    event_id,
    team=None,
    line=None,
    side="over",
    odds=None,
    opposite_odds=None,
    live_weather=None,
    dataset=None,
    artifact=None,
    pos_def=None,
    qb_idx=None,
    qb_changed_map=None,
    totals=None,
    data_dir=None,
    model_path=None,
):
    """Live pregame research forecast using Model v4 + heteroscedastic calibrated probabilities."""
    model_path = Path(model_path or ROOT / "data" / "nfl-model-v4" / "model.json")
    resp = {"available": False, "model_version": VERSION, "market": market, "mean": None, "notes": []}
    if artifact is None:
        if not model_path.exists():
            resp["notes"].append("No fitted v4 artifact available. Run python3 -m nfl.model_v4.")
            return resp
        artifact = json.loads(model_path.read_text())
    cfg = artifact.get("markets", {}).get(market)
    if not cfg:
        resp["notes"].append("Unsupported V4 market.")
        return resp
    if dataset is None:
        dataset = load_rich_nfl_data(data_dir)
    game = dataset["games"].get(str(event_id))
    if not game:
        matches = [g for g in dataset["games"].values() if str(g.get("espn")) == str(event_id)]
        game = matches[0] if len(matches) == 1 else None
    if not game:
        resp["notes"].append("Game not matched in nflverse schedule.")
        return resp
    trained_day = game_day(artifact.get("trained_through"))
    target_day = game_day(game.get("gameday"))
    if trained_day is not None and target_day is not None and target_day <= trained_day:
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
    player_rows = [r for r in dataset["rows"] if r["player_id"] == player_id]
    features, meta = build_features(
        player_rows, target, market,
        [r for r in totals if r["team"] == team],
        [r for r in totals if r["opponent"] == opponent],
        totals, None, dataset.get("advanced"),
    )
    if features is None:
        resp["notes"].append(meta.get("reason", "Insufficient prior history."))
        return resp

    cutoff = game_day(game["gameday"])
    prior_rows = sorted([r for r in player_rows if game_day(r["date"]) < cutoff], key=lambda r: r["date"])
    season = int(game["season"])
    week = int(game["week"])
    role = SPECS[market]["role_stat"]
    pos_bucket = prior_rows[-1].get("pos_bucket") if prior_rows else normalize_pos_bucket(meta.get("position"))

    if pos_def is None:
        pos_def = PositionDefenseIndex(dataset["rows"])
    if qb_idx is None:
        qb_idx = QbProfileIndex(dataset["rows"])
    if qb_changed_map is None:
        qb_changed_map = build_qb_history(dataset["games"])

    weather_hist = dataset.get("weather_history") or {}
    team_game_qb = dataset.get("team_game_qb") or build_team_game_qb_map(dataset["rows"], dataset["games"])
    target_qb_id = resolve_target_qb(game, team, team_game_qb)
    target_qb_is_backup = is_backup_qb_before(team_game_qb, dataset["games"], team, target_qb_id, season, cutoff)

    env_feats = game_env_v4(
        game,
        team,
        qb_changed_map.get((game["game_id"], team)),
        qb_idx,
        live_weather=live_weather,
        hist_weather=weather_hist.get(game["game_id"]),
        target_qb_id=target_qb_id,
    )
    target_cond = env_feats.get("target_condition")

    anc_base = anchored_prior(
        prior_rows, market, season, target_condition=target_cond, market=market,
        target_qb_id=target_qb_id, target_qb_is_backup=target_qb_is_backup,
    )
    if anc_base is None:
        anc_base = features["base"]
    anc_vol = anchored_prior(
        prior_rows, role, season, target_condition=target_cond, market=market,
        target_qb_id=target_qb_id, target_qb_is_backup=target_qb_is_backup,
    )
    if anc_vol is None:
        anc_vol = features.get("volume5") or 0.0

    recent5 = prior_rows[-5:]
    cws5 = [
        (condition_similarity_weight(r.get("weather_condition"), target_cond, market) if target_cond else 1.0)
        * qb_similarity_weight(r, target_qb_id, market, target_qb_is_backup=target_qb_is_backup)
        for r in recent5
    ]
    recent5_extra = [r.get("extra") or {} for r in recent5]
    cond_vol5 = _weighted_mean([num(r.get("stats", {}).get(role)) for r in recent5], cws5)

    recent10 = prior_rows[-10:]
    cws10 = [
        (condition_similarity_weight(r.get("weather_condition"), target_cond, market) if target_cond else 1.0)
        * qb_similarity_weight(r, target_qb_id, market, target_qb_is_backup=target_qb_is_backup)
        for r in recent10
    ]
    prior_eff, k_eff = EFF_PRIOR[market]
    sum_stat = sum(((num(r.get("stats", {}).get(market)) or 0.0) * cw) for r, cw in zip(recent10, cws10))
    sum_vol = sum(((num(r.get("stats", {}).get(role)) or 0.0) * cw) for r, cw in zip(recent10, cws10))
    shrunk_eff = (sum_stat + k_eff * prior_eff) / (sum_vol + k_eff) if (sum_vol + k_eff) > 0 else prior_eff
    cond_eff10 = (sum_stat / sum_vol) if sum_vol > 0 else features.get("efficiency10")

    ngs_kind = "rushing" if market == "rushing_yards" else "passing" if market in ("passing_yards", "completions") else "receiving"
    ngs_feats = ngs_features_before(dataset.get("ngs") or {}, ngs_kind, player_id, season, week)
    def_feats = pos_def.features_before(opponent, pos_bucket, cutoff)

    features.update({
        "volume5": cond_vol5 if cond_vol5 is not None else features.get("volume5"),
        "efficiency10": cond_eff10,
        "anchored_base": anc_base,
        "anchored_volume": anc_vol,
        "air_yards_share5": _weighted_mean([e.get("air_yards_share") for e in recent5_extra], cws5),
        "wopr5": _weighted_mean([e.get("wopr") for e in recent5_extra], cws5),
        **ngs_feats,
        **def_feats,
        **env_feats,
    })

    pred_ridge = max(0.0, anc_base + predict(cfg["regression"], features))
    proj_vol = max(0.0, anc_vol + predict(cfg["volume_regression"], features)) if cfg.get("volume_regression") else anc_vol
    opp_ratio = features.get(OPP_RATIO_KEY[market])
    def_mult = _clip(1.0 + 0.25 * (opp_ratio - 1.0), 0.88, 1.12) if opp_ratio is not None else 1.0
    pred_ve = max(0.0, proj_vol * shrunk_eff * def_mult)

    method = cfg["method"]
    if method == "vol_eff":
        mean_est = pred_ve
    elif method.startswith("v4_blend"):
        mean_est = 0.65 * pred_ridge + 0.35 * pred_ve
    else:
        mean_est = pred_ridge

    last_cond = prior_rows[-1].get("weather_condition") if prior_rows else None
    last_wx_w = (
        round(condition_similarity_weight(last_cond, target_cond, market), 2)
        if (last_cond and target_cond)
        else 1.0
    )
    same_qb_prior = sum(1 for r in recent10 if target_qb_id and r.get("game_qb_id") == target_qb_id)
    diff_qb_prior = sum(1 for r in recent10 if target_qb_id and r.get("game_qb_id") and r.get("game_qb_id") != target_qb_id)
    qb_relief_prior = (
        sum(1 for r in recent10 if not r.get("qb_is_primary_passer"))
        if market in QB_PASSING_MARKETS
        else 0
    )

    resp.update({
        "available": True,
        "method": method,
        "prob_family": cfg["prob_family"],
        "mean": round(mean_est, 3),
        "ridge_mean": round(pred_ridge, 3),
        "vol_eff_mean": round(pred_ve, 3),
        "projected_volume": round(proj_vol, 3),
        "shrunk_efficiency": round(shrunk_eff, 4),
        "anchored_base": round(anc_base, 3),
        "pos_bucket": pos_bucket,
        "target_condition": target_cond,
        "last_game_condition": last_cond,
        "last_game_weather_weight": last_wx_w,
        "target_qb_id": target_qb_id,
        "target_qb_is_backup": target_qb_is_backup,
        "same_qb_prior_games": same_qb_prior,
        "diff_qb_prior_games": diff_qb_prior,
        "qb_relief_prior_games": qb_relief_prior,
        "env_features": env_feats,
        "variance_model": cfg["variance_model"],
    })

    if line is not None:
        side = str(side or "over").lower()
        probs = calibrated_prop_probabilities(mean_est, line, cfg["variance_model"], cfg["prob_family"])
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
            "probFamily": r["selectedProbFamily"],
            "gamma": r["varianceModel"]["gamma"],
            "v2Mae": round(r["reference_2026"]["v2_control"]["mae"], 2),
            "v4Mae": round(r["reference_2026"]["v4_selected"]["mae"], 2),
            "v4Bias": round(r["reference_2026"]["v4_selected"]["bias"], 2),
            "v4VsV2Pct": round(r["reference_2026"]["v4VsV2MaePct"], 2),
            "addBrier": round(r["probabilityCalibration_2026"]["v2AdditiveControl"]["brier"], 4),
            "v4Brier": round(r["probabilityCalibration_2026"]["v4"]["brier"], 4),
            "addECE": round(r["probabilityCalibration_2026"]["v2AdditiveControl"]["ece"], 4),
            "v4ECE": round(r["probabilityCalibration_2026"]["v4"]["ece"], 4),
        }
        for m, r in report["markets"].items()
    }
    print(json.dumps({"trained_through": report["trained_through"], "markets": summary}, indent=2))


if __name__ == "__main__":
    main()
