"""Collect immutable pregame NFL forecasts and grade explicit completed outcomes.

Run python3 -m nfl.review --refresh for the hourly workflow. Uses only free
sources and an already-fitted model; never selects new parameters or places bets.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from nfl.advanced import atomic
from nfl.injury_history import InjuryHistory, kickoff
from nfl.live_context import valid_confirmation
from nfl.model import SPECS, num, game_day
from nfl.model_v2 import load_dataset, forecast_for_game, team_key
from nfl.paper import PaperJournal, canonical, hash_body, timestamp
from nfl.providers import NFLProvider, normalize_event
from nfl.storage import Cache

ROOT = Path(__file__).resolve().parent.parent


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


@contextmanager
def review_lock(data):
    path = Path(data) / "nfl-review.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("An NFL review is already running") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class Archive:
    def __init__(self, path):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)

    def put(self, raw, expected=None):
        digest = hashlib.sha256(raw).hexdigest()
        if expected and digest != expected:
            raise ValueError("Input changed while the forecast snapshot was being captured; retry")
        path = self.path / digest
        if not path.exists():
            atomic(path, raw)
        elif hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("Archived evidence failed its content hash")
        return {"sha256": digest, "path": str(path.resolve())}

    def json(self, value):
        return self.put(canonical(value).encode())


def input_snapshot(dataset, injury, archive, context=None):
    files = {str(Path(r["path"]).resolve()): r["sha256"] for r in dataset["inputs"]}
    if injury is not None:
        # Capture exactly the persisted sources read by InjuryHistory._refresh.
        for pattern in ("*-injuries.csv", "official/*.json", "official_snapshots/*.json", "snapshots/*.json", "snapshots/*.csv"):
            for path in injury.path.glob(pattern):
                files[str(path.resolve())] = hashlib.sha256(path.read_bytes()).hexdigest()
    for entry in (context or {}).values():
        if entry.get("path") and entry.get("sha256"):
            files[str(Path(entry["path"]).resolve())] = entry["sha256"]
    entries = []
    for name, digest in sorted(files.items()):
        path = Path(name)
        saved = archive.put(path.read_bytes(), expected=digest)
        metadata = read_json(path.with_suffix(".json")) if path.suffix == ".csv" else {}
        entries.append({"original_path": name, **saved, "source_fetched_at": metadata.get("fetched_at"), "url": metadata.get("url")})
    return archive.json({"schema_version": 1, "files": entries})


def upcoming_games(games, now, days=7):
    if not 1 <= days <= 14:
        raise ValueError("Forecast horizon must be one to fourteen days")
    return sorted((g for g in games.values() if g.get("game_type") == "REG"
                   and kickoff(g) and now < kickoff(g) <= now + timedelta(days=days)
                   and num(g.get("home_score")) is None and num(g.get("away_score")) is None),
                  key=lambda g: (kickoff(g), g["game_id"]))


def collect(dataset, artifact, model_raw, injury, journal, archive, baseline, manifest, days=7, confirmations=None):
    now = journal.now()
    model = archive.put(model_raw)
    code = archive.json({p.name: archive.put(p.read_bytes()) for p in
                         (Path(__file__), ROOT / "nfl" / "model.py", ROOT / "nfl" / "model_v2.py", ROOT / "nfl" / "injury_history.py", ROOT / "nfl" / "paper.py", ROOT / "nfl" / "live_context.py")})
    # Model identity includes implementation and fitted parameters, not just a display name.
    candidate = archive.json({"artifact": model, "implementation": code})
    baseline_ref = archive.json(baseline)
    batch = now.replace(minute=0, second=0, microsecond=0).isoformat() + ":" + manifest["sha256"][:16]
    existing = {(r["game_id"], r["player_id"], r["market"], r["model_hash"], r["batch_id"])
                for r in journal.forecasts(limit=100000)}
    counts, skipped = Counter(), Counter()
    samples = []
    for game in upcoming_games(dataset["games"], now, days):
        if confirmations is not None and not valid_confirmation(game, confirmations.get(game["game_id"]), now):
            skipped["game_without_fresh_matching_pregame_confirmation"] += 1
            continue
        for player_id, player in sorted(dataset["player_ids"].items()):
            team = team_key(player.get("team"))
            if str(player.get("season")) != str(game["season"]) or team not in (game["home_team"], game["away_team"]):
                continue
            # Annual roster status is evidence about availability, never a zero outcome.
            if player.get("status") not in (None, "", "ACT"):
                skipped["roster_not_active"] += 1
                continue
            position = "RB" if player.get("position") == "HB" else player.get("position")
            for market, spec in SPECS.items():
                if position not in spec["supported_positions"]:
                    continue
                pair_keys = [(game["game_id"], player_id, market, ref["sha256"], batch) for ref in (baseline_ref, candidate)]
                if all(key in existing for key in pair_keys):
                    counts["already_recorded_pairs"] += 1
                    continue
                target = {"event_id": game["game_id"], "date": game["gameday"], "team": team,
                          "opponent": game["away_team"] if team == game["home_team"] else game["home_team"], "as_of": now.isoformat()}
                preview = forecast_for_game(dataset, artifact, player_id, market, target, injury_adapter=injury)
                if not preview.get("available"):
                    skipped[preview.get("availability") or (preview.get("notes") or ["unavailable"])[-1]] += 1
                    continue
                features = archive.json({"target": target, "features": preview["features"], "metadata": preview["feature_metadata"],
                                         "availability": preview.get("availability"), "player_name": player.get("full_name")})
                source_times = {"input_snapshot_captured": now.isoformat()}
                if confirmations is not None:
                    source_times["pregame_status_verified"] = confirmations[game["game_id"]]["observed_at"]
                for i, source in enumerate(preview.get("feature_metadata", {}).get("injury", {}).get("sources", [])):
                    source_times[f"injury_report_{i}"] = source.get("reported_at")
                common = {"game_id": game["game_id"], "player_id": player_id, "market": market, "kickoff": kickoff(game).isoformat(),
                          "trained_through": artifact["trained_through"], "data_hashes": {"input_manifest": manifest["sha256"]},
                          "source_as_of": source_times, "batch_id": batch,
                          "source_artifacts": [manifest["path"], model["path"], candidate["path"], features["path"]]}
                for ref, name, prediction, frozen, feat in (
                    (baseline_ref, "Five-game mean", preview["baseline_mean5"], baseline["frozen_at"], {"mean5": preview["baseline_mean5"]}),
                    (candidate, artifact.get("model_version", "NFL candidate"), preview["mean"], artifact["fitted_at"], preview["features"])):
                    key = (game["game_id"], player_id, market, ref["sha256"], batch)
                    if key in existing:
                        continue
                    payload = {**common, "model_hash": ref["sha256"], "model_name": name, "prediction": prediction,
                               "model_frozen_at": frozen, "features_hash": hash_body(feat),
                               "source_artifacts": common["source_artifacts"] + [ref["path"]]}
                    saved = journal.record_forecast(payload)
                    counts["inserted_forecasts"] += saved["inserted"]
                    existing.add(key)
                counts["new_pairs"] += 1
                if len(samples) < 12:
                    samples.append({"game_id": game["game_id"], "player": player.get("full_name"), "market": market,
                                    "baseline": preview["baseline_mean5"], "candidate": preview["mean"], "availability": preview.get("availability")})
    return {**counts, "skipped": dict(skipped), "samples": samples, "batch_id": batch,
            "baseline_hash": baseline_ref["sha256"], "candidate_hash": candidate["sha256"]}


def completed_confirmation(game, cache, archive):
    """Require explicit final status, exact event/date/teams and matching scores."""
    with cache.db() as db:
        rows = db.execute("SELECT * FROM cache WHERE url LIKE '%/summary?%' ORDER BY fetched DESC").fetchall()
    for item in rows:
        query = parse_qs(urlsplit(item["url"]).query)
        if query.get("event") != [str(game.get("espn"))]:
            continue
        raw = json.loads(item["body"])
        event = normalize_event(raw.get("header") or {})
        if event.get("completed") is not True or event["id"] != str(game.get("espn")):
            continue
        if game_day(event.get("date")) != game_day(game["gameday"]):
            continue
        if any(team_key((event.get(side) or {}).get("abbreviation")) != game[f"{side}_team"] or
               num((event.get(side) or {}).get("score")) != num(game.get(f"{side}_score")) for side in ("home", "away")):
            continue
        if timestamp(item["fetched_at"]) < kickoff(game):
            continue
        return {**archive.put(item["body"].encode()), "url": item["url"], "fetched_at": item["fetched_at"]}
    return None


def grade(dataset, journal, cache, archive, refresh=False):
    with journal.db() as db:
        wanted = {r[0] for r in db.execute("SELECT DISTINCT game_id FROM forecasts")}
    confirmations, rows = {}, []
    provider = NFLProvider(cache)
    for game_id in wanted:
        game = dataset["games"].get(game_id)
        if not game or not kickoff(game) or kickoff(game) >= journal.now():
            continue
        if num(game.get("home_score")) is None or num(game.get("away_score")) is None:
            continue
        evidence = completed_confirmation(game, cache, archive)
        if not evidence and refresh and game.get("espn"):
            provider.game(str(game["espn"]))
            evidence = completed_confirmation(game, cache, archive)
        if evidence:
            confirmations[game_id] = evidence
    sources = {Path(v["path"]).name: v for v in dataset["inputs"]}
    stat_archives = {}
    for row in dataset["rows"]:
        if row["event_id"] not in confirmations:
            continue
        source = sources.get(f"{row['season']}-player_stats.csv")
        if row.get("verified_overlay"):
            source = next((v for v in dataset["inputs"] if Path(v["path"]).name == "overlay.json"), None)
        if not source:
            continue
        if source["path"] not in stat_archives:
            stat_archives[source["path"]] = archive.put(Path(source["path"]).read_bytes(), expected=source["sha256"])
        archived = stat_archives[source["path"]]
        proof = archive.json({"row": row, "stat_source": archived, "completed_confirmation": confirmations[row["event_id"]]})
        rows.append({**row, "completed": True, "outcome_source": {**proof, "fetched_at": confirmations[row["event_id"]]["fetched_at"]}})
    return journal.grade_rows(rows, {})


def run(data=None, refresh=False, days=7):
    data = Path(data or ROOT / "data")
    with review_lock(data):
        refresh_result = None
        if refresh:
            from nfl.refresh import refresh_sources
            refresh_result = refresh_sources(data)
        dataset = load_dataset(data / "nfl-history", data / "nfl-reconciliation" / "overlay.json")
        model_path = data / "nfl-model-v2" / "model.json"
        model_raw = model_path.read_bytes()
        artifact = json.loads(model_raw)
        injury = InjuryHistory(data / "nfl-injuries", data / "nfl-history")
        journal, archive = PaperJournal(data / "nfl-paper.sqlite3"), Archive(data / "nfl-paper-artifacts")
        baseline_path = data / "nfl-review" / "baseline.json"
        baseline = read_json(baseline_path)
        if not baseline:
            baseline = {"version": "five-game-mean-1", "frozen_at": datetime.now(timezone.utc).isoformat(),
                        "definition": "Arithmetic mean of the last five explicit stat observations before observation day. Same eligible cohort and input snapshot as the candidate; missing outcomes excluded."}
            baseline_path.parent.mkdir(parents=True, exist_ok=True)
            atomic(baseline_path, json.dumps(baseline, indent=2).encode())
        confirmations = read_json(data / "nfl-live-context" / "index.json").get("entries", {})
        manifest = input_snapshot(dataset, injury, archive, confirmations)
        collected = collect(dataset, artifact, model_raw, injury, journal, archive, baseline, manifest, days, confirmations)
        graded = grade(dataset, journal, Cache(data / "nfl.sqlite3"), archive, refresh)
        report = {"generated_at": datetime.now(timezone.utc).isoformat(), "collection": collected, "grading": graded,
                  "status": journal.status(), "comparison": journal.compare_models(collected["baseline_hash"], collected["candidate_hash"]),
                  "refresh": {"errors": refresh_result["errors"], "finished_at": refresh_result["finished_at"]} if refresh_result else None,
                  "notice": "Conditional-on-appearance research. No tuning, model promotion, paid odds calls, or bets. Missing outcomes remain ungraded."}
        protocol = read_json(data / "nfl-review" / "protocol.json")
        if protocol:
            from nfl.future_eval import evaluate
            report["primary_evaluation"] = evaluate(journal, protocol)
        atomic(data / "nfl-review" / "report.json", json.dumps(report, indent=2, allow_nan=False).encode())
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refresh", action="store_true", help="Refresh bounded free sources and completed-game confirmations first")
    parser.add_argument("--days", type=int, default=7)
    args = parser.parse_args()
    print(json.dumps(run(refresh=args.refresh, days=args.days), indent=2))
