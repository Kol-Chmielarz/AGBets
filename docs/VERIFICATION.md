# First-version verification

Performed November 27, 2026, using the local Mac and current public data.

## Automated checks

41 NBA-focused unit and HTTP tests passed:

```sh
PYTHONPATH=tests python3 -m unittest test_analytics test_providers test_storage test_odds test_prediction test_nba_server -q
python3 -m py_compile server.py nba/*.py
node --check web/app.js
git diff --check
```

Coverage includes Eastern-date cutoffs, missing data/DNPs, split denominators, integer-line pushes, price math, scenario behavior, opponent scoring orientation, injury identities, insufficient future/postseason rest data, stale cache timestamps, secret omission, local HTTP input validation, watchlist CRUD, sportsbook event aliases, and exact Kalshi market identity/status matching.

## Live public-data checks

- ESPN returned 11 NBA games for November 27, 2026.
- Knicks roster and Jalen Brunson current-season logs loaded; 18 eligible appearances were available at retrieval.
- Knicks/Heat matchup returned ten completed games for each team, with scoring, margins, shooting, and rest context.
- Injury-feed athlete IDs absent from the raw data were recovered from player links; known-out defender labels were verified against the injury feed.
- Kalshi matched all 11 games to 22 active winner contracts; each had valid YES/NO asks at retrieval. This is a point-in-time availability check, not a guarantee of execution or continued availability.
- NBA's direct live CDN endpoint returned 403 during source research. The integration does not rely on that endpoint or bypass its restriction.

## Browser workflow checks

Chrome desktop and 390-pixel mobile viewport:

- Schedule, team selection, roster search and player research loaded actual API data.
- Prop inputs, historical game log, threes chart, splits, baseline and context rendered.
- Opponent 3P percentage displayed with the correct percentage scale.
- Watchlist save and removal worked; test bookmarks were removed afterward.
- Missing sportsbook key produced a useful setup message without fake prices.
- Hawks/Celtics Kalshi contracts rendered YES/NO asks, sizes, observation times and rules.
- No JavaScript errors were observed; mobile viewport had no page-level horizontal overflow.

Local screenshots are under `data/courtside-*.png` and excluded from Git.

## Not validated

No authenticated Odds API request was made because no API key was supplied. Its adapter was tested against fixtures and official documentation only. Actual Hard Rock Florida prop coverage still needs verification. No model backtest, calibration, prospective betting performance, live remaining-game model, or demonstrated wagering edge has been established. No wagers were placed. The app's collection runs on requests while it is in use; it is not a hosted continuous monitoring service.

## Historical model checks — November 27 follow-up

The later user-requested historical testing supersedes the earlier statement that no backtest exists. Collected 11,673 appearances from a historically selected 90-player cohort, compared eight fixed configurations, selected using 3,304 validation appearances, and tested the original plus selected challenger on 4,362 later appearances. The challenger did not meet the improvement/uncertainty requirement; the original remains active. Full results: [NBA-BACKTEST.md](NBA-BACKTEST.md).

70 NBA-focused tests passed after the modeling additions:

```sh
PYTHONPATH=tests python3 -m unittest test_analytics test_providers test_storage test_odds test_prediction test_nba_server test_nba_history test_nba_backtest test_nba_paper test_nba_registry -q
```

New checks cover cohort selection timing, historical season identity, whole-date prediction cutoffs, model/test isolation, integer and negative-binomial count probabilities, paired date-cluster uncertainty, repeated test exposure, code-change invalidation, promotion gates, actual receipt before tipoff, immutable forecasts and separate model-version metrics. Browser checks verified the real Model lab metrics, report access, paper count, explicit refresh and mobile layout with no JavaScript errors. Live Brunson research still returns the original model and 18 eligible regular-season appearances.

54 forecasts were recorded before November 27 tipoffs; none are graded yet. A daily 8 a.m. Eastern Codex chat automation is active under `daily-nba-model-review`. These additions do not establish betting profit, actual historical price availability, or a validated live betting model.


## November 27 contextual and broader-model extension

- 170 NBA-specific tests passed after the historical/contextual/game/broader-player changes. Four additional live-injury refresh tests passed; focused server/review checks also passed after integration.
- Real browser flows verified the new Model lab tables, game margin/total estimates, detailed pregame inputs and official report links. No JavaScript errors or horizontal overflow at390px.
- A live official-Out player lookup withheld both the active and experimental projections while preserving historical stats.
- Both SQLite prospective ledgers passed integrity_check. At verification, the player ledger held144 forecasts (54 original plus45 matched shadow/control pairs), and the game ledger held11 matched game pairs. All were still ungraded.
- The frozen three-point implementation fingerprint remained valid after the separate game and broader-universe work. No source/model promotion occurred.
- Official injury-index checks can encounter transient transport errors. The new refresh preserves the last published snapshot, records failure explicitly, and retries a transport failure at most once. It does not promise upstream latency or uninterrupted availability.

Screenshots: `data/courtside-expanded-model-lab.png`, `data/courtside-game-projections.png`, and `data/courtside-pregame-inputs.png`.

## November 28: rotation context and prospective integrity

- All 209 NBA tests passed after the rotation and ledger changes. NFL was outside this verification scope.
- Rotation context passed the live desktop/mobile flow, sample-count checks and unavailable-data rendering. Details: [NBA-ROTATION-CONTEXT.md](NBA-ROTATION-CONTEXT.md).
- First-night prospective grading has 39 matched player appearances and 11 games; existing forecasts/outcomes survived the integrity review unchanged. Details: [NBA-PROSPECTIVE-INTEGRITY.md](NBA-PROSPECTIVE-INTEGRITY.md).
- The local server was restarted and its health endpoint passed. The recurring review is active daily at 8 a.m. Eastern, matching the user’s selected schedule.
- Frozen 3PM and game artifacts remain intact; no model was promoted or tuned to interim results. Sportsbook odds still require the optional provider key.

## November 28: independent one-unit pick tracking

- All 231 NBA tests passed, including 21 pick-ledger tests. NFL was outside this verification scope.
- Recorded the three user-selected November 28 picks at corrected prices +100, −110 and −110, each risking one unit. All three were pending when verified; the actual parlay and cash amounts are excluded.
- Verified immutable selections/prices, concurrent duplicate prevention, signed spread settlement, overtime, pushes, missing/DNP handling, source freshness, exact game/player identities and audit records. Independent review found no remaining blocking issue.
- Restarted the local server and verified its health endpoint and pick API. The real browser showed exactly three pending picks; checking results preserved their IDs, lines and prices. No JavaScript errors or page overflow at 1440px desktop or 390px mobile.
- The existing daily 8 a.m. Eastern review now checks unresolved user picks, separately from model validation. Settled picks are not automatically rechecked for statistical corrections.
- Evidence: `tmp/nba-verification-20261128-picks.log`, `tmp/nba-picks-browser.json`, `tmp/nba-picks-desktop.png`, `tmp/nba-picks-mobile.png`. Rules: [NBA-PICK-TRACKER.md](NBA-PICK-TRACKER.md).
