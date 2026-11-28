# Ongoing NBA model review

The user requested historical testing and continued improvement. Reviews run **daily at 8 a.m. America/New_York**, matching the user’s selected schedule (reconciled November 28, 2026). This workflow concerns NBA only; the user explicitly withdrew the stray SPY/trading instruction, and the neighboring NFL and Stock Agent projects are separate.

## Current evidence

The initial source dataset had 11,673 player appearances labeled regular season; subsequent identity checks removed 63 nonclub/All-Star and 7 Cup-final appearances. The corrected experimental dataset contains 11,603 regular-season appearances from 90 players across the 2024–25, 2025–26 and current 2026–27 seasons. Players were selected using only the October 22–28, 2024 opening week, so the cohort does not depend on today's roster or later shooting results. It is a historical shooter cohort, not a representative sample of all NBA players.

The eight configurations were fixed before test scoring. Selection used 3,304 validation appearances; only the original model and selected challenger were assessed on 4,362 later test appearances. The challenger did not clear the improvement/confidence gate, and the original remains active. Full metrics and limitations: [NBA-BACKTEST.md](NBA-BACKTEST.md).

## Bounded review run

From `/Users/kolchmielarz/Documents/ChatGPT/Bets`:

```sh
python3 -m nba.review
```

The run:

1. Refreshes public historical game logs for the frozen cohort. Complete seasons are cached seven days; the current season six hours. Data-source failures and empty seasons are recorded separately.
2. Preserves the original report instead of repeating identical exposed-test computations. Updated raw/clean histories use `nba_3pm_current.json` and `nba_3pm_current_clean.json`; initial source files stay untouched. Contextual experiments and the original report remain separate.
3. Refreshes team context when its completed cutoff is behind today and parses the latest official injury PDF on each review. Preserves the recorded active-model decision. Repeated runs do not automatically promote a challenger using the same exposed test.
4. Grades previously saved forecasts against observed completed appearances. Missing appearances remain ungraded; they are not zeros or losses.
5. Saves new pregame forecasts for today's cohort players with sufficient history. Forecasts must be actually recorded before tipoff; same-day outcomes are excluded, and the first forecast is immutable. Source timestamps, model configuration/version and diagnostic thresholds are retained.
6. Writes `docs/NBA-DAILY-REVIEW.md`, `data/models/review-latest.json`, the append-only review journal, and the Model lab report.

All requests in this run use free public ESPN and official NBA injury data. A local file lock prevents overlapping review runs. It does not request paid odds, purchase data, place wagers, or make claims about betting returns. The initial observed ledger has 54 original forecasts. The contextual pass added 45 matched baseline/challenger pairs (90 forecasts), for 144 records before the November 27 games. Nine officially Out players were withheld from the shadow comparison. Outcomes are pending. The frozen prospective assessment plan is `data/experiments/context-v2/prospective-plan.json`.

## Making a real improvement

Use training/validation data to investigate errors and develop a separately versioned challenger. Lock its configuration, forecast dates, metrics and acceptance criteria before evaluating new observations. Collect prospective predictions for both models on the same future player-game sample. Do not repeatedly alter candidates until they fit the already exposed 2025–26 test or current audit.

Data ingestion/parser fixes can be made with meaningful regression tests. Changes to statistical model logic require new evidence; changing code after exposure invalidates a fresh-test claim even if the model name stays the same. Keep prior forecasts, reports, protocols and model decisions. Reject apparent gains without sufficient sample and uncertainty assessment.

Fixed 0.5–4.5 diagnostic thresholds allow probability testing without purchasing historical markets. They are not actual offers: no betting ROI, attainable odds, market hold, closing-line value, or fee-adjusted advantage can be inferred. Current injuries/news are not substituted into past predictions.

## Files and operation

- `nba/history.py`: historical cohort collection and provenance.
- `nba/models.py`: frozen candidate definitions and shared live/evaluation calculations.
- `nba/backtest.py`: chronological evaluation, uncertainty and exposure registry.
- `nba/model_registry.py`: active-model decision and dashboard summary.
- `nba/paper.py`: immutable pregame forecasts and outcome grading by model/version.
- `nba/review.py`: bounded daily workflow; no automatic training/promotion of the frozen shadow model.

The daily schedule is a Codex chat automation, not a background daemon installed in macOS. It needs the local workspace and execution environment to be available; a sleeping/offline Mac can delay collection. In-app stats continue to refresh only while the local server and browser are in use. Contextual feature development and its separate experimental plan are documented in [NBA-CONTEXT-EXPERIMENT.md](NBA-CONTEXT-EXPERIMENT.md).

Measured contextual results and remaining gaps: [NBA-CONTEXT-RESULTS.md](NBA-CONTEXT-RESULTS.md). Keep the frozen shadow candidate unchanged while collecting future evidence; new features can be researched in separate versioned experiments.

## Game-level research

The separate margin/total experiment is described in [NBA-GAME-RESULTS.md](NBA-GAME-RESULTS.md). Eleven matched game forecasts were frozen before November 27 tipoff. The daily review also grades these against completed context records and records new eligible pairs. Its own model/inference versions and prospective plan remain separate from player threes.

## Official injury freshness

`nba/live_injuries.py` is the shared on-demand/daily refresh entry point. It holds a cross-process injury lock while reading/updating the archive manifest and publishing its atomic snapshot. Current pregame views trigger checks with a five-minute TTL. Transport failures get at most one retry; HTTP denials/rate limits are not retried immediately. Failed checks remain explicit and do not relabel an older report as fresh. Coordinate any manual historical archive expansion with this same lock or use a separate staging directory.

## First completed prospective night

November 28: 39 paired player appearances and 11 paired game outcomes have been graded. Statistical candidates remain frozen and below their minimum assessment samples. The independent audit and stricter ledger boundaries are documented in [NBA-PROSPECTIVE-INTEGRITY.md](NBA-PROSPECTIVE-INTEGRITY.md). Existing forecast payloads and graded outcomes were preserved.

## User pick scorecard

The daily review also calls `nba.bets.refresh_bets` for the separate `data/user-bets.sqlite3` scorecard. Each user selection uses one unit risked and the actual reported price. These records are independent pick results; actual cash amounts and parlays are excluded by request. Missing or ambiguous final results require review. This user-selected sample does not replace the frozen model evaluation. See [NBA-PICK-TRACKER.md](NBA-PICK-TRACKER.md).
