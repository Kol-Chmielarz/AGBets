"""Current pregame margin/total research, explicitly without cover probabilities."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from nba.data_quality import appearance_exclusion
from nba.experimental import ROOT, _inputs, stamp
from nba.providers import instant

ET=ZoneInfo('America/New_York')


def game_projection(game, root=ROOT, now=None):
    now=now or datetime.now(timezone.utc)
    start=instant(game.get('date'))
    if game.get('state')!='pre' or start is None or start<=now or start.astimezone(ET).date()!=now.astimezone(ET).date():
        return {'available':False,'warnings':['Game-model research is limited to today’s pregame regular-season slate.']}
    target={'id':game['id'],'date':game['date'],'season':game.get('season'),
            'teamId':game['home']['id'],'opponentId':game['away']['id'],'knowledgeCutoff':now.isoformat()}
    if str(game.get('seasonType'))!='2' or appearance_exclusion(target):
        return {'available':False,'warnings':['Game is outside verified regular-season scope.']}
    try:
        from nba.game_experiment import pregame_features,predict_model
        root=Path(root)
        bundle=json.loads((root/'data/experiments/game-v1/selected-models.json').read_text())
        if not bundle.get('codeHashes'):
            raise ValueError('Game experiment lacks frozen implementation hashes.')
        changed=[]
        for name,expected in bundle['codeHashes'].items():
            if Path(name).name!=name:
                raise ValueError('Invalid game-model implementation path.')
            if hashlib.sha256((root/'nba'/name).read_bytes()).hexdigest()!=expected:
                changed.append(name)
        context,injuries=_inputs(str(root),stamp(root/'data/history/team_context.json'),stamp(root/'data/injuries/nba_injuries.json'))
        if context is None or context.as_of!=now.astimezone(ET).date().isoformat():
            raise ValueError('Completed historical team context is not current through today.')
        example=pregame_features(target,context,injuries)
        if example is None:
            raise ValueError('Both teams need five prior regular-season appearances.')
        report=json.loads((root/'data/experiments/game-v1/latest.json').read_text())
        candidate={};baseline={}
        for key,model in bundle['models'].items():
            candidate[key]=predict_model(model,example)
            baseline[key]=example[model['rawKey']]+model['bias']
        for values in (candidate,baseline):
            values.update(homePoints=(values['total']+values['margin'])/2,
                          awayPoints=(values['total']-values['margin'])/2)
            if not all(40<=values[key]<=200 for key in ('homePoints','awayPoints')):
                raise ValueError('Game estimate lies outside broad sanity bounds; withheld.')
        version=hashlib.sha256((bundle['version']+':game-inference-v1').encode()).hexdigest()[:16]
        extra_warnings=['Implementation files changed since freezing; numerical behavior is pinned by tests/test_golden.py.'] if changed else []
        return {'available':True,'baseline':baseline,'experimental':candidate,'coverage':example['coverage'],
                'featureThroughDate':example['featureThroughDate'],'observedAt':now.isoformat(),
                'version':version,'experimentRunId':bundle['runId'],
                'evidence':{key:{'selectedId':report['targets'][key]['selectedId'],
                                'reference':report['targets'][key]['reference'],'audit':report['targets'][key]['audit']}
                            for key in ('margin','total')},
                'sources':example['injurySources'],
                'warnings':['Game-model improvements were not consistent in exposed historical replays; use as research context only.',
                            'Expected margin is home minus away. Totals include overtime outcomes; cover/winner probabilities are not calibrated.',
                            'No historical offered lines, prices or settlement replay; no demonstrated betting edge.']+extra_warnings+example['warnings']}
    except (ImportError,OSError,ValueError,KeyError,TypeError) as exc:
        return {'available':False,'warnings':[f'Game projection unavailable: {exc}']}
