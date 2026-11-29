#!/usr/bin/env python3
"""Compare NFL history, workload, opponent and timestamped injury features."""
from datetime import datetime, timezone
import argparse
import csv
import hashlib
import json
from pathlib import Path
import time

from nfl.model_v2 import (ROOT, VERSION, MARKETS, load_dataset, build_examples,
                          evaluate_walk_forward, select_and_report, fingerprint)


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + "\n")
    temporary.replace(path)


def run(data_dir, output_dir, overlay=None, injuries=True, as_of=None):
    start = time.monotonic()
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    adapter = None
    code_paths = [ROOT / "nfl" / "model_v2.py", ROOT / "nfl" / "model.py", Path(__file__).resolve()]
    if injuries:
        try:
            from nfl.injury_history import InjuryHistory
            adapter = InjuryHistory(path=ROOT / "data" / "nfl-injuries", history_dir=data_dir)
            code_paths.append(ROOT / "nfl" / "injury_history.py")
        except ImportError:
            pass
    dataset = load_dataset(data_dir, overlay_path=overlay, as_of=as_of)
    if adapter:
        injury_paths = list(adapter.path.glob("*-injuries.csv"))
        for folder in ("official", "official_snapshots", "snapshots"):
            injury_paths += [p for p in (adapter.path / folder).glob("*") if p.is_file() and p.suffix in (".json", ".csv")]
        dataset["inputs"].extend(fingerprint(p) for p in sorted(injury_paths))
    code_sources = {p: p.read_bytes() for p in code_paths}
    code_hashes = [{"path": str(p), "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)} for p, content in code_sources.items()]
    print(f"Loaded {len(dataset['rows']):,} rows; {dataset['overlay']['rows_added']:,} independently reconciled. Building prior-day features...", flush=True)
    examples = build_examples(dataset, injury_adapter=adapter)
    print(f"Built {len(examples):,} eligible player-market examples. Expanding-window fitting...", flush=True)
    predictions, pools, volume_pools, snap_pools = evaluate_walk_forward(examples)
    config_path = output / "config.json"
    frozen = json.loads(config_path.read_text()) if config_path.exists() else None
    if frozen and frozen.get("model_version") != VERSION:
        raise ValueError("Existing experiment has another model version; use a new output directory")
    configs, markets = select_and_report(predictions, frozen=frozen)
    stamp = datetime.now(timezone.utc).isoformat()
    if frozen is None:
        frozen = {"schema_version": 1, "model_version": VERSION, "frozen_at": stamp,
                  "selection_period": "2025 weeks 1-12; methods/regularization chosen by development MAE only",
                  "validation_period": "2025 weeks 13-18; expanding earlier-week fits, no current-week training",
                  "reference_period": "2026 already-observed retrospective benchmark; not an untouched holdout",
                  "markets": configs, "input_hashes": {i["path"]: i["sha256"] for i in dataset["inputs"]},
                  "code_hashes": code_hashes}
        atomic_json(config_path, frozen)
    prospective = output / "future-evaluation.json"
    if not prospective.exists():
        atomic_json(prospective, {"registered_at": stamp, "earliest_kickoff_exclusive": stamp,
                                 "rule": "Only predictions saved before kickoff may be prospectively scored. This registration alone is not a prediction archive.",
                                 "config_sha256": hashlib.sha256(json.dumps(frozen, sort_keys=True).encode()).hexdigest(),
                                 "promotion_rule": "No automatic promotion; compare frozen baseline and candidate on future predictions, retain coverage and uncertainty."})
    model_markets = {}
    for market, config in frozen["markets"].items():
        method = config["method"]
        if "@" in method:
            block, alpha = method.split("@")
            fitted = pools[(market, block)].fit(float(alpha))
        else:
            fitted = None
        model_markets[market] = {**config, "regression": fitted,
                                 "opportunity_regression": volume_pools[market].fit(.3),
                                 "snap_regression": snap_pools[market].fit(.3),
                                 "live_enabled": False,
                                 "notice": "Research candidate; prospective comparison and coverage review required before live promotion."}
    model = {"schema_version": 1, "model_version": VERSION, "fitted_at": stamp,
             "config_frozen_at": frozen["frozen_at"], "trained_through": max((r["date"] for r in predictions), default=None),
             "markets": model_markets, "prospective_evaluation": json.loads(prospective.read_text())}
    atomic_json(output / "model.json", model)
    report = {"schema_version": 1, "model_version": VERSION, "generated_at": stamp,
              "configuration_reused": config_path.exists() and frozen["frozen_at"] != stamp,
              "selection_period": frozen["selection_period"], "validation_period": frozen["validation_period"],
              "reference_period": {"label": frozen["reference_period"], "season": 2026,
                                   "last_date": max((r["date"] for r in predictions if r["season"] == 2026), default=None)},
              "input_files": dataset["inputs"], "code_files": code_hashes,
              "source_rows": len(dataset["rows"]), "feature_examples": len(examples), "verified_overlay": dataset["overlay"],
              "markets": markets, "elapsed_seconds": round(time.monotonic() - start, 2),
              "prospective_evaluation": model["prospective_evaluation"],
              "limitations": [
                  "Stat forecasts only: no archived executable prop lines, prices, trading costs, or betting ROI test.",
                  "2026 outcomes were examined in the previous experiment; this comparison is retrospective, not a new untouched test.",
                  "All rolling feature observations precede the target Eastern calendar day. Regression fits precede the target NFL week.",
                  "Injury features use only reports the strict source adapter timestamps before kickoff. Unknown reporting is not healthy.",
                  "Corrected historical stats and archived injury pages do not recreate every piece of knowledge available before kickoff.",
                  "Forecasts condition on a recorded, qualifying appearance. DNP/inactive probability and sportsbook availability are not modeled.",
                  "Only independently confirmed missing outcomes are restored; unresolved appearances remain excluded and can cause selection bias.",
                  "Opponent totals come from recorded player production. No individual receiver-to-defender assignment is inferred.",
                  "Target-game snaps, carries, targets, attempts, weather observations, score, and closing odds are never model inputs.",
                  "Prediction errors cluster by player and game; small aggregate improvements are not proof of significance or betting edge.",
              ]}
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    runs = output / "runs"
    runs.mkdir(exist_ok=True)
    for path, content in code_sources.items():
        destination = runs / (run_id + "-source") / path.relative_to(ROOT)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
    prediction_path = runs / f"{run_id}-predictions.csv"
    candidate_names = sorted({m for r in predictions for m in r["predictions"]})
    with prediction_path.open("w", newline="") as handle:
        fields = ["date", "season", "week", "event_id", "player_id", "name", "market", "actual", "corrected_outcome", "training_through", "last_feature_date", "actual_volume", "projected_volume", "actual_snaps", "projected_snaps", "injury_usable_reports"] + candidate_names
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in predictions:
            clean = {key: row.get(key) for key in fields if key not in candidate_names}
            clean["last_feature_date"] = row["meta"]["last_history_date"]
            clean["injury_usable_reports"] = row["meta"].get("injury", {}).get("usable_reports", 0)
            clean.update(row["predictions"])
            writer.writerow(clean)
    report["prediction_csv"] = fingerprint(prediction_path)
    atomic_json(runs / f"{run_id}-report.json", report)
    atomic_json(output / "report.json", report)
    write_summary(report, output)
    print(json.dumps({"report": str(output / "report.json"), "elapsed_seconds": report["elapsed_seconds"],
                      "markets": {k: {"selected": v["selected_method"], "reference_2026": v["reference_2026"], "snaps": v["snaps"], "injury_coverage": v["strict_injury_examples"]} for k, v in markets.items()}}, indent=2), flush=True)
    return report


def write_summary(report, output):
    def fmt(v):
        return f"{v:.3f}" if v is not None else "unavailable"
    lines = ["# NFL v2 workload, defense and injury experiments", "", f"Generated {report['generated_at']}.", "",
             "Methods are selected on 2025 weeks 1–12. The late-2025 validation uses earlier-week fits. 2026 is an already-observed retrospective reference, not a new untouched test. Every ablation uses the same eligible examples for its market.", "",
             f"Independently verified missing rows added: **{report['verified_overlay']['rows_added']}**. Missing outcomes are not automatically assigned zero.", "",
             "| Market | Selected on development | 2026 rows | Baseline MAE | Selected MAE | Error improvement | 95% week-bootstrap interval | Injury-report rows |", "|---|---|---:|---:|---:|---:|---|---:|"]
    for market, r in report["markets"].items():
        ref = r["reference_2026"]
        ci = ref["uncertainty"]["relative_mae_improvement_pct_95"]
        ci_text = f"{ci[0]:+.2f}% to {ci[1]:+.2f}%" if ci else "unavailable"
        change_text = f"{ref['mae_improvement_pct']:+.2f}%" if ref['mae_improvement_pct'] is not None else "unavailable"
        lines.append(f"| {market} | {r['selected_method']} | {ref['selected']['n']} | {fmt(ref['baseline']['mae'])} | {fmt(ref['selected']['mae'])} | {change_text} | {ci_text} | {r['strict_injury_examples']} |")
    lines += ["", "Positive improvement means lower error against the five-game average, not profitable betting.", "", "## Feature ablations", "",
              "Each block's regularization is selected on development only. Predictions use rolling past production and a model fitted before the current week. Workload features include prior snaps, snap share, opportunities, efficiency, and team play volume; defense features include prior allowed production/efficiency, rest and home status.", "",
              "| Market | Block | Chosen strength | Development MAE | Late-2025 MAE | Observed-2026 MAE |", "|---|---|---|---:|---:|---:|"]
    for market, r in report["markets"].items():
        for block, ab in r["ablations"].items():
            lines.append(f"| {market} | {block} | {ab['method']} | {fmt(ab['development']['mae'])} | {fmt(ab['validation']['mae'])} | {fmt(ab['reference_2026']['mae'])} |")
    lines += ["", "## Incremental feature checks", "", "Pairs below use the same regularization and identical outcomes. Injury additions are scored only where a strict pregame report exists. Positive changes mean lower error; the week-block interval remains uncertain with only twelve 2026 week clusters.", "",
              "| Market | Added block vs control | n | Relative MAE improvement | 95% paired week interval |", "|---|---|---:|---:|---|"]
    for market, r in report["markets"].items():
        for name, pair in r["incremental_ablations"].items():
            ci = pair["uncertainty"]["relative_mae_improvement_pct_95"]
            ci_text = f"{ci[0]:+.2f}% to {ci[1]:+.2f}%" if ci else "unavailable"
            value = pair["mae_improvement_pct"]
            change = f"{value:+.2f}%" if value is not None else "unavailable"
            lines.append(f"| {market} | {name} | {pair['augmented']['n']} | {change} | {ci_text} |")
    lines += ["", "## Workload projections", "", "NFL workload is measured in snaps and opportunities, not playing minutes. Actual current-game workload is an outcome used for evaluation only.", "",
              "| Market cohort | Opportunity sample | Old volume MAE | Projected volume MAE | Snap sample | Old snap MAE | Projected snap MAE |", "|---|---:|---:|---:|---:|---:|---:|"]
    for market, r in report["markets"].items():
        v, s = r["opportunities"], r["snaps"]
        lines.append(f"| {market} | {v['n']} | {fmt(v['baseline_mae'])} | {fmt(v['model_mae'])} | {s['n']} | {fmt(s['baseline_mae'])} | {fmt(s['model_mae'])} |")
    lines += ["", "## Boundaries", ""] + [f"- {v}" for v in report["limitations"]]
    lines += ["", "## Prospective evaluation", "", f"Registered after {report['prospective_evaluation']['registered_at']}. Only predictions saved before each future kickoff can qualify. No v2 live promotion is automatic.", "", "Re-run with `python3 run_nfl_backtest_v2.py`. Frozen feature/regularization choices are reused. Use a new experiment directory for genuinely new candidates, and do not call repeated tests on observed data independent validation.", ""]
    (output / "results.md").write_text("\n".join(lines))
    if output.resolve() == (ROOT / "data" / "nfl-model-v2").resolve():
        (ROOT / "docs" / "nfl-model-v2-results.md").write_text("\n".join(lines))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", default=str(ROOT / "data" / "nfl-history"))
    parser.add_argument("--output-dir", default=str(ROOT / "data" / "nfl-model-v2"))
    parser.add_argument("--overlay", default=str(ROOT / "data" / "nfl-reconciliation" / "overlay.json"))
    parser.add_argument("--without-injuries", action="store_true")
    parser.add_argument("--as-of")
    args = parser.parse_args()
    run(args.data_dir, args.output_dir, overlay=args.overlay, injuries=not args.without_injuries, as_of=args.as_of)
