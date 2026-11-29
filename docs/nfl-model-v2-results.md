# NFL v2 workload, defense and injury experiments

Generated 2026-11-27T21:01:57.113323+00:00.

Methods are selected on 2025 weeks 1–12. The late-2025 validation uses earlier-week fits. 2026 is an already-observed retrospective reference, not a new untouched test. Every ablation uses the same eligible examples for its market.

Independently verified missing rows added: **2125**. Missing outcomes are not automatically assigned zero.

| Market | Selected on development | 2026 rows | Baseline MAE | Selected MAE | Error improvement | 95% week-bootstrap interval | Injury-report rows |
|---|---|---:|---:|---:|---:|---|---:|
| completions | defense@0.03 | 323 | 5.718 | 5.453 | +4.64% | +2.27% to +6.73% | 236 |
| passing_yards | workload_defense@3.0 | 323 | 70.653 | 66.428 | +5.98% | +2.47% to +9.14% | 236 |
| rushing_yards | workload_defense@3.0 | 518 | 27.367 | 25.866 | +5.48% | +2.48% to +8.11% | 378 |
| receptions | workload@0.03 | 1447 | 1.675 | 1.599 | +4.52% | +2.88% to +6.23% | 1031 |
| receiving_yards | workload@0.03 | 1447 | 24.644 | 23.360 | +5.21% | +3.29% to +6.84% | 1031 |

Positive improvement means lower error against the five-game average, not profitable betting.

## Feature ablations

Each block's regularization is selected on development only. Predictions use rolling past production and a model fitted before the current week. Workload features include prior snaps, snap share, opportunities, efficiency, and team play volume; defense features include prior allowed production/efficiency, rest and home status.

| Market | Block | Chosen strength | Development MAE | Late-2025 MAE | Observed-2026 MAE |
|---|---|---|---:|---:|---:|
| completions | advanced | advanced@0.03 | 5.458 | 5.552 | 5.486 |
| completions | all_context | all_context@3.0 | 5.545 | 5.472 | 5.424 |
| completions | defense | defense@0.03 | 5.436 | 5.471 | 5.453 |
| completions | full | full@3.0 | 5.554 | 5.433 | 5.448 |
| completions | history | history@0.03 | 5.474 | 5.491 | 5.483 |
| completions | injuries | injuries@0.3 | 5.512 | 5.546 | 5.498 |
| completions | workload | workload@3.0 | 5.582 | 5.465 | 5.469 |
| completions | workload_defense | workload_defense@3.0 | 5.548 | 5.426 | 5.449 |
| passing_yards | advanced | advanced@3.0 | 65.727 | 70.116 | 67.450 |
| passing_yards | all_context | all_context@3.0 | 65.124 | 68.972 | 66.275 |
| passing_yards | defense | defense@3.0 | 65.500 | 69.215 | 67.323 |
| passing_yards | full | full@3.0 | 64.914 | 68.628 | 66.411 |
| passing_yards | history | history@0.03 | 65.228 | 68.811 | 66.762 |
| passing_yards | injuries | injuries@0.03 | 65.488 | 69.482 | 66.695 |
| passing_yards | workload | workload@3.0 | 65.052 | 69.223 | 66.713 |
| passing_yards | workload_defense | workload_defense@3.0 | 64.879 | 68.653 | 66.428 |
| rushing_yards | advanced | advanced@0.3 | 26.098 | 24.695 | 26.126 |
| rushing_yards | all_context | all_context@3.0 | 26.171 | 24.319 | 25.863 |
| rushing_yards | defense | defense@3.0 | 26.238 | 24.531 | 26.041 |
| rushing_yards | full | full@3.0 | 26.226 | 24.374 | 25.886 |
| rushing_yards | history | history@3.0 | 26.285 | 24.646 | 26.412 |
| rushing_yards | injuries | injuries@3.0 | 26.364 | 24.580 | 26.443 |
| rushing_yards | workload | workload@0.3 | 26.098 | 24.586 | 26.006 |
| rushing_yards | workload_defense | workload_defense@3.0 | 26.075 | 24.408 | 25.866 |
| receptions | advanced | advanced@3.0 | 1.667 | 1.519 | 1.627 |
| receptions | all_context | all_context@3.0 | 1.652 | 1.512 | 1.617 |
| receptions | defense | defense@3.0 | 1.666 | 1.518 | 1.626 |
| receptions | full | full@0.3 | 1.643 | 1.516 | 1.609 |
| receptions | history | history@0.3 | 1.665 | 1.524 | 1.630 |
| receptions | injuries | injuries@3.0 | 1.665 | 1.520 | 1.630 |
| receptions | workload | workload@0.03 | 1.633 | 1.514 | 1.599 |
| receptions | workload_defense | workload_defense@0.03 | 1.639 | 1.505 | 1.601 |
| receiving_yards | advanced | advanced@3.0 | 23.435 | 22.754 | 23.720 |
| receiving_yards | all_context | all_context@0.3 | 23.143 | 22.658 | 23.335 |
| receiving_yards | defense | defense@3.0 | 23.420 | 22.750 | 23.709 |
| receiving_yards | full | full@0.3 | 23.156 | 22.775 | 23.383 |
| receiving_yards | history | history@0.03 | 23.380 | 22.761 | 23.753 |
| receiving_yards | injuries | injuries@3.0 | 23.348 | 22.716 | 23.754 |
| receiving_yards | workload | workload@0.03 | 23.089 | 22.848 | 23.360 |
| receiving_yards | workload_defense | workload_defense@0.03 | 23.110 | 22.851 | 23.362 |

## Incremental feature checks

Pairs below use the same regularization and identical outcomes. Injury additions are scored only where a strict pregame report exists. Positive changes mean lower error; the week-block interval remains uncertain with only twelve 2026 week clusters.

| Market | Added block vs control | n | Relative MAE improvement | 95% paired week interval |
|---|---|---:|---:|---|
| completions | workload_vs_history | 323 | +0.86% | -1.61% to +2.86% |
| completions | defense_vs_history | 323 | +0.54% | -0.55% to +1.54% |
| completions | injuries_vs_history | 236 | +0.15% | -1.92% to +2.12% |
| completions | workload_defense_vs_workload | 323 | +0.37% | -0.15% to +0.85% |
| completions | full_vs_workload_defense | 236 | +0.15% | -0.62% to +0.86% |
| completions | all_context_vs_full | 323 | +0.43% | +0.08% to +0.78% |
| passing_yards | workload_vs_history | 323 | +1.38% | +0.45% to +2.33% |
| passing_yards | defense_vs_history | 323 | +0.48% | +0.05% to +0.97% |
| passing_yards | injuries_vs_history | 236 | +0.22% | -2.38% to +2.60% |
| passing_yards | workload_defense_vs_workload | 323 | +0.43% | +0.03% to +0.85% |
| passing_yards | full_vs_workload_defense | 236 | +0.09% | -0.78% to +0.80% |
| passing_yards | all_context_vs_full | 323 | +0.20% | -0.39% to +0.76% |
| rushing_yards | workload_vs_history | 518 | +1.79% | +0.05% to +3.74% |
| rushing_yards | defense_vs_history | 518 | +1.41% | +0.62% to +2.27% |
| rushing_yards | injuries_vs_history | 378 | -0.24% | -0.48% to +0.03% |
| rushing_yards | workload_defense_vs_workload | 518 | +1.16% | +0.34% to +2.03% |
| rushing_yards | full_vs_workload_defense | 378 | -0.25% | -0.50% to +0.03% |
| rushing_yards | all_context_vs_full | 518 | +0.09% | -0.25% to +0.44% |
| receptions | workload_vs_history | 1447 | +1.92% | +1.12% to +2.69% |
| receptions | defense_vs_history | 1447 | +0.22% | -0.21% to +0.68% |
| receptions | injuries_vs_history | 1031 | -0.09% | -0.20% to +0.02% |
| receptions | workload_defense_vs_workload | 1447 | -0.15% | -0.50% to +0.16% |
| receptions | full_vs_workload_defense | 1031 | -0.25% | -0.73% to +0.22% |
| receptions | all_context_vs_full | 1447 | +0.01% | -0.13% to +0.16% |
| receiving_yards | workload_vs_history | 1447 | +1.65% | +0.78% to +2.41% |
| receiving_yards | defense_vs_history | 1447 | +0.27% | -0.17% to +0.73% |
| receiving_yards | injuries_vs_history | 1031 | +0.11% | +0.02% to +0.18% |
| receiving_yards | workload_defense_vs_workload | 1447 | -0.01% | -0.31% to +0.27% |
| receiving_yards | full_vs_workload_defense | 1031 | +0.17% | -0.25% to +0.58% |
| receiving_yards | all_context_vs_full | 1447 | +0.20% | -0.02% to +0.45% |

## Workload projections

NFL workload is measured in snaps and opportunities, not playing minutes. Actual current-game workload is an outcome used for evaluation only.

| Market cohort | Opportunity sample | Old volume MAE | Projected volume MAE | Snap sample | Old snap MAE | Projected snap MAE |
|---|---:|---:|---:|---:|---:|---:|
| completions | 323 | 8.502 | 7.925 | 323 | 12.050 | 11.413 |
| passing_yards | 323 | 8.502 | 7.906 | 323 | 12.050 | 11.414 |
| rushing_yards | 518 | 4.677 | 4.431 | 518 | 9.837 | 9.618 |
| receptions | 1447 | 2.245 | 2.146 | 1442 | 10.571 | 10.133 |
| receiving_yards | 1447 | 2.245 | 2.132 | 1442 | 10.571 | 10.115 |

## Boundaries

- Stat forecasts only: no archived executable prop lines, prices, trading costs, or betting ROI test.
- 2026 outcomes were examined in the previous experiment; this comparison is retrospective, not a new untouched test.
- All rolling feature observations precede the target Eastern calendar day. Regression fits precede the target NFL week.
- Injury features use only reports the strict source adapter timestamps before kickoff. Unknown reporting is not healthy.
- Corrected historical stats and archived injury pages do not recreate every piece of knowledge available before kickoff.
- Forecasts condition on a recorded, qualifying appearance. DNP/inactive probability and sportsbook availability are not modeled.
- Only independently confirmed missing outcomes are restored; unresolved appearances remain excluded and can cause selection bias.
- Opponent totals come from recorded player production. No individual receiver-to-defender assignment is inferred.
- Target-game snaps, carries, targets, attempts, weather observations, score, and closing odds are never model inputs.
- Prediction errors cluster by player and game; small aggregate improvements are not proof of significance or betting edge.

## Prospective evaluation

Registered after 2026-11-27T21:01:57.113323+00:00. Only predictions saved before each future kickoff can qualify. No v2 live promotion is automatic.

Re-run with `python3 run_nfl_backtest_v2.py`. Frozen feature/regularization choices are reused. Use a new experiment directory for genuinely new candidates, and do not call repeated tests on observed data independent validation.
