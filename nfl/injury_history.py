"""Timestamp-gated NFL injury context and explicitly separate weekly proxies.

Network access happens only in refresh(). Historical features never use today's
ESPN injury list. A missing player report is not a claim that a player is healthy.
"""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import argparse
import csv
import copy
import hashlib
import html
from html.parser import HTMLParser
import io
import json
from pathlib import Path
import re
import unicodedata
import urllib.request
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
INJURY_URL = "https://github.com/nflverse/nflverse-data/releases/download/injuries/injuries_{season}.csv"
DICTIONARY = "https://nflreadr.nflverse.com/articles/dictionary_injuries.html"
TIMESTAMP_ISSUE = "https://github.com/nflverse/nflverse-rosters/issues/100"
POLICY = "https://www.nfl.com/news/2026-27-national-football-league-important-dates"
TEAMS = dict(zip(
    "CARDINALS FALCONS RAVENS BILLS PANTHERS BEARS BENGALS BROWNS COWBOYS BRONCOS LIONS PACKERS TEXANS COLTS JAGUARS CHIEFS RAIDERS CHARGERS RAMS DOLPHINS VIKINGS PATRIOTS SAINTS GIANTS JETS EAGLES STEELERS 49ERS SEAHAWKS BUCCANEERS TITANS COMMANDERS".split(),
    "ARI ATL BAL BUF CAR CHI CIN CLE DAL DEN DET GB HOU IND JAX KC LV LAC LA MIA MIN NE NO NYG NYJ PHI PIT SF SEA TB TEN WAS".split()))
GROUPS = {"qb": {"QB"}, "skill": {"RB", "HB", "FB", "WR", "TE"},
          "ol": {"C", "G", "T", "OT", "OG", "OL", "LT", "RT", "LG", "RG"},
          "defense": {"DL", "DE", "DT", "NT", "EDGE", "LB", "MLB", "ILB", "OLB", "CB", "DB", "S", "FS", "SS"}}
FEATURE_NAMES = ["injury_player_listed", "injury_player_out", "injury_player_doubtful", "injury_player_questionable",
                 "injury_practice_dnp", "injury_practice_limited", "injury_practice_full"] + [
    f"injury_{side}_{group}_{kind}" for side, groups in (("team", ("qb", "skill", "ol")), ("opponent", ("defense",)))
    for group in groups for kind in ("out", "uncertain")]


def stamp(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        # A date without a timezone is not a verified publication instant.
        return parsed if parsed.tzinfo is not None else None
    except (ValueError, TypeError):
        return None


def clean(value):
    value = unicodedata.normalize("NFKD", html.unescape(str(value or "")))
    return re.sub(r"\s+", " ", "".join(c for c in value if unicodedata.category(c) != "Cf")).strip()


def person_key(value):
    return "".join(c for c in clean(value).casefold() if c.isalnum())


def team_key(value):
    value = str(value or "").upper()
    return {"LAR": "LA", "JAC": "JAX", "WSH": "WAS"}.get(value, value)


def kickoff(game):
    try:
        return datetime.fromisoformat(f"{game['gameday']}T{game['gametime']}").replace(tzinfo=ZoneInfo("America/New_York"))
    except (KeyError, TypeError, ValueError):
        return None


class _ReportParser(HTMLParser):
    """Collect only official team headings followed by status-list items."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.team = None
        self.capture = None
        self.parts = []
        self.sections = {}
        self.ignored = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.ignored += 1
        if self.ignored:
            return
        if tag in ("h2", "h3", "li", "p") and self.capture is None:
            self.capture, self.parts = tag, []

    def handle_data(self, data):
        if self.capture and not self.ignored:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.ignored = max(0, self.ignored - 1)
            return
        if self.ignored or tag != self.capture:
            return
        text = clean(" ".join(self.parts))
        self.capture = None
        if tag in ("h2", "h3"):
            self.team = TEAMS.get(text.upper())
            if self.team:
                self.sections.setdefault(self.team, {"entries": [], "explicit_none": False, "parse_errors": []})
        elif self.team and tag in ("p", "li"):
            section = self.sections[self.team]
            if re.search(r"no injury (designations|designation)", text, re.I):
                section["explicit_none"] = True
                return
            match = re.match(r"(OUT|DOUBTFUL|QUESTIONABLE|QUESTIONBLE)\s*:\s*(.*)", text, re.I)
            if not match:
                return
            status = {"QUESTIONBLE": "Questionable"}.get(match[1].upper(), match[1].title())
            body = match[2]
            # Split at commas outside injury parentheses. Some official lists
            # omit an injury description for the first of two adjacent names.
            segments, part, depth = [], [], 0
            for char in body:
                if char == "(" and depth == 0:
                    depth = 1
                elif char == ")" and depth:
                    depth -= 1
                if char == "," and depth == 0:
                    segments.append("".join(part)); part = []
                else:
                    part.append(char)
            segments.append("".join(part))
            position = r"(EDGE|MLB|ILB|OLB|QB|RB|HB|FB|WR|TE|OL|OT|OG|LT|RT|LG|RG|DL|DE|DT|NT|LB|CB|DB|FS|SS|LS|C|G|T|S|K|P)"
            for segment in segments:
                segment = clean(segment).strip(" ,.;")
                segment = re.sub(r"^and\s+", "", segment)
                if not segment:
                    continue
                prefix = re.match(position + r"(?:/[A-Z]+)?\s+(.+)$", segment, re.I)
                pos, rest = (prefix[1].upper(), prefix[2]) if prefix else (None, segment)
                description = re.fullmatch(r"([^()]+?)(?:\s*\(([^)]*)\))?", rest)
                if not description or any(c in description[1] for c in ",<>:;"):
                    section["parse_errors"].append("Unparsed: " + segment)
                    continue
                section["entries"].append({"position": pos, "full_name": clean(description[1]),
                                            "report_status": status, "report_primary_injury": clean(description[2])})


def parse_official_report(content, url, season, week, roster):
    """Use the latest JSON-LD revision time, never the older publish date alone."""
    document = content.decode("utf-8", errors="replace") if isinstance(content, bytes) else content
    metadata = None
    for raw in re.findall(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', document, re.S | re.I):
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("@type") == "NewsArticle":
            metadata = entry
            break
    if not metadata:
        raise ValueError("No official article metadata")
    published = stamp(metadata.get("datePublished"))
    modified = stamp(metadata.get("dateModified"))
    if not published or not modified:
        raise ValueError("Missing timezone-aware publication or modification timestamp")
    observed = max(published, modified)
    if not (datetime(season, 8, 1, tzinfo=timezone.utc) <= published < datetime(season + 1, 3, 1, tzinfo=timezone.utc)):
        raise ValueError("Article belongs to a different season")
    if not re.search(rf"\bWeek\s+{week}\b", metadata.get("headline", ""), re.I):
        raise ValueError("Article week does not match requested week")
    parser = _ReportParser()
    parser.feed(document)
    if not parser.sections:
        raise ValueError("No team injury sections parsed")
    identities = defaultdict(set)
    identity_positions = defaultdict(set)
    for row in roster:
        if row.get("gsis_id"):
            if row.get("position"):
                identity_positions[row["gsis_id"]].add(row["position"].upper())
            full = clean(row.get("full_name"))
            suffix = re.search(r"\b(Jr\.?|Sr\.?|II|III|IV|V)$", full)
            aliases = [full, row.get("player_name")]
            for first in (row.get("first_name"), row.get("football_name")):
                if first and row.get("last_name"):
                    alias = first + " " + row["last_name"]
                    aliases.append(alias)
                    if suffix:
                        aliases.append(alias + " " + suffix[0])
            for name in aliases:
                if name:
                    identities[(team_key(row.get("team")), person_key(name))].add(row["gsis_id"])
    for team, section in parser.sections.items():
        for entry in section["entries"]:
            ids = identities.get((team, person_key(entry["full_name"])), set())
            entry["gsis_id"] = next(iter(ids)) if len(ids) == 1 else None
            entry["identity_verified"] = len(ids) == 1
            if entry["position"] is None:
                positions = identity_positions.get(entry["gsis_id"], set())
                entry["position"] = next(iter(positions)) if len(positions) == 1 else None
                if not entry["position"]:
                    section["parse_errors"].append("Position unavailable for " + entry["full_name"])
            entry["date_modified"] = observed.isoformat()
            entry["team"] = team
        section["complete"] = bool(section["entries"] or section["explicit_none"]) and not section["parse_errors"]
        section["identities_complete"] = all(e["identity_verified"] for e in section["entries"])
    return {"season": season, "week": week, "source": "NFL.com dated game-status report", "url": url,
            "headline": metadata.get("headline"), "published_at": published.isoformat(),
            "modified_at": modified.isoformat(), "reported_at": observed.isoformat(),
            "sections": parser.sections, "sha256": hashlib.sha256(document.encode()).hexdigest()}


class InjuryHistory:
    def __init__(self, path=None, history_dir=None):
        self.path = Path(path or ROOT / "data" / "nfl-injuries")
        self.history_dir = Path(history_dir or ROOT / "data" / "nfl-history")
        self.path.mkdir(parents=True, exist_ok=True)
        self._refresh()

    def _refresh(self):
        self.games, self.raw, self.official = {}, defaultdict(list), defaultdict(list)
        self.snapshots = defaultdict(list)
        self._team_cache, self._feature_cache = {}, {}
        for path in self.history_dir.glob("*-schedules.csv"):
            with path.open(newline="", encoding="utf-8-sig") as handle:
                for row in csv.DictReader(handle):
                    if row.get("game_type") == "REG":
                        self.games[row["game_id"]] = row
        for path in self.path.glob("*-injuries.csv"):
            with path.open(newline="", encoding="utf-8-sig") as handle:
                for row in csv.DictReader(handle):
                    if row.get("game_type", row.get("season_type")) == "REG":
                        self.raw[(int(row["season"]), int(row["week"]), team_key(row["team"]))].append(row)
        for path in (self.path / "official").glob("*.json"):
            try:
                report = json.loads(path.read_text())
                if "sections" in report:
                    self.official[(int(report["season"]), int(report["week"]))].append(report)
            except (ValueError, OSError, KeyError):
                continue
        known_reports = {r.get("sha256") for reports in self.official.values() for r in reports}
        for path in (self.path / "official_snapshots").glob("*.json"):
            try:
                report = json.loads(path.read_text())
                if report.get("sha256") not in known_reports and "sections" in report:
                    self.official[(int(report["season"]), int(report["week"]))].append(report)
                    known_reports.add(report.get("sha256"))
            except (ValueError, OSError, KeyError):
                continue
        for path in (self.path / "snapshots").glob("*.json"):
            try:
                metadata = json.loads(path.read_text())
                if not stamp(metadata.get("observed_at")):
                    continue
                with path.with_suffix(".csv").open(encoding="utf-8-sig", newline="") as handle:
                    grouped = defaultdict(list)
                    for row in csv.DictReader(handle):
                        if row.get("game_type", row.get("season_type")) == "REG":
                            grouped[(int(row["season"]), int(row["week"]), team_key(row["team"]))].append(row)
                for key, entries in grouped.items():
                    self.snapshots[key].append({"entries": entries, **metadata})
            except (ValueError, OSError, KeyError):
                continue

    @staticmethod
    def _write(path, content):
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(path.suffix + ".tmp")
        temp.write_bytes(content if isinstance(content, bytes) else json.dumps(content, indent=2).encode())
        temp.replace(path)

    def _download(self, url, target):
        request = urllib.request.Request(url, headers={"User-Agent": "NFLResearch/0.2 (personal research)"})
        with urllib.request.urlopen(request, timeout=25) as response:
            data = response.read(8_000_001)
            modified = response.headers.get("Last-Modified")
        if len(data) > 8_000_000:
            raise ValueError("Source exceeds download bound")
        if target.suffix == ".csv":
            reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
            if not {"season", "week", "team", "gsis_id", "report_status"}.issubset(reader.fieldnames or []):
                raise ValueError("Injury source schema changed; existing cache preserved")
            if not any(str(row.get("season")) == target.name.split("-", 1)[0] for row in reader):
                raise ValueError("No injury rows for requested season")
        self._write(target, data)
        metadata = {"url": url, "fetched_at": datetime.now(timezone.utc).isoformat(), "last_modified": modified,
                    "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        self._write(target.with_suffix(target.suffix + ".meta.json"), metadata)
        return data, metadata

    def refresh(self, seasons=(2024, 2025, 2026), official=True):
        """Explicit bounded downloads. Existing cached files survive failures."""
        errors, downloads = [], []
        for season in seasons:
            season = int(season)
            if not 2009 <= season <= datetime.now(timezone.utc).year + 1:
                raise ValueError("Invalid injury season")
            target = self.path / f"{season}-injuries.csv"
            try:
                content, metadata = self._download(INJURY_URL.format(season=season), target)
                snapshot = self.path / "snapshots" / f"{season}-{metadata['sha256']}"
                if not snapshot.with_suffix(".json").exists():
                    self._write(snapshot.with_suffix(".csv"), content)
                    self._write(snapshot.with_suffix(".json"), {**metadata, "observed_at": metadata["fetched_at"]})
                downloads.append(metadata)
            except Exception as exc:
                errors.append({"season": season, "source": "nflverse", "error": str(exc)})
        self._refresh()
        if official:
            requests = []
            for season in seasons:
                season_rows = [r for (year, _, _), rows in self.raw.items() if year == season for r in rows]
                if season_rows and all(stamp(r.get("date_modified")) for r in season_rows):
                    continue  # Real row timestamps already cover this archive.
                by_week = defaultdict(list)
                for game in self.games.values():
                    if int(game["season"]) == season and kickoff(game) and kickoff(game) <= datetime.now(timezone.utc) + timedelta(days=7):
                        by_week[int(game["week"])].append(game)
                for week, games in by_week.items():
                    # Article title counts the full weekly slate, not games already completed.
                    count = sum(int(g["season"]) == season and int(g["week"]) == week for g in self.games.values())
                    requests.append((season, week, count))
            with ThreadPoolExecutor(max_workers=3) as pool:
                for result in pool.map(lambda p: self._official_week(*p), requests):
                    (downloads if result.get("available") else errors).append(result)
            self._refresh()
        result = self.audit()
        result["downloads"] = downloads
        result["download_errors"] = errors
        self._write(self.path / "audit.json", result)
        return result

    def _official_week(self, season, week, count):
        parsed_path = self.path / "official" / f"{season}-week-{week:02d}.json"
        if parsed_path.exists():
            previous = json.loads(parsed_path.read_text())
            self._write(self.path / "official_snapshots" / f"{season}-week-{week:02d}-{previous['sha256'][:16]}.json", previous)
            old_raw = self.path / "raw" / f"{season}-week-{week:02d}-{hashlib.sha256(previous['url'].encode()).hexdigest()[:10]}.html"
            if old_raw.exists() and hashlib.sha256(old_raw.read_bytes()).hexdigest() == previous["sha256"]:
                self._write(self.path / "raw_snapshots" / f"{previous['sha256']}.html", old_raw.read_bytes())
            future = any(int(g["season"]) == season and int(g["week"]) == week and kickoff(g) and kickoff(g) > datetime.now(timezone.utc) for g in self.games.values())
            fetched = stamp(previous.get("retrieved_at"))
            if not future or (fetched and (datetime.now(timezone.utc) - fetched).total_seconds() < 3600):
                return {"season": season, "week": week, "available": True, "cached": True}
        roster_path = self.history_dir / f"{season}-rosters.csv"
        if not roster_path.exists():
            return {"season": season, "week": week, "available": False, "error": "Roster identity data unavailable"}
        with roster_path.open(encoding="utf-8-sig", newline="") as handle:
            roster = list(csv.DictReader(handle))
        # A GSIS/name identity is stable; this adds exact aliases from the injury
        # source without borrowing any of its undated statuses for strict mode.
        roster += [row for (year, _, _), rows in self.raw.items() if year == season for row in rows]
        slugs = [f"nfl-week-{week}-injury-report-{season}-season",
                 f"nfl-week-{week}-injury-report-player-statuses-{season}-season",
                 f"nfl-week-{week}-injury-report-player-statuses-for-all-{count}-games",
                 f"nfl-week-{week}-injury-report-player-statuses-for-all-{count}-games-{season}-season"]
        if (season, week) == (2025, 13):
            # Verified historical URL has a count differing from its headline.
            slugs.insert(0, "nfl-week-13-injury-report-player-statuses-for-all-14-games")
        failures = []
        for slug in slugs:
            url = "https://www.nfl.com/news/" + slug
            try:
                content, source = self._download(url, self.path / "raw" / f"{season}-week-{week:02d}-{hashlib.sha256(url.encode()).hexdigest()[:10]}.html")
                report = parse_official_report(content, url, season, week, roster)
                report["retrieved_at"] = source["fetched_at"]
                self._write(self.path / "raw_snapshots" / f"{report['sha256']}.html", content)
                self._write(parsed_path, report)
                self._write(self.path / "official_snapshots" / f"{season}-week-{week:02d}-{report['sha256'][:16]}.json", report)
                return {"season": season, "week": week, "available": True, "url": url,
                        "reported_at": report["reported_at"], "teams": len(report["sections"])}
            except Exception as exc:
                failures.append(type(exc).__name__ + ": " + str(exc))
        return {"season": season, "week": week, "available": False, "errors": failures}

    def _team_report(self, game, team, cutoff, mode):
        key = (game["game_id"], team, cutoff.isoformat(), mode)
        if key not in self._team_cache:
            self._team_cache[key] = self._team_report_uncached(game, team, cutoff, mode)
        return self._team_cache[key]

    def _team_report_uncached(self, game, team, cutoff, mode):
        season, week = int(game["season"]), int(game["week"])
        candidates = []
        rejected = 0
        for report in self.official.get((season, week), []):
            section = report["sections"].get(team)
            reported = stamp(report["reported_at"])
            if section and reported and reported < cutoff:
                candidates.append({**section, "reported_at": report["reported_at"], "source": report["source"], "url": report["url"], "strict": True, "timestamp_kind": "article_revision"})
            elif section:
                rejected += 1
        raw = self.raw.get((season, week, team), [])
        for snapshot in self.snapshots.get((season, week, team), []):
            observed = stamp(snapshot["observed_at"])
            if observed and observed < cutoff:
                candidates.append({"entries": snapshot["entries"], "complete": True,
                                   "identities_complete": all(bool(r.get("gsis_id")) for r in snapshot["entries"]),
                                   "reported_at": snapshot["observed_at"], "source": "nflverse locally observed pregame snapshot",
                                   "url": snapshot.get("url"), "strict": True, "timestamp_kind": "local_observation"})
        dated = [r for r in raw if stamp(r.get("date_modified")) and stamp(r["date_modified"]) < cutoff]
        if dated:
            candidates.append({"entries": dated, "complete": len(dated) == len(raw),
                               "identities_complete": all(bool(r.get("gsis_id")) for r in dated),
                               "reported_at": max(r["date_modified"] for r in dated),
                               "source": "nflverse row-timestamped injuries", "url": INJURY_URL.format(season=season), "strict": True, "timestamp_kind": "row_modified"})
        if candidates:
            # A later explicit change must supersede an older complete report.
            # Incomplete latest sections preserve known player rows but withhold
            # exact aggregate counts and absence-based player conclusions.
            best = max(candidates, key=lambda r: (stamp(r["reported_at"]), r["complete"]))
            best["rejected_late_articles"] = rejected
            return best
        if mode == "final_week_report" and raw and cutoff >= kickoff(game):
            return {"entries": raw, "complete": True, "identities_complete": all(bool(r.get("gsis_id")) for r in raw),
                    "reported_at": None, "source": "nflverse undated final-week proxy", "url": INJURY_URL.format(season=season),
                    "strict": False, "rejected_late_articles": rejected}
        return {"entries": [], "complete": False, "identities_complete": False, "reported_at": None,
                "source": None, "strict": True, "rejected_late_articles": rejected}

    def features(self, game_id, player_id, team, cutoff=None, mode="strict"):
        key = (str(game_id), str(player_id), team_key(team), str(cutoff), mode)
        if key not in self._feature_cache:
            self._feature_cache[key] = self._features_uncached(game_id, player_id, team, cutoff, mode)
        return copy.deepcopy(self._feature_cache[key])

    def _features_uncached(self, game_id, player_id, team, cutoff=None, mode="strict"):
        if mode not in ("strict", "final_week_report"):
            raise ValueError("Unknown injury temporal mode")
        values = dict.fromkeys(FEATURE_NAMES)
        result = {"features": values, "meta": {"mode": mode, "usable_reports": 0, "player_status_known": False,
                  "team_complete": False, "opponent_complete": False, "strict": mode == "strict", "sources": [],
                  "notice": "Not listed in an observed report is not a medical claim of health. Missing reports remain unknown."}}
        game = self.games.get(str(game_id))
        team = team_key(team)
        if not game or team not in (team_key(game["home_team"]), team_key(game["away_team"])):
            result["meta"]["error"] = "Game or team does not match the historical schedule"
            return result
        at = stamp(cutoff) if cutoff else kickoff(game)
        if at is None:
            raise ValueError("A timezone-aware cutoff or scheduled kickoff is required")
        scheduled = kickoff(game)
        if scheduled is None:
            raise ValueError("Scheduled kickoff is unavailable")
        at = min(at, scheduled, datetime.now(timezone.utc))
        opponent = team_key(game["away_team"] if team_key(game["home_team"]) == team else game["home_team"])
        reports = {"team": self._team_report(game, team, at, mode), "opponent": self._team_report(game, opponent, at, mode)}
        result["meta"].update(cutoff=at.isoformat(), game_id=str(game_id))
        for side, report in reports.items():
            result["meta"][side + "_complete"] = bool(report["complete"])
            result["meta"]["usable_reports"] += int(bool(report["entries"] or report["complete"]))
            if report["source"]:
                result["meta"]["sources"].append({k: report.get(k) for k in ("source", "url", "reported_at", "timestamp_kind", "strict", "complete", "rejected_late_articles")})
            result["meta"]["strict"] &= report["strict"]
            groups = ("qb", "skill", "ol") if side == "team" else ("defense",)
            # Group counts are exact only when the section was parsed completely.
            if report["complete"] and report["identities_complete"]:
                for group in groups:
                    entries = [r for r in report["entries"] if (r.get("position") or "").upper() in GROUPS[group] and r.get("gsis_id") != str(player_id)]
                    values[f"injury_{side}_{group}_out"] = sum(r.get("report_status", "").lower() == "out" for r in entries)
                    values[f"injury_{side}_{group}_uncertain"] = sum(r.get("report_status", "").lower() in ("questionable", "doubtful") for r in entries)
        own = reports["team"]
        matches = [r for r in own["entries"] if r.get("gsis_id") == str(player_id)]
        if len(matches) == 1:
            player = matches[0]
            status = player.get("report_status", "").lower()
            values.update(injury_player_listed=1, injury_player_out=int(status == "out"), injury_player_doubtful=int(status == "doubtful"), injury_player_questionable=int(status == "questionable"))
            result["meta"]["player_status_known"] = True
            result["meta"]["player_report"] = {k: player.get(k) for k in ("full_name", "report_status", "practice_status", "report_primary_injury", "date_modified")}
            practice = player.get("practice_status", "").lower()
            if practice and any(word in practice for word in ("did not", "limited", "full")):
                values.update(injury_practice_dnp=int("did not" in practice), injury_practice_limited=int("limited" in practice), injury_practice_full=int("full" in practice))
        elif not matches and own["complete"] and own["identities_complete"]:
            values.update(injury_player_listed=0, injury_player_out=0, injury_player_doubtful=0, injury_player_questionable=0)
            result["meta"]["player_status_known"] = True
        return result

    def audit(self):
        summary = {}
        for season in sorted({int(g["season"]) for g in self.games.values()}):
            if not (self.path / f"{season}-injuries.csv").exists():
                continue
            raw = [r for (year, _, _), rows in self.raw.items() if year == season for r in rows]
            games = [g for g in self.games.values() if int(g["season"]) == season and g.get("home_score") not in ("", None)]
            complete, partial, unknown, source_count = 0, 0, 0, defaultdict(int)
            for game in games:
                at = kickoff(game)
                if not at:
                    continue
                for team in (game["home_team"], game["away_team"]):
                    report = self._team_report(game, team_key(team), at, "strict")
                    complete += int(report["complete"])
                    partial += int(bool(report["entries"]) and not report["complete"])
                    unknown += int(not report["entries"] and not report["complete"])
                    if report["source"]:
                        source_count[report["source"]] += 1
            summary[str(season)] = {"regular_season_raw_rows": len(raw), "rows_with_timestamp": sum(stamp(r.get("date_modified")) is not None for r in raw),
                                    "completed_games": len(games), "strict_complete_team_games": complete,
                                    "strict_partial_team_games": partial, "strict_unknown_team_games": unknown,
                                    "official_articles": sum(len(v) for (year, _), v in self.official.items() if year == season),
                                    "strict_sources": dict(source_count)}
        return {"generated_at": datetime.now(timezone.utc).isoformat(), "seasons": summary,
                "mode": "strict", "source_links": [DICTIONARY, TIMESTAMP_ISSUE, POLICY],
                "limitations": ["Current downloaded files may contain historical corrections; row modification time is used where present.",
                                "Official article content is withheld when its latest revision is at or after kickoff; older publication dates are never substituted.",
                                "Undated 2025/2026 weekly CSV rows are excluded from strict historical features; final_week_report is an explicitly exploratory proxy.",
                                "Unknown report or ambiguous player identity never implies healthy. Group counts are not starter- or snap-weighted."]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seasons", nargs="+", type=int, default=[2024, 2025, 2026])
    parser.add_argument("--no-official", action="store_true")
    args = parser.parse_args()
    print(json.dumps(InjuryHistory().refresh(args.seasons, official=not args.no_official), indent=2))
