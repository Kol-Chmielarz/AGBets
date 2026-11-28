# NBA contextual-model results

Completed 2026-11-27T22:04:46.494750+00:00. Run `20261127T220427740986Z`.

The active original model remains unchanged. The validation-selected experimental challenger uses a five-appearance half-life for minutes and a negative-binomial count distribution (fixed shape 10). Its attempt rate and stabilized shooting percentage retain the original formulas. Injuries and opponent data are available for research; the more complex groups did not beat this challenger on validation.

## Same-appearance historical comparison

Lower is better. Reference and audit dates were already exposed; these are exploratory replays, not new independent holdouts.

| Model group | Validation Brier | Reference Brier | Audit Brier | Reference minutes MAE |
|---|---:|---:|---:|---:|
| Original | 0.161974 | 0.155209 | 0.155229 | 4.386 |
| minutes | 0.160739 | 0.153896 | 0.155076 | 4.254 |
| minutes_context | 0.160954 | 0.153938 | 0.154642 | 4.238 |
| volume_context | 0.162347 | 0.154430 | 0.154998 | 4.238 |
| injury_context | 0.162080 | 0.154252 | 0.155301 | 4.226 |
| shooting_context | 0.163029 | 0.154688 | 0.156315 | 4.226 |

Training: 2,006 appearances. Validation: 3,276. Exposed reference: 4,324. Exposed audit: 745.

The selected challenger reduced reference Brier by 0.846% and audit Brier by 0.099%. Its audit count MAE was slightly worse (1.2232 versus 1.2213). These results support prospective testing, not a profit or deployment claim.

The separate fixed 13-strategy minutes study selected EWMA half-life 5 on validation minutes MAE: 4.237 to 4.105 minutes, about 3.11% lower error. The more complex minutes fits were not selected.

## Data and integrity

- Source classification removed 63 nonclub/All-Star appearances and 7 Cup-final appearances from 11,673 original rows, leaving 11,603. This independent identity rule runs before both targets and history construction. Original rows and the original v1 report remain preserved.
- Team context includes 2,730 regular-season games plus 2 Cup finals retained for workload/rest only, across all 30 teams and three seasons. All target rows join a regular-season context game.
- Eight team/player shooting-total disagreements are explicitly flagged and excluded from pace/shooting/possession-rate feature averages; dates, roles and raw totals remain available.
- The experiment used 476 official injury PDFs with printed publication timestamps. The live archive is updated separately. Team report coverage was 1,939/2,006 training, 3,243/3,276 validation, 4,270/4,324 reference, and 725/745 audit. NOT YET SUBMITTED remains unknown.
- Absent-player role weights use strictly prior historical appearances, never the target game roster or actual minutes. Forecast snapshots also enforce publication before their actual knowledge cutoff.
- An initial contextual run omitted the separately supplied absence-role weights. Independent review found the wiring omission. Its archive is preserved with CORRECTION.md; the corrected run above uses the full original feature plan.
- Implementation fingerprints include all model, feature, index and live-adapter dependencies. Changed code invalidates a frozen experimental artifact until a new version is evaluated.

## Fresh prospective comparison

The selected model is frozen beside an original-baseline control. First eligible forecasts are immutable, actually received before tipoff, and evaluated on matched player/game/model-version pairs. Known-Out players are withheld. Missing appearances and DNPs are never converted to zeros.

The preregistered assessment requires at least 500 paired observed appearances across at least 20 Eastern game dates, then a paired date-cluster uncertainty check, at least 1% relative Brier improvement, no worse count MAE, and source-quality review. No automatic promotion occurs. The same candidate is not tuned against interim future results. See `data/experiments/context-v2/prospective-plan.json`.

The five probability thresholds are diagnostic half-lines, not historical sportsbook offers. No betting ROI, attainable price, fee-adjusted return or edge is established.

## Next work

Expand play-by-play and actual lineup/rotation evidence, calibrated game-level spreads/totals, other player stats, and timestamped real offer/settlement archives. Confirmed future defensive assignments and a live remaining-game model are still unavailable. Prioritize additions by incremental validation evidence, coverage and cost, keeping the selected prospective version frozen.
