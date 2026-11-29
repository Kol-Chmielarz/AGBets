import copy
import csv
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest

from nfl.model_v2 import (CORE, MARKETS, RidgeAccumulator, build_features,
                          evaluate_walk_forward, feature_vector, predict,
                          select_and_report, solve_positive_definite, paired_week_bootstrap, live_as_of, load_dataset, forecast_for_game)


def prior_rows(count=8):
    beginning = date(2025, 9, 1)
    return [{"player_id": "p", "event_id": str(i), "date": (beginning + timedelta(days=7*i)).isoformat(),
             "team": "AAA", "opponent": "BBB", "position": "QB",
             "stats": {"completions": 20 + i, "passing_attempts": 30 + i, "passing_yards": 200 + 10*i},
             "usage": {"offense_snaps": 60 + i, "offense_pct": .9 + i/100}}
            for i in range(count)]


def team_rows(rows):
    return [{**r, "stats": {**r["stats"], "offense_snaps": 70}} for r in rows]


class FeatureTests(unittest.TestCase):
    def setUp(self):
        self.history = prior_rows()
        self.target = {"player_id": "p", "event_id": "future", "date": "2025-11-01", "team": "AAA", "opponent": "BBB", "home": 1}
        self.teams = team_rows(self.history)

    def features(self, history=None, target=None, own=None, opp=None, advanced=None):
        return build_features(history or self.history, target or self.target, "completions", own or self.teams, opp or self.teams, self.teams, advanced_history=advanced)

    def test_target_workload_and_outcome_never_change_inputs(self):
        first, _ = self.features()
        changed = {**self.target, "stats": {"completions": 999, "passing_attempts": 999}, "usage": {"offense_snaps": 999}, "position": "WR"}
        second, _ = self.features(target=changed)
        self.assertEqual(first, second)
        self.assertNotIn("actual", first)

    def test_same_day_and_future_results_are_excluded_everywhere(self):
        original, _ = self.features()
        contaminant = {**self.history[-1], "date": self.target["date"], "stats": {"completions": 9999, "passing_attempts": 9999, "offense_snaps": 999}}
        later = {**contaminant, "date": "2025-12-01"}
        result, meta = self.features(history=self.history+[contaminant,later], own=self.teams+[contaminant], opp=self.teams+[later])
        self.assertEqual(result, original)
        self.assertLess(meta["last_history_date"], self.target["date"])

    def test_actual_prior_snaps_and_defense_change_their_feature_blocks(self):
        before, _ = self.features()
        history = copy.deepcopy(self.history)
        for row in history[-3:]:
            row["usage"]["offense_snaps"] = 12
        defense = copy.deepcopy(self.teams)
        for row in defense[-5:]:
            row["stats"]["completions"] = 40
        after, _ = self.features(history=history, opp=defense)
        self.assertEqual(before["base"], after["base"])
        self.assertNotEqual(before["snaps3"], after["snaps3"])
        self.assertNotEqual(before["opponent_allowed5"], after["opponent_allowed5"])

    def test_advanced_metrics_are_prior_only(self):
        past = {"date": "2025-10-01", "offense": {"epa_per_play": .1}, "defense": {"epa_per_play": -.1}}
        future = {"date": self.target["date"], "offense": {"epa_per_play": 99}, "defense": {"epa_per_play": 99}}
        result, _ = self.features(advanced={"AAA": [past, future], "BBB": [past, future]})
        self.assertEqual(result["advanced_offense_epa_per_play"], .1)
        self.assertEqual(result["advanced_defense_epa_per_play"], -.1)

    def test_injury_adapter_is_strict_and_unknown_is_not_healthy(self):
        class Adapter:
            def features(self, game_id, player_id, team, mode):
                self.mode = mode
                return {"features": {"questionable": None, "team_out": 2}, "meta": {"usable_reports": 1}}
        adapter = Adapter()
        features, meta = build_features(self.history, self.target, "completions", self.teams, self.teams, self.teams, adapter)
        self.assertEqual(adapter.mode, "strict")
        self.assertIsNone(features["inj_questionable"])
        self.assertEqual(features["inj_team_out"], 2)
        self.assertEqual(meta["injury_usable_reports"], 1)
        self.assertEqual(feature_vector({"a": None}, ["a"]), [0., 1.])
        self.assertEqual(feature_vector({"a": 0}, ["a"]), [0., 0.])

    def test_pregame_out_report_withholds_preview_without_zero_outcome(self):
        class OutAdapter:
            def features(self, *args, **kwargs):
                return {"features": {"injury_player_out": 1}, "meta": {"usable_reports": 1, "player_status_known": True}}
        game = {"gameday": self.target["date"], "gametime": "13:00", "home_team": "AAA", "away_team": "BBB"}
        data = {"rows": self.history, "games": {"future": game}, "team_plays": {}, "advanced": {}}
        model = {"markets": {"completions": {"method": "mean_last5"}}, "trained_through": "2025-10-20", "fitted_at": "2025-10-21T00:00:00Z", "config_frozen_at": "2025-10-21T00:00:00Z"}
        result = forecast_for_game(data, model, "p", "completions", self.target, OutAdapter())
        self.assertFalse(result["available"])
        self.assertEqual(result["availability"], "reported_out")
        self.assertIsNone(result["mean"])


class RegressionTests(unittest.TestCase):
    def test_live_cutoff_never_exceeds_observation_or_kickoff(self):
        now = datetime(2026, 11, 27, 20, tzinfo=timezone.utc)
        game = {"gameday": "2026-11-29", "gametime": "13:00"}
        self.assertEqual(live_as_of(game, "2026-11-30T20:00:00Z", now), now.isoformat())
        self.assertEqual(live_as_of(game, "2026-11-26T20:00:00Z", now), "2026-11-26T20:00:00+00:00")
        with self.assertRaises(ValueError):
            live_as_of(game, "2026-11-26T20:00:00", now)

    def test_week_block_bootstrap_is_paired_and_deterministic(self):
        rows = [{"season": 2026, "week": week, "actual": 10, "predictions": {"mean_last5": 8, "selected": 9}} for week in range(1, 6)]
        first = paired_week_bootstrap(rows, "selected", repetitions=100)
        self.assertEqual(first, paired_week_bootstrap(rows, "selected", repetitions=100))
        self.assertEqual(first["clusters"], 5)
        self.assertEqual(first["mae_improvement_95"], [1., 1.])
        self.assertEqual(first["relative_mae_improvement_pct_95"], [50., 50.])

    def test_ridge_learns_signal_and_preserves_training_boundary(self):
        pool = RidgeAccumulator(["x", "unused"])
        for i in range(80):
            pool.add({"x": i, "unused": None}, 2*i+3, "2025-10-01")
        fitted = pool.fit(.03)
        self.assertLess(abs(predict(fitted, {"x": 42, "unused": None}) - 87), 1)
        self.assertEqual(fitted["trained_through"], "2025-10-01")
        self.assertEqual(fitted["n"], 80)

    def test_cholesky_solves_correlated_covariance(self):
        values = solve_positive_definite([[2,1],[1,3]], [1,2])
        self.assertAlmostEqual(values[0], .2)
        self.assertAlmostEqual(values[1], .6)

    def test_targets_in_same_week_never_enter_each_others_fitted_model(self):
        examples = []
        for season, week, stamp in [(2024,1,"2024-09-08"),(2024,2,"2024-09-15"),(2025,1,"2025-09-07")]:
            for i in range(25):
                f = {"base": 20+i/10, "mean5": 21, "mean10": 22, "last3_delta": 1, "std5": 2, "history_n": 10,
                     "volume5": 30, "efficiency10": .7, "projected_snaps": 60}
                examples.append({"market": "completions", "season": season, "week": week, "date": stamp,
                                 "features": f, "actual": 20+i%7, "actual_volume": 30, "actual_snaps": 60,
                                 "baseline": 21, "weighted_baseline": f["base"]})
        first, *_ = evaluate_walk_forward(examples, alphas=(.3,))
        changed = copy.deepcopy(examples)
        changed[-10]["actual"] = 10000
        second, *_ = evaluate_walk_forward(changed, alphas=(.3,))
        self.assertEqual([r["predictions"] for r in first[-25:]], [r["predictions"] for r in second[-25:]])
        self.assertTrue(all(r["training_through"] < r["date"] for r in first[-25:]))

    def test_reference_outcomes_cannot_select_configuration(self):
        rows = []
        for market in MARKETS:
            for season, week in [(2025,1),(2025,14),(2026,1)]:
                rows.append({"market": market, "season": season, "week": week, "actual": 10,
                             "predictions": {"mean_last5": 8, "weighted": 9, "history@0.3": 10},
                             "corrected_outcome": False, "actual_volume": 20, "projected_volume": 20, "actual_snaps": 60, "projected_snaps": 60,
                             "features": {"volume5": 19, "snaps5": 59}, "meta": {"injury_usable_reports": 0}})
        first, _ = select_and_report(rows)
        changed = copy.deepcopy(rows)
        for r in changed:
            if r["season"] == 2026:
                r["actual"] = 1000
        second, _ = select_and_report(changed)
        self.assertEqual(first, second)
        self.assertTrue(all(c["method"] == "history@0.3" for c in first.values()))


class OverlayContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name) / "history"
        self.directory.mkdir()
        self.write("player_stats", [{"season": 2025, "season_type": "REG", "week": 1, "game_id": "g", "player_id": "qb", "player_display_name": "QB", "position": "QB", "team": "KC", "opponent_team": "BUF", "completions": 20, "attempts": 30}])
        self.write("schedules", [{"game_id": "g", "season": 2025, "game_type": "REG", "week": 1, "gameday": "2025-09-07", "home_team": "KC", "away_team": "BUF", "home_score": 20, "away_score": 10}])
        self.write("rosters", [{"gsis_id": "qb", "pfr_id": "qb-pfr", "team": "KC"}])
        self.write("snap_counts", [{"game_id": "g", "game_type": "REG", "pfr_player_id": "qb-pfr", "team": "KC", "offense_snaps": 60, "offense_pct": 1}])
        self.overlay = Path(self.temp.name) / "overlay.json"
        self.row = {"player_id": "wr", "event_id": "g", "date": "2025-09-07", "position": "WR", "team": "KC", "opponent": "BUF", "completed": True,
                    "offense_snaps": 7, "offense_snap_pct": .1,
                    "stats": {"receptions": 0, "receiving_yards": 0, "targets": 0},
                    "reconciliation": {"response_sha256": "a"*64, "zero_inference": False}}

    def tearDown(self):
        self.temp.cleanup()

    def write(self, dataset, rows):
        with (self.directory / f"2025-{dataset}.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    def load(self, row):
        self.overlay.write_text(json.dumps({"rows": [row]}))
        return load_dataset(self.directory, self.overlay, seasons=(2025,))

    def test_verified_zero_and_master_id_snap_fallback_are_preserved(self):
        dataset = self.load(self.row)
        repaired = next(r for r in dataset["rows"] if r["player_id"] == "wr")
        self.assertEqual(repaired["stats"]["receptions"], 0)
        self.assertEqual(repaired["usage"], {"offense_snaps": 7, "offense_pct": .1})
        self.assertEqual(dataset["overlay"]["rows_added"], 1)

    def test_unverified_or_wrong_game_corrections_are_rejected(self):
        for edit in ({"reconciliation": {"zero_inference": False}}, {"completed": False}, {"opponent": "LA"}, {"reconciliation": {"response_sha256": "a"*64, "zero_inference": True}}):
            with self.subTest(edit=edit):
                dataset = self.load({**self.row, **edit})
                self.assertEqual(dataset["overlay"]["rows_added"], 0)
                self.assertEqual(dataset["overlay"]["rows_rejected"], 1)


if __name__ == "__main__":
    unittest.main()
