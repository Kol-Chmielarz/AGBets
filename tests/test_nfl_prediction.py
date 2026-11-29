import tempfile
from pathlib import Path
import unittest

from nfl.prediction import PredictionService, event_identity
from nfl.storage import Cache, compact_snapshots


class FakeCache:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def fetch_json(self, url, source, ttl=60, headers=None):
        self.urls.append(url)
        return {"data": self.payload, "meta": {"source": source, "fetched_at": "2026-11-29T14:00:00Z", "stale": False}}


class NFLPredictionAndStorageTests(unittest.TestCase):
    def test_event_identity_maps_jax_wsh_lar(self):
        event = {
            "date": "2026-11-29T18:00:00Z",
            "away": {"abbreviation": "TEN"},
            "home": {"abbreviation": "JAX"},
            "status_state": "pre",
        }
        ticker, teams = event_identity(event)
        self.assertEqual(ticker, "KXNFLGAME-26NOV29TENJAC")
        self.assertEqual(teams, {"TEN", "JAC"})

        event2 = {
            "date": "2026-11-29T21:25:00Z",
            "away": {"abbreviation": "WSH"},
            "home": {"abbreviation": "ARI"},
            "status_state": "pre",
        }
        ticker2, _ = event_identity(event2)
        self.assertEqual(ticker2, "KXNFLGAME-26NOV29WASARI")

    def test_prediction_service_parses_active_contracts(self):
        event = {
            "date": "2026-11-29T18:00:00Z",
            "away": {"abbreviation": "NO"},
            "home": {"abbreviation": "CIN"},
            "status_state": "pre",
        }
        cache = FakeCache({
            "markets": [
                {
                    "event_ticker": "KXNFLGAME-26NOV29NOCIN",
                    "ticker": "KXNFLGAME-26NOV29NOCIN-CIN",
                    "title": "New Orleans at Cincinnati Winner?",
                    "yes_sub_title": "Cincinnati",
                    "status": "active",
                    "market_type": "binary",
                    "yes_ask_dollars": "0.8000",
                    "no_ask_dollars": "0.2100",
                    "yes_ask_size_fp": "100.00",
                    "yes_bid_size_fp": "50.00",
                    "volume_fp": "500.00",
                    "open_interest_fp": "200.00",
                }
            ]
        })
        res = PredictionService(cache).for_game(event)
        self.assertEqual(res["eventTicker"], "KXNFLGAME-26NOV29NOCIN")
        self.assertEqual(len(res["contracts"]), 1)
        self.assertAlmostEqual(res["contracts"][0]["yesAsk"], 0.80)
        self.assertAlmostEqual(res["contracts"][0]["noAsk"], 0.21)

    def test_nfl_storage_compact_removes_consecutive_dupes(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Cache(Path(tmp) / "nfl.sqlite3")
            with cache.db() as db:
                db.execute("INSERT INTO snapshots(source,url,fetched_at,body,digest) VALUES ('s','u1','t1','b1','d1')")
                db.execute("INSERT INTO snapshots(source,url,fetched_at,body,digest) VALUES ('s','u1','t2','b1','d1')")
                db.execute("INSERT INTO snapshots(source,url,fetched_at,body,digest) VALUES ('s','u1','t3','b2','d2')")
                db.execute("INSERT INTO snapshots(source,url,fetched_at,body,digest) VALUES ('s','u1','t4','b1','d1')")
            stats = compact_snapshots(cache.path)
            self.assertEqual(stats["beforeRows"], 4)
            self.assertEqual(stats["afterRows"], 3)
            self.assertEqual(stats["deleted"], 1)


if __name__ == "__main__":
    unittest.main()
