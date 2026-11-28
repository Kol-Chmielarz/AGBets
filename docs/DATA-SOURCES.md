# NBA data sources and purchase plan

Verified against provider documentation on **November 27, 2026**. User preferences: **up to $50/month**, **Hard Rock Bet Florida first**, then comparisons with DraftKings, Bovada, Kalshi, and Polymarket; NBA player props, moneylines, spreads, and totals.

## Recommended first setup

Keep the app's free public ESPN data for games, player logs, injuries, rosters, and news. The implemented native Kalshi adapter also supplies free, read-only NBA game-winner contract snapshots without credentials. Use **The Odds API 20K plan at $30/month** as the first paid connection if its trial confirms coverage for the user's actual Hard Rock Florida markets. Its published plan includes all bookmakers and betting markets plus historical odds. A free key includes 500 monthly credits, enough for a coverage check rather than continuous monitoring. No subscription has been purchased. [Official plans](https://the-odds-api.com/)

Add **BALLDONTLIE NBA ALL-STAR at $9.99/month** only if a structured second source for player stats and injuries improves the observed coverage. Combined list cost: **$39.99/month**, before any applicable tax. Its free tier has teams, players, and games but does **not** include game player stats or injuries. [Official tier table](https://nba.balldontlie.io/#account-tiers)

An alternative is **BALLDONTLIE NBA GOAT at $39.99/month**: it includes advanced tracking, matchup history, lineups, and odds. This is appealing for model features, but exact **Hard Rock Florida** odds coverage was not confirmed from its documentation. Do not substitute a generic Hard Rock quote for Florida. Buying GOAT plus the $30 odds plan would exceed the budget. [Official NBA documentation](https://nba.balldontlie.io/)

## Source map

| Source | Best use | Access and limits | Status in this investigation |
| --- | --- | --- | --- |
| ESPN public JSON | Games, player logs, rosters, injury context, news, recent team box scores | No key for the endpoints used; unofficial integration without a contractual freshness guarantee | Working-data provider for the local app; parse defensively and cache |
| NBA injury reports | Original published participation status and injury reason | Public PDF reports; publication time is essential | Official page verified; PDF ingestion is a separate enhancement |
| NBA.com through `nba_api` | Detailed statistics, shot charts, tracking, historical matchups, live feeds | Community client, no API key; upstream availability can vary | Documentation verified; direct NBA live-scoreboard probe returned **403** here |
| The Odds API | Book comparison, lines, props, historical price snapshots | API key, usage credits; selective market availability | Documentation verified; authenticated responses still require the user's key |
| BALLDONTLIE | Structured stats, injuries, tracking, projections, matchup history | API key; paid features vary by tier | Documentation verified; authenticated quality/latency not tested |
| Kalshi public API | Native NBA game-winner asks, displayed size, and market rules | Public read endpoints need no key; 60-second app cache | Native adapter implemented; **11/11 games and 22 contracts** matched in the Nov. 27 live check |
| Polymarket US public API | US-specific contracts, books, prices, sports/event metadata | Public reading does not require an API key | Official documentation verified; native adapter not yet validated |
| PBP Stats | Possession and lineup analysis from play-by-play | Open-source parser; upstream play-by-play coverage and corrections matter | Documentation verified; later modeling integration |

Primary references: [NBA injury reports](https://www.nba.com/players/injury-report), [`nba_api` repository](https://github.com/swar/nba_api), [Odds API documentation](https://the-odds-api.com/liveapi/guides/v4/), [BALLDONTLIE documentation](https://nba.balldontlie.io/), [Kalshi public-data guide](https://docs.kalshi.com/getting_started/quick_start_market_data), [Polymarket US API](https://docs.polymarket.us/api-reference/introduction), [PBP Stats documentation](https://pbpstats.readthedocs.io/en/latest/).

## Exact book identities matter

| User-facing source | The Odds API key | Region | Interpretation |
| --- | --- | --- | --- |
| Hard Rock Bet **Florida** | `hardrockbet_fl` | `us2` | Primary comparison source |
| Hard Rock Bet generic | `hardrockbet` | `us2` | Indiana feed; do not silently use for Florida |
| DraftKings | `draftkings` | `us` | Sportsbook quote |
| Bovada | `bovada` | `us` | Sportsbook quote |
| Kalshi | `kalshi` | `us_ex` | Event-contract quote |
| Polymarket US | `polymarket_us` | `us_ex` | US exchange; distinct from international Polymarket |
| Polymarket international | `polymarket` | `us_ex` | Distinct market and settlement system |

These identifiers are documented, but a listed book does not guarantee that a particular game, player, or market will have a quote. Missing quotes should be shown as unavailable. [Official bookmaker list](https://the-odds-api.com/sports-odds-data/bookmaker-apis.html)

Use an explicit list of up to ten books to avoid paying separately for `us`, `us2`, and `us_ex`. The API treats each group of ten requested bookmakers as one region equivalent, and `bookmakers` takes precedence over `regions`. [Quota documentation](https://the-odds-api.com/liveapi/guides/v4/#get-odds)

## Odds API implementation contract

Keep the key on the server. The documented `x-api-key` header avoids putting a credential in URLs, logs, and browser history. IDs from ESPN and this vendor are different: match event identity using normalized home/away teams and start time, and reject ambiguous matches.

```text
GET https://api.the-odds-api.com/v4/sports/basketball_nba/events

GET https://api.the-odds-api.com/v4/sports/basketball_nba/odds
  ?bookmakers=hardrockbet_fl,draftkings,bovada,kalshi,polymarket_us
  &markets=h2h,spreads,totals
  &oddsFormat=american
  &dateFormat=iso

GET https://api.the-odds-api.com/v4/sports/basketball_nba/events/{eventId}/odds
  ?bookmakers=hardrockbet_fl,draftkings,bovada,kalshi,polymarket_us
  &markets=player_threes
  &oddsFormat=american
  &dateFormat=iso
```

The event endpoint returns one event. Read `bookmakers[].markets[].last_update`; outcome fields include `name` (Over/Under), `description` (player name), `point` (line), and `price`. The general odds endpoint returns an event list. Full schemas: [API reference](https://the-odds-api.com/liveapi/guides/v4/). `player_threes` is the documented made-threes market: [market keys](https://the-odds-api.com/sports-odds-data/betting-markets.html).

Store `x-requests-remaining`, `x-requests-used`, and `x-requests-last`. Event listing is quota-free. For event odds, credit cost is returned unique markets times regions; empty data is free. A small number of requested markets makes both usage and missing coverage easier to inspect. Historical requests cost more and require a paid plan. [Quota and history rules](https://the-odds-api.com/liveapi/guides/v4/)

### An example within 20,000 monthly credits

This is an engineering estimate, not a vendor promise:

| Polling pattern | Estimated credits over 30 days |
| --- | ---: |
| All NBA moneylines, spreads, totals every five minutes for six hours daily; up to ten explicit books | 6,480 |
| Threes for eight selected events every five minutes for two hours daily; one prop market | 5,760 |
| Total before retries, manual refreshes, historical requests, or more prop markets | **12,240** |

The second row at one-minute polling instead costs 28,800 by itself. Cache requests, refresh the user's active selection, stop polling hidden tabs, and retain a quota reserve. Polling an event's threes returns all available players in that market; do not issue one identical request per player.

## Freshness is a measured property

The Odds API documents **60-second updates for additional markets**, including props, before and during play. Featured markets list 60 seconds pregame and 40 seconds in play. These are provider refresh intervals, not guaranteed end-to-end execution latency. Local polling can add further delay. [Published update intervals](https://the-odds-api.com/sports-odds-data/update-intervals.html)

Every screen and snapshot should distinguish:

- **Observed at:** when this app fetched the response.
- **Source updated at:** the provider's timestamp, when present.
- **Applies to:** the actual game/date and market.
- **Stale or unknown:** expired cache, stopped timestamps, unavailable provider, missing source timestamp, or incomplete sample.

A recently fetched cached or old upstream response is not automatically current. When a market closes or is suspended, an old quote must not keep appearing as the best actionable price.

## Injuries and lineups

The NBA says reports are updated throughout the day. Teams generally submit the preceding-day status by 5 p.m. local time; second-game back-to-back reports are due by 1 p.m. on game day. Additional game-day windows apply. A blank report or a player missing from an unofficial feed does not establish health or availability. Preserve report publication times and the exact participation label. [NBA reporting requirements](https://www.nba.com/players/injury-report)

BALLDONTLIE's GOAT projections distinguish `expected` and `confirmed`, expose `updated_at`, and stop changing at the scheduled start or earlier live status. An expected lineup can remain expected after tip-off. Its actual-lineup endpoint serves a different purpose. [Projected lineup semantics](https://nba.balldontlie.io/#projected-lineups)

## Defender and shooting features

Historical matchup data can help estimate possible assignments, but cannot identify a future guaranteed defender. Switching, cross-matching, zones, substitutions, and availability change the matchup. The first app should label opposing roster candidates explicitly and avoid inventing assignment probabilities.

For later ingestion, BALLDONTLIE documents `/nba/v1/matchups`, per-game tracking including catch-and-shoot/pull-up categories, shot defense, and shooting splits by defender distance. Require enough matchup time/possessions before interpreting results. These endpoints are GOAT features. [Matchups and tracking](https://nba.balldontlie.io/#matchups)

## Prediction markets require separate comparisons

Kalshi public market data is available at `https://external-api.kalshi.com/trade-api/v2`. The native adapter in `nba/prediction.py` queries `KXNBAGAME` contracts for an exact matchup and Eastern game date, without credentials. It reads YES and NO asks from the dollar-denominated fields and exposes displayed size, rules, and the original market link. It withholds stale, closed, suspended, or ambiguous quotes and never substitutes a last trade for an ask. Requests use a 60-second cache and bounded pagination. [Kalshi market-data guide](https://docs.kalshi.com/getting_started/quick_start_market_data), [market response fields](https://docs.kalshi.com/api-reference/market/get-markets)

The feed's `updated_time` describes its market record; it was several days old even while quote prices and displayed sizes changed during live verification. The adapter therefore exposes quote `updatedAt` as unknown, preserves `marketUpdatedAt` separately, and shows `observedAt` as the retrieval time. These are game-winner contracts, not player props or fee-adjusted sportsbook equivalents.

### Live Kalshi matching check

On **November 27, 2026**, a bounded read-only integration checked all **11 games** returned by ESPN for that date. All **11 exact matchups** returned **two active contracts each**, for **22 matched contracts**. Every returned contract had valid YES and NO ask prices at retrieval. The check included provider-code differences such as NY/NYK, GS/GSW, NO/NOP, SA/SAS, UTAH/UTA, and LA Clippers/LAC. No mapping corrections were needed. This confirms that day's matching and response parsing; it does not guarantee later market availability, execution, or quote latency.

Polymarket US has its own public market-data API and differs from Polymarket international. The international documentation exposes market-specific fees, operational state, and clarifications. Use the exact product's rules, fees, order book, and settlement terms. [US API](https://docs.polymarket.us/api-reference/introduction), [international market details](https://docs.polymarket.com/market-data/market-details)

Only rank contracts alongside sportsbook bets after matching outcome, line, overtime treatment, participation/void rules, postponement treatment, and settlement source. Include fees and slippage. Until those are verified, label prediction-market prices as reference quotes and keep them outside automatic best-price claims.

## Still to verify with credentials and actual usage

1. Coverage and update behavior for Hard Rock Florida NBA props on the user's dates.
2. Whether quotes shown by each vendor match the user's actual app offer and limits.
3. Real timestamp lag, outages, corrections, and quota costs over several game days.
4. Accuracy of player/event mappings across providers, trades, and similarly named players.
5. Kalshi fees, full order-book depth, and comparable settlement handling before execution-quality comparison; native Polymarket ingestion remains unimplemented.
6. Official historical injury snapshots are implemented in `nba/injury_history.py` (477 parsed reports as of November 27, 2026). Printed publication timestamps govern joins; missing/not-submitted reports remain unknown. Historical confirmed lineup snapshots and original server first-publication times still need verification. See [NBA-INJURY-DATA.md](NBA-INJURY-DATA.md).

The app is a research foundation. No source selection, dashboard hit rate, or unvalidated projection establishes a betting advantage.
