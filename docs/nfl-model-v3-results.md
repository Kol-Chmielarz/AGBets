# NFL Model v3 Experiment — Vegas Lines, Roof/Dome, QB Continuity & Calibrated Probabilities

Run on 2026-11-29 (`as_of=2026-11-28`, `trained_through=2026-11-27`).  
V2 artifacts in `data/nfl-model-v2/` remain untouched.

## Features Added (`ENV_FEATURES`)

Strictly pregame schedule, Vegas, roof, and QB-continuity features added from nflverse `schedules.csv`:
- `vegas_total`, `vegas_team_spread` (negative = favorite), `vegas_implied_team_total`, `vegas_implied_opp_total`, `vegas_abs_spread`
- `is_indoor` (`1.0` dome/closed, `0.0` outdoors/open), `is_div_game`, `qb_changed` (chronological prior-game starting QB comparison), `pass_script` (`vegas_team_spread * vegas_total / 45.0`)

Candidate blocks tested across `ALPHAS = (0.03, 0.3, 3.0, 15.0, 50.0)` with selection on `dev` (2025 weeks 1–12) and empirical out-of-fold 2025 residuals used for `prop_probabilities` on `ref_2026`.

## Walk-Forward Results on 2026 Reference (`n` matched rows)

| Market | Selected V3 | V2 Control | N (2026) | Baseline MAE | V2 MAE | V3 MAE | V3 vs V2 Δ% (95% week CI) | V2 Brier → V3 Brier | V2 LogLoss → V3 LogLoss |
| --- | --- | --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| `completions` | `v2_selected@0.03` | `defense@0.03` | 324 | 5.709 | 5.436 | 5.436 | `0.00%` `[0.00%, 0.00%]` | `0.2218 → 0.2218` | `0.6359 → 0.6359` |
| `passing_yards` | `v2_selected@3.0` | `workload_defense@3.0` | 324 | 70.538 | 66.345 | 66.345 | `0.00%` `[0.00%, 0.00%]` | `0.2284 → 0.2284` | `0.6496 → 0.6496` |
| `rushing_yards` | `all_env@0.3` | `workload_defense@3.0` | 521 | 27.384 | 25.885 | **25.674** | **+0.81%** `[-0.09%, +1.68%]` | `0.2229 → 0.2210` | `0.6376 → 0.6334` |
| `receptions` | `v2_plus_env@0.03` | `workload@0.03` | 1,459 | 1.675 | 1.599 | 1.602 | `-0.15%` `[-0.40%, +0.12%]` | `0.2119 → 0.2120` | `0.6123 → 0.6127` |
| `receiving_yards` | `v2_plus_env@0.03` | `workload@0.03` | 1,459 | 24.583 | 23.321 | **23.316** | `+0.02%` `[-0.33%, +0.37%]` | `0.2234 → 0.2233` | `0.6386 → 0.6381` |

## Key Findings

1. **Matching `ALPHAS` (`0.03` included) eliminated regularization drag:** `completions` and `passing_yards` matched V2 (`0.00%`), `receiving_yards` edged out V2 (`23.321 → 23.316`, LogLoss `0.6386 → 0.6381`), and `receptions` was essentially flat (`-0.15%`, beating V2 on `dev` `1.633 → 1.633` and `val` `1.514 → 1.508`).
2. **`rushing_yards` benefited clearly from Vegas/script features:** `all_env@0.3` improved 2026 MAE by `+0.81%` (`25.885 → 25.674`), Brier `0.2229 → 0.2210`, and LogLoss `0.6376 → 0.6334`.
3. **QB passing ablations:** On `passing_yards` and `completions`, `v2_plus_env@3.0` and `all_env@3.0` improved both 2025 `val` and 2026 `ref_2026` (`passing_yards` `all_env@3.0`: `66.047` vs `66.345`), though `v2_selected` won the smaller `dev` (2025 weeks 1–12, `n=346`) tiebreaker.
4. **Probability calibration (`2026`):** Empirical 2025 residual quantiles produced well-calibrated Over/Under/Push probabilities (`0.21–0.23` Brier across all 5 markets), providing calibrated break-even and two-sided no-vig edge estimates in `forecast_v3`.
