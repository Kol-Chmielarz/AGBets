# NFL provider integration

Verified with actual JSON responses on November 27, 2026. The ESPN public feeds below require no key but are unofficial; availability is not a licensed SLA. Data can be delayed or revised. Fetch timestamps measure our retrieval, and report/bookmaker timestamps must be considered separately.

| Feature | Live probe | Cache TTL |
|---|---|---|
| Scores/schedule | `https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard` | 30 sec |
| Game, box score, play-by-play, weather, injuries | `/summary?event=401873083` returned Denver/Pittsburgh in progress | 30 sec |
| Team roster | `/teams/12/roster` | 15 min |
| Injury reports | `/injuries` with report date/status/comments | 3 min |
| News | `/news?limit=30` | 3 min |
| Team schedule | `/teams/12/schedule?season=2026` | 5 min |
| Team offense and defense allowed | `/teams/12/statistics?season=2026` | 15 min |
| Depth chart | `/teams/12/depthcharts` | 15 min |
| Player game logs | `https://site.web.api.espn.com/apis/common/v3/sports/football/nfl/athletes/3139477/gamelog?season=2025` | 5 min |

All `NFLProvider` methods return `{data, meta}`. Cache/network failures remain in `meta`; no statistics are fabricated. Game logs normalize by source stat names, because labels such as `YDS` appear multiple times for different categories. Missing numeric values remain null, and zero remains zero. Season type and completed status are retained. ESPN team-stat `results.opponent` contains allowed stats and is kept separate from the team's own offense.

Depth charts are personnel context. They do not identify the defender assigned on a particular snap or establish shadow coverage. Weather fields are kept as supplied; observation timestamps and wind units may be unavailable. The game's box score and recent plays stay available for live context, but the historical prop summaries are not a trained live probability model.

## Optional sportsbook prices

The Odds API adapter makes calls only when invoked. It accepts either `THE_ODDS_API_KEY` or `ODDS_API_KEY`; keys should be server-side environment variables. Set `ODDS_BOOKMAKERS` to a comma-separated list. The user's confirmed state is Florida, so the default is `hardrockbet_fl,hardrockbet,draftkings,bovada`. Florida and generic Hard Rock prices retain their distinct bookmaker identities. Exact bookmakers avoid fetching irrelevant regions. Provider coverage does not guarantee an individual market will be available.

`odds()` retrieves h2h, spreads, and totals. `odds_props(odds_event_id, market)` retrieves one selected market for one event. ESPN numeric event IDs and The Odds API 32-character event IDs are separate; the adapter rejects accidental cross-provider IDs. Bookmaker and market `last_update` fields are retained in raw odds events. No paid calls were validated without a supplied key.

API contract and supported market keys verified against [The Odds API v4 documentation](https://the-odds-api.com/liveapi/guides/v4/) and [market list](https://the-odds-api.com/sports-odds-data/betting-markets.html). Bookmaker coverage research is in the separate NFL source report. Exchange prices require their own contract/settlement semantics and are not interchangeable with sportsbook prices.

Provider tests cover duplicate stat-label normalization, missing versus zero values, schedule score shapes, true opponent-stat separation, unconfigured paid feeds, provider ID namespaces, explicit bookmakers, source-age propagation, and season mismatch warnings. Current live probes exercise all public adapter methods; they do not establish ongoing uptime or data accuracy.
