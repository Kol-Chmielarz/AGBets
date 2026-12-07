# AGBets — NFL Model Bet Tracker

> **NBA bets** are tracked on the [`main`](https://github.com/Kol-Chmielarz/AGBets/tree/main) branch.

Personal NFL sports betting model and unit ledger built around free public data feeds (ESPN, official NFL injury reports, nflverse, Open-Meteo kickoff weather, Kalshi `KXNFLGAME` contracts, and ESPN Core DraftKings reference lines).

---

## NFL Straight Bets (Unit Ledger)

*Last updated: December 7, 2026 (model straight bets only — parlays and extras excluded; Week 13 tracked at $15 = 1.00u).*

| Record | Win % | Risked | Net Units | ROI | Pending |
| :---: | ---: | ---: | ---: | ---: | :--- |
| **10–8** | **55.6%** | `16.67u` | **+0.31u** | **+1.9%** | `0` |

### `2026-12-06` · NFL Week 13 (`5–3`, `+1.20u`)

| Game | Pick | Odds | Units | Result | Net | Actual |
| :--- | :--- | ---: | ---: | :---: | ---: | :--- |
| `CIN @ CLE` | Mike Gesicki Under 2.5 Receptions | `-110` | `1.00u` | **Win** | `+0.91u` | `1` rec / `1` tgt, `12` yds (`CIN 10–27 CLE`) |
| `PHI @ ARI` | Joe Milton III Under 18.5 Pass Completions | `-120` | `1.00u` | **Win** | `+0.83u` | `15/28`, `155` yds (`PHI 38–39 ARI`) |
| `PHI @ ARI` | Simi Fehoko Under 2.5 Receptions | `-125` | `1.00u` | **Win** | `+0.80u` | `1` rec / `1` tgt, `6` yds (`PHI 38–39 ARI`) |
| `JAX @ CHI` | Josh Cameron Under 3.5 Receptions | `-130` | `1.00u` | **Win** | `+0.77u` | `2` rec / `6` tgt, `15` yds (`JAX 9–27 CHI`) |
| `JAX @ CHI` | Luther Burden III Under 56.5 Rec Yds | `-115` | `0.83u` | **Win** | `+0.72u` | `5` rec / `6` tgt, `35` yds (`JAX 9–27 CHI`) |
| `CIN @ CLE` | Joe Burrow Under 22.5 Pass Completions | `-125` | `0.83u` | **Loss** | `-0.83u` | `24/46`, `306` yds (`CIN 10–27 CLE`) |
| `GB @ NO` | Matthew Golden Under 71.5 Rec Yds | `-115` | `1.00u` | **Loss** | `-1.00u` | `6` rec / `9` tgt, `136` yds, `1` TD (`GB 33–20 NO`) |
| `CAR @ MIN` | T.J. Hockenson Under 46.5 Rec Yds | `-110` | `1.00u` | **Loss** | `-1.00u` | `4` rec / `4` tgt, `68` yds (`CAR 17–30 MIN`) |

### `2026-11-29` · NFL Week 12 (`5–5`, `-0.89u`)

| Game | Pick | Odds | Units | Result | Net | Actual |
| :--- | :--- | ---: | ---: | :---: | ---: | :--- |
| `NYG @ IND` | Jonathan Taylor Under 70.5 Rush Yds | `-110` | `1.00u` | **Loss** | `-1.00u` | `21` car, `133` yds |
| `SEA @ SF` | Christian McCaffrey Under 53.5 Rush Yds | `-110` | `1.00u` | **Loss** | `-1.00u` | `13` car, `55` yds |
| `ATL @ MIN` | Bijan Robinson Over 77.5 Rush Yds | `-110` | `1.00u` | **Win** | `+0.91u` | `27` car, `151` yds |
| `TEN @ JAX` | Trevor Lawrence Over 252.5 Pass Yds | `-110` | `1.00u` | **Win** | `+0.91u` | `25/31`, `258` yds |
| `NYJ @ MIA` | Braelon Allen Over 45.5 Rush Yds | `-110` | `0.75u` | **Win** | `+0.68u` | `13` car, `54` yds |
| `NO @ CIN` | Chase Brown Over 43.5 Rush Yds | `-110` | `0.75u` | **Loss** | `-0.75u` | `12` car, `27` yds |
| `BAL @ HOU` | HOU -6.5 vs BAL | `-110` | `1.00u` | **Loss** | `-1.00u` | `HOU 26–23` (`+3`) |
| `SEA @ SF` | SEA -1.5 @ SF | `-110` | `1.00u` | **Loss** | `-1.00u` | `SF 20–17` (`-3`) |
| `WSH @ ARI` | WSH -6.5 @ ARI | `-110` | `0.75u` | **Win** | `+0.68u` | `WSH 27–17` (`+10`) |
| `NO @ CIN` | NO @ CIN Under 48.5 | `-110` | `0.75u` | **Win** | `+0.68u` | `28` total pts (`NO 9–19 CIN`) |

---

## How the NFL Model & Bet Selection Work

### 1. Statistical Models

- **NFL Player Props (`nfl/model_v4.py`, `nfl/features_v4.py`, plus `v2`/`v3` consensus):**
  - Expanding walk-forward Ridge regression + two-stage **Volume × Efficiency** challenger (`vol_eff`) anchored to a multi-window + prior-season shrinkage prior (replacing reactive `ewma_half3`).
  - Uses compact, orthogonal per-market features: Next Gen Stats (RYOE, 8-man box %, separation, air-yards share, YAC above expectation, CPOE), position-specific opponent defense (RB rushing excludes QB scrambles; WR/TE/RB receiving split separately), Vegas spread/total/implied team totals, kickoff wind/temp/dome, and QB mobility/pass-volume profiles.
  - **Heteroscedastic Calibration:** Replaced pooled additive residuals with mean-scaled `sigma(mu)` distributions (`scaled_empirical` / `gamma` / `negative_binomial`), cutting 2026 calibration error across markets (`receptions` ECE `0.0062`, `receiving_yards` `0.0151`, `rushing_yards` `0.0207`) and eliminating `passing_yards`'s `-5.1` yd bias.
  - **Market Focus (Backtest-Proven):** Default scanner targets **`receptions`, `receiving_yards`, and `completions`** (`187–135`, `58.1%`, `+35.0u`, `72.5%` CLV on real 2026 Week 1–12 DraftKings lines); `rushing_yards` (`42.5%`) and `passing_yards` (`39.5%`) are excluded by default (`--all-markets` for research only), and unmodeled NFL game spreads/totals are paused.

### 2. How Bets Are Selected (Automated 4-Gate Scanner)

Run the full slate in one command with `python3 -m nfl.scan` (free ESPN Core DraftKings lines + Open-Meteo weather + Kalshi `KXNFLGAME`, with optional `--hardrock` to verify live two-way Hard Rock FL prices on shortlisted games only at `1` Odds API credit/game):

1. **Multi-Model Consensus & Edge Floor:** Require `v2`, `v3`, `v4`, and `vol_eff` consensus on the same side with calibrated `v4` edge `>= 4.0%`.
2. **Automated Injury Reallocation & Weather Filter (`nfl/injury_adjust.py`):** Classifies `Out`/`Doubtful` teammates as **new** vs. **ongoing** from the team's last 4 games, auto-blocks **Unders** when vacated RB carries (`>= 6`) or WR/TE targets (`>= 4.5`) trigger a usage spike, flags `QB Out` / `2+ OL Out`, and blocks passing/receiving Overs in outdoor `high_wind` (`>= 15 mph`) or severe weather.
3. **Volume Stress Test & Anti-Steam Filter:** Re-runs each candidate at `±3 carries` / `±2 targets` / `±4 attempts` and blocks fading `>= 2.0` yd (`>= 0.5` rec/comp) sharp line movement against our side.
4. **Sizing & Price Discipline:** Straight player props only (`0.50u`–`1.00u`); `--hardrock` verifies live two-way Hard Rock FL odds and flags heavy juice (`< -145`).

### 3. Current Gaps (Future Iteration Backlog)

- **No calibrated NFL game spread/total model:** Spreads/totals are paused until a dedicated EPA + QB + key-number game model is built and backtested.
- **Rushing & passing yards negative ROI vs. market:** Both markets lagged DraftKings closing lines in 2026 Weeks 1–12 and remain opt-in (`--all-markets`) until upgraded.
- **Automated Closing Line Value (CLV) logging:** Pre-kickoff closing lines aren't automatically logged alongside placed tickets yet.

### Model Change Log

- **`2026-12-07` (QB-situation weighting):** Added ground-truth boxscore QB attribution (`build_team_game_qb_map`, fixing 90 stale `schedules.csv` QB IDs) and QB-similarity weighting (`qb_similarity_weight`: `0.40x` mismatched-QB skill games, `1.35x` same-backup-QB games, `0.15x` QB relief appearances `<15` att) across `nfl/features_v4.py`, `nfl/model_v4.py`, and `nfl/game_v2.py` (`0.45x` mismatched-QB offensive weighting), plus fixed false-positive `qbOut` on injured backup QBs in `nfl/injury_adjust.py`. Backtested on 4,055 real 2026 DraftKings lines: `v4_4gate` improved from `+63.45u` (`55.1%`) to **`+81.73u` (`56.0%`, `+18.28u` swing; 3 default markets `+96.73u -> +105.63u`)**, and Game Model v2 improved 2026 OOS Margin MAE (`9.565 -> 9.544`) and Total MAE (`12.306 -> 12.200`).
- **`2026-12-02` (`645b4b0`):** Added NFL Model v4 (`nfl/model_v4.py`, `nfl/features_v4.py`) with NGS, position-specific defense, weather, QB mobility, Volume × Efficiency challenger, and heteroscedastic probability calibration; fixed `free_props` pagination bug (`limit=1000`); added automated injury reallocation (`nfl/injury_adjust.py`), 2026 real DraftKings line backtest (`nfl/market_backtest.py`), and 4-gate scanner (`python3 -m nfl.scan` / `--hardrock`) defaulting to profitable markets (`receptions`, `receiving_yards`, `completions`) and pausing unmodeled spreads.
- **`2026-11-29` (`bc55c43`):** Initial NFL v2/v3 Ridge prop models with pooled additive 2025 residuals and manual Week 12 picks (`5–5`, `-0.89u`).
