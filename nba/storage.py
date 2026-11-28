"""Persistent cache and append-only observations. Provider secrets never enter URLs."""
import argparse
import hashlib
import json
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def safe_url(url):
    parts = urlsplit(url)
    query = [(k, '[redacted]' if k.lower() in {'apikey', 'api_key', 'key', 'token'} else v)
             for k, v in parse_qsl(parts.query, keep_blank_values=True)]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ''))


class Store:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._locks = [threading.Lock() for _ in range(64)]
        self._network = threading.BoundedSemaphore(8)
        with self.connect() as db:
            db.executescript('''
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS cache (
                    key TEXT PRIMARY KEY, url TEXT, source TEXT, payload TEXT,
                    fetched_at TEXT, fetched_epoch REAL, headers TEXT);
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY, key TEXT, url TEXT, source TEXT,
                    fetched_at TEXT, payload TEXT, digest TEXT);
                CREATE INDEX IF NOT EXISTS snapshots_time ON snapshots(fetched_at);
                CREATE INDEX IF NOT EXISTS snapshots_key ON snapshots(key, id);
                CREATE TABLE IF NOT EXISTS watchlist (
                    id INTEGER PRIMARY KEY, payload TEXT, created_at TEXT);
                CREATE TABLE IF NOT EXISTS research_snapshots (
                    id INTEGER PRIMARY KEY, observed_at TEXT, payload TEXT);
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=20)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def get_json(self, url, ttl=300, source='ESPN', headers=None):
        # Scope the cache to account without persisting credentials.
        scope = json.dumps(headers or {}, sort_keys=True)
        key = hashlib.sha256((url + scope).encode()).hexdigest()
        with self._locks[int(key[:8], 16) % len(self._locks)]:
            with self.connect() as db:
                row = db.execute('SELECT * FROM cache WHERE key=?', (key,)).fetchone()
            if row and time.time() - row['fetched_epoch'] < ttl:
                return self._envelope(row, cached=True)
            try:
                request = urllib.request.Request(url, headers={
                    'User-Agent': 'CourtSide-LocalResearch/0.1',
                    'Accept': 'application/json', **(headers or {})})
                with self._network, urllib.request.urlopen(request, timeout=12) as response:
                    raw = response.read(20_000_001)
                    if len(raw) > 20_000_000:
                        raise ValueError('Upstream response too large')
                    payload = json.loads(raw)
                    quota = {k.lower(): v for k, v in response.headers.items()
                             if k.lower().startswith('x-requests-')}
                now = utcnow()
                encoded = json.dumps(payload, separators=(',', ':'))
                digest = hashlib.sha256(encoded.encode()).hexdigest()
                clean_url = safe_url(url)
                with self.connect() as db:
                    db.execute('INSERT OR REPLACE INTO cache VALUES (?,?,?,?,?,?,?)',
                               (key, clean_url, source, encoded, now, time.time(), json.dumps(quota)))
                    last = db.execute('SELECT digest FROM snapshots WHERE key=? ORDER BY id DESC LIMIT 1', (key,)).fetchone()
                    if last is None or last['digest'] != digest:
                        db.execute('INSERT INTO snapshots (key,url,source,fetched_at,payload,digest) VALUES (?,?,?,?,?,?)',
                                   (key, clean_url, source, now, encoded, digest))
                return {'data': payload, 'fetchedAt': now, 'source': source,
                        'url': clean_url, 'stale': False, 'cached': False, 'quota': quota}
            except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
                # Do not leak provider exception bodies or authentication headers.
                error = f'HTTP {exc.code}' if isinstance(exc, urllib.error.HTTPError) else type(exc).__name__
                if row:
                    result = self._envelope(row, cached=True)
                    result.update(stale=True, error=f'{source} refresh failed ({error}); showing cached data.')
                    return result
                raise RuntimeError(f'{source} unavailable ({error}). No cached data.') from None

    @staticmethod
    def _envelope(row, cached=False):
        return {'data': json.loads(row['payload']), 'source': row['source'], 'url': row['url'],
                'fetchedAt': row['fetched_at'], 'stale': False, 'cached': cached,
                'quota': json.loads(row['headers'] or '{}')}

    def watchlist(self):
        with self.connect() as db:
            return [dict(json.loads(r['payload']), id=r['id'], createdAt=r['created_at'])
                    for r in db.execute('SELECT * FROM watchlist ORDER BY id DESC LIMIT 200')]

    def save_watch(self, payload):
        with self.connect() as db:
            cur = db.execute('INSERT INTO watchlist(payload,created_at) VALUES (?,?)',
                             (json.dumps(payload, allow_nan=False), utcnow()))
            return cur.lastrowid

    def delete_watch(self, item_id):
        with self.connect() as db:
            return db.execute('DELETE FROM watchlist WHERE id=?', (item_id,)).rowcount > 0

    def record_research(self, payload):
        with self.connect() as db:
            db.execute('INSERT INTO research_snapshots(observed_at,payload) VALUES (?,?)',
                       (utcnow(), json.dumps(payload, allow_nan=False)))

    def counts(self):
        with self.connect() as db:
            return {table: db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0]
                    for table in ('snapshots', 'research_snapshots', 'watchlist')}


def compact_snapshots(db_path):
    """Remove consecutive duplicate snapshot rows per key and VACUUM."""
    path = Path(db_path)
    before_bytes = path.stat().st_size if path.exists() else 0
    db = sqlite3.connect(path, timeout=60)
    try:
        with db:
            before_rows = db.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0]
            cur = db.execute('''
                DELETE FROM snapshots
                WHERE id IN (
                    SELECT id FROM (
                        SELECT id, digest, LAG(digest) OVER (PARTITION BY key ORDER BY id) AS prev_digest
                        FROM snapshots
                    )
                    WHERE digest = prev_digest
                )
            ''')
            deleted = cur.rowcount
            after_rows = db.execute('SELECT COUNT(*) FROM snapshots').fetchone()[0]
        db.isolation_level = None
        db.execute('VACUUM')
    finally:
        db.close()
    after_bytes = path.stat().st_size if path.exists() else 0
    return {
        'deleted': deleted,
        'beforeRows': before_rows,
        'afterRows': after_rows,
        'beforeBytes': before_bytes,
        'afterBytes': after_bytes,
    }


def main():
    parser = argparse.ArgumentParser(description='CourtSide SQLite storage utilities')
    parser.add_argument('--compact', metavar='DB', help='Remove consecutive duplicate snapshots and VACUUM')
    args = parser.parse_args()
    if args.compact:
        stats = compact_snapshots(args.compact)
        print(json.dumps(stats, indent=2))


if __name__ == '__main__':
    main()
