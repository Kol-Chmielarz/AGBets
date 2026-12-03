"""Backtest NFL v2/v3/v4 and 4-gate filters against real 2026 Week 1-12 DraftKings prop lines."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import time
import urllib.request

from nfl.features_v4 import load_rich_nfl_data
from nfl.model import num
from nfl.model_v2 import MARKETS, ROOT, build_examples
from nfl.model_v3 import (
    augment_examples as augment_v3,
    build_qb_history,
    evaluate_walk_forward_v3,
    prop_probabilities as v3_prop_probs,
)
from nfl.model_v4 import (
    YARDS_MARKETS,
    augment_examples_v4,
    calibrated_prop_probabilities,
    evaluate_walk_forward_v4,
)
from nfl.providers import CORE, ESPN_PROP_TYPE_MAP

CACHE_PATH = ROOT / "data" / "nfl-model-v4" / "espn_2026_prop_lines.json"
REPORT_PATH = ROOT / "data" / "nfl-model-v4" / "market_backtest_2026.json"
ATHLETE_RE = re.compile(r"/athletes/([0-9]{1,12})")
STANDARD_IMPLIED = 110.0 / 210.0
WIN_PROFIT = 100.0 / 110.0

STRESS_DELTA = {
    "rushing_yards": 3.0,
    "receiving_yards": 2.0,
    "receptions": 2.0,
    "passing_yards": 4.0,
    "completions": 4.0,
}


def _fetch_game_props(espn_id):
    by_key = {}
    for page in range(1, 5):
        url = f"{CORE}/events/{espn_id}/competitions/{espn_id}/odds/100/propBets?limit=1000&page={page}"
        raw = None
        last_err = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw = json.loads(resp.read().decode())
                last_err = None
                break
            except Exception as exc:
                last_err = str(exc)
                if attempt < 2:
                    time.sleep(0.35 * (attempt + 1))
        if last_err is not None or not isinstance(raw, dict):
            if page == 1:
                return str(espn_id), [], last_err or "failed"
            break
        items = raw.get("items", [])
        if not items:
            break
        for item in items:
            if not isinstance(item, dict):
                continue
            market = ESPN_PROP_TYPE_MAP.get(str((item.get("type") or {}).get("id") or ""))
            if market not in MARKETS:
                continue
            cur = num(((item.get("current") or {}).get("target") or {}).get("value"))
            if cur is None:
                continue
            m = ATHLETE_RE.search(str((item.get("athlete") or {}).get("$ref") or ""))
            if not m:
                continue
            aid = m.group(1)
            is_half = abs((cur % 1.0) - 0.5) < 1e-6
            prev = by_key.get((aid, market))
            if prev is not None:
                prev_half = abs((prev["close_line"] % 1.0) - 0.5) < 1e-6
                if prev_half or not is_half:
                    continue
            op = num(((item.get("open") or {}).get("target") or {}).get("value"))
            by_key[(aid, market)] = {
                "espn_athlete_id": aid,
                "market": market,
                "open_line": op,
                "close_line": cur,
                "move": round(cur - op, 2) if op is not None else None,
            }
        if int(raw.get("pageCount") or 1) <= page:
            break
    return str(espn_id), list(by_key.values()), None


def collect_2026_prop_lines(games, cache_path=CACHE_PATH, refresh=False):
    """Fetch and cache 2026 completed regular-season DraftKings prop lines from ESPN Core."""
    cache_path = Path(cache_path)
    cached = {}
    if cache_path.is_file() and not refresh:
        try:
            cached = json.loads(cache_path.read_text()).get("games", {})
        except (OSError, ValueError):
            cached = {}

    targets = []
    for g in games.values():
        if str(g.get("season")) != "2026" or g.get("game_type") != "REG":
            continue
        if num(g.get("home_score")) is None or not g.get("espn"):
            continue
        eid = str(g["espn"])
        if eid not in cached:
            targets.append((g["game_id"], eid))

    failures = 0
    if targets:
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda item: (item[0], *_fetch_game_props(item[1])), targets))
        for game_id, espn_id, rows, err in results:
            if err and not rows:
                failures += 1
                continue
            cached[espn_id] = {"game_id": game_id, "props": rows}
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "games_cached": len(cached),
            "games": cached,
        }, separators=(",", ":")) + "\n")
        tmp.replace(cache_path)

    by_lookup = {}
    for entry in cached.values():
        gid = entry["game_id"]
        for p in entry.get("props", []):
            by_lookup[(gid, p["espn_athlete_id"], p["market"])] = p
    return by_lookup, len(cached), failures


def _grade_bet(actual, line, side):
    if side == "over":
        if actual > line:
            return "win", WIN_PROFIT
        if actual < line:
            return "loss", -1.0
        return "push", 0.0
    if actual < line:
        return "win", WIN_PROFIT
    if actual > line:
        return "loss", -1.0
    return "push", 0.0


def _summarize_bets(bets):
    wins = sum(1 for b in bets if b["result"] == "win")
    losses = sum(1 for b in bets if b["result"] == "loss")
    pushes = sum(1 for b in bets if b["result"] == "push")
    decided = wins + losses
    units = round(sum(b["net"] for b in bets), 3)
    clv_obs = [b["beat_close"] for b in bets if b["beat_close"] is not None]
    by_market = {}
    for m in MARKETS:
        mb = [b for b in bets if b["market"] == m]
        mw = sum(1 for b in mb if b["result"] == "win")
        ml = sum(1 for b in mb if b["result"] == "loss")
        mu = round(sum(b["net"] for b in mb), 2)
        by_market[m] = {"bets": len(mb), "record": f"{mw}-{ml}", "winPct": round(100 * mw / (mw + ml), 1) if (mw + ml) else None, "units": mu}
    return {
        "bets": len(bets),
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "winPct": round(100 * wins / decided, 2) if decided else None,
        "units": units,
        "roiPct": round(100 * units / decided, 2) if decided else None,
        "clvBeatPct": round(100 * sum(clv_obs) / len(clv_obs), 1) if clv_obs else None,
        "byMarket": by_market,
    }


def run_market_backtest(min_edge=0.04, steam_cap_yds=2.0, steam_cap_cnt=0.5, refresh_lines=False):
    dataset = load_rich_nfl_data()
    prop_lines, games_cached, fetch_failures = collect_2026_prop_lines(dataset["games"], refresh=refresh_lines)
    gsis_to_espn = dataset["gsis_to_espn"]

    base_examples = build_examples(dataset)
    qb_map = build_qb_history(dataset["games"])
    v3_examples = augment_v3([dict(ex, features=dict(ex["features"])) for ex in base_examples], dataset["games"], qb_map)
    v3_preds, _, _, _ = evaluate_walk_forward_v3(v3_examples)

    v4_examples = augment_examples_v4([dict(ex, features=dict(ex["features"])) for ex in base_examples], dataset)
    v4_preds, _, _ = evaluate_walk_forward_v4(v4_examples)

    # Index v3 predictions by (event_id, player_id, market) and fit 2025 v3 residuals
    v3_artifact = json.loads((ROOT / "data" / "nfl-model-v3" / "model.json").read_text())
    v4_artifact = json.loads((ROOT / "data" / "nfl-model-v4" / "model.json").read_text())

    v3_by_key = {}
    for r in v3_preds:
        if r["season"] == 2026:
            m = r["market"]
            sel = v3_artifact["markets"][m]["method"]
            v3_by_key[(r["event_id"], r["player_id"], m)] = r["predictions"][sel]

    strategies = {"v3_raw": [], "v4_raw": [], "v4_consensus": [], "v4_4gate": []}
    matched_rows = 0

    for row in v4_preds:
        if row["season"] != 2026:
            continue
        m = row["market"]
        espn_aid = gsis_to_espn.get(row["player_id"])
        if not espn_aid:
            continue
        line_info = prop_lines.get((row["event_id"], espn_aid, m))
        if not line_info:
            continue
        matched_rows += 1
        close_line = line_info["close_line"]
        open_line = line_info.get("open_line")
        move = line_info.get("move") or 0.0
        actual = row["actual"]

        # 1. V3 raw (using v3 additive residuals from 2025)
        v3_mean = v3_by_key.get((row["event_id"], row["player_id"], m))
        if v3_mean is not None:
            v3_res = v3_artifact["markets"][m]["residuals_2025"]
            p3 = v3_prop_probs(v3_mean, close_line, v3_res)
            for side, prob_key in (("over", "over_probability"), ("under", "under_probability")):
                settled = 1.0 - p3["push_probability"]
                p_no_push = p3[prob_key] / settled if settled > 0 else 0.0
                if p_no_push - STANDARD_IMPLIED >= min_edge:
                    res, net = _grade_bet(actual, close_line, side)
                    beat = None if open_line is None or move == 0 else ((move > 0) if side == "over" else (move < 0))
                    strategies["v3_raw"].append({"market": m, "side": side, "result": res, "net": net, "beat_close": beat})

        # 2. V4 calibrated
        v4_cfg = v4_artifact["markets"][m]
        v4_sel = v4_cfg["method"]
        v4_mean = row["predictions"][v4_sel]
        v2_mean = row["predictions"]["v2_control"]
        ve_mean = row["predictions"]["vol_eff"]
        var_model = v4_cfg["variance_model"]
        prob_fam = v4_cfg["prob_family"]

        p4 = calibrated_prop_probabilities(v4_mean, close_line, var_model, prob_fam)
        p2 = calibrated_prop_probabilities(v2_mean, close_line, var_model, prob_fam)
        pve = calibrated_prop_probabilities(ve_mean, close_line, var_model, prob_fam)

        for side, prob_key in (("over", "over_probability"), ("under", "under_probability")):
            settled = 1.0 - p4["push_probability"]
            edge4 = (p4[prob_key] / settled - STANDARD_IMPLIED) if settled > 0 else -1.0
            if edge4 < min_edge:
                continue
            res, net = _grade_bet(actual, close_line, side)
            beat = None if open_line is None or move == 0 else ((move > 0) if side == "over" else (move < 0))
            rec = {"market": m, "side": side, "result": res, "net": net, "beat_close": beat}
            strategies["v4_raw"].append(rec)

            # Consensus: v2, v4, and vol_eff all lean > 50% on same side
            if p2[prob_key] > 0.50 and pve[prob_key] > 0.50:
                strategies["v4_consensus"].append(rec)

                # Gate 2: high wind blocks passing/receiving Overs
                high_wind = (row["features"].get("high_wind") or 0.0) >= 1.0
                if high_wind and side == "over" and m in ("passing_yards", "completions", "receiving_yards", "receptions"):
                    continue

                # Gate 3a: volume stress test
                base_vol = max(1.0, row.get("projected_volume_v4") or row["features"].get("anchored_volume") or 1.0)
                delta = STRESS_DELTA[m]
                shifted_vol = max(0.5, base_vol - delta) if side == "over" else (base_vol + delta)
                stressed_mean = v4_mean * (shifted_vol / base_vol)
                p_stress = calibrated_prop_probabilities(stressed_mean, close_line, var_model, prob_fam)
                stress_edge = (p_stress[prob_key] / max(1e-6, 1.0 - p_stress["push_probability"])) - STANDARD_IMPLIED
                if stress_edge < -0.04:
                    continue

                # Gate 3b: anti-steam filter (don't fade sharp steam moving against our side)
                cap = steam_cap_yds if m in YARDS_MARKETS else steam_cap_cnt
                fading_steam = (side == "under" and move >= cap) or (side == "over" and move <= -cap)
                if fading_steam:
                    continue

                strategies["v4_4gate"].append(rec)

    report = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "games_cached": games_cached,
        "fetch_failures": fetch_failures,
        "matched_2026_props": matched_rows,
        "min_edge": min_edge,
        "strategies": {k: _summarize_bets(v) for k, v in strategies.items()},
    }
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(json.dumps(report, indent=2) + "\n")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--min-edge", type=float, default=0.04)
    parser.add_argument("--refresh-lines", action="store_true")
    args = parser.parse_args()
    report = run_market_backtest(min_edge=args.min_edge, refresh_lines=args.refresh_lines)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
