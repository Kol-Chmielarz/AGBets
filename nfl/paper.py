"""Immutable prospective NFL forecasts and explicit verified-outcome grading.

The default clock is the actual server clock. Tests may inject a clock through
the constructor; user payloads cannot supply their own observation timestamp.
No orders, stakes, profits, or over/under probabilities are generated here.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, time, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import statistics
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
HASH = re.compile(r"[a-fA-F0-9]{64}")


def timestamp(value, label="timestamp", date_end=False):
    if isinstance(value, datetime):
        result = value
    else:
        text = str(value or "")
        try:
            if len(text) == 10 and date_end:
                day = date.fromisoformat(text)
                return datetime.combine(day, time.max, ZoneInfo("America/New_York")).astimezone(timezone.utc)
            result = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except (ValueError, TypeError) as exc:
            raise ValueError(f"{label} must be an ISO timestamp with a timezone") from exc
    if result.tzinfo is None:
        raise ValueError(f"{label} must include a timezone")
    return result.astimezone(timezone.utc)


def number(value, label="value"):
    if value is None or isinstance(value, bool):
        raise ValueError(f"{label} must be a finite observed number")
    try:
        result = float(value)
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{label} must be a finite observed number") from exc
    if not math.isfinite(result):
        raise ValueError(f"{label} must be a finite observed number")
    return result


def digest(value, label):
    if not isinstance(value, str) or not HASH.fullmatch(value):
        raise ValueError(f"{label} must be a SHA-256 hexadecimal digest")
    return value.lower()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def hash_body(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def key_text(value, label):
    if not isinstance(value, str) or not value.strip() or len(value) > 240:
        raise ValueError(f"{label} must be a nonempty identifier of at most 240 characters")
    return value.strip()


def horizon_bucket(hours):
    if hours <= 1:
        return "0-1h"
    if hours <= 6:
        return "1-6h"
    if hours <= 24:
        return "6-24h"
    if hours <= 72:
        return "24-72h"
    return "72h+"


def source_times(values, now):
    if values is None:
        return {}
    if not isinstance(values, dict):
        raise ValueError("source_as_of must map source labels to timestamps or null")
    checked = {}
    for label, value in values.items():
        label = key_text(label, "source label")
        if value is None:
            checked[label] = None
            continue
        stamp = timestamp(value, f"source_as_of[{label}]")
        if stamp > now:
            raise ValueError("A source timestamp is later than the observation time")
        checked[label] = stamp.isoformat()
    return checked


class PaperJournal:
    def __init__(self, path=None, clock=None):
        self.path = Path(path or ROOT / "data" / "nfl-paper.sqlite3")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS forecasts (
                    id INTEGER PRIMARY KEY,
                    game_id TEXT NOT NULL, player_id TEXT NOT NULL, market TEXT NOT NULL,
                    model_hash TEXT NOT NULL, batch_id TEXT NOT NULL,
                    observed_at TEXT NOT NULL, kickoff TEXT NOT NULL,
                    horizon TEXT NOT NULL, prediction REAL NOT NULL,
                    body TEXT NOT NULL, body_hash TEXT NOT NULL,
                    UNIQUE(game_id,player_id,market,model_hash,batch_id)
                );
                CREATE INDEX IF NOT EXISTS forecast_pair ON forecasts(game_id,player_id,market,batch_id);
                CREATE TABLE IF NOT EXISTS outcomes (
                    id INTEGER PRIMARY KEY,
                    game_id TEXT NOT NULL, player_id TEXT NOT NULL, market TEXT NOT NULL,
                    observed_at TEXT NOT NULL, actual REAL NOT NULL,
                    body TEXT NOT NULL, body_hash TEXT NOT NULL UNIQUE
                );
                CREATE INDEX IF NOT EXISTS outcome_match ON outcomes(game_id,player_id,market,id);
                CREATE TRIGGER IF NOT EXISTS immutable_forecasts_update BEFORE UPDATE ON forecasts
                    BEGIN SELECT RAISE(ABORT,'Prospective forecasts are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS immutable_forecasts_delete BEFORE DELETE ON forecasts
                    BEGIN SELECT RAISE(ABORT,'Prospective forecasts are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS immutable_outcomes_update BEFORE UPDATE ON outcomes
                    BEGIN SELECT RAISE(ABORT,'Outcome history is immutable'); END;
                CREATE TRIGGER IF NOT EXISTS immutable_outcomes_delete BEFORE DELETE ON outcomes
                    BEGIN SELECT RAISE(ABORT,'Outcome history is immutable'); END;
            """)

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path, timeout=20)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def now(self):
        return timestamp(self.clock(), "server clock")

    def record_forecast(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("Forecast payload must be an object")
        if "observed_at" in payload or "created_at" in payload:
            raise ValueError("Observation time is assigned by the server, not supplied by the payload")
        now = self.now()
        kickoff = timestamp(payload.get("kickoff"), "kickoff")
        frozen = timestamp(payload.get("model_frozen_at"), "model_frozen_at")
        trained = timestamp(payload.get("trained_through"), "trained_through", date_end=True)
        if kickoff <= now:
            raise ValueError("Prospective forecasts must be recorded before kickoff")
        if frozen > now or frozen >= kickoff or trained > now or trained >= kickoff:
            raise ValueError("Model freezing and training must precede observation and kickoff")
        prediction = number(payload.get("prediction"), "prediction")
        hashes = payload.get("data_hashes")
        if not isinstance(hashes, dict) or not hashes:
            raise ValueError("data_hashes must identify at least one input snapshot")
        data_hashes = {key_text(k, "data source"): digest(v, "data hash") for k, v in hashes.items()}
        source_as_of = source_times(payload.get("source_as_of"), now)
        interval = payload.get("interval")
        if interval is not None:
            if not isinstance(interval, dict):
                raise ValueError("interval must be an object")
            lower, upper = number(interval.get("lower")), number(interval.get("upper"))
            nominal = number(interval.get("nominal_coverage"))
            if lower > upper or not 0 < nominal < 1:
                raise ValueError("Invalid prediction interval")
            interval = {"lower": lower, "upper": upper, "nominal_coverage": nominal}
        hours = (kickoff - now).total_seconds() / 3600
        body = {
            "schema_version": 1,
            "game_id": key_text(payload.get("game_id"), "game_id"),
            "player_id": key_text(payload.get("player_id"), "player_id"),
            "market": key_text(payload.get("market"), "market"),
            "model_hash": digest(payload.get("model_hash"), "model_hash"),
            "model_name": str(payload.get("model_name") or "")[:240],
            "model_frozen_at": frozen.isoformat(), "trained_through": trained.isoformat(),
            "features_hash": digest(payload.get("features_hash"), "features_hash"),
            "data_hashes": data_hashes, "source_as_of": source_as_of,
            "source_artifacts": payload.get("source_artifacts") or [],
            "batch_id": key_text(payload.get("batch_id") or now.replace(minute=0, second=0, microsecond=0).isoformat(), "batch_id"),
            "observed_at": now.isoformat(), "kickoff": kickoff.isoformat(),
            "horizon": horizon_bucket(hours), "hours_to_kickoff": hours,
            "prediction": prediction, "interval": interval,
            "unknown_source_times": sum(v is None for v in source_as_of.values()) if source_as_of else None,
        }
        if not isinstance(body["source_artifacts"], list) or not all(isinstance(v, str) for v in body["source_artifacts"]):
            raise ValueError("source_artifacts must be a list of snapshot paths or URLs")
        serialized = canonical(body)
        if len(serialized) > 100000:
            raise ValueError("Forecast provenance is too large")
        keys = tuple(body[k] for k in ("game_id", "player_id", "market", "model_hash", "batch_id"))
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT * FROM forecasts WHERE game_id=? AND player_id=? AND market=? AND model_hash=? AND batch_id=?", keys).fetchone()
            if prior:
                old = json.loads(prior["body"])
                ignored = {"observed_at", "hours_to_kickoff", "horizon"}
                if {k: v for k, v in old.items() if k not in ignored} != {k: v for k, v in body.items() if k not in ignored}:
                    raise ValueError("This forecast batch is already frozen with different content; it cannot be overwritten")
                return {"id": prior["id"], "inserted": False, **old, "body_hash": prior["body_hash"]}
            cursor = db.execute("INSERT INTO forecasts(game_id,player_id,market,model_hash,batch_id,observed_at,kickoff,horizon,prediction,body,body_hash) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                keys + (body["observed_at"], body["kickoff"], body["horizon"], prediction, serialized, hash_body(body)))
            return {"id": cursor.lastrowid, "inserted": True, **body, "body_hash": hash_body(body)}

    def record_outcome(self, payload):
        if not isinstance(payload, dict) or payload.get("completed") is not True or payload.get("verified") is not True:
            raise ValueError("Only explicitly verified completed-game outcomes can be graded")
        now = self.now()
        keys = tuple(key_text(payload.get(k), k) for k in ("game_id", "player_id", "market"))
        actual = number(payload.get("actual"), "actual outcome")
        source = payload.get("source")
        if not isinstance(source, dict):
            raise ValueError("Outcome source provenance is required")
        source_hash = digest(source.get("sha256"), "outcome source hash")
        if not source.get("path") and not source.get("url"):
            raise ValueError("An outcome source path or URL is required")
        checked_times = source_times({"as_of": source.get("as_of"), "fetched_at": source.get("fetched_at")}, now)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            forecasts = db.execute("SELECT kickoff FROM forecasts WHERE game_id=? AND player_id=? AND market=?", keys).fetchall()
            if not forecasts:
                raise ValueError("No prospective forecast exists for this outcome")
            if any(timestamp(r["kickoff"]) >= now for r in forecasts):
                raise ValueError("A future or not-yet-started game cannot be graded")
            for value in checked_times.values():
                if value is not None and timestamp(value) < min(timestamp(r["kickoff"]) for r in forecasts):
                    raise ValueError("Outcome source timestamp predates kickoff")
            completed_at = timestamp(payload["completed_at"], "completed_at") if payload.get("completed_at") else None
            if completed_at and (completed_at > now or completed_at <= min(timestamp(r["kickoff"]) for r in forecasts)):
                raise ValueError("Invalid completion timestamp")
            body = {"schema_version": 1, "game_id": keys[0], "player_id": keys[1], "market": keys[2],
                    "actual": actual, "completed": True, "verified": True,
                    "source": {**source, "sha256": source_hash, **checked_times},
                    "completed_at": completed_at.isoformat() if completed_at else None}
            fingerprint = hash_body(body)
            previous = db.execute("SELECT * FROM outcomes WHERE body_hash=?", (fingerprint,)).fetchone()
            if previous:
                return {"id": previous["id"], "inserted": False, "observed_at": previous["observed_at"], **body}
            cursor = db.execute("INSERT INTO outcomes(game_id,player_id,market,observed_at,actual,body,body_hash) VALUES(?,?,?,?,?,?,?)",
                                keys + (now.isoformat(), actual, canonical(body), fingerprint))
            return {"id": cursor.lastrowid, "inserted": True, "observed_at": now.isoformat(), **body}

    def grade_rows(self, rows, source):
        """Grade explicit completed outcomes from normalized verified source rows.

        Caller must join final schedule status and set completed=True. Rows
        missing that confirmation or a numeric outcome are left ungraded.
        """
        index, duplicates = {}, set()
        for row in rows:
            key = (str(row.get("game_id") or row.get("event_id") or ""), str(row.get("player_id") or ""))
            if key in index:
                duplicates.add(key)
            index[key] = row
        with self.db() as db:
            wanted = db.execute("SELECT DISTINCT game_id,player_id,market FROM forecasts").fetchall()
        counts = {"graded": 0, "already_recorded": 0, "ungraded": 0, "reasons": {}}
        def skipped(reason):
            counts["ungraded"] += 1
            counts["reasons"][reason] = counts["reasons"].get(reason, 0) + 1
        for target in wanted:
            key = (target["game_id"], target["player_id"])
            row = index.get(key)
            if key in duplicates:
                skipped("ambiguous_player_game_rows")
                continue
            if not row or row.get("completed") is not True:
                skipped("no_verified_completed_row")
                continue
            actual = (row.get("stats") or {}).get(target["market"])
            if actual is None:
                skipped("missing_outcome")
                continue
            try:
                result = self.record_outcome({**dict(target), "actual": actual, "verified": True, "completed": True,
                                             "completed_at": row.get("completed_at"), "source": row.get("outcome_source") or source})
                counts["graded" if result["inserted"] else "already_recorded"] += 1
            except ValueError as exc:
                skipped(str(exc))
        return counts

    def forecasts(self, limit=5000):
        if not isinstance(limit, int) or not 1 <= limit <= 100000:
            raise ValueError("Invalid journal limit")
        with self.db() as db:
            rows = db.execute("SELECT * FROM forecasts ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{"id": r["id"], "body_hash": r["body_hash"], **json.loads(r["body"])} for r in rows]

    def status(self):
        with self.db() as db:
            counts = db.execute("SELECT COUNT(*) n,MIN(observed_at) started_at,MAX(observed_at) latest_forecast,COUNT(DISTINCT game_id) games FROM forecasts").fetchone()
            graded = db.execute("SELECT COUNT(*) FROM (SELECT DISTINCT game_id,player_id,market FROM outcomes)").fetchone()[0]
            revisions = db.execute("SELECT COUNT(*) FROM outcomes").fetchone()[0]
            models = db.execute("SELECT model_hash,COUNT(*) n FROM forecasts GROUP BY model_hash").fetchall()
        return {**dict(counts), "graded_player_game_markets": graded, "outcome_revisions": revisions,
                "models": [dict(r) for r in models], "path": str(self.path.resolve()),
                "notice": "Only forecasts actually recorded before kickoff count as prospective. Multiple hourly forecasts for a game are correlated; no betting profitability is measured."}

    def compare_models(self, model_a, model_b, horizon=None, max_time_skew_seconds=300, latest_per_target=False, game_ids=None):
        model_a, model_b = digest(model_a, "model_a"), digest(model_b, "model_b")
        if model_a == model_b:
            raise ValueError("Compare two distinct frozen models")
        if not 0 <= max_time_skew_seconds <= 3600:
            raise ValueError("Invalid maximum observation time difference")
        with self.db() as db:
            raw = db.execute("SELECT * FROM forecasts WHERE model_hash IN (?,?) ORDER BY id", (model_a, model_b)).fetchall()
            outcomes = db.execute("SELECT * FROM outcomes ORDER BY id").fetchall()
        latest = {(r["game_id"], r["player_id"], r["market"]): r for r in outcomes}
        pairs, excluded = {}, {}
        for item in raw:
            row = json.loads(item["body"])
            if horizon is not None and row["horizon"] != horizon:
                continue
            if game_ids is not None and row["game_id"] not in game_ids:
                continue
            key = (row["game_id"], row["player_id"], row["market"], row["batch_id"])
            pairs.setdefault(key, {})[row["model_hash"]] = row
        by_market = {}
        for key, pair in pairs.items():
            if model_a not in pair or model_b not in pair:
                excluded["unmatched_forecast"] = excluded.get("unmatched_forecast", 0) + 1
                continue
            a, b = pair[model_a], pair[model_b]
            if a["kickoff"] != b["kickoff"] or a["horizon"] != b["horizon"]:
                excluded["different_kickoff_or_horizon"] = excluded.get("different_kickoff_or_horizon", 0) + 1
                continue
            skew = abs((timestamp(a["observed_at"]) - timestamp(b["observed_at"])).total_seconds())
            if skew > max_time_skew_seconds:
                excluded["observation_time_skew"] = excluded.get("observation_time_skew", 0) + 1
                continue
            if a["data_hashes"] != b["data_hashes"]:
                excluded["different_input_snapshot"] = excluded.get("different_input_snapshot", 0) + 1
                continue
            actual = latest.get(key[:3])
            if actual is None:
                excluded["ungraded_outcome"] = excluded.get("ungraded_outcome", 0) + 1
                continue
            by_market.setdefault(key[2], []).append({"game_id": key[0], "player_id": key[1], "batch_id": key[3],
                                                    "observed_at": max(a["observed_at"], b["observed_at"]),
                                                    "actual": actual["actual"], "a": a["prediction"], "b": b["prediction"]})
        report = {}
        for market, pairs_for_market in by_market.items():
            if latest_per_target:
                unique = {}
                for pair in sorted(pairs_for_market, key=lambda r: timestamp(r["observed_at"])):
                    unique[(pair["game_id"], pair["player_id"])] = pair
                excluded["earlier_hourly_pairs"] = excluded.get("earlier_hourly_pairs", 0) + len(pairs_for_market) - len(unique)
                pairs_for_market = list(unique.values())
            def metric(side):
                errors = [p[side] - p["actual"] for p in pairs_for_market]
                return {"n": len(errors), "mae": statistics.fmean(abs(e) for e in errors),
                        "rmse": math.sqrt(statistics.fmean(e * e for e in errors)), "bias": statistics.fmean(errors)}
            a, b = metric("a"), metric("b")
            report[market] = {"model_a": a, "model_b": b, "mae_change_b_minus_a": b["mae"] - a["mae"],
                "unique_games": len({p["game_id"] for p in pairs_for_market}),
                "unique_players": len({p["player_id"] for p in pairs_for_market}),
                "b_lower_absolute_error_fraction": statistics.fmean(abs(p["b"] - p["actual"]) < abs(p["a"] - p["actual"]) for p in pairs_for_market)}
        return {"model_a": model_a, "model_b": model_b, "horizon": horizon, "max_time_skew_seconds": max_time_skew_seconds,
                "latest_per_target": latest_per_target, "restricted_game_count": len(game_ids) if game_ids is not None else None,
                "markets": report, "excluded_pairs": excluded,
                "limitations": ["Matched player/game/market/hourly-batch forecasts only, with identical input snapshot hashes and observation times within the stated tolerance.",
                    "Errors are correlated within games, players, and repeated hourly forecasts. Counts are not independent sample sizes; no statistical-significance claim is made.",
                    "Most recently verified outcome revision is used; every previous outcome record remains immutable.",
                    "No bookmaker prices, settlement rules, stake sizing or execution costs are present; these metrics cannot establish betting profitability."]}
