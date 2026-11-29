# Missing NFL player outcomes: verified repair

Implemented November 27, 2026. The original nflverse downloads remain unchanged. A separate `data/nfl-reconciliation/overlay.json` supplies outcomes that another source explicitly reports.

## Verified results

| Season | Mapped missing offensive appearances | Verified outcomes added | WR/TE outcomes added | Mapped cases still unresolved | Positive-snap cases without unique player mapping |
|---|---:|---:|---:|---:|---:|
| 2024 | 877 | 871 | 735 | 6 | 14 |
| 2025 | 767 | 767 | 643 | 0 | 13 |
| 2026 through Nov 26 | 488 | 487 | 397 | 1 | 13 |

**2,125 verified outcomes were added, including 1,775 receiver/tight-end appearances.** Most explicitly report zero production; these are observed zeros, not inferred replacements for missing data. All 2,125 added rows were rechecked against the saved raw source responses and data hashes, with no mismatches. There are 754 raw game-log receipts behind the accepted rows.

Among unambiguously mapped appearances meeting the original model's prior-workload requirements, missing receiving outcomes fell from **96 to zero in 2026**, and from **157 to zero in 2025**. Recomputing eligibility after adding verified rows also leaves zero mapped eligible gaps for the five original markets. This is not a claim that every appearance or sportsbook-listed prop is covered: unmapped cases and the seven source-absent appearances remain unresolved.

Six unresolved 2024 appearances belong to Allen Robinson; one 2026 appearance belongs to Jaleel McLaughlin. Their game-log event was absent, so no outcome was invented. Reconciliation excludes unknown or ambiguous player mappings and records the counts above.

## Evidence and matching rules

1. Positive offensive snaps identify appearances missing from the player-stat file. Snap participation is an outcome-audit input, never a target-game predictive feature.
2. PFR → GSIS → ESPN identities come from season rosters, cross-season roster IDs, and the [nflverse player-ID master](https://github.com/nflverse/nflverse-data/releases/download/players/players.csv). Future/current roster status is not used as a historical feature.
3. ESPN game-log rows must match the exact ESPN event ID, regular season, completed status, Eastern calendar date, and scheduled opponent.
4. Receiving repairs require explicit receptions, receiving yards **and targets**; rushing and passing repairs similarly require outcome and opportunity fields. Unknown numeric fields remain absent. Invalid or inconsistent count values fail closed.
5. Source payloads, URLs, retrieval timestamps, and hashes are saved beside the overlay. The original CSV input hashes are recorded as well. Home/away/team come from the scheduled game and snap record, because the game-log display fields can be inconsistent.

An alias conflict for Chris Manhertz was resolved only after both [ESPN athlete records](https://sports.core.api.espn.com/v2/sports/football/leagues/nfl/athletes/2531358?lang=en&region=us) independently agreed with the season roster's exact full name and ISO birth date. The unique season-roster ID is used; both identity receipts are retained. Arbitrary or unverified ID conflicts are rejected. No fuzzy-name matching is used.

## Re-run and consume

```sh
python3 -m nfl.reconcile --workers 3
python3 -m unittest discover -s tests -p 'test_nfl_reconcile.py' -v
```

Requests are limited to at most four concurrent calls. Current-season game logs cache for an hour; historical game logs and the ID master cache for a day. An unsuccessful source response cannot create a correction. The overlay is replaced atomically after a completed pass. Old immutable source receipts remain available.

`nfl.reconcile.load_overlay()` returns normalized rows keyed by `(player_id, event_id)`, where `event_id` is the nflverse game ID. Merge only where the original stat row is absent. Each row contains `stats` with independently observed values and a `reconciliation` evidence object. The `summary` records before/after eligible-gap counts; `unresolved` retains unresolved candidates.

The 14 tests cover explicit zeros versus absent fields, exact event/season/date/opponent/player matching, invalid values, duplicate events, conflicting identities, cross-season IDs, and strict alias verification. Downloaded historical corrections still do not reconstruct the information available before the original kickoff. Repaired data require a new documented model evaluation, not a claim that the already-observed 2026 period became unseen again.
