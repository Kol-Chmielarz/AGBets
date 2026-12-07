"""One-command full-slate NFL prop scanner: 4-gate filter, injury/weather traps, and --hardrock."""
from __future__ import annotations

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
import re
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from nfl.analytics import implied_probability, no_vig_probabilities
from nfl.environment import game_weather
from nfl.features_v4 import PositionDefenseIndex, QbProfileIndex, load_rich_nfl_data
from nfl.game_v2 import (
    calibrated_nfl_game_probs,
    fit_nfl_team_ratings,
    load_game_v2_inputs,
    load_saved_calibration,
    predict_nfl_game_v2,
)
from nfl.injury_adjust import base_person_key, classify_nfl_team_absences, evaluate_nfl_injury_adjustment, load_nfl_team_injuries
from nfl.injury_history import InjuryHistory, person_key
from nfl.model import num
from nfl.model_v2 import MARKETS, ROOT, forecast_for_game, recorded_team_totals, team_key
from nfl.model_v3 import build_qb_history, forecast_v3
from nfl.model_v4 import (
    YARDS_MARKETS,
    calibrated_prop_probabilities,
    forecast_v4,
)
from nfl.prediction import PredictionService
from nfl.providers import ODDS, NFLProvider
from nfl.storage import Cache

ET = ZoneInfo("America/New_York")
DEFAULT_DB = ROOT / "data" / "nfl.sqlite3"
STANDARD_ODDS = -110
# Backtest-proven profitable NFL prop markets on 2026 Wk 1-12 real DraftKings lines
# (receptions, receiving_yards, completions: 614-471, 56.6%, +87.2u, +8.0% ROI at +-15% stress).
DEFAULT_BETTING_MARKETS = ("receptions", "receiving_yards", "completions")
DEFAULT_STRESS_PCT = 0.15
STRESS_DELTA = {
    "rushing_yards": 3.0,
    "receiving_yards": 2.0,
    "receptions": 2.0,
    "passing_yards": 4.0,
    "completions": 4.0,
}
ODDS_API_MARKET_MAP = {
    "passing_yards": "player_pass_yds",
    "completions": "player_pass_completions",
    "rushing_yards": "player_rush_yds",
    "receiving_yards": "player_reception_yds",
    "receptions": "player_receptions",
}


def _load_dotenv_nfl():
    for fname in (".env.nfl", ".env"):
        path = ROOT / fname
        if not path.is_file():
            continue
        for raw in path.read_text().splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if re.fullmatch(r"[A-Z_][A-Z0-9_]*", k.strip()):
                    os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def _norm_team_name(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def _side_prob(mean_val, line, side, var_model, prob_family):
    probs = calibrated_prop_probabilities(mean_val, line, var_model, prob_family)
    settled = 1.0 - probs["push_probability"]
    raw = probs["over_probability"] if side == "over" else probs["under_probability"]
    return (raw / settled) if settled > 0 else raw


def evaluate_nfl_prop_gates(
    player_meta,
    market,
    prop_line_info,
    v4_resp,
    v2_mean,
    v3_mean,
    inj_adj,
    weather_flags_list,
    min_edge=0.04,
    steam_cap_yds=2.0,
    steam_cap_cnt=0.5,
    odds=STANDARD_ODDS,
    max_juice=-145,
    stress_pct=DEFAULT_STRESS_PCT,
):
    """Apply the 4-gate NFL prop selection filter to one player-market offer."""
    if not v4_resp or not v4_resp.get("available"):
        return None
    line = float(prop_line_info["line"])
    open_line = prop_line_info.get("open_line")
    move = prop_line_info.get("move") or 0.0

    var_model = v4_resp["variance_model"]
    prob_fam = v4_resp["prob_family"]
    vol_mult = inj_adj.get("volumeMultiplier", 1.0)
    v4_mean = v4_resp["mean"] * vol_mult
    ve_mean = v4_resp["vol_eff_mean"] * vol_mult
    raw_proj_vol = num(v4_resp.get("projected_volume"))
    base_vol = max(1.0, (raw_proj_vol if raw_proj_vol is not None else 5.0) * vol_mult)
    env_feats = v4_resp.get("env_features") or {}
    qb_changed = (num(env_feats.get("qb_changed")) or 0.0) >= 1.0
    starter_qb_line = (market == "completions" and line >= 14.5) or (market == "passing_yards" and line >= 150.0)
    backup_qb_prior = (
        market in ("completions", "passing_yards")
        and raw_proj_vol is not None
        and raw_proj_vol < 22.0
        and (bool(inj_adj.get("teamQbOut")) or qb_changed or starter_qb_line)
    )

    imp = implied_probability(odds)
    high_wind = "high_wind" in (weather_flags_list or [])
    heavy_precip = "precipitation" in (weather_flags_list or [])
    spct = max(0.0, min(0.50, float(stress_pct)))

    side_reports = {}
    for side in ("over", "under"):
        p4 = _side_prob(v4_mean, line, side, var_model, prob_fam)
        pve = _side_prob(ve_mean, line, side, var_model, prob_fam)
        p2 = _side_prob(v2_mean * vol_mult, line, side, var_model, prob_fam) if v2_mean is not None else p4
        p3 = _side_prob(v3_mean * vol_mult, line, side, var_model, prob_fam) if v3_mean is not None else p4

        edge4 = p4 - imp
        # Proportional volume stress (default +-20%) scales fairly across low- and high-volume roles.
        shifted_mult = (1.0 - spct) if side == "over" else (1.0 + spct)
        stressed_mean = v4_mean * shifted_mult
        stress_edge = _side_prob(stressed_mean, line, side, var_model, prob_fam) - imp

        rejects = []
        if inj_adj.get("withhold"):
            rejects.append(f"player_{inj_adj.get('playerStatus', 'out').lower()}")
        if edge4 < min_edge:
            rejects.append("below_min_edge")
        if not (p2 > 0.50 and pve > 0.50 and p3 > 0.50):
            rejects.append("fails_consensus")
        if side == "under" and inj_adj.get("newAbsenceUnderTrap"):
            rejects.append("new_absence_under_trap")
        if side == "over" and inj_adj.get("returningStarterOverTrap"):
            rejects.append("returning_starter_over_trap")
        if side == "under" and backup_qb_prior:
            rejects.append("backup_qb_starter_trap")
        if high_wind and side == "over" and market in ("passing_yards", "completions", "receiving_yards", "receptions"):
            rejects.append("high_wind_pass_over")
        if heavy_precip and high_wind and side == "over":
            rejects.append("severe_weather_over")
        if inj_adj.get("qbOut") and side == "over" and market in ("passing_yards", "completions", "receiving_yards", "receptions"):
            rejects.append("starting_qb_out")
        if stress_edge < -0.04:
            rejects.append("fails_volume_stress")
        cap = steam_cap_yds if market in YARDS_MARKETS else steam_cap_cnt
        if (side == "under" and move >= cap) or (side == "over" and move <= -cap):
            rejects.append(f"fading_sharp_steam({move:+g})")
        if odds < max_juice:
            rejects.append(f"heavy_juice({odds})")

        units = 0.0
        if not rejects:
            cautious = inj_adj.get("playerStatus") == "Questionable" or inj_adj.get("olInjuryAlert") or heavy_precip
            if edge4 >= 0.08 and stress_edge >= 0.0 and not cautious:
                units = 1.0
            elif edge4 >= 0.055 and stress_edge >= -0.02 and not cautious:
                units = 0.75
            else:
                units = 0.50

        side_reports[side] = {
            "side": side,
            "probV4": round(p4, 4),
            "probV2": round(p2, 4),
            "probV3": round(p3, 4),
            "probVolEff": round(pve, 4),
            "edgeV4": round(edge4, 4),
            "stressEdge": round(stress_edge, 4),
            "rejectReasons": rejects,
            "qualified": len(rejects) == 0,
            "suggestedUnits": units,
        }

    best_side = max(("over", "under"), key=lambda s: side_reports[s]["edgeV4"])
    best = side_reports[best_side]
    if best["edgeV4"] < 0 and not best["rejectReasons"]:
        return None

    warnings = list(inj_adj.get("warnings", []))
    target_cond = v4_resp.get("target_condition")
    last_cond = v4_resp.get("last_game_condition")
    last_wx_w = v4_resp.get("last_game_weather_weight")
    if last_cond == "outdoor_severe" and target_cond in ("indoor", "outdoor_clean"):
        w_label = f"{last_wx_w:.2f}x" if last_wx_w is not None else "downweighted"
        warnings.append(
            f"Last game was outdoor_severe; downweighted ({w_label}) for {target_cond} matchup"
        )

    return {
        "playerId": player_meta["gsis_id"],
        "espnAthleteId": player_meta.get("espn_id"),
        "player": player_meta["name"],
        "team": player_meta["team"],
        "position": player_meta["position"],
        "gameId": player_meta["game_id"],
        "espnEventId": player_meta["espn_event_id"],
        "matchup": player_meta["matchup"],
        "market": market,
        "line": line,
        "openLine": open_line,
        "move": move,
        "bestSide": best_side,
        "status": "QUALIFIED" if best["qualified"] else "REJECTED",
        "suggestedUnits": best["suggestedUnits"],
        "rejectReasons": best["rejectReasons"],
        "edgeV4": best["edgeV4"],
        "probV4": best["probV4"],
        "stressEdge": best["stressEdge"],
        "v4Mean": round(v4_mean, 2),
        "v2Mean": round(v2_mean * vol_mult, 2) if v2_mean is not None else None,
        "v3Mean": round(v3_mean * vol_mult, 2) if v3_mean is not None else None,
        "volEffMean": round(ve_mean, 2),
        "volumeMultiplier": vol_mult,
        "weatherFlags": weather_flags_list or [],
        "targetCondition": target_cond,
        "lastGameCondition": last_cond,
        "lastGameWeatherWeight": last_wx_w,
        "targetQbId": v4_resp.get("target_qb_id"),
        "targetQbIsBackup": bool(v4_resp.get("target_qb_is_backup")),
        "sameQbPriorGames": v4_resp.get("same_qb_prior_games"),
        "diffQbPriorGames": v4_resp.get("diff_qb_prior_games"),
        "playerStatus": inj_adj.get("playerStatus", "Healthy"),
        "warnings": warnings,
        "varModel": var_model,
        "probFamily": prob_fam,
    }


def enrich_nfl_with_hardrock(cache, games_by_id, qualified, api_key, max_juice=-145):
    """Fetch Hard Rock FL two-way prop odds ONLY for games with QUALIFIED plays (quota-safe)."""
    if not qualified or not api_key:
        return None
    headers = {"x-api-key": api_key}
    events_env = cache.fetch_json(f"{ODDS}/events", ttl=300, source="The Odds API", headers=headers)
    raw_events = (events_env or {}).get("data")
    events = raw_events if isinstance(raw_events, list) else []
    quota = dict(((events_env or {}).get("meta") or {}).get("quota") or {})

    by_game = defaultdict(list)
    for item in qualified:
        if item.get("espnEventId") in games_by_id:
            by_game[item["espnEventId"]].append(item)

    games_queried = 0
    for eid, items in by_game.items():
        game = games_by_id[eid]
        home_n = _norm_team_name(game["home"]["name"])
        away_n = _norm_team_name(game["away"]["name"])
        matched = [
            ev for ev in events
            if _norm_team_name(ev.get("home_team")) == home_n and _norm_team_name(ev.get("away_team")) == away_n
        ]
        if len(matched) != 1:
            continue
        req_markets = sorted({ODDS_API_MARKET_MAP[c["market"]] for c in items if c["market"] in ODDS_API_MARKET_MAP})
        if not req_markets:
            continue
        query = urlencode({
            "bookmakers": "hardrockbet_fl,draftkings",
            "markets": ",".join(req_markets),
            "oddsFormat": "american",
            "dateFormat": "iso",
        })
        odds_env = cache.fetch_json(
            f"{ODDS}/events/{matched[0]['id']}/odds?{query}",
            ttl=120,
            source="The Odds API",
            headers=headers,
        )
        raw_odds = (odds_env or {}).get("data")
        ometa = (odds_env or {}).get("meta") or {}
        games_queried += 1
        if ometa.get("quota"):
            quota = dict(ometa["quota"])

        hr_map = defaultdict(dict)
        hr_base_map = defaultdict(dict)
        hr_base_names = defaultdict(set)
        for book in (raw_odds or {}).get("bookmakers", []):
            if book.get("key") != "hardrockbet_fl":
                continue
            for mkt in book.get("markets", []):
                mkey = mkt.get("key")
                for out in mkt.get("outcomes", []):
                    desc = out.get("description") or ""
                    pk = person_key(desc)
                    bpk = base_person_key(desc)
                    side = str(out.get("name") or "").casefold()
                    if pk and side in ("over", "under"):
                        rec = {"line": num(out.get("point")), "odds": out.get("price")}
                        hr_map[(pk, mkey)][side] = rec
                        if bpk:
                            hr_base_names[(bpk, mkey)].add(pk)
                            hr_base_map[(bpk, mkey)][side] = rec

        for c in items:
            mkey = ODDS_API_MARKET_MAP.get(c["market"])
            pk = person_key(c["player"])
            bpk = base_person_key(c["player"])
            side = c["bestSide"]
            opp_side = "under" if side == "over" else "over"
            hr_sides = hr_map.get((pk, mkey))
            if not hr_sides and bpk and len(hr_base_names.get((bpk, mkey), ())) == 1:
                hr_sides = hr_base_map.get((bpk, mkey))
            hr_sides = hr_sides or {}
            hr_s = hr_sides.get(side)
            hr_o = hr_sides.get(opp_side)
            if not hr_s or hr_s["line"] is None or hr_s["odds"] is None:
                c["hardRockFl"] = None
                continue
            p_hr = _side_prob(c["v4Mean"], hr_s["line"], side, c["varModel"], c["probFamily"])
            imp = implied_probability(hr_s["odds"])
            nv = no_vig_probabilities(
                hr_s["odds"] if side == "over" else hr_o["odds"],
                hr_o["odds"] if side == "over" else hr_s["odds"],
            )[side] if hr_o and hr_o.get("odds") is not None else None
            c["hardRockFl"] = {
                "line": hr_s["line"],
                "odds": int(hr_s["odds"]),
                "oppositeOdds": int(hr_o["odds"]) if hr_o and hr_o.get("odds") is not None else None,
                "edge": round(p_hr - imp, 4),
                "fairEdge": round(p_hr - nv, 4) if nv is not None else None,
                "juiceWarning": int(hr_s["odds"]) < max_juice,
            }
    return {
        "gamesQueried": games_queried,
        "requestsRemaining": quota.get("x-requests-remaining"),
        "requestsUsed": quota.get("x-requests-used"),
    }


def _maybe_refresh_official_week(season, week, injury_dir=None, history_dir=None, max_age_seconds=3600):
    """Refresh NFL.com official weekly injury report if missing or older than max_age_seconds."""
    if not season or not week:
        return {"refreshed": False, "reason": "unknown_week"}
    base = injury_dir or (ROOT / "data" / "nfl-injuries")
    hist = history_dir or (ROOT / "data" / "nfl-history")
    path = base / "official" / f"{int(season)}-week-{int(week):02d}.json"
    if path.is_file():
        try:
            age = datetime.now(timezone.utc).timestamp() - path.stat().st_mtime
            if 0 <= age < max_age_seconds:
                return {"refreshed": False, "reason": "fresh_cache", "ageSeconds": round(age)}
        except OSError:
            pass
    try:
        res = InjuryHistory(base, hist).refresh(seasons=(int(season),), official=True)
        return {"refreshed": True, "errors": res.get("download_errors", [])}
    except Exception as exc:
        return {"refreshed": False, "error": f"{type(exc).__name__}: {exc}"}


def _extract_dk_game_odds(event):
    """Extract DraftKings (or first available) home spread and total from ESPN scoreboard odds."""
    odds_list = event.get("odds") or []
    chosen = None
    for item in odds_list:
        if not isinstance(item, dict):
            continue
        pname = str((item.get("provider") or {}).get("name") or "").casefold()
        if "draftkings" in pname:
            chosen = item
            break
    if chosen is None and odds_list and isinstance(odds_list[0], dict):
        chosen = odds_list[0]
    if not chosen:
        return {"dkHomeSpread": None, "dkTotal": None, "dkDetails": None}
    return {
        "dkHomeSpread": num(chosen.get("spread")),
        "dkTotal": num(chosen.get("overUnder")),
        "dkDetails": chosen.get("details"),
    }


def _extract_kalshi_quotes(kalshi_resp):
    """Map normalized NFL team code -> Kalshi yesAsk quote from PredictionService.for_game()."""
    quotes = {}
    for c in (kalshi_resp or {}).get("contracts", []):
        ticker = str(c.get("ticker") or "")
        if "-" not in ticker:
            continue
        code = team_key(ticker.rsplit("-", 1)[-1])
        ask = num(c.get("yesAsk"))
        if code and ask is not None:
            quotes[code] = {"yesAsk": ask, "ticker": ticker}
    return quotes


def _load_official_week_entries(season, week, injury_dir=None):
    """Load cached official NFL.com weekly injury entries when available on disk."""
    if not season or not week:
        return []
    base = injury_dir or (ROOT / "data" / "nfl-injuries")
    path = base / "official" / f"{int(season)}-week-{int(week):02d}.json"
    if not path.is_file():
        return []
    try:
        report = json.loads(path.read_text())
    except (OSError, ValueError):
        return []
    sections = report.get("sections") if isinstance(report, dict) else None
    if not isinstance(sections, dict):
        return []
    entries = []
    for team, section in sections.items():
        if not isinstance(section, dict) or not isinstance(section.get("entries"), list):
            continue
        for entry in section["entries"]:
            if isinstance(entry, dict):
                entries.append({"team": team, **entry})
    return entries


def run_scan(
    week=None,
    season=2026,
    markets=DEFAULT_BETTING_MARKETS,
    min_edge=0.04,
    max_juice=-145,
    steam_cap_yds=2.0,
    steam_cap_cnt=0.5,
    stress_pct=DEFAULT_STRESS_PCT,
    include_started=False,
    use_kalshi=True,
    refresh_official_report=True,
    hardrock=False,
    db_path=None,
):
    """Run full-slate NFL player-prop scan + Game Model v2 side-by-side reference."""
    _load_dotenv_nfl()
    active_markets = tuple(m for m in (markets or MARKETS) if m in MARKETS)
    cache = Cache(db_path or DEFAULT_DB)
    provider = NFLProvider(cache)
    kalshi_svc = PredictionService(cache) if use_kalshi else None

    v4_path = ROOT / "data" / "nfl-model-v4" / "model.json"
    v2_path = ROOT / "data" / "nfl-model-v2" / "model.json"
    v3_path = ROOT / "data" / "nfl-model-v3" / "model.json"
    v4_art = json.loads(v4_path.read_text()) if v4_path.exists() else None
    v2_art = json.loads(v2_path.read_text()) if v2_path.exists() else None
    v3_art = json.loads(v3_path.read_text()) if v3_path.exists() else None
    if v4_art is None:
        raise FileNotFoundError("Missing data/nfl-model-v4/model.json. Run python3 -m nfl.model_v4 first.")

    dataset = load_rich_nfl_data()
    pos_def = PositionDefenseIndex(dataset["rows"])
    qb_idx = QbProfileIndex(dataset["rows"])
    qb_changed_map = build_qb_history(dataset["games"])
    totals = recorded_team_totals(dataset["rows"], dataset["team_plays"])
    dataset["_recorded_totals"] = totals
    espn_to_gsis = dataset["espn_to_gsis"]

    # When week is omitted, fetch the active NFL week instead of the full calendar-year schedule.
    sb = provider.scoreboard(week=week, season=season) if week is not None else provider.scoreboard()
    sb_data = sb.get("data") or {}
    resolved_week = week if week is not None else sb_data.get("week")
    resolved_season = sb_data.get("season") or season
    all_events = sb_data.get("events", [])
    games = [e for e in all_events if include_started or (e.get("status_state") or e.get("state")) == "pre"]
    games_by_id = {str(g["id"]): g for g in games}

    official_refresh = (
        _maybe_refresh_official_week(resolved_season, resolved_week)
        if refresh_official_report else {"refreshed": False, "reason": "disabled"}
    )

    inj_data = provider.injuries().get("data") or {}
    official_entries = _load_official_week_entries(resolved_season, resolved_week)
    all_teams = [
        team_key((g.get(side) or {}).get("abbreviation"))
        for g in games
        for side in ("home", "away")
        if (g.get(side) or {}).get("abbreviation")
    ]
    roster_reserves = [
        r for r in (dataset.get("player_ids") or {}).values()
        if isinstance(r, dict) and str(r.get("season") or resolved_season) == str(resolved_season)
    ]
    team_inj_map = load_nfl_team_injuries(
        espn_injuries=inj_data,
        official_entries=official_entries,
        teams=all_teams,
        espn_to_gsis=espn_to_gsis,
        roster_reserves=roster_reserves,
    )

    # Fit NFL Game Model v2 ratings once for this slate (research-only spread/total + Kalshi win-prob reference).
    game_v2_ratings = None
    game_v2_cal = load_saved_calibration(ROOT / "data" / "nfl-game-v2" / "latest.json")
    try:
        gv2_games, gv2_adv = load_game_v2_inputs(
            history_dir=ROOT / "data" / "nfl-history",
            advanced_dir=ROOT / "data" / "nfl-advanced",
            seasons=(int(resolved_season) - 2, int(resolved_season) - 1, int(resolved_season)),
        )
        prior_r = None
        for prev_yr in (int(resolved_season) - 2, int(resolved_season) - 1):
            prior_r = fit_nfl_team_ratings(gv2_games, gv2_adv, prev_yr, f"{prev_yr + 1}-03-01", prior_ratings=prior_r)
        slate_day = min((str(g.get("date") or "")[:10] for g in games if g.get("date")), default=datetime.now(ET).date().isoformat())
        slate_expected_qbs = {}
        for g in games:
            ng = next((gm for gm in dataset["games"].values() if str(gm.get("espn")) == str(g["id"])), None)
            if not ng:
                continue
            ht, at = team_key(ng.get("home_team")), team_key(ng.get("away_team"))
            if ht and ng.get("home_qb_id"):
                slate_expected_qbs[ht] = str(ng["home_qb_id"]).strip()
            if at and ng.get("away_qb_id"):
                slate_expected_qbs[at] = str(ng["away_qb_id"]).strip()
        game_v2_ratings = fit_nfl_team_ratings(
            gv2_games, gv2_adv, int(resolved_season), slate_day,
            prior_ratings=prior_r, expected_qbs=slate_expected_qbs,
        )
    except Exception:
        game_v2_ratings = None

    rows_by_team = defaultdict(list)
    for r in dataset["rows"]:
        if int(r.get("season", 0)) == int(resolved_season):
            rows_by_team[team_key(r["team"])].append(r)

    game_context = []
    all_candidates = []

    for g in games:
        eid = str(g["id"])
        home_abbr = team_key((g.get("home") or {}).get("abbreviation"))
        away_abbr = team_key((g.get("away") or {}).get("abbreviation"))
        if not home_abbr or not away_abbr:
            continue
        matchup = f"{away_abbr} @ {home_abbr}"

        with ThreadPoolExecutor(max_workers=3) as pool:
            f_props = pool.submit(provider.free_props, eid, 100)
            f_weather = pool.submit(game_weather, cache, g)
            f_kalshi = pool.submit(kalshi_svc.for_game, g) if kalshi_svc else None
            props_resp = f_props.result()["data"]
            weather_resp = f_weather.result()["data"]
            kalshi_resp = f_kalshi.result() if f_kalshi else None

        wflags = weather_resp.get("weather_flags") or []
        # Match schedule game_id in nflverse before injury classification so expected starting QB is known
        nfl_game = next((gm for gm in dataset["games"].values() if str(gm.get("espn")) == eid), None)
        home_exp_qb = str(nfl_game.get("home_qb_id") or "").strip() or None if nfl_game else None
        away_exp_qb = str(nfl_game.get("away_qb_id") or "").strip() or None if nfl_game else None
        home_abs = classify_nfl_team_absences(home_abbr, team_inj_map.get(home_abbr), rows_by_team.get(home_abbr, []), expected_qb_id=home_exp_qb)
        away_abs = classify_nfl_team_absences(away_abbr, team_inj_map.get(away_abbr), rows_by_team.get(away_abbr, []), expected_qb_id=away_exp_qb)

        dk_odds = _extract_dk_game_odds(g)
        if dk_odds["dkHomeSpread"] is None and nfl_game and num(nfl_game.get("spread_line")) is not None:
            dk_odds["dkHomeSpread"] = -num(nfl_game.get("spread_line"))
        if dk_odds["dkTotal"] is None and nfl_game and num(nfl_game.get("total_line")) is not None:
            dk_odds["dkTotal"] = num(nfl_game.get("total_line"))

        kalshi_quotes = _extract_kalshi_quotes(kalshi_resp)
        v2_game = None
        v2_probs = None
        kalshi_edge = {}
        if game_v2_ratings:
            v2_game = predict_nfl_game_v2(
                game_v2_ratings,
                home_abbr,
                away_abbr,
                game_meta=nfl_game or {"home_team": home_abbr, "roof": weather_resp.get("roof_type")},
                home_abs=home_abs,
                away_abs=away_abs,
                live_weather=weather_resp,
                calibration=game_v2_cal,
            )
            if v2_game:
                v2_probs = calibrated_nfl_game_probs(
                    v2_game["projMargin"],
                    v2_game["projTotal"],
                    vegas_home_spread=dk_odds["dkHomeSpread"],
                    vegas_total=dk_odds["dkTotal"],
                    calibration=game_v2_cal,
                )
                if home_abbr in kalshi_quotes:
                    kalshi_edge[home_abbr] = round(v2_probs["homeWinProb"] - kalshi_quotes[home_abbr]["yesAsk"], 4)
                if away_abbr in kalshi_quotes:
                    kalshi_edge[away_abbr] = round(v2_probs["awayWinProb"] - kalshi_quotes[away_abbr]["yesAsk"], 4)

        q_key = [r["player"] for r in home_abs.get("questionableKey", []) + away_abs.get("questionableKey", [])]
        ret_starters = [
            f"{r['player']} ({team})"
            for team, ab in ((away_abbr, away_abs), (home_abbr, home_abs))
            for r in (ab.get("returningRb", []) + ab.get("returningWrTe", []))
        ]
        chaos_count = (
            len(home_abs.get("newOutRb", [])) + len(home_abs.get("newOutWrTe", []))
            + len(away_abs.get("newOutRb", [])) + len(away_abs.get("newOutWrTe", []))
            + int(home_abs["qbOut"]) + int(away_abs["qbOut"])
        )

        game_context.append({
            "espnEventId": eid,
            "matchup": matchup,
            "date": g.get("date"),
            "roof": weather_resp.get("roof_type") or "unknown",
            "weatherFlags": wflags,
            "dkHomeSpread": dk_odds["dkHomeSpread"],
            "dkTotal": dk_odds["dkTotal"],
            "v2Margin": v2_game["projMargin"] if v2_game else None,
            "v2Total": v2_game["projTotal"] if v2_game else None,
            "v2HomeWinProb": v2_probs["homeWinProb"] if v2_probs else None,
            "kalshiEdge": kalshi_edge,
            "homeQbOut": home_abs["qbOut"],
            "awayQbOut": away_abs["qbOut"],
            "homeOlOut": home_abs["olOutCount"],
            "awayOlOut": away_abs["olOutCount"],
            "questionableKey": q_key,
            "waitForQKey": bool(q_key),
            "returningStarters": ret_starters,
            "injuryChaosCount": chaos_count,
            "injuryChaosFlag": chaos_count >= 4,
            "propsCount": len(props_resp.get("props", [])),
            "kalshiContracts": len((kalshi_resp or {}).get("contracts", [])),
        })

        if not nfl_game:
            continue

        for prop in props_resp.get("props", []):
            market = prop["market"]
            if market not in active_markets:
                continue
            espn_aid = str(prop["athlete_id"])
            gsis_id = espn_to_gsis.get(espn_aid)
            if not gsis_id:
                continue
            roster = dataset["player_ids"].get(gsis_id, {})
            pteam = team_key(roster.get("team"))
            if pteam not in (home_abbr, away_abbr):
                continue
            pabs = home_abs if pteam == home_abbr else away_abs
            pname = roster.get("full_name") or roster.get("football_name") or gsis_id
            ppos = str(roster.get("position") or "").upper()

            v4 = forecast_v4(
                gsis_id, market, eid, team=pteam, live_weather=weather_resp,
                dataset=dataset, artifact=v4_art, pos_def=pos_def, qb_idx=qb_idx,
                qb_changed_map=qb_changed_map, totals=totals,
            )
            if not v4.get("available"):
                continue

            v2_mean = None
            if v2_art:
                opp = away_abbr if pteam == home_abbr else home_abbr
                target = {
                    "player_id": gsis_id, "event_id": nfl_game["game_id"], "date": nfl_game["gameday"],
                    "team": pteam, "opponent": opp, "home": float(pteam == home_abbr),
                }
                v2_res = forecast_for_game(dataset, v2_art, gsis_id, market, target)
                if v2_res and v2_res.get("available"):
                    v2_mean = v2_res.get("mean")

            v3_mean = None
            if v3_art:
                v3_res = forecast_v3(
                    gsis_id, market, eid, team=pteam,
                    dataset=dataset, artifact=v3_art, totals=totals, qb_map=qb_changed_map,
                )
                if v3_res and v3_res.get("available"):
                    v3_mean = v3_res.get("mean")

            inj_adj = evaluate_nfl_injury_adjustment(gsis_id, pname, ppos, market, v4.get("projected_volume"), pabs)
            evaluated = evaluate_nfl_prop_gates(
                {
                    "gsis_id": gsis_id, "espn_id": espn_aid, "name": pname,
                    "team": pteam, "position": ppos, "game_id": nfl_game["game_id"],
                    "espn_event_id": eid, "matchup": matchup,
                },
                market, prop, v4, v2_mean, v3_mean, inj_adj, wflags,
                min_edge=min_edge, steam_cap_yds=steam_cap_yds, steam_cap_cnt=steam_cap_cnt,
                max_juice=max_juice, stress_pct=stress_pct,
            )
            if evaluated:
                all_candidates.append(evaluated)

    qualified = sorted(
        [c for c in all_candidates if c["status"] == "QUALIFIED"],
        key=lambda c: (c["suggestedUnits"], c["edgeV4"]),
        reverse=True,
    )
    rejected = sorted(
        [c for c in all_candidates if c["status"] == "REJECTED" and c["edgeV4"] >= min_edge],
        key=lambda c: c["edgeV4"],
        reverse=True,
    )

    odds_meta = None
    if hardrock:
        api_key = (os.environ.get("THE_ODDS_API_KEY") or os.environ.get("ODDS_API_KEY") or "").strip()
        if api_key:
            odds_meta = enrich_nfl_with_hardrock(cache, games_by_id, qualified, api_key, max_juice=max_juice)
        else:
            odds_meta = {"error": "THE_ODDS_API_KEY not configured"}

    # Strip internal variance model before JSON output
    for c in qualified + rejected:
        c.pop("varModel", None)
        c.pop("probFamily", None)

    return {
        "season": resolved_season,
        "week": resolved_week,
        "gamesScanned": len(games),
        "officialReportRefresh": official_refresh,
        "oddsApiQuota": odds_meta,
        "qualifiedProps": qualified,
        "rejectedEdgeProps": rejected,
        "gameContext": game_context,
    }


def format_scan_text(result):
    lines = [
        f"NFL Daily Scan — Season {result['season']} Week {result['week'] or 'Current'} ({result['gamesScanned']} pregame games; props-only bets, Game Model v2 research reference)",
        "",
        "=== QUALIFIED NFL STRAIGHT PROPS ===",
    ]
    if not result["qualifiedProps"]:
        lines.append("  No NFL props survived all 4 gates.")
    else:
        for c in result["qualifiedProps"]:
            side_txt = f"{c['bestSide'].title()} {c['line']}"
            mv = f" (open {c['openLine']}, {c['move']:+g})" if c.get("openLine") is not None and c.get("move") else ""
            hr = c.get("hardRockFl")
            hr_juice = " [HEAVY_JUICE]" if hr and hr.get("juiceWarning") else ""
            hr_txt = f" | HR FL {hr['line']} ({hr['odds']:+d}, edge {hr['edge']:+.1%}){hr_juice}" if hr else ""
            wtxt = f" [WEATHER:{','.join(c['weatherFlags'])}]" if c["weatherFlags"] else ""
            lines.append(
                f"  [{c['suggestedUnits']:.2f}u] {c['player']} ({c['team']} {c['position']} | {c['matchup']}) "
                f"{c['market']} {side_txt}{mv} | V4={c['v4Mean']} (p={c['probV4']:.1%}, edge {c['edgeV4']:+.1%}, "
                f"stress {c['stressEdge']:+.1%}){wtxt}{hr_txt}"
            )
            for warn in c.get("warnings") or []:
                lines.append(f"      ! {warn}")
    if result.get("oddsApiQuota"):
        q = result["oddsApiQuota"]
        if q.get("error"):
            lines.append(f"  (Hard Rock FL check skipped: {q['error']})")
        else:
            lines.append(
                f"  (Hard Rock FL checked {q.get('gamesQueried', 0)} shortlisted game(s); "
                f"Odds API remaining: {q.get('requestsRemaining')}, used: {q.get('requestsUsed')})"
            )
    lines.extend(["", "=== REJECTED / TRAP AUDIT (raw V4 edge >= min-edge) ==="])
    if not result["rejectedEdgeProps"]:
        lines.append("  None.")
    else:
        for c in result["rejectedEdgeProps"][:15]:
            lines.append(
                f"  [PASS] {c['player']} ({c['team']}) {c['market']} {c['bestSide'].title()} {c['line']} "
                f"| V4 edge {c['edgeV4']:+.1%} -> {', '.join(c['rejectReasons'])}"
            )
    lines.extend(["", "=== GAME LINES (GAME MODEL V2 vs DK + KALSHI — RESEARCH ONLY) ==="])
    for g in result["gameContext"]:
        alerts = []
        if g["weatherFlags"]:
            alerts.append("WX:" + ",".join(g["weatherFlags"]))
        if g["homeQbOut"] or g["awayQbOut"]:
            alerts.append("QB_OUT")
        if g["homeOlOut"] >= 2 or g["awayOlOut"] >= 2:
            alerts.append(f"OL_OUT({g['awayOlOut']}/{g['homeOlOut']})")
        if g.get("waitForQKey"):
            alerts.append("WAIT:Q-KEY")
        if g.get("injuryChaosFlag"):
            alerts.append(f"CHAOS:{g['injuryChaosCount']}")
        if g.get("returningStarters"):
            alerts.append("RET:" + ",".join(g["returningStarters"][:2]))
        alert_str = f" | {' '.join(alerts)}" if alerts else ""
        roof_txt = str(g.get("roof") or "unknown")
        sp_txt = f"{g['dkHomeSpread']:+g}" if g.get("dkHomeSpread") is not None else "n/a"
        tot_txt = f"{g['dkTotal']:g}" if g.get("dkTotal") is not None else "n/a"
        v2_txt = ""
        if g.get("v2Margin") is not None and g.get("v2Total") is not None:
            wp_txt = f" Win {g['v2HomeWinProb']:.0%}" if g.get("v2HomeWinProb") is not None else ""
            k_best = ""
            if g.get("kalshiEdge"):
                top_t, top_e = max(g["kalshiEdge"].items(), key=lambda kv: kv[1])
                if top_e >= 0.03:
                    k_best = f" Kalshi {top_t} {top_e:+.1%}"
            v2_txt = f" | V2 Mgn {g['v2Margin']:+.1f} Tot {g['v2Total']:.1f}{wp_txt}{k_best}"
        lines.append(
            f"  {g['matchup']:11s} | DK {sp_txt:>5s} / O/U {tot_txt:>4s}{v2_txt} | Roof:{roof_txt:11s} | Props:{g['propsCount']:2d}{alert_str}"
        )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--week", type=int, default=None)
    parser.add_argument("--season", type=int, default=2026)
    parser.add_argument("--all-markets", action="store_true", help="Include rushing_yards and passing_yards (excluded by default after 2026 line backtest)")
    parser.add_argument("--min-edge", type=float, default=0.04)
    parser.add_argument("--max-juice", type=int, default=-145)
    parser.add_argument("--steam-cap-yds", type=float, default=2.0)
    parser.add_argument("--steam-cap-cnt", type=float, default=0.5)
    parser.add_argument("--stress-pct", type=float, default=DEFAULT_STRESS_PCT, help="Proportional volume stress shift (default 0.15 = +-15%%)")
    parser.add_argument("--include-started", action="store_true")
    parser.add_argument("--no-kalshi", action="store_true")
    parser.add_argument("--no-official-refresh", action="store_true")
    parser.add_argument("--hardrock", action="store_true")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = run_scan(
        week=args.week,
        season=args.season,
        markets=MARKETS if args.all_markets else DEFAULT_BETTING_MARKETS,
        min_edge=args.min_edge,
        max_juice=args.max_juice,
        steam_cap_yds=args.steam_cap_yds,
        steam_cap_cnt=args.steam_cap_cnt,
        stress_pct=args.stress_pct,
        include_started=args.include_started,
        use_kalshi=not args.no_kalshi,
        refresh_official_report=not args.no_official_refresh,
        hardrock=args.hardrock,
    )
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(format_scan_text(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
