"""Separate exploratory game margin/total models; no wagering or promotion."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path

import numpy as np

from nba.context_history import build_context_index
from nba.data_quality import appearance_exclusion
from nba.history import atomic_json
from nba.injury_history import build_injury_index
from nba.providers import local_day
from nba.regression import fit_transformer, transform, numeric

ROOT = Path(__file__).resolve().parents[1]
SPLITS = {'train': (None, '2025-01-01'), 'validation': ('2025-01-01', '2025-07-01'),
          'reference': ('2025-07-01', '2026-07-01'), 'audit': ('2026-07-01', None)}
GROUPS = ('form', 'context', 'injuries')
ALPHAS = (10., 100., 1000.)
TARGETS = ('margin', 'total')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


def pregame_features(target, context, injuries=None):
    """Target supplies identity/date only; outcomes may not become predictors."""
    if appearance_exclusion(target):
        return None
    day = local_day(target['date']).isoformat()
    season = int(target['season'])
    home_id, away_id = str(target['teamId']), str(target['opponentId'])
    features, dates = {}, []
    for side, team_id in (('home', home_id), ('away', away_id)):
        history = [item for item in context._team_before(season, team_id, day)
                   if item[0].get('countsTowardRegularSeason', True)]
        if len(history) < 5:
            return None
        dates.append(history[-1][0]['day'])
        for n in (5, 10):
            recent = history[-n:]
            for stat, values in (
                ('pointsFor', [own['points'] for _, own, _ in recent]),
                ('pointsAgainst', [other['points'] for _, _, other in recent]),
                ('margin', [own['points']-other['points'] for _, own, other in recent])):
                features[f'F.{side}.{stat}{n}'] = sum(values)/len(values)
            features[f'F.{side}.samples{n}'] = len(recent)
    raw_home = (features['F.home.pointsFor10']+features['F.away.pointsAgainst10'])/2
    raw_away = (features['F.away.pointsFor10']+features['F.home.pointsAgainst10'])/2
    identity = {key: target.get(key) for key in ('id','date','season','teamId','opponentId','knowledgeCutoff')}
    identity.update(home=True, playerId='', playerName='')
    ctx = context.features_for(identity)
    for key, value in ctx.items():
        if key.startswith(('team', 'opponent', 'league')):
            features['C.'+key] = numeric(value)
    availability, sources, injury_warnings = {}, [], []
    if injuries is not None:
        injury = injuries.features_for(identity, context_index=context)
        for prefix, values in (('I.',injury['values']), ('I.role.',injury['features']), ('I.known.',injury['availability'])):
            for key, value in values.items():
                if not key.startswith(('player','injury_player')):
                    features[prefix+key] = numeric(value)
        availability = injury['availability']
        sources = injury['sources']
        injury_warnings = injury['warnings']
    return {'features': features, 'rawMargin': raw_home-raw_away, 'rawTotal': raw_home+raw_away,
            'featureThroughDate': max(dates+[ctx['featureThroughDate']]),
            'coverage': {'teamInjury': bool(availability.get('teamReportKnown')),
                         'opponentInjury': bool(availability.get('opponentReportKnown'))},
            'injurySources': sources, 'warnings': injury_warnings}


def build_examples(dataset, context, injuries=None):
    examples = []
    for game in dataset['records']:
        if not game.get('countsTowardRegularSeason', True):
            continue
        target = {'id':game['id'],'date':game['date'],'season':game['season'],
                  'teamId':game['home']['id'],'opponentId':game['away']['id']}
        features = pregame_features(target, context, injuries)
        if features is None:
            continue
        examples.append({'id':game['id'],'day':game['day'], 'date':game['date'], **features,
                         'margin':game['home']['points']-game['away']['points'],
                         'total':game['home']['points']+game['away']['points']})
    return examples


def split(rows, name):
    low, high = SPLITS[name]
    return [r for r in rows if (low is None or r['day']>=low) and (high is None or r['day']<high)]


def fit_model(train, target, group='baseline', alpha=None):
    raw_key = 'raw'+target.title()
    anchor_bias = sum(r[target]-r[raw_key] for r in train)/len(train)
    model = {'id':group if alpha is None else f'{group}_a{int(alpha)}', 'target':target,
             'group':group,'alpha':alpha,'rawKey':raw_key,'bias':anchor_bias,'correction':None,
             'trainingGames':len(train),'trainingThroughDate':max(r['day'] for r in train)}
    if group == 'baseline':
        return model
    prefixes = ('F.',) if group == 'form' else ('F.','C.') if group == 'context' else ('F.','C.','I.')
    names = sorted({k for r in train for k,v in r['features'].items() if k.startswith(prefixes)
                    and numeric(v) is not None})
    normalizer = fit_transformer([r['features'] for r in train], names)
    design = transform([r['features'] for r in train], normalizer)
    residual = np.array([r[target]-r[raw_key]-anchor_bias for r in train])
    penalty = np.eye(design.shape[1])*alpha
    penalty[0,0] = 0.
    coefficients = np.linalg.solve(design.T@design+penalty, design.T@residual)
    if not np.isfinite(coefficients).all():
        raise ValueError('Nonfinite game-model coefficients.')
    model['correction'] = {'normalizer':normalizer,'coefficients':coefficients.tolist()}
    return model


def predict_model(model, example):
    value = example[model['rawKey']]+model['bias']
    correction = model['correction']
    if correction:
        value += float(transform([example['features']], correction['normalizer'])[0]@np.asarray(correction['coefficients']))
    if not math.isfinite(value):
        raise ValueError('Nonfinite game prediction.')
    # No market probabilities or arbitrary caps; broad impossible outputs are
    # withheld by the live adapter rather than silently interpreted as an edge.
    return value


def score(model, examples):
    observations = []
    for row in examples:
        estimate = predict_model(model, row)
        error = estimate-row[model['target']]
        observations.append({'id':row['id'],'day':row['day'],'prediction':estimate,
                             'actual':row[model['target']],'error':error,'absoluteError':abs(error)})
    n = len(observations)
    return {'games':n,'dates':len({r['day'] for r in observations}),
            'mae':sum(r['absoluteError'] for r in observations)/n if n else None,
            'rmse':math.sqrt(sum(r['error']**2 for r in observations)/n) if n else None,
            'bias':sum(r['error'] for r in observations)/n if n else None}, observations


def paired_interval(baseline, candidate):
    if [r['id'] for r in baseline] != [r['id'] for r in candidate]:
        raise ValueError('Game comparisons require identical observations.')
    groups = defaultdict(list)
    for base, other in zip(baseline,candidate):
        groups[base['day']].append(base['absoluteError']-other['absoluteError'])
    if not groups:
        return {'improvement':None,'improvementCI95':None}
    values = list(groups.values())
    sums = np.asarray([sum(v) for v in values]);counts = np.asarray([len(v) for v in values])
    rng = np.random.default_rng(20261127)
    draws = rng.integers(0,len(values),size=(1000,len(values)))
    distribution = sums[draws].sum(axis=1)/counts[draws].sum(axis=1)
    return {'improvement':float(sums.sum()/counts.sum()),
            'improvementCI95':np.quantile(distribution,[.025,.975]).tolist(),
            'method':'Paired Eastern-date cluster bootstrap,1,000 resamples; positive favors candidate.',
            'limitation':'Exposed historical reference; does not account for all selection uncertainty.'}


def run(context_path=None, injury_path=None, output_dir=None):
    context_path = Path(context_path or ROOT/'data/history/team_context.json')
    injury_path = Path(injury_path or ROOT/'data/injuries/nba_injuries.json')
    data = json.loads(context_path.read_text())
    if data.get('status') != 'complete':
        raise ValueError('A completed team-context collection is required.')
    context = build_context_index(data)
    injuries = build_injury_index(json.loads(injury_path.read_text())) if injury_path.exists() else None
    rows = build_examples(data,context,injuries)
    train,validation = split(rows,'train'),split(rows,'validation')
    if len(train)<200 or len(validation)<200:
        raise ValueError('At least200 training and200 validation games required.')
    out = Path(output_dir or ROOT/'data/experiments/game-v1')
    run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    archive = out/'runs'/run_id
    plan = {'createdAt':datetime.now(timezone.utc).isoformat(),'groups':GROUPS,'alphas':ALPHAS,'splits':SPLITS,
            'selectionMetric':'Validation MAE, separately for margin and total; baseline eligible.',
            'trainingFingerprint':digest(train),'validationFingerprint':digest(validation),
            'contextFingerprint':hashlib.sha256(context_path.read_bytes()).hexdigest(),
            'injuryFingerprint':hashlib.sha256(injury_path.read_bytes()).hexdigest() if injury_path.exists() else None,
            'codeHashes':{name:hashlib.sha256((ROOT/'nba'/name).read_bytes()).hexdigest() for name in
                ('game_experiment.py','context_history.py','injury_history.py','regression.py','data_quality.py','providers.py')},
            'independentEvidence':False,'deploymentChanged':False}
    atomic_json(archive/'plan.json',plan)
    models, report = {}, {}
    for target in TARGETS:
        candidates = [fit_model(train,target)]
        for group in GROUPS:
            if group == 'injuries' and (injuries is None or sum(r['coverage']['teamInjury'] for r in train)<150):
                continue
            for alpha in ALPHAS:
                candidates.append(fit_model(train,target,group,alpha))
        trials = [{'id':m['id'],'metrics':score(m,validation)[0]} for m in candidates]
        selected = min(range(len(candidates)),key=lambda i:trials[i]['metrics']['mae'])
        models[target] = candidates[selected]
        report[target] = {'selectedId':candidates[selected]['id'],'trials':trials}
    atomic_json(archive/'selection.json',{'selectedAt':datetime.now(timezone.utc).isoformat(),'models':models})
    for target in TARGETS:
        baseline = fit_model(train,target)
        for name in SPLITS:
            part = split(rows,name)
            base_metrics,base_rows = score(baseline,part)
            candidate_metrics,candidate_rows = score(models[target],part)
            report[target][name] = {'baseline':base_metrics,'candidate':candidate_metrics}
            if name in ('reference','audit'):
                report[target][name]['difference'] = paired_interval(base_rows,candidate_rows)
    result = {'createdAt':datetime.now(timezone.utc).isoformat(),'runId':run_id,'plan':plan,
              'samples':{s:len(split(rows,s)) for s in SPLITS},'targets':report,
              'coverage':{s:{key:sum(r['coverage'][key] for r in split(rows,s)) for key in ('teamInjury','opponentInjury')} for s in SPLITS},
              'decision':'Exploratory game projections only. No active model change, calibrated betting probability or ROI claim.',
              'independentEvidence':False,'deploymentChanged':False}
    bundle = {'runId':run_id,'models':models,'codeHashes':plan['codeHashes'],'createdAt':result['createdAt']}
    bundle['version'] = digest(bundle)[:16]
    atomic_json(archive/'report.json',result)
    atomic_json(archive/'selected-models.json',bundle)
    atomic_json(out/'latest.json',result)
    atomic_json(out/'selected-models.json',bundle)
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output-dir')
    args=parser.parse_args()
    result=run(output_dir=args.output_dir)
    print(json.dumps({'runId':result['runId'],'samples':result['samples'],'targets':result['targets'],
                      'decision':result['decision']},indent=2))


if __name__=='__main__':main()
