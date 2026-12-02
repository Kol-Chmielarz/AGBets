# AGBets — NFL Model Bet Tracker

> **NBA bets** are tracked on the [`main`](https://github.com/Kol-Chmielarz/AGBets/tree/main) branch.

Personal NFL sports betting model and unit ledger built around free public data feeds (ESPN, official NFL injury reports, nflverse, Open-Meteo kickoff weather, Kalshi `KXNFLGAME` contracts, and ESPN Core DraftKings reference lines).

---

## NFL Straight Bets (Unit Ledger)

*Last updated: December 2, 2026 (model straight bets only — parlays and extras excluded).*

| Record | Win % | Risked | Net Units | ROI | Pending |
| :---: | ---: | ---: | ---: | ---: | :--- |
| **5–5** | **50.0%** | `9.00u` | **-0.89u** | **-9.8%** | `0` |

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

- **NFL Player Props (`nfl/model_v2.py` & `nfl/model_v3.py`):** Walk-forward Ridge regression covering completions, passing yards, rushing yards, receptions, and receiving yards. Features combine core player volume, workload/snap share, opponent defense, pregame Vegas spread/total/implied team total, stadium roof/dome, divisional flag, and prior-game QB continuity, paired with empirical residual calibration for Over/Under/Push probabilities.
- **Game Environment & Market Context:** Kickoff weather flags (`nfl/environment.py`), official injury status, ESPN Core DraftKings reference prop lines, and free Kalshi `KXNFLGAME` game-winner quotes.

### 2. How Bets Are Selected

1. **Model Edge vs. Reference Price:** Compare calibrated Over/Under probabilities against DraftKings implied and no-vig fair probabilities.
2. **Injury, Weather & Game-Script Sanity Check:** Verify active/inactive reports, kickoff wind/precip/dome flags, and QB/OL availability before locking in plays.
3. **Sizing & Discipline:** Straight bets only (`0.75u`–`1.00u`; parlays and extras excluded).

### 3. Current Gaps (Future Iteration Backlog)

- **Rushing-defense & game-script sensitivity:** Audit whether opponent run-defense weakness and lopsided spread scripts are under-weighted on RB rushing-yard props (e.g., Week 12 Under misses).
- **Live Hard Rock FL pricing & CLV:** Reference lines come from ESPN Core DraftKings rather than live multi-book/Hard Rock FL feeds, and closing lines aren't logged automatically yet.
