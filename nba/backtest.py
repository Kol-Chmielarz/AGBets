"""Chronological, validation-selected NBA 3PM research evaluation.

Run: python3 -m nba.backtest --data data/history/nba_3pm.json
Diagnostic thresholds are not historical betting lines. No ROI is estimated.
"""
import argparse
from collections import defaultdict
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
from itertools import groupby
import json
import math
from pathlib import Path
import random
import re
from zoneinfo import ZoneInfo

from nba.models import (CANDIDATES, CONFIG_BY_ID, ORIGINAL_ID, count_log_probability,
                        finite_number, game_day, market_probabilities, predict)

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_VERSION = 1
MIN_VALIDATION_APPEARANCES = 500
DIAGNOSTIC_LINES = (0.5, 1.5, 2.5, 3.5, 4.5)
SPLITS = {'train': (None, '2025-01-01'), 'validation': ('2025-01-01', '2025-07-01'),
          'test': ('2025-07-01', '2026-07-01'), 'audit': ('2026-07-01', None)}
BOOTSTRAP_SEED = 20261127


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def preregistration():
    return {'version': SCHEMA_VERSION, 'candidates': [asdict(c) for c in CANDIDATES],
            'splits': SPLITS, 'diagnosticLines': DIAGNOSTIC_LINES,
            'selectionMetric': 'Mean appearance-level Brier over five fixed half-lines',
            'minimumValidationAppearances': MIN_VALIDATION_APPEARANCES,
            'minimumPriorAppearances': 5, 'bootstrapSeed': BOOTSTRAP_SEED,
            'bootstrapUnit': 'Eastern game date, paired candidate-minus-original losses',
            'promotionGate': {'minimumTestAppearances': 1000, 'minimumRelativeBrierImprovement': .01,
                              'minimumAbsoluteBrierImprovementCILower': 0,
                              'maximumRelativeMaeDeterioration': .02}}


def normalize_rows(dataset, as_of):
    rows, by_id = [], {}
    excluded = defaultdict(int)
    conflicting = []
    for raw in dataset.get('rows', []):
        day = game_day(raw.get('date'))
        if not day:
            excluded['invalid'] += 1
            continue
        if day >= as_of:
            excluded['onOrAfterAsOf'] += 1
            continue
        season_type = str(raw.get('seasonType', 'regular')).lower()
        regular = season_type in {'2', 'regular'} or (season_type.endswith('regular season') and
                    not re.search(r'preseason|play.?in|all.star', season_type))
        if not regular:
            excluded['nonRegularSeason'] += 1
            continue
        stats = {k: finite_number(raw.get(k)) for k in ('minutes', 'fg3m', 'fg3a')}
        try:
            season = int(raw['season'])
        except (KeyError, ValueError, TypeError):
            excluded['invalid'] += 1
            continue
        player_id = str(raw.get('playerId') or '')
        game_id = str(raw.get('gameId') or raw.get('id') or '')
        if (not player_id or not game_id or any(v is None for v in stats.values()) or
                stats['minutes'] <= 0 or not 0 <= stats['fg3m'] <= stats['fg3a'] <= 60 or
                not stats['fg3m'].is_integer() or not stats['fg3a'].is_integer()):
            excluded['invalid'] += 1
            continue
        row = {**raw, **stats, 'playerId': player_id, 'id': game_id, 'gameId': game_id,
               'season': season, 'day': day}
        identity = (player_id, game_id)
        signature = (season, day, stats['minutes'], stats['fg3m'], stats['fg3a'])
        if identity in by_id:
            excluded['duplicate'] += 1
            if by_id[identity] != signature:
                conflicting.append(identity)
            continue
        by_id[identity] = signature
        rows.append(row)
    if conflicting:
        raise ValueError(f'Conflicting duplicate player-game records: {len(conflicting)}. Resolve data before evaluation.')
    rows.sort(key=lambda r: (r['day'], r['playerId'], r['id']))
    return rows, dict(excluded)


def walk_forward(rows, config_ids, interval, score_from):
    """A whole ET date is scored before any outcomes from that date enter history."""
    histories = defaultdict(list)
    start, end = interval
    for day, day_group in groupby(sorted(rows, key=lambda r: (r['day'], r['playerId'], r['id'])), key=lambda r: r['day']):
        batch = list(day_group)
        if day >= score_from and (start is None or day >= start) and (end is None or day < end):
            for row in batch:
                history = histories[(row['playerId'], row['season'])]
                if len(history) < 5:
                    continue
                forecasts = {cid: predict(history, cid) for cid in config_ids}
                if any(p is None for p in forecasts.values()):
                    continue
                yield {'day': day, 'playerId': row['playerId'], 'id': row['id'],
                       'actual': int(row['fg3m']), 'historyAppearances': len(history), 'predictions': forecasts}
        for row in batch:
            histories[(row['playerId'], row['season'])].append(row)


def scored_record(record, prediction):
    probabilities = [market_probabilities(prediction, line)['overProbability'] for line in DIAGNOSTIC_LINES]
    outcomes = [int(record['actual'] > line) for line in DIAGNOSTIC_LINES]
    losses = [(p - y) ** 2 for p, y in zip(probabilities, outcomes)]
    log_losses = [-math.log(max(1e-12, min(1 - 1e-12, p if y else 1 - p)))
                  for p, y in zip(probabilities, outcomes)]
    error = prediction['expectedThrees'] - record['actual']
    return {'day': record['day'], 'playerId': record['playerId'], 'id': record['id'],
            'actual': record['actual'], 'expected': prediction['expectedThrees'],
            'brier': sum(losses) / len(losses), 'logLoss': sum(log_losses) / len(log_losses),
            'absoluteError': abs(error), 'squaredError': error * error,
            'countNegativeLogLikelihood': -max(math.log(1e-15), count_log_probability(prediction, record['actual'])),
            'probabilities': probabilities, 'outcomes': outcomes}


def metrics(records):
    n = len(records)
    if not n:
        return {'appearances': 0, 'players': 0, 'dates': 0, 'dateRange': None,
                'brier': None, 'logLoss': None, 'mae': None, 'rmse': None,
                'countNegativeLogLikelihood': None, 'perLine': [], 'calibration': []}
    per_line = []
    bins = [{'bin': i, 'lower': i / 10, 'upper': (i + 1) / 10,
             'thresholdObservations': 0, 'predictedSum': 0., 'actualSum': 0.} for i in range(10)]
    for index, line in enumerate(DIAGNOSTIC_LINES):
        ps = [r['probabilities'][index] for r in records]
        ys = [r['outcomes'][index] for r in records]
        per_line.append({'line': line, 'appearances': n, 'predictedOver': sum(ps) / n,
                         'observedOver': sum(ys) / n, 'brier': sum((p-y)**2 for p,y in zip(ps,ys)) / n,
                         'logLoss': sum(-math.log(max(1e-12, min(1-1e-12, p if y else 1-p))) for p,y in zip(ps,ys)) / n})
        for p, y in zip(ps, ys):
            bucket = bins[min(9, max(0, int(p * 10)))]
            bucket['thresholdObservations'] += 1
            bucket['predictedSum'] += p
            bucket['actualSum'] += y
    calibration = []
    for bucket in bins:
        count = bucket['thresholdObservations']
        calibration.append({'lower': bucket['lower'], 'upper': bucket['upper'],
                            'thresholdObservations': count,
                            'predicted': bucket['predictedSum'] / count if count else None,
                            'observed': bucket['actualSum'] / count if count else None})
    return {'appearances': n, 'players': len({r['playerId'] for r in records}),
            'dates': len({r['day'] for r in records}),
            'dateRange': [min(r['day'] for r in records), max(r['day'] for r in records)],
            'brier': sum(r['brier'] for r in records) / n,
            'logLoss': sum(r['logLoss'] for r in records) / n,
            'mae': sum(r['absoluteError'] for r in records) / n,
            'rmse': math.sqrt(sum(r['squaredError'] for r in records) / n),
            'countNegativeLogLikelihood': sum(r['countNegativeLogLikelihood'] for r in records) / n,
            'perLine': per_line, 'calibration': calibration}


def select_candidate(validation):
    """Selection reads validation metrics only; ties use preregistered order."""
    count = validation[ORIGINAL_ID]['appearances']
    if count < MIN_VALIDATION_APPEARANCES:
        return {'modelId': ORIGINAL_ID, 'eligible': False, 'validationAppearances': count,
                'reason': f'Fewer than {MIN_VALIDATION_APPEARANCES} validation appearances; retain original.'}
    best = min(CANDIDATES, key=lambda c: (validation[c.id]['brier'], CANDIDATES.index(c)))
    return {'modelId': best.id, 'label': best.label, 'eligible': True,
            'validationAppearances': count, 'validationBrier': validation[best.id]['brier'],
            'reason': 'Lowest mean validation Brier over fixed diagnostic half-lines; no test tuning.'}


def paired_date_bootstrap(baseline, candidate, replicates=1000):
    if len(baseline) != len(candidate):
        raise ValueError('Paired evaluation requires the same appearances.')
    groups = defaultdict(lambda: [0., 0])
    for base, cand in zip(baseline, candidate):
        if (base['day'], base['playerId'], base['id']) != (cand['day'], cand['playerId'], cand['id']):
            raise ValueError('Paired evaluation identities differ.')
        groups[base['day']][0] += base['brier'] - cand['brier']
        groups[base['day']][1] += 1
    blocks = list(groups.values())
    if len(blocks) < 2 or replicates < 1:
        return {'method': 'Paired Eastern-date cluster percentile bootstrap', 'replicates': replicates,
                'seed': BOOTSTRAP_SEED, 'dateClusters': len(blocks), 'improvement': None,
                'improvementCI95': None}
    rng = random.Random(BOOTSTRAP_SEED)
    draws = []
    for _ in range(replicates):
        sampled = [blocks[rng.randrange(len(blocks))] for _ in blocks]
        draws.append(sum(b[0] for b in sampled) / sum(b[1] for b in sampled))
    draws.sort()
    return {'method': 'Paired Eastern-date cluster percentile bootstrap; positive favors candidate',
            'replicates': replicates, 'seed': BOOTSTRAP_SEED, 'dateClusters': len(blocks),
            'improvement': sum(b[0] for b in blocks) / sum(b[1] for b in blocks),
            'improvementCI95': [draws[int(.025 * (len(draws)-1))], draws[int(.975 * (len(draws)-1))]],
            'limitation': 'Clusters preserve same-day player/game dependence, but not all dependence across dates or selection uncertainty.'}


def evaluate_dataset(dataset, as_of=None, holdout_reused=False, bootstrap_replicates=1000, before_test=None):
    as_of = as_of or datetime.now(ZoneInfo('America/New_York')).date().isoformat()
    score_from = dataset.get('cohort', {}).get('asOf')
    if not score_from or score_from >= SPLITS['validation'][0]:
        raise ValueError('A cohort frozen before validation is required.')
    rows, excluded = normalize_rows(dataset, as_of)
    candidates = [c.id for c in CANDIDATES]
    all_metrics = {}
    for split in ('train', 'validation'):
        scores = {cid: [] for cid in candidates}
        for record in walk_forward(rows, candidates, SPLITS[split], score_from):
            for cid, prediction in record['predictions'].items():
                scores[cid].append(scored_record(record, prediction))
        all_metrics[split] = {'byModel': {cid: metrics(records) for cid, records in scores.items()}}
    selection = select_candidate(all_metrics['validation']['byModel'])
    selected_id = selection['modelId']
    exposure = before_test(selection) if before_test else {
        'eligibleEvidence': not holdout_reused, 'identicalProtocolReproduction': False,
        'reason': 'No prior test exposure declared.' if not holdout_reused else 'Previously exposed test without an identical registered protocol.'}
    tested_ids = list(dict.fromkeys([ORIGINAL_ID, selected_id]))
    comparison = {}
    for split in ('test', 'audit'):
        scores = {cid: [] for cid in tested_ids}
        for record in walk_forward(rows, tested_ids, SPLITS[split], score_from):
            for cid, prediction in record['predictions'].items():
                scores[cid].append(scored_record(record, prediction))
        base = metrics(scores[ORIGINAL_ID])
        candidate = metrics(scores[selected_id])
        all_metrics[split] = {'baseline': base, 'candidate': candidate}
        ci = paired_date_bootstrap(scores[ORIGINAL_ID], scores[selected_id], bootstrap_replicates)
        comparison[split] = {**ci,
            'relativeBrierImprovement': (base['brier'] - candidate['brier']) / base['brier'] if base['brier'] else None,
            'relativeMaeDeterioration': (candidate['mae'] - base['mae']) / base['mae'] if base['mae'] else None}
    reliability = (dataset.get('status') == 'complete' and dataset.get('cohort', {}).get('complete') is True and
                   not dataset.get('failedPlayerSeasons') and not excluded.get('invalid') and
                   not any(s.get('stale') for s in dataset.get('sources', []) if isinstance(s, dict)))
    test = all_metrics['test']['candidate']
    comp = comparison['test']
    interval = comp['improvementCI95']
    gates = {
        'differentCandidate': selected_id != ORIGINAL_ID,
        'enoughValidation': selection['eligible'], 'enoughTest': test['appearances'] >= 1000,
        'relativeBrierImprovement': comp['relativeBrierImprovement'] is not None and comp['relativeBrierImprovement'] >= .01,
        'positivePairedCI': interval is not None and interval[0] > 0,
        'maeWithinTolerance': comp['relativeMaeDeterioration'] is not None and comp['relativeMaeDeterioration'] <= .02,
        'datasetReliable': reliability,
        'freshOrIdenticalProtocolEvidence': bool(exposure.get('eligibleEvidence')),
    }
    passes = all(gates.values())
    decision = {'recommendation': 'candidate_passes_predeclared_gate' if passes else 'retain_original',
                'deploymentChanged': False, 'gates': gates,
                'reason': 'Candidate passes the predeclared statistical gate; deployment is a separate explicit decision.' if passes else
                          'Retain original: ' + ', '.join(k for k, passed in gates.items() if not passed) + '.',
                'bettingEdgeEstablished': False}
    warnings = list(dataset.get('warnings', [])) + list(dataset.get('sourceFidelity', {}).get('limitations', [])) + [
        'Five fixed half-lines are diagnostic thresholds, not observed historical sportsbook offers. No ROI, executable edge, or closing-line value is estimated.',
        'Features use prior completed appearances in the same season only; actual target minutes, injury updates, and present-day rosters are not inputs.',
        'Historical box scores were retrieved retrospectively and can contain corrections unavailable before the game. This is not an archived point-in-time market replay.',
        'Reported samples are unique player-game appearances; the five correlated threshold outcomes are averaged within each appearance.',
        'Model selection occurs only on validation; only the selected candidate and original are evaluated on test. Audit results do not alter selection.',
    ]
    if holdout_reused:
        warnings.append('The fixed test period was exposed by an earlier run. This is a repeat assessment, not a fresh untouched holdout.')
    return {'schemaVersion': SCHEMA_VERSION, 'createdAt': datetime.now(timezone.utc).isoformat(),
            'asOf': as_of, 'datasetCreatedAt': dataset.get('createdAt'),
            'dataFingerprint': fingerprint(dataset.get('rows', [])),
            'configFingerprint': fingerprint(preregistration()), 'preregistration': preregistration(),
            'cohort': dataset.get('cohort', {}), 'sourceCount': len(dataset.get('sources', [])),
            'dataSummary': {'inputRows': len(dataset.get('rows', [])), 'appearances': len(rows),
                            'players': len({r['playerId'] for r in rows}), 'excluded': excluded,
                            'reliable': reliability, 'status': dataset.get('status'),
                            'emptyPlayerSeasons': len(dataset.get('emptyPlayerSeasons', [])),
                            'failedPlayerSeasons': len(dataset.get('failedPlayerSeasons', [])),
                            'reliabilityScope': 'Observed eligible appearances only; empty player-seasons are unresolved coverage, not imputed zero outcomes.'},
            'selection': selection, 'selectedConfig': asdict(CONFIG_BY_ID[selected_id]),
            'metrics': all_metrics, 'comparison': comparison, 'decision': decision,
            'holdoutReused': holdout_reused, 'testExposure': exposure, 'warnings': warnings}


def markdown_report(report):
    def fmt(value, digits=4):
        return f'{value:.{digits}f}' if isinstance(value, (int, float)) else 'unavailable'
    selection = report['selection']
    lines = ['# NBA made-threes model evaluation', '',
             f"Generated {report['createdAt']}. Scored data ends before {report['asOf']} (Eastern).", '',
             f"**Decision:** {report['decision']['reason']}",
             '**This evaluation does not demonstrate profitable betting or estimate ROI.**', '',
             '## Cohort and time split', '', report['cohort'].get('definition', 'Cohort definition unavailable.'), '',
             f"Cohort frozen as of {report['cohort'].get('asOf')}; {report['dataSummary']['players']} players and {report['dataSummary']['appearances']:,} valid appearances in the input.",
             'Train: before Jan 1, 2025. Validation: Jan 1–Jun 30, 2025. Test: Jul 1, 2025–Jun 30, 2026. Later audit: Jul 1, 2026 onward.',
             'History resets each season. At least five prior appearances are required; the whole target Eastern date is excluded from features.', '',
             '## Validation selection', '',
             f"Selected configuration: **{selection['modelId']}**. {selection['reason']}",
             'Candidates were fixed before test evaluation. Lower Brier is better; five diagnostic half-lines (0.5–4.5) are averaged within each appearance.', '',
             '| Configuration | Appearances | Brier | MAE | RMSE |', '| --- | ---: | ---: | ---: | ---: |']
    for config in CANDIDATES:
        m = report['metrics']['validation']['byModel'][config.id]
        lines.append(f"| {config.id} | {m['appearances']:,} | {fmt(m['brier'])} | {fmt(m['mae'])} | {fmt(m['rmse'])} |")
    lines += ['', '## Test assessment', '',
              '**Previously exposed test period:** ' + ('Yes; this is a rerun, not a new holdout.' if report['holdoutReused'] else 'No prior exposure recorded in the local registry.'), '',
              '| Model | Appearances | Brier | Log loss | Count MAE | Count RMSE |',
              '| --- | ---: | ---: | ---: | ---: | ---: |']
    for label in ('baseline', 'candidate'):
        m = report['metrics']['test'][label]
        lines.append(f"| {label} | {m['appearances']:,} | {fmt(m['brier'])} | {fmt(m['logLoss'])} | {fmt(m['mae'])} | {fmt(m['rmse'])} |")
    comp = report['comparison']['test']
    ci = comp['improvementCI95']
    lines += ['', f"Absolute Brier improvement (original minus candidate): {fmt(comp['improvement'], 6)}.",
              f"Paired date-cluster bootstrap 95% interval: {('[%s, %s]' % (fmt(ci[0],6),fmt(ci[1],6))) if ci else 'unavailable'}; {comp['dateClusters']} date clusters, {comp['replicates']} replicates, fixed seed {comp['seed']}.",
              'This interval retains within-date dependence; it does not capture all dependence across dates or model-selection uncertainty.', '',
              '### Diagnostic thresholds and calibration', '',
              '| Fixed line | Appearances | Predicted Over | Observed Over | Candidate Brier |',
              '| --- | ---: | ---: | ---: | ---: |']
    for m in report['metrics']['test']['candidate']['perLine']:
        lines.append(f"| {m['line']} | {m['appearances']} | {fmt(m['predictedOver'])} | {fmt(m['observedOver'])} | {fmt(m['brier'])} |")
    lines += ['', '| Probability bin | Threshold observations | Predicted | Observed |', '| --- | ---: | ---: | ---: |']
    for m in report['metrics']['test']['candidate']['calibration']:
        lines.append(f"| {m['lower']:.1f}–{m['upper']:.1f} | {m['thresholdObservations']} | {fmt(m['predicted'])} | {fmt(m['observed'])} |")
    lines += ['', 'Calibration observation counts include five correlated thresholds per appearance and must not be treated as independent sample sizes.', '',
              '## Later audit', '', '| Model | Appearances | Brier | MAE |', '| --- | ---: | ---: | ---: |']
    for label in ('baseline', 'candidate'):
        m = report['metrics']['audit'][label]
        lines.append(f"| {label} | {m['appearances']:,} | {fmt(m['brier'])} | {fmt(m['mae'])} |")
    lines += ['', 'The audit measures later behavior of the already selected configuration; it is not used to tune or select a model.', '',
              '## Limits and reproducibility', ''] + ['- ' + w for w in report['warnings']]
    lines += ['', f"Dataset fingerprint: `{report['dataFingerprint']}`.",
              f"Configuration fingerprint: `{report['configFingerprint']}`.",
              'Machine-readable candidate parameters, per-line metrics, calibration, gate decisions, and fingerprints are retained in `data/backtests/latest.json` and the per-run archive.',
              'Future runs reuse these same fixed splits and disclose exposure. They make no paid calls; collecting new outcomes does not make the old test period untouched again.', '']
    return '\n'.join(lines)


def atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.tmp')
    temp.write_text(json.dumps(payload, indent=2, allow_nan=False) + '\n')
    temp.replace(path)


def code_fingerprints():
    return {'modelCodeHash': hashlib.sha256((ROOT / 'nba/models.py').read_bytes()).hexdigest(),
            'evaluatorCodeHash': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}


def run(data_path, output_dir=None, report_path=None, as_of=None):
    data_path = Path(data_path)
    output_dir = Path(output_dir or ROOT / 'data' / 'backtests')
    report_path = Path(report_path or ROOT / 'docs' / 'NBA-BACKTEST.md')
    dataset = json.loads(data_path.read_text())
    output_dir.mkdir(parents=True, exist_ok=True)
    registry_path = output_dir / 'registry.json'
    registry = json.loads(registry_path.read_text()) if registry_path.exists() else {'runs': []}
    reused = any(r.get('testExposed') for r in registry['runs'])
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    # Fingerprint all historical rows needed to derive test features, not just
    # target outcomes. Later audit rows can change without changing this evidence.
    test_rows = [r for r in dataset.get('rows', []) if game_day(r.get('date')) and game_day(r['date']) < SPLITS['test'][1]]
    entry = {'runId': run_id, 'dataFingerprint': fingerprint(dataset.get('rows', [])),
             'configFingerprint': fingerprint(preregistration()), 'testPeriod': SPLITS['test'],
             'testDataFingerprint': fingerprint(test_rows), **code_fingerprints(),
             'testExposed': False, 'status': 'validation_started', 'holdoutReused': reused}
    registry['runs'].append(entry)
    atomic_json(registry_path, registry)

    def register_before_test(selection):
        entry['selectedModel'] = selection['modelId']
        entry['selectionFrozenAt'] = datetime.now(timezone.utc).isoformat()
        protocol_keys = ('configFingerprint', 'modelCodeHash', 'evaluatorCodeHash', 'testDataFingerprint', 'selectedModel')
        prior = next((r for r in registry['runs'][:-1] if r.get('status') == 'completed' and
                      r.get('eligibleEvidence') and all(r.get(k) == entry[k] for k in protocol_keys)), None)
        eligible = not reused or prior is not None
        exposure = {'eligibleEvidence': eligible, 'identicalProtocolReproduction': bool(reused and prior),
                    'firstEvidenceRunId': prior.get('firstEvidenceRunId', prior['runId']) if prior else (run_id if not reused else None),
                    'reason': ('Exact reproduction of registered first-pass protocol, selection, and test inputs.' if prior else
                               'First recorded test exposure; protocol and selected model frozen before scoring.' if not reused else
                               'Code, configuration, selection, or test inputs differ after test exposure; new future data is required.')}
        entry.update(testExposed=True, status='test_started', eligibleEvidence=eligible,
                     firstEvidenceRunId=exposure['firstEvidenceRunId'])
        atomic_json(registry_path, registry)
        return exposure

    report = evaluate_dataset(dataset, as_of=as_of, holdout_reused=reused, before_test=register_before_test)
    report['runId'] = run_id
    report['datasetPath'] = str(data_path.resolve())
    report['protocol'] = {k: entry[k] for k in ('modelCodeHash', 'evaluatorCodeHash', 'testDataFingerprint', 'selectionFrozenAt')}
    text = markdown_report(report)
    archive = output_dir / 'runs' / run_id
    atomic_json(archive / 'report.json', report)
    (archive / 'report.md').write_text(text)
    atomic_json(output_dir / 'latest.json', report)
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(text)
    entry['status'] = 'completed'
    entry['selectedModel'] = report['selection']['modelId']
    atomic_json(registry_path, registry)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', default=str(ROOT / 'data/history/nba_3pm.json'))
    args = parser.parse_args()
    report = run(args.data)
    print(json.dumps({'selectedModel': report['selection']['modelId'], 'decision': report['decision'],
                      'validationAppearances': report['selection']['validationAppearances'],
                      'testAppearances': report['metrics']['test']['candidate']['appearances'],
                      'holdoutReused': report['holdoutReused'], 'report': str(ROOT / 'docs/NBA-BACKTEST.md')}, indent=2))


if __name__ == '__main__':
    main()
