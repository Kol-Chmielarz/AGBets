"""Small persistent source cache and line notebook using only the standard library."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def safe_url(url):
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query = [(k, "REDACTED" if any(s in k.lower() for s in ("key", "token", "secret")) else v) for k, v in query]
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, urllib.parse.urlencode(query), ""))


class Cache:
    def __init__(self, path):
        self.path = str(path)
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.locks = {}
        self.lock_guard = threading.Lock()
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS cache (
                    key TEXT PRIMARY KEY, source TEXT, url TEXT, body TEXT,
                    fetched REAL, fetched_at TEXT
                );
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY, source TEXT, url TEXT, fetched_at TEXT,
                    body TEXT, digest TEXT
                );
                CREATE INDEX IF NOT EXISTS snapshots_source_time ON snapshots(source,fetched_at);
                CREATE INDEX IF NOT EXISTS snapshots_url_id ON snapshots(url,id);
                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY, saved_at TEXT, body TEXT
                );
            """)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def fetch_json(self, url, source, ttl=60, headers=None):
        key = hashlib.sha256(url.encode()).hexdigest()
        with self.lock_guard:
            lock = self.locks.setdefault(key, threading.Lock())
        with lock:
            return self._fetch(url, key, source, ttl, headers)

    def _fetch(self, url, key, source, ttl, headers):
        with self.db() as db:
            row = db.execute("SELECT * FROM cache WHERE key=?", (key,)).fetchone()
        age = time.time() - row["fetched"] if row else None

        def envelope(body, fetched_at, age_seconds, stale, error=None, extra=None):
            meta = dict(source=source, url=safe_url(url), fetched_at=fetched_at,
                        age_seconds=round(max(age_seconds, 0)) if age_seconds is not None else None,
                        stale=stale, ttl_seconds=ttl)
            if error:
                meta["error"] = error
            if extra:
                meta.update(extra)
            return {"data": body, "meta": meta}

        if row and age < ttl:
            return envelope(json.loads(row["body"]), row["fetched_at"], age, False)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "NFLResearchLocal/0.1", "Accept": "application/json", **(headers or {})})
            with urllib.request.urlopen(req, timeout=18) as response:
                raw = response.read(25_000_001)
                if len(raw) > 25_000_000:
                    raise ValueError("Response exceeds local cache limit")
                body = json.loads(raw)
                quota = {k: response.headers[k] for k in ("x-requests-remaining", "x-requests-used", "x-requests-last") if response.headers.get(k)}
            stamp, epoch = utcnow(), time.time()
            serialized = json.dumps(body, separators=(",", ":"), allow_nan=False)
            digest = hashlib.sha256(serialized.encode()).hexdigest()
            with self.db() as db:
                db.execute("INSERT OR REPLACE INTO cache VALUES(?,?,?,?,?,?)", (key, source, safe_url(url), serialized, epoch, stamp))
                previous = db.execute("SELECT digest FROM snapshots WHERE url=? ORDER BY id DESC LIMIT 1", (safe_url(url),)).fetchone()
                if not previous or previous[0] != digest:
                    db.execute("INSERT INTO snapshots(source,url,fetched_at,body,digest) VALUES(?,?,?,?,?)", (source, safe_url(url), stamp, serialized, digest))
            return envelope(body, stamp, 0, False, extra={"quota": quota} if quota else None)
        except Exception as exc:
            # Do not echo request URLs: API keys can appear in network exceptions.
            if isinstance(exc, urllib.error.HTTPError):
                error = f"Source returned HTTP {exc.code}"
            elif isinstance(exc, (json.JSONDecodeError, ValueError)):
                error = "Source returned an invalid response"
            else:
                error = f"Source unavailable ({type(exc).__name__})"
            if row:
                return envelope(json.loads(row["body"]), row["fetched_at"], age, True, error)
            return envelope(None, None, None, True, error)

    def status(self):
        with self.db() as db:
            rows = db.execute("SELECT source, MAX(fetched_at) latest_fetch, COUNT(*) cached_requests FROM cache GROUP BY source ORDER BY source").fetchall()
            count = db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
        return {"sources": [dict(r) for r in rows], "snapshot_count": count,
                "notice": "Fetched time records when this app received data; it is not the provider's update time. Snapshots start when you use the app."}

    def notes(self):
        with self.db() as db:
            rows = db.execute("SELECT * FROM notes ORDER BY id DESC LIMIT 200").fetchall()
        return [{"id": r["id"], "saved_at": r["saved_at"], **json.loads(r["body"])} for r in rows]

    def save_note(self, payload):
        allowed = {"event_id", "game", "player_id", "player", "market", "line", "odds", "book", "side", "notes", "data_as_of", "kind"}
        clean = {k: v for k, v in payload.items() if k in allowed}
        for key in ("line", "odds"):
            if clean.get(key) not in (None, ""):
                try:
                    value = float(clean[key])
                except (ValueError, TypeError):
                    raise ValueError(f"{key} must be a finite number")
                if not math.isfinite(value):
                    raise ValueError(f"{key} must be a finite number")
                clean[key] = value
        if clean.get("odds") not in (None, "") and abs(clean["odds"]) < 100:
            raise ValueError("American odds must be at least +100 or at most -100")
        clean["kind"] = "manual_observation"
        body = json.dumps(clean, allow_nan=False)
        if len(body) > 12000:
            raise ValueError("Note is too long")
        stamp = utcnow()
        with self.db() as db:
            cursor = db.execute("INSERT INTO notes(saved_at,body) VALUES(?,?)", (stamp, body))
            ident = cursor.lastrowid
        return {"id": ident, "saved_at": stamp, **clean}

    def delete_note(self, ident):
        with self.db() as db:
            db.execute("DELETE FROM notes WHERE id=?", (int(ident),))


def compact_snapshots(db_path):
    """Delete consecutive duplicate snapshot rows per URL and VACUUM."""
    path = Path(db_path)
    before_bytes = path.stat().st_size if path.exists() else 0
    db = sqlite3.connect(path, timeout=60)
    try:
        with db:
            before_rows = db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
            cur = db.execute("""
                DELETE FROM snapshots
                WHERE id IN (
                    SELECT id FROM (
                        SELECT id, digest, LAG(digest) OVER (PARTITION BY url ORDER BY id) AS prev_digest
                        FROM snapshots
                    )
                    WHERE digest = prev_digest
                )
            """)
            deleted = cur.rowcount
            after_rows = db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
        db.isolation_level = None
        db.execute("VACUUM")
    finally:
        db.close()
    after_bytes = path.stat().st_size if path.exists() else 0
    return {
        "deleted": deleted,
        "beforeRows": before_rows,
        "afterRows": after_rows,
        "beforeBytes": before_bytes,
        "afterBytes": after_bytes,
    }


def main():
    parser = argparse.ArgumentParser(description="NFL SQLite storage utilities")
    parser.add_argument("--compact", metavar="DB", help="Remove consecutive duplicate snapshots and VACUUM")
    args = parser.parse_args()
    if args.compact:
        print(json.dumps(compact_snapshots(args.compact), indent=2))


if __name__ == "__main__":
    main()
