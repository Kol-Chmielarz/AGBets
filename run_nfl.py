#!/usr/bin/env python3
"""Run the private NFL research dashboard: python3 run_nfl.py --open."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import csv
import json
import logging
from logging.handlers import RotatingFileHandler
import mimetypes
import os
from pathlib import Path
import threading
from zoneinfo import ZoneInfo
from urllib.parse import parse_qs, urlsplit
import webbrowser

from nfl.analytics import MARKETS, analyze_player, analyze_spread
from nfl.context import parse_date, team_context
from nfl.providers import DEFAULT_BOOKS, NFLProvider
from nfl.storage import Cache, utcnow
from nfl.advanced import AdvancedStore
from nfl.environment import game_weather
from nfl.matchups import defense_positions
from nfl.opportunities import OpportunityStore
from nfl.official_context import official_matchup
from nfl.prediction import PredictionService

ROOT = Path(__file__).resolve().parent
WEB = ROOT / "nfl_web"
LOG_PATH = ROOT / "data" / "logs" / "nfl-server.log"


def configure_logging(log_path=LOG_PATH):
    logger = logging.getLogger("fieldbook.nfl")
    if not logger.handlers:
        log_path = Path(log_path)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(log_path, maxBytes=5 * 1024 * 1024, backupCount=3)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


logger = configure_logging()


def load_environment():
    path = ROOT / ".env.nfl"
    if path.exists():
        for line in path.read_text().splitlines():
            if line.strip() and not line.lstrip().startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                if key.strip() in {"THE_ODDS_API_KEY", "ODDS_API_KEY", "ODDS_BOOKMAKERS", "NFL_PORT"}:
                    os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
    os.environ.setdefault("ODDS_BOOKMAKERS", DEFAULT_BOOKS)


class Application:
    def __init__(self, cache=None):
        self.cache = cache or Cache(ROOT / "data" / "nfl.sqlite3")
        self.provider = NFLProvider(self.cache)
        self.advanced = AdvancedStore(ROOT / "data" / "nfl-advanced")
        self.opportunities = OpportunityStore(ROOT / "data" / "nfl-opportunities")
        self.history = None
        try:
            from nfl.history import HistoryStore
            self.history = HistoryStore(ROOT / "data" / "nfl-history")
        except ImportError:
            pass

    def status(self):
        return {"now": utcnow(), "markets": MARKETS,
                "odds_configured": bool(os.getenv("THE_ODDS_API_KEY") or os.getenv("ODDS_API_KEY")),
                "books": os.getenv("ODDS_BOOKMAKERS", DEFAULT_BOOKS).split(","),
                "cache": self.cache.status(), "history": self.history.status() if self.history else None,
                "profile": {"primary_book": "Hard Rock Florida", "focus": "Pregame", "monthly_data_budget": 50}}

    def matchup(self, event_id, season):
        game = self.provider.game(event_id)
        event = game["data"]["event"]
        season = event.get("season") or season
        teams = [event.get("away"), event.get("home")]
        tasks = {"injuries": lambda: self.provider.injuries(),
                 "official_injuries": lambda: official_matchup(event, history_dir=ROOT / "data" / "nfl-history", injury_dir=ROOT / "data" / "nfl-injuries"),
                 "weather": lambda: game_weather(self.cache, event)}
        if hasattr(self.provider, "free_props"):
            tasks["free_props"] = lambda: self.provider.free_props(event_id)
        for team in teams:
            if team and team.get("id"):
                tid = team["id"]
                tasks[f"roster_{tid}"] = lambda tid=tid: self.provider.roster(tid)
                tasks[f"stats_{tid}"] = lambda tid=tid: self.provider.team_stats(tid, season)
                tasks[f"depth_{tid}"] = lambda tid=tid: self.provider.depth_chart(tid)
                tasks[f"context_{tid}"] = lambda tid=tid: team_context(self.cache, tid, season, event.get("date"))
                tasks[f"advanced_{tid}"] = lambda abbr=team["abbreviation"]: self.advanced.team(abbr, season, event.get("date"))
                tasks[f"positions_{tid}"] = lambda abbr=team["abbreviation"]: defense_positions(abbr, season, event.get("date"))
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = {key: pool.submit(fn) for key, fn in tasks.items()}
            results = {key: future.result() for key, future in futures.items()}
        return {"game": game, **results}

    def get(self, path, q):
        def arg(name, default=None):
            return q.get(name, [default])[0]
        today = datetime.now(ZoneInfo("America/New_York"))
        default_season = today.year - (1 if today.month < 3 else 0)
        season = int(arg("season", default_season))
        if not 1999 <= season <= 2100:
            raise ValueError("Invalid NFL season")
        if path == "/api/status":
            return self.status()
        if path == "/api/model/report":
            report = ROOT / "data" / "nfl-backtest" / "report.json"
            if not report.exists():
                return {"available": False, "notice": "No completed historical evaluation yet. Run python3 run_nfl_backtest.py."}
            return {"available": True, "report": json.loads(report.read_text())}
        if path == "/api/model/v2/report":
            report = ROOT / "data" / "nfl-model-v2" / "report.json"
            if not report.exists():
                return {"available": False, "notice": "The workload, defense and injury comparison has not finished yet."}
            return {"available": True, "report": json.loads(report.read_text())}
        if path == "/api/model/v3/report":
            report = ROOT / "data" / "nfl-model-v3" / "latest.json"
            if not report.exists():
                return {"available": False, "notice": "The Vegas, roof and QB-continuity Model v3 evaluation has not finished yet."}
            return {"available": True, "report": json.loads(report.read_text())}
        if path == "/api/model/prospective":
            from nfl.paper import PaperJournal
            report = ROOT / "data" / "nfl-review" / "report.json"
            return {"status": PaperJournal().status(),
                    "report": json.loads(report.read_text()) if report.exists() else None}
        if path == "/api/games":
            return self.provider.scoreboard(dates=arg("dates"), week=arg("week"), season=int(arg("season")) if arg("season") else None)
        if path == "/api/game":
            return self.provider.game(arg("id"))
        if path == "/api/matchup":
            return self.matchup(arg("id"), season)
        if path == "/api/roster":
            return self.provider.roster(arg("id"))
        if path == "/api/news":
            return self.provider.news()
        if path == "/api/injuries":
            return self.provider.injuries(arg("team"))
        if path == "/api/player":
            if arg("before") is not None and parse_date(arg("before")) is None:
                raise ValueError("Invalid kickoff timestamp")
            selected_event = self.provider.game(arg("game"))["data"]["event"] if arg("game") else None
            event_cutoff = parse_date(selected_event.get("date")) if selected_event else None
            requested_cutoff = parse_date(arg("before"))
            if event_cutoff and requested_cutoff and event_cutoff != requested_cutoff:
                raise ValueError("The cutoff does not match the selected game's reported kickoff. Refresh the matchup before researching this line.")
            cutoff = event_cutoff or requested_cutoff
            cutoff_value = arg("before") or (cutoff.isoformat() if cutoff else None)
            log = self.provider.player_log(arg("id"), season)
            if str(log["data"].get("season", season)) != str(season):
                raise ValueError("The source returned a different season. Select its available season instead of analyzing mismatched data.")
            rows = log["data"]["events"]
            # Filter actual game dates, not just week numbers. Today's in-progress
            # game is excluded by provider completion status and analytics.
            if cutoff:
                rows = [r for r in rows if (parse_date(r.get("date")) or cutoff) < cutoff]
            if arg("regular", "1") == "1":
                rows = [r for r in rows if r.get("season_type") in (None, 2)]
            result = analyze_player(rows, arg("market", "completions"), arg("line", "20.5"), odds=arg("odds"),
                                    window=int(arg("window", "10")), side=arg("side", "over"),
                                    opposite_odds=arg("opposite_odds"))
            current_availability = self.provider.player_availability(arg("id")) if hasattr(self.provider, "player_availability") else None
            current_roster = None
            if ((cutoff and cutoff > datetime.now(timezone.utc)) or (arg("game") and not event_cutoff)) and (arg("game") or arg("team_id")):
                team_id = None
                if selected_event:
                    teams = [t for t in (selected_event.get("home"), selected_event.get("away")) if t
                             and (not arg("team") or t.get("abbreviation") == arg("team"))
                             and (not arg("team_id") or t.get("id") == arg("team_id"))]
                    team_id = teams[0]["id"] if len(teams) == 1 and event_cutoff else None
                elif not arg("game"):
                    team_id = arg("team_id")
                if team_id:
                    current_roster = self.provider.player_roster_status(arg("id"), team_id)
                else:
                    current_roster = {"data": {"status": "unknown", "notice": "The selected team could not be resolved for a current roster check."}, "meta": {"stale": True}}
            usage = self.history.player(arg("id"), arg("name", ""), arg("team", ""), season, before=cutoff_value) if self.history else None
            tracking = None
            opportunities = None
            if getattr(self, "advanced", None) and usage and usage["data"].get("gsis_id"):
                tracking = self.advanced.player(usage["data"]["gsis_id"], season, cutoff_value or utcnow())
            if getattr(self, "opportunities", None) and usage and usage["data"].get("gsis_id"):
                opportunities = self.opportunities.player(usage["data"]["gsis_id"], season, cutoff_value or utcnow())
            prediction = None
            candidate = None
            v3_pred = None
            try:
                from nfl.model import forecast
                prediction = forecast([{**r, "position": arg("position")} for r in rows], arg("market", "completions"), before=cutoff_value)
            except ImportError:
                pass
            if usage and usage["data"].get("gsis_id") and arg("game"):
                try:
                    from nfl.model_v2 import forecast_v2
                    candidate = forecast_v2(usage["data"]["gsis_id"], arg("market", "completions"), arg("game"), team=arg("team"))
                except ImportError:
                    pass
                except (ValueError, OSError, KeyError) as exc:
                    candidate = {"available": False, "notes": [f"Research model unavailable: {exc}"]}
                try:
                    from nfl.model_v3 import forecast_v3
                    v3_pred = forecast_v3(
                        usage["data"]["gsis_id"],
                        arg("market", "completions"),
                        arg("game"),
                        team=arg("team"),
                        line=arg("line", "20.5"),
                        side=arg("side", "over"),
                        odds=arg("odds"),
                        opposite_odds=arg("opposite_odds"),
                    )
                except ImportError:
                    pass
                except (ValueError, OSError, KeyError) as exc:
                    v3_pred = {"available": False, "notes": [f"V3 research model unavailable: {exc}"]}
            if candidate and candidate.get("availability") == "reported_out":
                if prediction:
                    # Current research must not display a conditional legacy estimate
                    # beside an explicit timestamp-eligible Out designation.
                    prediction = {**prediction, "mean": None, "interval": None, "eligible": False,
                                  "availability": "reported_out",
                                  "warnings": ["Forecast withheld: a timestamp-eligible report lists this player Out. Historical stats remain available; a DNP is not assigned zero."]}
                if v3_pred:
                    v3_pred = {"available": False, "mean": None, "availability": "reported_out",
                               "notes": ["Forecast withheld: a timestamp-eligible report lists this player Out."]}
            if current_roster and current_roster["data"].get("status") != "listed_active":
                reason = "Upcoming-game preview withheld: the current source does not confirm this player as active on the selected team's roster. Historical stats remain available. This does not assign a DNP or a zero outcome."
                if prediction:
                    prediction = {"mean": None, "interval": None, "eligible": False,
                                  "availability": prediction.get("availability"), "operational_withheld": True,
                                  "warnings": [*(prediction.get("warnings") or []), reason]}
                if candidate:
                    candidate = {"available": False, "mean": None, "projected_opportunities": None,
                                 "projected_snaps": None, "operational_withheld": True,
                                 "availability": candidate.get("availability"),
                                 "notes": [*(candidate.get("notes") or []), reason]}
                if v3_pred:
                    v3_pred = {"available": False, "mean": None, "operational_withheld": True,
                               "availability": v3_pred.get("availability"),
                               "notes": [*(v3_pred.get("notes") or []), reason]}
            return {"log": log, "analysis": result, "usage": usage, "tracking": tracking, "opportunities": opportunities, "current_availability": current_availability, "current_roster": current_roster, "forecast": prediction, "candidate_forecast": candidate, "v3_forecast": v3_pred, "cutoff": arg("before") or cutoff_value,
                    "cutoff_notice": "Filters game dates only. Source data retrieved today can contain later corrections; this is not a reconstructed pregame information set."}
        if path == "/api/spread":
            context = team_context(self.cache, arg("team"), season, arg("before"))
            rows = [{**r, "team_score": r["points_for"], "opponent_score": r["points_allowed"]} for r in context["data"]["games"]]
            return {"context": context, "analysis": analyze_spread(rows, arg("line", "-3.5"))}
        if path == "/api/odds":
            return self.provider.odds_props(arg("event"), arg("market")) if arg("market") else self.provider.odds(arg("event"))
        if path == "/api/free-props":
            return self.provider.free_props(arg("id"))
        if path == "/api/prediction":
            event = self.provider.game(arg("id"))["data"]["event"]
            return PredictionService(self.cache).for_game(event)
        if path == "/api/notes":
            return {"notes": self.cache.notes()}
        if path == "/api/history/status":
            return self.history.status() if self.history else {"available": False}
        raise KeyError(path)

    def post(self, path, body):
        if path == "/api/notes":
            return self.cache.save_note(body)
        if path == "/api/history/refresh":
            if not self.history:
                raise ValueError("History adapter unavailable")
            season = int(body.get("season", datetime.now(timezone.utc).year))
            if not 1999 <= season <= 2100:
                raise ValueError("Invalid NFL season")
            return self.history.refresh(season)
        if path == "/api/advanced/refresh":
            season = int(body.get("season", datetime.now(timezone.utc).year))
            if not 1999 <= season <= 2100:
                raise ValueError("Invalid NFL season")
            advanced = self.advanced.refresh(season)
            opportunities = self.opportunities.refresh(season)
            return {"data": {**advanced.get("data", {}), "opportunities": opportunities},
                    "meta": {**advanced.get("meta", {}),
                             "stale": bool(advanced.get("meta", {}).get("stale") or opportunities.get("meta", {}).get("stale"))}}
        raise KeyError(path)


class Handler(BaseHTTPRequestHandler):
    server_version = "NFLResearch/0.1"

    def send_bytes(self, body, content_type, code=200, extra=None):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https: data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def json(self, value, code=200):
        self.send_bytes(json.dumps(value, allow_nan=False, default=str).encode(), "application/json; charset=utf-8", code)

    def local_request(self):
        host = self.headers.get("Host", "")
        expected = {f"127.0.0.1:{self.server.server_port}", f"localhost:{self.server.server_port}"}
        origin = self.headers.get("Origin")
        return self.headers.get("Sec-Fetch-Site") != "cross-site" and host in expected and (not origin or origin in {f"http://{v}" for v in expected})

    def do_GET(self):
        if not self.local_request():
            return self.json({"error": "Use this app from its local address"}, 403)
        url = urlsplit(self.path)
        try:
            if url.path == "/api/notes.csv":
                output = io.StringIO()
                rows = self.server.app.cache.notes()
                fields = ["id", "saved_at", "game", "player", "market", "side", "line", "odds", "book", "notes", "data_as_of"]
                writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
                writer.writeheader()
                # Prevent spreadsheet formula execution when opening user notes.
                for row in rows:
                    writer.writerow({k: "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@")) else v for k, v in row.items()})
                return self.send_bytes(output.getvalue().encode(), "text/csv; charset=utf-8", extra={"Content-Disposition": 'attachment; filename="nfl-lines.csv"'})
            if url.path.startswith("/api/"):
                return self.json(self.server.app.get(url.path, parse_qs(url.query)))
            path = (WEB / ("index.html" if url.path == "/" else url.path.lstrip("/"))).resolve()
            if not path.is_relative_to(WEB) or not path.is_file():
                return self.json({"error": "Not found"}, 404)
            return self.send_bytes(path.read_bytes(), mimetypes.guess_type(path.name)[0] or "application/octet-stream")
        except (ValueError, TypeError) as exc:
            self.json({"error": str(exc)}, 400)
        except KeyError:
            self.json({"error": "Not found"}, 404)
        except Exception as exc:
            logger.exception("Unhandled GET error on %s", url.path)
            print(f"Request failed: {type(exc).__name__}", flush=True)
            self.json({"error": "Request could not be completed; retry or inspect source status."}, 500)

    def do_POST(self):
        if not self.local_request():
            return self.json({"error": "Local requests only"}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 16384:
                raise ValueError("Invalid request size")
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("Expected an object")
            self.json(self.server.app.post(urlsplit(self.path).path, body))
        except (ValueError, TypeError) as exc:
            self.json({"error": str(exc)}, 400)
        except KeyError:
            self.json({"error": "Not found"}, 404)
        except Exception as exc:
            logger.exception("Unhandled POST error on %s", urlsplit(self.path).path)
            print(f"Request failed: {type(exc).__name__}", flush=True)
            self.json({"error": "Source sync failed. Previously saved data remains available."}, 500)

    def do_DELETE(self):
        if not self.local_request():
            return self.json({"error": "Local requests only"}, 403)
        try:
            url = urlsplit(self.path)
            if url.path != "/api/notes":
                raise ValueError("Unknown route")
            self.server.app.cache.delete_note(parse_qs(url.query).get("id", [""])[0])
            self.json({"deleted": True})
        except (ValueError, TypeError):
            self.json({"error": "Invalid note"}, 400)

    def log_message(self, fmt, *args):
        # Don't log complete query strings; keep the console useful and private.
        print(f"{self.command} {urlsplit(self.path).path}", flush=True)


def main():
    load_environment()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=int(os.getenv("NFL_PORT", "8776")))
    parser.add_argument("--open", action="store_true")
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    server.app = Application()
    url = f"http://127.0.0.1:{args.port}"
    print(f"NFL research is running at {url}\nPress Ctrl+C to stop.", flush=True)
    if args.open:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
