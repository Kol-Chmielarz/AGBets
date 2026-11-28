"""Read frozen experimental NBA artifacts; never train or promote from the app."""
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from nba.data_quality import appearance_exclusion
from nba.models import market_probabilities

ROOT = Path(__file__).resolve().parents[1]
ET = ZoneInfo('America/New_York')


def stamp(path):
    try:
        info = path.stat()
        return info.st_mtime_ns, info.st_size
    except OSError:
        return None


@lru_cache(maxsize=1)
def _inputs(root, context_stamp, injury_stamp):
    from nba.context_experiment import load_indexes
    return load_indexes(Path(root) / 'data/history/team_context.json', Path(root) / 'data/injuries/nba_injuries.json')


def frozen_bundle(root=ROOT):
    path = Path(root) / 'data/experiments/context-v2/selected-model.json'
    if not path.exists():
        return None
    bundle = json.loads(path.read_text())
    hashes = bundle.get('codeHashes')
    if not hashes:
        raise ValueError('Frozen experiment lacks implementation fingerprints.')
    changed = []
    for name, expected in hashes.items():
        if Path(name).name != name:
            raise ValueError('Invalid experimental implementation path.')
        actual = hashlib.sha256((Path(root) / 'nba' / name).read_bytes()).hexdigest()
        if actual != expected:
            changed.append(name)
    if changed:
        bundle['_implementationChanged'] = changed
    return bundle


def research_context(history, target, line=2.5, minutes_override=None, root=ROOT, observed_at=None):
    """Current pregame snapshot only. Historical inspection belongs to the lab."""
    warnings = []
    now = observed_at or datetime.now(timezone.utc)
    start = datetime.fromisoformat(target['date'].replace('Z', '+00:00'))
    day = start.astimezone(ET).date().isoformat()
    if start <= now:
        return {'available': False, 'warnings': ['Game has started; experimental pregame projection withheld.']}
    if day != now.astimezone(ET).date().isoformat():
        return {'available': False, 'warnings': ['Experimental live comparison is limited to today; historical replays are in Model lab.']}
    if appearance_exclusion(target):
        return {'available': False, 'warnings': ['Game is outside verified NBA regular-season statistical scope.']}
    try:
        from nba.context_experiment import make_features, predict_bundle, digest
        bundle = frozen_bundle(root)
        if bundle is None:
            return {'available': False, 'warnings': ['Contextual experiment has not finished; the original remains active.']}
        root = Path(root)
        context, injury = _inputs(str(root), stamp(root / 'data/history/team_context.json'), stamp(root / 'data/injuries/nba_injuries.json'))
        if context is None or context.as_of != day:
            return {'available': False, 'warnings': ['Completed team-context collection does not cover today; experimental projection withheld.']}
        example = make_features(history, {**target, 'knowledgeCutoff': now.isoformat()}, context, injury)
        if example is None:
            return {'available': False, 'warnings': ['At least five eligible prior same-season appearances are required.']}
        warnings += example['injuryWarnings']
        status = example.get('playerStatus')
        if status == 'Out':
            return {'available': False, 'playerStatus': status, 'coverage': example['coverage'],
                    'injurySources': example['injurySources'],
                    'warnings': warnings + ['Player is listed Out in the selected official report; no experimental projection issued.']}
        if not example['coverage']['context']:
            return {'available': False, 'warnings': warnings + ['Team or opponent historical context is missing.']}
        prediction = predict_bundle(bundle, example, minutes_override)
        if bundle.get('_implementationChanged'):
            warnings.append('Implementation files changed since freezing; numerical behavior is pinned by tests/test_golden.py.')
        warnings += ['Experimental comparison only. Previously exposed historical replays do not establish a betting edge.',
                     'Conditional on playing; rotations and defensive assignments are not confirmed.']
        return {'available': True, 'prediction': prediction, 'probabilities': market_probabilities(prediction, line),
                'coverage': example['coverage'], 'playerStatus': status, 'warnings': warnings,
                'contextFeatures': example['contextFeatures'], 'injurySources': example['injurySources'],
                'injuryAsOf': example['injuryAsOf'], 'observedAt': now.isoformat(),
                'experimentRunId': bundle['experimentRunId'], 'experimentVersion': bundle['experimentVersion'],
                'featuresFingerprint': digest(example['features']),
                '_features': example['features'], '_baseline': example['baseline']}
    except (ImportError, OSError, ValueError, KeyError, TypeError) as exc:
        return {'available': False, 'warnings': [f'Experimental projection unavailable: {exc}']}


def record_shadow(ledger, baseline_row, history, target):
    """Save a matched original/challenger pair, without replacing active output."""
    from nba.paper import LINES
    result = research_context(history, target)
    if not result['available']:
        return {'saved': 0, 'warnings': result.get('warnings', [])}
    common = {**baseline_row, 'modelVersion': result['experimentVersion'],
              'experimentRunId': result['experimentRunId'], 'observedAt': result['observedAt'],
              'features': result['_features'], 'featuresFingerprint': result['featuresFingerprint'],
              'coverage': result['coverage'], 'playerStatus': result['playerStatus'],
              'sources': baseline_row.get('sources', []) + result['injurySources'],
              'limitations': 'Frozen experimental pair, conditional on an observed eligible appearance. No sportsbook prices or ROI.',
              'modelConfig': {'experimentVersion': result['experimentVersion'], 'active': False}}
    saved = 0
    for model_id, prediction in (('contextual_reference', result['_baseline']),
                                 ('contextual_shadow', result['prediction'])):
        row = {**common, 'modelId': model_id, 'prediction': prediction,
               'thresholds': [{'line': line, **market_probabilities(prediction, line)} for line in LINES]}
        saved += ledger.record(row)
    return {'saved': saved, 'warnings': []}
