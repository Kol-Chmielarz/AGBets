"""NBA Game Model v2: Adjusted Efficiency x Pace, rest, value-weighted new injuries, and calibrated probabilities.

Strictly prior-day walk-forward solver and real DraftKings spread/total market-line backtester.
Does not modify frozen game-v1 artifacts or the L10 baseline.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
import json
import math
from pathlib import Path
import statistics
import time
import urllib.request

from nba.util import finite_number

ROOT = Path(__file__).resolve().parents[1]
TEAM_CONTEXT_PATH = ROOT / "data" / "history" / "team_context.json"
OUT_DIR = ROOT / "data" / "experiments" / "game-v2"
ODDS_CACHE_PATH = OUT_DIR / "espn_game_odds.json"
REPORT_PATH = OUT_DIR / "latest.json"

L10_MARGIN_BIAS = 2.2066702830557507
L10_TOTAL_BIAS = -0.2509681171319106

DEFAULT_HALF_LIFE_DAYS = 28.0
DEFAULT_PRIOR_W = 4.0
DEFAULT_PRIOR_SCALE = 0.55
DEFAULT_PACE_HALF_LIFE_DAYS = 28.0
DEFAULT_PACE_PRIOR_W = 1.5
DEFAULT_PACE_PRIOR_SCALE = 0.65
DEFAULT_PACE_DAMP = 1.0
DEFAULT_TOTAL_EFF_HALF_LIFE_DAYS = 45.0
DEFAULT_TOTAL_EFF_PRIOR_W = 10.0
DEFAULT_TOTAL_EFF_PRIOR_SCALE = 0.55
DEFAULT_B2B_MARGIN_PEN = 2.0
DEFAULT_B2B_TOTAL_PEN = 0.0
DEFAULT_SIGMA_MARGIN = 14.081
DEFAULT_SIGMA_TOTAL = 18.06

STANDARD_IMPLIED = 110.0 / 210.0
WIN_PROFIT = 100.0 / 110.0


def _normal_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _clip(value, low, high):
    return max(low, min(high, value))


def fit_efficiency_ratings(
    games,
    target_day,
    prior_ratings=None,
    half_life_days=DEFAULT_HALF_LIFE_DAYS,
    prior_w=DEFAULT_PRIOR_W,
    prior_scale=DEFAULT_PRIOR_SCALE,
    pace_half_life_days=DEFAULT_PACE_HALF_LIFE_DAYS,
    pace_prior_w=DEFAULT_PACE_PRIOR_W,
    pace_prior_scale=DEFAULT_PACE_PRIOR_SCALE,
    total_eff_half_life_days=DEFAULT_TOTAL_EFF_HALF_LIFE_DAYS,
    total_eff_prior_w=DEFAULT_TOTAL_EFF_PRIOR_W,
    total_eff_prior_scale=DEFAULT_TOTAL_EFF_PRIOR_SCALE,
    iterations=20,
):
    """Solve regularized Adjusted OffRtg, DefRtg, Pace, and HCA strictly from games before target_day."""
    cutoff = date.fromisoformat(str(target_day)[:10])
    eligible = []
    for g in games:
        if not g.get("countsTowardRegularSeason", True):
            continue
        day_str = str(g.get("day") or "")[:10]
        if not day_str:
            continue
        gday = date.fromisoformat(day_str)
        if gday >= cutoff:
            continue
        poss = finite_number(g.get("estimatedPossessions"))
        pace = finite_number(g.get("pace48"))
        home = g.get("home") or {}
        away = g.get("away") or {}
        hp = finite_number(home.get("points"))
        ap = finite_number(away.get("points"))
        hid = str(home.get("id") or "")
        aid = str(away.get("id") or "")
        if not hid or not aid or None in (poss, pace, hp, ap) or poss < 60 or pace < 70:
            continue
        days_ago = max(0, (cutoff - gday).days)
        eligible.append({
            "hid": hid,
            "aid": aid,
            "h_ortg": (hp / poss) * 100.0,
            "a_ortg": (ap / poss) * 100.0,
            "total": hp + ap,
            "pace": pace,
            "w": 0.5 ** (days_ago / float(half_life_days)),
            "wp": 0.5 ** (days_ago / float(pace_half_life_days)),
            "wt": 0.5 ** (days_ago / float(total_eff_half_life_days)),
        })

    if not eligible:
        return None

    sum_w = sum(g["w"] for g in eligible)
    sum_wp = sum(g["wp"] for g in eligible)
    sum_wt = sum(g["wt"] for g in eligible)
    lg_ortg = sum(g["w"] * 0.5 * (g["h_ortg"] + g["a_ortg"]) for g in eligible) / sum_w
    total_lg_ortg = sum(g["wt"] * 0.5 * (g["h_ortg"] + g["a_ortg"]) for g in eligible) / sum_wt
    lg_pace = sum(g["wp"] * g["pace"] for g in eligible) / sum_wp
    weighted_actual_total = sum(g["wt"] * g["total"] for g in eligible) / sum_wt
    ot_total_bias = round(weighted_actual_total - (2.0 * lg_pace * total_lg_ortg / 100.0), 4)
    raw_hca = sum(g["w"] * (g["h_ortg"] - g["a_ortg"]) for g in eligible) / sum_w
    # Shrink HCA toward NBA empirical ~2.4 pts/100 when sample is small
    hca = (sum_w * raw_hca + 25.0 * 2.4) / (sum_w + 25.0)

    teams = sorted({g["hid"] for g in eligible} | {g["aid"] for g in eligible})
    p_off = (prior_ratings or {}).get("off", {})
    p_def = (prior_ratings or {}).get("def", {})
    p_pace = (prior_ratings or {}).get("pace", {})
    p_tot_off = (prior_ratings or {}).get("totalOff") or p_off
    p_tot_def = (prior_ratings or {}).get("totalDef") or p_def

    off_r = {t: prior_scale * p_off.get(t, 0.0) for t in teams}
    def_r = {t: prior_scale * p_def.get(t, 0.0) for t in teams}
    pace_r = {t: pace_prior_scale * p_pace.get(t, 0.0) for t in teams}
    tot_off_r = {t: total_eff_prior_scale * p_tot_off.get(t, 0.0) for t in teams}
    tot_def_r = {t: total_eff_prior_scale * p_tot_def.get(t, 0.0) for t in teams}

    team_games = defaultdict(list)
    for g in eligible:
        team_games[g["hid"]].append((g["aid"], g["h_ortg"], g["a_ortg"], g["pace"], g["w"], g["wp"], g["wt"], 1.0))
        team_games[g["aid"]].append((g["hid"], g["a_ortg"], g["h_ortg"], g["pace"], g["w"], g["wp"], g["wt"], -1.0))

    for _ in range(iterations):
        new_off, new_def, new_pace, new_tot_off, new_tot_def = {}, {}, {}, {}, {}
        for t in teams:
            rows = team_games[t]
            w_sum = sum(r[4] for r in rows)
            wp_sum = sum(r[5] for r in rows)
            wt_sum = sum(r[6] for r in rows)
            o_num = prior_w * (prior_scale * p_off.get(t, 0.0))
            d_num = prior_w * (prior_scale * p_def.get(t, 0.0))
            p_num = pace_prior_w * (pace_prior_scale * p_pace.get(t, 0.0))
            to_num = total_eff_prior_w * (total_eff_prior_scale * p_tot_off.get(t, 0.0))
            td_num = total_eff_prior_w * (total_eff_prior_scale * p_tot_def.get(t, 0.0))
            for opp, own_o, opp_o, pace_val, w, wp, wt, hsign in rows:
                o_num += w * (own_o - lg_ortg - def_r[opp] - 0.5 * hsign * hca)
                d_num += w * (opp_o - lg_ortg - off_r[opp] + 0.5 * hsign * hca)
                p_num += wp * (pace_val - lg_pace - pace_r[opp])
                to_num += wt * (own_o - total_lg_ortg - tot_def_r[opp] - 0.5 * hsign * hca)
                td_num += wt * (opp_o - total_lg_ortg - tot_off_r[opp] + 0.5 * hsign * hca)
            new_off[t] = o_num / (prior_w + w_sum)
            new_def[t] = d_num / (prior_w + w_sum)
            new_pace[t] = p_num / (pace_prior_w + wp_sum)
            new_tot_off[t] = to_num / (total_eff_prior_w + wt_sum)
            new_tot_def[t] = td_num / (total_eff_prior_w + wt_sum)
        mo = statistics.fmean(new_off.values())
        md = statistics.fmean(new_def.values())
        mp = statistics.fmean(new_pace.values())
        mto = statistics.fmean(new_tot_off.values())
        mtd = statistics.fmean(new_tot_def.values())
        off_r = {t: v - mo for t, v in new_off.items()}
        def_r = {t: v - md for t, v in new_def.items()}
        pace_r = {t: v - mp for t, v in new_pace.items()}
        tot_off_r = {t: v - mto for t, v in new_tot_off.items()}
        tot_def_r = {t: v - mtd for t, v in new_tot_def.items()}

    return {
        "asOf": str(cutoff),
        "games": len(eligible),
        "lgOrtg": lg_ortg,
        "totalLgOrtg": total_lg_ortg,
        "lgPace": lg_pace,
        "otTotalBias": ot_total_bias,
        "hca": hca,
        "off": off_r,
        "def": def_r,
        "totalOff": tot_off_r,
        "totalDef": tot_def_r,
        "pace": pace_r,
    }


def load_season_records(target_day, extra_games=None, context_path=TEAM_CONTEXT_PATH):
    """Return deduplicated current-season normalized game records strictly prior to target_day."""
    path = Path(context_path)
    tc = None
    if path.is_file():
        try:
            tc = json.loads(path.read_text())
        except (OSError, ValueError):
            tc = None
    day_str = str(target_day)[:10]
    day_obj = date.fromisoformat(day_str)
    target_season = day_obj.year + (day_obj.month >= 9)
    by_id = {
        str(g["id"]): g
        for g in (tc or {}).get("records", [])
        if g.get("season") == target_season and str(g.get("day") or "")[:10] < day_str
    }
    for g in extra_games or []:
        if g and g.get("id") and str(g.get("day") or "")[:10] < day_str:
            if g.get("season") in (None, target_season):
                by_id[str(g["id"])] = g
    return list(by_id.values())


def load_live_efficiency_ratings(target_day, extra_games=None, context_path=TEAM_CONTEXT_PATH):
    """Build current-season Adjusted Efficiency x Pace ratings strictly prior to target_day."""
    path = Path(context_path)
    tc = None
    if path.is_file():
        try:
            tc = json.loads(path.read_text())
        except (OSError, ValueError):
            tc = None
    day_obj = date.fromisoformat(str(target_day)[:10])
    target_season = day_obj.year + (day_obj.month >= 9)
    prior_games = [g for g in (tc or {}).get("records", []) if g.get("season") == target_season - 1]
    prior_ratings = (
        fit_efficiency_ratings(prior_games, f"{target_season - 1}-09-01")
        if prior_games
        else None
    )
    by_id = {
        str(g["id"]): g
        for g in (tc or {}).get("records", [])
        if g.get("season") == target_season
    }
    for g in extra_games or []:
        if g and g.get("id"):
            by_id[str(g["id"])] = g
    if not by_id or (tc is None and len(by_id) < 40):
        return None
    prior_w = DEFAULT_PRIOR_W if prior_ratings is not None else 12.0
    pace_prior_w = DEFAULT_PACE_PRIOR_W if prior_ratings is not None else 3.0
    total_eff_prior_w = DEFAULT_TOTAL_EFF_PRIOR_W if prior_ratings is not None else 14.0
    return fit_efficiency_ratings(
        list(by_id.values()),
        target_day,
        prior_ratings=prior_ratings,
        prior_w=prior_w,
        pace_prior_w=pace_prior_w,
        total_eff_prior_w=total_eff_prior_w,
    )


def game_injury_adjustment(home_absences, away_absences):
    """Value-weighted adjustment for NEW starter Out absences and returning high-usage stars."""
    def _team_shift(absences, side):
        new_out = (absences or {}).get("newOut", [])
        raw_impact = 0.0
        scoring_impact = 0.0
        def_specialist_out = False
        for p in new_out:
            mins = finite_number(p.get("avgMinutes")) or 0.0
            pts = finite_number(p.get("avgPoints"))
            if pts is not None:
                imp = min(4.5, 0.08 * mins + 0.08 * pts)
                if pts >= 15.0:
                    scoring_impact += imp
                elif mins >= 25.0 and pts < 14.0:
                    def_specialist_out = True
            else:
                imp = min(4.5, 0.11 * mins)
            raw_impact += imp
        # Backups absorb ~50% of vacated value; cap conservatively at 5.5 pts/team
        shift = min(5.5, 0.50 * raw_impact)
        off_shift = min(5.5, 0.50 * scoring_impact)

        returning = []
        ret_raw = 0.0
        for p in (absences or {}).get("returningStars", []):
            mins = finite_number(p.get("avgMinutes")) or 0.0
            pts = finite_number(p.get("avgPoints"))
            if pts is not None and (pts >= 15.0 or (mins >= 26.0 and pts >= 12.0)):
                ret_imp = min(4.5, 0.08 * mins + 0.08 * pts)
                ret_raw += ret_imp
                returning.append({
                    "team": side,
                    "name": p.get("name") or "Unknown",
                    "avgPoints": round(pts, 1),
                    "avgMinutes": round(mins, 1),
                })
        ret_boost = min(3.5, 0.35 * 0.50 * ret_raw)

        q_stars = sum(
            1 for q in (absences or {}).get("questionable", [])
            if (finite_number(q.get("avgMinutes")) or 0.0) >= 26.0
        )
        return round(shift, 2), round(off_shift, 2), round(ret_boost, 2), returning, q_stars, def_specialist_out

    home_loss, home_off_loss, home_ret_boost, home_ret, home_q_stars, home_def_out = _team_shift(home_absences, "home")
    away_loss, away_off_loss, away_ret_boost, away_ret, away_q_stars, away_def_out = _team_shift(away_absences, "away")
    returning_stars = home_ret + away_ret
    ret_total_boost = min(3.5, home_ret_boost + away_ret_boost)
    out_total_drop = min(2.5, 0.25 * (home_off_loss + away_off_loss))
    return {
        "homeInjuryPenalty": home_loss,
        "awayInjuryPenalty": away_loss,
        "marginShift": round(away_loss - home_loss, 2),
        "totalShift": round(ret_total_boost - out_total_drop, 2),
        "defensiveAbsenceFlag": bool(home_def_out or away_def_out),
        "returningStars": returning_stars,
        "returningStarFlag": bool(returning_stars),
        "questionableStars": home_q_stars + away_q_stars,
        "waitForOfficialReport": (home_q_stars + away_q_stars) >= 2,
    }


def predict_game_v2(
    ratings,
    home_id,
    away_id,
    home_b2b=False,
    away_b2b=False,
    b2b_margin_pen=DEFAULT_B2B_MARGIN_PEN,
    b2b_total_pen=DEFAULT_B2B_TOTAL_PEN,
    pace_damp=DEFAULT_PACE_DAMP,
    injury_adj=None,
):
    """Project home/away points, margin, and total from Adjusted Efficiency x Pace + rest + new injuries."""
    if not ratings:
        return None
    hid, aid = str(home_id), str(away_id)
    if hid not in ratings["off"] or aid not in ratings["off"]:
        return None
    lg_ortg = ratings["lgOrtg"]
    lg_pace = ratings["lgPace"]
    hca = ratings["hca"]

    proj_poss = lg_pace + pace_damp * (ratings["pace"][hid] + ratings["pace"][aid])
    proj_poss = _clip(proj_poss, 88.0, 114.0)
    h_ortg_m = lg_ortg + ratings["off"][hid] + ratings["def"][aid] + 0.5 * hca
    a_ortg_m = lg_ortg + ratings["off"][aid] + ratings["def"][hid] - 0.5 * hca
    margin = (proj_poss * (h_ortg_m - a_ortg_m) / 100.0) + b2b_margin_pen * (int(bool(away_b2b)) - int(bool(home_b2b)))

    tot_off = ratings.get("totalOff") or ratings["off"]
    tot_def = ratings.get("totalDef") or ratings["def"]
    tot_lg_ortg = ratings.get("totalLgOrtg", lg_ortg)
    h_ortg_t = tot_lg_ortg + tot_off[hid] + tot_def[aid] + 0.5 * hca
    a_ortg_t = tot_lg_ortg + tot_off[aid] + tot_def[hid] - 0.5 * hca
    total = (
        (proj_poss * (h_ortg_t + a_ortg_t) / 100.0)
        + ratings.get("otTotalBias", 0.0)
        + b2b_total_pen * (int(bool(home_b2b)) + int(bool(away_b2b)))
    )

    if injury_adj:
        margin += injury_adj.get("marginShift", 0.0)
        total += injury_adj.get("totalShift", 0.0)

    return {
        "projHomePts": round((total + margin) / 2.0, 2),
        "projAwayPts": round((total - margin) / 2.0, 2),
        "projMargin": round(margin, 2),
        "projTotal": round(total, 2),
        "projPoss": round(proj_poss, 2),
        "homeB2B": bool(home_b2b),
        "awayB2B": bool(away_b2b),
        "homeNetRtg": round(ratings["off"][hid] - ratings["def"][hid], 2),
        "awayNetRtg": round(ratings["off"][aid] - ratings["def"][aid], 2),
        "injuryAdj": injury_adj,
    }


def game_probabilities(
    proj_margin,
    proj_total,
    home_spread=None,
    market_total=None,
    sigma_margin=DEFAULT_SIGMA_MARGIN,
    sigma_total=DEFAULT_SIGMA_TOTAL,
):
    """Calibrated Normal CDF probabilities for spread cover, game winner (ML/Kalshi), and O/U total."""
    out = {}
    if proj_margin is not None and sigma_margin > 0:
        home_win = _normal_cdf(proj_margin / sigma_margin)
        out["homeWinProb"] = round(home_win, 4)
        out["awayWinProb"] = round(1.0 - home_win, 4)
        if home_spread is not None:
            # Home covers if actual_margin + home_spread > 0 -> actual_margin > -home_spread
            thresh = -float(home_spread)
            if float(home_spread).is_integer():
                p_away = _normal_cdf((thresh - 0.5 - proj_margin) / sigma_margin)
                p_le = _normal_cdf((thresh + 0.5 - proj_margin) / sigma_margin)
                p_push = max(0.0, p_le - p_away)
                p_home = max(0.0, 1.0 - p_le)
            else:
                p_away = _normal_cdf((thresh - proj_margin) / sigma_margin)
                p_push = 0.0
                p_home = max(0.0, 1.0 - p_away)
            out["homeCoverProb"] = round(p_home, 4)
            out["awayCoverProb"] = round(p_away, 4)
            out["spreadPushProb"] = round(p_push, 4)
    if proj_total is not None and market_total is not None and sigma_total > 0:
        t_line = float(market_total)
        if t_line.is_integer():
            p_under = _normal_cdf((t_line - 0.5 - proj_total) / sigma_total)
            p_le = _normal_cdf((t_line + 0.5 - proj_total) / sigma_total)
            p_push = max(0.0, p_le - p_under)
            p_over = max(0.0, 1.0 - p_le)
        else:
            p_under = _normal_cdf((t_line - proj_total) / sigma_total)
            p_push = 0.0
            p_over = max(0.0, 1.0 - p_under)
        out["overProb"] = round(p_over, 4)
        out["underProb"] = round(p_under, 4)
        out["totalPushProb"] = round(p_push, 4)
    return out


def _fetch_espn_game_odds(event_id):
    url = f"https://sports.core.api.espn.com/v2/sports/basketball/leagues/nba/events/{event_id}/competitions/{event_id}/odds"
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode())
            items = data.get("items", [])
            if not items:
                return str(event_id), None, "empty"
            dk = next((x for x in items if str((x.get("provider") or {}).get("id")) == "100"), items[0])
            close_spread = finite_number(dk.get("spread"))
            close_total = finite_number(dk.get("overUnder"))
            open_spread = finite_number(((dk.get("homeTeamOdds") or {}).get("open") or {}).get("pointSpread", {}).get("american"))
            if open_spread is None:
                open_spread = finite_number(((dk.get("homeTeamOdds") or {}).get("open") or {}).get("pointSpread", {}).get("alternateDisplayValue"))
            open_total = finite_number(((dk.get("total") or {}).get("over") or {}).get("open", {}).get("line", "").lstrip("oO")) if isinstance(((dk.get("total") or {}).get("over") or {}).get("open", {}).get("line"), str) else None
            return str(event_id), {
                "provider": (dk.get("provider") or {}).get("name") or "DraftKings",
                "closeSpread": close_spread,
                "openSpread": open_spread,
                "closeTotal": close_total,
                "openTotal": open_total,
            }, None
        except Exception as exc:
            if attempt < 2:
                time.sleep(0.3 * (attempt + 1))
            else:
                return str(event_id), None, str(exc)
    return str(event_id), None, "failed"


def collect_espn_nba_odds(records, cache_path=ODDS_CACHE_PATH, refresh=False):
    """Fetch & cache DraftKings spreads/totals for 2026 (>= 2026-02-01) and all 2027 games."""
    cache_path = Path(cache_path)
    cached = {}
    if cache_path.is_file() and not refresh:
        try:
            cached = json.loads(cache_path.read_text()).get("games", {})
        except (OSError, ValueError):
            cached = {}

    target_ids = [
        str(g["id"]) for g in records
        if g.get("countsTowardRegularSeason", True)
        and (
            (g["season"] == 2026 and str(g["day"]) >= "2026-02-01")
            or g["season"] == 2027
        )
    ]
    missing = [eid for eid in target_ids if eid not in cached]
    failures = 0
    if missing:
        with ThreadPoolExecutor(max_workers=10) as pool:
            results = list(pool.map(_fetch_espn_game_odds, missing))
        for eid, val, err in results:
            if val is not None:
                cached[eid] = val
            else:
                failures += 1
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"updatedAt": datetime.now(timezone.utc).isoformat(), "games": cached}, separators=(",", ":")) + "\n")
        tmp.replace(cache_path)
    return cached, len(target_ids), failures


def _walk_forward_eval(records_by_season, half_life, prior_w, b2b_m, b2b_t):
    """Strictly prior-day walk-forward evaluation for L10 Baseline and Game v2 across seasons 2025-2027."""
    prior_ratings = None
    out = {2025: [], 2026: [], 2027: []}
    for season in (2025, 2026, 2027):
        season_games = sorted(
            [g for g in records_by_season.get(season, []) if g.get("countsTowardRegularSeason", True)],
            key=lambda g: (g["day"], g["id"]),
        )
        by_day = defaultdict(list)
        for g in season_games:
            by_day[g["day"]].append(g)

        team_pf_pa = defaultdict(list)
        team_last_day = {}
        past_games = []

        for day in sorted(by_day):
            day_dt = date.fromisoformat(day)
            ratings = fit_efficiency_ratings(
                past_games, day, prior_ratings=prior_ratings,
                half_life_days=half_life, prior_w=prior_w,
            )
            for g in by_day[day]:
                hid, aid = str(g["home"]["id"]), str(g["away"]["id"])
                hp, ap = g["home"]["points"], g["away"]["points"]
                actual_margin = hp - ap
                actual_total = hp + ap
                h_hist = team_pf_pa[hid][-10:]
                a_hist = team_pf_pa[aid][-10:]
                if len(h_hist) >= 5 and len(a_hist) >= 5 and ratings and hid in ratings["off"] and aid in ratings["off"]:
                    h_pf = statistics.fmean(x[0] for x in h_hist)
                    h_pa = statistics.fmean(x[1] for x in h_hist)
                    a_pf = statistics.fmean(x[0] for x in a_hist)
                    a_pa = statistics.fmean(x[1] for x in a_hist)
                    raw_h = 0.5 * (h_pf + a_pa)
                    raw_a = 0.5 * (a_pf + h_pa)
                    l10_margin = (raw_h - raw_a) + L10_MARGIN_BIAS
                    l10_total = (raw_h + raw_a) + L10_TOTAL_BIAS

                    h_b2b = hid in team_last_day and (day_dt - team_last_day[hid]).days == 1
                    a_b2b = aid in team_last_day and (day_dt - team_last_day[aid]).days == 1
                    v2 = predict_game_v2(ratings, hid, aid, h_b2b, a_b2b, b2b_m, b2b_t)
                    out[season].append({
                        "id": str(g["id"]),
                        "day": day,
                        "actualMargin": actual_margin,
                        "actualTotal": actual_total,
                        "l10Margin": l10_margin,
                        "l10Total": l10_total,
                        "v2Margin": v2["projMargin"],
                        "v2Total": v2["projTotal"],
                        "blendMargin": 0.5 * l10_margin + 0.5 * v2["projMargin"],
                        "blendTotal": 0.5 * l10_total + 0.5 * v2["projTotal"],
                    })
            for g in by_day[day]:
                hid, aid = str(g["home"]["id"]), str(g["away"]["id"])
                hp, ap = g["home"]["points"], g["away"]["points"]
                team_pf_pa[hid].append((hp, ap))
                team_pf_pa[aid].append((ap, hp))
                team_last_day[hid] = day_dt
                team_last_day[aid] = day_dt
                past_games.append(g)

        prior_ratings = fit_efficiency_ratings(
            past_games, f"{season}-09-01", prior_ratings=prior_ratings,
            half_life_days=half_life, prior_w=prior_w,
        )
    return out


def _err_metrics(rows, pred_key, actual_key):
    errs = [r[pred_key] - r[actual_key] for r in rows]
    return {
        "n": len(errs),
        "mae": round(statistics.fmean(abs(e) for e in errs), 3),
        "rmse": round(math.sqrt(statistics.fmean(e * e for e in errs)), 3),
        "bias": round(statistics.fmean(errs), 3),
    }


def _calibration_win(rows, margin_key, sigma_m):
    brier = []
    bins = [{"n": 0, "p": 0.0, "y": 0.0} for _ in range(5)]
    for r in rows:
        p = _clip(_normal_cdf(r[margin_key] / sigma_m), 1e-6, 1.0 - 1e-6)
        y = 1.0 if r["actualMargin"] > 0 else 0.0
        brier.append((p - y) ** 2)
        b = bins[min(4, max(0, int(p * 5)))]
        b["n"] += 1
        b["p"] += p
        b["y"] += y
    tot = sum(b["n"] for b in bins) or 1
    ece = sum(abs(b["p"] / b["n"] - b["y"] / b["n"]) * (b["n"] / tot) for b in bins if b["n"])
    return {"winBrier": round(statistics.fmean(brier), 4), "winECE": round(ece, 4)}


def _grade_market_bets(rows, odds_map, margin_key, total_key, sigma_m, sigma_t, min_edge=0.03, consensus_l10=False):
    spread_bets, total_bets, over_bets, under_bets = [], [], [], []
    for r in rows:
        od = odds_map.get(r["id"])
        if not od:
            continue
        sp = od.get("closeSpread")
        tot = od.get("closeTotal")
        probs = game_probabilities(r[margin_key], r[total_key], sp, tot, sigma_m, sigma_t)
        if sp is not None and "homeCoverProb" in probs:
            for side, pkey in (("home", "homeCoverProb"), ("away", "awayCoverProb")):
                settled = 1.0 - probs["spreadPushProb"]
                p = probs[pkey] / settled if settled > 0 else 0.0
                if p - STANDARD_IMPLIED < min_edge:
                    continue
                if consensus_l10:
                    l10_diff = r["l10Margin"] - (-sp)
                    if (side == "home" and l10_diff <= 0) or (side == "away" and l10_diff >= 0):
                        continue
                cov = r["actualMargin"] + sp
                if (side == "home" and cov > 0) or (side == "away" and cov < 0):
                    spread_bets.append(("win", WIN_PROFIT))
                elif cov == 0:
                    spread_bets.append(("push", 0.0))
                else:
                    spread_bets.append(("loss", -1.0))
        if tot is not None and "overProb" in probs:
            for side, pkey in (("over", "overProb"), ("under", "underProb")):
                settled = 1.0 - probs["totalPushProb"]
                p = probs[pkey] / settled if settled > 0 else 0.0
                if p - STANDARD_IMPLIED < min_edge:
                    continue
                if consensus_l10:
                    l10_diff = r["l10Total"] - tot
                    if (side == "over" and l10_diff <= 0) or (side == "under" and l10_diff >= 0):
                        continue
                diff = r["actualTotal"] - tot
                if (side == "over" and diff > 0) or (side == "under" and diff < 0):
                    outcome = ("win", WIN_PROFIT)
                elif diff == 0:
                    outcome = ("push", 0.0)
                else:
                    outcome = ("loss", -1.0)
                total_bets.append(outcome)
                if side == "over":
                    over_bets.append(outcome)
                else:
                    under_bets.append(outcome)

    def _agg(bets):
        w = sum(1 for x in bets if x[0] == "win")
        lo = sum(1 for x in bets if x[0] == "loss")
        u = round(sum(x[1] for x in bets), 2)
        dec = w + lo
        return {"bets": len(bets), "record": f"{w}-{lo}", "winPct": round(100 * w / dec, 1) if dec else None, "units": u, "roiPct": round(100 * u / dec, 1) if dec else None}

    return {
        "spreads": _agg(spread_bets),
        "totals": _agg(total_bets),
        "totalsOver": _agg(over_bets),
        "totalsUnder": _agg(under_bets),
    }


def run_backtest(context_path=TEAM_CONTEXT_PATH, refresh_odds=False):
    tc = json.loads(Path(context_path).read_text())
    by_season = defaultdict(list)
    for g in tc["records"]:
        by_season[g["season"]].append(g)

    # Grid search structural params strictly on 2025 (dev)
    best_m, best_t = None, None
    for hl in (28.0, 45.0, 75.0):
        for pw in (4.0, 8.0, 14.0):
            ev_base = _walk_forward_eval(by_season, hl, pw, 0.0, 0.0)
            m_mae = _err_metrics(ev_base[2025], "v2Margin", "actualMargin")["mae"]
            t_mae = _err_metrics(ev_base[2025], "v2Total", "actualTotal")["mae"]
            if best_m is None or m_mae < best_m[0]:
                best_m = (m_mae, hl, pw)
            if best_t is None or t_mae < best_t[0]:
                best_t = (t_mae, hl, pw)

    _, sel_hl, sel_pw = best_m
    best_b2b_m = min(
        (0.0, 1.0, 1.5, 2.0),
        key=lambda bm: _err_metrics(_walk_forward_eval(by_season, sel_hl, sel_pw, bm, 0.0)[2025], "v2Margin", "actualMargin")["mae"],
    )
    best_b2b_t = min(
        (0.0, -0.5, -1.0, -1.5),
        key=lambda bt: _err_metrics(_walk_forward_eval(by_season, sel_hl, sel_pw, best_b2b_m, bt)[2025], "v2Total", "actualTotal")["mae"],
    )

    evals = _walk_forward_eval(by_season, sel_hl, sel_pw, best_b2b_m, best_b2b_t)
    sigma_m = statistics.pstdev([r["actualMargin"] - r["v2Margin"] for r in evals[2025]])
    sigma_t = statistics.pstdev([r["actualTotal"] - r["v2Total"] for r in evals[2025]])
    sigma_m_l10 = statistics.pstdev([r["actualMargin"] - r["l10Margin"] for r in evals[2025]])
    sigma_t_l10 = statistics.pstdev([r["actualTotal"] - r["l10Total"] for r in evals[2025]])

    accuracy = {}
    for s in (2025, 2026, 2027):
        accuracy[str(s)] = {
            "margin": {
                "l10": _err_metrics(evals[s], "l10Margin", "actualMargin"),
                "v2": _err_metrics(evals[s], "v2Margin", "actualMargin"),
                "blend": _err_metrics(evals[s], "blendMargin", "actualMargin"),
                "v2Calib": _calibration_win(evals[s], "v2Margin", sigma_m),
                "l10Calib": _calibration_win(evals[s], "l10Margin", sigma_m_l10),
            },
            "total": {
                "l10": _err_metrics(evals[s], "l10Total", "actualTotal"),
                "v2": _err_metrics(evals[s], "v2Total", "actualTotal"),
                "blend": _err_metrics(evals[s], "blendTotal", "actualTotal"),
            },
        }

    odds_map, odds_targets, odds_failures = collect_espn_nba_odds(tc["records"], refresh=refresh_odds)
    market_rows = [r for r in evals[2026] if r["day"] >= "2026-02-01"] + evals[2027]
    market_backtest = {
        "targetGames": odds_targets,
        "oddsLoaded": sum(1 for r in market_rows if r["id"] in odds_map),
        "oddsFailures": odds_failures,
        "l10_edge3pct": _grade_market_bets(market_rows, odds_map, "l10Margin", "l10Total", sigma_m_l10, sigma_t_l10, 0.03),
        "v2_edge3pct": _grade_market_bets(market_rows, odds_map, "v2Margin", "v2Total", sigma_m, sigma_t, 0.03),
        "v2_edge5pct": _grade_market_bets(market_rows, odds_map, "v2Margin", "v2Total", sigma_m, sigma_t, 0.05),
        "v2_l10_consensus_edge3pct": _grade_market_bets(market_rows, odds_map, "v2Margin", "v2Total", sigma_m, sigma_t, 0.03, consensus_l10=True),
    }

    report = {
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "selectedParams": {
            "halfLifeDays": sel_hl,
            "priorW": sel_pw,
            "paceHalfLifeDays": DEFAULT_PACE_HALF_LIFE_DAYS,
            "pacePriorW": DEFAULT_PACE_PRIOR_W,
            "pacePriorScale": DEFAULT_PACE_PRIOR_SCALE,
            "paceDamp": DEFAULT_PACE_DAMP,
            "totalEffHalfLifeDays": DEFAULT_TOTAL_EFF_HALF_LIFE_DAYS,
            "totalEffPriorW": DEFAULT_TOTAL_EFF_PRIOR_W,
            "b2bMarginPen": best_b2b_m,
            "b2bTotalPen": best_b2b_t,
            "sigmaMargin": round(sigma_m, 3),
            "sigmaTotal": round(sigma_t, 3),
        },
        "accuracy": accuracy,
        "marketBacktest": market_backtest,
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh-odds", action="store_true")
    args = parser.parse_args()
    report = run_backtest(refresh_odds=args.refresh_odds)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
