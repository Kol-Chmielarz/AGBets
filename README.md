# AGBets — NBA (CourtSide) & NFL (Fieldbook) Research & Bet Tracker

A local sports research workbench and unit bet tracker for **NBA** (port `8775`) and **NFL** (port `8776`, see [NFL-README.md](NFL-README.md)), built around free public data feeds (ESPN, NBA/NFL official injury reports, nflverse, Open-Meteo kickoff weather, Kalshi game contracts, and ESPN Core DraftKings reference prop lines). It never places wagers automatically.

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

## Open it

Double-click **Start CourtSide.command**, or run:

```sh
cd AGBets
python3 server.py --open
```

Open [http://127.0.0.1:8775](http://127.0.0.1:8775). Requires Python 3.10+ with system timezone data; no Node build or API key is needed for the baseline app. The optional contextual experiment uses NumPy from `requirements-research.txt` (installed in this workspace). Tested on Python 3.13 / macOS. Keep the terminal running; Ctrl-C stops the server. The app binds to your Mac's loopback interface, so it is not publicly hosted or accessible from your phone. `--port 8776` chooses another port; the launcher uses 8775.

## What works now

- **Game slate:** date selection, current game state/scores, and automatic refresh while the page is visible.
- **Game comparisons:** each team's recent ten completed regular-season games, scoring for/against, margins, totals, win/loss record, and rest. Separate experimental margin/total estimates now appear beside a recent-scoring baseline, with historical error evidence. They are not calibrated moneyline/cover probabilities; [game-model results](docs/NBA-GAME-RESULTS.md) show inconsistent improvement.
- **3PM research:** choose a team/player and enter your book's line and Over price. See game logs, 5/10/20-game and season averages, attempts, minutes, historical Over/Under/push counts, home/away/opponent splits, and the current streak against your entered line.
- **Matchup context:** opponent threes allowed and attempts allowed from recent completed boxscores, injury reports, team headlines, rest/back-to-backs, and opposing depth-chart candidates.
- **Rotation and teammate context:** both teams’ recent starts and minutes, changes across five-game windows, starter/bench splits, and player performance when a teammate explicitly played versus did not play. Sample counts, unknown participation, current roster filtering and archive freshness are shown; these are descriptive whole-game associations. See [rotation data notes](docs/NBA-ROTATION-CONTEXT.md).
- **Broader historical checks:** 58,605 player appearances across 747 players, with prior-defined usage/shooting strata and frozen-model comparisons. See [broader validation](docs/NBA-BROAD-VALIDATION.md).
- **Minutes scenarios:** change projected minutes and see how the simple baseline changes.
- **Model lab:** original evaluation plus corrected contextual ablations, minutes-strategy comparison, source coverage and a separate experimental live projection. The original remains active; the selected minutes/count challenger is being tested prospectively.
- **My picks:** a separate one-unit win/loss scorecard for selections you report as played. Original lines and corrected odds stay fixed; final scores/statistics determine results. Parlays and actual cash amounts are excluded. Use **Check results** or the daily 8 a.m. review. See [pick-tracker rules](docs/NBA-PICK-TRACKER.md).
- **Saved props:** local watchlist bookmarks retain the player, game, line, price, and minutes scenario. These are not placed bets.
- **Source provenance:** links, retrieval times, publication times where supplied, partial-data warnings, and stale-cache flags. No invented demonstration stats.
- **Optional sportsbook feed:** server-side Odds API adapter requests moneylines, spreads, totals and player threes across Hard Rock Florida, DraftKings, Bovada, and listed prediction exchanges. Explicit button presses only; no paid background polling.
- **Free Kalshi quotes:** read-only game-winner contracts matched to the exact teams and Eastern game date. Shows YES/NO ask prices, displayed size, retrieval time, and settlement rules. No account or key required. Missing, ambiguous, inactive, or stale quotes are withheld. These are reference quotes, not a fee-adjusted best-price recommendation.
- **Local archive:** SQLite stores source responses and research observations for future as-of evaluation. It only records data when the app requests it; this is not an unattended 24/7 collector.

## Optional odds connection, within your $50/month budget

The current researched first choice is **The Odds API's $30/month 20K plan**, after testing its free key against your actual Florida markets. A listed bookmaker does not guarantee every NBA prop is available. Provider details, exact keys, pricing links and quota calculations are in [docs/DATA-SOURCES.md](docs/DATA-SOURCES.md).

1. Obtain your own key from [The Odds API](https://the-odds-api.com/). Nothing has been purchased or registered for you.
2. Copy `.env.example` to `.env` and enter the key locally:

   ```text
   ODDS_API_KEY=your_key_here
   ODDS_BOOKMAKERS=hardrockbet_fl,draftkings,fanduel,betmgm,williamhill_us,pinnacle,bovada,kalshi,polymarket_us,polymarket
   PORT=8775
   ```

3. Restart the server and use **Load sportsbook lines** for a selected game.

Keys remain on the server and are excluded from Git. The app uses the authentication header, not a URL containing your key. Each uncached event request costs up to four credits for the four requested market types with at most ten explicit books. Event odds are cached for two minutes. Check your vendor dashboard for actual usage; quote refresh does not create a trade. The authenticated connector is implemented and tested with fixtures but cannot be live-verified without a key.

Hard Rock Florida is `hardrockbet_fl`; generic `hardrockbet` is a different state feed. Exchange quotes remain separate: contract settlement, fees, liquidity, and executable price can differ from sportsbook bets. The app never places wagers.

## How the 3PM baseline works

```text
Expected threes = projected minutes × recent attempts/minute × stabilized shooting percentage

Projected minutes = last five eligible appearances' average, unless you enter a scenario
Recent attempts/minute = sum(3PA) / sum(minutes), last twenty eligible appearances
Stabilized shooting percentage = (season 3PM + 36) / (season 3PA + 100)
Count distribution = Poisson(expected threes)
```

The 36% rate and 100-attempt prior are fixed transparent assumptions, not a fitted league estimate. At least five appearances are required. Integer lines include push probability. American prices are for **Over**; the probability gap uses the model's Over probability conditional on no push versus the price's break-even probability. Expected value, if shown, refunds pushes.

This model is **experimental** and does not price injuries, opponent strength, rotations, shooting location, lineup changes, or live remaining time. Its first chronological historical comparison is complete, but a positive model/price gap is not a demonstrated betting edge. Historical sportsbook offers are not present. A separate contextual experiment now joins archived official pregame availability and historical team context; it has not replaced the active baseline. See [docs/NBA-BACKTEST.md](docs/NBA-BACKTEST.md) for measured results and [docs/NBA-REVIEW-WORKFLOW.md](docs/NBA-REVIEW-WORKFLOW.md) for the daily review and prospective paper forecasts. See [contextual results](docs/NBA-CONTEXT-RESULTS.md) for the new comparison.

Run a complete bounded review with `python3 -m nba.review`. Reviews refresh outcomes, preserve test-exposure history, grade previously recorded forecasts, and save new pregame forecasts. Model updates must earn promotion using fresh evidence; repeated old-data tests do not automatically replace the active model.

## Data boundaries that matter

- The current free integration uses **undocumented public ESPN feeds**, which may be delayed or change without notice. Official NBA injury PDFs are now downloaded, parsed, and indexed by their printed publication timestamps. The archive already contained 477 reports at the initial live refresh; daily snapshots do not capture every historical revision. Opening a current pregame matchup or analyzing a prop checks the official report at most once every five minutes, and the daily review uses the same guarded refresh. Transport failures get one bounded retry; failures retain the prior source timestamp and an explicit warning. See [injury-data details](docs/NBA-INJURY-DATA.md). NBA CDN returned 403 during research, so it is not advertised as a working fallback.
- Scoreboard cache: 30 seconds; ESPN injuries: 60 seconds; official injury index check: five minutes when a pregame view is requested; player logs and schedules: five minutes; rosters: fifteen minutes; completed boxscores: six hours. Browser polling is slower than some server caches: the slate every minute, selected research every two minutes, and game comparison every five minutes, visible tab only. Odds and Kalshi quotes refresh on demand. None of these intervals guarantees upstream latency.
- A retrieved timestamp is not a source-update timestamp. Unknown source freshness stays unknown. Stale responses can remain visible during outages, carrying their original retrieval time and a warning.
- DNPs, zero-minute appearances and missing shooting values do not become zero-performance games. All averages show sample sizes.
- Player and opponent game samples exclude the selected game and later games using Eastern calendar dates. Current injuries, news and rosters are **not historical pregame records**. Looking at an old game is not a backtest.
- Rest is based on completed regular-season history. Where a future intervening game or postseason schedule makes that history insufficient, rest is withheld and a warning explains why.
- Opponent defense is recent team allowance, not a positional rank or individual defender effect. Depth-chart names are **candidates**, not confirmed starters or assignments. No injury listed does not establish health.
- Historical context through November 28 includes 2,741 regular-season games, two Cup-final workload records, estimated pace, per-possession opponent allowance, prior starts, minutes variation, rest, and archived absence-role weights. Still missing: confirmed future lineups/assignments, shot-location/tracking models, lineup/on-off effects, travel, referee effects, live remaining-game modeling, more player markets, and timestamped offers/line movement. Missing inputs remain explicit.

## Development and checks

```sh
python3 -m unittest discover -s tests -v
python3 -m py_compile server.py nba/*.py
```

The tests cover Eastern-date cutoffs, DNP/missing data, opponent scoring direction, injury identity, future/postseason rest limitations, integer-line pushes, odds math, stale cache provenance, secret handling, watchlist persistence, and provider mapping.

See [docs/VERIFICATION.md](docs/VERIFICATION.md) for the first version's live and browser checks and remaining validation gaps.

Main files: `server.py` (local HTTP API), `nba/providers.py` (public stats/news), `nba/analytics.py` (3PM calculations), `nba/consensus.py` (no-vig consensus scanner), `nba/odds.py` (optional quotes), `nba/prediction.py` (free Kalshi market data), `nba/storage.py` (cache/archive), `nba/model_v3.py` (multi-season prior experiment), `web/` (browser interface). Persistent cache, injury/context archives, frozen experiments, and prospective ledgers are under `data/`, excluded from Git. Original reports and forecasts are preserved.

## Changes from the original

This workspace (`AGBets`) contains both **CourtSide (NBA, port `8775`)** and **Fieldbook (NFL, port `8776`)**, refactored from an initial prototype with the following fixes and improvements (plus `scripts/build_bet_tracker.py` for generating a local multi-sport `Bet_Tracker.xlsx`):

### NBA (CourtSide · port `8775`)

- **Port & isolation:** Default port moved from `8765` to `8775` (`server.py`, `.env.example`, `Start CourtSide.command`) so it can run alongside the original.
- **Golden behavior-pinning tests & unblocked code edits:** `scripts/capture_golden.py` and `tests/test_golden.py` pin numerical outputs in `tests/fixtures/golden.json` instead of disabling `contextualModel` and `gameProjection` on source-file SHA-256 mismatches (`nba/experimental.py`, `nba/game_research.py`).
- **Storage dedupe & compaction:** `nba/storage.py` skips duplicate consecutive snapshots for the same cache key and provides `python -m nba.storage --compact data/courtside.sqlite3` (compacting `data/courtside.sqlite3` from 235,794,432 bytes / 393 rows down to 229,064,704 bytes / 353 rows).
- **Logging, linting, CI, and scheduling:** `server.py` logs full tracebacks to `data/logs/server.log` via a rotating file handler. Added `pyproject.toml` (`ruff` check), `.github/workflows/tests.yml`, `nba/util.py`, collapsible UI warnings, and `scripts/install_launchd.sh` / `scripts/uninstall_launchd.sh` for an optional daily 8:00 a.m. review job (not installed automatically).
- **Under side + no-vig market math:** `nba/analytics.py::analyze`, `/api/research`, and the UI support both `Over` and `Under` sides plus an optional opposite-side price to compute market hold, no-vig fair probability, and model-vs-market difference.
- **UI pick tracking & Closing Line Value (CLV):** Added `POST /api/bets`, `POST /api/bets/close`, `nba/bets.py::record_close`, and `closing_line_value()` so picks can be recorded directly from the projection panel with closing line/odds tracking and CLV summary metrics.
- **10-book consensus scanner:** `nba/consensus.py` compares `hardrockbet_fl` against the median no-vig fair probability of peer sportsbooks (excluding prediction exchanges and stale feeds), expanding `DEFAULT_BOOKS` to 10 books (still 1 region cost in The Odds API). Note: live Odds API verification was skipped because no `ODDS_API_KEY` is configured.
- **Model v3 research experiment:** `nba/model_v3.py` and [docs/NBA-MODEL-V3.md](docs/NBA-MODEL-V3.md) evaluate EWMA minutes (half-life 5) plus multi-season decayed priors (`s-1` weight 1.0, `s-2` weight 0.5) on `data/history/nba_players_broad.json`. Selection picked `v3_m150_p100_nb10`, improving Brier over the original baseline from `0.115158` to `0.114409` on Evaluation (`95% CI [+0.000286, +0.001188]`) and from `0.121037` to `0.119401` on season 2027 Audit (`95% CI [+0.000953, +0.002271]`).

### NFL (Fieldbook · port `8776`)

See [NFL-README.md](NFL-README.md) for the NFL research desk. Key additions in `AGBets`:
- **Port & isolation:** Default port moved from `8766` to `8776` (`run_nfl.py`, `.env.nfl.example`, `NFL-README.md`).
- **Odds API header auth & 10-book consensus scanner:** Moved API key from query param to `x-api-key` header in `nfl/providers.py`, expanded `DEFAULT_BOOKS` to 10 books, and added `nfl/consensus.py` (fixture-tested; live Odds API calls skipped without a key).
- **Free Kalshi `KXNFLGAME` adapter:** `nfl/prediction.py` and `GET /api/prediction` fetch live NFL game-winner contract asks alongside sportsbook views.
- **Stadium roof & weather flags, Over/Under + no-vig, logging & compaction:** `nfl/environment.py` (`classify_roof`, `weather_flags`), `nfl/analytics.py` (`side` + `opposite_odds`), `data/logs/nfl-server.log` rotating error logs, `python -m nfl.storage --compact`, and optional `scripts/install_nfl_launchd.sh` (not installed automatically).
- **NFL Model v3:** `nfl/model_v3.py` and [docs/nfl-model-v3-results.md](docs/nfl-model-v3-results.md) add pregame Vegas spread/total/implied team total, stadium roof, divisional game, and prior-game QB continuity plus calibrated empirical Over/Under/Push probabilities (`v3_forecast` and `/api/model/v3/report`).
