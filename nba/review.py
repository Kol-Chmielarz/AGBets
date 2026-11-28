"""One bounded NBA review cycle for the scheduled Codex automation.

Collects outcomes, preserves frozen historical reports and the active model,
and records pregame forecasts for prospective comparison.
It never places wagers, purchases data, or tunes on the exposed test period.
"""
import argparse
import fcntl
from datetime import datetime
import json
from pathlib import Path
from zoneinfo import ZoneInfo

from nba.backtest import run as backtest
from nba.history import HistoryCollector, atomic_json
from nba.model_registry import ROOT, active_model, read_json, record_initial_decision
from nba.paper import run_paper
from nba.storage import Store, utcnow
from nba.data_quality import clean_dataset


def review(reuse_history=False, reuse_report=False, skip_paper=False, reuse_context=False):
    lock_path = ROOT / 'data/models/review.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('An NBA review is already running; do not start overlapping collectors.')
        return _review(reuse_history, reuse_report, skip_paper, reuse_context)


def _review(reuse_history=False, reuse_report=False, skip_paper=False, reuse_context=False):
    current = datetime.now(ZoneInfo('America/New_York'))
    season = current.year + (current.month >= 9)
    frozen_path = ROOT / 'data/history/nba_3pm.json'
    dataset_path = ROOT / 'data/history/nba_3pm_current.json'
    cache = Store(ROOT / 'data/history/cache.sqlite3')
    warnings = []
    if not reuse_history:
        HistoryCollector(cache).collect(90, list(range(2025, season + 1)), dataset_path)
    elif not dataset_path.exists():
        dataset_path = frozen_path
    current_clean = ROOT / 'data/history/nba_3pm_current_clean.json'
    atomic_json(current_clean, clean_dataset(read_json(dataset_path)))
    # Identical repeated test exposure is not useful new evidence. Keep the
    # original frozen report; changed models are separately versioned experiments.
    report = read_json(ROOT / 'data/backtests/latest.json')
    if report is None:
        report = backtest(frozen_path)
    context_path = ROOT / 'data/history/team_context.json'
    context = read_json(context_path) or {}
    if not reuse_context and (context.get('status') != 'complete' or context.get('asOf') != current.date().isoformat()):
        from nba.context_history import ContextCollector
        try:
            context = ContextCollector(cache).collect_context(list(range(2025, season + 1)), context_path,
                                                              current.date().isoformat())
        except Exception as exc:
            warnings.append(f'Team context refresh failed: {exc}')
    if not reuse_context:
        from nba.live_injuries import refresh_official
        warnings.extend(refresh_official(ROOT).get('warnings', []))
    active = record_initial_decision(report)
    from nba.bets import refresh_bets
    try:
        tracked_picks = refresh_bets(root=ROOT, store=cache)
        warnings.extend(tracked_picks.get('warnings', []))
    except (OSError, RuntimeError, ValueError) as exc:
        tracked_picks = {'bets': [], 'summary': None, 'warnings': [f'Pick result refresh unavailable: {exc}']}
        warnings.extend(tracked_picks['warnings'])
    paper = None
    game_paper = None
    if not skip_paper:
        paper = run_paper(current_clean, cache=cache, model_id=active['id'])
        atomic_json(ROOT / 'data/models/paper-latest.json', paper)
        if (ROOT / 'data/experiments/game-v1/selected-models.json').exists():
            from nba.game_paper import run_game_paper
            game_paper = run_game_paper(cache=cache, root=ROOT)
            atomic_json(ROOT / 'data/models/game-paper-latest.json', game_paper)
    result = {'reviewedAt': utcnow(), 'activeModel': active,
              'reportRunId': report['runId'], 'holdoutReused': report['holdoutReused'],
              'selection': report['selection'], 'decision': report['decision'],
              'testComparison': report['comparison']['test'], 'paper': paper, 'gamePaper': game_paper,
              'warnings': warnings, 'contextStatus': context.get('status'),
              'contextAsOf': context.get('asOf'), 'historicalReportPreserved': True,
              'trackedPicks': tracked_picks,
              'meaning': 'Historical diagnostics, prospective paper tracking, and a separate one-unit user pick scorecard; actual cash and parlay returns are not tracked.'}
    atomic_json(ROOT / 'data/models/review-latest.json', result)
    journal = ROOT / 'data/models/reviews.jsonl'
    with journal.open('a') as file:
        file.write(json.dumps(result, allow_nan=False) + '\n')
    test = report['metrics']['test']
    chosen = report['selection']['modelId']
    rows = ['# NBA daily model review', '', f"Reviewed {result['reviewedAt']}.", '',
            f"Active model: **{active['name']}**.", active['status'], '',
            f"Validation-selected challenger: `{chosen}`.",
            f"Historical test: {test['baseline']['appearances']:,} player-game appearances.",
            f"Brier score: original {test['baseline']['brier']:.6f}; challenger {test['candidate']['brier']:.6f} (lower is better).",
            f"Repeated exposure to historical test: {report['holdoutReused']}.",
            report['decision']['reason'], '',
            'The original report predates the All-Star/Cup classification correction and is preserved as an audit record. Corrected contextual comparisons are separate.',
            'These are diagnostic thresholds, not actual historical betting offers. There is no ROI claim.', '']
    if paper:
        rows += ['## Prospective paper tracking', '',
                 f"{paper['forecasts']} forecasts recorded; {paper['gradedAppearances']} unique observed appearances graded; {paper['ungraded']} forecast records ungraded.",
                 f"This review saved {paper['newForecasts']} new forecasts and graded {paper['newlyGraded']} forecast records.",
                 'Metrics are separated by model/version. Missing appearances remain ungraded, not zero outcomes.', '']
        rows += ['- ' + message for message in paper.get('warnings', [])]
    if game_paper:
        rows += ['', '## Prospective game-margin and total tracking', '',
                 f"{game_paper['forecasts']} matched baseline/challenger forecast pairs recorded; {game_paper['gradedGames']} unique completed games graded.",
                 'Game model versions are assessed separately. Point estimates are not calibrated cover/winner probabilities; no sportsbook ROI is inferred.', '']
    if tracked_picks.get('summary'):
        picks = tracked_picks['summary']
        counts = picks.get('counts', {})
        unit_profit = picks.get('unitProfit')
        profit_text = f'{unit_profit:+.2f}u' if unit_profit is not None else 'Pending results'
        rows += ['', '## User pick scorecard', '',
                 f"{counts.get('win', 0)} wins, {counts.get('loss', 0)} losses, {counts.get('push', 0)} pushes; "
                 f"{counts.get('pending', 0)} pending and {counts.get('needs_review', 0)} needing review. Unit result: {profit_text}.",
                 'Each selection is scored independently at one unit risked and the user-reported odds. Actual cash results and parlays are excluded.', '']
    rows += ['', '## Next review', '',
             'Refresh outcomes, grade saved forecasts, and inspect errors/data gaps. Preserve the original exposed test period as a reference only.',
             'Any new model must be a separately versioned challenger selected on training/validation data and evaluated on fresh, predeclared future observations before replacing the active model.',
             'Do not repeatedly alter parameters until they fit an already observed test or audit period.', '']
    (ROOT / 'docs/NBA-DAILY-REVIEW.md').write_text('\n'.join(rows))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reuse-history', action='store_true', help='Use the already collected dataset for this review')
    parser.add_argument('--reuse-report', action='store_true', help='Use existing frozen evaluation, without re-exposing its test')
    parser.add_argument('--skip-paper', action='store_true')
    parser.add_argument('--reuse-context', action='store_true', help='Use already refreshed team and official injury snapshots')
    args = parser.parse_args()
    result = review(args.reuse_history, args.reuse_report, args.skip_paper, args.reuse_context)
    print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
