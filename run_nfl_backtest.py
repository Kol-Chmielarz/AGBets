#!/usr/bin/env python3
"""Evaluate NFL rolling forecasts. Re-runs preserve the frozen model choices."""
from datetime import datetime, timezone
import argparse
import csv
import hashlib
import json
from pathlib import Path

from nfl.model import CANDIDATES, LIMITATIONS, MODEL_VERSION, ROOT, evaluate, load_history, walk_forward
from nfl.model_audit import participation_audit


def atomic_json(path, value):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def run(data_dir, output_dir, as_of=None):
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    model_path = output / "model.json"
    frozen = json.loads(model_path.read_text()) if model_path.exists() else None
    if frozen and frozen.get("model_version") != MODEL_VERSION:
        raise ValueError("Frozen model version differs. Preserve this experiment and choose a new output directory.")
    rows, input_files, skipped = load_history(data_dir, as_of=as_of)
    print(f"Loaded {len(rows):,} completed player-game records. Creating strictly prior-day predictions...", flush=True)
    predictions = walk_forward(rows)
    chosen, markets = evaluate(predictions, frozen=frozen)
    appearance_audit = participation_audit(data_dir, as_of=as_of)
    stamp = datetime.now(timezone.utc).isoformat()
    selection = "2025 regular-season weeks 1-12; lowest development MAE among five predeclared candidates"
    calibration = "2025 regular-season weeks 13-18; signed residual 10th/90th percentiles after model choice"
    if frozen is None:
        frozen = {"schema_version": 1, "model_version": MODEL_VERSION, "frozen_at": stamp,
                  "selection_period": selection, "calibration_period": calibration,
                  "warmup_period": "2024 regular season", "trained_through": chosen["trained_through"],
                  "input_hashes": {f["path"]: f["sha256"] for f in input_files if f["season"] in (2024, 2025)},
                  "markets": chosen["markets"], "candidate_methods": list(CANDIDATES)}
        atomic_json(model_path, frozen)
    fingerprint = hashlib.sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest()
    old_hashes = frozen.get("input_hashes", {})
    changed = [f["path"] for f in input_files if f["season"] in (2024, 2025) and old_hashes.get(f["path"]) != f["sha256"]]
    holdout_rows = [row for row in predictions if row["season"] == 2026]
    report = {"schema_version": 1, "model_version": MODEL_VERSION, "generated_at": stamp,
              "frozen_model_sha256": fingerprint, "frozen_at": frozen["frozen_at"],
              "selection_period": selection, "calibration_period": calibration,
              "holdout_period": {"season": 2026, "first_date": min((r["date"] for r in holdout_rows), default=None),
                                 "last_date": max((r["date"] for r in holdout_rows), default=None),
                                 "status": "Observed evaluation; subsequent runs monitor the same reserved period, not a new independent test."},
              "input_files": input_files, "source_rows": len(rows), "skipped_rows": skipped,
              "code_sha256": {str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
                              for path in (ROOT / "nfl" / "model.py", ROOT / "nfl" / "model_audit.py", ROOT / "run_nfl_backtest.py")},
              "participation_audit": appearance_audit,
              "cohort_rule": "Prior position and five earlier recorded games; prior-five attempts>=15 QB, carries>=5 RB, targets>=2 WR/TE. Never filter by target game's opportunities or nonzero outcome.",
              "same_day_rule": "Exclude every game on the target Eastern calendar date. No target-day result is added before predictions for that date.",
              "markets": markets, "limitations": LIMITATIONS,
              "development_inputs_changed_since_freeze": changed,
              "reproducibility": {"command": "python3 run_nfl_backtest.py", "model_path": str(model_path.resolve()), "config_reused": model_path.exists() and frozen["frozen_at"] != stamp}}
    if changed:
        report["limitations"] = LIMITATIONS + ["Development source files changed after the model was frozen. Choices and intervals were preserved; current development metrics may differ from the original run. Original hashes remain in model.json."]
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + fingerprint[:8]
    runs = output / "runs"
    runs.mkdir(exist_ok=True)
    prediction_path = runs / f"{run_id}-predictions.csv"
    with prediction_path.open("w", newline="") as stream:
        fields = ["split", "date", "season", "week", "event_id", "player_id", "name", "market", "position_from_prior_game", "actual", "selected_method", "selected_prediction", "baseline_prediction", "interval_lower", "interval_upper", "n_history", "last_history_date"]
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        from nfl.model import _interval
        for row in predictions:
            config = frozen["markets"][row["market"]]
            method = config["method"]
            prediction = row["predictions"][method]
            interval = _interval(prediction, row["market"], config.get("residual_interval")) if row["season"] == 2026 else None
            split = "holdout" if row["season"] == 2026 else "selection" if row["week"] <= 12 else "calibration"
            output_row = {key: row.get(key) for key in fields}
            output_row.update(split=split, selected_method=method, selected_prediction=prediction,
                              baseline_prediction=row["predictions"]["mean_last5"],
                              interval_lower=interval["lower"] if interval else None, interval_upper=interval["upper"] if interval else None)
            writer.writerow(output_row)
    report["prediction_csv"] = str(prediction_path.resolve())
    report["prediction_csv_sha256"] = hashlib.sha256(prediction_path.read_bytes()).hexdigest()
    atomic_json(runs / f"{run_id}-report.json", report)
    atomic_json(output / "report.json", report)
    missing_counts = appearance_audit["seasons"].get("2026", {}).get("eligible_missing_by_market", {})
    summary = ["# NFL experimental model results", "", f"Generated {stamp}. Frozen model: `{fingerprint}`.", "",
               "2024 warms up player histories. Methods are chosen on 2025 weeks 1–12; interval residuals come from weeks 13–18. The frozen choices are evaluated on 2026. All features use earlier calendar days only.", "",
               "These metrics are conditional on recorded player-stat rows. The participation audit found eligible positive-snap appearances without a stat row, shown below; their unknown outcomes are excluded, never filled with zero. Receiving/reception live forecasts are withheld because this coverage gap can bias estimates upward.", "",
               "| Market | Frozen method | 2026 n | Omitted eligible appearances (at least) | Baseline MAE | Selected MAE | MAE change | RMSE | 80% interval coverage |", "|---|---|---:|---:|---:|---:|---:|---:|---:|"]
    for market, item in markets.items():
        base, selected = item["holdout"]["baseline"], item["holdout"]["selected"]
        change, coverage = item["holdout"]["mae_improvement_pct"], selected["interval_coverage"]
        if selected["n"]:
            coverage_text = f"{coverage:.1%}" if coverage is not None else "unavailable"
            summary.append(f"| {market} | {item['selected_method']} | {selected['n']} | {missing_counts.get(market, 'unknown')} | {base['mae']:.2f} | {selected['mae']:.2f} | {change:+.2f}% | {selected['rmse']:.2f} | {coverage_text} |")
    summary += ["", "Positive MAE change means lower prediction error than the last-five mean. Negative means worse. These differences do not establish significance or profitable bets.", "", "## Limits", ""] + [f"- {note}" for note in report["limitations"]]
    summary += ["", "## Re-run", "", "Run `python3 run_nfl_backtest.py`. The existing `model.json` is reused, so reruns do not tune methods or intervals on 2026. Each run saves a separate report and prediction CSV in `data/nfl-backtest/runs/`; `report.json` points to the latest. Updated historical source files and their hashes are recorded. For future development, define new candidates using the development partition and reserve a new untouched evaluation period before promotion.", "", f"Latest predictions: `{prediction_path.resolve()}`", ""]
    (ROOT / "docs" / "nfl-model-results.md").write_text("\n".join(summary))
    print(json.dumps({"report": str((output / "report.json").resolve()), "frozen_model": str(model_path.resolve()),
                      "predictions": len(predictions), "holdout": {market: {"selected": result["holdout"]["selected"],
                      "mae_improvement_pct": result["holdout"]["mae_improvement_pct"], "omitted_eligible_appearances_at_least": missing_counts.get(market)}
                      for market, result in markets.items()}}, indent=2), flush=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=str(ROOT / "data" / "nfl-history"))
    parser.add_argument("--output-dir", default=str(ROOT / "data" / "nfl-backtest"))
    parser.add_argument("--as-of", help="Only completed games on/before this Eastern calendar date")
    args = parser.parse_args()
    run(args.data_dir, args.output_dir, as_of=args.as_of)
