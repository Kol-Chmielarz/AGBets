"""Experimental NFL opportunity, matchup and injury models.

Every feature uses earlier calendar days except explicitly timestamped pregame
injury reports. The target game's snaps, opportunities, weather observations,
score, QB outcome, and betting close are never inputs. Source rows are corrected
historical records, not a complete archive of pregame knowledge.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import csv
from functools import lru_cache
import hashlib
import json
import math
from pathlib import Path
import random
import re
import statistics
from zoneinfo import ZoneInfo

from nfl.model import SPECS, _eligible, game_day, load_history, num, point_prediction

ROOT = Path(__file__).resolve().parent.parent
VERSION = "nfl-context-v2.3"
MARKETS = tuple(SPECS)
ALPHAS = (0.03, 0.3, 3.0)
CORE = ("base", "mean5", "mean10", "last3_delta", "std5", "history_n")
WORKLOAD = ("volume3", "volume5", "volume10", "volume_delta", "efficiency10",
            "volume_times_efficiency", "snaps3", "snaps5", "snap_share5", "snap_share_delta",
            "team_plays5", "projected_snaps", "share5", "player_rest", "long_absence")
DEFENSE = ("home", "team_rest", "opponent_rest", "short_week", "opponent_allowed5",
           "opponent_allowed10", "opponent_volume5", "opponent_efficiency5", "defense_ratio",
           "base_times_defense_ratio", "opponent_plays5", "team_output5", "team_volume5")
ADV_METRICS = ("epa_per_play", "success_rate", "pass_epa_per_play", "rush_epa_per_play", "neutral_pass_rate", "pass_over_expectation", "sack_rate", "explosive_rate", "plays", "dropbacks")
ADVANCED = tuple(f"advanced_{side}_{metric}" for side in ("offense", "defense") for metric in ADV_METRICS)
BLOCKS = {"history": CORE, "workload": CORE + WORKLOAD,
          "defense": CORE + DEFENSE, "workload_defense": CORE + WORKLOAD + DEFENSE}
OUTCOME_KEYS = tuple(set(MARKETS) | {s["role_stat"] for s in SPECS.values()})


def team_key(value):
    value = str(value or "").upper()
    return {"LAR": "LA", "JAC": "JAX", "WSH": "WAS"}.get(value, value)


def mean(values):
    values = [value for value in values if value is not None]
    return statistics.fmean(values) if values else None


def read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))


def fingerprint(path):
    path = Path(path)
    return {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "bytes": path.stat().st_size}


def load_dataset(directory, overlay_path=None, seasons=(2024, 2025, 2026), as_of=None):
    """Join safe IDs, snaps, schedules and verified missing-row corrections."""
    directory = Path(directory)
    rows, inputs, skipped = load_history(directory, seasons=seasons, as_of=as_of)
    dates = {r["event_id"]: r["date"] for r in rows}
    games, snaps, player_ids = {}, {}, {}
    for season in seasons:
        schedules = read_csv(directory / f"{season}-schedules.csv")
        for g in schedules:
            if g.get("season") == str(season) and g.get("game_type") == "REG":
                games[g["game_id"]] = {**g, "home_team": team_key(g.get("home_team")), "away_team": team_key(g.get("away_team"))}
        roster_path, snap_path = directory / f"{season}-rosters.csv", directory / f"{season}-snap_counts.csv"
        inputs += [fingerprint(roster_path), fingerprint(snap_path)]
        mapping = defaultdict(set)
        for r in read_csv(roster_path):
            if r.get("pfr_id") and r.get("gsis_id"):
                mapping[r["pfr_id"]].add(r["gsis_id"])
            if r.get("gsis_id"):
                player_ids[r["gsis_id"]] = r
        candidates = defaultdict(list)
        for r in read_csv(snap_path):
            identities = mapping.get(r.get("pfr_player_id"), set())
            if len(identities) == 1 and r.get("game_type") == "REG":
                candidates[(next(iter(identities)), r.get("game_id"))].append(r)
        for key, values in candidates.items():
            if len(values) == 1:
                r = values[0]
                snaps[key] = {"offense_snaps": num(r.get("offense_snaps")), "offense_pct": num(r.get("offense_pct"))}
    seen = {(r["player_id"], r["event_id"]) for r in rows}
    overlay_meta = {"rows_added": 0, "rows_rejected": 0, "source": None}
    if overlay_path and Path(overlay_path).exists():
        overlay = json.loads(Path(overlay_path).read_text())
        inputs.append(fingerprint(overlay_path))
        overlay_meta["source"] = str(Path(overlay_path).resolve())
        for corrected in overlay.get("rows", []):
            key = (corrected.get("player_id"), corrected.get("event_id"))
            game = games.get(corrected.get("event_id"))
            stats = {k: num(v) for k, v in corrected.get("stats", {}).items() if k in OUTCOME_KEYS}
            if key in seen:
                continue
            # No match based on names or dates alone and no undocumented imputation.
            evidence = corrected.get("reconciliation") or {}
            digest = evidence.get("response_sha256", "")
            teams = {team_key(corrected.get("team")), team_key(corrected.get("opponent"))}
            if (not all(key) or not game or corrected.get("completed") is not True or evidence.get("zero_inference") is not False
                    or not re.fullmatch(r"[a-fA-F0-9]{64}", str(digest)) or not any(v is not None for v in stats.values())
                    or teams != {game["home_team"], game["away_team"]}):
                overlay_meta["rows_rejected"] += 1
                continue
            if game_day(corrected.get("date")) != game_day(game.get("gameday")):
                overlay_meta["rows_rejected"] += 1
                continue
            if num(game.get("home_score")) is None or num(game.get("away_score")) is None:
                continue
            if as_of and game_day(game["gameday"]) > game_day(as_of):
                continue
            seen.add(key)
            rows.append({**corrected, "event_id": key[1], "date": game["gameday"],
                         "season": int(game["season"]), "week": int(game["week"]),
                         "stats": stats, "verified_overlay": True})
            overlay_meta["rows_added"] += 1
    team_plays = defaultdict(list)
    for season in seasons:
        for r in read_csv(directory / f"{season}-snap_counts.csv"):
            value = num(r.get("offense_snaps"))
            if value is not None and r.get("game_type") == "REG":
                team_plays[(r.get("game_id"), team_key(r.get("team")))].append(value)
    for r in rows:
        r["team"], r["opponent"] = team_key(r.get("team")), team_key(r.get("opponent"))
        if r.get("position") == "HB":
            r["position"] = "RB"
        usage = dict(snaps.get((r["player_id"], r["event_id"]), {}))
        if r.get("verified_overlay"):
            for key, raw in (("offense_snaps", "offense_snaps"), ("offense_pct", "offense_snap_pct")):
                if usage.get(key) is None:
                    usage[key] = num(r.get(raw))
        r["usage"] = usage
    rows.sort(key=lambda r: (r["date"], r["event_id"], r["player_id"]))
    advanced = defaultdict(list)
    for season in seasons:
        path = directory.parent / "nfl-advanced" / f"{season}-team-games.json"
        if path.exists():
            inputs.append(fingerprint(path))
            for row in json.loads(path.read_text()).get("rows", []):
                advanced[team_key(row.get("team"))].append(row)
    return {"rows": rows, "games": games, "inputs": inputs, "skipped": skipped, "advanced": dict(advanced),
            "overlay": overlay_meta, "team_plays": {k: max(v) for k, v in team_plays.items()},
            "player_ids": player_ids}


def recorded_team_totals(rows, team_plays):
    """Recorded production totals, without guessing values for omitted rows."""
    grouped = defaultdict(list)
    for row in rows:
        grouped[(row["event_id"], row["team"])].append(row)
    result = []
    for (event_id, team), group in grouped.items():
        first = group[0]
        values = {}
        for key in OUTCOME_KEYS:
            valid = [num(r.get("stats", {}).get(key)) for r in group]
            valid = [v for v in valid if v is not None]
            values[key] = sum(valid) if valid else None
        values["offense_snaps"] = team_plays.get((event_id, team))
        result.append({"event_id": event_id, "team": team, "opponent": first["opponent"], "date": first["date"], "stats": values})
    return result


def _past(rows, cutoff, days=550):
    lower = cutoff - timedelta(days=days)
    return [r for r in rows if (day := game_day(r.get("date"))) is not None and lower <= day < cutoff]


def _injuries(adapter, target, market):
    if adapter is None:
        return {}, {"available": False, "reason": "No injury adapter/data available"}
    try:
        kwargs = {"mode": "strict"}
        if target.get("as_of"):
            kwargs["cutoff"] = target["as_of"]
        result = adapter.features(target["event_id"], target["player_id"], target["team"], **kwargs)
    except (KeyError, ValueError, OSError):
        return {}, {"available": False, "reason": "No timestamp-eligible injury reports"}
    features = {"inj_" + k: num(v) for k, v in result.get("features", {}).items() if isinstance(v, (int, float)) or v is None}
    return features, result.get("meta", {})


def build_features(history, target, market, team_history, opponent_history, league_history, injury_adapter=None, advanced_history=None):
    """Pure pregame feature builder. Never reads target stats or target usage."""
    cutoff = game_day(target.get("date"))
    if cutoff is None:
        raise ValueError("Target requires a calendar date")
    observation_day = game_day(target.get("as_of")) if target.get("as_of") else cutoff
    if observation_day is None:
        raise ValueError("Invalid feature observation cutoff")
    history_cutoff = min(cutoff, observation_day)
    history = sorted(_past(history, history_cutoff), key=lambda r: r["date"])
    history = [r for r in history if num(r.get("stats", {}).get(market)) is not None]
    eligible, reason = _eligible(history, market)
    if not eligible:
        return None, {"eligible": False, "reason": reason}
    own = sorted(_past(team_history, history_cutoff), key=lambda r: r["date"])
    opponent = sorted(_past(opponent_history, history_cutoff), key=lambda r: r["date"])
    league = _past(league_history, history_cutoff, days=365)
    role = SPECS[market]["role_stat"]
    values = [num(r["stats"].get(market)) for r in history]
    volume = [num(r["stats"].get(role)) for r in history]
    v3, v5, v10 = mean(volume[-3:]), mean(volume[-5:]), mean(volume[-10:])
    output5, output10 = mean(values[-5:]), mean(values[-10:])
    total_volume = sum(v for v in volume[-10:] if v is not None)
    efficiency = sum(values[-10:]) / total_volume if total_volume else None
    snaps3 = mean([num(r.get("usage", {}).get("offense_snaps")) for r in history[-3:]])
    snaps5 = mean([num(r.get("usage", {}).get("offense_snaps")) for r in history[-5:]])
    pct5 = mean([num(r.get("usage", {}).get("offense_pct")) for r in history[-5:]])
    pct3 = mean([num(r.get("usage", {}).get("offense_pct")) for r in history[-3:]])
    pct10 = mean([num(r.get("usage", {}).get("offense_pct")) for r in history[-10:]])
    teamplays = mean([r["stats"].get("offense_snaps") for r in own[-5:]])
    own_by_game = {r["event_id"]: r for r in own}
    shares = []
    for r in history[-5:]:
        total = own_by_game.get(r["event_id"], {}).get("stats", {}).get(role)
        val = num(r["stats"].get(role))
        if total and val is not None and r.get("team") == target.get("team"):
            shares.append(val / total)
    rest = (cutoff - game_day(history[-1]["date"])).days
    team_rest = (cutoff - game_day(own[-1]["date"])).days if own else None
    opp_rest = (cutoff - game_day(opponent[-1]["date"])).days if opponent else None
    opp5 = mean([r["stats"].get(market) for r in opponent[-5:]])
    opp10 = mean([r["stats"].get(market) for r in opponent[-10:]])
    oppvol = mean([r["stats"].get(role) for r in opponent[-5:]])
    league_allowed = mean([r["stats"].get(market) for r in league])
    ratio = opp5 / league_allowed if opp5 is not None and league_allowed else None
    base = point_prediction(history, market, "ewma_half3")
    features = {
        "base": base, "mean5": output5, "mean10": output10,
        "last3_delta": mean(values[-3:]) - output10, "std5": statistics.pstdev(values[-5:]), "history_n": min(len(history), 20),
        "volume3": v3, "volume5": v5, "volume10": v10, "volume_delta": v3 - v10 if v3 is not None and v10 is not None else None,
        "efficiency10": efficiency, "volume_times_efficiency": v3 * efficiency if v3 is not None and efficiency is not None else None,
        "snaps3": snaps3, "snaps5": snaps5, "snap_share5": pct5, "snap_share_delta": pct3 - pct10 if pct3 is not None and pct10 is not None else None,
        "team_plays5": teamplays, "projected_snaps": pct5 * teamplays if pct5 is not None and teamplays is not None else None,
        "share5": mean(shares), "player_rest": min(rest, 30), "long_absence": float(rest > 30),
        "home": target.get("home"), "team_rest": min(team_rest, 14) if team_rest is not None else None,
        "opponent_rest": min(opp_rest, 14) if opp_rest is not None else None, "short_week": float(team_rest < 7) if team_rest is not None else None,
        "opponent_allowed5": opp5, "opponent_allowed10": opp10, "opponent_volume5": oppvol,
        "opponent_efficiency5": opp5 / oppvol if opp5 is not None and oppvol else None,
        "defense_ratio": ratio, "base_times_defense_ratio": base * ratio if ratio is not None else None,
        "opponent_plays5": mean([r["stats"].get("offense_snaps") for r in opponent[-5:]]),
        "team_output5": mean([r["stats"].get(market) for r in own[-5:]]),
        "team_volume5": mean([r["stats"].get(role) for r in own[-5:]]),
    }
    injury, injury_meta = _injuries(injury_adapter, target, market)
    features.update(injury)
    if advanced_history is not None:
        for side, team in (("offense", target.get("team")), ("defense", target.get("opponent"))):
            prior = sorted(_past(advanced_history.get(team, []), history_cutoff), key=lambda r: r["date"])[-5:]
            for metric in ADV_METRICS:
                features[f"advanced_{side}_{metric}"] = mean([num(r.get(side, {}).get(metric)) for r in prior])
    return features, {"eligible": True, "history_n": len(history), "last_history_date": history[-1]["date"],
                      "position": history[-1].get("position"), "injury": injury_meta,
                      "injury_known_feature_count": sum(v is not None for v in injury.values()),
                      "injury_usable_reports": injury_meta.get("usable_reports", 0)}


def build_examples(dataset, injury_adapter=None):
    """Creates immutable feature/outcome examples; targets never enter builder."""
    players, teams, defense, dates = defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list)
    totals = recorded_team_totals(dataset["rows"], dataset["team_plays"])
    for r in dataset["rows"]:
        dates[r["date"]].append(r)
    totals_by_day = defaultdict(list)
    for r in totals:
        totals_by_day[r["date"]].append(r)
    league, examples = [], []
    for day in sorted(dates):
        for row in dates[day]:
            game = dataset["games"].get(row["event_id"], {})
            target = {k: row.get(k) for k in ("player_id", "name", "event_id", "date", "season", "week", "team", "opponent")}
            target["home"] = float(row["team"] == game.get("home_team"))
            for market in MARKETS:
                actual = num(row["stats"].get(market))
                if actual is None:
                    continue
                features, metadata = build_features(players[row["player_id"]], target, market, teams[row["team"]], defense[row["opponent"]], league, injury_adapter, dataset.get("advanced"))
                if features is not None:
                    examples.append({**target, "market": market, "features": features, "meta": metadata,
                                     "actual": actual, "actual_volume": num(row["stats"].get(SPECS[market]["role_stat"])),
                                     "actual_snaps": num(row.get("usage", {}).get("offense_snaps")),
                                     "corrected_outcome": bool(row.get("verified_overlay")),
                                     "baseline": features["mean5"], "weighted_baseline": features["base"]})
        # A day's entire slate becomes visible only after all its forecasts.
        for row in dates[day]:
            players[row["player_id"]].append(row)
        for total in totals_by_day[day]:
            teams[total["team"]].append(total)
            defense[total["opponent"]].append(total)
            league.append(total)
    return examples


def feature_vector(features, names):
    """Unknown is represented by an explicit missingness indicator, not healthy/zero."""
    values = [num(features.get(name)) for name in names]
    return [v if v is not None else 0.0 for v in values] + [float(v is None) for v in values]


def solve(matrix, vector):
    n = len(vector)
    a = [list(row) + [float(value)] for row, value in zip(matrix, vector)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[pivot][col]) < 1e-10:
            continue
        a[col], a[pivot] = a[pivot], a[col]
        scale = a[col][col]
        a[col] = [v / scale for v in a[col]]
        for row in range(n):
            if row == col:
                continue
            scale = a[row][col]
            if scale:
                a[row] = [v - scale * w for v, w in zip(a[row], a[col])]
    return [a[i][-1] if abs(a[i][i]) > 1e-10 else 0.0 for i in range(n)]


def solve_positive_definite(matrix, vector):
    """Cholesky for the ridge-positive covariance matrix."""
    n = len(vector)
    lower = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            residual = matrix[i][j] - sum(lower[i][k] * lower[j][k] for k in range(j))
            if i == j:
                if residual <= 0:
                    return solve(matrix, vector)
                lower[i][j] = math.sqrt(residual)
            else:
                lower[i][j] = residual / lower[j][j]
    intermediate = []
    for i in range(n):
        intermediate.append((vector[i] - sum(lower[i][j] * intermediate[j] for j in range(i))) / lower[i][i])
    result = [0.0] * n
    for i in range(n - 1, -1, -1):
        result[i] = (intermediate[i] - sum(lower[j][i] * result[j] for j in range(i + 1, n))) / lower[i][i]
    return result


class RidgeAccumulator:
    """Incremental sufficient statistics; fitting can never inspect later rows."""
    def __init__(self, names):
        self.names = tuple(names)
        size = len(names) * 2
        self.n = 0
        self.sx = [0.0] * size
        self.sxx = [[0.0] * size for _ in range(size)]
        self.sxy = [0.0] * size
        self.sy = 0.0
        self.last_date = None

    def add(self, features, outcome, date=None):
        if outcome is None:
            return
        x = feature_vector(features, self.names)
        self.n += 1
        self.sy += outcome
        for i, value in enumerate(x):
            self.sx[i] += value
            self.sxy[i] += value * outcome
            for j in range(i + 1):
                self.sxx[i][j] += value * x[j]
        if date and (self.last_date is None or date > self.last_date):
            self.last_date = date

    def fit(self, alpha, minimum=40):
        if self.n < minimum:
            return None
        size, n = len(self.sx), self.n
        means = [value / n for value in self.sx]
        variances = [max(self.sxx[i][i] / n - means[i] ** 2, 0) for i in range(size)]
        scales = [math.sqrt(v) or 1 for v in variances]
        active = [i for i, v in enumerate(variances) if v > 1e-10]
        covariance, target = [], []
        for i in active:
            covariance.append([(self.sxx[max(i, j)][min(i, j)] / n - means[i] * means[j]) / (scales[i] * scales[j]) + (alpha if i == j else 0) for j in active])
            target.append((self.sxy[i] / n - means[i] * self.sy / n) / scales[i])
        coefficients = [0.0] * size
        for i, coef in zip(active, solve_positive_definite(covariance, target)):
            coefficients[i] = coef
        return {"names": list(self.names), "means": means, "scales": scales, "coefficients": coefficients,
                "intercept": self.sy / n, "n": n, "alpha": alpha, "trained_through": self.last_date}


def predict(model, features):
    if not model:
        return 0.0
    x = feature_vector(features, model["names"])
    return model["intercept"] + sum(coef * (v - mu) / scale for coef, v, mu, scale in zip(model["coefficients"], x, model["means"], model["scales"]))


def candidate_names(injury_names=(), advanced=False):
    blocks = dict(BLOCKS)
    if injury_names:
        blocks["injuries"] = CORE + tuple(injury_names)
        blocks["full"] = CORE + WORKLOAD + DEFENSE + tuple(injury_names)
    if advanced:
        blocks["advanced"] = CORE + ADVANCED
        blocks["all_context"] = CORE + WORKLOAD + DEFENSE + tuple(injury_names) + ADVANCED
    return blocks


def evaluate_walk_forward(examples, alphas=ALPHAS):
    """Expanding train windows, refit before each NFL week, then score that week.

    New results within the week are withheld from model fitting until the next
    week; input rolling histories still use earlier days, matching pregame use.
    """
    injury_names = sorted({k for row in examples for k in row["features"] if k.startswith("inj_")})
    blocks = candidate_names(injury_names, advanced=any(any(k.startswith("advanced_") for k in r["features"]) for r in examples))
    pools = {(market, block): RidgeAccumulator(names) for market in MARKETS for block, names in blocks.items()}
    volume_pools = {market: RidgeAccumulator(CORE + WORKLOAD + DEFENSE) for market in MARKETS}
    snap_pools = {market: RidgeAccumulator(CORE + WORKLOAD + DEFENSE) for market in MARKETS}
    by_week = defaultdict(list)
    for row in examples:
        by_week[(row["season"], row["week"])].append(row)
    predictions = []
    for week in sorted(by_week):
        current = sorted(by_week[week], key=lambda r: r["date"])
        first_date = min(r["date"] for r in current)
        models = {(m, b, a): pool.fit(a) for (m, b), pool in pools.items() for a in alphas}
        volumes = {m: pool.fit(.3) for m, pool in volume_pools.items()}
        snaps = {m: pool.fit(.3) for m, pool in snap_pools.items()}
        for row in current:
            market, features = row["market"], row["features"]
            candidates = {"mean_last5": row["baseline"], "weighted": row["weighted_baseline"]}
            for block in blocks:
                for alpha in alphas:
                    model = models[(market, block, alpha)]
                    estimate = features["base"] + predict(model, features)
                    candidates[f"{block}@{alpha}"] = max(0, estimate)
                    if model and model["trained_through"] >= first_date:
                        raise AssertionError("Model training reached target week")
            volume = max(0, predict(volumes[market], features)) if volumes[market] else features.get("volume5")
            snap = max(0, min(100, predict(snaps[market], features))) if snaps[market] else features.get("projected_snaps")
            candidates["volume_efficiency"] = max(0, volume * features["efficiency10"]) if volume is not None and features.get("efficiency10") is not None else features["base"]
            predictions.append({**row, "predictions": candidates,
                                "projected_volume": volume, "projected_snaps": snap,
                                "training_through": max((m["trained_through"] for (mk, _, _), m in models.items() if mk == market and m), default=None)})
        for row in current:
            for block in blocks:
                pools[(row["market"], block)].add(row["features"], row["actual"] - row["features"]["base"], row["date"])
            volume_pools[row["market"]].add(row["features"], row["actual_volume"], row["date"])
            snap_pools[row["market"]].add(row["features"], row["actual_snaps"], row["date"])
    return predictions, pools, volume_pools, snap_pools


def score(rows, method):
    valid = [row for row in rows if method in row["predictions"]]
    errors = [row["predictions"][method] - row["actual"] for row in valid]
    return {"n": len(errors), "mae": mean([abs(e) for e in errors]),
            "rmse": math.sqrt(mean([e * e for e in errors])) if errors else None,
            "bias": mean(errors)}


def opportunity_score(rows, kind):
    actual_key, estimate_key, baseline_key = ("actual_volume", "projected_volume", "volume5") if kind == "volume" else ("actual_snaps", "projected_snaps", "snaps5")
    valid = [r for r in rows if r[actual_key] is not None and r[estimate_key] is not None and r["features"].get(baseline_key) is not None]
    def errors(key):
        return [abs((r["features"][baseline_key] if key == "baseline" else r[estimate_key]) - r[actual_key]) for r in valid]
    return {"n": len(valid), "baseline_mae": mean(errors("baseline")), "model_mae": mean(errors("model")),
            "note": "Conditional on a recorded appearance and available snap/opportunity outcome; not a probability of playing."}


def paired_week_bootstrap(rows, candidate, baseline="mean_last5", repetitions=2000, seed=271828):
    """Paired uncertainty clustered by NFL week; estimates do not imply profit."""
    grouped = defaultdict(lambda: [0.0, 0.0, 0])
    for row in rows:
        values = grouped[(row["season"], row["week"])]
        values[0] += abs(row["predictions"][baseline] - row["actual"])
        values[1] += abs(row["predictions"][candidate] - row["actual"])
        values[2] += 1
    blocks = list(grouped.values())
    result = {"method": "paired NFL-week block bootstrap", "clusters": len(blocks), "repetitions": repetitions, "seed": seed,
              "mae_improvement_95": None, "relative_mae_improvement_pct_95": None,
              "note": "Few week clusters and repeat-player dependence limit this uncertainty estimate. An interval crossing zero does not establish an improvement."}
    if len(blocks) < 3:
        return result
    rng = random.Random(seed)
    differences, percentages = [], []
    for _ in range(repetitions):
        samples = [rng.choice(blocks) for _ in blocks]
        base, chosen, n = (sum(row[i] for row in samples) for i in range(3))
        differences.append((base - chosen) / n)
        percentages.append(100 * (base - chosen) / base if base else 0.0)
    from nfl.model import quantile
    result["mae_improvement_95"] = [quantile(differences, .025), quantile(differences, .975)]
    result["relative_mae_improvement_pct_95"] = [quantile(percentages, .025), quantile(percentages, .975)]
    result["weekly_paired_errors"] = [{"season": key[0], "week": key[1], "n": values[2],
                                       "baseline_mae": values[0] / values[2], "candidate_mae": values[1] / values[2]}
                                      for key, values in sorted(grouped.items())]
    return result


def select_and_report(predictions, frozen=None):
    """Select on2025 weeks1-12 only;2026 is labeled observed retrospective data."""
    methods = sorted(set(m for r in predictions for m in r["predictions"]))
    blocks = sorted(set(m.split("@")[0] for m in methods if "@" in m))
    configs, reports = {}, {}
    for market in MARKETS:
        rows = [r for r in predictions if r["market"] == market]
        dev = [r for r in rows if r["season"] == 2025 and r["week"] <= 12]
        validation = [r for r in rows if r["season"] == 2025 and r["week"] >= 13]
        reference = [r for r in rows if r["season"] == 2026]
        development = {m: score(dev, m) for m in methods}
        if not dev:
            raise ValueError(f"No development examples for {market}")
        selected = frozen["markets"][market]["method"] if frozen else min(methods, key=lambda m: (development[m]["mae"], m))
        ablations = {}
        for block in blocks:
            candidates = [m for m in methods if m.startswith(block + "@")]
            method = frozen["markets"][market].get("ablation_methods", {}).get(block) if frozen else None
            method = method or min(candidates, key=lambda m: (development[m]["mae"], m))
            ablations[block] = {"method": method, "development": development[method], "validation": score(validation, method), "reference_2026": score(reference, method)}
        base, chosen = score(reference, "mean_last5"), score(reference, selected)
        configs[market] = {"method": selected, "ablation_methods": {b: v["method"] for b, v in ablations.items()}, "supported_positions": SPECS[market]["supported_positions"]}
        incremental = {}
        pairs = (("workload", "history"), ("defense", "history"), ("injuries", "history"),
                 ("workload_defense", "workload"), ("full", "workload_defense"), ("all_context", "full"))
        for added, control in pairs:
            if added not in ablations:
                continue
            method = ablations[added]["method"]
            same_strength = control + "@" + method.split("@")[1]
            if same_strength not in methods:
                continue
            subset = [r for r in reference if r["meta"].get("injury_usable_reports", 0) > 0] if added in ("injuries", "full") else reference
            before, after = score(subset, same_strength), score(subset, method)
            incremental[added + "_vs_" + control] = {
                "control_method": same_strength, "augmented_method": method,
                "same_regularization": True, "cohort": "strict injury-report available" if added in ("injuries", "full") else "all matched examples",
                "control": before, "augmented": after,
                "mae_improvement_pct": 100 * (before["mae"] - after["mae"]) / before["mae"] if before["mae"] else None,
                "uncertainty": paired_week_bootstrap(subset, method, baseline=same_strength)}
        reports[market] = {"selected_method": selected, "development": development, "validation": {"baseline": score(validation, "mean_last5"), "selected": score(validation, selected)},
                           "reference_2026": {"baseline": base, "weighted": score(reference, "weighted"), "selected": chosen,
                                               "mae_improvement_pct": 100 * (base["mae"] - chosen["mae"]) / base["mae"] if base["mae"] else None,
                                               "uncertainty": paired_week_bootstrap(reference, selected)},
                           "ablations": ablations, "incremental_ablations": incremental, "opportunities": opportunity_score(reference, "volume"), "snaps": opportunity_score(reference, "snaps"),
                           "verified_correction_outcomes": sum(r["corrected_outcome"] for r in reference),
                           "strict_injury_examples": sum(r["meta"].get("injury_usable_reports", 0) > 0 for r in reference)}
    return configs, reports


@lru_cache(maxsize=2)
def _cached_live_dataset(directory, overlay, signature):
    return load_dataset(directory, overlay_path=overlay)


def live_as_of(game, requested=None, now=None):
    """A live observation cannot know a report from later today or after kickoff."""
    now = now or datetime.now(timezone.utc)
    limits = [now]
    if requested:
        at = datetime.fromisoformat(str(requested).replace("Z", "+00:00"))
        if at.tzinfo is None:
            raise ValueError("Live observation cutoff requires a timezone")
        limits.append(at)
    if game and game.get("gameday") and game.get("gametime"):
        kickoff = datetime.fromisoformat(f"{game['gameday']}T{game['gametime']}").replace(tzinfo=ZoneInfo("America/New_York"))
        limits.append(kickoff)
    return min(limits).isoformat()


def forecast_for_game(dataset, artifact, player_id, market, target, injury_adapter=None):
    """In-memory shadow forecast for pregame collection; no network requests.

    Caller supplies a normalized scheduled target and must separately ensure the
    prediction is recorded before kickoff for any prospective performance claim.
    """
    result = {"available": False, "experimental": True, "live_enabled": False, "market": market,
              "mean": None, "projected_opportunities": None, "projected_snaps": None,
              "notes": ["Shadow research forecast, conditional on an appearance and continuing role.",
                        "Availability/participation probability and executable betting prices are not modeled."]}
    config = artifact.get("markets", {}).get(market)
    if not config:
        result["notes"].append("Unsupported market")
        return result
    target = {**target, "player_id": player_id, "event_id": target.get("event_id") or target.get("game_id")}
    target["team"], target["opponent"] = team_key(target.get("team")), team_key(target.get("opponent"))
    cutoff, trained = game_day(target.get("date")), game_day(artifact.get("trained_through"))
    if cutoff is None or trained is None or trained >= cutoff:
        result["notes"].append("Withheld: target date must be strictly after fitted data.")
        return result
    game = dataset["games"].get(target["event_id"])
    if game:
        if game_day(game["gameday"]) != cutoff or {target["team"], target["opponent"]} != {game["home_team"], game["away_team"]}:
            result["notes"].append("Schedule/team identity mismatch")
            return result
        target["home"] = float(target["team"] == game["home_team"])
    elif "home" not in target:
        target["home"] = float(target.get("home_away") == "home") if target.get("home_away") in ("home", "away") else None
    target["as_of"] = live_as_of(game, target.get("as_of") or target.get("observed_at"))
    observation = datetime.fromisoformat(target["as_of"])
    if trained >= game_day(observation):
        result["notes"].append("Withheld: fitted data reaches the observation date.")
        return result
    for key in ("fitted_at", "config_frozen_at"):
        value = artifact.get(key)
        if value:
            known_at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if known_at.tzinfo is None or known_at > observation:
                result["notes"].append(f"Withheld: {key} occurs after the requested observation.")
                return result
    if "_recorded_totals" not in dataset:
        dataset["_recorded_totals"] = recorded_team_totals(dataset["rows"], dataset["team_plays"])
    totals = dataset["_recorded_totals"]
    features, meta = build_features([r for r in dataset["rows"] if r["player_id"] == player_id], target, market,
                                    [r for r in totals if r["team"] == target["team"]],
                                    [r for r in totals if r["opponent"] == target["opponent"]],
                                    totals, injury_adapter, dataset.get("advanced"))
    if features is None:
        result["notes"].append(meta["reason"])
        return result
    availability = "unknown"
    if features.get("inj_injury_player_out") == 1:
        result.update(availability="reported_out", features=features, feature_metadata=meta,
                      feature_history_through=meta["last_history_date"])
        result["notes"].append("Withheld: a timestamp-eligible pregame report lists this player Out. A DNP is not imputed as a zero-stat bet result.")
        return result
    if features.get("inj_injury_player_doubtful") == 1:
        availability = "reported_doubtful"
    elif features.get("inj_injury_player_questionable") == 1:
        availability = "reported_questionable"
    elif meta.get("injury", {}).get("player_status_known"):
        availability = "no_out_designation_in_observed_report"
    volume = max(0, predict(config.get("opportunity_regression"), features)) if config.get("opportunity_regression") else features.get("volume5")
    snaps = max(0, min(100, predict(config.get("snap_regression"), features))) if config.get("snap_regression") else features.get("projected_snaps")
    method = config["method"]
    if method == "mean_last5":
        estimate = features["mean5"]
    elif method == "weighted":
        estimate = features["base"]
    elif method == "volume_efficiency":
        estimate = volume * features["efficiency10"] if volume is not None and features.get("efficiency10") is not None else features["base"]
    else:
        estimate = features["base"] + predict(config.get("regression"), features)
    result.update(available=True, availability=availability, mean=max(0, estimate), projected_opportunities=volume, projected_snaps=snaps,
                  opportunity_type=SPECS[market]["role_stat"], method=method, game_id=target["event_id"],
                  player_id=player_id, team=target["team"], opponent=target["opponent"],
                  model_version=artifact.get("model_version"), config_frozen_at=artifact.get("config_frozen_at"),
                  trained_through=artifact.get("trained_through"), feature_history_through=meta["last_history_date"],
                  fitted_at=artifact.get("fitted_at"), features=features, feature_metadata=meta,
                  baseline_mean5=features["mean5"], baseline_weighted=features["base"])
    return result


def forecast_v2(player_id, market, event_id, team=None, data_dir=None, model_path=None, overlay_path=None, injury_adapter=None):
    """Read-only research preview; not automatic promotion of the v2 candidate.

    player_id is GSIS. event_id may be nflverse or an unambiguous ESPN ID.
    The returned workload forecast is conditional on an appearance and continuing
    role, not a playing-time guarantee or a probability of being active.
    """
    data_dir = Path(data_dir or ROOT / "data" / "nfl-history")
    overlay_path = Path(overlay_path or ROOT / "data" / "nfl-reconciliation" / "overlay.json")
    model_path = Path(model_path or ROOT / "data" / "nfl-model-v2" / "model.json")
    response = {"available": False, "experimental": True, "live_enabled": False, "market": market,
                "mean": None, "projected_opportunities": None, "projected_snaps": None,
                "notes": ["Research preview; v2 has not been promoted over the frozen baseline.",
                          "Conditional on playing and a continuing role; not an active-status probability."]}
    if not model_path.exists():
        response["notes"].append("No fitted v2 artifact is available.")
        return response
    model = json.loads(model_path.read_text())
    config = model.get("markets", {}).get(market)
    if not config:
        response["notes"].append("This market is outside the evaluated v2 cohorts.")
        return response
    files = list(data_dir.glob("*.csv")) + list((data_dir.parent / "nfl-advanced").glob("*-team-games.json"))
    if overlay_path.exists():
        files.append(overlay_path)
    signature = tuple(sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in files))
    dataset = _cached_live_dataset(str(data_dir), str(overlay_path), signature)
    game = dataset["games"].get(str(event_id))
    if not game:
        matches = [g for g in dataset["games"].values() if str(g.get("espn")) == str(event_id)]
        game = matches[0] if len(matches) == 1 else None
    if not game:
        response["notes"].append("The game could not be uniquely matched to the historical schedule.")
        return response
    if game_day(game["gameday"]) <= game_day(model["trained_through"]):
        response["notes"].append("Withheld: the fitted artifact contains results on/after this historical kickoff date.")
        return response
    roster = dataset["player_ids"].get(player_id, {})
    team = team_key(team or roster.get("team"))
    if team not in (game["home_team"], game["away_team"]):
        response["notes"].append("Player team does not match this game; an exact current team is required.")
        return response
    opponent = game["away_team"] if team == game["home_team"] else game["home_team"]
    target = {"player_id": player_id, "event_id": game["game_id"], "date": game["gameday"], "team": team, "opponent": opponent, "home": float(team == game["home_team"]), "as_of": live_as_of(game)}
    if injury_adapter is None:
        try:
            from nfl.injury_history import InjuryHistory
            injury_adapter = InjuryHistory(history_dir=data_dir)
        except ImportError:
            pass
    response = forecast_for_game(dataset, model, player_id, market, target, injury_adapter)
    response.update(injury=response.get("feature_metadata", {}).get("injury", {}),
                    selected_features=config.get("regression", {}).get("names", []) if config.get("regression") else [], source_files=dataset["inputs"])
    response["notes"].append("No current-game snaps/opportunities or postgame weather are used. Prediction accuracy does not establish betting profitability.")
    return response
