import unittest

from nba.consensus import implied, no_vig, scan


def book_row(key, market, outcomes, pricing_type="sportsbook", stale=False):
    return {
        "bookmaker": key,
        "bookmakerKey": key,
        "pricingType": pricing_type,
        "market": market,
        "stale": stale,
        "outcomes": outcomes,
    }


class ConsensusTests(unittest.TestCase):
    def test_implied_and_no_vig(self):
        self.assertAlmostEqual(implied(-110), 110 / 210)
        self.assertAlmostEqual(implied(150), 100 / 250)
        a, b = no_vig(implied(-110), implied(-110))
        self.assertAlmostEqual(a, 0.5)
        self.assertAlmostEqual(b, 0.5)
        with self.assertRaises(ValueError):
            implied(50)

    def test_scan_computes_median_consensus_and_ignores_exchanges_and_stale(self):
        rows = [
            # Target Hard Rock FL quotes
            book_row("hardrockbet_fl", "player_threes", [
                {"name": "Over", "player": "Steph Curry", "price": 120, "point": 4.5},
                {"name": "Under", "player": "Steph Curry", "price": -160, "point": 4.5},
            ]),
            book_row("hardrockbet_fl", "spreads", [
                {"name": "Boston Celtics", "price": -105, "point": -4},
                {"name": "LA Clippers", "price": -115, "point": 4},
            ]),
            # Two valid sharp/peer books on Curry 4.5 threes (fair Over ~ 0.50 and 0.48 -> median 0.49)
            book_row("pinnacle", "player_threes", [
                {"name": "Over", "player": "Steph Curry", "price": -105, "point": 4.5},
                {"name": "Under", "player": "Steph Curry", "price": -105, "point": 4.5},
            ]),
            book_row("draftkings", "player_threes", [
                {"name": "Over", "player": "Steph Curry", "price": 100, "point": 4.5},
                {"name": "Under", "player": "Steph Curry", "price": -117.391304, "point": 4.5},
            ]),
            # Exchange + stale rows should be ignored
            book_row("kalshi", "player_threes", [
                {"name": "Over", "player": "Steph Curry", "price": -300, "point": 4.5},
                {"name": "Under", "player": "Steph Curry", "price": 250, "point": 4.5},
            ], pricing_type="prediction_market"),
            book_row("bovada", "player_threes", [
                {"name": "Over", "player": "Steph Curry", "price": -300, "point": 4.5},
                {"name": "Under", "player": "Steph Curry", "price": 250, "point": 4.5},
            ], stale=True),
            # Two peer books on integer spread +/-4
            book_row("pinnacle", "spreads", [
                {"name": "Boston Celtics", "price": -105, "point": -4},
                {"name": "LA Clippers", "price": -105, "point": 4},
            ]),
            book_row("fanduel", "spreads", [
                {"name": "Boston Celtics", "price": -110, "point": -4},
                {"name": "LA Clippers", "price": -110, "point": 4},
            ]),
        ]
        scanned = scan(rows, target="hardrockbet_fl", min_books=2, ev_threshold=0.02)
        self.assertEqual(len(scanned), 4)
        # Sorted descending by EV: Curry Over 4.5 at +120 vs ~49% fair should be top and flagged
        top = scanned[0]
        self.assertEqual(top["player"], "Steph Curry")
        self.assertEqual(top["name"], "Over")
        self.assertEqual(top["booksUsed"], ["draftkings", "pinnacle"])
        self.assertTrue(top["flag"])
        self.assertGreater(top["ev"], 0.05)
        self.assertIsNone(top["warning"])

        spread_items = [r for r in scanned if r["market"] == "spreads"]
        self.assertEqual(len(spread_items), 2)
        self.assertTrue(all(r["warning"] is not None for r in spread_items))
        self.assertFalse(any(r["flag"] for r in spread_items))

    def test_scan_requires_min_books(self):
        rows = [
            book_row("hardrockbet_fl", "h2h", [
                {"name": "Boston Celtics", "price": 120},
                {"name": "LA Clippers", "price": -140},
            ]),
            book_row("pinnacle", "h2h", [
                {"name": "Boston Celtics", "price": 100},
                {"name": "LA Clippers", "price": -110},
            ]),
        ]
        self.assertEqual(scan(rows, min_books=2), [])
        self.assertEqual(len(scan(rows, min_books=1)), 2)


if __name__ == "__main__":
    unittest.main()
