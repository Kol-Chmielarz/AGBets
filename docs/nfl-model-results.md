# NFL experimental model results

Generated 2026-11-27T20:37:49.331127+00:00. Frozen model: `017e20d236a2e4a25ebb667895f26292b0d83d593c87ee35b840c04b14794955`.

2024 warms up player histories. Methods are chosen on 2025 weeks 1–12; interval residuals come from weeks 13–18. The frozen choices are evaluated on 2026. All features use earlier calendar days only.

These metrics are conditional on recorded player-stat rows. The participation audit found eligible positive-snap appearances without a stat row, shown below; their unknown outcomes are excluded, never filled with zero. Receiving/reception live forecasts are withheld because this coverage gap can bias estimates upward.

| Market | Frozen method | 2026 n | Omitted eligible appearances (at least) | Baseline MAE | Selected MAE | MAE change | RMSE | 80% interval coverage |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| completions | ewma_half3 | 320 | 5 | 5.65 | 5.42 | +4.02% | 6.86 | 75.6% |
| passing_yards | ewma_half3 | 320 | 5 | 70.07 | 67.39 | +3.83% | 83.26 | 80.6% |
| rushing_yards | ewma_half5 | 520 | 5 | 27.29 | 26.88 | +1.51% | 34.05 | 80.4% |
| receptions | ewma_half5 | 1473 | 96 | 1.62 | 1.59 | +2.11% | 2.07 | 77.3% |
| receiving_yards | ewma_half5 | 1473 | 96 | 24.26 | 23.49 | +3.17% | 31.07 | 76.6% |

Positive MAE change means lower prediction error than the last-five mean. Negative means worse. These differences do not establish significance or profitable bets.

## Limits

- Experimental statistical forecasts, not calibrated betting probabilities or demonstrated betting edge.
- No actual archived player-prop lines, offered prices, or execution timestamps: no ROI, profit, or closing-line-value claim is possible.
- These are corrected historical stats retrieved now, not an archive of information available before each past kickoff.
- Evaluation is conditional on recorded player-stat rows, not all appearances. Positive-snap games without a stat row are excluded; missing zero-production appearances can bias estimates upward, especially for WR/TE. No missing outcome is imputed as zero.
- Live receiving/reception forecasts are withheld pending reconciliation of missing appearances. The backtest for those markets is exploratory and does not validate complete-appearance forecasting.
- No injury, depth-chart, opponent, weather, coaching, or expected game-script adjustment is fitted. Role changes can invalidate a rolling estimate.
- Prediction errors within a game/player are correlated; small error differences are not evidence of statistical significance.
- The 2026 period is now observed. Re-running its evaluation is monitoring, not a fresh independent holdout; future model promotions require a new reserved period.

## Re-run

Run `python3 run_nfl_backtest.py`. The existing `model.json` is reused, so reruns do not tune methods or intervals on 2026. Each run saves a separate report and prediction CSV in `data/nfl-backtest/runs/`; `report.json` points to the latest. Updated historical source files and their hashes are recorded. For future development, define new candidates using the development partition and reserve a new untouched evaluation period before promotion.

Latest predictions: `/Users/kolchmielarz/Documents/ChatGPT/Bets/data/nfl-backtest/runs/20261127T203749332917Z-017e20d2-predictions.csv`
