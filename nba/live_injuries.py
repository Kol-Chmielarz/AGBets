"""Bounded on-demand official injury refresh shared by app and hourly review."""
from datetime import datetime,timezone
import fcntl
import json
from pathlib import Path

from nba.history import atomic_json
from nba.injury_history import Collector
from nba.providers import instant

ROOT=Path(__file__).resolve().parents[1]


def refresh_official(root=ROOT,ttl=300,force=False):
    directory=Path(root)/'data/injuries'
    directory.mkdir(parents=True,exist_ok=True)
    status_path=directory/'refresh-status.json'
    now=datetime.now(timezone.utc)
    try:
        with (directory/'refresh.lock').open('a') as lock:
            try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                return {'status':'refreshing','warnings':['Another official-report refresh is in progress; using the last completed snapshot.']}
            try:previous=json.loads(status_path.read_text())
            except (OSError,ValueError):previous={}
            checked=instant(previous.get('checkedAt'))
            if not force and checked and 0<=(now-checked).total_seconds()<ttl:
                return {**previous,'cachedCheck':True}
            try:
                collector=Collector(directory)
                url=collector.latest_official_url()
                checks=collector.manifest.get('indexChecks',[])
                # One bounded retry for transport failure only. HTTP denials,
                # rate limits and parser failures remain explicit failures.
                if not url and checks and checks[-1].get('error')=='URLError':
                    url=collector.latest_official_url()
                if not url:raise RuntimeError('Official index did not provide a current report link.')
                entry=collector.ingest(url,retry_missing=True)
                if entry.get('status')!='parsed':
                    raise RuntimeError(f'Latest official report could not be parsed ({entry.get("status")}).')
                result=collector.publish()
                report=next((r for r in result.get('reports',[]) if r.get('sourceUrl')==url),{})
                status={'status':'ok','checkedAt':now.isoformat(),'sourceUrl':url,
                        'publishedAt':report.get('publishedAt'),'reports':result['counts']['reports'],
                        'warnings':[],'cachedCheck':False}
            except Exception as exc:
                status={'status':'failed','checkedAt':now.isoformat(),'warnings':[
                    f'Official injury refresh failed; archived source timestamps remain visible: {exc}']}
            atomic_json(status_path,status)
            return status
    except Exception as exc:
        return {'status':'failed','checkedAt':now.isoformat(),'warnings':[
            f'Official injury refresh could not acquire/persist its local state: {exc}']}
