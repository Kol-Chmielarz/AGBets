from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from nfl.future_eval import register


class FutureProtocolTests(unittest.TestCase):
    def test_partial_week_excluded_and_registration_not_rewritten(self):
        with tempfile.TemporaryDirectory() as directory:
            first = datetime(2026, 11, 26, tzinfo=timezone.utc)
            games = {}
            for i in range(6):
                day = (first + timedelta(days=7*i)).date().isoformat()
                games[str(i)] = {"game_id": str(i), "season": "2026", "week": str(12+i), "game_type": "REG", "gameday": day, "gametime": "20:15"}
            games["partial"] = {**games["0"], "game_id": "partial", "gameday": "2026-11-29"}
            path = Path(directory) / "protocol.json"
            now = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)
            protocol = register(games, "a"*64, "b"*64, path, now)
            self.assertEqual([w["week"] for w in protocol["weeks"]], [13, 14, 15, 16])
            self.assertNotIn("partial", protocol["game_ids"])
            previous = path.read_bytes()
            second = register(games, "a"*64, "c"*64, path, now)
            self.assertEqual(second["candidate_hash"], "b"*64)
            self.assertEqual(path.read_bytes(), previous)

    def test_insufficient_future_schedule_cannot_be_called_four_week_test(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(ValueError):
                register({}, "a"*64, "b"*64, Path(directory) / "protocol.json")
