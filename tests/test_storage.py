import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from nba.storage import Store, compact_snapshots, safe_url


class Response:
    headers = {'x-requests-remaining': '498'}

    def __init__(self, body=b'{"items": [1, 2]}'):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, *args):
        return self.body


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / 'test.sqlite3')

    def tearDown(self):
        self.tmp.cleanup()

    def test_cache_reuses_original_retrieval_and_saves_observations(self):
        with patch('urllib.request.urlopen', return_value=Response()) as fetch:
            first = self.store.get_json('https://example.org/data')
            second = self.store.get_json('https://example.org/data')
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(first['fetchedAt'], second['fetchedAt'])
        self.assertTrue(second['cached'])
        self.assertEqual(self.store.counts()['snapshots'], 1)

    def test_outage_uses_stale_snapshot_and_never_resets_timestamp(self):
        with patch('urllib.request.urlopen', return_value=Response()):
            first = self.store.get_json('https://example.org/data')
        with patch('urllib.request.urlopen', side_effect=TimeoutError('secret-value')):
            stale = self.store.get_json('https://example.org/data', ttl=0)
        self.assertTrue(stale['stale'])
        self.assertEqual(stale['fetchedAt'], first['fetchedAt'])
        self.assertNotIn('secret-value', stale['error'])

    def test_no_snapshot_failure_never_fabricates_data(self):
        with patch('urllib.request.urlopen', side_effect=TimeoutError('private')):
            with self.assertRaises(RuntimeError) as error:
                self.store.get_json('https://example.org/data')
        self.assertNotIn('private', str(error.exception))

    def test_credentials_not_stored_or_returned(self):
        with patch('urllib.request.urlopen', return_value=Response()):
            result = self.store.get_json('https://example.org/data', headers={'x-api-key': 'super-secret'})
        self.assertNotIn('super-secret', json.dumps(result))
        with self.store.connect() as db:
            dump = '\n'.join(db.iterdump())
        self.assertNotIn('super-secret', dump)
        self.assertNotIn('super-secret', safe_url('https://example.org/?apiKey=super-secret'))

    def test_watchlist_persists_and_deletes(self):
        item_id = self.store.save_watch({'playerName': 'Test', 'line': 2.5})
        reopened = Store(self.store.path)
        self.assertEqual(reopened.watchlist()[0]['id'], item_id)
        self.assertTrue(reopened.delete_watch(item_id))
        self.assertEqual(self.store.watchlist(), [])

    def test_snapshot_dedupes_consecutive_identical_digests(self):
        with patch('urllib.request.urlopen', return_value=Response(b'{"a":1}')):
            self.store.get_json('https://example.org/data', ttl=0)
            self.store.get_json('https://example.org/data', ttl=0)
        self.assertEqual(self.store.counts()['snapshots'], 1)
        with patch('urllib.request.urlopen', return_value=Response(b'{"a":2}')):
            self.store.get_json('https://example.org/data', ttl=0)
        self.assertEqual(self.store.counts()['snapshots'], 2)
        with patch('urllib.request.urlopen', return_value=Response(b'{"a":1}')):
            self.store.get_json('https://example.org/data', ttl=0)
        self.assertEqual(self.store.counts()['snapshots'], 3)

    def test_compact_snapshots_removes_consecutive_duplicates(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO snapshots (key,url,source,fetched_at,payload,digest) VALUES ('k1','u','s','t1','p1','d1')")
            db.execute("INSERT INTO snapshots (key,url,source,fetched_at,payload,digest) VALUES ('k1','u','s','t2','p1','d1')")
            db.execute("INSERT INTO snapshots (key,url,source,fetched_at,payload,digest) VALUES ('k1','u','s','t3','p2','d2')")
            db.execute("INSERT INTO snapshots (key,url,source,fetched_at,payload,digest) VALUES ('k1','u','s','t4','p1','d1')")
            db.execute("INSERT INTO snapshots (key,url,source,fetched_at,payload,digest) VALUES ('k2','u','s','t5','p1','d1')")
        stats = compact_snapshots(self.store.path)
        self.assertEqual(stats['beforeRows'], 5)
        self.assertEqual(stats['afterRows'], 4)
        self.assertEqual(stats['deleted'], 1)
        self.assertEqual(self.store.counts()['snapshots'], 4)


if __name__ == '__main__':
    unittest.main()
