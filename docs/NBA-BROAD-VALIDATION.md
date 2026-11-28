# Broader player validation plan

Registered before computing broader-player prediction scores on November 27,2026.

Use every positive-minute player appearance in the completed historical team-box archive, excluding nonclub games, Cup-final statistical targets and explicitly flagged shooting-total disagreements. Missing stats/DNPs are not zeros. Build same-season histories with whole-target-day exclusion and at least five prior appearances. Do not choose players using future totals, current rosters or target performance.

Evaluate the already frozen original and selected minutes/count models without refitting or reselection. Keep the same chronological splits. Report all appearances and fixed overlapping strata based exclusively on prior 20-game averages: rotation players (at least 20 minutes), three-point rotation players (at least 20 minutes and 3 attempts), and players outside the original 90-player cohort. Include count error, Brier and calibration, coverage and source differences. Low-volume players can make aggregate threshold scores appear easier; report the shooting stratum separately.

These are wider-universe historical diagnostics, not fresh independent test evidence. The original prospective candidate, recorded forecasts and their cohort stay frozen. This run may identify generalization limits and data gaps; it does not promote a model or infer sportsbook profits.

## Completed frozen-model results

The normalized source has 58,605 positive-minute appearances across 747 players. Eight games with source disagreement and two Cup finals were excluded before history construction.13,094 missing/nonappearance rows were not converted to zeros.

| Prior-defined stratum | Reference N | Original Brier | Frozen candidate Brier | Audit relative improvement |
|---|---:|---:|---:|---:|
| all | 23562 | 0.114338 | 0.113620 | 0.745% |
| rotation | 14550 | 0.131851 | 0.131162 | 0.581% |
| threePointRotation | 10918 | 0.154357 | 0.153515 | 0.592% |
| outsideOriginalCohort | 19274 | 0.105235 | 0.104665 | 0.966% |

The prior-defined three-point rotation group improved reference Brier by about 0.545% and audit Brier by 0.592%; count and minutes error also decreased modestly. The wider-universe result does not authorize promotion, change the frozen prospective cohort, or establish profitability. All strata overlap and all reference/audit periods remain historically exposed.
