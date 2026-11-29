# NFL descriptive opportunity context

`nfl/opportunities.py` builds player/game and team/game context from existing local nflverse play-by-play and schedule caches. It makes no network requests and spends no data credits. This dataset is separate from the frozen V2 forecast and its prospective evaluation; it does not change a projection or claim a predictive edge.

## Build and query

From the project root:

```sh
python3 -m nfl.opportunities --season 2026
python3 -m unittest discover -s tests -p 'test_nfl_opportunities.py' -v
```

The default season is 2026. Inputs are `data/nfl-advanced/{season}-pbp.csv.gz` and `data/nfl-history/{season}-schedules.csv`. Output is `data/nfl-opportunities/{season}-opportunities.json`, with separate refresh health in `{season}-refresh-status.json`. A matching SHA-256 signature for the PBP bytes, schedule bytes and module code skips regeneration and preserves the derived artifact byte for byte. Missing, malformed or changing inputs preserve the previous artifact and return `meta.stale=true` with an error. A failed build without a previous artifact returns `meta.available=false`.

```python
from nfl.opportunities import OpportunityStore

store = OpportunityStore()  # optional directory, advanced_dir, history_dir
refresh = store.refresh(2026)  # {data, meta}; cached inputs only
context = store.player("00-0037239", 2026, before="2026-11-29", window=5)
```

`player()` requires an exact GSIS ID. `before` is an exclusive game-date cutoff; a timestamp is first converted to its America/New_York calendar date. Same-day games are excluded. `window` is 1–20, default 5. Returned `data` includes:

- `rows`: newest-first observed player/game records, including counts, team counts, per-game shares and the team's hit-or-sack contact proxy.
- `n_games`: number of observed games in this sample.
- `summary[field]`: `total`, per-game `mean`, and `games` with known values. An empty sample has null totals/means, not zero outcomes.
- `pooled_shares[field]`: summed player opportunities divided by summed identified team opportunities, plus numerator, denominator and known-game count. This is not an unweighted mean of per-game shares.
- `team_missingness` and `missing_id_warning`: missing identity/field-position context for the sampled team games.
- `notice` and `definitions`: sampling and metric caveats for display alongside the figures.

`meta` includes source paths and hashes, build and PBP fetch timestamps, the input signature and refresh health. Every query checks current source bytes and code against that signature, reads current source metadata, and marks the result stale for an upstream failure, unknown/older-than-six-hours fetch time, missing source, hash mismatch or failed derived build. `source_health`, `stale_reasons`, `checked_at` and `inputs_match_build` explain that result. Publication age is exposed separately from the six-hour **fetch** expiry; it is not proof that a provider has delivered every recent play. A successful same-content fetch advances the exposed fetch timestamp while preserving the artifact and its original build provenance in `sources`.

The stored `team_games` array contains team contact counts and rates, including dropbacks without an identified passer/scrambler. `player_games` contains only identified PBP participants. A missing player/game is unknown; no roster-based zero-target, zero-carry or DNP row is manufactured. Even a five-game sample can skip actual appearances with no recorded passing, receiving or rushing role. These means are per observed game, not necessarily per appearance.

## Definitions and filters

| Measure | Definition |
| --- | --- |
| Named targets | Non-sack `pass_attempt=1` with a valid `receiver_player_id`. Lateral recipients do not receive another target. |
| Carries | `rush_attempt=1` with a valid `rusher_player_id`, after the exclusions below. |
| Designed carries | Carries with both `qb_scramble=0` and `aborted_play=0`; a non-scramble proxy, not charted intended play calls. |
| Scramble carries | Non-aborted carries with `qb_scramble=1`. |
| Aborted carries | Carries with `aborted_play=1`, taking precedence over the scramble flag. |
| Unclassified carries | Neither flag combination establishes one of the preceding carry types. The four categories partition identified carries. |
| Red-zone / inside-five opportunities | Snap location `0 < yardline_100 <= 20` / `<= 5`. Counts include the carry categories separately. Unknown or invalid locations make affected game-level zone counts unknown. |
| Opportunity shares | Player count divided by the corresponding **identified** team opportunity count. A zero or unknown denominator returns null. Missing receiver IDs are not silently added to a target denominator. |
| Team contact proxy | A dropback with `qb_hit=1 OR sack=1`, counted once even when both flags equal one. The rate denominator includes only dropbacks with determinable contact status. `known_contact_events` counts observed events; `contact_events` is null when any dropback contact status is unknown. This is not a full pressure or hurry rate. |

The schedule must identify a regular-season game with a valid date no later than today and numeric scores for both teams. An undeleted PBP `END GAME` marker must match both schedule scores; populated scores alone are insufficient. The PBP game must match that schedule's season and teams. Eligible rows have `play_type` equal to `pass` or `run`; `play_type=no_play`, deleted plays, two-point conversions, spikes and kneels are excluded. Unknown exclusion flags fail closed. Valid credited plays with a penalty remain included. Repeated identical semantic play rows count once; conflicting duplicates for the same game/play ID are excluded rather than selected arbitrarily. Games lacking a matching completion marker stay absent until the cached sources reconcile, rather than entering as partial games.

Dropbacks use the explicit flag or a pass, sack or scramble indication. Scramble rows without a passer ID can use their exact rusher GSIS ID as the observed quarterback actor. Invalid/missing participant IDs are never matched by name or guessed. Pass attempts with no valid receiver are labeled **pass attempts without named receiver**; some can be throwaways, so they are not established missing targets. Unknown rushers are tracked separately. Identified-opportunity shares can still be incomplete when player IDs are missing.

Only observed passing, receiving or rushing roles create player/game rows. The cache cannot establish routes, coverage assignments, hurries, zero-touch appearances or official snap participation. Its counts do not replace official box-score statistics. Source revisions can change historical values; this cache is not a record of what was available before each historical kickoff and must not be treated as such in a backtest.

## Initial cached 2026 build

Built on 2026-11-28 from PBP fetched at `2026-11-28T15:45:56.456532+00:00`; the latest included game date was 2026-11-27. This is a build snapshot, not a continually updated claim.

| Coverage / count | Result |
| --- | ---: |
| Source PBP rows | 29,333 |
| Eligible scrimmage plays | 20,576 |
| Completed games / team-game rows / player-game rows | 168 / 336 / 3,280 |
| Named targets / pass attempts without named receiver | 10,547 / 442 |
| Identified carries / carries without named rusher | 8,780 / 0 |
| Designed / scramble / aborted / unclassified carries | 8,128 / 605 / 47 / 0 |
| Red-zone targets / inside-five targets | 1,406 / 262 |
| Red-zone carries / inside-five carries | 1,568 / 513 |
| Dropbacks / known-contact dropbacks / contact events | 12,401 / 12,401 / 1,936 |
| Conflicting duplicate plays | 0 |

PBP SHA-256: `1fbae3189051a2d5a106542367ea184cb1e1d0551df3e302af2e5ac7abe747a8`. The schedule and code hashes are preserved in the artifact. A second unchanged refresh was verified to skip regeneration and leave the artifact bytes unchanged.
