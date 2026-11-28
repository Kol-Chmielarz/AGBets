"""NBA competition identity guards, independent of predictive outcomes."""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

NBA_TEAM_IDS = frozenset(str(i) for i in range(1, 31))
# Verified from ESPN schedule notes saying 'NBA Cup Championship'. These games
# contribute real workload but are excluded from regular-season statistical totals.
CUP_FINALS = {
    '401734908': {'date': '2024-12-17', 'season': 2025},
    '401809839': {'date': '2025-12-16', 'season': 2026},
}


def appearance_exclusion(row):
    team, opponent = str(row.get('teamId', '')), str(row.get('opponentId', ''))
    if team not in NBA_TEAM_IDS or opponent not in NBA_TEAM_IDS or team == opponent:
        return 'Non-NBA-club or unverified team identity (including All-Star teams).'
    if str(row.get('gameId') or row.get('id')) in CUP_FINALS:
        return 'NBA Cup championship does not count toward regular-season statistical totals.'
    return None


def clean_dataset(dataset):
    clean, exclusions = [], []
    for row in dataset.get('rows', []):
        reason = appearance_exclusion(row)
        if reason:
            exclusions.append({'playerId': row.get('playerId'), 'playerName': row.get('playerName'),
                               'gameId': row.get('gameId', row.get('id')), 'date': row.get('date'),
                               'teamId': row.get('teamId'), 'opponentId': row.get('opponentId'), 'reason': reason})
        else:
            clean.append(row)
    fingerprint = hashlib.sha256(json.dumps(dataset.get('rows', []), sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    result = {**dataset, 'rows': clean,
              'cleanedAt': datetime.now(timezone.utc).isoformat(),
              'classificationAudit': {'sourceRowsFingerprint': fingerprint, 'inputRows': len(dataset.get('rows', [])),
                                      'retainedRows': len(clean), 'excludedRows': len(exclusions),
                                      'exclusions': exclusions, 'cupFinalIds': CUP_FINALS,
                                      'policy': 'Source competition identity only; no selection based on model errors or game performance.'}}
    result['warnings'] = list(dataset.get('warnings', [])) + [
        f'{len(exclusions)} non-regular or unverified player-game rows excluded by team/event identity before feature construction.',
        'The original v1 report predates this classification correction and remains archived; it is not silently rewritten.']
    result['counts'] = {**dataset.get('counts', {}), 'rows': len(clean),
                        'rowsBySeason': {str(year): sum(r.get('season') == year for r in clean)
                                         for year in sorted({r.get('season') for r in clean})}}
    return result


def main():
    root = Path(__file__).resolve().parents[1]
    source = root / 'data/history/nba_3pm.json'
    data = clean_dataset(json.loads(source.read_text()))
    output = root / 'data/history/nba_3pm_clean.json'
    output.write_text(json.dumps(data, separators=(',', ':'), allow_nan=False) + '\n')
    audit = root / 'data/history/classification-audit.json'
    audit.write_text(json.dumps(data['classificationAudit'], indent=2) + '\n')
    print(json.dumps({k: v for k, v in data['classificationAudit'].items() if k != 'exclusions'}, indent=2))


if __name__ == '__main__':
    main()
