# NBA game margin and total results

Run `20261127T221026026752Z`, completed 2026-11-27T22:10:26.972706+00:00.

These experiments do not establish a betting advantage. The selected margin model worsened on the later reference replay; the total model showed negligible reference improvement and worse audit error. Both are displayed alongside their simple baseline as explicitly experimental research estimates.

| Target | Split | Baseline MAE | Selected MAE |
|---|---|---:|---:|
| margin | validation | 11.9568 | 11.8608 |
| margin | reference | 11.8002 | 12.0229 |
| margin | audit | 11.3472 | 11.2557 |
| total | validation | 14.5346 | 14.4020 |
| total | reference | 15.2819 | 15.2741 |
| total | audit | 15.5182 | 15.8183 |

Samples: 406 training, 746 validation, 1151 previously exposed reference, 192 audit games. Games need at least five prior regular-season appearances for both teams.

The margin candidate selected context ridge with regularization 100; the total candidate selected context ridge 1000. Injury variants were tested but did not win validation. Selections were frozen before reference/audit scoring. Full candidate grids, paired date-cluster uncertainty and source fingerprints are in `data/experiments/game-v1/latest.json` and its immutable run archive.

Eleven paired baseline/context forecasts were saved before tonight’s games in `data/models/game-paper.sqlite3`. Each record contains both predictions and their actual receipt time, context cutoff, source reports and model/inference version. Results are ungraded. Missing/canceled games are not zero outcomes. The prospective assessment plan requires at least 500 matched games across 20 dates before one planned assessment; there is no automatic promotion.

Expected margin is home minus away; total is full-game combined points including overtime. Point forecasts are not calibrated moneyline, spread-cover or total probabilities. Historical sportsbook lines, execution prices and settlement terms are absent.

Plan: [NBA-GAME-EXPERIMENT.md](NBA-GAME-EXPERIMENT.md).
