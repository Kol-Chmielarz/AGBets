"""Frozen-model diagnostics on the broader historical NBA player universe."""
from collections import Counter
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path

from nba.context_experiment import build_examples,evaluate_rows,split_rows,SPLITS,digest,load_indexes
from nba.data_quality import appearance_exclusion
from nba.experimental import frozen_bundle,ROOT
from nba.history import atomic_json
from nba.regression import numeric


def player_dataset(context):
    rows=[];excluded=Counter();seen=set()
    for game in context['records']:
        if not game.get('countsTowardRegularSeason',True):
            excluded['workloadOnlyGames']+=1;continue
        if game.get('qualityIssues'):
            excluded['gamesWithSourceDisagreement']+=1;continue
        for player in game['players']:
            team_id=str(player.get('teamId'))
            if team_id not in {str(game['home']['id']),str(game['away']['id'])}:
                excluded['invalidTeam']+=1;continue
            home=team_id==str(game['home']['id'])
            opponent=game['away'] if home else game['home']
            row={'id':str(game['id']),'gameId':str(game['id']),'date':game['date'],'season':game['season'],
                 'playerId':str(player['id']),'playerName':player.get('name'),
                 'teamId':team_id,'opponentId':str(opponent['id']),'home':home,
                 'minutes':numeric(player.get('minutes')),'fg3m':numeric(player.get('fg3m')),
                 'fg3a':numeric(player.get('fg3a')),'points':numeric(player.get('points')),
                 'started':player.get('started'),'seasonType':'regular',
                 'sourceFetchedAt':game.get('sourceFetchedAt')}
            if appearance_exclusion(row):excluded['nonClubAppearance']+=1;continue
            if (player.get('didNotPlay') or row['minutes'] is None or row['minutes']<=0 or
                row['fg3m'] is None or row['fg3a'] is None or not 0<=row['fg3m']<=row['fg3a']<=60):
                excluded['missingOrNonAppearance']+=1;continue
            identity=(row['id'],row['playerId'])
            if identity in seen:raise ValueError('Duplicate normalized player/game in broad archive.')
            seen.add(identity);rows.append(row)
    return {'createdAt':datetime.now(timezone.utc).isoformat(),'rows':rows,
            'cohort':{'asOf':'2024-10-29','definition':'Dynamic historical participants; at least five prior same-season appearances required. No current-roster selection.'},
            'counts':{'rows':len(rows),'players':len({r['playerId'] for r in rows})},
            'excluded':dict(excluded),'source':'Completed ESPN team box scores; retrospective source, not original live snapshots.'}


def strata(example,original_ids):
    features=example['features']
    minutes=features.get('M.minutes_mean_20')
    rate=features.get('B.attemptRate20')
    return {'all':True,'rotation':minutes is not None and minutes>=20,
            'threePointRotation':minutes is not None and rate is not None and minutes>=20 and rate*minutes>=3,
            'outsideOriginalCohort':example['playerId'] not in original_ids}


def run(root=ROOT):
    root=Path(root)
    context_path=root/'data/history/team_context.json'
    raw=json.loads(context_path.read_text())
    if raw.get('status')!='complete':raise ValueError('Complete team archive required.')
    dataset=player_dataset(raw)
    atomic_json(root/'data/history/nba_players_broad.json',dataset)
    original=json.loads((root/'data/history/nba_3pm.json').read_text())
    original_ids={str(p['id']) for p in original['cohort']['players']}
    bundle=frozen_bundle(root)
    if bundle is None:raise ValueError('A frozen selected model is required.')
    context,injuries=(None,None) if bundle['group']=='minutes' else load_indexes(context_path,root/'data/injuries/nba_injuries.json')
    examples,excluded=build_examples(dataset,context,injuries)
    out=root/'data/experiments/broad-validation'
    run_id=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    archive=out/'runs'/run_id
    plan={'createdAt':datetime.now(timezone.utc).isoformat(),'experimentVersion':bundle['experimentVersion'],
          'datasetFingerprint':digest(dataset['rows']),'splits':SPLITS,
          'strata':['all','rotation','threePointRotation','outsideOriginalCohort'],
          'trainingChanged':False,'selectionChanged':False,'independentEvidence':False,
          'codeHash':hashlib.sha256(Path(__file__).read_bytes()).hexdigest()}
    atomic_json(archive/'plan.json',plan)
    result={'runId':run_id,'createdAt':datetime.now(timezone.utc).isoformat(),'plan':plan,
            'sourceCounts':dataset['counts'],'excluded':{**dataset['excluded'],**excluded},'strata':{}}
    for name in plan['strata']:
        selected=[r for r in examples if strata(r,original_ids)[name]]
        result['strata'][name]={}
        for period in SPLITS:
            part=split_rows(selected,period)
            baseline,_=evaluate_rows(part)
            candidate,_=evaluate_rows(part,bundle)
            result['strata'][name][period]={'baseline':baseline,'candidate':candidate}
        print(name,{s:result['strata'][name][s]['candidate']['appearances'] for s in SPLITS},flush=True)
    result['warnings']=['No retraining, reselection or deployment change. Wider-universe exposed historical diagnostics only.',
        'All-appearance Brier is easier for low-volume players; inspect the prior-defined three-point rotation stratum.',
        'Team-box minutes and game-log minutes may have different rounding or source corrections; this dataset is separate from the original cohort.',
        'Eligibility conditions on a positive-minute appearance, not the chance of playing or a sportsbook settlement rule.']
    atomic_json(archive/'report.json',result)
    atomic_json(out/'latest.json',result)
    return result


if __name__=='__main__':
    result=run()
    print(json.dumps({'runId':result['runId'],'sourceCounts':result['sourceCounts'],'excluded':result['excluded']},indent=2))
