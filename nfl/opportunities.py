"""Descriptive NFL opportunities from cached play-by-play; no network requests.

This module is separate from the frozen forecasting pipeline. Only explicitly
identified PBP participants create player-game rows; absent appearances stay
unknown, and these counts do not replace official box-score statistics.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import csv
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import tempfile
from zoneinfo import ZoneInfo
import zlib

ROOT = Path(__file__).resolve().parent.parent
GSIS = re.compile(r"\d{2}-\d{7}")
BASE_COUNTS = ("named_targets", "carries", "designed_carries", "scramble_carries", "aborted_carries", "unclassified_carries",
               "dropbacks", "contact_events", "known_contact_events", "contact_known_dropbacks", "targets_unknown_yardline", "carries_unknown_yardline")
TEAM_ONLY_COUNTS = ("pass_attempts_without_named_receiver", "carries_without_named_rusher")
ZONE_COUNTS = tuple(f"{zone}_{kind}" for zone in ("redzone", "inside5")
                    for kind in ("targets", "carries", "designed_carries", "scramble_carries", "aborted_carries", "unclassified_carries"))
COUNTS = BASE_COUNTS + ZONE_COUNTS
SHARE_FIELDS = {"named_target_share": "named_targets", "carry_share": "carries",
                "redzone_target_share": "redzone_targets", "inside5_target_share": "inside5_targets",
                "redzone_carry_share": "redzone_carries", "inside5_carry_share": "inside5_carries"}
REQUIRED = {"game_id", "play_id", "play_type", "posteam", "defteam", "yardline_100", "pass_attempt", "rush_attempt",
            "qb_dropback", "qb_scramble", "sack", "qb_hit", "receiver_player_id", "rusher_player_id", "passer_player_id",
            "play_deleted", "two_point_attempt", "qb_kneel", "qb_spike", "aborted_play", "desc", "total_home_score", "total_away_score"}
SEMANTIC_FIELDS = tuple(sorted(REQUIRED | {"season_type", "season"}))
SCHEDULE_REQUIRED = {"game_id", "season", "week", "game_type", "gameday", "home_team", "away_team", "home_score", "away_score"}
SOURCE_TTL_SECONDS = 6 * 3600
SAMPLE_CAVEAT = ("Only games with this player explicitly identified as a passer, receiver or rusher are included. "
                 "They are not necessarily consecutive appearances. Zero-touch or absent PBP appearances are not manufactured. "
                 "Shares use identified team opportunities; passes without a named receiver are not assumed to be targets.")
DEFINITIONS = {
    "redzone": "Snap location: 0 < yardline_100 <= 20; inside5: 0 < yardline_100 <= 5. Unknown or invalid locations stay unknown.",
    "carries": "Explicit rush_attempt=1, excluding kneels/conversions/deleted/no-play rows. Aborted, scramble and other carries are separate; missing classification flags stay unclassified.",
    "designed_carries": "Non-scramble, non-aborted credited carries, a proxy rather than charted intended play calls.",
    "targets": "Explicit non-sack pass_attempt=1 with a valid receiver GSIS ID. Missing receiver IDs may include throwaways; they are tracked separately.",
    "contact": "qb_hit OR sack, counted once per dropback. Rate denominator contains only dropbacks with a determinable contact flag. known_contact_events counts those observed events; contact_events is unknown if any dropback contact flag is undetermined. This is a contact proxy, not pressure/hurry rate.",
    "filters": "Regular-season games dated no later than today, with numeric schedule scores and an undeleted END GAME PBP marker matching both scores; play_type pass/run; deleted, no-play, two-point, spike and kneel rows excluded. Valid credited plays with penalties remain included.",
    "limitations": "No routes, coverage assignments or hurries are charted. Laterals do not create additional pass targets. Corrected historical files are not pregame knowledge archives. No fitted forecast adjustment or betting edge is claimed.",
}


def number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (ValueError, TypeError):
        return None


def flag(value):
    if value in (True, "true", "TRUE"):
        return 1
    if value in (False, "false", "FALSE"):
        return 0
    parsed = number(value)
    return int(parsed) if parsed in (0, 1) else None


def day(value):
    if not value:
        return None
    try:
        text = str(value)
        if len(text) == 10:
            return datetime.strptime(text, "%Y-%m-%d").date()
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(text.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.astimezone(ZoneInfo("America/New_York")).date()
    except (ValueError, TypeError):
        return None


def team(value):
    value = str(value or "").upper()
    return {"LAR": "LA", "JAC": "JAX", "WSH": "WAS", "OAK": "LV", "SD": "LAC"}.get(value, value)


def identity(value):
    value = str(value or "")
    return value if GSIS.fullmatch(value) else None


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        handle.write(content)
        temp = Path(handle.name)
    temp.replace(path)


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return {}


def fingerprint(path):
    path = Path(path)
    return {"path": str(path.resolve()), "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "bytes": path.stat().st_size}


def completed_games(schedules):
    today = datetime.now(ZoneInfo("America/New_York")).date()
    return {key: g for key, g in schedules.items() if g.get("game_type") == "REG" and day(g.get("gameday")) and day(g.get("gameday")) <= today
            and number(g.get("home_score")) is not None and number(g.get("away_score")) is not None}


def aggregate(rows, schedules):
    """Aggregate explicit roles and opportunities, failing closed on duplicates."""
    schedules = completed_games(schedules)
    unique, conflicts, audit = {}, set(), Counter()
    for raw in rows:
        audit["source_rows"] += 1
        game = schedules.get(raw.get("game_id"))
        if not game:
            audit["outside_completed_regular_schedule"] += 1
            continue
        play = number(raw.get("play_id"))
        if play is None or play < 0 or not play.is_integer():
            audit["missing_or_invalid_play_id"] += 1
            continue
        key = (raw["game_id"], int(play))
        row = {k: raw.get(k) for k in SEMANTIC_FIELDS}
        if key in unique:
            if row != unique[key]:
                conflicts.add(key)
            else:
                audit["identical_duplicate_rows"] += 1
        else:
            unique[key] = row
    audit["conflicting_duplicate_plays"] = len(conflicts)
    completed = {row["game_id"] for key, row in unique.items() if key not in conflicts
                 and str(row.get("desc") or "").strip().upper() == "END GAME" and flag(row.get("play_deleted")) == 0
                 and number(row.get("total_home_score")) == number(schedules[row["game_id"]]["home_score"])
                 and number(row.get("total_away_score")) == number(schedules[row["game_id"]]["away_score"])}
    teams, players, roles = defaultdict(Counter), defaultdict(Counter), defaultdict(set)
    for key, row in unique.items():
        if key in conflicts:
            continue
        if row["game_id"] not in completed:
            audit["missing_matching_end_game_marker"] += 1
            continue
        game = schedules[row["game_id"]]
        if row.get("season_type") not in (None, "", "REG") or (row.get("season") not in (None, "", str(game.get("season")))):
            audit["season_mismatch"] += 1
            continue
        if row.get("play_type") not in ("pass", "run") or any(flag(row.get(k)) != 0 for k in ("play_deleted", "two_point_attempt", "qb_kneel", "qb_spike")):
            audit["excluded_play_type_or_flag"] += 1
            continue
        offense, defense = team(row.get("posteam")), team(row.get("defteam"))
        if not offense or offense == defense or {offense, defense} != {team(game.get("home_team")), team(game.get("away_team"))}:
            audit["invalid_team_identity"] += 1
            continue
        audit["eligible_scrimmage_plays"] += 1
        tkey = (row["game_id"], offense, defense)
        total = teams[tkey]
        total["scrimmage_plays"] += 1
        passer, receiver, rusher = (identity(row.get(k)) for k in ("passer_player_id", "receiver_player_id", "rusher_player_id"))
        sack, hit, scramble, aborted = (flag(row.get(k)) for k in ("sack", "qb_hit", "qb_scramble", "aborted_play"))
        dropback = flag(row.get("qb_dropback")) == 1 or row["play_type"] == "pass" or sack == 1 or scramble == 1
        attempt = flag(row.get("pass_attempt")) == 1 and sack == 0
        carry = flag(row.get("rush_attempt")) == 1
        position = number(row.get("yardline_100"))
        position = position if position is not None and 0 < position <= 100 else None
        actor = passer or (rusher if scramble == 1 else None)
        def participant(player, role):
            pkey = (*tkey, player)
            roles[pkey].add(role)
            return players[pkey]
        if dropback:
            total["dropbacks"] += 1
            contact = True if hit == 1 or sack == 1 else False if hit == 0 and sack == 0 else None
            if contact is not None:
                total["contact_known_dropbacks"] += 1
                total["contact_events"] += contact
            if actor:
                own = participant(actor, "scramble_passer" if not passer else "passer")
                own["dropbacks"] += 1
                if contact is not None:
                    own["contact_known_dropbacks"] += 1
                    own["contact_events"] += contact
            else:
                total["dropbacks_without_identified_actor"] += 1
        if attempt and not receiver:
            total["pass_attempts_without_named_receiver"] += 1
            audit["pass_attempts_without_named_receiver"] += 1
        if carry and not rusher:
            total["carries_without_named_rusher"] += 1
            audit["carries_without_named_rusher"] += 1
        actions = []
        if attempt and receiver:
            actions.append((receiver, "receiver", "named_targets", None))
        if carry and rusher:
            kind = "aborted_carries" if aborted == 1 else "scramble_carries" if aborted == 0 and scramble == 1 else "designed_carries" if aborted == 0 and scramble == 0 else "unclassified_carries"
            actions.append((rusher, "rusher", "carries", kind))
        for player, role, metric, kind in actions:
            own = participant(player, role)
            own[metric] += 1
            total[metric] += 1
            if kind:
                own[kind] += 1
                total[kind] += 1
            zone_metric = "targets" if metric == "named_targets" else "carries"
            if position is None:
                own[zone_metric + "_unknown_yardline"] += 1
                total[zone_metric + "_unknown_yardline"] += 1
                if kind:
                    own[kind + "_unknown_yardline"] += 1
                    total[kind + "_unknown_yardline"] += 1
            else:
                for zone, boundary in (("redzone", 20), ("inside5", 5)):
                    if position <= boundary:
                        own[f"{zone}_{zone_metric}"] += 1
                        total[f"{zone}_{zone_metric}"] += 1
                        if kind:
                            own[f"{zone}_{kind}"] += 1
                            total[f"{zone}_{kind}"] += 1
    def counts(counter):
        result = {name: counter[name] for name in COUNTS}
        result["known_contact_events"] = counter["contact_events"]
        if counter["contact_known_dropbacks"] < counter["dropbacks"]:
            result["contact_events"] = None
        for zone in ("redzone", "inside5"):
            for kind in ("targets", "carries", "designed_carries", "scramble_carries", "aborted_carries", "unclassified_carries"):
                if counter[kind + "_unknown_yardline"]:
                    result[f"{zone}_{kind}"] = None
        return result
    def base(key):
        game = schedules[key[0]]
        return {"game_id": key[0], "season": int(game["season"]), "week": int(game["week"]), "date": game["gameday"], "team": key[1], "opponent": key[2]}
    team_rows, player_rows = [], []
    final_teams = {key: {**counts(value), **{name: value[name] for name in TEAM_ONLY_COUNTS}} for key, value in teams.items()}
    for key, counter in teams.items():
        known = counter["contact_known_dropbacks"]
        team_rows.append({**base(key), "counts": final_teams[key], "scrimmage_plays": counter["scrimmage_plays"],
                          "dropbacks_without_identified_actor": counter["dropbacks_without_identified_actor"],
                          "contact_proxy_rate": counter["contact_events"] / known if known else None})
    for key, counter in players.items():
        own, total = counts(counter), final_teams[key[:3]]
        shares = {name: own[field] / total[field] if own[field] is not None and total[field] else None for name, field in SHARE_FIELDS.items()}
        player_rows.append({**base(key), "player_id": key[3], "observed_roles": sorted(roles[key]), "counts": own,
                            "shares": shares, "team_counts": total,
                            "team_contact_proxy_rate": teams[key[:3]]["contact_events"] / total["contact_known_dropbacks"] if total["contact_known_dropbacks"] else None})
    audit.update(player_game_rows=len(player_rows), team_game_rows=len(team_rows), completed_games_with_plays=len({r["game_id"] for r in team_rows}))
    order = lambda row: (row["date"], row["game_id"], row["team"], row.get("player_id", ""))
    return {"player_games": sorted(player_rows, key=order), "team_games": sorted(team_rows, key=order), "audit": dict(audit)}


class OpportunityStore:
    def __init__(self, directory=None, advanced_dir=None, history_dir=None):
        self.path = Path(directory or ROOT / "data" / "nfl-opportunities")
        self.advanced = Path(advanced_dir or self.path.parent / "nfl-advanced")
        self.history = Path(history_dir or self.path.parent / "nfl-history")
        self.path.mkdir(parents=True, exist_ok=True)

    def _meta(self, stored, season):
        """Recheck local source health without downloading or changing artifacts."""
        now = datetime.now(timezone.utc)
        signature = stored.get("input_signature", {})
        health, reasons = [], []
        inputs_match = bool(stored)
        for source_path, metadata_path, key in (
            (self.advanced / f"{season}-pbp.csv.gz", self.advanced / f"{season}-pbp.csv.gz.json", "pbp_sha256"),
            (self.history / f"{season}-schedules.csv", self.history / f"{season}-schedules.json", "schedule_sha256"),
        ):
            metadata = read_json(metadata_path)
            age, published_age = None, None
            try:
                fetched = datetime.fromisoformat(metadata["fetched_at"].replace("Z", "+00:00"))
                if fetched.tzinfo is not None:
                    age = max(0, (now - fetched).total_seconds())
            except (KeyError, TypeError, ValueError):
                pass
            try:
                published_age = max(0, (now - parsedate_to_datetime(metadata["last_modified"])).total_seconds())
            except (KeyError, TypeError, ValueError, OverflowError):
                pass
            try:
                current_hash = fingerprint(source_path)["sha256"]
            except OSError:
                current_hash = None
            same_input = bool(current_hash and current_hash == signature.get(key))
            inputs_match = inputs_match and same_input
            source_reasons = []
            if not current_hash:
                source_reasons.append("cached source missing or unreadable")
            if not same_input:
                source_reasons.append("cached source does not match the derived build")
            if metadata.get("error") or metadata.get("stale") or metadata.get("available") is False:
                source_reasons.append("upstream source refresh reported failure/staleness")
            if age is None:
                source_reasons.append("source fetch time unknown")
            elif age > SOURCE_TTL_SECONDS:
                source_reasons.append("source fetch is older than six hours")
            if metadata.get("sha256") and current_hash != metadata["sha256"]:
                source_reasons.append("source bytes do not match source metadata")
            reasons.extend(f"{source_path.name}: {reason}" for reason in source_reasons)
            health.append({"path": str(source_path.resolve()), "fetched_at": metadata.get("fetched_at"),
                           "age_seconds": round(age) if age is not None else None,
                           "publication_age_seconds": round(published_age) if published_age is not None else None,
                           "available": bool(current_hash), "matches_build": same_input, "stale": bool(source_reasons),
                           "error": metadata.get("error"), "sha256": current_hash})
        if hashlib.sha256(Path(__file__).read_bytes()).hexdigest() != signature.get("code_sha256"):
            inputs_match = False
            reasons.append("Opportunity code changed since the derived build")
        status = read_json(self.path / f"{season}-refresh-status.json")
        if status.get("stale") or status.get("error"):
            reasons.append(status.get("error") or "Last derived build failed")
        sources = stored.get("sources", [])
        return {"available": bool(stored), "source": "nflverse cached play-by-play", "generated_at": stored.get("generated_at"),
                "fetched_at": health[0]["fetched_at"] if inputs_match else sources[0].get("fetched_at") if sources else None,
                "sources": sources, "source_health": health, "input_signature": signature, "inputs_match_build": inputs_match,
                "checked_at": now.isoformat(), "refresh_interval_seconds": SOURCE_TTL_SECONDS,
                "stale": bool(reasons), "stale_reasons": reasons, **({"error": status["error"]} if status.get("error") else {})}

    def refresh(self, season=2026):
        season = int(season)
        if not 1999 <= season <= 2100:
            raise ValueError("Invalid NFL season")
        target = self.path / f"{season}-opportunities.json"
        status = self.path / f"{season}-refresh-status.json"
        pbp, schedule = self.advanced / f"{season}-pbp.csv.gz", self.history / f"{season}-schedules.csv"
        try:
            sources = [fingerprint(pbp), fingerprint(schedule)]
            signature = {"pbp_sha256": sources[0]["sha256"], "schedule_sha256": sources[1]["sha256"],
                         "code_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
            previous = read_json(target)
            if previous.get("input_signature") == signature:
                atomic(status, json.dumps({"available": True, "stale": False}).encode())
                return {"data": {"season": season, "regenerated": False, "audit": previous["audit"]}, "meta": self._meta(previous, season)}
            with schedule.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if not SCHEDULE_REQUIRED.issubset(reader.fieldnames or []):
                    raise ValueError("Schedule schema is missing required opportunity fields")
                games = {g["game_id"]: g for g in reader if g.get("season") == str(season)}
            with gzip.open(pbp, "rt", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if not REQUIRED.issubset(reader.fieldnames or []):
                    raise ValueError("PBP schema is missing required opportunity fields")
                result = aggregate(reader, games)
            if any(fingerprint(path)["sha256"] != sources[i]["sha256"] for i, path in enumerate((pbp, schedule))):
                raise ValueError("Source changed during aggregation; retry after its refresh completes")
            for i, metadata_path in enumerate((Path(str(pbp) + ".json"), self.history / f"{season}-schedules.json")):
                metadata = read_json(metadata_path)
                sources[i].update({k: metadata.get(k) for k in ("url", "fetched_at", "last_modified")})
            result.update(schema_version=1, season=season, generated_at=datetime.now(timezone.utc).isoformat(),
                          sources=sources, input_signature=signature, definitions=DEFINITIONS, sample_caveat=SAMPLE_CAVEAT)
            atomic(target, json.dumps(result, separators=(",", ":"), allow_nan=False).encode())
            atomic(status, json.dumps({"available": True, "stale": False}).encode())
            return {"data": {"season": season, "regenerated": True, "audit": result["audit"]},
                    "meta": self._meta(result, season)}
        except (OSError, ValueError, KeyError, EOFError, csv.Error, zlib.error) as exc:
            meta = {"available": target.exists(), "stale": True, "source": "nflverse cached play-by-play",
                    "error": f"Cached opportunity build failed ({type(exc).__name__}): {exc}"}
            atomic(status, json.dumps(meta).encode())
            return {"data": {"season": season, "regenerated": False}, "meta": self._meta(read_json(target), season)}

    def player(self, gsis_id, season, before, window=5):
        if not identity(gsis_id):
            raise ValueError("A valid GSIS player ID is required")
        cutoff = day(before)
        if cutoff is None or not isinstance(window, int) or isinstance(window, bool) or not 1 <= window <= 20:
            raise ValueError("A cutoff and a window of one to twenty games are required")
        season = int(season)
        stored = read_json(self.path / f"{season}-opportunities.json")
        data = {"player_id": gsis_id, "season": season, "before": str(before), "window": window,
                "rows": [], "summary": {}, "pooled_shares": {}, "n_games": 0, "notice": SAMPLE_CAVEAT,
                "definitions": stored.get("definitions", DEFINITIONS)}
        if not stored:
            return {"data": data, "meta": {**self._meta(stored, season), "notice": "Build cached opportunity context for this season first."}}
        rows = [r for r in stored["player_games"] if r["player_id"] == gsis_id and day(r["date"]) < cutoff]
        rows.sort(key=lambda r: (r["date"], r["game_id"]), reverse=True)
        rows = rows[:window]
        data.update(rows=rows, n_games=len(rows))
        for field in COUNTS:
            values = [r["counts"][field] for r in rows if r["counts"].get(field) is not None]
            data["summary"][field] = {"total": sum(values) if values else None, "mean": statistics.fmean(values) if values else None, "games": len(values)}
        for name, field in SHARE_FIELDS.items():
            pairs = [(r["counts"][field], r["team_counts"][field]) for r in rows if r["counts"][field] is not None and r["team_counts"][field] is not None]
            numerator, denominator = sum(v for v, _ in pairs), sum(v for _, v in pairs)
            data["pooled_shares"][name] = {"value": numerator / denominator if denominator else None,
                                            "numerator": numerator if pairs else None, "denominator": denominator if pairs else None, "games": len(pairs)}
        missing = {field: sum(r["team_counts"][field] for r in rows) for field in ("pass_attempts_without_named_receiver", "carries_without_named_rusher", "targets_unknown_yardline", "carries_unknown_yardline")}
        data["team_missingness"] = missing
        data["missing_id_warning"] = ("Some team pass attempts have no named receiver or carries have no named rusher; identified-opportunity shares do not establish complete opportunity coverage."
                                      if any(missing[field] for field in ("pass_attempts_without_named_receiver", "carries_without_named_rusher")) else None)
        return {"data": data, "meta": self._meta(stored, season)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--season", type=int, default=2026)
    args = parser.parse_args()
    print(json.dumps(OpportunityStore().refresh(args.season), indent=2))
