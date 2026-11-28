# NBA daily model review

Reviewed 2026-11-28T12:06:55.598675+00:00.

Active model: **Original opportunity Poisson**.
Original retained; the challenger did not demonstrate a reliable improvement.

Validation-selected challenger: `recent_season_blend`.
Historical test: 4,362 player-game appearances.
Brier score: original 0.156084; challenger 0.156037 (lower is better).
Repeated exposure to historical test: False.
Retain original: relativeBrierImprovement, positivePairedCI.

The original report predates the All-Star/Cup classification correction and is preserved as an audit record. Corrected contextual comparisons are separate.
These are diagnostic thresholds, not actual historical betting offers. There is no ROI claim.

## Prospective paper tracking

227 forecasts recorded; 39 unique observed appearances graded; 110 forecast records ungraded.
This review saved 83 new forecasts and graded 117 forecast records.
Metrics are separated by model/version. Missing appearances remain ungraded, not zero outcomes.

- Shadow Dennis Schroder: Opponent injury report unknown or not yet submitted before this tipoff; no healthy/zero-absence assumption.
- Shadow Dennis Schroder: Prior-role sums cover only injury names mapped to previously observed team appearances; unmatched assignments/players have no measured role contribution.
- Shadow Dennis Schroder: Player is listed Out in the selected official report; no experimental projection issued.
- Shadow Norman Powell: Opponent injury report unknown or not yet submitted before this tipoff; no healthy/zero-absence assumption.
- Shadow Norman Powell: Player is listed Out in the selected official report; no experimental projection issued.

## Prospective game-margin and total tracking

16 matched baseline/challenger forecast pairs recorded; 11 unique completed games graded.
Game model versions are assessed separately. Point estimates are not calibrated cover/winner probabilities; no sportsbook ROI is inferred.


## Next review

Refresh outcomes, grade saved forecasts, and inspect errors/data gaps. Preserve the original exposed test period as a reference only.
Any new model must be a separately versioned challenger selected on training/validation data and evaluated on fresh, predeclared future observations before replacing the active model.
Do not repeatedly alter parameters until they fit an already observed test or audit period.
