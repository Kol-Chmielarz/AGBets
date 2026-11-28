"""Official NBA injury-report archives with pre-tipoff as-of joins.

PDF ingestion uses pdfplumber when installed, or the detected Codex bundled
Python runtime. Reading normalized snapshots and joining features is stdlib-only.
The printed PDF header, not its filename, supplies the report timestamp.
"""
import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import hashlib
import importlib.util
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
ET = ZoneInfo('America/New_York')
INDEX_URL = 'https://www.nba.com/players/injury-report'
PDF_BASE = 'https://ak-static.cms.nba.com/referee/injury/'
STATUSES = {'Available', 'Out', 'Probable', 'Questionable', 'Doubtful'}
TEAMS = {
    '1': ('ATL', 'Atlanta Hawks'), '2': ('BOS', 'Boston Celtics'),
    '17': ('BKN', 'Brooklyn Nets'), '30': ('CHA', 'Charlotte Hornets'),
    '4': ('CHI', 'Chicago Bulls'), '5': ('CLE', 'Cleveland Cavaliers'),
    '6': ('DAL', 'Dallas Mavericks'), '7': ('DEN', 'Denver Nuggets'),
    '8': ('DET', 'Detroit Pistons'), '9': ('GSW', 'Golden State Warriors'),
    '10': ('HOU', 'Houston Rockets'), '11': ('IND', 'Indiana Pacers'),
    '12': ('LAC', 'LA Clippers'), '13': ('LAL', 'Los Angeles Lakers'),
    '29': ('MEM', 'Memphis Grizzlies'), '14': ('MIA', 'Miami Heat'),
    '15': ('MIL', 'Milwaukee Bucks'), '16': ('MIN', 'Minnesota Timberwolves'),
    '3': ('NOP', 'New Orleans Pelicans'), '18': ('NYK', 'New York Knicks'),
    '25': ('OKC', 'Oklahoma City Thunder'), '19': ('ORL', 'Orlando Magic'),
    '20': ('PHI', 'Philadelphia 76ers'), '21': ('PHX', 'Phoenix Suns'),
    '22': ('POR', 'Portland Trail Blazers'), '23': ('SAC', 'Sacramento Kings'),
    '24': ('SAS', 'San Antonio Spurs'), '28': ('TOR', 'Toronto Raptors'),
    '26': ('UTA', 'Utah Jazz'), '27': ('WAS', 'Washington Wizards'),
}


def utcnow():
    return datetime.now(timezone.utc).isoformat()


def instant(value):
    try:
        stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return stamp if stamp.tzinfo else None
    except ValueError:
        return None


def normalize_name(value):
    value = str(value or '')
    if ',' in value:
        last, first = value.split(',', 1)
        value = first.strip() + ' ' + last.strip()
    plain = unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9]', '', plain)


TEAM_IDS = {normalize_name(name): tid for tid, (_, name) in TEAMS.items()}
TEAM_IDS[normalize_name('Los Angeles Clippers')] = '12'


def display_player(value):
    if ',' not in value:
        return value.strip()
    last, first = value.split(',', 1)
    return first.strip() + ' ' + last.strip()


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def extract_layout(path):
    """Return geometry, preserving row boundaries and page-spanning reasons."""
    if importlib.util.find_spec('pdfplumber'):
        import pdfplumber
        pages = []
        with pdfplumber.open(path) as document:
            for page in document.pages:
                pages.append({'width': page.width, 'height': page.height,
                    'words': [{k: w[k] for k in ('text', 'x0', 'x1', 'top', 'bottom')}
                              for w in page.extract_words(x_tolerance=1, y_tolerance=2)],
                    'lines': [{k: line[k] for k in ('x0', 'x1', 'top')} for line in page.lines]})
        return pages
    runtime = os.getenv('NBA_PDF_PYTHON')
    if not runtime:
        bundled = Path.home() / '.cache/codex-runtimes/codex-primary-runtime/dependencies/python/bin/python3'
        runtime = str(bundled) if bundled.is_file() else None
    if not runtime:
        raise RuntimeError('PDF ingestion needs pdfplumber or NBA_PDF_PYTHON pointing to an interpreter with pdfplumber.')
    process = subprocess.run([runtime, '-m', 'nba.injury_history', '--extract-layout', str(Path(path).resolve())],
                             cwd=ROOT, capture_output=True, text=True, timeout=45, check=False)
    if process.returncode:
        raise RuntimeError('PDF layout extraction failed in the configured runtime.')
    return json.loads(process.stdout)


def words_text(words):
    return ' '.join(w['text'] for w in sorted(words, key=lambda w: (round(w['top']/2), w['x0']))).strip()


def parse_report_layout(pages, source_url, observed_at):
    if not pages:
        raise ValueError('Empty PDF.')
    header = words_text([w for w in pages[0]['words'] if w['top'] < 85])
    match = re.search(r'Injury\s+Report:\s*(\d{2}/\d{2}/\d{2})\s+(\d{1,2}:\d{2})\s*(AM|PM)', header)
    if not match:
        raise ValueError('Printed publication timestamp missing from PDF header.')
    published = datetime.strptime(' '.join(match.groups()), '%m/%d/%y %I:%M %p').replace(tzinfo=ET)
    observed = instant(observed_at)
    if observed and published > observed + timedelta(minutes=5):
        raise ValueError('Printed report timestamp is unexpectedly in the future.')
    # These named columns are validated from the first-page table header; the
    # same column positions continue on later pages without repeated headings.
    first_words = pages[0]['words']
    table_words = [w for w in first_words if 85 < w['top'] < 125]
    starts = {}
    for label, token in [('matchup', 'Matchup'), ('team', 'Team'), ('player', 'Player'),
                         ('status', 'Current'), ('reason', 'Reason')]:
        found = next((w for w in table_words if w['text'] == token), None)
        if not found:
            raise ValueError(f'Expected PDF table column missing: {label}.')
        starts[label] = found['x0'] - 4
    if not list(starts.values()) == sorted(starts.values()):
        raise ValueError('Unexpected injury-table column order.')
    columns = [('prefix', 0, starts['matchup']),
               ('matchup', starts['matchup'], starts['team']),
               ('team', starts['team'], starts['player']),
               ('player', starts['player'], starts['status']),
               ('status', starts['status'], starts['reason']),
               ('reason', starts['reason'], pages[0]['width'])]
    current_date = current_matchup = current_team = current_time = None
    records = []
    unparsed = []
    for page_number, page in enumerate(pages, 1):
        floor = max((w['bottom'] for w in page['words'] if 85 < w['top'] < 125 and w['text'] == 'Matchup'), default=75) + 4
        ceiling = min((w['top'] for w in page['words'] if w['text'] == 'Page' and w['top'] > page['height'] - 80), default=page['height']-30)
        cuts = sorted(set(round(line['top'], 2) for line in page['lines']
                          if line['x0'] <= starts['reason'] + 2 and line['x1'] >= page['width'] - 30
                          and floor < line['top'] < ceiling))
        lower = floor
        for upper in cuts + [ceiling]:
            words = [w for w in page['words'] if lower <= (w['top']+w['bottom'])/2 < upper]
            lower = upper
            if not words:
                continue
            cells = {label: words_text([w for w in words if left <= w['x0'] < right]) for label,left,right in columns}
            date_match = re.search(r'\d{2}/\d{2}/\d{4}', cells['prefix'])
            time_match = re.search(r'\d{1,2}:\d{2}\s*\(ET\)', cells['prefix'])
            if date_match:
                current_date = datetime.strptime(date_match[0], '%m/%d/%Y').date().isoformat()
                current_matchup = current_team = None
            if time_match:
                current_time = time_match[0]
            if cells['matchup']:
                candidate = cells['matchup'].replace(' ', '')
                if not re.fullmatch(r'[A-Z]{2,3}@[A-Z]{2,3}', candidate):
                    unparsed.append({'page':page_number,'reason':'Unknown matchup cell','text':cells['matchup']})
                    continue
                current_matchup, current_team = candidate, None
            if cells['team']:
                candidate_id = TEAM_IDS.get(normalize_name(cells['team']))
                if not candidate_id:
                    unparsed.append({'page':page_number,'reason':'Unknown team cell','text':cells['team']})
                    continue
                current_team = TEAMS[candidate_id][1]
            marker = ' '.join(cells[k] for k in ('player','status','reason')).strip()
            not_submitted = 'NOT YET SUBMITTED' in marker
            explicit_none = marker.upper() in {'NONE', 'NO INJURIES TO REPORT'}
            status = cells['status']
            if not_submitted or explicit_none or status in STATUSES:
                if not current_date or not current_matchup or not current_team:
                    unparsed.append({'page':page_number,'reason':'Missing inherited game/team metadata','text':marker})
                    continue
                if status in STATUSES and not cells['player']:
                    unparsed.append({'page':page_number,'reason':'Missing player name','text':marker})
                    continue
                team_id = TEAM_IDS[normalize_name(current_team)]
                if TEAMS[team_id][0] not in current_matchup.split('@'):
                    unparsed.append({'page':page_number,'reason':'Team does not belong to matchup','text':current_team})
                    continue
                records.append({'publishedAt':published.astimezone(timezone.utc).isoformat(),
                    'publicationTimeZone':'America/New_York', 'gameDate':current_date,
                    'matchup':current_matchup, 'scheduledTimeText':current_time,
                    'team':current_team, 'teamId':team_id,
                    'player':display_player(cells['player']) if status in STATUSES else None,
                    'sourcePlayerName':cells['player'] if status in STATUSES else None,
                    'status':'NOT YET SUBMITTED' if not_submitted else 'NO INJURIES REPORTED' if explicit_none else status,
                    'reason':cells['reason'] if status in STATUSES else None,
                    'teamReportSubmitted':not not_submitted,
                    'sourceUrl':source_url, 'observedAt':observed_at, 'page':page_number})
            elif cells['reason'] and not any(cells[k] for k in ('prefix','matchup','team','player','status')) and records:
                # A reason can continue at the top of the next PDF page.
                records[-1]['reason'] = ((records[-1].get('reason') or '') + ' ' + cells['reason']).strip()
            else:
                unparsed.append({'page':page_number,'reason':'Unrecognized table row','text':words_text(words)})
    if unparsed:
        raise ValueError('Report rejected because table rows could not be parsed: ' + json.dumps(unparsed[:3]))
    visible_statuses=sum(w['text'] in STATUSES and starts['status']<=w['x0']<starts['reason']
                         for page in pages for w in page['words'])
    parsed_statuses=sum(record['status'] in STATUSES for record in records)
    if visible_statuses!=parsed_statuses:
        raise ValueError(f'Visible status rows ({visible_statuses}) do not match normalized rows ({parsed_statuses}).')
    if not records:
        raise ValueError('No verifiable injury or submission rows parsed.')
    return {'sourceUrl':source_url, 'observedAt':observed_at,
            'publishedAt':published.astimezone(timezone.utc).isoformat(),
            'printedHeader':match[0], 'publicationTimeZone':'America/New_York',
            'pages':len(pages), 'records':records, 'status':'parsed',
            'publicationEvidence':'Printed report timestamp; original server first-publication time is not independently archived.'}


class InjuryIndex:
    def __init__(self, dataset):
        self.dataset = dataset
        grouped = defaultdict(lambda: defaultdict(list))
        records = dataset.get('records')
        if records is None:
            records = [r for report in dataset.get('reports', []) for r in report.get('records', [])]
        seen = set()
        for record in records:
            published = instant(record.get('publishedAt'))
            if (not published or not record.get('gameDate') or not record.get('teamId')
                    or not re.fullmatch(r'[A-Z]{2,3}@[A-Z]{2,3}', str(record.get('matchup')))):
                continue
            identity = (record['gameDate'],record['matchup'],str(record['teamId']),published,
                        normalize_name(record.get('player')),record.get('status'),record.get('reason'))
            if identity in seen:
                continue
            seen.add(identity)
            grouped[(record['gameDate'], record.get('matchup'), str(record['teamId']))][published].append(record)
        self.snapshots = {key: sorted(value.items(), key=lambda pair: pair[0]) for key,value in grouped.items()}
        self.keys_by_day_team = defaultdict(list)
        for key in self.snapshots:
            self.keys_by_day_team[(key[0],key[2])].append(key)

    def _snapshot(self, day, team_id, opponent_id, home, cutoff):
        if team_id not in TEAMS or opponent_id not in TEAMS:
            return None
        team_code, opponent_code = TEAMS[team_id][0], TEAMS[opponent_id][0]
        expected = f'{opponent_code}@{team_code}' if home is True else f'{team_code}@{opponent_code}' if home is False else None
        keys = [key for key in self.keys_by_day_team.get((day,team_id),[]) if
                (key[1] == expected if expected else set(key[1].split('@')) == {team_code,opponent_code})]
        if len(keys) != 1:
            return None
        eligible = [(stamp, records) for stamp,records in self.snapshots[keys[0]] if stamp < cutoff]
        return eligible[-1] if eligible else None

    def features_for(self, row, context_index=None):
        cutoff = instant(row.get('date'))
        if cutoff is None:
            try:
                cutoff = datetime.combine(date.fromisoformat(str(row.get('date'))[:10]), datetime.min.time(), ET)
            except ValueError:
                return {'pointInTime':False,'asOf':None,'features':{},'values':{},'availability':{},
                        'teamInjuries':[],'opponentInjuries':[],'warnings':['Exact target game date unavailable.']}
        day = cutoff.astimezone(ET).date().isoformat()
        if row.get('knowledgeCutoff') is not None:
            knowledge_cutoff=instant(row['knowledgeCutoff'])
            if knowledge_cutoff is None:
                return {'pointInTime':False,'asOf':None,'features':{},'values':{},'availability':{},
                        'teamInjuries':[],'opponentInjuries':[],'warnings':['Forecast knowledge cutoff must include a timezone.']}
            cutoff=min(cutoff,knowledge_cutoff)
        team_id, opponent_id = str(row.get('teamId') or ''), str(row.get('opponentId') or '')
        selected = {}
        selected['team'] = self._snapshot(day,team_id,opponent_id,row.get('home'),cutoff)
        selected['opponent'] = self._snapshot(day,opponent_id,team_id,
                                            not row['home'] if isinstance(row.get('home'),bool) else None,cutoff)
        values, available, sources, warnings = {}, {}, [], []
        rows_by_side = {}
        for side,snapshot in selected.items():
            submitted = bool(snapshot) and all(r.get('teamReportSubmitted') is True for r in snapshot[1])
            if submitted:
                player_states = defaultdict(set)
                for record in snapshot[1]:
                    if record.get('player'):
                        player_states[normalize_name(record['player'])].add(record.get('status'))
                player_count=sum(bool(record.get('player')) for record in snapshot[1])
                if any(len(states)>1 for states in player_states.values()) or player_count>len(player_states):
                    submitted = False
                    warnings.append(f'{side.title()} snapshot has conflicting player rows at the same printed timestamp; its features remain unknown.')
            available[side+'ReportKnown'] = submitted
            values['known'+side.title()+'Report'] = submitted
            records = snapshot[1] if snapshot else []
            rows_by_side[side] = [dict(r) for r in records if r.get('player')] if submitted else []
            for status in ('Out','Questionable','Doubtful','Probable'):
                values[side+status+'Count'] = sum(r['status']==status for r in records if r.get('player')) if submitted else None
            if snapshot:
                sources.append({k:records[0].get(k) for k in ('sourceUrl','publishedAt','observedAt','publicationTimeZone')})
            if not submitted:
                warnings.append(f'{side.title()} injury report unknown or not yet submitted before this tipoff; no healthy/zero-absence assumption.')
        player_name = normalize_name(row.get('playerName') or row.get('name'))
        player_records = [r for r in rows_by_side['team'] if player_name and normalize_name(r['player']) == player_name]
        status = player_records[0]['status'] if len(player_records)==1 else None
        available['playerStatusKnown'] = status in STATUSES
        values['playerStatus'] = status or ('Not listed' if available['teamReportKnown'] else 'Unknown')
        for state in ('Out','Questionable','Doubtful','Probable'):
            values['player'+state] = int(status==state) if status in STATUSES else None
        teammates = [r for r in rows_by_side['team'] if normalize_name(r['player']) != player_name]
        weighted_minutes = weighted_attempts = None
        mapping = {'outPlayers':sum(r['status']=='Out' for r in teammates),'matchedOutPlayers':0,
                   'priorRosterAvailable':False,'unmatchedOutNames':[],'complete':False,
                   'measuredMinutesOutPlayers':0,'measured3paOutPlayers':0,
                   'minutesWeightComplete':False,'attemptWeightComplete':False}
        if context_index is not None and hasattr(context_index,'prior_team_players') and available['teamReportKnown']:
            try:
                prior_players = context_index.prior_team_players(team_id,row['date'],row['season'])
                name_map = defaultdict(list)
                for player in prior_players:
                    name_map[normalize_name(player.get('name') or player.get('playerName'))].append(player)
                if prior_players:
                    mapping['priorRosterAvailable'] = True
                    weighted_minutes = weighted_attempts = 0.
                    for injury in rows_by_side['team']:
                        candidates = name_map.get(normalize_name(injury['player']),[])
                        if len(candidates)==1:
                            prior = candidates[0]
                            injury['playerId'] = str(prior['id'])
                            injury['priorMeanMinutes'] = prior.get('recentMeanMinutes')
                            injury['priorMean3pa'] = prior.get('recentMean3pa')
                            if injury['status']=='Out' and normalize_name(injury['player'])!=player_name:
                                mapping['matchedOutPlayers'] += 1
                                for field,counter in [('recentMeanMinutes','measuredMinutesOutPlayers'),
                                                      ('recentMean3pa','measured3paOutPlayers')]:
                                    value=prior.get(field)
                                    if isinstance(value,(int,float)) and not isinstance(value,bool) and math.isfinite(value) and value>=0:
                                        mapping[counter]+=1
                                        if field=='recentMeanMinutes':weighted_minutes+=value
                                        else:weighted_attempts+=value
                    if mapping['matchedOutPlayers'] < mapping['outPlayers']:
                        mapping['unmatchedOutNames']=[r['player'] for r in rows_by_side['team']
                            if r['status']=='Out' and normalize_name(r['player'])!=player_name and not r.get('playerId')]
                        warnings.append('Prior-role sums cover only injury names mapped to previously observed team appearances; unmatched assignments/players have no measured role contribution.')
                    mapping['complete']=mapping['matchedOutPlayers']==mapping['outPlayers']
                    mapping['minutesWeightComplete']=mapping['measuredMinutesOutPlayers']==mapping['outPlayers']
                    mapping['attemptWeightComplete']=mapping['measured3paOutPlayers']==mapping['outPlayers']
                    if mapping['outPlayers'] and not mapping['measuredMinutesOutPlayers']:weighted_minutes=None
                    if mapping['outPlayers'] and not mapping['measured3paOutPlayers']:weighted_attempts=None
            except (KeyError,ValueError,TypeError,AttributeError):
                warnings.append('Prior team-role mapping unavailable; injury-weighted minutes/attempts remain unknown.')
                weighted_minutes = weighted_attempts = None
        if context_index is not None and hasattr(context_index,'prior_team_players') and available['opponentReportKnown']:
            try:
                opponent_map = defaultdict(list)
                for player in context_index.prior_team_players(opponent_id,row['date'],row['season']):
                    opponent_map[normalize_name(player.get('name') or player.get('playerName'))].append(player)
                for injury in rows_by_side['opponent']:
                    candidates = opponent_map.get(normalize_name(injury['player']),[])
                    if len(candidates)==1:
                        prior=candidates[0]
                        injury.update(playerId=str(prior['id']),priorMeanMinutes=prior.get('recentMeanMinutes'),
                                      priorMean3pa=prior.get('recentMean3pa'))
            except (KeyError,ValueError,TypeError,AttributeError):
                warnings.append('Opponent injury names could not be mapped to prior team appearances.')
        stamps = [snapshot[0] for snapshot in selected.values() if snapshot]
        features = {'injury_player_out':values['playerOut'],
                    'injury_player_questionable':values['playerQuestionable'],
                    'injury_player_doubtful':values['playerDoubtful'],
                    'injury_player_probable':values['playerProbable'],
                    'injury_teammates_out':sum(r['status']=='Out' for r in teammates) if available['teamReportKnown'] else None,
                    'injury_teammates_questionable':sum(r['status']=='Questionable' for r in teammates) if available['teamReportKnown'] else None,
                    'injury_teammate_prior_minutes_out':weighted_minutes,
                    'injury_teammate_prior_3pa_out':weighted_attempts,
                    'injury_opponent_out':values['opponentOutCount'],
                    'injury_opponent_questionable':values['opponentQuestionableCount']}
        return {'pointInTime':bool(stamps),'asOf':max(stamps).isoformat() if stamps else None,
                'knowledgeCutoff':cutoff.isoformat(),
                'playerStatus':values['playerStatus'],'values':values,'features':features,'availability':available,
                'teamInjuries':rows_by_side['team'],'opponentInjuries':rows_by_side['opponent'],
                'roleMapping':mapping,'sources':sources,'warnings':warnings,
                'evidence':'Official printed report timestamp before target tipoff; historical first-server-publication time is not independently archived.'}


def build_injury_index(dataset):
    if isinstance(dataset,(str,Path)):
        dataset=json.loads(Path(dataset).read_text())
    return InjuryIndex(dataset)


class Collector:
    def __init__(self, directory=None, requests_per_second=2):
        self.directory=Path(directory or ROOT/'data/injuries')
        self.directory.mkdir(parents=True,exist_ok=True)
        self.interval=1/min(2,max(.1,float(requests_per_second)))
        self.last_request=0.
        self.manifest_path=self.directory/'manifest.json'
        self.manifest=json.loads(self.manifest_path.read_text()) if self.manifest_path.exists() else {'version':1,'reports':{},'indexChecks':[]}

    def fetch(self,url,limit=10_000_000):
        pause=self.interval-(time.monotonic()-self.last_request)
        if pause>0:time.sleep(pause)
        self.last_request=time.monotonic()
        request=urllib.request.Request(url,headers={'User-Agent':'CourtSide-LocalResearch/0.1','Accept':'application/pdf,text/html'})
        with urllib.request.urlopen(request,timeout=15) as response:
            payload=response.read(limit+1)
            if len(payload)>limit:raise ValueError('Source response exceeded size limit.')
            return payload,dict(response.headers)

    def latest_official_url(self):
        observed=utcnow()
        try:
            payload,_=self.fetch(INDEX_URL)
            urls=list(dict.fromkeys(re.findall(r'https://ak-static\.cms\.nba\.com/referee/injury/[^\s"<>\\]+\.pdf',payload.decode())))
            if not urls:raise ValueError('Official index has no report PDF links.')
            def order(url):
                stem=url.rsplit('/',1)[1].removeprefix('Injury-Report_').removesuffix('.pdf')
                for fmt in ('%Y-%m-%d_%I_%M%p','%Y-%m-%d_%I%p'):
                    try:return datetime.strptime(stem,fmt)
                    except ValueError:pass
                return datetime.min
            url=max(urls,key=order)
            self.manifest['indexChecks'].append({'url':INDEX_URL,'observedAt':observed,'status':'ok','links':len(urls),'selected':url})
            atomic_json(self.manifest_path,self.manifest)
            return url
        except (urllib.error.URLError,OSError,ValueError) as exc:
            self.manifest['indexChecks'].append({'url':INDEX_URL,'observedAt':observed,'status':'unavailable','error':type(exc).__name__})
            atomic_json(self.manifest_path,self.manifest)
            return None

    def ingest(self,url,retry_missing=False):
        parsed=urlsplit(url)
        if parsed.scheme!='https' or parsed.netloc!='ak-static.cms.nba.com' or not re.fullmatch(r'/referee/injury/Injury-Report_\d{4}-\d{2}-\d{2}_\d{2}(?:_\d{2})?[AP]M\.pdf',parsed.path):
            raise ValueError('Only official NBA injury PDF URLs are accepted.')
        prior=self.manifest['reports'].get(url)
        if prior and (prior.get('status')=='parsed' or not retry_missing):
            return prior
        entry={'sourceUrl':url,'observedAt':utcnow(),'status':'fetching'}
        try:
            payload,headers=self.fetch(url)
            entry['observedAt']=utcnow()
            if not payload.startswith(b'%PDF-'):
                raise ValueError('Source did not return PDF bytes.')
            name=parsed.path.rsplit('/',1)[1]
            raw=self.directory/'raw'/name
            raw.parent.mkdir(parents=True,exist_ok=True)
            raw.write_bytes(payload)
            report=parse_report_layout(extract_layout(raw),url,entry['observedAt'])
            report['sha256']=hashlib.sha256(payload).hexdigest()
            report['httpLastModified']=headers.get('Last-Modified')
            normalized=self.directory/'reports'/(name.removesuffix('.pdf')+'.json')
            atomic_json(normalized,report)
            entry.update(status='parsed',publishedAt=report['publishedAt'],records=len(report['records']),
                         normalizedPath=str(normalized.resolve()),rawPath=str(raw.resolve()),sha256=report['sha256'])
        except urllib.error.HTTPError as exc:
            entry.update(status='not_found' if exc.code==404 else 'access_denied' if exc.code in (401,403) else 'http_error',httpStatus=exc.code)
        except (urllib.error.URLError,OSError,ValueError,RuntimeError,subprocess.TimeoutExpired) as exc:
            entry.update(status='unavailable_or_parse_rejected',error=str(exc)[:1200])
        self.manifest['reports'][url]=entry
        atomic_json(self.manifest_path,self.manifest)
        return entry

    def publish(self):
        reports=[]
        for entry in self.manifest['reports'].values():
            if entry.get('status')=='parsed':
                path=Path(entry['normalizedPath'])
                if path.is_file():reports.append(json.loads(path.read_text()))
        reports.sort(key=lambda r:(r['publishedAt'],r['sourceUrl']))
        records=[record for report in reports for record in report['records']]
        failed=[{k:v for k,v in e.items() if k not in ('rawPath','normalizedPath')} for e in self.manifest['reports'].values() if e['status']!='parsed']
        output={'schemaVersion':1,'createdAt':utcnow(),'records':records,
                'reports':[{k:v for k,v in r.items() if k!='records'} for r in reports],
                'missingOrRejectedUrls':failed,'counts':{'reports':len(reports),'records':len(records),
                    'publicationDates':len({instant(r['publishedAt']).astimezone(ET).date().isoformat() for r in reports}),
                    'notYetSubmittedRows':sum(not r['teamReportSubmitted'] for r in records),'missingOrRejectedUrls':len(failed)},
                'limitations':['Printed publication time is interpreted in America/New_York; PDF filenames are never used as publication evidence.',
                    'Historical source bytes were retrieved now; first-server-publication time and later corrections cannot be independently reconstructed.',
                    'Collected reports are selected daily snapshots, not every intraday revision. A missing player is not declared healthy.',
                    'NOT YET SUBMITTED and absent reports produce unknown features. G League/assignment absences remain distinct reasons.',
                    'Historical test outcomes already exposed by earlier model work are not a new untouched test for injury features.']}
        atomic_json(self.directory/'nba_injuries.json',output)
        return output


def planned_urls(dataset,start,end,now=None):
    """Known archive naming patterns are candidates only; PDF headers verify facts."""
    by_day=defaultdict(list)
    for row in dataset.get('rows',[]):
        if str(row.get('teamId')) not in TEAMS or str(row.get('opponentId')) not in TEAMS:
            # ESPN season-level labels can include short All-Star games.
            continue
        if row.get('seasonType') and 'regular' not in str(row['seasonType']).lower():
            continue
        stamp=instant(row.get('date'))
        if stamp:
            local=stamp.astimezone(ET)
            if start<=local.date().isoformat()<=end:by_day[local.date()].append(local)
    plans=[]
    now=instant(now) if now else datetime.now(timezone.utc)
    if now is None:raise ValueError('Planning clock must have a timezone.')
    def add(day,hour,minute,old_suffix,new_suffix):
        intended=datetime.combine(day,datetime.min.time(),ET).replace(hour=hour,minute=minute)
        if intended>now:return
        old=PDF_BASE+f'Injury-Report_{day}_{old_suffix}.pdf'
        new=PDF_BASE+f'Injury-Report_{day}_{new_suffix}.pdf'
        # Official indexed PDFs verify explicit-minute names by Dec 22, 2025.
        # This selects URL candidates, not a publication-time fact or a claim
        # that the format changed at midnight. Printed headers remain decisive.
        plans.append([new,old] if day>=date(2025,12,22) else [old,new])
    for day,starts in sorted(by_day.items()):
        add(day,18,30,'06PM','06_30PM')
        earliest=min(starts)
        if (earliest.hour,earliest.minute)<=(18,30):
            add(day,11,30,'11AM','11_30AM')
        if (earliest.hour,earliest.minute)<=(11,30):
            prior=day-timedelta(days=1)
            add(prior,18,30,'06PM','06_30PM')
    return plans


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--extract-layout',help=argparse.SUPPRESS)
    parser.add_argument('--dataset',default=str(ROOT/'data/history/nba_3pm.json'))
    parser.add_argument('--start',default='2024-11-01')
    parser.add_argument('--end',default='2025-04-13')
    parser.add_argument('--max-reports',type=int,default=400)
    parser.add_argument('--url',action='append',default=[])
    parser.add_argument('--current',action='store_true')
    parser.add_argument('--retry-missing',action='store_true')
    parser.add_argument('--directory',default=str(ROOT/'data/injuries'))
    args=parser.parse_args()
    if args.extract_layout:
        if not importlib.util.find_spec('pdfplumber'):
            raise RuntimeError('The selected PDF extraction interpreter does not have pdfplumber installed.')
        print(json.dumps(extract_layout(args.extract_layout)))
        return
    if not 1<=args.max_reports<=500:parser.error('--max-reports must be1..500')
    if args.start>args.end:parser.error('Start must precede end.')
    date.fromisoformat(args.start);date.fromisoformat(args.end)
    collector=Collector(args.directory)
    plans=[[url] for url in args.url]
    if args.current:
        url=collector.latest_official_url()
        if url:plans.insert(0,[url])
    if not args.url:
        plans.extend(planned_urls(json.loads(Path(args.dataset).read_text()),args.start,args.end))
    attempted=0
    for number,candidates in enumerate(plans,1):
        for url in candidates:
            if attempted>=args.max_reports:break
            prior=collector.manifest['reports'].get(url)
            cached=bool(prior) and (prior.get('status')=='parsed' or not args.retry_missing)
            entry=collector.ingest(url,args.retry_missing)
            attempted+=int(not cached)
            if entry['status']=='parsed' or entry['status']!='not_found':break
        if number%10==0 or number==len(plans):
            print(json.dumps({'plannedSnapshots':len(plans),'processedSnapshots':number,'urlAttempts':attempted,
                'parsedReports':sum(e['status']=='parsed' for e in collector.manifest['reports'].values()),
                'lastStatus':entry['status']}),flush=True)
        if attempted>=args.max_reports:break
    result=collector.publish()
    print(json.dumps({'output':str(collector.directory/'nba_injuries.json'),'counts':result['counts']}),flush=True)


if __name__=='__main__':
    main()
