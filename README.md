# AGBets — NBA & NFL Model Bet Tracker

Personal sports betting model and unit ledger for **NBA** and **NFL** built around free public data feeds (ESPN, official NBA/NFL injury reports, nflverse, Kalshi game contracts, and ESPN Core DraftKings reference lines).

---

## Results So Far (Model / AI Straight Bets · Unit Ledger)

*Last updated: December 2, 2026 (model straight bets only — parlays and extras excluded; NBA and NFL tracked separately).*

### NBA Straight Bets

| Record | Win % | Risked | Net Units | ROI | Pending |
| :---: | ---: | ---: | ---: | ---: | :--- |
| **7–3** | **70.0%** | `9.75u` | **+4.28u** | **+43.9%** | `0` |

#### `2026-12-01` · NBA (`5–2`, `+3.37u`)

| Game | Pick | Odds | Units | Result | Net | Actual |
| :--- | :--- | ---: | ---: | :---: | ---: | :--- |
| `ATL @ MIA` | Klay Thompson Over 3.5 3PM | `+127` | `1.00u` | **Win** | `+1.27u` | `7/16` 3PT, `28m` (`ATL 100–105 MIA`) |
| `ATL @ MIA` | Kingston Flemings Under 0.5 3PM | `+112` | `1.00u` | **Win** | `+1.12u` | `0/2` 3PT, `21m` (`ATL 100–105 MIA`) |
| `ATL @ MIA` | Hawks–Heat Under 235.5 | `-106` | `1.00u` | **Win** | `+0.94u` | `205` total pts (`ATL 100–105 MIA`) |
| `NY @ CHI` | Bulls +8.5 vs Knicks | `-112` | `1.00u` | **Win** | `+0.89u` | `CHI 123–117 NY` (`+6` outright) |
| `MIN @ POR` | Timberwolves +4.5 @ Blazers | `-112` | `1.00u` | **Win** | `+0.89u` | `MIN 113–104 POR` (`+9` outright) |
| `MIN @ POR` | Jrue Holiday Over 2.5 3PM | `+139` | `0.75u` | **Loss** | `-0.75u` | `1/6` 3PT, `30m` (`MIN 113–104 POR`) |
| `TOR @ HOU` | Kevin Durant Under 1.5 3PM | `+120` | `1.00u` | **Loss** | `-1.00u` | `3/6` 3PT, `39m` (`TOR 114–119 HOU`) |

#### `2026-11-28` · NBA (`2–1`, `+0.91u`)

| Game | Pick | Odds | Units | Result | Net | Actual |
| :--- | :--- | ---: | ---: | :---: | ---: | :--- |
| `ORL @ WSH` | Tristan da Silva Over 2.5 3PM | `+100` | `1.00u` | **Win** | `+1.00u` | `6/11` 3PT (`ORL 116–91`) |
| `BKN @ CHA` | Nets–Hornets Over 212.5 | `-110` | `1.00u` | **Win** | `+0.91u` | `234` total pts (`BKN 118–116`) |
| `IND @ CHI` | Bulls -2.5 vs Pacers | `-110` | `1.00u` | **Loss** | `-1.00u` | `CHI 108–107` (`+1`); ~4-pt move on Powell/Giddey Out |

### NFL Straight Bets

| Record | Win % | Risked | Net Units | ROI | Pending |
| :---: | ---: | ---: | ---: | ---: | :--- |
| **5–5** | **50.0%** | `9.00u` | **-0.89u** | **-9.8%** | `0` |

#### `2026-11-29` · NFL Week 12 (`5–5`, `-0.89u`)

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

## How the Model & Bet Selection Work

Bet selection combines **(1) statistical models** that estimate probabilities and point totals with **(2) a 4-gate pre-bet filter** that screens out injury traps, stale baselines, and bad prices.

### 1. Statistical Models

- **NBA 3PM Player Props (3 models run side-by-side; requires ≥5 completed regular-season games):**
  - **Active Baseline (`opportunity_m5_a20`):** `L5 avg minutes × (L20 3PA / L20 min) × ((Season 3PM + 36) / (Season 3PA + 100))`, scored with a **Poisson** count distribution.
  - **NB10 Challenger (`opportunity_nb10`):** Same expected 3PM mean, scored with a **Negative Binomial (`shape=10`)** distribution to reflect real-world shooting variance.
  - **Model v3 (`v3_m150_p100_nb10`):** Uses **EWMA minutes** (half-life 5 games), blends current-season `3PA/min` and `3P%` with the player's **prior two seasons** (`s-1` weight `1.0`, `s-2` weight `0.5`; priors `M0=150` min, `P0=100` attempts), and scores with **Negative Binomial (`shape=10`)**.
- **NBA Game Spreads & Totals (experimental L10 baseline):** Combines each team's last-10 scoring for/against (`(Home PF + Away PA)/2` vs `(Away PF + Home PA)/2`) with frozen historical biases (`+2.21` home-court margin bias, `-0.25` total bias). Point estimates only — not calibrated cover probabilities.
- **NFL Player Props (`nfl/model_v2.py` & `nfl/model_v3.py`):** Walk-forward Ridge regression over volume, workload, opponent defense, Vegas spread/total/implied team total, stadium roof, divisional flag, and QB continuity, with empirical residual calibration for Over/Under/Push probabilities.

### 2. How Bets Are Selected (4-Gate Filter)

1. **Multi-Model Consensus vs. Vigged Price:** Pull live two-way DraftKings reference lines/odds from ESPN Core (plus Kalshi game-winner asks) and compute implied probability, no-vig fair probability, edge, and EV. For NBA 3PM props, require **all three models** (Active Baseline, NB10, and Model v3) to show positive edge on the same side.
2. **Official Injury Report & "New vs. Ongoing Absence" Trap Check:** Parse the latest official NBA injury PDF and check when each `Out` player last played. If a rotation player is **newly Out**, the model's minutes baseline for teammates is stale — **auto-pass Unders** on players who will absorb those minutes/usage. Ongoing absences already reflected in L5/L10 logs remain eligible.
3. **Minutes Stress Test, Matchup & Line Movement:** Re-run each candidate at **`-4 min`** (Overs) or **`+4 min`** (Unders) to check cushion against rotation variance, and cross-check opponent L10 3PM/3PA allowed, back-to-backs/rest, and opening-to-current odds movement.
4. **Sizing & Price Discipline:** Straight bets only (`0.50u`–`1.00u` by conviction, edge, and stress-test cushion; parlays and extras excluded). Skip heavy-juice props (`-190`+), skip injury-chaos game lines, and enforce max-price cutoffs.

### 3. Current Gaps (Future Iteration Backlog)

- **No automated injury/usage reallocation:** Teammate absences aren't priced into minutes or attempt-rate projections yet (currently handled manually via Gate 2).
- **Simple NBA game baseline:** L10 raw scoring doesn't adjust for opponent strength, pace, rest/B2B, or injuries, and lacks calibrated cover probabilities.
- **NBA props limited to 3PM:** Points, Rebounds, Assists, and PRA aren't modeled yet.
- **No automated line-shopping / closing-line tracking:** Reference lines come from ESPN Core DraftKings rather than live multi-book or Hard Rock FL feeds (no `ODDS_API_KEY` configured), and closing lines aren't logged automatically for CLV.
- **No opponent 3PT defense multiplier inside the 3PM model:** Opponent 3PM/3PA allowed is currently a qualitative check rather than a tested model feature.
