"""Explicitly downloaded nflverse data for usage research (not an in-play feed)."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import tempfile
import threading
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from zoneinfo import ZoneInfo


BASE_URL = "https://github.com/nflverse/nflverse-data/releases/download"
DATASETS = {
    "player_stats": ("stats_player/stats_player_week_{season}.csv", {"player_id", "game_id", "team", "season"}, 8 * 3600),
    "snap_counts": ("snap_counts/snap_counts_{season}.csv", {"pfr_player_id", "game_id", "offense_snaps"}, 6 * 3600),
    "rosters": ("rosters/roster_{season}.csv", {"espn_id", "gsis_id", "pfr_id", "team"}, 24 * 3600),
    "schedules": ("schedules/games.csv", {"game_id", "season", "gameday", "home_team", "away_team"}, 6 * 3600),
}
STAT_FIELDS = {
    "completions": "completions", "attempts": "passing_attempts",
    "passing_yards": "passing_yards", "passing_tds": "passing_tds",
    "passing_interceptions": "interceptions", "carries": "rushing_attempts",
    "rushing_yards": "rushing_yards", "rushing_tds": "rushing_tds",
    "receptions": "receptions", "targets": "targets",
    "receiving_yards": "receiving_yards", "receiving_tds": "receiving_tds",
    "passing_epa": "passing_epa", "passing_cpoe": "passing_cpoe",
    "rushing_epa": "rushing_epa", "receiving_epa": "receiving_epa",
    "receiving_air_yards": "receiving_air_yards",
    "receiving_yards_after_catch": "receiving_yards_after_catch",
}


def _now():
    return datetime.now(timezone.utc).isoformat()


def _season(value):
    if isinstance(value, bool) or not re.fullmatch(r"\d{4}", str(value)):
        raise ValueError("Season must be a four-digit NFL season year.")
    value = int(value)
    if not 1999 <= value <= datetime.now(timezone.utc).year + 1:
        raise ValueError("Season is outside the supported range.")
    return value


def _number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


def _name(value):
    value = unicodedata.normalize("NFKD", str(value or ""))
    return "".join(ch for ch in value.casefold() if ch.isalnum())


def _team(value):
    value = str(value or "").upper()
    return {"LAR": "LA", "JAC": "JAX", "WSH": "WAS"}.get(value, value)


def _id(value):
    value = str(value or "").strip()
    return value[:-2] if value.endswith(".0") else value


def _cutoff_date(value):
    """Use the Eastern calendar day; date-only game logs lack kickoff time."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, datetime):
            stamp = value
        elif isinstance(value, date):
            return value.isoformat()
        else:
            stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        eastern = ZoneInfo("America/New_York")
        stamp = stamp.replace(tzinfo=eastern) if stamp.tzinfo is None else stamp.astimezone(eastern)
        return stamp.date().isoformat()
    except (ValueError, TypeError, OverflowError) as exc:
        raise ValueError("History cutoff must be an ISO date or datetime.") from exc


class HistoryStore:
    """Disk-backed downloads. Only refresh() performs network requests.

    Public results are {data, meta}. Data files and metadata are individually
    replaced atomically. Raw snapshots are research inputs, not point-in-time
    backtest snapshots; later stat corrections can change them.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        self._tables = {}
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()

    def _paths(self, dataset, season):
        stem = f"{season}-{dataset}"
        return self.path / f"{stem}.csv", self.path / f"{stem}.json"

    def _metadata(self, dataset, season):
        csv_path, metadata_path = self._paths(dataset, season)
        try:
            metadata = json.loads(metadata_path.read_text())
        except (OSError, ValueError):
            metadata = {}
        fetched = metadata.get("fetched_at")
        age = None
        if fetched:
            try:
                age = max(0, (datetime.now(timezone.utc) - datetime.fromisoformat(fetched)).total_seconds())
            except (ValueError, TypeError):
                pass
        available = csv_path.is_file() and bool(metadata.get("fetched_at"))
        source_age = None
        if metadata.get("last_modified"):
            try:
                source_age = max(0, (datetime.now(timezone.utc) - parsedate_to_datetime(metadata["last_modified"])).total_seconds())
            except (ValueError, TypeError, OverflowError):
                pass
        metadata.update({
            "dataset": dataset, "season": season, "available": available,
            "age_seconds": round(age) if age is not None else None,
            "source_age_seconds": round(source_age) if source_age is not None else None,
            "stale": bool(metadata.get("error")) or not available or age is None or age > DATASETS[dataset][2] or (source_age is not None and source_age > DATASETS[dataset][2]),
            "source": "nflverse", "url": f"{BASE_URL}/{DATASETS[dataset][0].format(season=season)}",
            "refresh_interval_seconds": DATASETS[dataset][2],
        })
        return metadata

    @staticmethod
    def _write_atomic(path, content):
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=path.name + ".", delete=False) as handle:
                temp_path = Path(handle.name)
                handle.write(content)
            os.replace(temp_path, path)
        finally:
            if temp_path and temp_path.exists():
                temp_path.unlink()

    def _download(self, dataset, season):
        url = f"{BASE_URL}/{DATASETS[dataset][0].format(season=season)}"
        csv_path, metadata_path = self._paths(dataset, season)
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "NFLResearch/0.1 (personal research)"})
            with urllib.request.urlopen(request, timeout=30) as response:
                content = response.read(24 * 1024 * 1024 + 1)
                last_modified = response.headers.get("Last-Modified")
            if len(content) > 24 * 1024 * 1024:
                raise ValueError("Source exceeded 24 MB download limit.")
            reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")))
            if not DATASETS[dataset][1].issubset(set(reader.fieldnames or [])):
                raise ValueError("Source columns changed; cached data was preserved.")
            rows = list(reader)
            season_rows = [r for r in rows if str(r.get("season")) == str(season)]
            if not season_rows:
                raise ValueError("Source has no rows for the requested season.")
            weeks = [int(r["week"]) for r in season_rows if str(r.get("week", "")).isdigit()]
            completed_dates = [r["gameday"] for r in season_rows if r.get("gameday") and _number(r.get("home_score")) is not None]
            metadata = {
                "source": "nflverse", "url": url, "fetched_at": _now(),
                "last_modified": last_modified, "bytes": len(content),
                "sha256": hashlib.sha256(content).hexdigest(), "rows": len(season_rows),
                "latest_week": max(weeks) if weeks else None,
                "latest_completed_date": max(completed_dates) if completed_dates else None,
            }
            self._write_atomic(csv_path, content)
            self._write_atomic(metadata_path, json.dumps(metadata, indent=2).encode())
            with self._lock:
                self._tables.pop((dataset, season), None)
        except Exception as exc:
            metadata = self._metadata(dataset, season)
            metadata.update({"error": f"{type(exc).__name__}: {exc}", "attempted_at": _now(), "stale": True})
            self._write_atomic(metadata_path, json.dumps(metadata, indent=2).encode())
        return self._metadata(dataset, season)

    def status(self, season=None):
        if season is not None:
            seasons = [_season(season)]
        else:
            seasons = sorted({int(p.name.split("-", 1)[0]) for p in self.path.glob("[0-9][0-9][0-9][0-9]-*.json")}, reverse=True)
        datasets = [self._metadata(name, year) for year in seasons for name in DATASETS]
        return {"data": {"seasons": seasons, "datasets": datasets, "downloaded": any(x["available"] for x in datasets)},
                "meta": {"source": "nflverse", "checked_at": _now(), "live": False,
                         "notice": "Optional local history. Downloads happen only when requested; these data are not live game stats."}}

    def refresh(self, season):
        season = _season(season)
        if not self._refresh_lock.acquire(blocking=False):
            result = self.status(season)
            result["data"]["refreshing"] = True
            return result
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(lambda dataset: self._download(dataset, season), DATASETS))
            return self.status(season)
        finally:
            self._refresh_lock.release()

    def _read(self, dataset, season):
        path, _ = self._paths(dataset, season)
        try:
            stat = path.stat()
        except OSError:
            return []
        version = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            cached = self._tables.get((dataset, season))
            if cached and cached[0] == version:
                return cached[1]
            try:
                with path.open(encoding="utf-8-sig", newline="") as handle:
                    rows = [row for row in csv.DictReader(handle) if str(row.get("season")) == str(season)]
            except (OSError, UnicodeError, csv.Error):
                return []
            self._tables[(dataset, season)] = (version, rows)
            return rows

    def player(self, athlete_id, name, team, season, before=None):
        season = _season(season)
        cutoff = _cutoff_date(before)
        team = _team(team)
        datasets = [self._metadata(dataset, season) for dataset in DATASETS]
        data = {"athlete_id": str(athlete_id), "name": name, "team": team, "season": season,
                "match_method": None, "rows": [], "summary": {}, "notes": [],
                "before_date_et": cutoff}
        result = {"data": data, "meta": {"source": "nflverse", "live": False,
                  "available": all(x["available"] for x in datasets),
                  "stale": any(x["stale"] for x in datasets), "datasets": datasets}}
        if cutoff:
            data["notes"].append(f"History includes only games dated before {cutoff} in America/New_York; same-day and undated games are excluded because kickoff times are unavailable in these rows.")
        stats = list(self._read("player_stats", season))
        overlay_path = self.path.parent / "nfl-reconciliation" / "overlay.json"
        recovered = []
        if overlay_path.exists():
            try:
                overlay = json.loads(overlay_path.read_text())
                known = {(r.get("player_id"), r.get("game_id")) for r in stats}
                for r in overlay.get("rows", []):
                    key = (r.get("player_id"), r.get("event_id"))
                    proof = r.get("reconciliation", {})
                    if r.get("season") != season or key in known or not r.get("completed") or not proof.get("response_sha256") or proof.get("zero_inference") is not False:
                        continue
                    values = {raw: r.get("stats", {}).get(normalized) for raw, normalized in STAT_FIELDS.items()}
                    values.update(player_id=r["player_id"], game_id=r["event_id"], player_display_name=r.get("name"),
                                  season=str(season), season_type="REG", week=r.get("week"), team=r.get("team"),
                                  opponent_team=r.get("opponent"), _reconciliation=proof,
                                  _verified_snaps=r.get("offense_snaps"), _verified_snap_pct=r.get("offense_snap_pct"))
                    recovered.append(values)
                    known.add(key)
                stats.extend(recovered)
                result["meta"]["reconciliation"] = {"generated_at": overlay.get("generated_at"), "source": "Verified explicit ESPN game-log outcomes", "added_season_rows": len(recovered)}
            except (OSError, ValueError, TypeError, KeyError):
                data["notes"].append("The verified-outcome overlay could not be read; original season data is retained.")
        if not stats:
            data["notes"].append("Download season history to add snap counts and opportunity shares.")
            return result
        rosters = self._read("rosters", season)
        identities = [r for r in rosters if _id(r.get("espn_id")) == _id(athlete_id) and _id(athlete_id)]
        gsis_ids = {r["gsis_id"] for r in identities if r.get("gsis_id")}
        if len(gsis_ids) > 1:
            data["notes"].append("The source maps this ESPN ID to several players; history is withheld.")
            return result
        if len(gsis_ids) == 1:
            chosen = next(iter(gsis_ids))
            data["match_method"] = "espn_id -> roster gsis_id"
            player_stats = [r for r in stats if r.get("player_id") == chosen]
        else:
            if not _name(name) or not team:
                data["notes"].append("A player ID mapping or an exact full name and team is required.")
                return result
            matches = [r for r in stats if _name(r.get("player_display_name")) == _name(name) and _team(r.get("team")) == team and r.get("player_id")]
            candidates = {r["player_id"] for r in matches}
            if len(candidates) != 1:
                data["notes"].append("No unambiguous player ID match. Name-only guesses are not used.")
                return result
            chosen = next(iter(candidates))
            identities = [r for r in rosters if r.get("gsis_id") == chosen]
            data["match_method"] = "exact normalized full name + team (unique GSIS ID)"
            data["notes"].append("ESPN ID mapping was unavailable; matched an exact full name and team to one player ID.")
            player_stats = [r for r in stats if r.get("player_id") == chosen]
        data["gsis_id"] = chosen
        pfr_ids = {r["pfr_id"] for r in identities if r.get("pfr_id")}
        snaps = self._read("snap_counts", season)
        if len(pfr_ids) == 1:
            player_snaps = [r for r in snaps if r.get("pfr_player_id") in pfr_ids]
        else:
            # Snap rows without a safe identifier are never inferred by fuzzy name.
            player_snaps = []
            data["notes"].append("PFR ID mapping is missing or ambiguous; snap counts are unavailable.")
        snaps_by_game = {}
        for row in player_snaps:
            snaps_by_game.setdefault(row.get("game_id"), []).append(row)
        schedules = {r["game_id"]: r for r in self._read("schedules", season)}
        carries_by_game_team = {}
        targets_by_game_team = {}
        for row in stats:
            key = (row.get("game_id"), _team(row.get("team")))
            carries = _number(row.get("carries"))
            if carries is not None:
                carries_by_game_team[key] = carries_by_game_team.get(key, 0) + carries
            targets = _number(row.get("targets"))
            if targets is not None:
                targets_by_game_team[key] = targets_by_game_team.get(key, 0) + targets
        seen = set()
        for row in player_stats:
            if row.get("season_type") != "REG":
                continue
            game_id = row.get("game_id")
            if not game_id or game_id in seen:
                continue
            seen.add(game_id)
            game = schedules.get(game_id, {})
            if cutoff and (not game.get("gameday") or game["gameday"] >= cutoff):
                continue
            # If a schedule is present, avoid using an incomplete game's partial stats.
            if game and (_number(game.get("home_score")) is None or _number(game.get("away_score")) is None):
                continue
            player_team = _team(row.get("team"))
            home_away = "home" if player_team == _team(game.get("home_team")) else "away" if game else None
            player_score = _number(game.get("home_score" if home_away == "home" else "away_score"))
            opponent_score = _number(game.get("away_score" if home_away == "home" else "home_score"))
            outcome = None
            if player_score is not None and opponent_score is not None:
                outcome = ("W" if player_score > opponent_score else "L" if player_score < opponent_score else "T") + f" {player_score}-{opponent_score}"
            snap_matches = snaps_by_game.get(game_id, [])
            snap = snap_matches[0] if len(snap_matches) == 1 else {}
            team_carries = carries_by_game_team.get((game_id, player_team))
            carries = _number(row.get("carries"))
            target_share = _number(row.get("target_share"))
            team_targets = targets_by_game_team.get((game_id, player_team))
            if target_share is None and row.get("_reconciliation") and _number(row.get("targets")) is not None and team_targets:
                target_share = _number(row["targets"]) / team_targets
            usage = {
                "offense_snaps": _number(snap.get("offense_snaps", row.get("_verified_snaps"))),
                "offense_snap_pct": _number(snap.get("offense_pct", row.get("_verified_snap_pct"))),
                "target_share": target_share,
                "air_yards_share": _number(row.get("air_yards_share")),
                "team_rush_share": carries / team_carries if carries is not None and team_carries else None,
            }
            values = {normalized: _number(row.get(raw)) for raw, normalized in STAT_FIELDS.items()}
            data["rows"].append({"date": game.get("gameday"), "event_id": game.get("espn"),
                                 "nflverse_game_id": game_id, "week": _number(row.get("week")),
                                 "season": season, "season_type": "REG", "team": player_team,
                                 "opponent": row.get("opponent_team"), "home_away": home_away,
                                 "result": outcome, "stats": values, "usage": usage,
                                 "reconciliation": row.get("_reconciliation")})
        data["rows"].sort(key=lambda row: (row.get("week") or 0, row.get("date") or ""), reverse=True)
        recent = data["rows"][:5]
        for field in ("offense_snaps", "offense_snap_pct", "target_share", "air_yards_share", "team_rush_share"):
            values = [row["usage"][field] for row in recent if row["usage"][field] is not None]
            data["summary"][field] = {"last5_average": round(sum(values) / len(values), 4) if values else None, "sample_size": len(values)}
        data["summary"]["games"] = len(data["rows"])
        data["summary"]["verified_recovered_games"] = sum(bool(r.get("reconciliation")) for r in data["rows"])
        if data["summary"]["verified_recovered_games"]:
            data["notes"].append(f"Includes {data['summary']['verified_recovered_games']} previously missing appearances recovered from explicit independent game-log outcomes. Original source rows were not overwritten.")
        data["summary"]["latest_week"] = data["rows"][0]["week"] if data["rows"] else None
        data["notes"].extend([
            "Regular-season games only. Missing usage values remain unknown; players with no stat row are not assigned zero.",
            "Shares and snap percentages are fractions (0.5 = 50%). Rush share includes all team carries, including QB carries and kneels.",
            "These are corrected historical stats, not an archived pregame information set. Do not use their latest values as past injury or lineup knowledge.",
        ])
        if any(row["team"] != team for row in data["rows"]):
            data["notes"].append("History includes this player's games for previous teams in this season; team is shown on every row.")
        return result
