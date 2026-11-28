# NBA Model v3 Experiment — Multi-Season Decayed Priors

Run `20261128T183821413143Z` on `data/history/nba_players_broad.json`.  
**Research only.** These splits use previously exposed historical dates and diagnostic half-lines (`0.5–4.5`), not historical sportsbook offers. Active predictions and the UI are unchanged.

## Motivation and Specification

The active baseline (`opportunity_m5_a20`) resets history every season and shrinks every player's 3P% toward a fixed `0.36` over `100` attempts, while using an unweighted 5-game minutes average and a Poisson count distribution. Model v3 tests three targeted changes without changing the UI or active model:

1. **Minutes:** EWMA over prior current-season appearances (half-life 5 appearances, latest weight 1.0).
2. **Attempt rate prior (`M0`):** Blend last-20 current-season attempts/minutes with a player's prior-season rate (season `s-1` weighted `1.0`, `s-2` weighted `0.5`), falling back to current-season rate when no prior season exists:
   $$\text{rate} = \frac{A_{\text{cur}} + M_0 \cdot \text{rate}_{\text{prior}}}{\text{Min}_{\text{cur}} + M_0}$$
3. **Shooting percentage prior (`P0`):** Shrink current-season `3PM / 3PA` toward the player's own prior-season posterior center `(prior_3PM + 36) / (prior_3PA + 100)` (or `0.36` if no prior season) with strength `P0`.
4. **Count distribution:** Grid search over `M0 in {0, 150, 400}`, `P0 in {100, 250, 500}`, and `dist in {5, 10, 20, poisson}` (36 configurations).

Eligibility matches the baseline: ≥ 5 prior same-season appearances strictly before the target Eastern calendar day, with all models scored on identical player-game rows.

## Splits (Previously Exposed Dates)

Season 2025 has no prior-season data in this dataset, so selection and evaluation use season 2026:

- **Selection:** season 2026, `day < 2026-02-01` (13,196 appearances; 11,593 with prior-season coverage)
- **Evaluation:** season 2026, `2026-02-01 <= day < 2026-07-01` (10,366 appearances; 8,859 with prior-season coverage)
- **Audit:** season 2027 (3,763 appearances; 3,433 with prior-season coverage)
- **Audit (first 15 prior appearances):** season 2027 restricted to `< 15` prior season appearances (3,279 appearances; 2,987 with prior-season coverage)

## Selected Configuration

Lowest mean Brier on `selection`: **`v3_m150_p100_nb10`** (`M0 = 150`, `P0 = 100`, negative binomial `shape = 10`).

## Paired Comparison Results

| Split | N (prior) | Model | Brier ↓ | Log loss ↓ | Count MAE ↓ | v3 vs Original Brier Δ (95% CI) |
| --- | ---: | --- | ---: | ---: | ---: | --- |
| Selection | 13,196 (11,593) | Original (`m5_a20`) | 0.113694 | 0.357195 | 0.9002 | — |
| Selection | 13,196 (11,593) | `opportunity_nb10` | 0.113313 | 0.355180 | 0.9002 | — |
| Selection | 13,196 (11,593) | **Model v3** | **0.112353** | **0.349710** | **0.8937** | **+0.001341** `[+0.001002, +0.001689]` |
| Evaluation | 10,366 (8,859) | Original (`m5_a20`) | 0.115158 | 0.364894 | 0.9029 | — |
| Evaluation | 10,366 (8,859) | `opportunity_nb10` | 0.114808 | 0.362532 | 0.9029 | — |
| Evaluation | 10,366 (8,859) | **Model v3** | **0.114409** | **0.358913** | **0.9005** | **+0.000749** `[+0.000286, +0.001188]` |
| Audit (2027) | 3,763 (3,433) | Original (`m5_a20`) | 0.121037 | 0.391189 | 0.9442 | — |
| Audit (2027) | 3,763 (3,433) | `opportunity_nb10` | 0.120583 | 0.388583 | 0.9442 | — |
| Audit (2027) | 3,763 (3,433) | **Model v3** | **0.119401** | **0.373795** | **0.9377** | **+0.001636** `[+0.000953, +0.002271]` |
| Audit first-15 | 3,279 (2,987) | Original (`m5_a20`) | 0.118777 | 0.385991 | 0.9244 | — |
| Audit first-15 | 3,279 (2,987) | `opportunity_nb10` | 0.118412 | 0.383538 | 0.9244 | — |
| Audit first-15 | 3,279 (2,987) | **Model v3** | **0.117197** | **0.368635** | **0.9187** | **+0.001579** `[+0.000891, +0.002244]` |

Against `opportunity_nb10`, Model v3 also improved Brier by `+0.000398` (`95% CI [-0.000012, +0.000809]`) on Evaluation and `+0.001181` (`95% CI [+0.000569, +0.001734]`) on Audit.

## Calibration and Per-Line Rates (Model v3)

### Evaluation Split (10,366 appearances)

| Half-line | Predicted Over | Observed Over | Brier |
| ---: | ---: | ---: | ---: |
| 0.5 | 0.5873 | 0.5808 | 0.17050 |
| 1.5 | 0.3246 | 0.3400 | 0.17439 |
| 2.5 | 0.1663 | 0.1800 | 0.12181 |
| 3.5 | 0.0809 | 0.0893 | 0.07073 |
| 4.5 | 0.0380 | 0.0388 | 0.03461 |

| Probability bin | Threshold obs | Predicted | Observed |
| --- | ---: | ---: | ---: |
| 0.0–0.1 | 24,662 | 0.0238 | 0.0342 |
| 0.1–0.2 | 6,043 | 0.1459 | 0.1620 |
| 0.2–0.3 | 4,483 | 0.2474 | 0.2585 |
| 0.3–0.4 | 3,290 | 0.3482 | 0.3465 |
| 0.4–0.5 | 2,938 | 0.4503 | 0.4367 |
| 0.5–0.6 | 2,639 | 0.5481 | 0.5415 |
| 0.6–0.7 | 2,524 | 0.6498 | 0.6573 |
| 0.7–0.8 | 2,457 | 0.7500 | 0.7432 |
| 0.8–0.9 | 1,956 | 0.8475 | 0.8415 |
| 0.9–1.0 | 838 | 0.9257 | 0.9248 |

### Audit Split (Season 2027, 3,763 appearances)

| Half-line | Predicted Over | Observed Over | Brier |
| ---: | ---: | ---: | ---: |
| 0.5 | 0.6072 | 0.5982 | 0.17131 |
| 1.5 | 0.3440 | 0.3614 | 0.17813 |
| 2.5 | 0.1790 | 0.1953 | 0.13083 |
| 3.5 | 0.0879 | 0.1012 | 0.07941 |
| 4.5 | 0.0415 | 0.0431 | 0.03732 |

Machine-readable outputs are archived under `data/experiments/model-v3/latest.json` and `data/experiments/model-v3/runs/20261128T183821413143Z/report.json`.
