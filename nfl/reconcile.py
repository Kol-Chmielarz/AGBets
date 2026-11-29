"""Recover missing player-game outcomes from explicit independent game-log rows.

An absent source row is never a zero. Positive snaps identify appearances to
audit, not numeric outcomes or pregame predictive features. This module writes
an overlay and leaves the original downloaded datasets unchanged.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import urllib.request
from zoneinfo import ZoneInfo

from nfl.providers import COMMON, normalize_game_log
from nfl.storage import Cache

ROOT = Path(__file__).resolve().parent.parent
SUPPORTED_POSITIONS = {"QB", "RB", "HB", "FB", "WR", "TE"}
STAT_KEYS = {
    "completions", "passing_attempts", "passing_yards", "passing_tds", "interceptions",
    "rushing_attempts", "rushing_yards", "rushing_tds", "receptions", "targets",
    "receiving_yards", "receiving_tds", "fumbles", "fumbles_lost",
}
COUNTS = STAT_KEYS - {"passing_yards", "rushing_yards", "receiving_yards"}


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def identifier(value):
    value = str(value or "").strip()
    return value[:-2] if value.endswith(".0") else value


def team(value):
    value = str(value or "").upper()
    return {"LAR": "LA", "JAC": "JAX", "WSH": "WAS", "OAK": "LV", "SD": "LAC"}.get(value, value)


def eastern_day(value):
    try:
        text = str(value)
        if len(text) == 10:
            return datetime.fromisoformat(text).date().isoformat()
        stamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if stamp.tzinfo is None:
            return None
        return stamp.astimezone(ZoneInfo("America/New_York")).date().isoformat()
    except (ValueError, TypeError):
        return None


def canonical_bytes(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode()


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(canonical_bytes(value))
    temporary.replace(path)


def candidate_rows(tables, season, as_of=None, identity_rows=None, resolved_aliases=None):
    """Enumerate absent offensive stat rows using exact IDs and completed games."""
    cutoff = as_of or datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    recorded = {(r.get("player_id"), r.get("game_id")) for r in tables["player_stats"]
                if str(r.get("season")) == str(season) and r.get("season_type") == "REG" and r.get("player_id")}
    pfr_to_gsis, gsis_to_espn = defaultdict(set), defaultdict(set)
    gsis_names = {}
    for row in identity_rows if identity_rows is not None else tables["rosters"]:
        if identity_rows is None and str(row.get("season")) != str(season):
            continue
        gsis, pfr, espn = row.get("gsis_id"), row.get("pfr_id"), identifier(row.get("espn_id"))
        if pfr and gsis:
            pfr_to_gsis[pfr].add(gsis)
        if gsis and espn and re.fullmatch(r"\d{1,12}", espn):
            gsis_to_espn[gsis].add(espn)
        if gsis and (row.get("full_name") or row.get("display_name")):
            gsis_names[gsis] = row.get("full_name") or row["display_name"]
    games = {r["game_id"]: r for r in tables["schedules"]
             if str(r.get("season")) == str(season) and r.get("game_type") == "REG"}
    candidates, excluded, seen = [], Counter(), set()
    for snap in tables["snap_counts"]:
        if str(snap.get("season")) != str(season) or snap.get("game_type") != "REG":
            continue
        if str(snap.get("position", "")).upper() not in SUPPORTED_POSITIONS:
            continue
        if (number(snap.get("offense_snaps")) or 0) <= 0:
            continue
        game = games.get(snap.get("game_id"))
        if not game or not eastern_day(game.get("gameday")) or game["gameday"] > cutoff:
            excluded["missing_or_future_schedule"] += 1
            continue
        if number(game.get("home_score")) is None or number(game.get("away_score")) is None:
            excluded["unfinished_game"] += 1
            continue
        gsis_ids = pfr_to_gsis.get(snap.get("pfr_player_id"), set())
        if len(gsis_ids) != 1:
            excluded["missing_or_ambiguous_pfr_gsis_identity"] += 1
            continue
        gsis = next(iter(gsis_ids))
        key = (gsis, snap["game_id"])
        if key in recorded or key in seen:
            continue
        seen.add(key)
        espn_ids = gsis_to_espn.get(gsis, set())
        alias = (resolved_aliases or {}).get((gsis, season))
        if alias and alias.get("espn_player_id") in espn_ids:
            espn_ids = {alias["espn_player_id"]}
        espn_event = identifier(game.get("espn"))
        player_team = team(snap.get("team"))
        home, away = team(game.get("home_team")), team(game.get("away_team"))
        reason = None
        if len(espn_ids) != 1:
            reason = "missing_or_ambiguous_gsis_espn_identity"
        elif not re.fullmatch(r"\d{1,12}", espn_event):
            reason = "missing_espn_event_id"
        elif player_team not in {home, away}:
            reason = "snap_team_not_in_scheduled_game"
        candidates.append({
            "player_id": gsis, "event_id": snap["game_id"], "espn_event_id": espn_event,
            "espn_player_id": next(iter(espn_ids)) if len(espn_ids) == 1 else None,
            "name": gsis_names.get(gsis) or snap.get("player"), "season": season,
            "week": int(game["week"]), "date": game["gameday"], "position": snap.get("position"),
            "team": player_team, "opponent": away if player_team == home else home,
            "home_away": "home" if player_team == home else "away",
            "offense_snaps": number(snap.get("offense_snaps")),
            "offense_snap_pct": number(snap.get("offense_pct")),
            "candidate_issue": reason,
            "identity_resolution": alias,
        })
    return candidates, dict(excluded)


def verify_log_row(candidate, response):
    """Return an outcome only after exact event, date, opponent and season checks."""
    if candidate.get("candidate_issue"):
        return None, candidate["candidate_issue"]
    data, meta = response.get("data") or {}, response.get("meta") or {}
    if meta.get("error"):
        return None, "source_error"
    if str(data.get("season")) != str(candidate["season"]):
        return None, "source_season_mismatch"
    if str(data.get("athlete_id")) != str(candidate["espn_player_id"]):
        return None, "source_player_mismatch"
    matches = [r for r in data.get("events", []) if str(r.get("event_id")) == candidate["espn_event_id"]]
    if len(matches) != 1:
        return None, "source_event_absent" if not matches else "ambiguous_source_event"
    row = matches[0]
    if not row.get("completed") or row.get("season_type") != 2:
        return None, "source_not_completed_regular_season"
    if eastern_day(row.get("date")) != candidate["date"]:
        return None, "source_date_mismatch"
    if team(row.get("opponent")) != candidate["opponent"]:
        return None, "source_opponent_mismatch"
    stats = {k: n for k, v in (row.get("stats") or {}).items() if k in STAT_KEYS and (n := number(v)) is not None}
    if not stats:
        return None, "no_explicit_numeric_outcomes"
    if any(value < 0 or not value.is_integer() for key, value in stats.items() if key in COUNTS):
        return None, "invalid_count_stat"
    for success, attempts in (("receptions", "targets"), ("completions", "passing_attempts")):
        if success in stats and attempts in stats and stats[success] > stats[attempts]:
            return None, "inconsistent_success_attempt_counts"
    required = {"WR": {"receptions", "receiving_yards", "targets"}, "TE": {"receptions", "receiving_yards", "targets"},
                "RB": {"rushing_yards", "rushing_attempts"}, "HB": {"rushing_yards", "rushing_attempts"},
                "QB": {"completions", "passing_yards", "passing_attempts"}}
    needed = required.get(candidate["position"], set())
    if needed and not needed <= stats.keys():
        return None, "source_missing_position_outcomes"
    evidence = {"source": "ESPN explicit player game log", "source_url": meta.get("url"),
                "fetched_at": meta.get("fetched_at"), "response_sha256": meta.get("response_sha256"),
                "response_file": meta.get("response_file"), "stale": meta.get("stale", False),
                "match_method": "unique PFR->GSIS->ESPN IDs across season rosters/player master; exact ESPN event, Eastern date, regular season and opponent",
                "recorded_source_date": row.get("date"), "zero_inference": False}
    return {k: v for k, v in candidate.items() if k != "candidate_issue"} | {"stats": stats, "completed": True,
            "season_type": "REG", "reconciliation": evidence}, None


def read_inputs(directory, seasons):
    all_tables, provenance = {}, []
    for season in seasons:
        all_tables[season] = {}
        for name in ("player_stats", "snap_counts", "rosters", "schedules"):
            path = Path(directory) / f"{season}-{name}.csv"
            content = path.read_bytes()
            with path.open(encoding="utf-8-sig", newline="") as stream:
                all_tables[season][name] = list(csv.DictReader(stream))
            try:
                meta = json.loads(path.with_suffix(".json").read_text())
            except (OSError, ValueError):
                meta = {}
            provenance.append({"path": str(path.resolve()), "season": season, "dataset": name,
                               "sha256": hashlib.sha256(content).hexdigest(), "source_url": meta.get("url"),
                               "fetched_at": meta.get("fetched_at")})
    return all_tables, provenance


def master_identities(output):
    """Fetch the nflverse static ID crosswalk; its current status is never a feature."""
    output = Path(output)
    path, meta_path = output / "players.csv", output / "players.json"
    url = "https://github.com/nflverse/nflverse-data/releases/download/players/players.csv"
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, ValueError):
        meta = {}
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(meta["fetched_at"])).total_seconds()
    except (KeyError, ValueError):
        age = float("inf")
    if not path.exists() or age > 86400:
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "NFLResearchLocal/0.1"})
            with urllib.request.urlopen(request, timeout=25) as response:
                content = response.read(20_000_001)
                if len(content) > 20_000_000:
                    raise ValueError("Player crosswalk exceeds size limit")
                last_modified = response.headers.get("Last-Modified")
            header = next(csv.reader(content.decode("utf-8-sig").splitlines()))
            if not {"gsis_id", "pfr_id", "espn_id"} <= set(header):
                raise ValueError("Player crosswalk schema changed")
            temporary = path.with_suffix(".csv.tmp")
            temporary.write_bytes(content)
            temporary.replace(path)
            meta = {"source_url": url, "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "last_modified": last_modified, "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content)}
            atomic_json(meta_path, meta)
        except Exception as exc:
            meta = {**meta, "error": f"Player crosswalk refresh failed ({type(exc).__name__})"}
            atomic_json(meta_path, meta)
    if not path.exists():
        return [], {"dataset": "player_ids", "season": None, **meta}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    return rows, {"dataset": "player_ids", "season": None, **meta,
                  "path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def verify_alias_profiles(roster_rows, profiles):
    """Alias resolution requires exact roster name/DOB agreement for every ID."""
    names = {str(r.get("full_name") or "").strip().casefold() for r in roster_rows if r.get("full_name")}
    birthdays = {str(r.get("birth_date") or "") for r in roster_rows if r.get("birth_date")}
    roster_ids = {identifier(r.get("espn_id")) for r in roster_rows if identifier(r.get("espn_id"))}
    if len(names) != 1 or len(birthdays) != 1 or len(roster_ids) != 1 or not profiles:
        return None
    expected_name, expected_birth = next(iter(names)), next(iter(birthdays))
    for ident, result in profiles.items():
        athlete, meta = result.get("data") or {}, result.get("meta") or {}
        if meta.get("error") or str(athlete.get("id")) != ident:
            return None
        if str(athlete.get("fullName") or "").strip().casefold() != expected_name:
            return None
        if str(athlete.get("dateOfBirth") or "")[:10] != expected_birth:
            return None
    selected = next(iter(roster_ids))
    return selected if selected in profiles else None


def resolve_aliases(tables, identities, cache, output):
    ids = defaultdict(set)
    for row in identities:
        if row.get("gsis_id") and re.fullmatch(r"\d{1,12}", identifier(row.get("espn_id"))):
            ids[row["gsis_id"]].add(identifier(row["espn_id"]))
    resolved, sources = {}, []
    for gsis, aliases in ids.items():
        if len(aliases) < 2:
            continue
        # Only investigate aliases belonging to this season's roster population.
        seasons = {season: [r for r in table["rosters"] if r.get("gsis_id") == gsis]
                   for season, table in tables.items()}
        if not any(seasons.values()):
            continue
        profiles, receipts = {}, []
        for ident in sorted(aliases):
            url = f"https://sports.core.api.espn.com/v2/sports/football/leagues/nfl/athletes/{ident}?lang=en&region=us"
            profile = cache.fetch_json(url, "ESPN athlete identity", ttl=86400)
            digest = hashlib.sha256(canonical_bytes(profile.get("data"))).hexdigest()
            path = Path(output) / "identities" / f"{ident}-{digest[:12]}.json"
            if not path.exists():
                atomic_json(path, profile)
            profiles[ident] = profile
            receipts.append({"espn_id": ident, "source_url": url, "fetched_at": profile["meta"].get("fetched_at"),
                             "path": str(path.resolve()), "data_sha256": digest,
                             "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "dataset": "identity_verification", "season": None})
        sources.extend(receipts)
        for season, roster in seasons.items():
            chosen = verify_alias_profiles(roster, profiles)
            if chosen:
                resolved[(gsis, season)] = {"espn_player_id": chosen, "aliases": sorted(aliases),
                    "method": "All ESPN aliases independently agree with the season roster's exact full name and ISO birth date; use its unique season-specific ID.",
                    "evidence": receipts}
    return resolved, sources


def fetch_player_log(cache, output, athlete_id, season):
    url = f"{COMMON}/athletes/{athlete_id}/gamelog?season={season}"
    today = datetime.now(ZoneInfo("America/New_York"))
    current_season = today.year - (1 if today.month < 3 else 0)
    raw = cache.fetch_json(url, source="ESPN reconciliation gamelog", ttl=3600 if season >= current_season else 86400)
    digest = hashlib.sha256(canonical_bytes(raw.get("data"))).hexdigest()
    receipt_stamp = re.sub(r"[^0-9]", "", raw["meta"].get("fetched_at") or "unavailable") or "unavailable"
    path = Path(output) / "responses" / f"{season}-{athlete_id}-{receipt_stamp}-{digest[:12]}.json"
    if not path.exists():
        atomic_json(path, raw)
    data = normalize_game_log(raw.get("data") or {}, athlete_id, season)
    selected = next((f.get("value") for f in (raw.get("data") or {}).get("filters", []) if f.get("name") == "season"), None)
    if selected is not None:
        data["season"] = selected
    meta = {**raw["meta"], "response_sha256": digest, "response_file": str(path.resolve())}
    return {"data": data, "meta": meta}


def reconcile(directory=None, output=None, seasons=(2024, 2025, 2026), workers=3, cache=None, as_of=None):
    directory = Path(directory or ROOT / "data" / "nfl-history")
    output = Path(output or ROOT / "data" / "nfl-reconciliation")
    output.mkdir(parents=True, exist_ok=True)
    if not 1 <= workers <= 4:
        raise ValueError("Reconciliation uses one to four concurrent requests")
    tables, input_files = read_inputs(directory, seasons)
    master_rows, master_source = master_identities(output)
    input_files.append(master_source)
    identities = [r for table in tables.values() for r in table["rosters"]] + master_rows
    cache = cache or Cache(ROOT / "data" / "nfl.sqlite3")
    aliases, alias_sources = resolve_aliases(tables, identities, cache, output)
    input_files.extend(alias_sources)
    candidates, exclusions = [], {}
    for season in seasons:
        rows, excluded = candidate_rows(tables[season], season, as_of=as_of, identity_rows=identities, resolved_aliases=aliases)
        candidates.extend(rows)
        exclusions[str(season)] = excluded
    requests = sorted({(r["espn_player_id"], r["season"]) for r in candidates if not r.get("candidate_issue")})
    responses, errors = {}, {}
    print(f"Reconciling {len(candidates)} missing offensive appearances across {len(requests)} player-season requests.", flush=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = {pool.submit(fetch_player_log, cache, output, athlete, season): (athlete, season) for athlete, season in requests}
        for future in as_completed(pending):
            key = pending[future]
            try:
                responses[key] = future.result()
            except Exception as exc:
                errors[key] = type(exc).__name__
            completed = len(responses) + len(errors)
            if completed % 20 == 0 or completed == len(requests):
                atomic_json(output / "progress.json", {"completed_requests": completed, "total_requests": len(requests),
                    "source_errors": len(errors) + sum(bool(r["meta"].get("error")) for r in responses.values()),
                    "updated_at": datetime.now(timezone.utc).isoformat()})
                print(f"Fetched {completed}/{len(requests)} player-season logs.", flush=True)
    overlay, unresolved = [], []
    for candidate in candidates:
        response = responses.get((candidate.get("espn_player_id"), candidate["season"]))
        if response is None:
            row, reason = None, candidate.get("candidate_issue") or "request_failure"
        else:
            row, reason = verify_log_row(candidate, response)
        if row:
            overlay.append(row)
        else:
            unresolved.append({**candidate, "reason": reason})
    summary = {}
    for season in seasons:
        resolved = [r for r in overlay if r["season"] == season]
        missing = [r for r in unresolved if r["season"] == season]
        summary[str(season)] = {"candidate_appearances": len(resolved) + len(missing), "verified_appearances": len(resolved),
            "unresolved_appearances": len(missing), "verified_receiver_appearances": sum(r["position"] in {"WR", "TE"} for r in resolved),
            "unresolved_by_reason": dict(Counter(r["reason"] for r in missing)), "excluded_candidates": exclusions[str(season)]}
    # Recompute the missing-outcome audit after adding only verified observations.
    # These audit counts concern training/evaluation coverage, not predictions.
    from nfl.model import load_history
    from nfl.model_audit import audit_participation_rows
    original_history, _, _ = load_history(directory, seasons=seasons, as_of=as_of)
    before_audit = audit_participation_rows(original_history, candidates, seasons)
    after_audit = audit_participation_rows(original_history + overlay, candidates, seasons)
    for season in seasons:
        summary[str(season)]["eligible_missing_before"] = before_audit[str(season)]["eligible_missing_by_market"]
        summary[str(season)]["eligible_missing_after"] = after_audit[str(season)]["eligible_missing_by_market"]
    result = {"schema_version": 1, "generated_at": datetime.now(timezone.utc).isoformat(), "input_files": input_files,
              "rows": sorted(overlay, key=lambda r: (r["date"], r["event_id"], r["player_id"])), "unresolved": unresolved,
              "summary": summary, "source_request_count": len(requests),
              "code_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
              "limitations": ["Original nflverse CSVs remain unchanged; use this explicit-outcome overlay in downstream analyses.",
                "Sources retrieved today can include historical corrections. This does not reconstruct pregame information availability.",
                "Positive target-game snaps select appearances for outcome auditing only; do not use them as a pregame feature.",
                "Unresolved observations remain missing. An absent event or stat in ESPN is never interpreted as zero.",
                "Only unique roster-ID mappings are used. Home/away and team come from the schedule/snap source, not gamelog presentation fields."]}
    atomic_json(output / "overlay.json", result)
    print(json.dumps(summary, indent=2), flush=True)
    return result


def load_overlay(path=None):
    """Load verified normalized rows. Missing overlay yields no corrections."""
    try:
        result = json.loads(Path(path or ROOT / "data" / "nfl-reconciliation" / "overlay.json").read_text())
    except FileNotFoundError:
        return []
    if result.get("schema_version") != 1 or not isinstance(result.get("rows"), list):
        raise ValueError("Unsupported reconciliation overlay")
    return result["rows"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seasons", nargs="+", type=int, default=[2024, 2025, 2026])
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--data-dir", default=str(ROOT / "data" / "nfl-history"))
    parser.add_argument("--output-dir", default=str(ROOT / "data" / "nfl-reconciliation"))
    parser.add_argument("--as-of")
    options = parser.parse_args()
    reconcile(options.data_dir, options.output_dir, tuple(options.seasons), options.workers, as_of=options.as_of)
