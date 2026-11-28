# NBA research and model roadmap

Scope: NBA only. Start with made-threes research, while collecting moneylines, spreads, totals, and additional props through the same event and player identities. Budget ceiling: $50/month. Primary sportsbook: Hard Rock Bet Florida.

## First useful research loop

1. Pick a date and game, then a player and proposed prop line.
2. Inspect recent and season minutes, three-point attempts, makes, and shooting percentage. Show sample sizes with last 5/10/20, home/away, and opponent splits.
3. Inspect injuries for both teams, recent role changes, rest, back-to-backs, and opponents' recent shooting allowed.
4. Treat plausible opposing defenders as candidates until lineup and matchup evidence supports more.
5. Compare the exact same line and side across available books, showing the source's update time and whether a quote is stale.
6. Save the question and its data snapshot so later evaluation can reproduce what was known at the time.

Current implementation status belongs in the project README. This document distinguishes the modeling work still required from research features; it is not a claim that all features below already exist.

## A transparent baseline

For threes, decompose expected output into:

```text
Expected made threes
  = expected minutes
  × expected three-point attempts per minute
  × expected three-point conversion rate
```

Estimate opportunity and accuracy separately. Recent minutes and shot volume can change because of a new starting role, teammate absence, injury, or rotation change. A shooting hot streak alone is weak evidence of a permanent skill change. Use shrinkage toward longer-history rates rather than treating a tiny sample as stable.

A simple count-distribution baseline can turn an expected value into illustrative over/under probabilities. It must remain labeled **unvalidated**. Poisson assumptions ignore variable minutes, overdispersion, correlated attempts, changing game scripts, and many player-specific effects. A current-season log lookup is not a trained or calibrated predictive model.

Handle integer lines explicitly: outcome equals line is a push under matching sportsbook rules. For a unit stake with decimal odds `d`, model EV is `P(win) × (d − 1) − P(loss)`, with pushes contributing zero. A comparison between the model probability and single-sided break-even probability is not a measured edge, and market hold removal requires both sides of the same line.

## Features in order of usefulness

| Stage | Features | Evidence and constraint |
| --- | --- | --- |
| Opportunity | Minutes distribution, starts, rotation role, attempts/minute, usage, touches, on/off with absent teammates | Avoid using full-season averages that include the target game; model probability of playing separately |
| Schedule | Rest days, back-to-backs, 3-in-4, travel distance/time zones, home/away, prior overtime | Use team schedule and venue, including postponed games; rest days mean calendar days without a game |
| Opponent | Pace, possessions, 3PA allowed per possession, corner/above-break shot mix, scheme, lineup availability | Per-game totals confound pace; recent team allowed stats are context, not player-specific matchup proof |
| Shooting | Catch-and-shoot vs pull-up, assisted share, dribbles, touch time, defender distance, shot locations | Requires richer tracking; validate coverage and lag before relying on it |
| Matchups | Historical defender shares, matchup seconds, likely lineup overlap, screen/switch behavior | Learn a distribution over candidates; low-possession defensive FG% is noisy |
| Game context | Spread, total, implied team score, blowout risk, projected pace, foul risk | Use market prices available at prediction time; do not inject closing prices into earlier predictions |
| Information | Official injury states, confirmed lineups, explicit minutes restrictions, sourced coach comments | Keep original timestamp, source URL, publication time, and observed time; label rumors separately |
| Market | Book-specific price, same-line price shopping, line movement, closing-line value, limits | Hard Rock Florida identity must match; prediction-market fees and settlement require separate normalization |

The richer shooting, tracking, matchup, and projected-lineup fields are documented in the [BALLDONTLIE NBA API](https://nba.balldontlie.io/). Play-by-play processing is another route to possession and lineup context: [PBP Stats](https://pbpstats.readthedocs.io/en/latest/). Their availability is a data-source option, not evidence that an individual feature improves predictions.

## Data to collect before claiming an advantage

Store immutable as-of snapshots rather than only overwriting a current cache:

```text
snapshot_id, observed_at_utc, source_updated_at_utc, source_name,
source_url_without_secrets, source_event_id, canonical_game_id,
canonical_player_id, market, period, line, side, price, bookmaker,
game_start_utc, injury_state, lineup_state, sample_cutoff_utc,
feature_version, model_version, prediction, raw_payload_hash
```

Store bookmaker market state and exchange size/fees when available. Maintain stable provider-ID mapping and version it when trades or corrected identities occur. Store corrections as new observations. A current cache helps performance; an append-only snapshot history supports research reproducibility. They are different things.

If the app is run on a laptop, collection pauses when the process stops or the machine sleeps. An always-on collector, monitored scheduler, and durable hosted database are future deployment work, not implied by opening a local browser page.

## Prevent misleading historical results

- All player and team features must use games completed before the target tip-off, excluding the target game itself.
- Old game views must not label today's injury list, current team roster, or recent news as historical pregame evidence.
- Separate regular season, postseason, preseason, and special competitions deliberately; account for differing sample sizes and rotations.
- Resolve DNP, inactive, did-not-dress, games with very short injury exits, overtime, voids, pushes, and corrections using explicit rules.
- Exclude missing stats from denominators rather than converting absence to zero. Verify both minutes and participation semantics.
- Preserve what was actually obtainable before prediction time. A historical vendor endpoint fetched today may contain later corrections or information that was not then published.
- Align market timestamps with data timestamps; do not use the most favorable price from a period without demonstrating it was obtainable at the decision time.

## Evaluation gates

1. **Data audit:** verify IDs, dates, participation, schema drift, duplicate games, missingness, and source freshness against sampled original records.
2. **Rolling time split:** train on earlier dates, tune on a later validation period, and evaluate once on an untouched subsequent period. Avoid random splitting of overlapping player-game windows.
3. **Baselines:** compare with season averages, recent opportunity-based projections, and same-time no-vig market probability where both sides exist.
4. **Accuracy and calibration:** evaluate count MAE, predictive intervals, log loss/Brier score, and calibration by probability bin, player role, line, season phase, and sample size.
5. **Market realism:** include hold, fees, slippage, rejected or stale quotes, limits, push/void rules, and the actual price at the prediction time.
6. **Economic results:** report closing-line value, returns with uncertainty, sample size, drawdowns, and clustered outcomes; account for correlated props within games and players.
7. **Prospective paper run:** freeze a model version and record predictions before tip-off over a substantial new sample. Repeatedly trying many filters and reporting only winners is not validation.

Use abstention when inputs are stale, a lineup is unresolved, the sample is too small, or a player is returning under uncertain minutes. Do not turn an uncertain minutes input into a highly precise probability label.

## Expansion sequence

1. Finish reliable 3PM research and exact-book line comparison.
2. Add points, rebounds, assists, and combination props with market-specific opportunity models. Rebounds need rebound chances; assists need passing opportunities; points need shot and free-throw volume.
3. Add team possession/efficiency models for totals and spreads, and a calibrated game-outcome model for moneylines.
4. Add injury scenarios and lineup-conditioned simulations; integrate actual historical matchup evidence.
5. Add direct exchange price/depth/fee adapters and comparable settlement metadata.
6. Add low-latency live modeling only after reliable live state, possession/clock, substitutions, fouls, injury events, market suspension, and end-to-end latency are measured.

Live odds refresh is not the same as a live betting model. A pregame projection should not silently become an in-play recommendation after the game starts.

## Purchase decision

First test The Odds API with its free key against Hard Rock Florida and the other selected sources. If coverage is adequate, the verified $30/month plan is the simplest first paid step. Keep the remaining budget available until the app demonstrates a real data gap. See [DATA-SOURCES.md](DATA-SOURCES.md) for verified plans, exact book keys, quota estimates, and unresolved coverage.
