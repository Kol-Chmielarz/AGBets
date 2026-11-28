"""Choose NBA minutes strategies by validation minutes MAE, never count Brier.

Run ``python3 -m nba.minutes_experiment --data data/history/nba_3pm_clean.json``.
The fixed strategy registry is written to plan.json before fitting/scoring.
Reference/audit dates were exposed in previous experiments. They are diagnostic
replays only and are evaluated after the selected strategy is frozen. Nothing
in this module promotes a model or modifies live research configuration.
"""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
from itertools import groupby
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np

from nba.backtest import normalize_rows, scored_record, metrics
from nba.history import atomic_json
from nba.minutes_features import minutes_features, fit_minutes, predict_minutes
from nba.models import predict as baseline_predict
from nba.regression import fit_transformer, transform


ROOT = Path(__file__).resolve().parents[1]
MINIMUM_VALIDATION_APPEARANCES = 500
NBA_TEAM_IDS = frozenset(str(value) for value in range(1, 31))
KNOWN_CUP_CHAMPIONSHIP_IDS = frozenset({'401734908', '401809839'})
SPLITS = {
    'train': (None, '2025-01-01'),
    'validation': ('2025-01-01', '2025-07-01'),
    'reference': ('2025-07-01', '2026-07-01'),
    'audit': ('2026-07-01', None),
}
COMPACT_FEATURES = (
    'minutes_mean_3', 'minutes_mean_5', 'minutes_mean_10', 'minutes_mean_20',
    'minutes_median_5', 'minutes_median_10', 'minutes_std_10', 'minutes_trend_10',
    'minutes_delta_3_10', 'minutes_ewm_hl3', 'minutes_below20_fraction_10',
    'days_since_appearance', 'same_team_run_length', 'games_since_team_change',
    'team_change_observed',
)
RULES = (
    ('last5_mean', 'Original last-5 mean', 'minutes_mean_5'),
    ('last10_mean', 'Last-10 mean', 'minutes_mean_10'),
    ('last5_median', 'Last-5 median', 'minutes_median_5'),
    ('last10_median', 'Last-10 median', 'minutes_median_10'),
    ('last10_winsorized', 'Last-10 winsorized mean', 'minutes_winsorized_mean_10'),
    ('ewma_hl3', 'EWMA half-life 3 appearances', 'minutes_ewm_hl3'),
    ('ewma_hl5', 'EWMA half-life 5 appearances', 'minutes_ewm_hl5'),
)
STRATEGIES = tuple(
    {'id': key, 'label': label, 'kind': 'rule', 'feature': feature}
    for key, label, feature in RULES
) + tuple(
    {'id': f'compact_ridge_a{alpha}', 'label': f'Compact ridge α={alpha}',
     'kind': 'ridge', 'alpha': float(alpha)} for alpha in (10, 100, 1000)
) + tuple(
    {'id': f'median_residual_ridge_a{alpha}', 'label': f'Last-5 median + residual ridge α={alpha}',
     'kind': 'residual_ridge', 'alpha': float(alpha), 'anchor': 'minutes_median_5'}
    for alpha in (10, 100, 1000)
)
STRATEGY_BY_ID = {strategy['id']: strategy for strategy in STRATEGIES}
CLASSIFICATION_CAVEAT = (
    'Preliminary original-cohort game classification: NBA Cup championship '
    'exclusions have not yet been fully reconciled with the historical context '
    'collection. This run must not be treated as final coverage or deployment evidence.'
)


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _features(example):
    """Accept direct feature maps, extractor envelopes, or M.-prefixed bundles."""
    if not isinstance(example, dict):
        raise ValueError('Feature example must be a mapping.')
    mapping = example.get('features', example)
    if not isinstance(mapping, dict):
        raise ValueError('Feature example requires a feature mapping.')
    # Direct fields take precedence; callers cannot sneak targets in as features.
    result = {key[2:]: value for key, value in mapping.items() if key.startswith('M.')}
    result.update({key: value for key, value in mapping.items() if not key.startswith('M.')})
    return result


def _label(row):
    value = next((row[key] for key in ('targetMinutes', 'minutes', 'target') if key in row), None)
    value = _number(value)
    if value is None or not 0 <= value <= 100:
        raise ValueError('Training observation requires finite targetMinutes in 0..100.')
    return value


def fit_strategy(trainrows, strategyid):
    """Return a JSON artifact; learned strategies see only supplied trainrows.

    Residual ridge is anchored to the last-five median. Its unconstrained
    training label is actual minutes minus that prior-only anchor; only the
    final prediction is clipped. This avoids clipping or shifting residuals
    through a minutes-target model and preserves the residual's sign.
    """
    if strategyid not in STRATEGY_BY_ID:
        raise ValueError('Unknown fixed minutes strategy.')
    spec = STRATEGY_BY_ID[strategyid]
    rows = list(trainrows)
    artifact = {'schemaVersion': 1, **spec, 'trainingRows': len(rows),
                'clip': [0., 48.], 'model': None, 'deploymentChanged': False,
                'featureNames': list(COMPACT_FEATURES) if spec['kind'] != 'rule' else [spec['feature']]}
    if spec['kind'] == 'rule':
        return artifact
    if not rows:
        raise ValueError('Learned strategies require training observations.')
    prepared = [{'features': _features(row), 'targetMinutes': _label(row)} for row in rows]
    if spec['kind'] == 'ridge':
        artifact['model'] = fit_minutes(prepared, COMPACT_FEATURES, alpha=spec['alpha'])
        return artifact
    values = [row['features'] for row in prepared]
    anchors = [_number(row.get(spec['anchor'])) for row in values]
    if any(value is None for value in anchors):
        raise ValueError('Residual ridge requires a known prior last-five median in every training row.')
    target = np.asarray([row['targetMinutes'] - anchor for row, anchor in zip(prepared, anchors)], dtype=float)
    normalizer = fit_transformer(values, COMPACT_FEATURES)
    design = transform(values, normalizer)
    penalty = np.eye(design.shape[1]) * spec['alpha']
    penalty[0, 0] = 0.  # Intercept is not penalized.
    coefficients = np.linalg.solve(design.T @ design + penalty, design.T @ target)
    if not np.isfinite(coefficients).all():
        raise ValueError('Residual ridge produced nonfinite coefficients.')
    artifact['model'] = {'normalizer': normalizer, 'coefficients': coefficients.tolist(),
                         'target': 'Actual minutes minus strictly prior last-five median.',
                         'allMissingFeatures': [key for key in COMPACT_FEATURES
                                                if all(_number(row.get(key)) is None for row in values)]}
    return artifact


def predict_strategy(artifact, featureexample):
    """Predict minutes from fitted state without accessing actual target minutes."""
    if not isinstance(artifact, dict) or artifact.get('schemaVersion') != 1 or artifact.get('id') not in STRATEGY_BY_ID:
        raise ValueError('Unsupported minutes strategy artifact.')
    spec = STRATEGY_BY_ID[artifact['id']]
    if any(artifact.get(key) != value for key, value in spec.items()):
        raise ValueError('Strategy artifact differs from its fixed registered definition.')
    features = _features(featureexample)
    if spec['kind'] == 'rule':
        value = _number(features.get(spec['feature']))
    elif spec['kind'] == 'ridge':
        value = predict_minutes(artifact['model'], features)
    else:
        anchor = _number(features.get(spec['anchor']))
        if anchor is None:
            raise ValueError('Residual prediction requires a known prior last-five median.')
        model = artifact['model']
        value = anchor + float(transform([features], model['normalizer'])[0] @ np.asarray(model['coefficients']))
    if value is None or not math.isfinite(value):
        raise ValueError('Minutes strategy has insufficient or nonfinite features.')
    return max(0., min(48., float(value)))


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def build_examples(dataset, as_of=None):
    cutoff = as_of or datetime.now(ZoneInfo('America/New_York')).date().isoformat()
    clean, structural = [], defaultdict(int)
    # Structural source checks are independent of performance or outcomes and
    # happen before both training targets and prior histories are constructed.
    for row in dataset.get('rows', []):
        team, opponent = str(row.get('teamId', '')), str(row.get('opponentId', ''))
        game_id = str(row.get('gameId') or row.get('id') or '')
        if team not in NBA_TEAM_IDS or opponent not in NBA_TEAM_IDS or team == opponent:
            structural['nonNbaTeamIdentity'] += 1
            continue
        if game_id in KNOWN_CUP_CHAMPIONSHIP_IDS or row.get('isCupChampionship') is True:
            structural['cupChampionship'] += 1
            continue
        clean.append(row)
    rows, excluded = normalize_rows({**dataset, 'rows': clean}, cutoff)
    excluded.update(structural)
    histories, examples = defaultdict(list), []
    score_from = dataset.get('cohort', {}).get('asOf')
    if not score_from:
        raise ValueError('Dataset requires the frozen cohort asOf date.')
    for day, day_rows in groupby(rows, key=lambda row: row['day']):
        batch = list(day_rows)
        for row in batch:
            history = histories[(row['playerId'], row['season'])]
            if day < score_from or len(history) < 5:
                continue
            extracted = minutes_features(history, row['date'], row.get('teamId'))
            baseline = baseline_predict(history)
            if baseline is None:
                continue
            examples.append({'id': row['id'], 'playerId': row['playerId'], 'season': row['season'],
                             'day': day, 'date': row['date'], 'targetMinutes': row['minutes'],
                             'actual': int(row['fg3m']), 'features': extracted['features'],
                             'featureThroughDate': extracted['availability']['featureThroughDate'],
                             'baseline': baseline})
        # No observation from a target calendar day enters another target that day.
        for row in batch:
            histories[(row['playerId'], row['season'])].append(row)
    return examples, excluded


def split_examples(examples, name):
    if name not in SPLITS:
        raise ValueError('Unknown chronological split.')
    lower, upper = SPLITS[name]
    return [row for row in examples if (lower is None or row['day'] >= lower) and
            (upper is None or row['day'] < upper)]


def evaluate_strategy(artifact, examples, secondary=True):
    errors, secondary_rows = [], []
    for row in examples:
        expected = predict_strategy(artifact, row)
        errors.append(expected - row['targetMinutes'])
        if secondary:
            base = row['baseline']
            prediction = {**base, 'expectedMinutes': expected,
                          'expectedThrees': expected * base['attemptsPerMinute'] * base['shootingPct']}
            secondary_rows.append(scored_record(row, prediction))
    n = len(errors)
    result = {'appearances': n, 'players': len({r['playerId'] for r in examples}),
              'dates': len({r['day'] for r in examples}),
              'dateRange': [min(r['day'] for r in examples), max(r['day'] for r in examples)] if examples else None,
              'minutesMae': sum(abs(e) for e in errors) / n if n else None,
              'minutesRmse': math.sqrt(sum(e * e for e in errors) / n) if n else None,
              'minutesBias': sum(errors) / n if n else None,
              'within3MinutesRate': sum(abs(e) <= 3 for e in errors) / n if n else None}
    if secondary:
        counts = metrics(secondary_rows)
        result['secondaryThrees'] = {key: counts[key] for key in ('appearances', 'brier', 'mae', 'rmse')}
    return result


def select_strategy(trials):
    """Only validation minutes MAE participates; count scores never break ties."""
    eligible = []
    for order, trial in enumerate(trials):
        validation = trial.get('validation', {})
        score = _number(validation.get('minutesMae'))
        if (trial.get('status') == 'evaluated' and score is not None and score >= 0 and
                validation.get('appearances', 0) >= MINIMUM_VALIDATION_APPEARANCES):
            eligible.append((score, order, trial))
    if not eligible:
        raise ValueError('No candidate has at least 500 valid validation appearances.')
    counts = {trial['validation']['appearances'] for _, _, trial in eligible}
    if len(counts) != 1:
        raise ValueError('Candidate validation counts differ; require identical evaluation samples.')
    return min(eligible, key=lambda item: (item[0], item[1]))[2]['id']


def run(data_path, output_dir=None, classification_note=CLASSIFICATION_CAVEAT):
    dataset = json.loads(Path(data_path).read_text())
    examples, excluded = build_examples(dataset)
    partitions = {name: split_examples(examples, name) for name in SPLITS}
    train, validation = partitions['train'], partitions['validation']
    if len(train) < 500 or len(validation) < 500:
        raise ValueError('At least 500 train and validation appearances are required.')
    output = Path(output_dir or ROOT / 'data/experiments/minutes-quality')
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    archive = output / 'runs' / run_id
    plan = {'createdAt': datetime.now(timezone.utc).isoformat(), 'strategies': STRATEGIES,
            'compactFeatures': COMPACT_FEATURES, 'splits': SPLITS,
            'selectionMetric': 'Validation minutes MAE only; fixed registry order breaks exact ties.',
            'minimumValidationAppearances': MINIMUM_VALIDATION_APPEARANCES,
            'datasetFingerprint': _fingerprint(dataset['rows']),
            'trainingFingerprint': _fingerprint(train), 'validationFingerprint': _fingerprint(validation),
            'codeHashes': {name: hashlib.sha256((ROOT / 'nba' / name).read_bytes()).hexdigest()
                           for name in ('minutes_experiment.py', 'minutes_features.py', 'regression.py')},
            'classificationNote': classification_note,
            'referencePolicy': 'Previously exposed reference/audit diagnostics; not selection or deployment evidence.'}
    atomic_json(archive / 'plan.json', plan)
    artifacts, trials = {}, []
    for spec in STRATEGIES:
        artifact = fit_strategy(train, spec['id'])
        artifacts[spec['id']] = artifact
        training_score = evaluate_strategy(artifact, train, secondary=False)
        validation_score = evaluate_strategy(artifact, validation, secondary=False)
        trials.append({'id': spec['id'], 'label': spec['label'], 'status': 'evaluated',
                       'training': training_score, 'validation': validation_score})
        print(f'{spec["id"]}: validation minutes MAE={validation_score["minutesMae"]:.6f} '
              f'n={validation_score["appearances"]}', flush=True)
    selected_id = select_strategy(trials)
    selected = {**artifacts[selected_id], 'selection': {
        'runId': run_id, 'selectedAt': datetime.now(timezone.utc).isoformat(),
        'metric': 'Validation minutes MAE', 'trainingFingerprint': plan['trainingFingerprint'],
        'validationFingerprint': plan['validationFingerprint'],
        'validation': next(t['validation'] for t in trials if t['id'] == selected_id),
        'deploymentAllowed': False, 'independentEvidence': False}}
    # Commit the selection before any reference/audit result is computed.
    atomic_json(archive / 'selected-strategy.json', selected)
    atomic_json(output / 'selected-strategy.json', selected)
    print(f'SELECTED {selected_id} on validation minutes MAE only; no deployment.', flush=True)
    for trial in trials:
        trial['validation']['secondaryThrees'] = evaluate_strategy(
            artifacts[trial['id']], validation, secondary=True)['secondaryThrees']
    diagnostics = {}
    for name in ('reference', 'audit'):
        part = partitions[name]
        original = evaluate_strategy(artifacts['last5_mean'], part)
        challenger = evaluate_strategy(selected, part)
        diagnostics[name] = {'exposed': True, 'usedForSelection': False,
                             'baseline': original, 'selected': challenger,
                             'minutesMaeDifference': challenger['minutesMae'] - original['minutesMae'] if part else None}
    baseline_validation = next(trial['validation'] for trial in trials if trial['id'] == 'last5_mean')
    selected_validation = next(trial['validation'] for trial in trials if trial['id'] == selected_id)
    improvement = baseline_validation['minutesMae'] - selected_validation['minutesMae']
    report = {'schemaVersion': 1, 'runId': run_id, 'createdAt': datetime.now(timezone.utc).isoformat(),
              'plan': plan, 'selectedId': selected_id, 'selectedLabel': selected['label'],
              'selectionMetric': 'validation_minutes_mae', 'samples': {k: len(v) for k, v in partitions.items()},
              'trials': trials, 'validationMinutesMaeImprovement': improvement,
              'validationRelativeImprovement': improvement / baseline_validation['minutesMae'] if baseline_validation['minutesMae'] else None,
              'baselineValidation': baseline_validation, 'selectedValidation': selected_validation,
              'diagnostics': diagnostics, 'excluded': excluded,
              'deploymentChanged': False, 'independentEvidence': False,
              'decision': 'Minutes strategy selected for further experiments using validation MAE only. The live active model remains unchanged.',
              'warnings': [classification_note,
                           'The validation period was previously used in related modeling work; this comparison is exploratory, not a newly untouched validation set.',
                           'Reference and audit periods were previously exposed; diagnostic improvements do not authorize promotion.',
                           'Predicted minutes are clipped to 0..48 while actual overtime minutes are retained; predictions condition on an observed appearance.',
                           'Secondary threes metrics hold prior attempt rate and shooting probability fixed. Diagnostic thresholds are not historical sportsbook lines or ROI.']}
    atomic_json(archive / 'report.json', report)
    atomic_json(output / 'latest.json', report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=ROOT / 'data/history/nba_3pm_clean.json')
    parser.add_argument('--output', type=Path, default=ROOT / 'data/experiments/minutes-quality')
    parser.add_argument('--classification-note', default=CLASSIFICATION_CAVEAT)
    args = parser.parse_args()
    report = run(args.data, args.output, args.classification_note)
    print(json.dumps({'selectedId': report['selectedId'], 'samples': report['samples'],
                      'validationMinutesMaeImprovement': report['validationMinutesMaeImprovement'],
                      'output': str(args.output)}, indent=2))


if __name__ == '__main__':
    main()
