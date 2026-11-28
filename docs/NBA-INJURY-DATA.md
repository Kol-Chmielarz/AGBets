# Timestamped NBA injury reports

Verified and collected November 27, 2026. The project now ingests original NBA injury-report PDFs and joins a report to a historical game only when its **printed publication timestamp precedes that game's exact tipoff**. This is source data for research and role scenarios; it is not evidence that an injury model improves betting returns.

## Sources and access

The [NBA injury-report page](https://www.nba.com/players/injury-report) supplies current PDF links. Its public static archive also returned original historical reports, including [November 1, 2024 morning](https://ak-static.cms.nba.com/referee/injury/Injury-Report_2024-11-01_11AM.pdf) and [November 1, 2024 evening](https://ak-static.cms.nba.com/referee/injury/Injury-Report_2024-11-01_06PM.pdf). The initial current snapshot was [November 27, 2026 at 3:45 PM ET](https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-11-27_03_45PM.pdf).

Old filenames can differ from the printed time: those two November 2024 files print **11:30 AM and 6:30 PM**, despite `_11AM` and `_06PM` filenames. The collector extracts the printed timestamp, interprets it in `America/New_York`, and saves UTC alongside the timezone. Daylight-saving transitions are handled by `zoneinfo`. A filename is only a candidate URL, never publication evidence.

Later reports use explicit minutes, for example [January 10, 2026 at 6:30 PM](https://ak-static.cms.nba.com/referee/injury/Injury-Report_2026-01-10_06_30PM.pdf). Indexed official sources showed this naming convention by December 22, 2025; the planner uses that observation to choose candidate order. Transition-period filenames can still disagree with their printed clocks, so no feature timestamp is derived from this naming heuristic.

The older `official.nba.com` season landing page redirected to the current page during research; it is not used as a historical index. Current links are discovered from the official page. Historical candidates use observed archive filename conventions and become facts only after an accessible PDF is downloaded and its header and table are parsed. A denied request remains recorded as denied. No authentication, paid account, proxy, or access-control bypass is used.

## Archive collection and coverage

The bounded collection through November 27, 2026 contains:

| Item | Count |
| --- | ---: |
| Parsed report PDFs | 476 |
| Reports for the 2024–25 season | 207 |
| Reports for the 2025–26 season | 220 |
| Reports for the current 2026–27 season | 49 |
| Normalized player/status or submission-marker rows | 59,322 |
| Explicit `NOT YET SUBMITTED` rows | 3,944 |
| Recorded HTTP 403 responses | 2 |
| Rejected PDF layouts or parser failures | 0 |

Publication dates cover 357 days from October 29, 2024 through November 27, 2026. Reports can also describe the following day's games. The historical plan prioritizes each relevant game's 6:30 PM report, adds 11:30 AM reports for afternoon/early evening starts, and can add the preceding evening for very early starts. It uses actual clean-dataset game dates and skips future publication candidates. These are selected daily observations, **not every intraday revision**.

Joining to the clean regular-season cohort, with All-Star and NBA Cup final appearances excluded, gives:

| Split | Observed appearances | Team report known | Eligible with 5 prior appearances | Eligible team report known | Eligible both reports known |
| --- | ---: | ---: | ---: | ---: | ---: |
| Train: Oct 29–Dec 31, 2024 | 2,138 | 2,069 | 2,006 | 1,939 | 1,912 |
| Validation: Jan–Jun 2025 | 3,276 | 3,243 | 3,276 | 3,243 | 3,220 |
| Exposed reference: Jul 2025–Jun 2026 | 4,739 | 4,671 | 4,324 | 4,270 | 4,237 |
| Current-season audit: Jul–Nov 27, 2026 | 1,132 | 1,088 | 745 | 725 | 707 |

The eligible team-report coverage rates are 96.7%, 99.0%, 98.8%, and 97.3% respectively. Eligibility here requires five played appearances on strictly earlier Eastern dates in the same season, matching the model's minimum history; it does not require a successful injury join. `data/injuries/coverage.json` records raw and eligible denominators, opponent coverage, status counts, source fingerprints, and this exact scope. **Not listed is not converted to a medical conclusion or an explicit Available status.** These counts describe players who appeared; they do not measure the chance an Out player will play.

One denied report was November 13, 2024 at the old evening URL. The other was February 16, 2025, when the original ESPN season grouping included All-Star appearances with non-NBA club team IDs. That discovered source-label issue led to a separate cleaned dataset; other ingestion/evaluation components also removed NBA Cup finals, which use real club IDs but do not count toward the regular season. Injury planning excludes non-club team IDs, and the extended collection uses `nba_3pm_clean.json`. The frozen earlier dataset was not silently rewritten, and the failed URL remains in the manifest as an audit trail. No new missing/denied reports were encountered in the 271-request extension.

## Stored evidence

- `data/injuries/raw/`: exact downloaded PDF bytes.
- `data/injuries/reports/`: normalized report JSON, SHA-256, printed header, retrieval time, and HTTP Last-Modified when supplied.
- `data/injuries/manifest.json`: successful, missing, denied, or rejected URL results; current-index discovery attempts.
- `data/injuries/nba_injuries.json`: combined normalized rows and report metadata.
- `data/injuries/coverage.json`: split-specific availability and dataset fingerprints.
- `data/injuries/verification.json`: offline reconciliation of source checksums, visible status rows, and saved normalized records.

Each row includes `publishedAt`, `publicationTimeZone`, `gameDate`, `matchup`, `scheduledTimeText`, `team`, `teamId`, `player`, `sourcePlayerName`, `status`, `reason`, `teamReportSubmitted`, `sourceUrl`, `observedAt`, and source page number. The source PDF does not supply ESPN game or player IDs. Game joins require the exact date, both NBA clubs, and home/away matchup. Player IDs are attached only after an unambiguous name match against historical prior-team records.

`observedAt` records retrieval now, while `publishedAt` is the timestamp printed in the report. Historical source bytes were collected retrospectively. **The original first-server-publication time and any later PDF corrections cannot be independently reconstructed.** The backtest must retain this source-quality limitation instead of calling it a fully archived, contemporaneously captured feed.

## Python interface

```python
from nba.injury_history import build_injury_index

injuries = build_injury_index("data/injuries/nba_injuries.json")
snapshot = injuries.features_for(
    {
        "date": "2024-11-01T23:00:00Z",  # exact scheduled tipoff
        "knowledgeCutoff": "2024-11-01T22:00:00Z",  # optional forecast timestamp
        "teamId": "30", "opponentId": "2", "home": True,
        "playerName": "Brandon Miller", "season": 2025,
    },
    context_index=historical_context,  # optional nba.context_history index
)
```

The result includes:

- `pointInTime`, `asOf`, `sources`, and `warnings` describing the accepted publication evidence.
- `playerStatus`, categorical `values`, numeric `features`, and explicit `availability` flags.
- Team and opponent Out/Questionable/Doubtful/Probable counts. Unknown reports produce `None`, not zero.
- `teamInjuries` and `opponentInjuries` with exact source reasons; matched historical IDs and prior-role means when available.
- `roleMapping` with matched/measured counts, unmatched names, and completeness flags.

The numeric feature envelope is compatible with `nba.minutes_features`: player status indicators, teammate Out/Questionable counts, and teammate-out prior minutes. It additionally supplies prior 3PA, doubtful status, and opponent counts. The target player's own row is excluded from teammate totals. Reports at or after tipoff are excluded; optional `knowledgeCutoff` further restricts reports to those published before the forecast timestamp while keeping the original game's date. Date-only targets use Eastern midnight as a conservative cutoff. An absent report or `NOT YET SUBMITTED` stays unknown even if an earlier revision listed injuries. Conflicting player rows at one printed timestamp invalidate that team's snapshot.

Historical name matching removes punctuation/accents and reverses the PDF's `Last, First` form; it does not invent nickname mappings. Prior-role means come exclusively from `ContextIndex.prior_team_players`, which uses earlier completed boxes, not the target game's lineup, minutes, DNP status, or a present-day roster.

Role-weighted sums describe only **measured prior roles for matched injured teammates**. They can be partial, particularly for G League assignments, newly traded players, or long-term absences. `roleMapping.minutesWeightComplete` / `attemptWeightComplete` indicate whether every listed Out teammate had the corresponding prior measurement. If Out players exist but none has a valid measured role, the sum is `None`. A prior DNP without played history is never assigned zero expected minutes. Partial sums are not estimates of all missing production.

## Collection and verification

```sh
# Initial bounded historical collection, resumable without repeating successes.
python3 -m nba.injury_history --dataset data/history/nba_3pm_clean.json --start 2024-11-01 --end 2025-04-13 --max-reports 400

# Extended reference/current-season archive; existing evidence is retained.
python3 -m nba.injury_history --dataset data/history/nba_3pm_clean.json --start 2024-10-29 --end 2026-11-27 --current --max-reports 400

# Discover and ingest the latest public official report first; one new PDF maximum.
python3 -m nba.injury_history --current --max-reports 1

# An explicit verified report URL can be ingested independently.
python3 -m nba.injury_history --url https://ak-static.cms.nba.com/referee/injury/Injury-Report_2024-11-01_06PM.pdf

python3 -m unittest tests.test_nba_injury_history
```

Requests are capped at two per second with a 15-second timeout and bounded response size. Cached successes and recorded failures are reused; `--retry-missing` explicitly retries unsuccessful URLs. Each new request persists a checkpoint. The request budget counts new requests rather than cached results so larger date ranges can resume. Parser ambiguity rejects the entire PDF rather than guessing column alignment or counting incomplete data as healthy.

Only PDF ingestion needs `pdfplumber`. This workspace uses the existing Codex bundled Python runtime; elsewhere install that parser in an isolated environment and set `NBA_PDF_PYTHON` to its interpreter. Reading normalized snapshots and computing features use Python's standard library. No dependency was added to the web server.

Twenty deterministic tests cover strict pre-tipoff and forecast-time joins, date-only conservatism, DST, misleading filenames, later revisions, unknown/submission states, ambiguous rows, exact matchup identity, page-spanning reasons, prior-role mapping, missing-role handling, future-publication planning, and cached access-denial behavior. Actual historical/current PDFs were also parsed, and real context records were used to verify prior-role joins.

## Evaluation boundaries

Injury features may be fitted and selected on the existing training/validation dates. Previously exposed 2025–26 outcomes are a reference audit, not a fresh untouched holdout. Future forecasts must freeze the injury source timestamp, observed retrieval time, raw-source hash, model version, and feature values before tipoff to create stronger prospective evidence. Listed Out players should be withheld from current player-appearance projections rather than assigned a zero-count played-game forecast. No automatic wagering, medical inference, or model promotion is part of this collector.
