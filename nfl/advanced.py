"""Auditable play-by-play and Next Gen context, using earlier completed games."""
from __future__ import annotations
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timezone
import gzip
import hashlib
import io
import inspect
import json
import math
from pathlib import Path
import tempfile
import urllib.request

from nfl.model import game_day

BASE = "https://github.com/nflverse/nflverse-data/releases/download"
NGS_FIELDS = {
    "passing": ["avg_time_to_throw", "avg_intended_air_yards", "aggressiveness", "expected_completion_percentage", "completion_percentage_above_expectation"],
    "receiving": ["avg_cushion", "avg_separation", "avg_intended_air_yards", "catch_percentage", "avg_yac", "avg_yac_above_expectation"],
    "rushing": ["percent_attempts_gte_eight_defenders", "avg_time_to_los", "avg_rush_yards", "rush_yards_over_expected_per_att", "rush_pct_over_expected"],
}


def numeric(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError):
        return None


def team_key(team):
    return {"LAR": "LA", "JAC": "JAX", "WSH": "WAS", "OAK": "LV", "SD": "LAC"}.get(team, team)


def atomic(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(content)
        temporary = Path(tmp.name)
    temporary.replace(path)


def aggregate_plays(rows, schedules):
    """Aggregate scrimmage plays excluding no-plays, spikes, kneels and conversions.

    Sacks are dropbacks. QB scrambles remain dropbacks in EPA/pass-rate context.
    No opponent/result feature from a target game is used by before() readers.
    """
    groups = defaultdict(lambda: defaultdict(float))
    seen = set()
    for row in rows:
        game = schedules.get(row.get("game_id"))
        if not game or game.get("game_type") != "REG" or numeric(game.get("home_score")) is None or numeric(game.get("away_score")) is None:
            continue
        offense, defense = team_key(row.get("posteam")), team_key(row.get("defteam"))
        if not offense or not defense or row.get("play_type") not in ("pass", "run"):
            continue
        if any(numeric(row.get(key)) == 1 for key in ("no_play", "qb_kneel", "qb_spike", "two_point_attempt")):
            continue
        ident = (row.get("game_id"), row.get("play_id"))
        if ident in seen:
            continue
        seen.add(ident)
        g = groups[(row["game_id"], offense, defense)]
        g["plays"] += 1
        dropback = numeric(row.get("qb_dropback")) == 1 or row.get("play_type") == "pass"
        g["dropbacks"] += dropback
        g["sacks"] += numeric(row.get("sack")) == 1
        epa = numeric(row.get("epa"))
        if epa is not None:
            g["epa_sum"] += epa
            g["epa_n"] += 1
            g["successes"] += epa > 0
            kind = "pass" if dropback else "rush"
            g[kind + "_epa_sum"] += epa
            g[kind + "_epa_n"] += 1
        yards = numeric(row.get("yards_gained"))
        if yards is not None:
            g["yards_n"] += 1
            g["explosives"] += yards >= (20 if dropback else 10)
        diff, quarter = numeric(row.get("score_differential")), numeric(row.get("qtr"))
        neutral = diff is not None and abs(diff) <= 7 and quarter is not None and 1 <= quarter <= 3
        if neutral:
            g["neutral_plays"] += 1
            g["neutral_dropbacks"] += dropback
        poe = numeric(row.get("pass_oe"))
        if poe is not None:
            g["pass_oe_sum"] += poe
            g["pass_oe_n"] += 1
    result = []
    normalized = {}
    for key, g in groups.items():
        def ratio(a, b):
            return g[a] / g[b] if g[b] else None
        normalized[key] = {
            "plays": int(g["plays"]), "dropbacks": int(g["dropbacks"]),
            "epa_per_play": ratio("epa_sum", "epa_n"), "epa_sample": int(g["epa_n"]),
            "success_rate": ratio("successes", "epa_n"),
            "pass_epa_per_play": ratio("pass_epa_sum", "pass_epa_n"), "pass_epa_sample": int(g["pass_epa_n"]),
            "rush_epa_per_play": ratio("rush_epa_sum", "rush_epa_n"), "rush_epa_sample": int(g["rush_epa_n"]),
            "neutral_pass_rate": ratio("neutral_dropbacks", "neutral_plays"), "neutral_plays": int(g["neutral_plays"]),
            "pass_over_expectation": ratio("pass_oe_sum", "pass_oe_n"), "pass_oe_sample": int(g["pass_oe_n"]),
            "sack_rate": ratio("sacks", "dropbacks"), "explosive_rate": ratio("explosives", "yards_n"),
        }
    for (game_id, offense, defense), stats in normalized.items():
        game = schedules[game_id]
        result.append({"game_id": game_id, "date": game["gameday"], "season": int(game["season"]), "week": int(game["week"]),
                       "team": offense, "opponent": defense, "offense": stats,
                       "defense": normalized.get((game_id, defense, offense), {})})
    return sorted(result, key=lambda row: (row["date"], row["game_id"], row["team"]))


def prior_games(rows, team, before, window=5):
    cutoff = game_day(before)
    if not cutoff:
        raise ValueError("A valid cutoff date is required")
    return sorted([r for r in rows if r["team"] == team_key(team) and game_day(r["date"]) and game_day(r["date"]) < cutoff], key=lambda r: r["date"], reverse=True)[:window]


class AdvancedStore:
    def __init__(self, directory, history_dir=None):
        self.path = Path(directory)
        self.path.mkdir(parents=True, exist_ok=True)
        self.history_dir = Path(history_dir) if history_dir else self.path.parent / "nfl-history"

    def _download(self, name, url, required, force=False):
        target = self.path / name
        meta_path = self.path / (name + ".json")
        old = json.loads(meta_path.read_text()) if meta_path.exists() else {}
        if target.exists() and not force and old.get("fetched_at") and not old.get("error"):
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(old["fetched_at"])).total_seconds()
            if age < 6 * 3600:
                return old
        meta = {**old, "source": "nflverse", "url": url}
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "NFLResearchLocal/0.2"}), timeout=45) as response:
                raw = response.read(100_000_001)
                if len(raw) > 100_000_000:
                    raise ValueError("Download exceeds 100MB limit")
                modified = response.headers.get("Last-Modified")
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
                decoded = io.TextIOWrapper(stream, encoding="utf-8-sig")
                reader = csv.DictReader(decoded)
                if not required.issubset(reader.fieldnames or []):
                    raise ValueError("Source schema changed")
                # Validate the whole gzip stream/CRC before replacing a good cache.
                total = 0
                while chunk := decoded.read(1024 * 1024):
                    total += len(chunk)
                    if total > 900_000_000:
                        raise ValueError("Expanded source exceeds limit")
            atomic(target, raw)
            meta = {"source": "nflverse", "url": url, "fetched_at": datetime.now(timezone.utc).isoformat(),
                    "last_modified": modified, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw), "available": True}
        except Exception as exc:
            meta.update(error=f"Source unavailable or invalid ({type(exc).__name__})", available=target.exists(), stale=True)
        atomic(meta_path, json.dumps(meta, indent=2).encode())
        return meta

    def _schedule(self, season):
        path = self.history_dir / f"{season}-schedules.csv"
        if not path.exists():
            return {}
        with path.open(newline="") as f:
            return {row["game_id"]: row for row in csv.DictReader(f) if row.get("season") == str(season)}

    def refresh(self, season, force=False, skip_unchanged=False):
        season = int(season)
        if not 1999 <= season <= datetime.now().year + 1:
            raise ValueError("Invalid NFL season")
        jobs = [(f"{season}-pbp.csv.gz", f"{BASE}/pbp/play_by_play_{season}.csv.gz", {"game_id", "posteam", "defteam", "epa"})]
        jobs += [(f"ngs_{kind}.csv.gz", f"{BASE}/nextgen_stats/ngs_{kind}.csv.gz", {"season", "week", "player_gsis_id"}) for kind in NGS_FIELDS]
        with ThreadPoolExecutor(max_workers=4) as pool:
            metadata = list(pool.map(lambda item: self._download(*item, force=force), jobs))
        pbp_path = self.path / f"{season}-pbp.csv.gz"
        regenerated = False
        if pbp_path.exists():
            schedule_path = self.history_dir / f"{season}-schedules.csv"
            signature = {"pbp_sha256": hashlib.sha256(pbp_path.read_bytes()).hexdigest(),
                         "schedule_sha256": hashlib.sha256(schedule_path.read_bytes()).hexdigest() if schedule_path.exists() else None,
                         "aggregation_sha256": hashlib.sha256("\n".join(inspect.getsource(fn) for fn in (numeric, team_key, aggregate_plays)).encode()).hexdigest()}
            target = self.path / f"{season}-team-games.json"
            try:
                previous = json.loads(target.read_text())
            except (OSError, ValueError):
                previous = {}
            if not skip_unchanged or previous.get("input_signature") != signature:
                with gzip.open(pbp_path, "rt", encoding="utf-8-sig", newline="") as stream:
                    games = aggregate_plays(csv.DictReader(stream), self._schedule(season))
                output = {"rows": games, "source": metadata[0], "generated_at": datetime.now(timezone.utc).isoformat(),
                          "input_signature": signature,
                          "definitions": "Scrimmage plays excluding spikes, kneels, no-plays and two-point conversions. Dropbacks include sacks and scrambles. Neutral = score margin within 7 in quarters 1-3. Explosive = 20+ yards on dropbacks or 10+ on runs."}
                atomic(target, json.dumps(output, allow_nan=False).encode())
                regenerated = True
        return {"data": {"season": season, "sources": metadata, "derived_regenerated": regenerated},
                "meta": {"stale": any(x.get("stale") for x in metadata)}}

    def team(self, team, season, before, window=5):
        path = self.path / f"{int(season)}-team-games.json"
        if not path.exists():
            return {"data": {"games": [], "summary": {}, "notice": "Sync advanced season data to add play-by-play context."}, "meta": {"source": "nflverse", "available": False}}
        source = json.loads(path.read_text())
        rows = prior_games(source["rows"], team, before, window)
        summary = {}
        for side in ("offense", "defense"):
            summary[side] = {}
            for field in ("plays", "dropbacks", "epa_per_play", "success_rate", "pass_epa_per_play", "rush_epa_per_play", "neutral_pass_rate", "pass_over_expectation", "sack_rate", "explosive_rate"):
                values = [r[side][field] for r in rows if r.get(side, {}).get(field) is not None]
                summary[side][field] = {"mean": sum(values) / len(values) if values else None, "games": len(values)}
        return {"data": {"games": rows, "summary": summary, "definitions": source["definitions"],
                         "notice": "Means of game-level rates, not opponent-adjusted rankings. Strictly earlier completed games; later stat corrections may be included."},
                "meta": source["source"]}

    def player(self, gsis_id, season, before):
        cutoff = game_day(before)
        if not cutoff:
            raise ValueError("Invalid cutoff")
        schedule = self._schedule(season)
        lookup = defaultdict(list)
        for game in schedule.values():
            if game.get("game_type") != "REG" or numeric(game.get("home_score")) is None or numeric(game.get("away_score")) is None:
                continue
            for team in (game["home_team"], game["away_team"]):
                lookup[(int(game["week"]), team_key(team))].append(game)
        result = {"data": {"player_id": gsis_id, "kinds": {}, "notice": "Next Gen Stats has minimum-opportunity thresholds. Missing weeks are unknown, not zeros. Week-0 season aggregates are excluded."}, "meta": {"source": "NFL Next Gen Stats via nflverse", "sources": []}}
        for kind, fields in NGS_FIELDS.items():
            path = self.path / f"ngs_{kind}.csv.gz"
            meta_path = self.path / (path.name + ".json")
            if not path.exists():
                continue
            result["meta"]["sources"].append(json.loads(meta_path.read_text()) if meta_path.exists() else {})
            rows = []
            with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as stream:
                for row in csv.DictReader(stream):
                    if row.get("player_gsis_id") != gsis_id or row.get("season") != str(season) or row.get("season_type") != "REG":
                        continue
                    week = int(row.get("week", "0"))
                    matches = lookup.get((week, team_key(row.get("team_abbr"))), [])
                    if week == 0 or len(matches) != 1 or not game_day(matches[0]["gameday"]) < cutoff:
                        continue
                    rows.append({"date": matches[0]["gameday"], "week": week, "game_id": matches[0]["game_id"],
                                 "stats": {field: numeric(row.get(field)) for field in fields}})
            rows.sort(key=lambda r: r["date"], reverse=True)
            if rows:
                summary = {}
                for field in fields:
                    values = [r["stats"][field] for r in rows[:5] if r["stats"][field] is not None]
                    summary[field] = {"mean": sum(values) / len(values) if values else None, "games": len(values)}
                result["data"]["kinds"][kind] = {"rows": rows, "summary": summary, "aggregation": "Unweighted mean of last five available weekly metrics; eligibility thresholds can omit weeks."}
        return result
