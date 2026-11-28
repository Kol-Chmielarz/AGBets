"""Immutable future-game baseline/challenger pairs; no betting or promotion."""
from datetime import datetime,timezone
from contextlib import contextmanager
import json
import math
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

from nba.game_research import game_projection, ROOT
from nba.providers import ProviderService, instant
from nba.storage import Store,utcnow


class GameLedger:
    def __init__(self,path):
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.connect() as db:
            db.execute('CREATE TABLE IF NOT EXISTS game_forecasts (game_id TEXT, version TEXT, payload TEXT, outcome TEXT, PRIMARY KEY(game_id,version))')

    @contextmanager
    def connect(self):
        db=sqlite3.connect(self.path,timeout=20)
        try:
            with db:yield db
        finally:db.close()

    def record(self,game,projection):
        now=datetime.now(timezone.utc)
        start=instant(game['date']);observed=instant(projection.get('observedAt'))
        if not projection.get('available') or not start or not observed or not observed<=now<start:
            raise ValueError('A prospective game projection must be received before tipoff.')
        if game.get('state') is not None and game['state']!='pre':
            raise ValueError('Only pregame projections can be recorded.')
        day=start.astimezone(ZoneInfo('America/New_York')).date().isoformat()
        if not projection.get('featureThroughDate') or projection['featureThroughDate']>=day:
            raise ValueError('Game features must end before target calendar day.')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            now=datetime.now(timezone.utc)
            if not observed<=now<start:
                raise ValueError('Game started before its forecast could be recorded.')
            payload={'game':game,'projection':projection,'recordedAt':now.isoformat(),'day':day}
            return bool(db.execute('INSERT OR IGNORE INTO game_forecasts VALUES(?,?,?,NULL)',
                (str(game['id']),projection['version'],json.dumps(payload,allow_nan=False))).rowcount)

    def settle(self,records):
        outcomes={};duplicates=set()
        for record in records:
            if not record.get('countsTowardRegularSeason',True):continue
            identity=str(record.get('id',''))
            if identity in outcomes:duplicates.add(identity)
            outcomes[identity]=record
        for identity in duplicates:outcomes.pop(identity,None)
        now=datetime.now(timezone.utc)
        graded=0
        with self.connect() as db:
            for game_id,version,payload in db.execute('SELECT game_id,version,payload FROM game_forecasts WHERE outcome IS NULL').fetchall():
                actual=outcomes.get(game_id)
                forecast=json.loads(payload)
                start=instant(forecast['game']['date'])
                if actual is None or start is None or start>=now:
                    continue
                actual_start=instant(actual.get('date'));fetched=instant(actual.get('sourceFetchedAt'))
                status=actual.get('status') or {}
                status_type=status.get('type',status) if isinstance(status,dict) else {}
                if not isinstance(status_type,dict):continue
                if (actual.get('completed') is not True or status_type.get('completed') is False or
                    actual.get('state') in ('pre','in') or status_type.get('state') in ('pre','in') or
                    actual_start is None or fetched is None or
                    actual_start.astimezone(ZoneInfo('America/New_York')).date().isoformat()!=forecast['day'] or
                    not max(start,actual_start)<fetched<=now):
                    continue
                if actual.get('season') is not None and forecast['game'].get('season') is not None and str(actual['season'])!=str(forecast['game']['season']):
                    continue
                if any(str((actual.get(side) or {}).get('id'))!=str(forecast['game'][side]['id']) for side in ('home','away')):
                    continue
                try:
                    values=[actual[side]['points'] for side in ('home','away')]
                    if any(isinstance(value,bool) for value in values):continue
                    home,away=map(float,values)
                    if any(not math.isfinite(value) or not value.is_integer() or not 0<=value<=500 for value in (home,away)) or home==away:continue
                except (KeyError,ValueError,TypeError):continue
                outcome={'margin':home-away,'total':home+away,'gameId':game_id,'date':actual['date'],
                         'homeId':str(actual['home']['id']),'awayId':str(actual['away']['id']),
                         'completed':True,'observedAt':utcnow(),'sourceFetchedAt':actual['sourceFetchedAt']}
                db.execute('UPDATE game_forecasts SET outcome=? WHERE game_id=? AND version=?',
                           (json.dumps(outcome,allow_nan=False),game_id,version))
                graded+=1
        return graded

    def summary(self):
        with self.connect() as db:
            rows=db.execute('SELECT version,payload,outcome FROM game_forecasts').fetchall()
        versions={};unique_graded=set()
        for version,payload,outcome in rows:
            bucket=versions.setdefault(version,{'forecasts':0,'gradedGames':0,'dates':set(),'losses':{}})
            bucket['forecasts']+=1
            if outcome is None:continue
            prediction=json.loads(payload);actual=json.loads(outcome)
            unique_graded.add(str(prediction['game']['id']))
            bucket['gradedGames']+=1;bucket['dates'].add(prediction['day'])
            for target in ('margin','total'):
                target_losses=bucket['losses'].setdefault(target,{'baseline':[],'experimental':[]})
                for model in target_losses:
                    target_losses[model].append(abs(prediction['projection'][model][target]-actual[target]))
        for bucket in versions.values():
            bucket['dates']=len(bucket['dates'])
            bucket['metrics']={target:{model+'Mae':sum(losses)/len(losses) for model,losses in values.items()}
                               for target,values in bucket.pop('losses').items()}
            bucket['deploymentAllowed']=False
        return {'forecasts':len(rows),'gradedGames':len(unique_graded),
                'gradedForecastPairs':sum(v['gradedGames'] for v in versions.values()),
                'byVersion':versions,'scope':'Matched pregame point-estimate pairs; no moneyline/cover probability or sportsbook ROI.'}


def run_game_paper(cache=None,root=ROOT):
    root=Path(root);cache=cache or Store(root/'data/history/cache.sqlite3')
    ledger=GameLedger(root/'data/models/game-paper.sqlite3')
    context=json.loads((root/'data/history/team_context.json').read_text())
    # ContextCollector's normalized record schema is produced only after its
    # completed-game check. Make that trusted schema contract explicit at the
    # ledger boundary without overriding an explicit contrary marker.
    completed=[{'completed':True,**record} for record in context['records']] if context.get('status')=='complete' else []
    graded=ledger.settle(completed)
    today=datetime.now(ZoneInfo('America/New_York')).date().isoformat()
    slate=ProviderService(cache).games(today)
    saved=0;warnings=list(slate.get('warnings',[]))
    if not any(s.get('stale') or s.get('error') for s in slate.get('sources',[])):
        for game in slate['games']:
            if game.get('state')!='pre':continue
            projection=game_projection(game,root)
            if projection.get('available'):
                saved+=ledger.record(game,projection)
            else:
                warnings.extend(projection.get('warnings',[]))
    else:warnings.append('Stale schedule; new game-model forecasts withheld.')
    return {**ledger.summary(),'newForecasts':saved,'newlyGraded':graded,'warnings':list(dict.fromkeys(warnings))}
