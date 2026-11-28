import copy
from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from nba.backtest import (CANDIDATES, DIAGNOSTIC_LINES, ORIGINAL_ID, SPLITS,
                          evaluate_dataset, normalize_rows, paired_date_bootstrap,
                          run, select_candidate, walk_forward)
from nba.models import market_probabilities, predict, resolve_config


def row(pid, game_id, day, season=2025, made=2, attempts=6, minutes=30):
    return {'playerId': str(pid), 'playerName': 'Fixture Player', 'id': str(game_id),
            'date': day + 'T23:00:00Z', 'season': season,
            'seasonType': 'Regular Season', 'fg3m': made, 'fg3a': attempts, 'minutes': minutes}


def dataset():
    rows = []
    for player in range(10):
        for i in range(5):
            rows.append(row(player+1, f'{player}-warm-{i}', f'2024-12-{20+i:02d}', made=i%4))
        for i in range(60):
            day = str(date(2025, 1, 1) + timedelta(days=i))
            rows.append(row(player+1, f'{player}-val-{i}', day, made=(i+player)%5))
        for i in range(25):
            day = str(date(2025, 10, 20) + timedelta(days=i))
            rows.append(row(player+1, f'{player}-test-{i}', day, season=2026, made=(i+player)%4))
    return {'rows': rows, 'status': 'complete', 'cohort': {'asOf': '2024-10-29', 'complete': True},
            'sources': [], 'warnings': [], 'failedPlayerSeasons': []}


class ModelTests(unittest.TestCase):
    def test_original_matches_existing_formula_and_minutes_override(self):
        history = [row(1, i, f'2024-12-{i+1:02d}', made=i%4, attempts=5+i%4, minutes=20+i) for i in range(10)]
        pred = predict(history)
        expected_minutes = sum(r['minutes'] for r in history[-5:]) / 5
        rate = sum(r['fg3a'] for r in history) / sum(r['minutes'] for r in history)
        pct = (sum(r['fg3m'] for r in history)+36)/(sum(r['fg3a'] for r in history)+100)
        self.assertAlmostEqual(pred['expectedThrees'], expected_minutes*rate*pct)
        self.assertAlmostEqual(predict(history, minutes_override=35)['expectedThrees'], 35*rate*pct)
        self.assertIsNone(predict(history[:4]))
        self.assertEqual(predict(list(reversed(history))), pred)

    def test_preregistered_grid_is_fixed_and_has_nb_same_mean(self):
        history = [row(1, i, f'2024-12-{i+1:02d}') for i in range(10)]
        self.assertEqual(len(CANDIDATES), 8)
        original = predict(history)
        for cid in ('opportunity_nb4', 'opportunity_nb10'):
            self.assertEqual(predict(history, cid)['expectedThrees'], original['expectedThrees'])
        with self.assertRaises(ValueError):
            resolve_config({'id': ORIGINAL_ID, 'minutes_window': 99})

    def test_distribution_pushes_and_negative_binomial(self):
        for distribution, shape in [('poisson', None), ('negative_binomial', 4), ('negative_binomial', 10)]:
            prediction = {'expectedThrees': 2., 'distribution': distribution, 'dispersion': shape}
            p = market_probabilities(prediction, 2)
            self.assertAlmostEqual(sum(p.values()), 1.)
            self.assertGreater(p['pushProbability'], 0)
            self.assertEqual(market_probabilities(prediction, 2.5)['pushProbability'], 0)
            prediction['expectedThrees'] = 0
            self.assertEqual(market_probabilities(prediction, 0),
                             {'overProbability': 0., 'underProbability': 0., 'pushProbability': 1.})
        nb = market_probabilities({'expectedThrees': 2., 'distribution': 'negative_binomial', 'dispersion': 4}, 0)
        self.assertAlmostEqual(nb['pushProbability'], (4/6)**4)


class BacktestTests(unittest.TestCase):
    def test_eastern_cutoff_same_day_batch_and_target_minutes_excluded(self):
        raw = [row(1, i, f'2024-12-{i+1:02d}') for i in range(5)]
        raw += [row(1, 'six', '2025-01-01', made=5, minutes=1),
                row(1, 'same-day', '2025-01-01', made=0, minutes=60)]
        data = {'rows': raw}
        normalized, _ = normalize_rows(data, '2026-11-27')
        forecasts = list(walk_forward(normalized, [ORIGINAL_ID], SPLITS['validation'], '2024-10-29'))
        self.assertEqual(len(forecasts), 2)
        self.assertEqual([r['historyAppearances'] for r in forecasts], [5,5])
        self.assertEqual(forecasts[0]['predictions'], forecasts[1]['predictions'])
        prior = row(1, 'late', '2025-01-02')
        prior['date'] = '2025-01-02T03:00:00Z'
        normalized, _ = normalize_rows({'rows':[prior]}, '2025-01-02')
        self.assertEqual(normalized[0]['day'], '2025-01-01')

    def test_season_resets_and_cohort_warmup_not_scored(self):
        raw = [row(1, i, f'2024-10-{22+i:02d}') for i in range(5)]
        raw += [row(1, 'old-target', '2024-10-29'), row(1, 'new-season', '2025-10-25', season=2026)]
        normalized, _ = normalize_rows({'rows':raw}, '2026-11-27')
        forecasts = list(walk_forward(normalized, [ORIGINAL_ID], (None,None), '2024-10-29'))
        self.assertEqual([f['id'] for f in forecasts], ['old-target'])

    def test_nonregular_invalid_and_conflicting_duplicates(self):
        a = row(1, 1, '2025-01-01')
        data = {'rows':[a,{**a,'id':'2','seasonType':'Play In Regular Season'},
                        {**a,'id':'3','minutes':0},{**a,'id':'4','seasonType':'Preseason'}]}
        rows, excluded = normalize_rows(data, '2026-11-27')
        self.assertEqual(len(rows),1)
        self.assertEqual(excluded['nonRegularSeason'],2)
        with self.assertRaises(ValueError):
            normalize_rows({'rows':[a,{**a,'fg3m':3}]},'2026-11-27')

    def test_validation_minimum_and_test_outcomes_cannot_select_model(self):
        insufficient = {c.id:{'appearances':499,'brier':.01 if c.id!=ORIGINAL_ID else .5} for c in CANDIDATES}
        self.assertEqual(select_candidate(insufficient)['modelId'], ORIGINAL_ID)
        a = dataset()
        b = copy.deepcopy(a)
        for target in b['rows']:
            if target['season'] == 2026:
                target['fg3m'] = 6
                target['minutes'] = 1
        first = evaluate_dataset(a, as_of='2026-11-27', bootstrap_replicates=20)
        changed = evaluate_dataset(b, as_of='2026-11-27', bootstrap_replicates=20)
        self.assertEqual(first['selection'], changed['selection'])
        self.assertEqual(first['metrics']['validation'], changed['metrics']['validation'])
        self.assertEqual(first['metrics']['test']['baseline']['appearances'],200)
        self.assertNotEqual(first['metrics']['test']['baseline']['brier'],changed['metrics']['test']['baseline']['brier'])
        self.assertFalse(first['decision']['deploymentChanged'])

    def test_paired_bootstrap_uses_dates_and_is_deterministic(self):
        baseline = [{'day':f'2025-11-{day:02d}','playerId':str(player),'id':str(day),'brier':.2}
                    for day in (1,2,3) for player in range(10)]
        candidate = [{**r,'brier':.18} for r in baseline]
        one = paired_date_bootstrap(baseline,candidate,100)
        self.assertEqual(one,paired_date_bootstrap(baseline,candidate,100))
        self.assertEqual(one['dateClusters'],3)
        self.assertAlmostEqual(one['improvement'],.02)
        self.assertAlmostEqual(one['improvementCI95'][0],.02)

    def test_registry_remembers_exposure_even_when_data_changes(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'fixture.json'
            path.write_text(json.dumps(dataset()))
            first=run(path,Path(td)/'results',Path(td)/'report.md',as_of='2026-11-27')
            self.assertFalse(first['holdoutReused'])
            changed=dataset()
            changed['rows'].append(row(1,'audit','2026-11-01',season=2027))
            path.write_text(json.dumps(changed))
            second=run(path,Path(td)/'results',Path(td)/'report.md',as_of='2026-11-27')
            self.assertTrue(second['holdoutReused'])
            self.assertTrue(second['testExposure']['identicalProtocolReproduction'])
            self.assertTrue(second['decision']['gates']['freshOrIdenticalProtocolEvidence'])
            self.assertNotEqual(first['dataFingerprint'],second['dataFingerprint'])
            self.assertEqual(len(list((Path(td)/'results/runs').iterdir())),2)
            self.assertTrue((Path(td)/'results/latest.json').is_file())

    def test_code_change_after_exposure_cannot_pass_promotion_gate(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'fixture.json'
            path.write_text(json.dumps(dataset()))
            first=run(path,Path(td)/'results',Path(td)/'report.md',as_of='2026-11-27')
            with patch('nba.backtest.code_fingerprints',return_value={'modelCodeHash':'changed','evaluatorCodeHash':'changed'}):
                second=run(path,Path(td)/'results',Path(td)/'report.md',as_of='2026-11-27')
            self.assertTrue(second['holdoutReused'])
            self.assertFalse(second['testExposure']['eligibleEvidence'])
            self.assertFalse(second['decision']['gates']['freshOrIdenticalProtocolEvidence'])
            self.assertEqual(second['decision']['recommendation'],'retain_original')
            registry=json.loads((Path(td)/'results/registry.json').read_text())
            self.assertEqual(registry['runs'][0]['selectedModel'],first['selection']['modelId'])
            self.assertTrue(registry['runs'][0]['selectionFrozenAt'])


if __name__ == '__main__':
    unittest.main()
