"""NFL Game Model v2: Adjusted Points + EPA Efficiency x Pace, rest, weather, injuries, and calibrated probabilities.

Strictly prior-day walk-forward solver and real Vegas spread/total market-line backtester.
Uses empirical 2025 out-of-fold residuals so NFL key numbers (3, 7) and pushes are calibrated naturally.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import csv
from datetime import date, datetime, timezone
import json
import math
from pathlib import Path
import statistics

from nfl.environment import classify_roof
from nfl.model import num
from nfl.model_v2 import ROOT, team_key
from nfl.weather_history import load_historical_weather

OUT_DIR = ROOT / "data" / "nfl-game-v2"
REPORT_PATH = OUT_DIR / "latest.json"

DEFAULT_HALF_LIFE_DAYS = 49.0
DEFAULT_PRIOR_W = 4.0
DEFAULT_PRIOR_SCALE = 0.50
DEFAULT_EPA_WEIGHT = 0.50
DEFAULT_PACE_DAMP = 0.45
DEFAULT_HFA_PRIOR = 1.8
DEFAULT_REST_PTS_PER_DAY = 0.15
DEFAULT_SIGMA_MARGIN = 13.5
DEFAULT_SIGMA_TOTAL = 13.8

STANDARD_IMPLIED = 110.0 / 210.0
WIN_PROFIT = 100.0 / 110.0


def _normal_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _clip(value, low, high):
    return max(low, min(high, value))


def load_game_v2_inputs(history_dir=None, advanced_dir=None, seasons=(2024, 2025, 2026)):
    """Load regular-season schedules and per-team play-by-play EPA/plays for game modeling."""
    history_dir = Path(history_dir or ROOT / "data" / "nfl-history")
    advanced_dir = Path(advanced_dir or history_dir.parent / "nfl-advanced")

    weather_hist = load_historical_weather(history_dir.parent / "nfl-weather" / "historical_weather.json")
    actual_qb_cands = defaultdict(list)
    for season in seasons:
        ps_path = history_dir / f"{season}-player_stats.csv"
        if not ps_path.is_file():
            continue
        with ps_path.open(encoding="utf-8-sig", newline="") as handle:
            for r in csv.DictReader(handle):
                if str(r.get("season_type") or "").upper() != "REG":
                    continue
                if str(r.get("position") or r.get("position_group") or "").upper() != "QB":
                    continue
                gid = str(r.get("game_id") or "").strip()
                team = team_key(r.get("team") or r.get("recent_team"))
                pid = str(r.get("player_id") or "").strip()
                att = num(r.get("attempts")) or 0.0
                if gid and team and pid and att > 0.0:
                    yds = num(r.get("passing_yards")) or 0.0
                    actual_qb_cands[(gid, team)].append((att, yds, pid))
    actual_qb_map = {}
    for key, lst in actual_qb_cands.items():
        lst.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
        actual_qb_map[key] = lst[0][2]

    games = []
    seen_ids = set()
    for season in seasons:
        path = history_dir / f"{season}-schedules.csv"
        if not path.is_file():
            continue
        with path.open(encoding="utf-8-sig", newline="") as handle:
            for g in csv.DictReader(handle):
                if str(g.get("season")) != str(season) or g.get("game_type") != "REG":
                    continue
                gid = g.get("game_id")
                if not gid or gid in seen_ids:
                    continue
                seen_ids.add(gid)
                wrec = weather_hist.get(gid) or {}
                wind_v = num(g.get("wind"))
                if wind_v is None and wrec.get("wind_mph") is not None:
                    wind_v = num(wrec.get("wind_mph"))
                temp_v = num(g.get("temp"))
                if temp_v is None and wrec.get("temp_f") is not None:
                    temp_v = num(wrec.get("temp_f"))
                games.append({
                    "game_id": gid,
                    "espn": str(g.get("espn") or ""),
                    "season": int(season),
                    "week": int(num(g.get("week")) or 0),
                    "gameday": str(g.get("gameday") or "")[:10],
                    "home_team": team_key(g.get("home_team")),
                    "away_team": team_key(g.get("away_team")),
                    "home_score": num(g.get("home_score")),
                    "away_score": num(g.get("away_score")),
                    # nflverse spread_line: positive means home team favored by X (Vegas home spread = -spread_line)
                    "spread_line": num(g.get("spread_line")),
                    "total_line": num(g.get("total_line")),
                    "home_rest": num(g.get("home_rest")),
                    "away_rest": num(g.get("away_rest")),
                    "div_game": str(g.get("div_game") or "").strip() == "1",
                    "roof": str(g.get("roof") or "").strip().lower(),
                    "stadium": g.get("stadium") or "",
                    "wind": wind_v,
                    "temp": temp_v,
                    "gust_mph": num(wrec.get("gust_mph")),
                    "precip_in": num(wrec.get("precip_in")),
                    "weather_condition": wrec.get("condition"),
                    "home_qb_id": str(g.get("home_qb_id") or "").strip(),
                    "away_qb_id": str(g.get("away_qb_id") or "").strip(),
                    "home_actual_qb_id": actual_qb_map.get((gid, team_key(g.get("home_team")))) or str(g.get("home_qb_id") or "").strip(),
                    "away_actual_qb_id": actual_qb_map.get((gid, team_key(g.get("away_team")))) or str(g.get("away_qb_id") or "").strip(),
                })
    games.sort(key=lambda r: (r["gameday"], r["game_id"]))

    adv_by_game_team = {}
    for season in seasons:
        path = advanced_dir / f"{season}-team-games.json"
        if not path.is_file():
            continue
        try:
            rows = json.loads(path.read_text()).get("rows", [])
        except (OSError, ValueError):
            continue
        for row in rows:
            gid = row.get("game_id")
            t = team_key(row.get("team"))
            if gid and t:
                adv_by_game_team[(gid, t)] = row

    return games, adv_by_game_team


def fit_nfl_team_ratings(
    games,
    adv_by_game_team,
    season,
    target_day,
    prior_ratings=None,
    half_life_days=DEFAULT_HALF_LIFE_DAYS,
    prior_w=DEFAULT_PRIOR_W,
    prior_scale=DEFAULT_PRIOR_SCALE,
    epa_weight=DEFAULT_EPA_WEIGHT,
    iterations=20,
    expected_qbs=None,
    qb_mismatch_weight=0.45,
):
    """Solve regularized opponent-adjusted Off/Def scoring+EPA and Pace strictly before target_day."""
    cutoff = date.fromisoformat(str(target_day)[:10])
    eligible = []
    for g in games:
        if g["season"] != int(season):
            continue
        if g["home_score"] is None or g["away_score"] is None or not g["gameday"]:
            continue
        gday = date.fromisoformat(g["gameday"])
        if gday >= cutoff:
            continue
        ht, at = g["home_team"], g["away_team"]
        h_adv = adv_by_game_team.get((g["game_id"], ht)) or {}
        a_adv = adv_by_game_team.get((g["game_id"], at)) or {}
        h_off = h_adv.get("offense") or {}
        a_off = a_adv.get("offense") or {}
        h_plays = num(h_off.get("plays")) or 62.0
        a_plays = num(a_off.get("plays")) or 62.0
        h_epa_pp = num(h_off.get("epa_per_play"))
        a_epa_pp = num(a_off.get("epa_per_play"))

        days_ago = max(0, (cutoff - gday).days)
        wx_cond = g.get("weather_condition")
        wx_mult = 0.55 if wx_cond == "outdoor_severe" else 0.85 if wx_cond == "outdoor_moderate" else 1.0
        w = (0.5 ** (days_ago / float(half_life_days))) * wx_mult
        eligible.append({
            "ht": ht,
            "at": at,
            "hp": float(g["home_score"]),
            "ap": float(g["away_score"]),
            "h_plays": float(h_plays),
            "a_plays": float(a_plays),
            "h_epa_pts": (float(h_epa_pp) * float(h_plays)) if h_epa_pp is not None else None,
            "a_epa_pts": (float(a_epa_pp) * float(a_plays)) if a_epa_pp is not None else None,
            "h_qb": g.get("home_actual_qb_id") or g.get("home_qb_id") or "",
            "a_qb": g.get("away_actual_qb_id") or g.get("away_qb_id") or "",
            "w": w,
        })

    if not eligible:
        if prior_ratings:
            return {
                "season": int(season),
                "as_of": str(target_day)[:10],
                "games_used": 0,
                "lg_pts": prior_ratings["lg_pts"],
                "lg_plays": prior_ratings["lg_plays"],
                "hfa": DEFAULT_HFA_PRIOR,
                "off": {t: prior_scale * v for t, v in prior_ratings["off"].items()},
                "def": {t: prior_scale * v for t, v in prior_ratings["def"].items()},
                "pace": {t: prior_scale * v for t, v in prior_ratings["pace"].items()},
            }
        return None

    sum_w = sum(g["w"] for g in eligible)
    lg_pts = sum(g["w"] * 0.5 * (g["hp"] + g["ap"]) for g in eligible) / sum_w
    lg_plays = sum(g["w"] * 0.5 * (g["h_plays"] + g["a_plays"]) for g in eligible) / sum_w
    lg_ppp = lg_pts / max(lg_plays, 45.0)
    raw_hfa = sum(g["w"] * (g["hp"] - g["ap"]) for g in eligible) / sum_w
    hfa = (sum_w * raw_hfa + 30.0 * DEFAULT_HFA_PRIOR) / (sum_w + 30.0)
    hfa_ppp = hfa / max(lg_plays, 45.0)

    # Solve per-play efficiency (pts/play blended with EPA/play) so pace is never double-counted.
    epa_obs = [g for g in eligible if g["h_epa_pts"] is not None and g["a_epa_pts"] is not None]
    epa_pp_mean = (
        sum(g["w"] * 0.5 * (g["h_epa_pts"] / g["h_plays"] + g["a_epa_pts"] / g["a_plays"]) for g in epa_obs) / sum(g["w"] for g in epa_obs)
        if epa_obs else 0.0
    )

    exp_qbs = {team_key(k): str(v).strip() for k, v in (expected_qbs or {}).items() if v}
    team_rows = defaultdict(list)
    teams = sorted({g["ht"] for g in eligible} | {g["at"] for g in eligible} | set((prior_ratings or {}).get("off", {})))
    for g in eligible:
        h_ppp = g["hp"] / max(g["h_plays"], 35.0)
        a_ppp = g["ap"] / max(g["a_plays"], 35.0)
        if g["h_epa_pts"] is not None and g["a_epa_pts"] is not None:
            h_blend = (1.0 - epa_weight) * h_ppp + epa_weight * (lg_ppp + (g["h_epa_pts"] / g["h_plays"] - epa_pp_mean))
            a_blend = (1.0 - epa_weight) * a_ppp + epa_weight * (lg_ppp + (g["a_epa_pts"] / g["a_plays"] - epa_pp_mean))
        else:
            h_blend, a_blend = h_ppp, a_ppp
        tot_plays = 0.5 * (g["h_plays"] + g["a_plays"])
        exp_h = exp_qbs.get(g["ht"])
        exp_a = exp_qbs.get(g["at"])
        h_off_w = g["w"] * (qb_mismatch_weight if (exp_h and g["h_qb"] and g["h_qb"] != exp_h) else 1.0)
        a_off_w = g["w"] * (qb_mismatch_weight if (exp_a and g["a_qb"] and g["a_qb"] != exp_a) else 1.0)
        team_rows[g["ht"]].append((g["at"], h_blend, a_blend, tot_plays, h_off_w, g["w"], 1.0))
        team_rows[g["at"]].append((g["ht"], a_blend, h_blend, tot_plays, a_off_w, g["w"], -1.0))

    p_off = (prior_ratings or {}).get("off", {})
    p_def = (prior_ratings or {}).get("def", {})
    p_pace = (prior_ratings or {}).get("pace", {})

    off_r = {t: prior_scale * p_off.get(t, 0.0) for t in teams}
    def_r = {t: prior_scale * p_def.get(t, 0.0) for t in teams}
    pace_r = {t: prior_scale * p_pace.get(t, 0.0) for t in teams}

    for _ in range(iterations):
        new_off, new_def, new_pace = {}, {}, {}
        for t in teams:
            rows = team_rows.get(t, [])
            off_w_sum = sum(r[4] for r in rows)
            def_w_sum = sum(r[5] for r in rows)
            off_denom = off_w_sum + prior_w
            def_denom = def_w_sum + prior_w
            po = prior_scale * p_off.get(t, 0.0)
            pd = prior_scale * p_def.get(t, 0.0)
            pp = prior_scale * p_pace.get(t, 0.0)
            if not rows:
                new_off[t], new_def[t], new_pace[t] = po, pd, pp
                continue
            off_num = prior_w * po + sum(ow * ((scored - lg_ppp) - def_r[opp] - 0.5 * hfa_ppp * side) for opp, scored, _, _, ow, _, side in rows)
            def_num = prior_w * pd + sum(dw * ((allowed - lg_ppp) - off_r[opp] + 0.5 * hfa_ppp * side) for opp, _, allowed, _, _, dw, side in rows)
            pace_num = prior_w * pp + sum(dw * ((plays - lg_plays) - pace_r[opp]) for opp, _, _, plays, _, dw, _ in rows)
            new_off[t] = off_num / off_denom
            new_def[t] = def_num / def_denom
            new_pace[t] = pace_num / def_denom
        mean_o = statistics.fmean(new_off.values())
        mean_d = statistics.fmean(new_def.values())
        mean_p = statistics.fmean(new_pace.values())
        off_r = {t: v - mean_o for t, v in new_off.items()}
        def_r = {t: v - mean_d for t, v in new_def.items()}
        pace_r = {t: v - mean_p for t, v in new_pace.items()}

    return {
        "season": int(season),
        "as_of": str(target_day)[:10],
        "games_used": len(eligible),
        "lg_pts": lg_pts,
        "lg_ppp": lg_ppp,
        "lg_plays": lg_plays,
        "hfa": hfa,
        "hfa_ppp": hfa_ppp,
        "off": off_r,
        "def": def_r,
        "pace": pace_r,
    }


def _env_total_delta(game_meta, live_weather=None):
    roof_raw = str((game_meta or {}).get("roof") or "").strip().lower()
    if roof_raw in {"dome", "closed"}:
        is_indoor = True
    elif roof_raw in {"outdoors", "open"}:
        is_indoor = False
    else:
        inferred = classify_roof({"fullName": (game_meta or {}).get("stadium")}, (game_meta or {}).get("home_team"))
        is_indoor = inferred == "dome"

    if is_indoor:
        return 0.8

    wind = num((game_meta or {}).get("wind"))
    temp = num((game_meta or {}).get("temp"))
    gust = num((game_meta or {}).get("gust_mph"))
    precip = num((game_meta or {}).get("precip_in"))
    if live_weather:
        vals = (live_weather.get("forecast") or {}).get("values") or {}
        if vals.get("wind_speed_10m") is not None:
            wind = num(vals.get("wind_speed_10m"))
        if vals.get("wind_gusts_10m") is not None:
            gust = num(vals.get("wind_gusts_10m"))
        if vals.get("temperature_2m") is not None:
            temp = num(vals.get("temperature_2m"))
        if vals.get("precipitation") is not None:
            precip = (num(vals.get("precipitation")) or 0.0) * 2.5
    delta = 0.0
    if (wind is not None and wind >= 15.0) or (gust is not None and gust >= 30.0):
        delta -= 2.2
    if precip is not None and precip >= 0.15:
        delta -= 1.5
    if temp is not None and temp <= 32.0:
        delta -= 0.8
    return delta


def predict_nfl_game_v2(
    ratings,
    home_team,
    away_team,
    game_meta=None,
    home_abs=None,
    away_abs=None,
    live_weather=None,
    calibration=None,
):
    """Project Home/Away points, Margin (home - away), and Total for one NFL game."""
    if not ratings:
        return None
    ht = team_key(home_team)
    at = team_key(away_team)
    lg_plays = ratings["lg_plays"]
    lg_ppp = ratings.get("lg_ppp") or (ratings["lg_pts"] / max(lg_plays, 45.0))
    hfa_ppp = ratings.get("hfa_ppp") or (ratings["hfa"] / max(lg_plays, 45.0))

    ho = ratings["off"].get(ht, 0.0)
    hd = ratings["def"].get(ht, 0.0)
    hp = ratings["pace"].get(ht, 0.0)
    ao = ratings["off"].get(at, 0.0)
    ad = ratings["def"].get(at, 0.0)
    ap = ratings["pace"].get(at, 0.0)

    proj_plays = _clip(lg_plays + DEFAULT_PACE_DAMP * (hp + ap), 52.0, 74.0)
    pace_mult = proj_plays / max(lg_plays, 45.0)
    home_pts = max(6.0, (lg_ppp + ho + ad + 0.5 * hfa_ppp) * proj_plays)
    away_pts = max(6.0, (lg_ppp + ao + hd - 0.5 * hfa_ppp) * proj_plays)

    # Rest differential (e.g., coming off bye / mini-bye vs short week)
    hr = num((game_meta or {}).get("home_rest"))
    ar = num((game_meta or {}).get("away_rest"))
    rest_delta = 0.0
    if hr is not None and ar is not None:
        diff = _clip(hr - ar, -7.0, 7.0)
        if abs(diff) >= 2.0:
            rest_delta = diff * DEFAULT_REST_PTS_PER_DAY
            home_pts += 0.5 * rest_delta
            away_pts -= 0.5 * rest_delta

    # Indoor dome / outdoor wind & cold total shift
    env_delta = _env_total_delta(game_meta, live_weather=live_weather)
    home_pts += 0.5 * env_delta
    away_pts += 0.5 * env_delta

    # Live injury impact (new QB out, 2+ OL out, new high-usage WR/RB out)
    def _team_inj_pen(abs_info):
        if not abs_info:
            return 0.0
        pen = 0.0
        if abs_info.get("qbOut"):
            pen += 4.5
        if int(abs_info.get("olOutCount") or 0) >= 2:
            pen += 1.0
        vac_tgt = sum(r.get("avgTargets") or 0.0 for r in abs_info.get("newOutWrTe", []))
        vac_car = sum(r.get("avgCarries") or 0.0 for r in abs_info.get("newOutRb", []))
        pen += min(1.5, 0.12 * vac_tgt)
        pen += min(1.0, 0.06 * vac_car)
        return round(min(6.5, pen), 2)

    h_pen = _team_inj_pen(home_abs)
    a_pen = _team_inj_pen(away_abs)
    home_pts = max(6.0, home_pts - h_pen)
    away_pts = max(6.0, away_pts - a_pen)

    cal = calibration or {}
    margin_bias = float(cal.get("marginBias") or 0.0)
    total_bias = float(cal.get("totalBias") or 0.0)
    proj_margin = (home_pts - away_pts) + margin_bias
    proj_total = (home_pts + away_pts) + total_bias
    adj_home = 0.5 * (proj_total + proj_margin)
    adj_away = 0.5 * (proj_total - proj_margin)

    return {
        "homeTeam": ht,
        "awayTeam": at,
        "projHomePts": round(adj_home, 2),
        "projAwayPts": round(adj_away, 2),
        "projMargin": round(proj_margin, 2),
        "projTotal": round(proj_total, 2),
        "paceMult": round(pace_mult, 4),
        "restDelta": round(rest_delta, 2),
        "envTotalDelta": round(env_delta, 2),
        "homeInjPenalty": h_pen,
        "awayInjPenalty": a_pen,
    }


def calibrated_nfl_game_probs(proj_margin, proj_total, vegas_home_spread=None, vegas_total=None, calibration=None):
    """Compute calibrated Win, ATS Spread, and Total probabilities using 2025 OOF empirical residuals."""
    cal = calibration or {}
    m_res = cal.get("marginResiduals")
    t_res = cal.get("totalResiduals")
    sig_m = float(cal.get("sigmaMargin") or DEFAULT_SIGMA_MARGIN)
    sig_t = float(cal.get("sigmaTotal") or DEFAULT_SIGMA_TOTAL)

    result = {}
    if m_res and len(m_res) >= 30:
        n = len(m_res)
        wins = sum(1 for r in m_res if round(proj_margin + r) > 0)
        ties = sum(1 for r in m_res if round(proj_margin + r) == 0)
        result["homeWinProb"] = round((wins + 0.5 * ties) / n, 4)
        result["awayWinProb"] = round(1.0 - result["homeWinProb"], 4)
        if vegas_home_spread is not None:
            # Home covers when actual_margin + vegas_home_spread > 0 (e.g. home -3.5 needs margin >= 4)
            cov = sum(1 for r in m_res if (round(proj_margin + r) + vegas_home_spread) > 0)
            push = sum(1 for r in m_res if (round(proj_margin + r) + vegas_home_spread) == 0)
            loss = n - cov - push
            result["homeCoverProb"] = round(cov / n, 4)
            result["awayCoverProb"] = round(loss / n, 4)
            result["spreadPushProb"] = round(push / n, 4)
    else:
        hw = _normal_cdf(proj_margin / sig_m)
        result["homeWinProb"] = round(hw, 4)
        result["awayWinProb"] = round(1.0 - hw, 4)
        if vegas_home_spread is not None:
            threshold = -float(vegas_home_spread)
            if float(threshold).is_integer():
                cov = 1.0 - _normal_cdf((threshold + 0.5 - proj_margin) / sig_m)
                loss = _normal_cdf((threshold - 0.5 - proj_margin) / sig_m)
                push = max(0.0, 1.0 - cov - loss)
            else:
                cov = 1.0 - _normal_cdf((threshold - proj_margin) / sig_m)
                loss = 1.0 - cov
                push = 0.0
            result["homeCoverProb"] = round(cov, 4)
            result["awayCoverProb"] = round(loss, 4)
            result["spreadPushProb"] = round(push, 4)

    if vegas_total is not None:
        if t_res and len(t_res) >= 30:
            n = len(t_res)
            ov = sum(1 for r in t_res if max(0, round(proj_total + r)) > vegas_total)
            push = sum(1 for r in t_res if max(0, round(proj_total + r)) == vegas_total)
            un = n - ov - push
            result["overProb"] = round(ov / n, 4)
            result["underProb"] = round(un / n, 4)
            result["totalPushProb"] = round(push / n, 4)
        else:
            if float(vegas_total).is_integer():
                ov = 1.0 - _normal_cdf((vegas_total + 0.5 - proj_total) / sig_t)
                un = _normal_cdf((vegas_total - 0.5 - proj_total) / sig_t)
                push = max(0.0, 1.0 - ov - un)
            else:
                ov = 1.0 - _normal_cdf((vegas_total - proj_total) / sig_t)
                un = 1.0 - ov
                push = 0.0
            result["overProb"] = round(ov, 4)
            result["underProb"] = round(un, 4)
            result["totalPushProb"] = round(push, 4)
    return result


def backtest_nfl_game_v2(history_dir=None, advanced_dir=None, out_dir=None):
    """Strictly prior-day walk-forward backtest on 2025 (calibration) and 2026 Weeks 1-12 (OOS)."""
    out_dir = Path(out_dir or OUT_DIR)
    games, adv = load_game_v2_inputs(history_dir=history_dir, advanced_dir=advanced_dir)

    prior_by_season = {}
    for yr in (2024, 2025):
        prior_by_season[yr + 1] = fit_nfl_team_ratings(games, adv, yr, f"{yr + 1}-03-01", prior_ratings=prior_by_season.get(yr))

    def _run_season(yr, calibration=None):
        season_games = [g for g in games if g["season"] == yr and g["home_score"] is not None and g["away_score"] is not None]
        by_day = defaultdict(list)
        for g in season_games:
            by_day[g["gameday"]].append(g)
        preds = []
        for day in sorted(by_day):
            day_expected_qbs = {}
            for g in by_day[day]:
                hq = g.get("home_actual_qb_id") or g.get("home_qb_id")
                aq = g.get("away_actual_qb_id") or g.get("away_qb_id")
                if hq:
                    day_expected_qbs[g["home_team"]] = hq
                if aq:
                    day_expected_qbs[g["away_team"]] = aq
            ratings = fit_nfl_team_ratings(games, adv, yr, day, prior_ratings=prior_by_season.get(yr), expected_qbs=day_expected_qbs)
            for g in by_day[day]:
                pred = predict_nfl_game_v2(ratings, g["home_team"], g["away_team"], game_meta=g, calibration=calibration)
                if not pred:
                    continue
                actual_margin = g["home_score"] - g["away_score"]
                actual_total = g["home_score"] + g["away_score"]
                # Convert nflverse spread_line (positive = home favored) to Vegas home spread (-spread_line)
                dk_home_spread = -g["spread_line"] if g["spread_line"] is not None else None
                probs = calibrated_nfl_game_probs(
                    pred["projMargin"], pred["projTotal"],
                    vegas_home_spread=dk_home_spread, vegas_total=g["total_line"], calibration=calibration,
                )
                preds.append({
                    **g,
                    **pred,
                    "actualMargin": actual_margin,
                    "actualTotal": actual_total,
                    "dkHomeSpread": dk_home_spread,
                    "probs": probs,
                })
        return preds

    oof_2025 = _run_season(2025, calibration=None)
    m_res_2025 = [round(r["actualMargin"] - r["projMargin"], 3) for r in oof_2025]
    t_res_2025 = [round(r["actualTotal"] - r["projTotal"], 3) for r in oof_2025]
    m_bias = statistics.fmean(m_res_2025) if m_res_2025 else 0.0
    t_bias = statistics.fmean(t_res_2025) if t_res_2025 else 0.0
    cal_2025 = {
        "marginBias": round(m_bias, 4),
        "totalBias": round(t_bias, 4),
        "sigmaMargin": round(statistics.pstdev(m_res_2025), 4) if len(m_res_2025) > 1 else DEFAULT_SIGMA_MARGIN,
        "sigmaTotal": round(statistics.pstdev(t_res_2025), 4) if len(t_res_2025) > 1 else DEFAULT_SIGMA_TOTAL,
        "marginResiduals": [round(r - m_bias, 3) for r in m_res_2025],
        "totalResiduals": [round(r - t_bias, 3) for r in t_res_2025],
    }

    oos_2026 = _run_season(2026, calibration=cal_2025)

    def _eval_slice(rows):
        if not rows:
            return {}
        m_err = [abs(r["actualMargin"] - r["projMargin"]) for r in rows]
        t_err = [abs(r["actualTotal"] - r["projTotal"]) for r in rows]
        veg_m_err = [abs(r["actualMargin"] - r["spread_line"]) for r in rows if r["spread_line"] is not None]
        veg_t_err = [abs(r["actualTotal"] - r["total_line"]) for r in rows if r["total_line"] is not None]
        win_brier = []
        for r in rows:
            y = 1.0 if r["actualMargin"] > 0 else 0.0 if r["actualMargin"] < 0 else 0.5
            win_brier.append((r["probs"]["homeWinProb"] - y) ** 2)

        def _ats_ou(min_edge):
            sp_w = sp_l = sp_p = 0
            tot_w = tot_l = tot_p = 0
            for r in rows:
                pr = r["probs"]
                if r["dkHomeSpread"] is not None and "homeCoverProb" in pr:
                    settled = max(1e-6, 1.0 - pr.get("spreadPushProb", 0.0))
                    he = pr["homeCoverProb"] / settled - STANDARD_IMPLIED
                    ae = pr["awayCoverProb"] / settled - STANDARD_IMPLIED
                    if max(he, ae) >= min_edge:
                        val = r["actualMargin"] + r["dkHomeSpread"]
                        if val == 0:
                            sp_p += 1
                        elif (he >= ae and val > 0) or (ae > he and val < 0):
                            sp_w += 1
                        else:
                            sp_l += 1
                if r["total_line"] is not None and "overProb" in pr:
                    settled = max(1e-6, 1.0 - pr.get("totalPushProb", 0.0))
                    oe = pr["overProb"] / settled - STANDARD_IMPLIED
                    ue = pr["underProb"] / settled - STANDARD_IMPLIED
                    if max(oe, ue) >= min_edge:
                        if r["actualTotal"] == r["total_line"]:
                            tot_p += 1
                        elif (oe >= ue and r["actualTotal"] > r["total_line"]) or (ue > oe and r["actualTotal"] < r["total_line"]):
                            tot_w += 1
                        else:
                            tot_l += 1
            sp_dec = sp_w + sp_l
            tot_dec = tot_w + tot_l
            sp_u = round(sp_w * WIN_PROFIT - sp_l, 2)
            tot_u = round(tot_w * WIN_PROFIT - tot_l, 2)
            return {
                "spread": {"record": f"{sp_w}-{sp_l}-{sp_p}", "winPct": round(100 * sp_w / sp_dec, 1) if sp_dec else None, "units": sp_u, "roiPct": round(100 * sp_u / sp_dec, 1) if sp_dec else None},
                "total": {"record": f"{tot_w}-{tot_l}-{tot_p}", "winPct": round(100 * tot_w / tot_dec, 1) if tot_dec else None, "units": tot_u, "roiPct": round(100 * tot_u / tot_dec, 1) if tot_dec else None},
            }

        return {
            "games": len(rows),
            "marginMae": round(statistics.fmean(m_err), 3),
            "vegasMarginMae": round(statistics.fmean(veg_m_err), 3) if veg_m_err else None,
            "totalMae": round(statistics.fmean(t_err), 3),
            "vegasTotalMae": round(statistics.fmean(veg_t_err), 3) if veg_t_err else None,
            "winBrier": round(statistics.fmean(win_brier), 4),
            "edge3pct": _ats_ou(0.03),
            "edge5pct": _ats_ou(0.05),
            "edge7pct": _ats_ou(0.07),
        }

    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "model_version": "nfl-game-v2.0",
        "calibration_2025": cal_2025,
        "oof_2025_summary": _eval_slice(oof_2025),
        "oos_2026_summary": _eval_slice(oos_2026),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = (out_dir / "latest.json").with_suffix(".tmp")
    tmp.write_text(json.dumps(report, indent=2) + "\n")
    tmp.replace(out_dir / "latest.json")
    return report


def load_saved_calibration(path=REPORT_PATH):
    path = Path(path)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text()).get("calibration_2025")
    except (OSError, ValueError):
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    rep = backtest_nfl_game_v2()
    summary = {k: v for k, v in rep.items() if k != "calibration_2025"}
    summary["calibration_meta"] = {k: v for k, v in rep["calibration_2025"].items() if not k.endswith("Residuals")}
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
