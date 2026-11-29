# NFL modeling roadmap

This first version is a research workspace. It compares historical game logs with the line you enter and shows source freshness. It does not yet estimate a calibrated win probability, recommend a stake, or demonstrate a profitable edge.

## What the current calculations mean

- Player averages, medians, sample standard deviations, recent windows, and streaks use available completed player games. An explicit DNP or unfinished game is excluded. A missing statistic is not converted to zero. A reported zero remains a zero.
- Last five and last ten mean the latest five or ten **valid dated observations**, not the team's last five or ten scheduled games. Missing observations can therefore make the sample span a longer period.
- `season` summarizes every valid input row. Feed one season, and choose regular season versus postseason deliberately. Undated observations remain in the full sample but cannot establish recent order.
- Over, under, and push counts compare every past performance with the **current entered line**. They are not historical bet results. Pushes are reported separately. The settled hit rate excludes pushes; the raw hit rate includes them in its denominator.
- A streak is a consecutive sequence in the available dated sample, ordered newest first. Pushes break an over/under streak. Streaks do not establish a causal or repeatable advantage.
- The Wilson interval quantifies sampling uncertainty for the observed settled hit frequency. NFL games are not identical independent trials; the interval is not a calibrated interval for the next game.
- American odds imply a break-even probability conditional on a non-push outcome. A two-sided proportional no-vig calculation requires prices from the same book, line, market, and observation time. It is a market reference, not the model's probability.
- Spread analysis applies a signed spread from the selected team's perspective. A favorite laying three uses `-3`; an underdog receiving three uses `+3`. Historical margins compared with that line are not true historical ATS results.
- The anytime-TD proxy counts rushing/receiving scores and excludes passing touchdowns. It does not cover return/fumble touchdowns or all bookmaker settlement rules; verify the precise market.

## NFL context to collect

NFL usage is driven by snaps, routes, dropbacks, attempts, carries, targets, and red-zone opportunities. Playing minutes and back-to-back game counts are poor substitutes. Use calendar days between games, elapsed hours between kickoffs, short-week preparation, bye weeks, travel, time-zone changes, and international games.

| Area | Features to preserve | Main limitation |
|---|---|---|
| Quarterback | Dropbacks, attempts, completion rate, depth of target, pressure, sacks, scrambles, designed runs, opponent pass rush and coverage | Completion rate and yards depend on scheme, pressure, weather, and receiver availability |
| Running back | Snap share, carry share, routes, targets, short-yardage role, red-zone role, offensive-line availability | Role changes can invalidate a season average quickly |
| Receiver/tight end | Route participation, targets per route, target share, air yards, alignment, red-zone targets | Targets and snaps do not establish route-level opportunities |
| Opposing defense | Pass/rush efficiency, success rate, pressure, explosive plays allowed, coverage scheme, position usage allowed | Raw totals depend on opponent strength, pace, and game script |
| Expected matchup | Outside/slot alignment, coverage shell, man/zone rates, defender availability, likely rotation | A roster/depth chart does not prove which defender will cover a receiver |
| Health | Injury report designation, practice participation, timestamps, official inactive list, role replacement | Questionable does not mean a fixed probability of playing; reports can change |
| Schedule | Rest, venue, travel, time zones, bye week, divisional rematch | Rest alone is not an actionable betting signal |
| Weather | Stadium coordinates, roof status, wind, precipitation, temperature, forecast issuance time | Outdoor forecasts do not describe conditions under a closed roof |
| Market | Sportsbook, line, side, price, market ID, bookmaker timestamp, observation time, suspension | A stale line may no longer be bettable; books have distinct settlement rules |

Treat individual defensive assignments as probabilistic until a source supplies reliable alignment/coverage data. Show the source and whether the matchup is reported, inferred, or unavailable. Do not label a depth-chart cornerback as the guaranteed defender.

## Build the training dataset without future information

1. Preserve immutable raw responses and normalized snapshots with both source timestamps and local fetch timestamps. Store event/player/team IDs, season type, venue, and provider identifiers. Never put credentials in saved URLs or logs.
2. Choose decision horizons: for example, 24 hours before kickoff, 90 minutes before kickoff, and a separate in-game model. Join only information known at each decision time. Keep injury-report publication times, inactive-list publication times, forecast issuance times, and sportsbook observation times.
3. Separate training features from labels. Final stats, final injuries, closing lines, corrected stats published later, and future opponent rankings must not appear in pregame features. Rolling team and opponent statistics must end before the forecasted game.
4. Keep skipped, voided, pushed, unavailable, and suspended markets. Preserve the actual playable line and price; do not select a retrospectively favorable line. Account for different book settlement rules and stat corrections.
5. Build identity mappings and validate duplicates, missingness, season boundaries, postseason, traded players, team abbreviations, postponed games, and overtime. Report data coverage by season, market, and sportsbook.

## Model progression

Start with a transparent baseline: a market-implied reference where both sides are available, then player usage and efficiency models. Model pass attempts before completions, carries before rushing yards, routes/targets before catches and receiving yards. Let uncertainty in workload flow through to the outcome distribution. Use opponent-adjusted, recency-weighted features with shrinkage toward stable priors when samples are small.

Condition on anticipated team possessions, play volume, pace, score distribution, and role. Explain how an injury changes usage rather than assigning an arbitrary injury bonus. Keep pregame and in-game models separate; in-game models require synchronized score, clock, possession, play state, and current market snapshots. Public endpoint polling alone does not establish a low-latency trading feed.

Correlations matter: quarterback passing and receiver yards, opponent scoring and pass volume, and teammates competing for targets. A same-game parlay cannot be priced by multiplying marginal probabilities as if the legs were independent.

## Validation before calling anything an edge

- Use chronological walk-forward evaluation. Train only on earlier weeks/seasons, tune on subsequent held-out blocks, and reserve a final untouched period. Do not randomly split correlated player games from the same event across train and test.
- Compare out-of-sample proper scoring rules (log loss and Brier score), calibration curves, and probability bands with the market reference and simple baselines. Report results by market, confidence range, sample size, and time horizon.
- Evaluate betting results only at recorded, actually available odds. Include pushes, voids, bookmaker margin, data delay, line movement, and execution limits. Report return on stake with uncertainty, drawdowns, turnover, and number of bets; a short winning streak is insufficient evidence.
- Track closing-line value separately as a diagnostic. Closing prices are an evaluation reference, never a feature leaked into an earlier prediction. CLV alone does not prove profitability.
- Prevent repeated experimentation from manufacturing apparent performance. Record model versions, feature sets, selection rules, and all tested hypotheses. Recheck performance after source/schema changes and role changes.
- Before using model probabilities in an interface, publish a model card with training period, final test period, live-monitoring performance, known missing feeds, supported markets, calibration, and data freshness requirements.

## Source expansion priorities

First secure dependable upcoming-game, game-log, injury/inactive, and current-line data. Then add snap/route participation and historical play-by-play. Next add richer pressure/coverage/alignment data where a license permits its use. Historical line and injury snapshots are necessary for honest backtesting and are often more valuable than another unvalidated feature. Paid feeds should be chosen after their coverage, update cadence, historical availability, license, and monthly cost are confirmed.
