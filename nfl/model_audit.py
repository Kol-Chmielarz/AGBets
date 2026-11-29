"""Census of positive-snap appearances omitted by a recorded-stat-row backtest.

This module counts missing outcomes. It never imputes them or uses target-game
snaps as predictive features. Eligibility mirrors the model's prior-only rules.
"""
from __future__ import annotations

import csv
import hashlib
import json
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from nfl.model import SPECS, _eligible, game_day, load_history, num


def audit_participation_rows(history_rows, appearances, seasons):
    """Pure audit over normalized player stats and identified snap appearances."""
    reports = {}
    for season in seasons:
        reports[str(season)] = {
            "mapped_offensive_appearances": 0, "missing_stat_appearances": 0,
            "by_position": {}, "eligible_missing_by_market": {m: 0 for m in SPECS},
            "eligible_recorded_by_market": {m: 0 for m in SPECS},
            "eligible_missing_examples": [],
        }
    recorded = {(r["player_id"], r["event_id"]) for r in history_rows}
    rows_by_day, appearances_by_day = defaultdict(list), defaultdict(list)
    for row in history_rows:
        day = game_day(row.get("date"))
        if day:
            rows_by_day[day].append(row)
    seen = set()
    for row in appearances:
        key = (row["player_id"], row["event_id"])
        day = game_day(row.get("date"))
        if day is None or key in seen or str(row["season"]) not in reports:
            continue
        seen.add(key)
        appearances_by_day[day].append(row)
    histories = defaultdict(list)
    for day in sorted(set(rows_by_day) | set(appearances_by_day)):
        for row in appearances_by_day[day]:
            report = reports[str(row["season"])]
            missing = (row["player_id"], row["event_id"]) not in recorded
            position = str(row.get("position") or "unknown")
            position_counts = report["by_position"].setdefault(position, {"mapped_offensive_appearances": 0, "missing_stat_appearances": 0})
            report["mapped_offensive_appearances"] += 1
            position_counts["mapped_offensive_appearances"] += 1
            if missing:
                report["missing_stat_appearances"] += 1
                position_counts["missing_stat_appearances"] += 1
            past = [r for r in histories[row["player_id"]] if game_day(r["date"]) >= day - timedelta(days=550)]
            eligible_markets = []
            for market in SPECS:
                relevant = [r for r in past if num(r.get("stats", {}).get(market)) is not None]
                eligible, _ = _eligible(relevant, market)
                if eligible:
                    count_key = "eligible_missing_by_market" if missing else "eligible_recorded_by_market"
                    report[count_key][market] += 1
                    if missing:
                        eligible_markets.append(market)
            if eligible_markets and len(report["eligible_missing_examples"]) < 12:
                report["eligible_missing_examples"].append({
                    "player_id": row["player_id"], "name": row.get("name"), "date": row["date"],
                    "event_id": row["event_id"], "offense_snaps": row.get("offense_snaps"),
                    "markets": eligible_markets,
                })
        # Every audit decision on this day precedes every same-day result update.
        for row in rows_by_day[day]:
            histories[row["player_id"]].append(row)
    return reports


def participation_audit(directory, seasons=(2024, 2025, 2026), as_of=None):
    """Audit local files only. Counts cannot supply the omitted stat outcomes."""
    directory = Path(directory)
    cutoff = game_day(as_of) if as_of else datetime.now(ZoneInfo("America/New_York")).date()
    if cutoff is None:
        raise ValueError("Invalid participation-audit cutoff")
    history, history_sources, _ = load_history(directory, seasons=seasons, as_of=cutoff)
    sources = [source for source in history_sources if source["dataset"] == "player_stats"]
    appearances, exclusions = [], {}
    for season in seasons:
        tables = {}
        exclusions[str(season)] = defaultdict(int)
        for dataset in ("snap_counts", "rosters", "schedules"):
            path = directory / f"{season}-{dataset}.csv"
            content = path.read_bytes()
            try:
                metadata = json.loads(path.with_suffix(".json").read_text())
            except (OSError, ValueError):
                metadata = {}
            sources.append({
                "path": str(path.resolve()), "season": season, "dataset": dataset,
                "sha256": hashlib.sha256(content).hexdigest(), "bytes": len(content),
                "source_url": metadata.get("url"), "fetched_at": metadata.get("fetched_at"),
                "last_modified": metadata.get("last_modified"),
            })
            with path.open(encoding="utf-8-sig", newline="") as stream:
                tables[dataset] = list(csv.DictReader(stream))
        mapping = defaultdict(set)
        for row in tables["rosters"]:
            if row.get("season") == str(season) and row.get("pfr_id") and row.get("gsis_id"):
                mapping[row["pfr_id"]].add(row["gsis_id"])
        schedules = {r["game_id"]: r for r in tables["schedules"] if r.get("season") == str(season) and r.get("game_type") == "REG"}
        for row in tables["snap_counts"]:
            if row.get("season") != str(season) or row.get("game_type") != "REG":
                continue
            if (num(row.get("offense_snaps")) or 0) <= 0:
                continue
            game = schedules.get(row.get("game_id"))
            day = game_day(game.get("gameday")) if game else None
            if not game or day is None or day > cutoff or num(game.get("home_score")) is None or num(game.get("away_score")) is None:
                exclusions[str(season)]["missing_or_unfinished_schedule"] += 1
                continue
            identifiers = mapping.get(row.get("pfr_player_id"), set())
            if len(identifiers) != 1:
                exclusions[str(season)]["missing_or_ambiguous_player_mapping"] += 1
                continue
            appearances.append({
                "player_id": next(iter(identifiers)), "event_id": row["game_id"],
                "date": day.isoformat(), "season": season, "position": row.get("position"),
                "name": row.get("player"), "offense_snaps": num(row.get("offense_snaps")),
            })
    reports = audit_participation_rows(history, appearances, seasons)
    for season, counts in exclusions.items():
        reports[season]["excluded_appearances"] = dict(counts)
    return {
        "seasons": reports, "sources": sources, "as_of": cutoff.isoformat(),
        "limitations": [
            "Counts cover unambiguously mapped, positive-offensive-snap appearances; unknown mappings, zero snaps and inactive players are excluded.",
            "Eligible omissions use the model's exact prior recorded-stat workload rules. Missing outcomes are counted, never assumed to be zero.",
            "Even eligibility histories may omit earlier statless appearances. These counts identify selection risk rather than correct it.",
            "The recorded-stat cohort does not represent every sportsbook-listed prop. Target-game snaps are used only to audit outcome coverage, never to generate a forecast.",
        ],
    }
