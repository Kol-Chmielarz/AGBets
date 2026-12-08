"""One-command full-slate NBA scanner: live DK 3PM props, 4-gate filter, and L10 game lines."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from nba.analytics import american_implied
from nba.context_history import CollectionError, normalize_summary
from nba.free_props import fetch_free_props, parse_pickcenter_odds
from nba.game_v2 import (
    STANDARD_IMPLIED as GAME_STANDARD_IMPLIED,
    game_injury_adjustment,
    game_probabilities,
    load_live_efficiency_ratings,
    load_season_records,
    predict_game_v2,
)
from nba.injury_adjust import (
    apply_injury_adjustment,
    classify_team_absences,
    evaluate_injury_adjustment,
    extract_boxscore_players,
    load_team_injuries,
)
from nba.injury_history import normalize_name as normalize_player_name
from nba.live_injuries import refresh_official
from nba.model_v3 import predict_v3
from nba.model_v3_context import DEFAULT_LEAGUE_3PA, apply_context_adjustment
from nba.models import ORIGINAL_ID, market_probabilities, predict as base_predict
from nba.odds import BASE as ODDS_BASE, normalize as normalize_team_name
from nba.prediction import PredictionService
from nba.providers import BASE, CUP_FINALS, WEB, ProviderService, aggregate_team_games, completed_before, parse_injuries, parse_player_logs, parse_team_game, season_for, validated_rest_context
from nba.storage import Store
from nba.util import finite_number, game_day

ROOT = Path(__file__).resolve().parents[1]
ET = ZoneInfo("America/New_York")

MARGIN_BIAS = 2.2066702830557507
TOTAL_BIAS = -0.2509681171319106
DEFAULT_DB = ROOT / "data" / "courtside.sqlite3"
DEFAULT_BROAD_HISTORY = ROOT / "data" / "history" / "nba_players_broad.json"


def _team_abbr(team):
    return (team or {}).get("abbreviation") or (team or {}).get("abbr") or ""


def _load_dotenv(path=None):
    env_file = Path(path or ROOT / ".env")
    if not env_file.is_file():
        return
    for raw in env_file.read_text().splitlines():
        line = raw.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if re.fullmatch(r"[A-Z_][A-Z0-9_]*", k.strip()):
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))


def _retry_fetch(cache, url, ttl=300, source="ESPN"):
    for attempt in range(2):
        try:
            env = cache.get_json(url, ttl=ttl, source=source)
            if isinstance(env.get("data"), dict):
                return env
        except Exception as exc:
            if attempt == 0:
                time.sleep(0.25)
                continue
            return {"data": {}, "fetchedAt": None, "source": source, "url": url, "stale": False, "error": str(exc)}
    return {"data": {}, "fetchedAt": None, "source": source, "url": url, "stale": False, "error": "Unavailable"}


def load_prior_seasons(path=None):
    """Build {playerId: {season: [regular-season rows]}} from broad history when present."""
    src = Path(path or DEFAULT_BROAD_HISTORY)
    if not src.is_file():
        return {}
    try:
        payload = json.loads(src.read_text())
    except (OSError, ValueError):
        return {}
    by_player = defaultdict(lambda: defaultdict(list))
    for raw in payload.get("rows", []):
        season_type = str(raw.get("seasonType", "regular")).lower()
        if season_type not in {"2", "regular"} and "regular" not in season_type:
            continue
        pid = str(raw.get("playerId") or "")
        season = raw.get("season")
        mins = finite_number(raw.get("minutes"))
        fg3a = finite_number(raw.get("fg3a"))
        fg3m = finite_number(raw.get("fg3m"))
        if not pid or season is None or None in (mins, fg3a, fg3m) or mins <= 0:
            continue
        by_player[pid][int(season)].append({
            "id": str(raw.get("id") or raw.get("gameId") or ""),
            "day": game_day(raw.get("date")) or str(raw.get("date") or ""),
            "date": raw.get("date"),
            "minutes": mins,
            "fg3a": fg3a,
            "fg3m": fg3m,
        })
    return by_player


def _side_no_push_prob(prediction, line, side):
    probs = market_probabilities(prediction, line)
    settled = 1.0 - probs["pushProbability"]
    raw_p = probs["overProbability"] if side == "over" else probs["underProbability"]
    return (raw_p / settled) if settled > 0 else raw_p


def _eligible_player_games(logs, season, before_date):
    season_label = f"{season - 1}-{str(season)[-2:]} Regular Season"
    eligible = []
    seen = set()
    for g in logs:
        st = str(g.get("seasonType") or "")
        if st and st != season_label and st.lower() not in {"2", "regular"}:
            continue
        day = game_day(g.get("date"))
        mins = finite_number(g.get("minutes"))
        fg3m = finite_number(g.get("fg3m"))
        fg3a = finite_number(g.get("fg3a"))
        if not day or day >= before_date or None in (mins, fg3m, fg3a) or mins <= 0 or not 0 <= fg3m <= fg3a <= 60:
            continue
        gid = str(g.get("id") or g.get("gameId") or day)
        if gid in seen:
            continue
        seen.add(gid)
        eligible.append({**g, "day": day, "minutes": mins, "fg3m": fg3m, "fg3a": fg3a})
    eligible.sort(key=lambda r: (r["day"], str(r.get("date") or "")), reverse=True)
    return eligible


def _stress_edge(prediction, line, side, odds_implied, stress_minutes):
    base_min = finite_number(prediction.get("expectedMinutes")) or 0.0
    base_mean = finite_number(prediction.get("expectedThrees")) or 0.0
    if base_min <= 0:
        return -1.0
    shifted_min = max(1.0, base_min - stress_minutes) if side == "over" else min(48.0, base_min + stress_minutes)
    stressed_pred = {**prediction, "expectedMinutes": shifted_min, "expectedThrees": base_mean * (shifted_min / base_min)}
    return _side_no_push_prob(stressed_pred, line, side) - odds_implied


def evaluate_player_prop(
    player_meta,
    prop,
    logs,
    prior_by_season,
    season,
    target_day,
    inj_adjustment,
    opp_context=None,
    vegas_spread=None,
    min_edge=0.03,
    max_juice=-185,
    stress_minutes=4.0,
):
    """Run Active Baseline, NB10, Model v3, and 4-gate filters on one live 2-way DK 3PM prop."""
    eligible = _eligible_player_games(logs, season, target_day)
    if len(eligible) < 5:
        return None

    base_pred = base_predict(eligible, ORIGINAL_ID)
    nb10_pred = base_predict(eligible, "opportunity_nb10")
    v3_pred = predict_v3(eligible, prior_by_season or {}, season, m0=150.0, p0=100.0, dist=10)
    if not base_pred or not nb10_pred or not v3_pred:
        return None

    v3_inj = apply_injury_adjustment(v3_pred, inj_adjustment)
    opp_ctx = opp_context or {}
    v3_adj = apply_context_adjustment(
        v3_inj,
        opp_3pa_allowed=opp_ctx.get("opp3paPer100"),
        league_3pa=opp_ctx.get("league3paPer100") or DEFAULT_LEAGUE_3PA,
        opp_3p_pct_allowed=opp_ctx.get("opp3pPct"),
        vegas_spread=vegas_spread,
    )

    line = prop["line"]
    side_reports = {}
    for side in ("over", "under"):
        odds = prop["overOdds"] if side == "over" else prop["underOdds"]
        open_odds = prop.get("openOverOdds") if side == "over" else prop.get("openUnderOdds")
        no_vig = prop.get("noVigOver") if side == "over" else prop.get("noVigUnder")
        implied = american_implied(odds)

        p_base = _side_no_push_prob(base_pred, line, side)
        p_nb10 = _side_no_push_prob(nb10_pred, line, side)
        p_v3 = _side_no_push_prob(v3_pred, line, side)
        p_adj = _side_no_push_prob(v3_adj, line, side)

        edges = {
            "base": p_base - implied,
            "nb10": p_nb10 - implied,
            "v3": p_v3 - implied,
            "adjV3": p_adj - implied,
        }
        fair_edge = (p_adj - no_vig) if no_vig is not None else edges["adjV3"]

        stress_edges = {
            "base": _stress_edge(base_pred, line, side, implied, stress_minutes),
            "nb10": _stress_edge(nb10_pred, line, side, implied, stress_minutes),
            "adjV3": _stress_edge(v3_adj, line, side, implied, stress_minutes),
        }
        min_stress = min(stress_edges.values())

        rejects = []
        if inj_adjustment.get("withhold"):
            rejects.append(f"player_{inj_adjustment.get('playerStatus', 'out').lower()}")
        if not all(e >= min_edge for e in edges.values()):
            rejects.append("fails_consensus_edge")
        if side == "under" and inj_adjustment.get("newAbsenceUnderTrap"):
            rejects.append("new_absence_under_trap")
        if side == "over" and v3_adj.get("blowoutRisk"):
            blowout_stress = _stress_edge(v3_adj, line, side, implied, max(6.0, stress_minutes))
            if blowout_stress < 0.0:
                rejects.append("blowout_starter_over")
        if stress_edges["adjV3"] < -0.02:
            rejects.append("fails_minutes_stress")
        if odds < max_juice:
            rejects.append(f"heavy_juice({odds})")

        suggested_units = 0.0
        if not rejects:
            adj_edge = edges["adjV3"]
            if adj_edge >= 0.07 and min_stress > 0 and inj_adjustment.get("playerStatus") != "Questionable" and not v3_adj.get("blowoutRisk"):
                suggested_units = 1.0
            elif adj_edge >= 0.05 and stress_edges["adjV3"] > 0:
                suggested_units = 0.75
            else:
                suggested_units = 0.50

        side_reports[side] = {
            "side": side,
            "odds": odds,
            "openOdds": open_odds,
            "implied": round(implied, 4),
            "noVig": round(no_vig, 4) if no_vig is not None else None,
            "probs": {k: round(v, 4) for k, v in (("base", p_base), ("nb10", p_nb10), ("v3", p_v3), ("adjV3", p_adj))},
            "edges": {k: round(v, 4) for k, v in edges.items()},
            "fairEdge": round(fair_edge, 4),
            "stressEdges": {k: round(v, 4) for k, v in stress_edges.items()},
            "minStressEdge": round(min_stress, 4),
            "rejectReasons": rejects,
            "qualified": len(rejects) == 0,
            "suggestedUnits": suggested_units,
        }

    best_side = max(("over", "under"), key=lambda s: side_reports[s]["edges"]["adjV3"])
    best = side_reports[best_side]
    if best["edges"]["adjV3"] < 0 and not best["rejectReasons"]:
        return None

    return {
        "playerId": str(player_meta.get("id") or prop["athleteId"]),
        "player": player_meta.get("name") or f"Player {prop['athleteId']}",
        "team": player_meta.get("team", ""),
        "teamId": str(player_meta.get("teamId") or ""),
        "gameId": player_meta.get("gameId", ""),
        "matchup": player_meta.get("matchup", ""),
        "line": line,
        "openLine": prop.get("openLine"),
        "lineMoved": prop.get("lineMoved"),
        "bestSide": best_side,
        "status": "QUALIFIED" if best["qualified"] else "REJECTED",
        "suggestedUnits": best["suggestedUnits"],
        "rejectReasons": best["rejectReasons"],
        "odds": best["odds"],
        "openOdds": best["openOdds"],
        "edges": best["edges"],
        "fairEdge": best["fairEdge"],
        "minStressEdge": best["minStressEdge"],
        "expectedMinutes": round(v3_adj["expectedMinutes"], 2),
        "baseExpectedMinutes": round(v3_pred["expectedMinutes"], 2),
        "minutesBump": inj_adjustment.get("minutesBump", 0.0),
        "expectedThreesBaseV3": round(v3_pred["expectedThrees"], 3),
        "expectedThreesAdj": round(v3_adj["expectedThrees"], 3),
        "adjModelMean": round(v3_adj["expectedThrees"], 4),
        "oppMultiplier": v3_adj.get("oppMultiplier", 1.0),
        "blowoutRisk": bool(v3_adj.get("blowoutRisk")),
        "newAbsenceUnderTrap": bool(inj_adjustment.get("newAbsenceUnderTrap")),
        "playerStatus": inj_adjustment.get("playerStatus", "Healthy"),
        "warnings": list(dict.fromkeys(inj_adjustment.get("warnings", []) + v3_adj.get("contextNotes", []))),
        "sides": side_reports,
    }


def evaluate_game_lines(game, home_stats, away_stats, pickcenter, kalshi, home_absences, away_absences, v2_pred=None):
    """Score unchanged L10 game spread/total baseline alongside calibrated Game Model v2."""
    home_pf = finite_number((home_stats or {}).get("pointsFor"))
    home_pa = finite_number((home_stats or {}).get("pointsAgainst"))
    away_pf = finite_number((away_stats or {}).get("pointsFor"))
    away_pa = finite_number((away_stats or {}).get("pointsAgainst"))
    home_n = (home_stats or {}).get("sampleSize") or 0
    away_n = (away_stats or {}).get("sampleSize") or 0

    proj_margin = proj_total = raw_home = raw_away = None
    if home_n >= 5 and away_n >= 5 and None not in (home_pf, home_pa, away_pf, away_pa):
        raw_home = (home_pf + away_pa) / 2.0
        raw_away = (away_pf + home_pa) / 2.0
        proj_margin = round((raw_home - raw_away) + MARGIN_BIAS, 2)
        proj_total = round((raw_home + raw_away) + TOTAL_BIAS, 2)

    dk_spread = (pickcenter or {}).get("homeSpread")
    dk_total = (pickcenter or {}).get("overUnder")
    margin_diff = round(proj_margin - (-dk_spread), 2) if proj_margin is not None and dk_spread is not None else None
    total_diff = round(proj_total - dk_total, 2) if proj_total is not None and dk_total is not None else None

    spread_lean = None
    home_abbr = _team_abbr(game["home"])
    away_abbr = _team_abbr(game["away"])
    if margin_diff is not None:
        if margin_diff > 0:
            spread_lean = f"{home_abbr} {dk_spread:+g}"
        elif margin_diff < 0:
            spread_lean = f"{away_abbr} {-dk_spread:+g}"

    total_lean = None
    if total_diff is not None:
        if total_diff > 0:
            total_lean = f"Over {dk_total:g}"
        elif total_diff < 0:
            total_lean = f"Under {dk_total:g}"

    chaos_players = (
        len((home_absences or {}).get("newOut", []))
        + len((away_absences or {}).get("newOut", []))
        + len((home_absences or {}).get("doubtful", []))
        + len((away_absences or {}).get("doubtful", []))
        + sum(1 for q in (home_absences or {}).get("questionable", []) + (away_absences or {}).get("questionable", []) if q.get("avgMinutes", 0) >= 20.0)
    )

    kalshi_quotes = {}
    for c in (kalshi or {}).get("contracts", []):
        suffix = str(c.get("ticker", "")).rsplit("-", 1)[-1]
        kalshi_quotes[suffix] = {"yesAsk": c.get("yesAsk"), "noAsk": c.get("noAsk")}

    result = {
        "gameId": str(game["id"]),
        "matchup": f"{away_abbr} @ {home_abbr}",
        "date": game.get("date"),
        "state": game.get("state"),
        "projHomePts": round(raw_home + MARGIN_BIAS / 2.0 + TOTAL_BIAS / 2.0, 2) if raw_home is not None else None,
        "projAwayPts": round(raw_away - MARGIN_BIAS / 2.0 + TOTAL_BIAS / 2.0, 2) if raw_away is not None else None,
        "projMargin": proj_margin,
        "projTotal": proj_total,
        "dkHomeSpread": dk_spread,
        "dkTotal": dk_total,
        "marginEdgePts": abs(margin_diff) if margin_diff is not None else None,
        "spreadLean": spread_lean,
        "totalEdgePts": abs(total_diff) if total_diff is not None else None,
        "totalLean": total_lean,
        "injuryChaosCount": chaos_players,
        "injuryChaosFlag": chaos_players >= 4,
        "kalshi": kalshi_quotes,
    }
    if v2_pred:
        probs = game_probabilities(v2_pred["projMargin"], v2_pred["projTotal"], dk_spread, dk_total)
        inj_info = v2_pred.get("injuryAdj") or {}
        v2_total_lean = None
        v2_total_edge = None
        v2_total_qualified = False
        v2_total_rejects = []
        if dk_total is not None and "overProb" in probs:
            settled = max(1e-6, 1.0 - probs.get("totalPushProb", 0.0))
            ov_e = probs["overProb"] / settled - GAME_STANDARD_IMPLIED
            un_e = probs["underProb"] / settled - GAME_STANDARD_IMPLIED
            if ov_e >= un_e:
                v2_total_side = "over"
                v2_total_lean = f"Over {dk_total:g}"
                v2_total_edge = round(ov_e, 4)
            else:
                v2_total_side = "under"
                v2_total_lean = f"Under {dk_total:g}"
                v2_total_edge = round(un_e, 4)
            total_gap_pts = abs(v2_pred["projTotal"] - dk_total)
            if v2_total_edge < 0.05:
                v2_total_rejects.append("below_min_edge_5pct")
            if v2_total_edge > 0.14 or total_gap_pts > 8.5:
                v2_total_rejects.append("market_disagreement_audit")
            if v2_total_side == "under" and v2_pred.get("homeB2B") and v2_pred.get("awayB2B") and (v2_pred.get("projPoss") or 0.0) >= 101.0:
                v2_total_rejects.append("fast_double_b2b_under")
            if v2_total_side == "under" and inj_info.get("defensiveAbsenceFlag"):
                v2_total_rejects.append("defensive_specialist_out")
            if v2_total_side == "under" and inj_info.get("returningStarFlag"):
                v2_total_rejects.append("returning_star_under")
            if inj_info.get("waitForOfficialReport"):
                v2_total_rejects.append("wait_for_official_report")
            if result["injuryChaosFlag"]:
                v2_total_rejects.append("injury_chaos")
            v2_total_qualified = len(v2_total_rejects) == 0
        kalshi_edge = {}
        if "homeWinProb" in probs:
            h_q = kalshi_quotes.get(home_abbr)
            a_q = kalshi_quotes.get(away_abbr)
            if h_q and h_q.get("yesAsk") is not None:
                kalshi_edge[home_abbr] = round(probs["homeWinProb"] - float(h_q["yesAsk"]), 4)
            if a_q and a_q.get("yesAsk") is not None:
                kalshi_edge[away_abbr] = round(probs["awayWinProb"] - float(a_q["yesAsk"]), 4)
        result.update({
            "v2HomePts": v2_pred["projHomePts"],
            "v2AwayPts": v2_pred["projAwayPts"],
            "v2Margin": v2_pred["projMargin"],
            "v2Total": v2_pred["projTotal"],
            "v2InjuryAdj": inj_info,
            "v2Probs": probs,
            "v2TotalLean": v2_total_lean,
            "v2TotalEdge": v2_total_edge,
            "v2TotalQualified": v2_total_qualified,
            "v2TotalRejectReasons": v2_total_rejects,
            "kalshiEdge": kalshi_edge,
            "spreadNote": "research_only_injury_sensitive",
        })
    return result


def _team_opp_context_and_recent(boxes_by_id, team_history, team_id, season):
    """Build recent completed team boxscore player lists, opponent 3PA/100, and normalized games."""
    recent_games = []
    normalized_games = []
    opp_3pa_sum = 0.0
    opp_3pm_sum = 0.0
    poss_sum = 0.0
    for event in team_history:
        eid = str(event.get("id") or "")
        summary = (boxes_by_id.get(eid) or {}).get("data") or {}
        if not summary:
            continue
        players = extract_boxscore_players(summary, team_id)
        recent_games.append({"id": eid, "date": event.get("date"), "players": players})
        try:
            norm = normalize_summary(summary, expected_id=eid, expected_season=season)
            normalized_games.append(norm)
            other = norm["away"] if norm["home"]["id"] == str(team_id) else norm["home"]
            poss = norm.get("estimatedPossessions")
            if poss and other.get("fg3a") is not None and other.get("fg3m") is not None:
                opp_3pa_sum += other["fg3a"]
                opp_3pm_sum += other["fg3m"]
                poss_sum += poss
        except (CollectionError, ValueError, KeyError, TypeError):
            pass
    return recent_games, {
        "opp3paPer100": round((opp_3pa_sum / poss_sum) * 100.0, 2) if poss_sum > 0 else None,
        "opp3pPct": round(opp_3pm_sum / opp_3pa_sum, 4) if opp_3pa_sum > 0 else None,
        "league3paPer100": DEFAULT_LEAGUE_3PA,
    }, normalized_games


def _match_odds_event(game, events):
    target_date = datetime.fromisoformat(str(game["date"]).replace("Z", "+00:00"))
    home = normalize_team_name(game["home"]["name"])
    away = normalize_team_name(game["away"]["name"])
    matches = []
    for event in events or []:
        if normalize_team_name(event.get("home_team")) != home or normalize_team_name(event.get("away_team")) != away:
            continue
        start = datetime.fromisoformat(str(event.get("commence_time")).replace("Z", "+00:00"))
        if abs((start - target_date).total_seconds()) <= 6 * 3600:
            matches.append(event)
    return matches[0] if len(matches) == 1 else None


def enrich_qualified_with_hardrock(store, games_by_id, qualified, api_key):
    """Fetch Hard Rock FL 3PM quotes only for games containing QUALIFIED plays (1 credit/game)."""
    if not qualified or not api_key:
        return None
    headers = {"x-api-key": api_key}
    events_env = store.get_json(f"{ODDS_BASE}/events", ttl=300, source="The Odds API", headers=headers)
    events = events_env.get("data") if isinstance(events_env.get("data"), list) else []
    quota = dict(events_env.get("quota") or {})

    by_game = defaultdict(list)
    for item in qualified:
        if item.get("gameId") in games_by_id:
            by_game[item["gameId"]].append(item)

    query = urlencode({
        "bookmakers": "hardrockbet_fl,draftkings",
        "markets": "player_threes",
        "oddsFormat": "american",
        "dateFormat": "iso",
    })
    games_queried = 0
    for gid, items in by_game.items():
        odds_event = _match_odds_event(games_by_id[gid], events)
        if not odds_event:
            continue
        odds_env = store.get_json(
            f"{ODDS_BASE}/events/{odds_event['id']}/odds?{query}",
            ttl=120,
            source="The Odds API",
            headers=headers,
        )
        games_queried += 1
        if odds_env.get("quota"):
            quota = dict(odds_env["quota"])
        hr_outcomes = defaultdict(dict)
        for book in (odds_env.get("data") or {}).get("bookmakers", []):
            if book.get("key") != "hardrockbet_fl":
                continue
            for market in book.get("markets", []):
                if market.get("key") != "player_threes":
                    continue
                for out in market.get("outcomes", []):
                    pnorm = normalize_player_name(out.get("description") or "")
                    side = str(out.get("name") or "").casefold()
                    if pnorm and side in ("over", "under"):
                        hr_outcomes[pnorm][side] = {
                            "line": finite_number(out.get("point")),
                            "odds": out.get("price"),
                        }
        for c in items:
            pnorm = normalize_player_name(c["player"])
            side = c["bestSide"]
            hr_side = hr_outcomes.get(pnorm, {}).get(side)
            if not hr_side or hr_side["line"] is None or hr_side["odds"] is None:
                c["hardRockFl"] = None
                continue
            hr_implied = american_implied(hr_side["odds"])
            mean = c.get("adjModelMean") or c["expectedThreesAdj"]
            p_hr = _side_no_push_prob(
                {"expectedThrees": mean, "distribution": "negative_binomial", "dispersion": 10.0},
                hr_side["line"],
                side,
            )
            opp_side = "under" if side == "over" else "over"
            hr_opp = hr_outcomes.get(pnorm, {}).get(opp_side)
            c["hardRockFl"] = {
                "line": hr_side["line"],
                "odds": int(hr_side["odds"]),
                "oppositeOdds": int(hr_opp["odds"]) if hr_opp and hr_opp.get("odds") is not None else None,
                "edge": round(p_hr - hr_implied, 4),
            }
    return {
        "gamesQueried": games_queried,
        "requestsRemaining": quota.get("x-requests-remaining"),
        "requestsUsed": quota.get("x-requests-used"),
    }


def run_scan(
    target_day=None,
    min_edge=0.03,
    max_juice=-185,
    stress_minutes=4.0,
    include_started=False,
    use_kalshi=True,
    refresh_official_report=True,
    hardrock=False,
    db_path=None,
):
    """Run full-slate NBA 3PM props and L10 game-line scan."""
    _load_dotenv()
    day = target_day or datetime.now(ET).date().isoformat()
    season = season_for(day)
    store = Store(db_path or DEFAULT_DB)
    providers = ProviderService(store)
    kalshi_svc = PredictionService(store) if use_kalshi else None
    prior_map = load_prior_seasons()

    official_refresh = refresh_official() if refresh_official_report else None
    inj_env = _retry_fetch(store, f"{BASE}/injuries", ttl=60, source="ESPN injury updates")
    slate = providers.games(day)
    games = [
        g for g in slate["games"]
        if str(g.get("seasonType")) == "2" and (include_started or g.get("state") == "pre")
    ]

    all_team_ids = [str(g[side]["id"]) for g in games for side in ("home", "away")]
    espn_injuries = parse_injuries(inj_env.get("data") or {}, all_team_ids)
    team_injury_snapshots = load_team_injuries(day, team_ids=all_team_ids, espn_injuries=espn_injuries)

    game_summaries = []
    all_candidates = []
    target_date_obj = datetime.strptime(day, "%Y-%m-%d").date()

    sqlite_norm_by_id = {}
    try:
        with store.connect() as db:
            for row in db.execute("SELECT payload FROM cache WHERE source='ESPN completed box score'").fetchall():
                try:
                    n_g = normalize_summary(json.loads(row["payload"]), expected_season=season)
                    if n_g and n_g.get("id") and str(n_g.get("day") or "") < day:
                        sqlite_norm_by_id[str(n_g["id"])] = n_g
                except (CollectionError, ValueError, KeyError, TypeError):
                    pass
    except Exception:
        pass

    for game in games:
        gid = str(game["id"])
        home_id, away_id = str(game["home"]["id"]), str(game["away"]["id"])
        home_abbr, away_abbr = _team_abbr(game["home"]), _team_abbr(game["away"])
        matchup_label = f"{away_abbr} @ {home_abbr}"

        with ThreadPoolExecutor(max_workers=5) as pool:
            f_sum = pool.submit(_retry_fetch, store, f"{BASE}/summary?event={gid}", 120, "ESPN summary")
            f_props = pool.submit(fetch_free_props, store, gid, 100, 120)
            f_home_sched = pool.submit(_retry_fetch, store, f"{BASE}/teams/{home_id}/schedule?season={season}&seasontype=2", 300, "ESPN schedule")
            f_away_sched = pool.submit(_retry_fetch, store, f"{BASE}/teams/{away_id}/schedule?season={season}&seasontype=2", 300, "ESPN schedule")
            f_kalshi = pool.submit(kalshi_svc.for_game, game) if kalshi_svc else None

            summary_env = f_sum.result()
            free_props = f_props.result()
            home_sched = f_home_sched.result()
            away_sched = f_away_sched.result()
            kalshi = f_kalshi.result() if f_kalshi else None

        pickcenter = parse_pickcenter_odds(summary_env.get("data") or {})
        home_hist = [e for e in completed_before(home_sched.get("data") or {}, target_date_obj) if str(e.get("id")) not in CUP_FINALS][:10]
        away_hist = [e for e in completed_before(away_sched.get("data") or {}, target_date_obj) if str(e.get("id")) not in CUP_FINALS][:10]
        box_ids = list(dict.fromkeys(str(e["id"]) for e in home_hist + away_hist))

        with ThreadPoolExecutor(max_workers=6) as pool:
            box_envs = list(pool.map(lambda eid: _retry_fetch(store, f"{BASE}/summary?event={eid}", 21600, "ESPN completed box score"), box_ids))
        boxes_by_id = dict(zip(box_ids, box_envs))

        home_rows = [r for r in (parse_team_game((boxes_by_id[str(e["id"])].get("data") or {}), home_id) for e in home_hist) if r]
        away_rows = [r for r in (parse_team_game((boxes_by_id[str(e["id"])].get("data") or {}), away_id) for e in away_hist) if r]
        home_rest, _ = validated_rest_context(home_sched.get("data") or {}, target_date_obj, gid)
        away_rest, _ = validated_rest_context(away_sched.get("data") or {}, target_date_obj, gid)
        home_agg = aggregate_team_games(game["home"]["name"], home_rows, home_rest, target_date_obj)
        away_agg = aggregate_team_games(game["away"]["name"], away_rows, away_rest, target_date_obj)

        home_recent, home_ctx, home_norm = _team_opp_context_and_recent(boxes_by_id, home_hist, home_id, season)
        away_recent, away_ctx, away_norm = _team_opp_context_and_recent(boxes_by_id, away_hist, away_id, season)

        for n_g in list(home_norm) + list(away_norm):
            if n_g and n_g.get("id") and str(n_g.get("day") or "") < day:
                sqlite_norm_by_id[str(n_g["id"])] = n_g
        merged_extra = list(sqlite_norm_by_id.values())

        home_roster = {}
        away_roster = {}
        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_hr = pool.submit(providers.roster, home_id)
                f_ar = pool.submit(providers.roster, away_id)
                home_roster = {str(p["id"]): p for p in f_hr.result()["players"]}
                away_roster = {str(p["id"]): p for p in f_ar.result()["players"]}
        except Exception:
            pass

        season_records = load_season_records(day, extra_games=merged_extra)
        home_abs = classify_team_absences(
            home_id,
            team_injury_snapshots.get(home_id),
            home_recent,
            season_games=season_records,
            active_roster_ids=set(home_roster) or None,
        )
        away_abs = classify_team_absences(
            away_id,
            team_injury_snapshots.get(away_id),
            away_recent,
            season_games=season_records,
            active_roster_ids=set(away_roster) or None,
        )

        ratings = load_live_efficiency_ratings(day, extra_games=merged_extra)
        g_inj = game_injury_adjustment(home_abs, away_abs)
        v2_pred = predict_game_v2(
            ratings, home_id, away_id,
            home_b2b=bool(home_rest.get("backToBack")),
            away_b2b=bool(away_rest.get("backToBack")),
            injury_adj=g_inj,
        )

        game_line = evaluate_game_lines(game, home_agg, away_agg, pickcenter, kalshi, home_abs, away_abs, v2_pred=v2_pred)
        game_line["propsCount"] = free_props["count"]
        game_summaries.append(game_line)

        if not free_props["props"]:
            continue

        if not home_roster or not away_roster:
            with ThreadPoolExecutor(max_workers=2) as pool:
                f_hr = pool.submit(providers.roster, home_id)
                f_ar = pool.submit(providers.roster, away_id)
                home_roster = {str(p["id"]): p for p in f_hr.result()["players"]}
                away_roster = {str(p["id"]): p for p in f_ar.result()["players"]}

        prop_tasks = []
        for prop in free_props["props"]:
            aid = prop["athleteId"]
            if aid in home_roster:
                side_info = (home_roster[aid]["name"], home_roster[aid].get("position") or "", home_abbr, home_id, home_abs, away_ctx, pickcenter.get("homeSpread") if pickcenter else None)
            elif aid in away_roster:
                opp_spread = -(pickcenter["homeSpread"]) if pickcenter and pickcenter.get("homeSpread") is not None else None
                side_info = (away_roster[aid]["name"], away_roster[aid].get("position") or "", away_abbr, away_id, away_abs, home_ctx, opp_spread)
            else:
                continue
            prop_tasks.append((prop, side_info))

        def _fetch_logs_and_priors(item):
            aid = item[0]["athleteId"]
            cur = providers.player_logs(aid, season)
            p_seasons = prior_map.get(aid)
            if not p_seasons:
                p_seasons = {}
                for ps in (season - 1, season - 2):
                    env = _retry_fetch(store, f"{WEB}/athletes/{aid}/gamelog?season={ps}", ttl=86400, source="ESPN player game log")
                    data = env.get("data") or {}
                    rep = next((f.get("value") for f in data.get("filters", []) if f.get("name") == "season"), None)
                    if rep is None or str(rep) == str(ps):
                        pg = [r for r in parse_player_logs(data) if r.get("seasonType") == f"{ps - 1}-{str(ps)[-2:]} Regular Season"]
                        if pg:
                            p_seasons[ps] = pg
            return cur, p_seasons

        with ThreadPoolExecutor(max_workers=6) as pool:
            logs_list = list(pool.map(_fetch_logs_and_priors, prop_tasks))

        for (prop, (pname, ppos, pteam, ptid, pabs, opp_ctx, vegas_spread)), (player_logs, player_priors) in zip(prop_tasks, logs_list):
            if player_logs["player"].get("name"):
                pname = player_logs["player"]["name"]
            if not ppos and player_logs["player"].get("position"):
                ppos = player_logs["player"]["position"]
            elig = _eligible_player_games(player_logs["games"], season, target_day)
            if len(elig) < 5:
                continue
            v3_raw = predict_v3(elig, player_priors, season, m0=150.0, p0=100.0, dist=10)
            if v3_raw is None:
                continue
            inj_adj = evaluate_injury_adjustment(prop["athleteId"], pname, v3_raw["expectedMinutes"], pabs, player_position=ppos)
            evaluated = evaluate_player_prop(
                {"id": prop["athleteId"], "name": pname, "team": pteam, "teamId": ptid, "gameId": gid, "matchup": matchup_label},
                prop,
                player_logs["games"],
                player_priors,
                season,
                target_day,
                inj_adj,
                opp_context=opp_ctx,
                vegas_spread=vegas_spread,
                min_edge=min_edge,
                max_juice=max_juice,
                stress_minutes=stress_minutes,
            )
            if evaluated:
                all_candidates.append(evaluated)

    qualified = sorted(
        [c for c in all_candidates if c["status"] == "QUALIFIED"],
        key=lambda c: (c["suggestedUnits"], c["edges"]["adjV3"]),
        reverse=True,
    )
    rejected = sorted(
        [c for c in all_candidates if c["status"] == "REJECTED" and c["edges"]["adjV3"] >= min_edge],
        key=lambda c: c["edges"]["adjV3"],
        reverse=True,
    )
    odds_api_meta = None
    if hardrock:
        api_key = os.getenv("ODDS_API_KEY", "").strip()
        if api_key:
            games_by_id = {str(g["id"]): g for g in games}
            odds_api_meta = enrich_qualified_with_hardrock(store, games_by_id, qualified, api_key)
        else:
            odds_api_meta = {"error": "ODDS_API_KEY not configured"}

    return {
        "date": day,
        "season": season,
        "gamesScanned": len(games),
        "officialReportRefresh": official_refresh,
        "oddsApiQuota": odds_api_meta,
        "qualifiedProps": qualified,
        "rejectedEdgeProps": rejected,
        "gameLines": game_summaries,
    }


def format_scan_text(result):
    lines = [
        f"NBA Daily Scan — {result['date']} ({result['gamesScanned']} pregame regular-season games scanned)",
        "",
        "=== QUALIFIED 3PM STRAIGHT BETS ===",
    ]
    if not result["qualifiedProps"]:
        lines.append("  No 3PM props survived all 4 gates.")
    else:
        for c in result["qualifiedProps"]:
            side_txt = f"{c['bestSide'].title()} {c['line']}"
            move = f" (open {c['openOdds']:+d})" if c.get("openOdds") is not None and c["openOdds"] != c["odds"] else ""
            bump = f", +{c['minutesBump']:.1f}m inj bump" if c["minutesBump"] > 0 else ""
            blow = " [BLOWOUT RISK]" if c["blowoutRisk"] else ""
            hr = c.get("hardRockFl")
            hr_txt = f" | HR FL {hr['line']} ({hr['odds']:+d}, edge {hr['edge']:+.1%})" if hr else ""
            lines.append(
                f"  [{c['suggestedUnits']:.2f}u] {c['player']} ({c['team']} | {c['matchup']}) "
                f"{side_txt} ({c['odds']:+d}{move}) | AdjV3 edge {c['edges']['adjV3']:+.1%}, "
                f"fair {c['fairEdge']:+.1%}, min-stress {c['minStressEdge']:+.1%}, "
                f"exp {c['expectedThreesAdj']:.2f} in {c['expectedMinutes']:.1f}m{bump}{blow}{hr_txt}"
            )
    if result.get("oddsApiQuota"):
        q = result["oddsApiQuota"]
        if q.get("error"):
            lines.append(f"  (Hard Rock FL check skipped: {q['error']})")
        else:
            lines.append(
                f"  (Hard Rock FL checked {q.get('gamesQueried', 0)} shortlisted game(s); "
                f"Odds API credits remaining: {q.get('requestsRemaining')}, used: {q.get('requestsUsed')})"
            )
    lines.extend(["", "=== REJECTED / TRAP AUDIT (raw edge >= min-edge) ==="])
    if not result["rejectedEdgeProps"]:
        lines.append("  None.")
    else:
        for c in result["rejectedEdgeProps"][:15]:
            side_txt = f"{c['bestSide'].title()} {c['line']}"
            lines.append(
                f"  [PASS] {c['player']} ({c['team']}) {side_txt} ({c['odds']:+d}) | "
                f"AdjV3 edge {c['edges']['adjV3']:+.1%} -> {', '.join(c['rejectReasons'])}"
            )
    lines.extend(["", "=== GAME LINES (L10 BASELINE + GAME MODEL V2 vs DK PICKCENTER) ==="])
    for g in result["gameLines"]:
        sp = f"{g['dkHomeSpread']:+g}" if g["dkHomeSpread"] is not None else "n/a"
        tot = f"{g['dkTotal']:g}" if g["dkTotal"] is not None else "n/a"
        chaos = f" [CHAOS:{g['injuryChaosCount']}]" if g["injuryChaosFlag"] else ""
        v2_inj = g.get("v2InjuryAdj") or {}
        wait = " [WAIT: Q-STARS]" if v2_inj.get("waitForOfficialReport") else ""
        ret_names = ", ".join(r["name"] for r in v2_inj.get("returningStars", [])[:2])
        ret_txt = f" [RET-STAR: {ret_names}]" if ret_names else ""
        t_play = " [V2 TOTAL PLAY]" if g.get("v2TotalQualified") else ""
        v2_txt = ""
        if g.get("v2Total") is not None:
            probs = g.get("v2Probs") or {}
            t_edge = f" ({g['v2TotalEdge']:+.1%})" if g.get("v2TotalEdge") is not None else ""
            w_p = f" Win {probs['homeWinProb']:.0%}" if "homeWinProb" in probs else ""
            v2_txt = f" | V2 Mgn {g['v2Margin']} Tot {g['v2Total']} [{g.get('v2TotalLean') or 'n/a'}{t_edge}{w_p}]"
        lean_s = f"{g['spreadLean']} ({g['marginEdgePts']:+.1f} pts)" if g["spreadLean"] else "n/a"
        lean_t = f"{g['totalLean']} ({g['totalEdgePts']:+.1f} pts)" if g["totalLean"] else "n/a"
        lines.append(
            f"  {g['matchup']:11s} | DK {sp} / O/U {tot} | L10 Mgn {g['projMargin']} Tot {g['projTotal']} "
            f"({lean_s} | {lean_t}){v2_txt} | Props:{g['propsCount']}{t_play}{ret_txt}{wait}{chaos}"
        )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", default=None, help="Target ET date YYYY-MM-DD (default today)")
    parser.add_argument("--min-edge", type=float, default=0.03)
    parser.add_argument("--max-juice", type=int, default=-185)
    parser.add_argument("--stress-minutes", type=float, default=4.0)
    parser.add_argument("--include-started", action="store_true")
    parser.add_argument("--no-kalshi", action="store_true")
    parser.add_argument("--no-official-refresh", action="store_true")
    parser.add_argument("--hardrock", action="store_true", help="Check Hard Rock FL prices on qualified games only (1 Odds API credit/game)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    result = run_scan(
        target_day=args.date,
        min_edge=args.min_edge,
        max_juice=args.max_juice,
        stress_minutes=args.stress_minutes,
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
