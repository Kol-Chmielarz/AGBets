# Fieldbook — NFL research

A local research dashboard for pregame player props and spreads, with optional live score refresh. Configured around **Hard Rock Florida**, with DraftKings/Bovada comparison and a data budget of **up to $50/month**. It does not place bets.

## Open the app

Double-click **start-nfl.command**, or run:

```sh
python3 run_nfl.py --open
```

Open <http://127.0.0.1:8776>. Python 3.10+ is required; Python 3.13 was used for validation. No third-party Python packages are needed. Keep the process running while using the dashboard. It binds to localhost and works independently of the NBA app in this folder.

## Research a ticket

1. Select an NFL game. The app opens the next scheduled game by default.
2. Choose either team's player, market, season, and the exact line from your sportsbook. Enter American odds if available.
3. Click **Research this line**. Compare the season, last five/ten games, individual game logs, and streak against that specific line.
4. Inspect opponent defense—including production allowed to quarterbacks, running backs, wide receivers and tight ends—rest between kickoffs, current injuries, and the opposing depth chart. An individual defender is not a confirmed coverage assignment.
5. Save your line, book, price, and reasoning. Additional saved observations preserve a simple line history. Export the notebook to CSV.

Supported descriptive markets include completions, passing attempts/yards/TDs, interceptions, rushing yards/attempts/TDs, receptions, receiving yards/TDs, targets, combined rushing+receiving yards, and an offensive anytime-TD proxy. The proxy excludes passing TDs and does not capture every possible return/special-teams scorer TD; match your sportsbook's settlement rules.

The spread panel applies **your entered spread to past scoring margins**. It is not a historical ATS record because historical closing lines have not been joined.

Example chat request: “Research Josh Allen over 21.5 completions at -115 on Hard Rock Florida.” Provide the opponent/game date if ambiguous. A current quote from your book is useful even with an automated odds feed.

## Data already connected

- **ESPN public JSON:** scoreboard, current/in-progress game summaries, game logs, rosters, team offense/defense stats, injuries, news, depth charts, and supplied venue/weather information. These endpoints are unofficial and can change without notice.
- **nflverse:** explicitly downloaded 2024–2026 player stats, snap counts, player-ID mapping, and schedules. Click **Sync free season stats & snaps** to refresh the selected season. These are historical/usage sources, not a live play feed.
- **Play-by-play and Next Gen Stats via nflverse:** prior-game EPA, success rate, neutral pass rate, sacks, explosive plays and play volume; player separation, cushion, air yards, time to throw, completion above expected, box counts and rushing yards above expected where available. Weekly tracking averages show sample sizes and exclude unavailable observations.
- **Red-zone and goal-line opportunities:** prior-game named targets and carries inside the 20 and 5, identified team shares, carry mix, and a team hit-or-sack contact proxy. The last five observed PBP games can skip zero-touch appearances; missing games are never filled with zeros. This is descriptive context, separate from the frozen forecast. See `docs/nfl-opportunities.md`.
- **Open-Meteo:** kickoff-hour temperature, wind, gusts and precipitation. The lookup uses the venue's city/state/country, so it is labeled a city forecast rather than an exact stadium measurement. Indoor/roof status stays unknown unless supplied. These are current forecasts, not historical weather inputs to backtests.
- **Dated NFL injury reporting:** archived official weekly reports and timestamped rows feed a strict pregame injury history. Undated retrospective status rows are excluded from backtests. A missing report is not proof of health. The matchup view also shows the cached official report for the exact upcoming event alongside the current ESPN feed. It flags different explicit statuses only for uniquely matched player IDs; roster labels such as IR are not treated as game-status equivalents. Missing, partial, stale or mismatched official evidence remains labeled unknown. Past/live games are not presented as reconstructed pregame injury reports.
- **ESPN Core / DraftKings props (`GET /api/free-props`):** free public DraftKings main Over/Under prop lines and line movement (`line`, `open_line`, `move`) loaded automatically per matchup to pre-fill Player Lab's line input and populate the Market Snapshot table. Always verify the exact price and line on Hard Rock Florida before betting.
- **The Odds API:** optional on-demand game and player-prop lines. Paid calls never run on the score-refresh timer.

Scoreboard/game requests cache for 30 seconds; game logs for five minutes; injuries/news for three minutes; rosters/depth charts/team statistics generally for 15 minutes. Recent completed-game context uses longer caches. These are local refresh intervals, not guarantees of upstream update speed. Optional score polling runs once a minute only while the page is visible.

Each response keeps source and retrieval metadata. Failed requests can use cached data with an explicit stale/error indicator. Source timestamps, where supplied, remain distinct from retrieval time. Changed JSON payloads are saved as local snapshots; they begin when this app fetches them and do not recreate earlier injury/odds knowledge.

Player history is matched using ESPN → GSIS → PFR identifiers. A fallback exact full-name/team match must identify exactly one player. Ambiguous identity or missing values stay unknown.

## Optional sportsbook feed

The researched candidate is [The Odds API](https://the-odds-api.com/), whose official site listed a $30/month, 20,000-credit plan on November 27, 2026. Book and market availability varies; no subscription has been purchased or paid access verified.

1. Copy `.env.nfl.example` to `.env.nfl`.
2. Put your own API key after `THE_ODDS_API_KEY=`. Keep the key in this local file, not in chat or browser code.
3. Restart the NFL server and click **Load sportsbook lines**.

Default keys are `hardrockbet_fl,draftkings,fanduel,betmgm,williamhill_us,pinnacle,bovada,kalshi,polymarket_us,polymarket` (`nfl/providers.py`). Override with `ODDS_BOOKMAKERS` if needed. Requests send the API key via the `x-api-key` header (not URL query parameters), and `nfl/consensus.py` compares `hardrockbet_fl` against the median no-vig fair probability of peer sportsbooks (fixture-tested; live Odds API calls skipped when no key is configured). Generic `hardrockbet` is a different feed and must not be silently substituted for Florida. Automatic prop requests require selecting the provider's matching game; ESPN and odds-provider event IDs are distinct.

Free **Kalshi `KXNFLGAME`** game-winner contracts are integrated via `nfl/prediction.py` and `GET /api/prediction` (with YES/NO ask prices and volume in the Market Snapshot panel). Exchange contracts have different fees, order books, and settlement rules; their prices are not automatically equivalent to sportsbook props.

## Forecast experiments and historical testing

The experimental forecast/backtest work is kept separate from descriptive hit rates. Run:

```sh
python3 run_nfl_backtest.py
```

The original V1 split used 2024 for initial history, 2025 weeks 1–12 for model selection, late 2025 for calibration, and 2026 for its initial evaluation. Its report and specification remain preserved. The 2026 outcomes have now been inspected and must be treated as a retrospective benchmark, not a fresh holdout.

The V2 experiment adds projected opportunities/snaps, opponent defense, rest and home status, play-by-play context and strict timestamped injury features. It compares feature blocks on matching player/game outcomes and uses only earlier-week model fits. Selection uses early 2025; the dashboard shows late-2025 validation and observed-2026 results, with paired NFL-week uncertainty intervals in `docs/nfl-model-v2-results.md`.

```sh
python3 run_nfl_backtest_v2.py
```

Reconciliation recovered **2,125 missing player-game records**, including **1,775 WR/TE appearances**, through exact ID/event/date/opponent matches to archived ESPN results. Original outcomes are never overwritten and missing rows are never assumed to be zero. See `docs/nfl-reconciliation.md` for unresolved cases and receipts.

The V2 forecast remains a research preview, conditional on playing and continuing in a comparable role. It withholds a preview for a strict known-Out status. It does not estimate DNP probability or replace a near-kickoff inactive check. Added injury and advanced feature blocks are tested separately; collecting a variable does not automatically justify putting it into the selected model.

**Model v3 (`nfl/model_v3.py`, [docs/nfl-model-v3-results.md](docs/nfl-model-v3-results.md)):** Adds strictly pregame Vegas `spread_line`, `total_line`, implied team/opponent totals, stadium roof/indoor status, divisional game flag, and chronological prior-game QB continuity from `schedules.csv`, plus empirical 2025 residual quantiles to produce calibrated Over/Under/Push probabilities and break-even/no-vig edge estimates (`v3_forecast` on `/api/player` and `/api/model/v3/report`). On the 2026 reference (`n=324–1,459` rows), Model v3 improved `rushing_yards` MAE by `+0.81%` (`25.885 → 25.674`, Brier `0.2229 → 0.2210`), edged out V2 on `receiving_yards` (`23.321 → 23.316`), matched V2 on `completions`/`passing_yards` (`0.00%`), and trailed slightly on `receptions` (`-0.15%`). V2 artifacts remain untouched to preserve prospective protocol hashes.

This is a **statistical forecast experiment**, not a validated profitable betting system. Corrected historical statistics are not a complete archive of what was known before each game. There is no claim of positive expected value, realized profit, or calibrated over/under probability without archived, executable lines and prices. Current injuries and lineups must not be inserted retrospectively into backtests.

Future improvements should be chosen on development data and then evaluated on newly held-out games. Repeatedly tuning against the same 2026 evaluation would turn it into development data. Keep old reports and predictions so improvements and regressions are reviewable.

## Files and limitations

- `nfl/`: source adapters, storage, historical imports, analytics, experimental model.
- `nfl_web/`: standalone dashboard frontend.
- `run_nfl.py`: local HTTP server.
- `data/nfl.sqlite3`: source cache, changed-source snapshots, saved manual lines.
- `data/nfl-history/`: downloaded season CSVs and source metadata.
- `data/nfl-backtest/`: preserved original forecast evaluation artifacts.
- `data/nfl-model-v2/`: corrected-data experiments, frozen configurations, predictions and source fingerprints.
- `data/nfl-advanced/`: play-by-play, tracking and derived team-game context.
- `data/nfl-opportunities/`: source-fingerprinted red-zone context and refresh health.
- `data/nfl-injuries/`: timestamped injury evidence and audit records.
- `data/nfl-reconciliation/`: verified recovered outcomes and raw receipts.
- `data/nfl-paper.sqlite3`: immutable pregame forecasts and verified outcome revisions.
- `data/nfl-live-context/`: observed pregame status and kickoff-weather archives.
- `data/nfl-review/protocol.json`: frozen future test period, models and one-observation-per-target rules.
- `docs/nfl-prospective-protocol.md`: rules for collecting and comparing future predictions.
- `docs/nfl-data-sources.md`: verified alternatives, refresh schedules, licensing links, and budget details.

Current injury/depth-chart views are labeled as current reporting even when selecting an old game. Player research also shows current report warnings before projections, including ambiguous identity matches and stale feeds. Current news can precede the selected game’s official designation; it does not retroactively establish a historical status or confirm a future game. Upcoming-game dashboard previews also require a unique active listing on a fresh current team roster. Absent, inactive, stale or ambiguous roster evidence withholds previews while preserving historical stats; roster absence alone is not labeled a release or injury. This display safeguard does not alter the frozen conditional forecast journal, which can retain targets from a lagging season-roster feed. Those targets are not confirmed betting selections, and DNPs remain ungraded. Past-game filters exclude later games, but do not undo subsequent stat corrections. NFL usage uses snaps, routes, targets, carries, and short weeks—not NBA-style minutes or back-to-backs.

Not yet implemented: confirmed receiver/defender assignments, detailed route/coverage tracking, automated inactives alerts, travel/altitude features, archived odds imports, direct prediction-exchange order books, bet settlement, or a live in-play forecast model.

A Codex automation is scheduled **hourly** to refresh free sources, record real pregame forecasts, grade newly verified results and investigate source failures. It runs locally through Codex and requires the machine/app to be available. Run `python3 -m nfl.review --refresh` to perform the same refresh, collection and grading manually; `python3 -m nfl.review` uses existing cached inputs, and `python3 -m nfl.refresh --dry-run` previews refresh needs. Each future forecast keeps the observation time, kickoff, frozen model, feature hash and input snapshot hashes. Comparisons require matching games, players, markets, observation horizons and source snapshots. New prospective records require a matching live pregame confirmation less than one hour old. Past games cannot be backfilled into the prospective record. The primary evaluation fixes four complete future weeks and uses one matched observation per player/game/market from 6–24 hours before kickoff. Repeated hourly forecasts are correlated observations, not independent evidence of improvement. It does not spend paid odds credits or silently tune the frozen choices against already-observed results.

## Changes in AGBets

- **Port & isolation:** Default NFL port is `8776` (`run_nfl.py`, `.env.nfl.example`) so it runs alongside NBA CourtSide (`8775`) and outside the original repo.
- **Betting & UI enhancements:** `Over`/`Under` side selector and optional `opposite_odds` input for two-sided no-vig probability and market hold (`nfl/analytics.py`, `nfl_web/app.js`), stadium roof & weather flags (`nfl/environment.py::classify_roof`, `weather_flags`), 10-book market-consensus scanner (`nfl/consensus.py`), and free Kalshi `KXNFLGAME` integration (`nfl/prediction.py`).
- **Operations & hygiene:** Rotating error logs in `data/logs/nfl-server.log`, snapshot deduplication & `python -m nfl.storage --compact <db>` compaction, and optional hourly prospective review `launchd` scripts (`scripts/install_nfl_launchd.sh` / `scripts/uninstall_nfl_launchd.sh`, not installed automatically).

## Checks

```sh
python3 -m unittest discover -s tests -p 'test_nfl_*.py' -v
node --check nfl_web/app.js
```

Browser checks cover loading real games, player analysis, layout at desktop/phone sizes, and the local notebook. Test fixtures specifically cover missing data, pushes, source failures, ID matching, date cutoffs, and wrong-source-season handling.
