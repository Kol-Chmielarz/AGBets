import unittest

from nfl.model_audit import audit_participation_rows


class ParticipationAuditTests(unittest.TestCase):
    def prior_rows(self, count=5):
        return [{
            "player_id": "receiver", "event_id": f"prior{n}",
            "date": f"2025-09-{n + 1:02}", "season": 2025, "position": "WR",
            "stats": {"targets": 4, "receptions": 3, "receiving_yards": 40},
        } for n in range(count)]

    def appearance(self, event="missing", day="2025-09-20", position="WR"):
        return {"player_id": "receiver", "event_id": event, "date": day,
                "season": 2025, "position": position, "offense_snaps": 20, "name": "Receiver"}

    def test_missing_eligible_appearance_is_counted_without_zero_imputation(self):
        history = self.prior_rows()
        report = audit_participation_rows(history, [self.appearance()], (2025,))["2025"]
        self.assertEqual(report["missing_stat_appearances"], 1)
        self.assertEqual(report["eligible_missing_by_market"]["receptions"], 1)
        self.assertEqual(report["eligible_missing_by_market"]["receiving_yards"], 1)
        self.assertEqual(report["eligible_missing_by_market"]["passing_yards"], 0)
        self.assertEqual(len(history), 5)
        self.assertNotIn("actual", report["eligible_missing_examples"][0])

    def test_same_day_result_cannot_supply_fifth_prior_game(self):
        history = self.prior_rows(4)
        history.append({**history[0], "event_id": "same-day", "date": "2025-09-20"})
        report = audit_participation_rows(history, [self.appearance()], (2025,))["2025"]
        self.assertEqual(report["missing_stat_appearances"], 1)
        self.assertEqual(report["eligible_missing_by_market"]["receptions"], 0)

    def test_recorded_zero_outcome_is_not_counted_missing(self):
        history = self.prior_rows()
        history.append({**history[0], "event_id": "zero", "date": "2025-09-20",
                        "stats": {"targets": 0, "receptions": 0, "receiving_yards": 0}})
        report = audit_participation_rows(history, [self.appearance(event="zero")], (2025,))["2025"]
        self.assertEqual(report["missing_stat_appearances"], 0)
        self.assertEqual(report["eligible_recorded_by_market"]["receptions"], 1)

    def test_eligibility_uses_prior_position_and_deduplicates_appearance(self):
        row = self.appearance(position="QB")
        report = audit_participation_rows(self.prior_rows(), [row, row], (2025,))["2025"]
        self.assertEqual(report["mapped_offensive_appearances"], 1)
        self.assertEqual(report["eligible_missing_by_market"]["receptions"], 1)
        self.assertEqual(report["eligible_missing_by_market"]["passing_yards"], 0)


if __name__ == "__main__":
    unittest.main()
