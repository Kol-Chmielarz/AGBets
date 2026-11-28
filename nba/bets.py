"""Independent, flat-one-unit NBA pick tracking, separate from model ledgers.

These are user-reported selections, not actual cash tickets or a parlay ledger.
Statistics grade full-game results including overtime. Unclear participation,
identity, source freshness, cancellations and corrections require review.
"""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import uuid

from nba.providers import BASE, EASTERN, ProviderService, athlete_id, instant, made_attempted, minutes
from nba.storage import Store, utcnow

ROOT = Path(__file__).resolve().parents[1]
STATUSES = ("win", "loss", "push", "void", "pending", "needs_review")
RESOLVED = {"win", "loss", "push", "void"}
IDENTITY_FIELDS = ("gameId", "date", "gameStart", "homeTeamId", "awayTeamId", "market", "side",
                   "line", "odds", "playerId", "teamId", "scope", "trackingMode", "units")
LIMITATION = "Independent flat-one-unit selections; actual cash tickets and the user's parlay are not tracked."
MAX_SOURCE_AGE = timedelta(minutes=10)


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _numeric(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError, OverflowError):
        return None


def _identifier(value, name):
    if not re.fullmatch(r"\d{1,15}", str(value or "")):
        raise ValueError(f"{name} must be an exact numeric provider identifier.")
    return str(value)


def _timestamp(value):
    result = instant(value)
    return result.astimezone(timezone.utc).isoformat() if result else None


def _selection_fingerprint(bet):
    identity = {key: bet.get(key) for key in IDENTITY_FIELDS}
    identity.update(gameStart=_timestamp(bet.get("gameStart")), line=_numeric(bet.get("line")),
                    odds=_numeric(bet.get("odds")), units=_numeric(bet.get("units", 1)),
                    scope=bet.get("scope", "full_game"), trackingMode=bet.get("trackingMode", "unit_picks"))
    for key in ("gameId", "homeTeamId", "awayTeamId", "teamId", "playerId"):
        identity[key] = str(bet[key]) if bet.get(key) is not None else None
    return hashlib.sha256(_json(identity).encode()).hexdigest()


def _played_minutes(value):
    if isinstance(value, str) and ":" in value and not re.fullmatch(r"\d{1,3}:[0-5]\d", value.strip()):
        return None
    return minutes(value) if not isinstance(value, bool) else None


def _validate(payload):
    if not isinstance(payload, dict):
        raise ValueError("Pick payload must be an object.")
    result = {key: _identifier(payload.get(key), key) for key in ("gameId", "homeTeamId", "awayTeamId")}
    if (result["homeTeamId"] == result["awayTeamId"] or
            any(not 1 <= int(result[key]) <= 30 for key in ("homeTeamId", "awayTeamId"))):
        raise ValueError("Two distinct NBA club identities are required.")
    day = date.fromisoformat(str(payload.get("date", ""))).isoformat()
    start = instant(payload.get("gameStart"))
    if start is None or start.astimezone(EASTERN).date().isoformat() != day:
        raise ValueError("gameStart must match the recorded Eastern date.")
    market, side = payload.get("market"), payload.get("side")
    if market not in {"player_threes", "game_total", "spread"}:
        raise ValueError("Unsupported market.")
    if side not in ({"team"} if market == "spread" else {"over", "under"}):
        raise ValueError("Side does not match the market.")
    line, odds = _numeric(payload.get("line")), _numeric(payload.get("odds"))
    if line is None or abs(line) > 1000 or (market != "spread" and line < 0):
        raise ValueError("Line must be finite and within supported full-game bounds.")
    if odds is None or not 100 <= abs(odds) <= 100000:
        raise ValueError("Confirmed American odds must be at least +100 or at most -100.")
    if payload.get("scope", "full_game") != "full_game" or payload.get("includesOvertime", True) is not True:
        raise ValueError("Only full-game markets including overtime are supported.")
    if payload.get("trackingMode", "unit_picks") != "unit_picks" or _numeric(payload.get("units", 1)) != 1:
        raise ValueError("This ledger tracks independent flat-one-unit selections only.")
    team_id = player_id = None
    if market in {"player_threes", "spread"}:
        team_id = _identifier(payload.get("teamId"), "teamId")
        if team_id not in {result["homeTeamId"], result["awayTeamId"]}:
            raise ValueError("Selected team is not a participant in this game.")
    if market == "player_threes":
        player_id = _identifier(payload.get("playerId"), "playerId")
    reported = _timestamp(payload.get("reportedAt", utcnow()))
    if not reported:
        raise ValueError("reportedAt must be a timestamp.")
    if payload.get("provenance", "user_reported") != "user_reported":
        raise ValueError("This ledger records user-reported selections only.")
    label = str(payload.get("label") or f"{market} {side} {line:g}").strip()
    if not label or len(label) > 500:
        raise ValueError("A concise pick label is required.")
    result.update(date=day, gameStart=start.astimezone(timezone.utc).isoformat(), market=market, side=side,
                  line=line, odds=odds, teamId=team_id, playerId=player_id, label=label,
                  trackingMode="unit_picks", units=1, scope="full_game", includesOvertime=True,
                  reportedAt=reported, provenance="user_reported")
    return result


def unit_profit(status, odds):
    """Profit in risk units, never dollars; unresolved results remain unknown."""
    if status not in RESOLVED:
        return None
    if status in {"push", "void"}:
        return 0.0
    if status == "loss":
        return -1.0
    price = Decimal(str(odds))
    return float(round(price / 100 if price > 0 else Decimal(100) / -price, 10))


def _american_implied(odds):
    return 100.0 / (odds + 100.0) if odds > 0 else -odds / (-odds + 100.0)


def closing_line_value(bet):
    """Compute probability CLV (same line) or favorable line movement (line moved)."""
    closing = bet.get("closing")
    if not isinstance(closing, dict):
        return None
    taken_line = _numeric(bet.get("line"))
    taken_odds = _numeric(bet.get("odds"))
    close_line = _numeric(closing.get("line"))
    close_odds = _numeric(closing.get("odds"))
    close_opp = _numeric(closing.get("oppositeOdds"))
    if any(v is None for v in (taken_line, taken_odds, close_line, close_odds)):
        return None
    if abs(taken_odds) < 100 or abs(close_odds) < 100:
        return None
    if close_line == taken_line:
        if close_opp is not None and abs(close_opp) >= 100:
            imp_c = _american_implied(close_odds)
            imp_o = _american_implied(close_opp)
            fair_close = imp_c / (imp_c + imp_o)
            basis = "no_vig"
        else:
            fair_close = _american_implied(close_odds)
            basis = "with_vig"
        return {
            "clvProb": fair_close - _american_implied(taken_odds),
            "clvBasis": basis,
            "closingLine": close_line,
            "closingOdds": close_odds,
            "closingOppositeOdds": close_opp,
            "lineMove": 0.0,
        }
    market, side = bet.get("market"), bet.get("side")
    if market == "spread" or side == "under":
        line_move = taken_line - close_line
    elif side == "over":
        line_move = close_line - taken_line
    else:
        line_move = None
    return {
        "clvProb": None,
        "clvBasis": "line_moved",
        "closingLine": close_line,
        "closingOdds": close_odds,
        "closingOppositeOdds": close_opp,
        "lineMove": line_move,
    }


class UserBetLedger:
    def __init__(self, path=ROOT / "data/user-bets.sqlite3"):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS user_bets (
                    id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE,
                    selection TEXT NOT NULL, metadata TEXT NOT NULL,
                    state TEXT NOT NULL, created_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS user_bet_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, bet_id TEXT NOT NULL,
                    action TEXT NOT NULL, observed_at TEXT NOT NULL,
                    before_json TEXT, after_json TEXT NOT NULL, reason TEXT NOT NULL);
                CREATE TRIGGER IF NOT EXISTS user_bet_selection_locked
                    BEFORE UPDATE OF id,idempotency_key,selection,created_at ON user_bets
                    BEGIN SELECT RAISE(ABORT,'Recorded selection and prices are immutable'); END;
                CREATE TRIGGER IF NOT EXISTS user_bet_no_delete BEFORE DELETE ON user_bets
                    BEGIN SELECT RAISE(ABORT,'Recorded picks cannot be deleted'); END;
                CREATE TRIGGER IF NOT EXISTS user_bet_audit_no_update BEFORE UPDATE ON user_bet_audit
                    BEGIN SELECT RAISE(ABORT,'Audit is append-only'); END;
                CREATE TRIGGER IF NOT EXISTS user_bet_audit_no_delete BEFORE DELETE ON user_bet_audit
                    BEGIN SELECT RAISE(ABORT,'Audit is append-only'); END;
            """)

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _row(row):
        result = {**json.loads(row["selection"]), **json.loads(row["metadata"]),
                  **json.loads(row["state"]), "id": row["id"], "createdAt": row["created_at"]}
        result["unitProfit"] = unit_profit(result["status"], result["odds"])
        result["clv"] = closing_line_value(result)
        return result

    @staticmethod
    def _audit(db, bet_id, action, before, after, reason):
        db.execute("INSERT INTO user_bet_audit(bet_id,action,observed_at,before_json,after_json,reason) VALUES (?,?,?,?,?,?)",
                   (bet_id, action, utcnow(), _json(before) if before is not None else None, _json(after), reason))

    def record(self, payload, idempotency_key=None):
        selection = _validate(payload)
        key = idempotency_key if idempotency_key is not None else payload.get("idempotencyKey")
        if key is not None and (not isinstance(key, str) or not key.strip() or len(key) > 300):
            raise ValueError("Idempotency key must be a nonempty string of at most 300 characters.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM user_bets WHERE idempotency_key=?", (key,)).fetchone() if key else None
            if existing:
                prior = json.loads(existing["selection"])
                if any(prior.get(field) != selection.get(field) for field in IDENTITY_FIELDS):
                    raise ValueError("Idempotency key already records a different selection or price; original is preserved.")
                return self._row(existing)
            bet_id = str(uuid.uuid4())
            state = {"status": "pending", "grading": None, "checkedAt": None, "correctionReview": None}
            db.execute("INSERT INTO user_bets VALUES (?,?,?,?,?,?)",
                       (bet_id, key, _json(selection), "{}", _json(state), utcnow()))
            result = self._row(db.execute("SELECT * FROM user_bets WHERE id=?", (bet_id,)).fetchone())
            self._audit(db, bet_id, "record", None, result, "User-reported independent one-unit selection.")
            return result

    def get(self, bet_id):
        with self._connect() as db:
            row = db.execute("SELECT * FROM user_bets WHERE id=?", (str(bet_id),)).fetchone()
        if row is None:
            raise KeyError("Pick not found.")
        return self._row(row)

    def list(self):
        with self._connect() as db:
            return [self._row(row) for row in db.execute("SELECT * FROM user_bets ORDER BY created_at,id")]

    def update_metadata(self, bet_id, changes, reason="User label update"):
        if not isinstance(changes, dict) or set(changes) - {"label"}:
            raise ValueError("Only label metadata may change; recorded odds, line, units and identity are immutable.")
        if "label" in changes and (not isinstance(changes["label"], str) or not changes["label"].strip() or len(changes["label"]) > 500):
            raise ValueError("A concise nonempty label is required.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM user_bets WHERE id=?", (str(bet_id),)).fetchone()
            if row is None:
                raise KeyError("Pick not found.")
            before = self._row(row)
            metadata = {**json.loads(row["metadata"]), **changes}
            if all(before.get(key) == value for key, value in changes.items()):
                return before
            db.execute("UPDATE user_bets SET metadata=? WHERE id=?", (_json(metadata), str(bet_id)))
            after = self._row(db.execute("SELECT * FROM user_bets WHERE id=?", (str(bet_id),)).fetchone())
            self._audit(db, str(bet_id), "metadata", before, after, str(reason))
            return after

    def record_close(self, bet_id, closing_line, closing_odds, closing_opposite_odds=None, observed_at=None):
        c_line = _numeric(closing_line)
        c_odds = _numeric(closing_odds)
        c_opp = None if closing_opposite_odds in (None, "") else _numeric(closing_opposite_odds)
        obs = _timestamp(observed_at or utcnow())
        if not obs:
            raise ValueError("observedAt must be a timestamp.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM user_bets WHERE id=?", (str(bet_id),)).fetchone()
            if row is None:
                raise KeyError("Pick not found.")
            selection = json.loads(row["selection"])
            metadata = json.loads(row["metadata"])
            if metadata.get("closing"):
                raise ValueError("Closing line is already recorded for this pick.")
            if c_line is None or abs(c_line) > 1000 or (selection.get("market") != "spread" and c_line < 0):
                raise ValueError("Closing line must be finite and within supported full-game bounds.")
            if c_odds is None or not 100 <= abs(c_odds) <= 100000:
                raise ValueError("Closing American odds must be at least +100 or at most -100.")
            if closing_opposite_odds not in (None, "") and (c_opp is None or not 100 <= abs(c_opp) <= 100000):
                raise ValueError("Opposite closing American odds must be at least +100 or at most -100.")
            before = self._row(row)
            metadata["closing"] = {
                "line": c_line,
                "odds": c_odds,
                "oppositeOdds": c_opp,
                "observedAt": obs,
                "provenance": "user_reported",
            }
            db.execute("UPDATE user_bets SET metadata=? WHERE id=?", (_json(metadata), str(bet_id)))
            after = self._row(db.execute("SELECT * FROM user_bets WHERE id=?", (str(bet_id),)).fetchone())
            self._audit(db, str(bet_id), "close", before, after, "User-reported closing line and price.")
            return after

    def apply_grade(self, bet_id, grading, now=None):
        if not isinstance(grading, dict) or grading.get("status") not in STATUSES:
            raise ValueError("Unknown grading status.")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM user_bets WHERE id=?", (str(bet_id),)).fetchone()
            if row is None:
                raise KeyError("Pick not found.")
            before = self._row(row)
            if grading["status"] in RESOLVED:
                _validate_resolved_grade(before, grading, now or datetime.now(timezone.utc))
            state = json.loads(row["state"])
            previous = state.get("grading") or {}
            if state.get("correctionReview"):
                return before  # A conflicting final grade needs explicit review, never an automatic overwrite.
            old_time, new_time = instant((previous.get("source") or {}).get("fetchedAt")), instant((grading.get("source") or {}).get("fetchedAt"))
            if old_time and new_time and new_time < old_time:
                return before
            if state["status"] in RESOLVED:
                if grading["status"] not in RESOLVED:
                    return before  # A late concurrent pregame/live response cannot undo a final result.
                facts = ("status", "actualValue", "adjustedValue", "homeScore", "awayScore", "playerMinutes")
                if all(previous.get(key) == grading.get(key) for key in facts):
                    return before
                state.update(status="needs_review", correctionReview={"previousStatus": before["status"], "candidate": grading},
                             checkedAt=grading.get("checkedAt"))
                action, reason = "correction_flag", "New final statistics conflict with the preserved original grade."
            else:
                # Repeating the same source evidence is a no-op even when the caller's wall clock advances.
                old_comparable = {k: v for k, v in previous.items() if k != "checkedAt"}
                new_comparable = {k: v for k, v in grading.items() if k != "checkedAt"}
                if old_comparable == new_comparable:
                    return before
                state.update(status=grading["status"], grading=grading, checkedAt=grading.get("checkedAt"))
                action, reason = "grade", grading.get("reason", "Statistical grading update.")
            db.execute("UPDATE user_bets SET state=? WHERE id=?", (_json(state), str(bet_id)))
            after = self._row(db.execute("SELECT * FROM user_bets WHERE id=?", (str(bet_id),)).fetchone())
            self._audit(db, str(bet_id), action, before, after, reason)
            return after

    def summary(self):
        rows = self.list()
        counts = {name: 0 for name in STATUSES}
        counts.update(Counter(row["status"] for row in rows))
        settled = [row for row in rows if row["status"] in RESOLVED]
        decisions = counts["win"] + counts["loss"]
        clv_probs = [row["clv"]["clvProb"] for row in rows if isinstance(row.get("clv"), dict) and row["clv"].get("clvProb") is not None]
        return {"total": len(rows), "counts": counts, "wins": counts["win"], "losses": counts["loss"],
                "hitRate": counts["win"] / decisions if decisions else None,
                "unitProfit": round(sum(row["unitProfit"] for row in settled), 10) if settled else None,
                "riskedUnits": len(rows), "settledUnits": len(settled), "pendingUnits": len(rows) - len(settled),
                "clvCount": len(clv_probs),
                "avgClvProb": sum(clv_probs) / len(clv_probs) if clv_probs else None,
                "positiveClvRate": sum(1 for v in clv_probs if v > 0) / len(clv_probs) if clv_probs else None,
                "trackingMode": "unit_picks", "unitDefinition": "One unit risked per independent selection.",
                "limitation": LIMITATION}

    def audit(self, bet_id=None):
        with self._connect() as db:
            rows = db.execute("SELECT * FROM user_bet_audit" + (" WHERE bet_id=?" if bet_id else "") + " ORDER BY id",
                              (str(bet_id),) if bet_id else ()).fetchall()
        return [{"id": row["id"], "betId": row["bet_id"], "action": row["action"], "observedAt": row["observed_at"],
                 "before": json.loads(row["before_json"]) if row["before_json"] else None,
                 "after": json.loads(row["after_json"]), "reason": row["reason"]} for row in rows]


def _score(value):
    if isinstance(value, dict):
        value = value.get("value", value.get("displayValue"))
    number = _numeric(value)
    return number if number is not None and number >= 0 and number.is_integer() else None


def _validate_resolved_grade(bet, grading, now):
    """Do not let callers write a result using an identity assertion alone."""
    if isinstance(now, str):
        now = instant(now)
    source = grading.get("source") or {}
    checked, fetched = instant(grading.get("checkedAt")), instant(source.get("fetchedAt"))
    actual_start, recorded_start = instant(grading.get("actualGameStart")), instant(bet.get("gameStart"))
    if (grading.get("identityVerified") is not True or grading.get("final") is not True or
            grading.get("selectionFingerprint") != _selection_fingerprint(bet) or
            not all((checked, fetched, actual_start, recorded_start, now)) or now.tzinfo is None or
            not max(actual_start, recorded_start) < fetched <= checked <= now or now - fetched > MAX_SOURCE_AGE or
            actual_start.astimezone(EASTERN).date().isoformat() != bet["date"] or
            source.get("stale") is not False or source.get("error") or
            source.get("url") != f"{BASE}/summary?event={bet['gameId']}"):
        raise ValueError("Resolved grade requires fresh final evidence bound to this exact recorded selection.")
    home, away, actual = _score(grading.get("homeScore")), _score(grading.get("awayScore")), _numeric(grading.get("actualValue"))
    if home is None or away is None or home == away or actual is None or grading.get("includesOvertime") is not True:
        raise ValueError("Resolved grade lacks valid final full-game statistics.")
    line = bet["line"]
    if bet["market"] == "spread":
        expected = home - away if bet["teamId"] == bet["homeTeamId"] else away - home
        adjusted = expected + line
        status = "push" if adjusted == 0 else "win" if adjusted > 0 else "loss"
        if actual != expected or grading.get("adjustedValue") != adjusted:
            raise ValueError("Spread grade does not match final scores and the recorded line.")
    else:
        if bet["market"] == "game_total" and actual != home + away:
            raise ValueError("Total grade does not match final scores.")
        if bet["market"] == "player_threes":
            mins, attempts = _numeric(grading.get("playerMinutes")), _score(grading.get("playerAttempts"))
            if mins is None or not 0 < mins <= 100 or _score(actual) is None or attempts is None or actual > attempts:
                raise ValueError("Player grade requires positive minutes and valid made/attempted threes.")
        status = "push" if actual == line else "win" if (actual > line if bet["side"] == "over" else actual < line) else "loss"
    if grading["status"] != status:
        raise ValueError("Resolved outcome contradicts the recorded line and final statistic.")


def grade_bet(bet, envelope, now=None):
    """Grade one full-game selection from a fresh ESPN summary envelope only."""
    now = now or datetime.now(timezone.utc)
    if isinstance(now, str):
        now = instant(now)
    if now is None or now.tzinfo is None:
        raise ValueError("Grading requires an aware current timestamp.")
    source = {key: (envelope or {}).get(key) for key in ("source", "url", "fetchedAt", "stale", "error")}
    result = {"status": "pending", "reason": "Awaiting final full-game statistics.", "actualValue": None,
              "adjustedValue": None, "homeScore": None, "awayScore": None, "homeTeamName": None,
              "awayTeamName": None, "playerMinutes": None, "playerAttempts": None, "checkedAt": now.isoformat(),
              "source": source, "identityVerified": False, "includesOvertime": True, "final": False,
              "selectionFingerprint": _selection_fingerprint(bet), "actualGameStart": None}
    def finish(status, reason):
        result.update(status=status, reason=reason)
        return result
    start = instant(bet.get("gameStart"))
    if start is None:
        return finish("needs_review", "Recorded tipoff is missing or invalid.")
    if now < start:
        return finish("pending", "The recorded game has not started.")
    if bet.get("scope", "full_game") != "full_game" or bet.get("includesOvertime", True) is not True:
        return finish("needs_review", "Only full-game markets including overtime can be graded.")
    fetched = instant(source.get("fetchedAt"))
    if (not isinstance(envelope, dict) or envelope.get("stale") is not False or envelope.get("error") or
            fetched is None or fetched <= start or fetched > now or now - fetched > MAX_SOURCE_AGE or
            source.get("url") != f"{BASE}/summary?event={bet.get('gameId')}"):
        return finish("pending", "Fresh source evidence received after tipoff is required; stale or failed data cannot settle a pick.")
    data = envelope.get("data")
    if not isinstance(data, dict):
        return finish("needs_review", "Summary response is missing.")
    header = data.get("header") or {}
    if not isinstance(header, dict):
        return finish("needs_review", "Summary header is invalid.")
    competitions = header.get("competitions") or []
    if not isinstance(header, dict) or not isinstance(competitions, list) or len(competitions) != 1 or not isinstance(competitions[0], dict):
        return finish("needs_review", "Summary competition identity is missing or ambiguous.")
    competition = competitions[0]
    expected_id = str(bet.get("gameId"))
    if str(header.get("id", expected_id)) != expected_id or str(competition.get("id", "")) != expected_id:
        return finish("needs_review", "Summary game identity does not match the recorded selection.")
    actual_start = instant(competition.get("date"))
    if actual_start is None or actual_start.astimezone(EASTERN).date().isoformat() != bet.get("date"):
        return finish("needs_review", "Summary Eastern game date does not match the recorded selection.")
    if fetched <= actual_start or now <= actual_start:
        return finish("pending", "The source was received before the current scheduled tipoff.")
    result["actualGameStart"] = actual_start.astimezone(timezone.utc).isoformat()
    competitors = competition.get("competitors") or []
    if not isinstance(competitors, list) or len(competitors) != 2 or any(not isinstance(item, dict) for item in competitors):
        return finish("needs_review", "Two exact participant identities are required.")
    sides = {item.get("homeAway"): item for item in competitors}
    if set(sides) != {"home", "away"}:
        return finish("needs_review", "Home and away identities are ambiguous.")
    for side in ("home", "away"):
        competitor = sides[side]
        team = competitor.get("team") or {}
        if (str(team.get("id", "")) != str(bet.get(side + "TeamId")) or
                str(competitor.get("id", team.get("id"))) != str(bet.get(side + "TeamId"))):
            return finish("needs_review", "Summary participant identities do not match the recorded selection.")
        result[side + "TeamName"] = team.get("displayName") or team.get("abbreviation")
    result["identityVerified"] = True
    raw_statuses = [value.get("status") for value in (competition, header, data) if value.get("status") is not None]
    if any(not isinstance(status, dict) for status in raw_statuses):
        return finish("needs_review", "Malformed explicit game status requires review.")
    statuses = [status.get("type", status) for status in raw_statuses if isinstance(status, dict)]
    if not statuses or any(not isinstance(status, dict) for status in statuses):
        return finish("pending", "Explicit final status is unavailable.")
    for status in statuses:
        text = " ".join(str(status.get(key, "")) for key in ("name", "description", "detail")).lower()
        if any(term in text for term in ("cancel", "postpon", "suspend", "abandon", "forfeit")):
            return finish("needs_review", "Game was canceled, postponed, suspended or otherwise exceptional; no settlement rule is assumed.")
        if status.get("completed") is not True or status.get("state") not in {None, "post"}:
            return finish("pending", "Game is scheduled or live; a completed final is required.")
    period = _numeric((competition.get("status") or {}).get("period"))
    if period is not None and period < 4:
        return finish("needs_review", "Reported final does not cover a full NBA game.")
    result["final"] = True
    home, away = (_score(sides[side].get("score")) for side in ("home", "away"))
    if home is None or away is None or home == away:
        return finish("needs_review", "Final scores are missing, invalid or tied; result needs verification.")
    result.update(homeScore=home, awayScore=away)
    market, line = bet.get("market"), _numeric(bet.get("line"))
    if line is None:
        return finish("needs_review", "Recorded line is invalid.")
    if market == "game_total":
        actual = home + away
    elif market == "spread":
        if str(bet.get("teamId")) not in {str(bet.get("homeTeamId")), str(bet.get("awayTeamId"))}:
            return finish("needs_review", "Spread team is not a verified participant.")
        actual = home - away if str(bet["teamId"]) == str(bet["homeTeamId"]) else away - home
        result.update(actualValue=actual, adjustedValue=actual + line)
        return finish("push" if actual + line == 0 else "win" if actual + line > 0 else "loss",
                      "Final selected-team margin plus the recorded signed spread, including overtime.")
    elif market == "player_threes":
        if str(bet.get("teamId")) not in {str(bet.get("homeTeamId")), str(bet.get("awayTeamId"))}:
            return finish("needs_review", "Player team is not a verified participant.")
        matched, wrong_team = [], False
        boxes = (data.get("boxscore") or {}).get("players") or []
        for box in boxes:
            team_id = str((box.get("team") or {}).get("id", ""))
            for group in box.get("statistics") or []:
                labels = group.get("labels") or []
                for player in group.get("athletes") or []:
                    if athlete_id(player.get("athlete") or {}) != str(bet.get("playerId")):
                        continue
                    if team_id != str(bet["teamId"]):
                        wrong_team = True
                        continue
                    stats = dict(zip(labels, player.get("stats") or []))
                    matched.append({"minutes": _played_minutes(stats.get("MIN")), "three": stats.get("3PT"),
                                    "didNotPlay": player.get("didNotPlay")})
        if wrong_team or not matched:
            return finish("needs_review", "Exact player/team box-score row is absent or mismatched; absence is not a losing performance.")
        if len({_json(item) for item in matched}) != 1:
            return finish("needs_review", "Conflicting duplicate player rows require review.")
        player = matched[0]
        made, attempts = made_attempted(player["three"])
        if player["didNotPlay"] is not None and not isinstance(player["didNotPlay"], bool):
            return finish("needs_review", "Player participation marker is malformed.")
        if player["didNotPlay"] is True:
            return finish("needs_review", "Player is explicitly listed did-not-play; no sportsbook DNP/void rule is assumed.")
        if player["minutes"] is None or not 0 < player["minutes"] <= 100 or made is None:
            return finish("needs_review", "Positive played minutes and valid made/attempted threes are required; missing data is not zero.")
        result["playerMinutes"] = player["minutes"]
        result["playerAttempts"] = attempts
        actual = made
    else:
        return finish("needs_review", "Unsupported market cannot be graded.")
    result["actualValue"] = actual
    if bet.get("side") not in {"over", "under"}:
        return finish("needs_review", "Recorded over/under side is invalid.")
    won = actual > line if bet["side"] == "over" else actual < line
    return finish("push" if actual == line else "win" if won else "loss", "Final full-game statistic compared with the recorded line; overtime included.")


def refresh_bets(root=ROOT, store=None, ledger=None):
    """Refresh only unresolved recorded selections; never fetch odds or train models."""
    root = Path(root)
    ledger = ledger or UserBetLedger(root / "data/user-bets.sqlite3")
    rows = [row for row in ledger.list() if row["status"] in {"pending", "needs_review"} and not row.get("correctionReview")]
    now = datetime.now(timezone.utc)
    warnings, updated, unchanged = [], 0, 0
    due = sorted({row["gameId"] for row in rows if instant(row["gameStart"]) <= now})
    if len(due) > 32:
        warnings.append("Refresh is limited to 32 distinct games; remaining selections stay unresolved for another refresh.")
    due = due[:32]
    envelopes = {}
    if due:
        provider = ProviderService(store or Store(root / "data/cache.sqlite3"))
        def fetch(game_id):
            return game_id, provider._fetch(f"{BASE}/summary?event={game_id}", ttl=30, source="ESPN final game summary")
        with ThreadPoolExecutor(max_workers=4) as pool:
            envelopes = dict(pool.map(fetch, due))
    now = datetime.now(timezone.utc)
    for row in rows:
        if instant(row["gameStart"]) <= now and row["gameId"] not in envelopes:
            unchanged += 1
            continue
        envelope = envelopes.get(row["gameId"], {})
        try:
            grade = grade_bet(row, envelope, now=now)
        except (ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
            grade = {"status": "needs_review", "reason": f"Unexpected summary schema ({type(exc).__name__}); no result inferred.",
                     "checkedAt": now.isoformat(), "identityVerified": False,
                     "source": {key: envelope.get(key) for key in ("source", "url", "fetchedAt", "stale", "error")}}
        after = ledger.apply_grade(row["id"], grade)
        changed = after != row
        updated += int(changed)
        unchanged += int(not changed)
        if envelope.get("error"):
            warnings.append(str(envelope["error"]))
    return {"bets": ledger.list(), "summary": ledger.summary(), "updated": updated, "unchanged": unchanged,
            "checkedAt": now.isoformat(), "warnings": list(dict.fromkeys(warnings))}
