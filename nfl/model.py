"""Experimental rolling NFL forecasts and chronological evaluation.

No sportsbook lines, injury knowledge, or same-game/future outcomes enter a prediction.
Corrected historical box scores are not point-in-time source archives.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import csv
import hashlib
import json
import math
from pathlib import Path
import statistics
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODEL = ROOT / "data" / "nfl-backtest" / "model.json"
MODEL_VERSION = "rolling-nfl-v1"
CANDIDATES = ("mean_last5", "mean_last10", "ewma_half3", "ewma_half5", "volume_efficiency")
SPECS = {
    "completions": {"supported_positions": ["QB"], "role_stat": "passing_attempts", "min_role_average": 15},
    "passing_yards": {"supported_positions": ["QB"], "role_stat": "passing_attempts", "min_role_average": 15},
    "rushing_yards": {"supported_positions": ["RB"], "role_stat": "rushing_attempts", "min_role_average": 5},
    "receptions": {"supported_positions": ["WR", "TE"], "role_stat": "targets", "min_role_average": 2},
    "receiving_yards": {"supported_positions": ["WR", "TE"], "role_stat": "targets", "min_role_average": 2},
}
STAT_FIELDS = {"completions": "completions", "attempts": "passing_attempts", "passing_yards": "passing_yards", "carries": "rushing_attempts", "rushing_yards": "rushing_yards", "receptions": "receptions", "targets": "targets", "receiving_yards": "receiving_yards"}
LIMITATIONS = [
    "Experimental statistical forecasts, not calibrated betting probabilities or demonstrated betting edge.",
    "No actual archived player-prop lines, offered prices, or execution timestamps: no ROI, profit, or closing-line-value claim is possible.",
    "These are corrected historical stats retrieved now, not an archive of information available before each past kickoff.",
    "Evaluation is conditional on recorded player-stat rows, not all appearances. Positive-snap games without a stat row are excluded; missing zero-production appearances can bias estimates upward, especially for WR/TE. No missing outcome is imputed as zero.",
    "Live receiving/reception forecasts are withheld pending reconciliation of missing appearances. The backtest for those markets is exploratory and does not validate complete-appearance forecasting.",
    "No injury, depth-chart, opponent, weather, coaching, or expected game-script adjustment is fitted. Role changes can invalidate a rolling estimate.",
    "Prediction errors within a game/player are correlated; small error differences are not evidence of statistical significance.",
    "The 2026 period is now observed. Re-running its evaluation is monitoring, not a fresh independent holdout; future model promotions require a new reserved period.",
]


def num(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(str(value).replace(",", ""))
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def game_day(value):
    """Date-only schedule fields are calendar dates, not UTC-midnight times."""
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    if not value:
        return None
    try:
        text = str(value)
        if len(text) == 10:
            return date.fromisoformat(text)
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(ZoneInfo("America/New_York")).date()
    except (TypeError, ValueError):
        return None


def load_config(market, path=None):
    try:
        artifact = json.loads(Path(path or DEFAULT_MODEL).read_text())
        selected = artifact["markets"].get(market)
        return {**selected, "trained_through": artifact["trained_through"], "model_version": artifact["model_version"]} if selected else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _eligible(history, market):
    if market not in SPECS:
        return False, "Market has not been evaluated."
    spec = SPECS[market]
    if len(history) < 5:
        return False, "At least five earlier games with this statistic are required."
    if str(history[-1].get("position", "")).upper() not in spec["supported_positions"]:
        return False, "The player's recorded position is outside this market's evaluated cohort."
    volumes = [num(row.get("stats", {}).get(spec["role_stat"])) for row in history[-5:]]
    if any(value is None for value in volumes):
        return False, "Prior workload is incomplete; the evaluated role filter cannot be checked."
    if statistics.fmean(volumes) < spec["min_role_average"]:
        return False, f"Prior five-game workload is below the evaluated threshold ({spec['min_role_average']} {spec['role_stat']} per game)."
    return True, None


def point_prediction(history, market, method):
    """Pure calculation over already eligible, strictly earlier observations."""
    if method not in CANDIDATES:
        raise ValueError("Unknown forecast method")
    values = [float(row["stats"][market]) for row in history]
    if method == "mean_last5":
        return statistics.fmean(values[-5:])
    if method == "mean_last10":
        return statistics.fmean(values[-10:])
    if method.startswith("ewma_half"):
        half_life = int(method.removeprefix("ewma_half"))
        recent = list(reversed(values[-10:]))
        weights = [2 ** (-index / half_life) for index in range(len(recent))]
        return sum(value * weight for value, weight in zip(recent, weights)) / sum(weights)
    role = SPECS[market]["role_stat"]
    past5 = [num(row["stats"].get(role)) for row in history[-5:]]
    pairs = [(num(row["stats"].get(role)), num(row["stats"].get(market))) for row in history[-10:]]
    pairs = [(volume, output) for volume, output in pairs if volume is not None and output is not None]
    denominator = sum(volume for volume, _ in pairs)
    if any(volume is None for volume in past5) or denominator <= 0:
        return statistics.fmean(values[-5:])
    return statistics.fmean(past5) * sum(output for _, output in pairs) / denominator


def _interval(prediction, market, residual_interval):
    if not residual_interval:
        return None
    lower, upper = prediction + residual_interval["lower"], prediction + residual_interval["upper"]
    if market in ("completions", "receptions"):
        lower = max(0, lower)
    return {"lower": lower, "upper": upper, "nominal_coverage": .8,
            "calibration_n": residual_interval["n"],
            "method": "2025 weeks 13-18 residual 10th/90th percentiles; empirical, not a coverage guarantee"}


def forecast(rows, market, before=None, config=None):
    """Live forecast using frozen development choices and strictly earlier days.

    The same Eastern calendar day as ``before`` is entirely excluded. Saved
    configurations are withheld for dates on/before their calibration cutoff.
    """
    cutoff = game_day(before) if before else datetime.now(ZoneInfo("America/New_York")).date()
    if cutoff is None:
        raise ValueError("Invalid forecast cutoff")
    if config and "markets" in config:
        selected = config.get("markets", {}).get(market)
        config = {**selected, "trained_through": config.get("trained_through")} if selected else None
    config = config or load_config(market)
    result = {"mean": None, "interval": None, "n": 0, "method": config.get("method") if config else None,
              "experimental": True, "eligible": False, "supported_positions": SPECS.get(market, {}).get("supported_positions", []),
              "warnings": [], "as_of": cutoff.isoformat(), "model_version": MODEL_VERSION}
    if market not in SPECS:
        result["warnings"].append("This market has not been evaluated by the experimental model.")
        return result
    seen, history = set(), []
    for row in rows:
        day = game_day(row.get("date"))
        if day is None or day >= cutoff or day < cutoff - timedelta(days=550):
            continue
        if row.get("season_type") not in (None, 2, "2", "REG", "regular"):
            continue
        if row.get("completed") is False or row.get("played") is False or row.get("did_not_play") is True:
            continue
        value = num(row.get("stats", {}).get(market))
        if value is None:
            continue
        ident = row.get("event_id") or row.get("game_id")
        if ident and str(ident) in seen:
            continue
        if ident:
            seen.add(str(ident))
        history.append({**row, "_day": day, "stats": {**row.get("stats", {}), market: value}})
    history.sort(key=lambda row: row["_day"])
    result["n"] = min(len(history), 10)
    eligible, reason = _eligible(history, market)
    if not eligible:
        result["warnings"].append(reason)
        return result
    if not config:
        result["warnings"].append("No frozen model artifact is available. Run the historical evaluation first.")
        return result
    if config.get("live_enabled", market not in ("receptions", "receiving_yards")) is False:
        result["warnings"].append("Forecast withheld: receiver/TE stat records omit some positive-snap appearances. Missing outcomes must be reconciled before live use.")
        return result
    trained = game_day(config.get("trained_through"))
    if trained and cutoff <= trained:
        result["warnings"].append("Forecast withheld: this kickoff predates the frozen model's development/calibration cutoff.")
        return result
    prediction = point_prediction(history, market, config["method"])
    result.update(mean=prediction, interval=_interval(prediction, market, config.get("residual_interval")), eligible=True,
                  n=min(len(history), 5 if config["method"] == "mean_last5" else 10), trained_through=config.get("trained_through"))
    result["warnings"] = [
        "Experimental rolling estimate; not a sportsbook win probability or proof of edge.",
        "Assumes a continuing role. Injuries, lineup changes, opponent, and game script are not modeled.",
        "Only earlier calendar days are used. Historical stat corrections were not archived at the original kickoff.",
        "Evaluated only on recorded stat rows; missing appearances can bias the estimate. This is not a complete-appearance validation.",
    ]
    return result


def _read_csv(path):
    with Path(path).open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def load_history(directory, seasons=(2024, 2025, 2026), as_of=None):
    directory = Path(directory)
    cutoff = game_day(as_of) if as_of else datetime.now(ZoneInfo("America/New_York")).date()
    files, rows, skipped = [], [], defaultdict(int)
    seen = set()
    for season in seasons:
        tables = {}
        for dataset in ("player_stats", "schedules"):
            path = directory / f"{season}-{dataset}.csv"
            content = path.read_bytes()
            metadata_path = path.with_suffix(".json")
            metadata = json.loads(metadata_path.read_text()) if metadata_path.exists() else {}
            files.append({"path": str(path.resolve()), "season": season, "dataset": dataset,
                          "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content),
                          "source_url": metadata.get("url"), "fetched_at": metadata.get("fetched_at")})
            tables[dataset] = _read_csv(path)
        schedules = {row["game_id"]: row for row in tables["schedules"] if row.get("season") == str(season) and row.get("game_type") == "REG"}
        for source in tables["player_stats"]:
            if source.get("season") != str(season) or source.get("season_type") != "REG":
                continue
            player, game_id = source.get("player_id"), source.get("game_id")
            if not player or not game_id:
                skipped["missing_identity"] += 1
                continue
            if (player, game_id) in seen:
                skipped["duplicate_player_game"] += 1
                continue
            game = schedules.get(game_id)
            day = game_day(game.get("gameday")) if game else None
            if not game or not day or day > cutoff or num(game.get("home_score")) is None or num(game.get("away_score")) is None:
                skipped["missing_or_unfinished_schedule"] += 1
                continue
            seen.add((player, game_id))
            rows.append({"player_id": player, "name": source.get("player_display_name"), "position": source.get("position"),
                         "team": source.get("team"), "opponent": source.get("opponent_team"),
                         "event_id": game_id, "date": day.isoformat(), "season": season, "week": int(source["week"]),
                         "stats": {normalized: num(source.get(raw)) for raw, normalized in STAT_FIELDS.items()}})
    rows.sort(key=lambda row: (row["date"], row["event_id"], row["player_id"]))
    return rows, files, dict(skipped)


def walk_forward(rows):
    """All predictions for a day are produced before adding that day's results."""
    by_day = defaultdict(list)
    for row in rows:
        day = game_day(row.get("date"))
        if day:
            by_day[day].append(row)
    histories, predictions = defaultdict(list), []
    for day in sorted(by_day):
        for row in by_day[day]:
            if row["season"] not in (2025, 2026):
                continue
            past = [r for r in histories[row["player_id"]] if game_day(r["date"]) >= day - timedelta(days=550)]
            for market in SPECS:
                history = [r for r in past if num(r.get("stats", {}).get(market)) is not None]
                eligible, _ = _eligible(history, market)
                actual = num(row.get("stats", {}).get(market))
                if not eligible or actual is None:
                    continue
                predictions.append({
                    "player_id": row["player_id"], "name": row.get("name"), "event_id": row["event_id"],
                    "date": day.isoformat(), "season": row["season"], "week": row["week"], "market": market,
                    "position_from_prior_game": history[-1].get("position"), "actual": actual,
                    "n_history": len(history), "last_history_date": history[-1]["date"],
                    "predictions": {method: point_prediction(history, market, method) for method in CANDIDATES},
                })
        for row in by_day[day]:
            histories[row["player_id"]].append(row)
    return predictions


def metrics(rows, method, residual_interval=None):
    if not rows:
        return {"n": 0, "mae": None, "rmse": None, "bias": None, "interval_coverage": None}
    errors = [row["predictions"][method] - row["actual"] for row in rows]
    result = {"n": len(rows), "mae": statistics.fmean(abs(error) for error in errors),
              "rmse": math.sqrt(statistics.fmean(error * error for error in errors)), "bias": statistics.fmean(errors),
              "interval_coverage": None}
    if residual_interval:
        intervals = [_interval(row["predictions"][method], row["market"], residual_interval) for row in rows]
        result["interval_coverage"] = sum(interval["lower"] <= row["actual"] <= interval["upper"] for interval, row in zip(intervals, rows)) / len(rows)
        result["mean_interval_width"] = statistics.fmean(interval["upper"] - interval["lower"] for interval in intervals)
    return result


def quantile(values, probability):
    ordered = sorted(values)
    if not ordered:
        return None
    index = (len(ordered) - 1) * probability
    low, high = math.floor(index), math.ceil(index)
    return ordered[low] + (ordered[high] - ordered[low]) * (index - low)


def evaluate(predictions, frozen=None):
    """Choose on 2025 weeks1-12, calibrate weeks13-18, score 2026 unchanged."""
    selected, report = {}, {}
    development_dates = [row["date"] for row in predictions if row["season"] == 2025]
    if not development_dates:
        raise ValueError("2025 development data is required")
    trained_through = max(development_dates)
    for market, spec in SPECS.items():
        rows = [row for row in predictions if row["market"] == market]
        development = [row for row in rows if row["season"] == 2025 and row["week"] <= 12]
        calibration = [row for row in rows if row["season"] == 2025 and row["week"] >= 13]
        holdout = [row for row in rows if row["season"] == 2026]
        scores = {method: metrics(development, method) for method in CANDIDATES}
        if not development:
            raise ValueError(f"No development predictions for {market}")
        if frozen:
            config = frozen["markets"][market]
            method = config["method"]
        else:
            method = min(CANDIDATES, key=lambda candidate: (scores[candidate]["mae"], CANDIDATES.index(candidate)))
            residuals = [row["actual"] - row["predictions"][method] for row in calibration]
            residual_interval = {"lower": quantile(residuals, .1), "upper": quantile(residuals, .9), "n": len(residuals)} if len(residuals) >= 50 else None
            config = {"method": method, "min_games": 5, **spec, "residual_interval": residual_interval,
                      "live_enabled": market not in ("receptions", "receiving_yards"), "evaluation_population": "recorded_stat_rows_only"}
        selected[market] = config
        baseline, chosen = metrics(holdout, "mean_last5"), metrics(holdout, method, config.get("residual_interval"))
        change = 100 * (baseline["mae"] - chosen["mae"]) / baseline["mae"] if baseline["mae"] else None
        report[market] = {"selected_method": method, "supported_positions": spec["supported_positions"],
                          "live_enabled": config.get("live_enabled", False), "evaluation_population": "recorded_stat_rows_only",
                          "development": scores, "calibration": metrics(calibration, method, config.get("residual_interval")),
                          "holdout": {"baseline": baseline, "selected": chosen, "mae_improvement_pct": change}}
    return {"markets": selected, "trained_through": frozen["trained_through"] if frozen else trained_through}, report
