import copy
import unittest

from nfl.providers import NFLProvider, current_roster_status


def envelope(players=None, **meta):
    return {
        "data": {"team": {"id": "1", "abbreviation": "ATL"},
                 "players": players if players is not None else [
                     {"id": "12", "name": "Same Name", "status": "Active"},
                     {"id": "34", "name": "Same Name", "status": "Injured Reserve"}]},
        "meta": {"source": "ESPN (unofficial)", "fetched_at": "2026-11-28T19:21:27Z",
                 "stale": False, "age_seconds": 10, **meta},
    }


class Cache:
    def __init__(self, data, **meta):
        self.data = data
        self.meta = envelope(**meta)["meta"]
        self.calls = []

    def fetch_json(self, url, source, ttl=60):
        self.calls.append(url)
        return {"data": self.data, "meta": self.meta}


def raw_roster(team_id="1"):
    return {"status": "success", "team": {"id": team_id, "abbreviation": "ATL"},
            "athletes": [{"position": "offense", "items": [
                {"id": "12", "displayName": "Same Name", "status": {"name": "Active"}},
                {"id": "34", "displayName": "Same Name", "status": {"name": "Injured Reserve"}},
            ]}]}


class CurrentRosterStatusTests(unittest.TestCase):
    def test_unique_exact_identity_classifies_active_inactive_and_absent(self):
        source = envelope()
        original = copy.deepcopy(source)
        active = current_roster_status(source, 12)
        self.assertEqual(active["data"]["status"], "listed_active")
        self.assertEqual(active["data"]["athlete_id"], "12")
        self.assertEqual(active["data"]["match_count"], 1)
        self.assertEqual(active["data"]["player"]["id"], "12")
        self.assertEqual(active["data"]["team"], source["data"]["team"])
        self.assertEqual(current_roster_status(source, "34")["data"]["status"], "listed_inactive")
        absent = current_roster_status(source, "99")
        self.assertEqual(absent["data"]["status"], "not_listed")
        self.assertEqual(absent["data"]["match_count"], 0)
        self.assertIsNone(absent["data"]["player"])
        self.assertIn("does not establish a release or injury", absent["data"]["notice"])
        self.assertIn("does not confirm a starting role", active["data"]["notice"])
        self.assertEqual(active["meta"], source["meta"])
        self.assertIsNot(active["meta"], source["meta"])
        self.assertEqual(source, original)

    def test_missing_status_never_counts_as_active(self):
        for status in [None, "", "  ", {}, 1, False]:
            with self.subTest(status=status):
                source = envelope([{"id": "12", "status": status}])
                self.assertEqual(current_roster_status(source, "12")["data"]["status"], "unknown")
        self.assertEqual(current_roster_status(envelope([{"id": "12", "status": " ACTIVE "}]), "12")["data"]["status"], "listed_active")
        for status in ["Practice Squad", "Out", "Day-To-Day"]:
            with self.subTest(status=status):
                self.assertEqual(current_roster_status(envelope([{"id": "12", "status": status}]), "12")["data"]["status"], "listed_inactive")

    def test_stale_failed_or_missing_freshness_is_unknown_even_when_absent(self):
        sources = [envelope(stale=True), envelope(error="Offline"), envelope(stale=None),
                   envelope(stale=0), envelope(fetched_at=None), envelope(fetched_at="")]
        missing_meta = envelope()
        missing_meta.pop("meta")
        sources.append(missing_meta)
        for source in sources:
            for athlete_id in ["12", "99"]:
                with self.subTest(meta=source.get("meta"), athlete_id=athlete_id):
                    result = current_roster_status(source, athlete_id)
                    self.assertEqual(result["data"]["status"], "unknown")
                    self.assertEqual(result["meta"], source.get("meta", {}))

    def test_empty_malformed_or_ambiguous_rosters_cannot_establish_absence(self):
        sources = [None, {}, {"data": []}, envelope([]), envelope([None]),
                   envelope([{"id": "", "status": "Active"}]),
                   envelope([{"id": True, "status": "Active"}]),
                   envelope([{"id": "12", "status": "Active"}, {"id": "12", "status": "Active"}])]
        no_team = envelope()
        no_team["data"]["team"] = None
        sources.append(no_team)
        malformed_players = envelope()
        malformed_players["data"]["players"] = {"12": {"status": "Active"}}
        sources.append(malformed_players)
        for source in sources:
            for athlete_id in ["12", "99"]:
                with self.subTest(source=source, athlete_id=athlete_id):
                    self.assertEqual(current_roster_status(source, athlete_id)["data"]["status"], "unknown")
        duplicate = current_roster_status(sources[7], "12")
        self.assertEqual(duplicate["data"]["match_count"], 2)
        self.assertIsNone(duplicate["data"]["player"])

    def test_provider_normalizes_roster_and_rejects_wrong_team(self):
        cache = Cache(raw_roster())
        provider = NFLProvider(cache)
        self.assertEqual(provider.player_roster_status("12", "1")["data"]["status"], "listed_active")
        self.assertEqual(provider.player_roster_status("34", "1")["data"]["status"], "listed_inactive")
        absent = provider.player_roster_status("99", "1")
        self.assertEqual(absent["data"]["status"], "not_listed")
        self.assertEqual(absent["meta"], cache.meta)
        self.assertTrue(all(url.endswith("/teams/1/roster") for url in cache.calls))
        mismatch = NFLProvider(Cache(raw_roster(team_id="2"))).player_roster_status("12", "1")
        self.assertEqual(mismatch["data"]["status"], "unknown")
        self.assertEqual(mismatch["data"]["team"]["id"], "2")

    def test_provider_malformed_and_failed_responses_preserve_meta(self):
        for raw in [None, "bad", {"athletes": {}}, {"athletes": [None]},
                    {"athletes": [{"items": [None]}]},
                    {**raw_roster(), "status": "error"},
                    {**raw_roster(), "team": "invalid"}]:
            with self.subTest(raw=raw):
                cache = Cache(raw)
                result = NFLProvider(cache).player_roster_status("12", "1")
                self.assertEqual(result["data"]["status"], "unknown")
                self.assertEqual(result["meta"], cache.meta)
        cache = Cache(raw_roster(), stale=True, error="Network unavailable")
        result = NFLProvider(cache).player_roster_status("99", "1")
        self.assertEqual(result["data"]["status"], "unknown")
        self.assertEqual(result["meta"], cache.meta)

    def test_invalid_request_ids_do_not_fetch(self):
        cache = Cache(raw_roster())
        provider = NFLProvider(cache)
        for athlete_id, team_id in [("../12", "1"), ("12", "../1"), (True, "1")]:
            with self.subTest(athlete_id=athlete_id, team_id=team_id):
                with self.assertRaises(ValueError):
                    provider.player_roster_status(athlete_id, team_id)
        self.assertEqual(cache.calls, [])


if __name__ == "__main__":
    unittest.main()
