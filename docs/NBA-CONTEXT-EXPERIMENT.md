# NBA contextual model experiment

Current user scope: **NBA only**. The SPY/trading text in the goal was explicitly withdrawn by the user on November 27, 2026. Continue improving injuries, opponent matchups, minutes and other relevant NBA inputs. The existing review automation has been changed from daily to hourly.

## Evaluation plan fixed before fitting the contextual challengers

Use the existing historical shooter cohort. Features must contain only information available before the target game: previous completed games, historical team identities, and injury reports whose actual printed publication timestamp precedes tipoff. Keep unknown/missing inputs distinct from zeros. Compare changes to minutes accuracy and made-threes accuracy on the same player-game sample.

The original 2025–26 test and current-season audit have already been exposed. Replays on them are exploratory comparisons, **not new independent holdouts**. Do not replace the active model based on these replays. Freeze a challenger and save prospective forecasts before future games for independent assessment.

Feature-group comparisons:

1. Original opportunity baseline.
2. Learned minutes from prior minutes, variability, trends and known prior role.
3. Minutes plus historical team rest, pace, competitive minutes and opponent context.
4. Learned attempt rate with opponent volume allowed and pace.
5. Official injury status and historically weighted teammate/opponent absences, where genuinely available before tipoff.
6. Regularized contextual shooting probability, assessed separately from opportunity.

Candidate regularization strengths are 10, 100 and 1000. Count distributions are Poisson or negative binomial with fixed shape 10. Choose within groups and choose the final shadow challenger using validation data only. Record all configurations and failure/coverage diagnostics. No retry-until-test-wins tuning.

Fit imputation, standardization, minutes regressions and count/rate models on the training period only (before January 1, 2025). Validation is January–June 2025. Historical reference replay is July 2025–June 2026; the later audit is July 2026 onward. At least five prior eligible same-season appearances are required. A player marked out is not silently assigned a zero outcome; forecasts remain conditional on eligible participation, and current known-out players should be withheld.

Report Brier/log loss and count MAE/RMSE plus minutes MAE, source coverage, missingness, and ablation differences. Group uncertainty by game date; five diagnostic thresholds are correlated observations within one appearance. These thresholds are not actual bookmaker offers, and none of this establishes betting ROI.

## Work in progress

- Official historical injury-report parsing and timestamp indexing.
- Historical team/boxscore collection and prior-only opponent/rotation features.
- Serializable learned minutes projections.
- Regularized count/rate estimation with train-only preprocessing.
- Contextual ablation runner and frozen prospective comparison.

This file records the experimental plan. Implementation and measured results will be added as they are completed.

### Minutes component frozen before full contextual fitting

The separate fixed 13-strategy minutes study selected EWMA with a half-life of five appearances on **validation minutes MAE only** (run `20261127T205744332724Z`). This becomes the common minutes anchor. The minutes-only group uses this anchor unchanged; subsequent groups fit a ridge correction to actual training minutes minus the anchor, using only their historical context and injury features. The same three previously declared regularization values apply. Validation Brier selects contextual variants; exposed reference/audit scores cannot select them.

Competition-identity cleaning removed 70 All-Star/Cup-final or unverified appearances from 11,673 source rows before feature construction. Raw source rows and the original v1 report remain preserved. Cup-final workload remains available to team rest and historical rotation features while its team shooting totals are excluded from regular-season opponent statistics.
