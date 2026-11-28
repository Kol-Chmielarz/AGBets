"""Local model evidence, conservative promotion, and a compact dashboard view."""
from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

from nba.models import ORIGINAL_ID, resolve_config

ROOT = Path(__file__).resolve().parents[1]


def read_json(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def source_hash():
    return hashlib.sha256((ROOT / 'nba/models.py').read_bytes()).hexdigest()


def decision_summary(report):
    gates = report.get('decision', {}).get('gates', {})
    if report.get('decision', {}).get('recommendation') == 'candidate_passes_predeclared_gate':
        return 'The selected challenger passed the recorded historical accuracy and uncertainty requirements. Prospective and market validation remain pending.'
    if gates.get('differentCandidate') is False:
        return 'The original model also won the validation comparison; it remains active.'
    parts = ['The original remains active.']
    improvement = report.get('comparison', {}).get('test', {}).get('relativeBrierImprovement')
    if gates.get('relativeBrierImprovement') is False and improvement is not None:
        parts.append(f'The challenger improved test Brier by {improvement * 100:.2f}%, below the 1% requirement.')
    if gates.get('positivePairedCI') is False:
        parts.append('The uncertainty interval included no improvement.')
    if gates.get('datasetReliable') is False:
        parts.append('Data quality requirements were not met.')
    if gates.get('freshOrIdenticalProtocolEvidence') is False:
        parts.append('The model or evaluation changed after this test period was exposed; new future evidence is required.')
    if gates.get('enoughValidation') is False or gates.get('enoughTest') is False:
        parts.append('There were too few eligible observations for promotion.')
    return ' '.join(parts)


def active_model(root=ROOT):
    saved = read_json(Path(root) / 'data/models/active.json') or {}
    try:
        config = resolve_config(saved.get('config', saved.get('id', ORIGINAL_ID)))
        if config.id != ORIGINAL_ID and saved.get('modelSourceHash') != source_hash():
            raise ValueError('Active implementation has changed since evaluation.')
    except (ValueError, TypeError):
        config = resolve_config(ORIGINAL_ID)
        saved = {'status': 'Original retained: saved model evidence does not match the implementation.'}
    status = saved.get('status', 'Experimental original; no promotion decision recorded.')
    if 'relativeBrierImprovement' in status or 'positivePairedCI' in status:
        status = 'Original retained; the challenger did not demonstrate a reliable improvement.'
    return {'id': config.id, 'name': config.label, 'status': status,
            'evidenceRunId': saved.get('evidenceRunId'), 'config': asdict(config)}


def record_initial_decision(report, root=ROOT):
    """Only an unexposed, passing first test can replace the initial baseline.

    Subsequent automation runs record evidence but cannot mine the reused test
    to deploy another model. A new model requires future independent evidence.
    """
    root = Path(root)
    destination = root / 'data/models/active.json'
    prior = read_json(destination)
    if prior:
        return active_model(root)
    gates = report.get('decision', {}).get('gates', {})
    qualifies = (report.get('holdoutReused') is False and bool(gates) and all(gates.values()) and
                 report.get('decision', {}).get('recommendation') == 'candidate_passes_predeclared_gate')
    model_id = report['selection']['modelId'] if qualifies else ORIGINAL_ID
    config = resolve_config(model_id)
    status = ('Historical improvement gate passed; prospective and sportsbook validation pending.' if qualifies else
              decision_summary(report))
    payload = {'id': model_id, 'config': asdict(config), 'status': status,
               'createdAt': datetime.now(timezone.utc).isoformat(), 'modelSourceHash': source_hash(),
               'evidenceRunId': report['runId'], 'historicalOnly': True, 'bettingEdgeEstablished': False,
               'promotionPolicy': 'First unexposed passing report only. Subsequent model changes require fresh prospective evidence.'}
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation avoids overwriting a concurrent decision.
    try:
        with destination.open('x') as file:
            json.dump(payload, file, indent=2, allow_nan=False)
            file.write('\n')
    except FileExistsError:
        pass
    return active_model(root)


def model_status(root=ROOT):
    root = Path(root)
    active = active_model(root)
    report = read_json(root / 'data/backtests/latest.json')
    if not report:
        return {'available': False, 'activeModel': active, 'summary': {}, 'warnings': [], 'updatedAt': None,
                'contextual': contextual_status(root)}
    selected = report['selection']['modelId']
    validation = report['metrics']['validation']['byModel']
    test = report['metrics']['test']
    def scores(base, candidate):
        return {'baselineBrier': base.get('brier'), 'candidateBrier': candidate.get('brier'),
                'baselineMae': base.get('mae'), 'candidateMae': candidate.get('mae')}
    summary = {**scores(test['baseline'], test['candidate']),
               'validation': scores(validation[ORIGINAL_ID], validation[selected]),
               'test': scores(test['baseline'], test['candidate']),
               'players': report['dataSummary']['players'], 'appearances': report['dataSummary']['appearances'],
               'validationAppearances': report['selection']['validationAppearances'],
               'testAppearances': test['candidate']['appearances'],
               'testDateRange': test['candidate'].get('dateRange'),
               'relativeBrierImprovement': report['comparison']['test'].get('relativeBrierImprovement'),
               'candidateName': resolve_config(selected).label,
               'holdoutReused': report['holdoutReused'], 'cohort': report['cohort'].get('definition'),
               'coverage': f"{report['dataSummary'].get('emptyPlayerSeasons', 0)} player-seasons have empty or unconfirmed coverage; {report['dataSummary'].get('failedPlayerSeasons', 0)} retrieval/validation failures. Missing appearances are not zero outcomes.",
               'decision': decision_summary(report),
               'reportUrl': '/api/model-report'}
    audit = report['metrics'].get('audit', {})
    extra_warnings = []
    quality = read_json(root / 'data/history/classification-audit.json')
    if quality and quality.get('excludedRows'):
        extra_warnings.append(f'The original report predates a competition-identity correction: {quality["excludedRows"]} All-Star/Cup-final or unverified appearances were removed from the new experimental dataset. The archived original scores are preserved, not corrected independent evidence.')
    if audit.get('baseline', {}).get('brier') and audit.get('candidate', {}).get('brier'):
        change = audit['candidate']['brier'] / audit['baseline']['brier'] - 1
        if change > 0:
            extra_warnings.append(f'In the later audit ({audit["candidate"]["appearances"]} appearances), the selected challenger had {change * 100:.2f}% worse Brier score than the original. This audit was not used to choose the candidate.')
    return {'available': True, 'updatedAt': report['createdAt'], 'activeModel': active,
            'summary': summary,
            'warnings': ['Historical outcomes were retrieved retrospectively and may contain later corrections.',
                         'These are fixed-threshold prediction tests, not a replay of historical sportsbook offers or betting profits.'] + extra_warnings,
            'paper': read_json(root / 'data/models/paper-latest.json'), 'contextual': contextual_status(root)}


def contextual_status(root=ROOT):
    root = Path(root)
    report = read_json(root / 'data/experiments/context-v2/latest.json')
    study = read_json(root / 'data/experiments/minutes-quality/latest.json')
    audit = read_json(root / 'data/history/classification-audit.json') or {}
    result = {'available': bool(report), 'classificationAudit': {key: audit.get(key) for key in
              ('inputRows', 'retainedRows', 'excludedRows')},
              'minutesStudy': {'available': bool(study)}}
    game_report = read_json(root / 'data/experiments/game-v1/latest.json')
    result['gameStudy'] = {'available': bool(game_report)}
    if game_report:
        result['gameStudy'].update({key: game_report.get(key) for key in
                                   ('createdAt', 'targets', 'samples', 'decision')})
        result['gameStudy']['paper'] = read_json(root / 'data/models/game-paper-latest.json')
    broad = read_json(root / 'data/experiments/broad-validation/latest.json')
    result['broadStudy'] = {'available': bool(broad)}
    if broad:
        keys = ('appearances', 'players', 'brier', 'minutesMae', 'mae')
        result['broadStudy'].update(sourceCounts=broad['sourceCounts'], warnings=broad['warnings'],
            strata={name:{period:{model:{key:metrics.get(key) for key in keys} for model,metrics in scores.items()}
                          for period,scores in splits.items()} for name,splits in broad['strata'].items()})
    if study:
        result['minutesStudy'].update(selectedId=study['selectedId'], samples=study['samples'],
            validationBaselineMae=study['baselineValidation']['minutesMae'],
            validationCandidateMae=study['selectedValidation']['minutesMae'])
    if report:
        result.update({key: report.get(key) for key in ('updatedAt', 'selectedId', 'selectedGroup', 'samples',
                                                       'coverage', 'baseline', 'groups', 'decision', 'warnings')})
        result['updatedAt'] = report['createdAt']
    return result
