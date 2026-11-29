# NFL data sources and integration decisions

Verified on November 27, 2026. This is an NFL research stack for a personal local app, with a data budget of up to $50/month, mainly pregame research and some live research. Hard Rock Bet is the main book; DraftKings, Bovada, Kalshi, and Polymarket are also relevant. No subscriptions were purchased.

## Recommended starting stack

| Layer | Source | Role | Limitation |
| --- | --- | --- | --- |
| Current games, box scores, injuries and news | ESPN public JSON feeds | Free first version with local caching and explicit timestamps | Undocumented endpoints; no verified service guarantee or contractual latency. Missing data must remain missing. |
| Player usage and historical features | nflverse downloads | Snap counts, target/rush shares, schedules, verified missing outcomes, positional defense, EPA and Next Gen tracking | Different datasets refresh on different schedules; most are unsuitable for in-play decisions. |
| Sportsbook lines | Manual entry first; optional The Odds API | Hard Rock plus comparison books | Requires a key; market availability varies by event and book. |
| Current game weather | ESPN game summary and Open-Meteo | Kickoff-hour wind, gusts, temperature and precipitation; hourly pregame archives | Venue-city approximation, not an exact stadium or roof observation. |
| Forecast verification | ESPN summary + local immutable journal | Fresh pregame status, kickoff and team identity checks; verified final outcomes | Unofficial source; mismatches or stale confirmations withhold a new prospective record. |
| Coverage, pass protection and charting | Future PFF Pro API integration | Richer opponent and player features | Requires an eligible paid subscription; actual price and field coverage must be checked before choosing it. |

## Book coverage and the $50 budget

The Odds API's official pricing page currently lists **$30/month for 20,000 credits**, including all betting markets and historical data. Its next published tier is $59/month. The $30 tier is the candidate within this budget; buying it is separate from building the integration. [Official plans](https://the-odds-api.com/)

The provider lists these keys. Listing a book does not guarantee every NFL prop appears for that book.

| User's venue | API key | Region | Detail |
| --- | --- | --- | --- |
| Hard Rock Bet | `hardrockbet` | `us2` | Indiana feed; provider says several states currently share its odds |
| Hard Rock Florida | `hardrockbet_fl` | `us2` | State-specific feed |
| Hard Rock Arizona | `hardrockbet_az` | `us2` | State-specific feed |
| Hard Rock Ohio | `hardrockbet_oh` | `us2` | State-specific feed |
| DraftKings | `draftkings` | `us` | Sportsbook |
| Bovada | `bovada` | `us` | Sportsbook |
| Kalshi | `kalshi` | `us_ex` | Prediction exchange |
| Polymarket | `polymarket`, `polymarket_us` | `us_ex` | Distinct venue keys; preserve which venue supplied a quote |

Use the user's actual Hard Rock state when selecting a feed. Do not silently substitute one state's price for another. [Official bookmaker list](https://the-odds-api.com/sports-odds-data/bookmaker-apis.html)

Request explicit bookmakers: up to ten selected books count as one region for quota, even across regions. Current odds requests generally cost returned markets × region equivalents. Player props use the event-specific odds endpoint. Historical event odds cost ten times the market/region combination; prop snapshots begin in May 2023 and use five-minute intervals. Inspect response usage headers instead of assuming every call has the same cost. [API reference](https://the-odds-api.com/liveapi/guides/v4/)

Illustrative budget, not measured usage: 4 watched games × 4 markets × 12 refreshes/hour × 3 hours = **576 credits per session** with up to ten selected books. Sixteen such sessions use 9,216 credits before other requests. Polling 16 games × 8 markets every minute for 8 hours would use 61,440 credits in one day. This is why selected-game refreshes and caching matter.

The provider publishes 60-second pregame and 40-second in-play intervals for featured markets; props/additional markets use 60 seconds. Exchange intervals are 20 seconds pregame and 10 seconds in play. These are provider update intervals, not a guarantee that the displayed quote remains available at execution. [Update intervals](https://the-odds-api.com/sports-odds-data/update-intervals.html)

Initial prop keys include `player_pass_completions`, `player_pass_attempts`, `player_pass_yds`, `player_pass_tds`, `player_rush_yds`, `player_rush_attempts`, `player_receptions`, and `player_reception_yds`. Game markets are `h2h`, `spreads`, and `totals`. Query available markets before assuming a requested prop exists. [Market catalog](https://the-odds-api.com/sports-odds-data/betting-markets.html)

## nflverse: actual 2026 availability checked

Direct downloads succeeded on November 27, 2026; this is not inferred from a historical documentation example. The first implemented download contains stats, snaps, rosters and schedules. The injury and depth-chart files below were probed for research, but are not part of the history downloader.

| Dataset | Observed content | Source Last-Modified (UTC) | Download |
| --- | --- | --- | --- |
| Schedule | 272 games for 2026; 167 with final scores, through November 26 | Nov 27 20:16 | [games.csv](https://github.com/nflverse/nflverse-data/releases/download/schedules/games.csv) |
| Weekly player stats | 11,612 rows; week 12 included; about 5 MB | Nov 27 19:04 | [2026 player stats](https://github.com/nflverse/nflverse-data/releases/download/stats_player/stats_player_week_2026.csv) |
| Snap counts | 15,589 rows; week 12 included | Nov 27 12:01 | [2026 snaps](https://github.com/nflverse/nflverse-data/releases/download/snap_counts/snap_counts_2026.csv) |
| Rosters and player IDs | 3,083 rows; ESPN, GSIS and PFR IDs present | Nov 27 17:27 | [2026 rosters](https://github.com/nflverse/nflverse-data/releases/download/rosters/roster_2026.csv) |
| Injuries | 3,824 rows; week 12 included | Nov 27 17:24 | [2026 injuries](https://github.com/nflverse/nflverse-data/releases/download/injuries/injuries_2026.csv) |
| Depth chart history | Approximately 81 MB of timestamped snapshots | Nov 27 17:24 | [2026 depth charts](https://github.com/nflverse/nflverse-data/releases/download/depth_charts/depth_charts_2026.csv) |

The documentation's refresh schedules differ by dataset: schedules every five minutes; player/team stats and play-by-play mainly after game days; snaps four times daily; rosters, depth charts and injuries daily. Weekly Next Gen Stats refresh overnight subject to upstream availability. Depth charts after 2024 use timestamps instead of week labels. FTN participation data from 2023 onward arrives only after the postseason, so it cannot supply current in-season defender assignments. [nflverse update schedule](https://nflreadr.nflverse.com/articles/nflverse_data_schedule.html)

An old report that 2025 injuries returned 404 is not evidence that current injuries are unavailable. Current files were tested directly. Latest source modification, local retrieval time and latest included game/week are separate concepts; all should be kept.

The history downloader uses the roster's ESPN → GSIS mapping for player stats and GSIS → PFR mapping for snaps. If the ESPN mapping is absent, only a unique exact normalized name plus team can match. Ambiguous identity is withheld. Unknown values remain null; no-appearance games are not invented. Raw depth-chart history is large enough to deserve a scheduled preprocessing job, not a synchronous page request.

When a game cutoff is supplied, historical rows and usage summaries include only games before its Eastern calendar date. Same-day and undated games are conservatively excluded. This avoids including the selected game's result, but the downloaded source can still contain later stat corrections; it is not a true archived pregame dataset. Dataset metadata preserves retrieval time, upstream Last-Modified time and both ages separately.

Most nflverse datasets use CC BY 4.0, while FTN data has a different share-alike license. Preserve dataset attribution and check individual licenses when adding sources. Python users can use the maintained `nflreadpy` package instead of implementing CSV fetching for future analysis pipelines. [nflreadpy repository and data licensing](https://github.com/nflverse/nflreadpy)

## Other verified API routes

**SportsDataIO:** its paid League API covers live games, stats, injuries, depth charts and betting data through a commercial agreement. The self-serve Discovery Lab product explicitly supplies next-day delayed data, so it does not meet this tool's live requirement. Do not assume a free trial or hobby tier provides production live numbers. [Product distinctions](https://sportsdata.io/developers) Injury/depth-chart sync every five minutes is recommended in its operational guidance. [Refresh guidance](https://sportsdata.io/help/refresh-rates-feeds-and-timing)

**Sportradar:** NFL v7 documents real-time game data, depth charts, weekly injuries and detailed statistics. Push feeds can stream game events/stat updates; recovery needs a REST fallback. This is a future licensed option if measured latency and stronger operational guarantees become essential, not an assumed $50 fit. [NFL overview](https://developer.sportradar.com/football/reference/nfl-overview), [Push guidance](https://developer.sportradar.com/football/docs/nfl-ig-push)

**PFF:** a current documented Developer API exposes player grades and Premium Stats Pro data. It requires paid PFF Pro; PFF+ and Pro trials do not qualify. Public documentation makes field review possible before purchase. Access and personal-use restrictions are defined in its terms; no paid page scraping is needed. The Pro price was not verified in this session. [Developer API](https://developer.pff.com), [Entitlement details](https://developer.pff.com/guide/login), [Usage terms](https://www.pff.com/terms)

**Open-Meteo:** no-key noncommercial access provides up to a 16-day forecast with weather variables including wind and precipitation. Free service has rate limits and no uptime guarantee. Cache forecasts, use actual stadium coordinates, retain forecast retrieval time, and confirm roof status separately. For backtests use the forecast that existed before kickoff, not later observed weather. [Forecast documentation](https://open-meteo.com/en/docs), [Service plans](https://open-meteo.com/en/pricing)

**Prediction markets:** Kalshi documents unauthenticated market and order-book REST data. Its binary order book contains YES/NO bids; complementary asks must be derived correctly. Direct API integration is a later read-only enhancement. Polymarket also publishes market discovery and order-book interfaces. Preserve contract text, outcome, fees, bid/ask, depth and settlement rules when comparing these with sportsbook lines; a displayed probability alone is not an executable equivalent. [Kalshi public market data](https://docs.kalshi.com/getting_started/quick_start_market_data), [Kalshi order books](https://docs.kalshi.com/getting_started/orderbook_responses), [Polymarket market discovery](https://docs.polymarket.com/market-data/discover-markets)

## What this first version must not infer

NFL usage is better represented by snaps, routes, dropbacks, targets and carries than by minutes. Short rest, bye weeks and travel are useful schedule features; NBA-style back-to-backs should not be copied blindly. A cornerback roster is not a confirmed assignment: motion, zone/man coverage, slot/outside alignment, safety help and injuries change matchups. Show these as coverage gaps until charted data is integrated. Recent streaks and historical hit rates describe a sample; a profitable edge requires point-in-time out-of-sample testing against actual available lines and prices.

## Implemented enrichment and future evidence

`nfl/advanced.py` ingests full play-by-play and unsharded Next Gen Stats releases for earlier-game context. Spikes, kneels, no-plays and two-point conversions are excluded from normal scrimmage rates. Unchanged raw/schedule/aggregation inputs keep the same derived snapshot. Positional defense uses recorded QB/RB/WR/TE totals; partial totals stay unknown.

`nfl/live_context.py` records current pregame status and kickoff weather before future games. Open-Meteo supports country/state-aware location lookup; a unique populated place may be distinguished from an identically named neighborhood using GeoNames feature codes. If ambiguity remains, weather is withheld. [Geocoding API](https://open-meteo.com/en/docs/geocoding-api), [GeoNames feature definitions](https://www.geonames.org/export/codes.html).

`python3 -m nfl.review --refresh` refreshes free sources, confirms future fixtures, saves paired forecasts, and grades explicit completed results. Source refresh failures are recorded; paid odds are excluded. See `docs/nfl-prospective-protocol.md` for the fixed future comparison.
