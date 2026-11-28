# NBA game-level experiment plan

Registered before fitting or reading candidate scores on November 27, 2026.

Scope: expected home scoring margin and full-game points total for regular-season games. Historical results include overtime. This is a new experimental research model, not a sportsbook betting recommendation or a live remaining-game model.

Use the same historical archive, with all 30 NBA teams. Exclude Cup finals from targets/statistical averages; retain them for historical workload. Require at least five earlier regular-season games for both teams in the same season. All features exclude the entire target Eastern date. Do not use target players, target starters, target possessions, actual target injuries/availability observed afterward, or target scoring as inputs.

Splits: train before January 1, 2025; validation January–June 2025; previously exposed reference July 2025–June 2026; later exposed audit July 2026 onward. The reference and audit periods are diagnostic replays, not new independent holdouts. These results cannot replace an active model or establish betting ROI.

Baseline: average the home team's prior-ten offense with the away team's prior-ten defense, and vice versa. Fit margin/total intercept corrections on training games only. Compare residual ridge models using (1) prior 5/10 scoring form, (2) historical rest/pace/opponent-rate/rotation context, and (3) archived official pre-tipoff injury counts and prior role weights. Regularization values are fixed at 10, 100, and 1000. Fit preprocessing and regression parameters on training games only. Missing values get explicit indicators and training-only imputation.

Select margin and total models separately using validation MAE, including the simple baseline as an eligible winner. Freeze selections before reference/audit scoring. Report MAE, RMSE, bias, and paired Eastern-date cluster bootstrap intervals for MAE differences (1,000 resamples, seed 20261127). Report injury coverage and exact sample sizes. No parameters may be changed to improve an observed reference/audit score.

Initially publish expected margin/total and error evidence only. Moneyline/cover probabilities require separate distribution calibration and point-in-time offer/settlement validation. Never infer profitable historical spread/total betting from these prediction errors.
