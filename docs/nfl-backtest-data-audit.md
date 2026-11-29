# NFL backtest data audit

Checked November 27, 2026 using the local nflverse snapshots in `data/nfl-history`. No odds archive was downloaded or purchased.

## Download and schema check

2024 and 2025 player stats, schedules, rosters and snap counts downloaded successfully using the same source schema as 2026. Every file has a JSON sidecar containing its source URL, retrieval time, Last-Modified value, byte size and SHA256 hash. The older seasons' stats were retrieved on November 27, 2026 and last modified upstream on November 25, 2026: these are corrected historical records, not preserved pregame records.

| Season | Completed regular-season games | Games represented in player stats | Games represented in snap counts | Missing completed games | Duplicate player/game rows |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2024 | 272 | 272 | 272 | 0 | 0 |
| 2025 | 272 | 272 | 272 | 0 | 0 |
| 2026, through November 26 | 167 | 167 | 167 | 0 | 0 |

The source has rows without a player ID: 22 in each complete historical season and 12 in the 2026 snapshot. They include team-level events and must not become fictitious players. Required fields are present: GSIS player ID, game ID, position, team, opponent, completions, attempts, passing yards, carries, rushing yards, targets, receptions and receiving yards.

These checks establish game coverage and schema compatibility. They do not prove that every potential betting-market participant has a row, or that every stat is error-free.

## Player-appearance coverage gap

A second local check joined positive offensive snap appearances to player stats using unambiguous roster PFR → GSIS IDs. Some appearances have no player-stat row at all:

| Season | QB missing / mapped appearances | RB missing / mapped appearances | WR missing / mapped appearances | TE missing / mapped appearances |
| --- | ---: | ---: | ---: | ---: |
| 2024 | 17 / 676 | 50 / 1,380 | 253 / 2,460 | 377 / 1,532 |
| 2025 | 10 / 686 | 36 / 1,419 | 263 / 2,626 | 374 / 1,642 |
| 2026 snapshot | 9 / 399 | 25 / 836 | 133 / 1,595 | 263 / 1,092 |

These counts include all mapped offensive appearances in each position, before any model's prior-workload eligibility rule. They must not be presented as the model's final excluded-observation count. Fullback rows and unmapped identities are outside this table.

This means a backtest based solely on player-stat rows evaluates a **recorded-stat-row cohort**, not every actual appearance. Missing low-production or zero-opportunity games can bias rolling averages and test metrics, particularly for receivers and tight ends. The safe initial interpretation is exploratory conditional performance, not accuracy for all offered props. A complete evaluation needs a participation universe and verification of whether missing target stats are zero, unavailable, or differently recorded; do not silently turn every missing row into zero.

The implemented participation audit applies the model's identical prior-five workload and prior-position rules, plus its 550-day history window, before each date's results are appended. It found these omitted appearances that would otherwise meet those prior eligibility rules:

| Evaluation season | Completions | Passing yards | Rushing yards | Receptions | Receiving yards |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2025 | 4 | 4 | 2 | 157 | 157 |
| 2026 snapshot | 5 | 5 | 5 | 96 | 96 |

These are counts among identifiable positive-snap appearances, not a complete all-player census. Unmapped identities remain excluded and are counted separately in `data/nfl-backtest/participation-audit.json`. The audit does not infer the missing outcomes. It also cannot repair the fact that earlier statless appearances may be absent from the eligibility histories themselves.

## Implementation review

The initial model implementation batches predictions before appending each date's results, uses prior-game position and workload for eligibility, chooses methods on 2025 weeks 1–12, and estimates residual intervals on weeks 13–18. The selected configuration is frozen before scoring 2026 and reused on reruns. No direct target-game outcome or workload feature leak was found in that design. The recorded-stat-row selection issue above remains a material limitation, and source stat corrections are not point-in-time archived. Interval coverage is measured empirically and is not guaranteed. No historical offered odds or betting ROI calculation is present.

## Valid experimental split

Use 2024 as the initial history, select model settings on 2025, and report 2026 separately after locking those settings. Evaluate predictions in date order. If only game dates are used, predict every game on a date before appending any results from that date. All opponent adjustments and player workload eligibility must come from earlier dates.

Do not exclude a test observation because the player had few attempts, few snaps or zero yards in the game being predicted. Workload thresholds may use prior games only. Explain that source rows represent recorded appearances and are not a catalog of the sportsbook props that actually existed.

## Meaning of the results

Prediction MAE, RMSE and bias can compare experimental models with a rolling-history baseline. They cannot establish betting ROI or an edge without point-in-time offered lines, both-side prices, settlement rules and actual availability. Archived injury reports, lineup changes and forecasts are also absent from these CSVs.

Repeatedly using the 2026 result to choose changes turns it into development data. Preserve future untouched dates or explicit rolling evaluation blocks for subsequent improvement, log each model/configuration version, and compare it on the same eligible observations. A new candidate should earn promotion on fresh held-out data instead of being called an improvement merely because it was retrained.
