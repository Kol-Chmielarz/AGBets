"""Train-only contextual NBA models with explicit feature-group ablations.

The original test/audit periods were exposed by an earlier experiment. Results
on those dates are reference replays, never fresh evidence for deployment.
"""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
import numpy as np
from pathlib import Path
from zoneinfo import ZoneInfo

from nba.backtest import normalize_rows, metrics, scored_record, paired_date_bootstrap
from nba.models import ORIGINAL_ID, predict as original_predict, market_probabilities, game_day
from nba.minutes_features import minutes_features, fit_minutes, predict_minutes
from nba.regression import fit_poisson, fit_binomial, predict_glm, numeric, fit_transformer, transform
from nba.minutes_experiment import fit_strategy, predict_strategy
from nba.history import atomic_json
from nba.data_quality import clean_dataset, appearance_exclusion

ROOT = Path(__file__).resolve().parents[1]
GROUPS = ('minutes', 'minutes_context', 'volume_context', 'injury_context', 'shooting_context')
ALPHAS = (10., 100., 1000.)
DISTRIBUTIONS = ('poisson', 'negative_binomial')
SPLITS = {'train': (None, '2025-01-01'), 'validation': ('2025-01-01', '2025-07-01'),
          'reference': ('2025-07-01', '2026-07-01'), 'audit': ('2026-07-01', None)}


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def flatten_numeric(prefix, mapping):
    return {prefix + key: (float(value) if isinstance(value, bool) else numeric(value))
            for key, value in mapping.items() if key not in {'asOfDate', 'featureThroughDate', 'futureScheduleNotModeled'}}


def make_features(history, target, context_index=None, injury_index=None):
    """Never use target performance fields; target carries identity/time only."""
    target_day = game_day(target['date'])
    history = [r for r in history if game_day(r['date']) < target_day
               and (not r.get('season') or int(r['season']) == int(target['season']))
               and (not r.get('playerId') or str(r['playerId']) == str(target['playerId']))
               and appearance_exclusion(r) is None]
    base = original_predict(history)
    if base is None:
        return None
    prior = sorted(history, key=lambda g: g['date'], reverse=True)
    f = flatten_numeric('M.', minutes_features(prior, target['date'], target.get('teamId'))['features'])
    for n in (5, 10, 20):
        part = prior[:n]
        f[f'B.attemptRate{n}'] = sum(g['fg3a'] for g in part) / sum(g['minutes'] for g in part)
        f[f'B.threesMean{n}'] = sum(g['fg3m'] for g in part) / len(part)
    f.update({'B.baselineMinutes': base['expectedMinutes'], 'B.shootingPct': base['shootingPct'],
              'B.home': float(target['home']) if isinstance(target.get('home'), bool) else None,
              'B.logAttemptRate20': math.log(max(f['B.attemptRate20'], .001)),
              'B.logAttemptRate5': math.log(max(f['B.attemptRate5'], .001))})
    context, injury = {}, {}
    if context_index is not None:
        context = context_index.features_for(target)
        f.update(flatten_numeric('C.', context))
    if injury_index is not None:
        injury = injury_index.features_for(target, context_index=context_index)
        f.update(flatten_numeric('I.', injury.get('values', injury.get('features', {}))))
        f.update(flatten_numeric('I.role.', injury.get('features', {})))
        f.update(flatten_numeric('I.known.', injury.get('availability', {})))
    return {'features': f, 'baseline': base,
            'coverage': {'context': bool(context.get('contextAvailable')),
                         'injuryTeam': bool(injury.get('availability', {}).get('teamReportKnown')),
                         'injuryOpponent': bool(injury.get('availability', {}).get('opponentReportKnown')),
                         'injuryPlayer': bool(injury.get('availability', {}).get('playerStatusKnown'))},
            'playerStatus': injury.get('playerStatus'),
            'injurySources': injury.get('sources', []),
            'contextFeatures': context, 'injuryWarnings': injury.get('warnings', []),
            'injuryAsOf': injury.get('asOf'),
            'featureThroughDate': max(filter(None, (base['featureThroughDate'], context.get('featureThroughDate'))))}


def build_examples(dataset, context_index=None, injury_index=None, as_of=None):
    as_of = as_of or datetime.now(ZoneInfo('America/New_York')).date().isoformat()
    rows, excluded = normalize_rows(dataset, as_of)
    histories, examples = defaultdict(list), []
    score_from = dataset['cohort']['asOf']
    for row in rows:
        history = [p for p in histories[(row['playerId'], row['season'])] if p['day'] < row['day']]
        if row['day'] >= score_from and len(history) >= 5:
            result = make_features(history, row, context_index, injury_index)
            examples.append({'playerId': row['playerId'], 'playerName': row.get('playerName'),
                             'id': row['id'], 'day': row['day'], 'date': row['date'], 'season': row['season'],
                             'teamId': row.get('teamId'), 'opponentId': row.get('opponentId'),
                             'targetMinutes': row['minutes'], 'targetAttempts': row['fg3a'],
                             'actual': int(row['fg3m']), **result})
        histories[(row['playerId'], row['season'])].append(row)
    return examples, excluded


def split_rows(examples, name):
    start, end = SPLITS[name]
    return [row for row in examples if (start is None or row['day'] >= start) and (end is None or row['day'] < end)]


def feature_names(train, group):
    prefixes = ['M.', 'B.']
    if group != 'minutes':
        prefixes.append('C.')
    if group in ('injury_context', 'shooting_context'):
        prefixes.append('I.')
    all_names = sorted({key for row in train for key in row['features'] if any(key.startswith(p) for p in prefixes)})
    # All-missing training features cannot support an effect; never discover
    # usable columns by inspecting validation/reference outcomes or coverage.
    return [name for name in all_names if any(row['features'].get(name) is not None for row in train)]


def fit_bundle(train, group, alpha, minutes_strategy=None):
    names = feature_names(train, group)
    minutes_strategy = minutes_strategy or fit_strategy(train, 'ewma_hl5')
    correction = None
    if group != 'minutes':
        context_names = [n for n in names if n.startswith(('C.', 'I.'))]
        normalizer = fit_transformer([r['features'] for r in train], context_names)
        design = transform([r['features'] for r in train], normalizer)
        residual = np.asarray([r['targetMinutes'] - predict_strategy(minutes_strategy, r) for r in train])
        penalty = np.eye(design.shape[1]) * alpha
        penalty[0, 0] = 0.
        coefficients = np.linalg.solve(design.T @ design + penalty, design.T @ residual)
        if not np.isfinite(coefficients).all():
            raise ValueError('Nonfinite minutes correction coefficients.')
        correction = {'normalizer': normalizer, 'coefficients': coefficients.tolist()}
    bundle = {'schemaVersion': 2, 'group': group, 'alpha': alpha,
              'minutesStrategy': minutes_strategy, 'minutesCorrection': correction,
              'attempts': None, 'shooting': None, 'featureNames': names,
              'trainingAppearances': len(train), 'trainingThroughDate': max(r['day'] for r in train),
              'distribution': 'poisson', 'dispersion': None,
              'label': group.replace('_', ' ').title(), 'validated': False}
    if group in ('volume_context', 'injury_context', 'shooting_context'):
        rate_names = [n for n in names if n.startswith(('B.', 'C.', 'I.')) or
                      any(part in n for part in ('starts_', 'minutes_mean_', 'minutes_delta_', 'team_change'))]
        bundle['attempts'] = fit_poisson([r['features'] for r in train], [r['targetAttempts'] for r in train],
                                         rate_names, alpha=alpha, exposures=[r['targetMinutes'] for r in train])
        if not bundle['attempts']['converged']:
            raise ValueError('Attempt-rate fit did not converge; this candidate must not be selected.')
    if group == 'shooting_context':
        shot_rows = [r for r in train if r['targetAttempts'] > 0]
        shot_names = [n for n in names if n.startswith(('B.', 'I.')) or
                      (n.startswith('C.') and any(part in n for part in ('ThreePctAllowed', 'RestDays', 'Pace48')))]
        bundle['shooting'] = fit_binomial([r['features'] for r in shot_rows], [r['actual'] for r in shot_rows],
                                          [r['targetAttempts'] for r in shot_rows], shot_names, alpha=alpha,
                                          base_probabilities=[r['baseline']['shootingPct'] for r in shot_rows])
        if not bundle['shooting']['converged']:
            raise ValueError('Shooting fit did not converge; this candidate must not be selected.')
    return bundle


def predict_bundle(bundle, example, minutes_override=None):
    features, base = example['features'], example['baseline']
    if bundle.get('minutesStrategy'):
        mins = predict_strategy(bundle['minutesStrategy'], example)
        if bundle.get('minutesCorrection'):
            correction = bundle['minutesCorrection']
            mins += float(transform([features], correction['normalizer'])[0] @ np.asarray(correction['coefficients']))
        mins = min(48., max(0., mins))
    else:
        mins = predict_minutes(bundle['minutes'], features)
    if minutes_override is not None:
        mins = numeric(minutes_override)
        if mins is None or not 0 < mins <= 60:
            raise ValueError('Minutes override must be inside (0,60].')
    rate = base['attemptsPerMinute']
    if bundle.get('attempts'):
        # Broad physical sanity bound, documented in the prediction metadata.
        rate = min(1., max(0., predict_glm(bundle['attempts'], features, exposure=1.)))
    shooting = base['shootingPct']
    if bundle.get('shooting'):
        shooting = predict_glm(bundle['shooting'], features, base_probability=shooting)
    return {'modelId': bundle.get('id', bundle['group']), 'label': bundle['label'],
            'expectedMinutes': mins, 'expectedThrees': mins * rate * shooting,
            'attemptsPerMinute': rate, 'shootingPct': shooting,
            'minutesOverridden': minutes_override is not None,
            'distribution': bundle.get('distribution', 'poisson'), 'dispersion': bundle.get('dispersion'),
            'featureThroughDate': example['featureThroughDate'], 'validated': False,
            'method': 'Validation-selected minutes strategy with training-only contextual correction' + (' and attempt rate' if bundle.get('attempts') else '') +
                      (' and conversion probability' if bundle.get('shooting') else '') +
                      '; pregame historical context and archived injury features only. Experimental challenger; no live remaining-game model.',
            'rateSanityCap': 'Learned 3PA/min restricted to 0..1; predicted regulation minutes restricted to 0..48.'}


def evaluate_rows(rows, bundle=None):
    results = []
    for row in rows:
        pred = row['baseline'] if bundle is None else predict_bundle(bundle, row)
        score = scored_record(row, pred)
        score['minutesAbsoluteError'] = abs(pred['expectedMinutes'] - row['targetMinutes'])
        score['minutesSquaredError'] = (pred['expectedMinutes'] - row['targetMinutes']) ** 2
        results.append(score)
    result = metrics(results)
    result['minutesMae'] = sum(r['minutesAbsoluteError'] for r in results) / len(results) if results else None
    result['minutesRmse'] = math.sqrt(sum(r['minutesSquaredError'] for r in results) / len(results)) if results else None
    return result, results


def load_indexes(context_path=None, injury_path=None):
    context, injury = None, None
    if context_path and Path(context_path).exists():
        from nba.context_history import build_context_index
        payload = json.loads(Path(context_path).read_text())
        if payload.get('status') == 'complete':
            context = build_context_index(payload)
    if injury_path and Path(injury_path).exists():
        from nba.injury_history import build_injury_index
        injury = build_injury_index(json.loads(Path(injury_path).read_text()))
    return context, injury


def run(data_path, context_path=None, injury_path=None, groups=None, output_dir=None):
    raw_data = json.loads(Path(data_path).read_text())
    data = raw_data if raw_data.get('classificationAudit') else clean_dataset(raw_data)
    context, injury = load_indexes(context_path, injury_path)
    examples, excluded = build_examples(data, context, injury)
    groups = tuple(groups or GROUPS)
    if any(g not in GROUPS for g in groups):
        raise ValueError('Unknown experimental feature group.')
    train, validation = split_rows(examples, 'train'), split_rows(examples, 'validation')
    if len(train) < 500 or len(validation) < 500:
        raise ValueError('At least 500 training and validation appearances required.')
    strategy_path = ROOT / 'data/experiments/minutes-quality/selected-strategy.json'
    minutes_strategy = json.loads(strategy_path.read_text())
    if not minutes_strategy.get('selection') or minutes_strategy['selection'].get('deploymentAllowed') is not False:
        raise ValueError('A validation-selected experimental minutes strategy is required.')
    out = Path(output_dir or ROOT / 'data/experiments/context-v2')
    out.mkdir(parents=True, exist_ok=True)
    plan = {'createdAt': datetime.now(timezone.utc).isoformat(), 'groups': groups,
            'alphas': ALPHAS, 'distributions': DISTRIBUTIONS, 'splits': SPLITS,
            'datasetFingerprint': digest(data['rows']), 'trainingFingerprint': digest(train),
            'validationFingerprint': digest(validation), 'classificationAudit': data['classificationAudit'],
            'minutesStrategy': minutes_strategy,
            'minutesCorrection': 'Train-only ridge residual on historical context/injury features, anchored to the separately validation-selected minutes strategy.',
            'evaluationType': 'Previously exposed historical reference replay; prospective validation required.',
            'codeHashes': {name: hashlib.sha256((ROOT / 'nba' / name).read_bytes()).hexdigest()
                           for name in ('context_experiment.py', 'regression.py', 'minutes_features.py', 'minutes_experiment.py', 'context_history.py', 'injury_history.py', 'data_quality.py', 'models.py', 'experimental.py')}}
    if context_path and Path(context_path).exists():
        plan['contextFingerprint'] = hashlib.sha256(Path(context_path).read_bytes()).hexdigest()
    if injury_path and Path(injury_path).exists():
        plan['injuryFingerprint'] = hashlib.sha256(Path(injury_path).read_bytes()).hexdigest()
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    archive = out / 'runs' / run_id
    atomic_json(archive / 'plan.json', plan)
    results, selected = {}, {}
    for group in groups:
        if group != 'minutes' and context is None:
            results[group] = {'status': 'not_tested', 'reason': 'Historical team context unavailable.'}
            continue
        if group in ('injury_context', 'shooting_context') and injury is None:
            results[group] = {'status': 'not_tested', 'reason': 'Archived injury reports unavailable.'}
            continue
        if group in ('injury_context', 'shooting_context'):
            injury_training = sum(r['coverage']['injuryTeam'] for r in train)
            injury_validation = sum(r['coverage']['injuryTeam'] for r in validation)
            if injury_training < 200 or injury_validation < 200:
                results[group] = {'status': 'not_tested', 'reason': 'Fewer than 200 pregame team injury-report joins in training or validation.',
                                  'trainingCovered': injury_training, 'validationCovered': injury_validation}
                continue
        trials = []
        best = None
        for alpha in ALPHAS:
            try:
                fitted = fit_bundle(train, group, alpha, minutes_strategy)
            except (ValueError, np.linalg.LinAlgError) as exc:
                trials.append({'alpha': alpha, 'status': 'failed', 'reason': str(exc)})
                continue
            for distribution in DISTRIBUTIONS:
                candidate = {**fitted, 'distribution': distribution,
                             'dispersion': 10. if distribution == 'negative_binomial' else None,
                             'id': f'{group}_a{int(alpha)}_{distribution}'}
                score, _ = evaluate_rows(validation, candidate)
                trials.append({'id': candidate['id'], 'alpha': alpha, 'distribution': distribution, 'validation': score})
                if best is None or score['brier'] < best[0]['brier']:
                    best = score, candidate
        if best is None:
            results[group] = {'status': 'failed', 'reason': 'No converged candidates.', 'trials': trials}
            continue
        selected[group] = best[1]
        results[group] = {'status': 'evaluated', 'selectedId': best[1]['id'], 'validation': best[0], 'trials': trials}
        print(f'{group}: selected {best[1]["id"]} on validation', flush=True)
    if not selected:
        raise ValueError('No requested feature group could be evaluated.')
    winner_group = min(selected, key=lambda g: results[g]['validation']['brier'])
    winner = selected[winner_group]
    # Freeze all selections before reference/audit outcomes are scored.
    atomic_json(archive / 'selection.json', {'selectedAt': datetime.now(timezone.utc).isoformat(),
                                           'winnerGroup': winner_group, 'models': selected})
    baseline = {}
    for split in ('train', 'validation', 'reference', 'audit'):
        part = split_rows(examples, split)
        base_metrics, base_scores = evaluate_rows(part)
        baseline[split] = base_metrics
        for group, bundle in selected.items():
            score, paired = evaluate_rows(part, bundle)
            results[group][split] = score
            if split in ('reference', 'audit'):
                results[group][split + 'Difference'] = paired_date_bootstrap(base_scores, paired)
    coverage = {split: {key: sum(row['coverage'][key] for row in split_rows(examples, split))
                        for key in ('context', 'injuryTeam', 'injuryOpponent', 'injuryPlayer')}
                for split in SPLITS}
    report = {'createdAt': datetime.now(timezone.utc).isoformat(), 'runId': run_id, 'plan': plan,
              'samples': {split: len(split_rows(examples, split)) for split in SPLITS},
              'excluded': excluded, 'coverage': coverage, 'baseline': baseline,
              'groups': results, 'selectedGroup': winner_group, 'selectedId': winner['id'],
              'deploymentChanged': False, 'independentEvidence': False,
              'decision': 'Keep the existing active model. Contextual challengers need fresh prospective evidence; historical reference/audit dates were previously exposed.',
              'warnings': ['Diagnostic half-lines are not historical sportsbook offers; no betting ROI is inferred.',
                           'Forecasts condition on an observed eligible appearance, not probability of playing.',
                           'Unknown injuries are not healthy statuses. Report coverage varies by date and team.',
                           'Feature-group selections use validation only. Historical reference/audit comparisons are exploratory.']}
    winner['experimentRunId'] = run_id
    winner['codeHashes'] = plan['codeHashes']
    winner['experimentVersion'] = digest(winner)[:16]
    atomic_json(archive / 'report.json', report)
    atomic_json(archive / 'selected-model.json', winner)
    atomic_json(out / 'latest.json', report)
    atomic_json(out / 'selected-model.json', winner)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', default=str(ROOT / 'data/history/nba_3pm_clean.json'))
    parser.add_argument('--context', default=str(ROOT / 'data/history/team_context.json'))
    parser.add_argument('--injuries', default=str(ROOT / 'data/injuries/nba_injuries.json'))
    parser.add_argument('--groups', nargs='+', choices=GROUPS)
    parser.add_argument('--output-dir')
    args = parser.parse_args()
    report = run(args.data, args.context, args.injuries, args.groups, args.output_dir)
    print(json.dumps({'selected': report['selectedId'], 'samples': report['samples'], 'coverage': report['coverage'],
                      'decision': report['decision']}, indent=2))


if __name__ == '__main__':
    main()
