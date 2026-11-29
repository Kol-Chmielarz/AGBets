# Prospective NFL forecast protocol

The 2026 historical results have already been inspected. They cannot become a new unseen test merely by rerunning or renaming the model. New evidence starts with forecasts that are actually recorded **before a future kickoff**.

`nfl/paper.py` implements the immutable journal. `nfl/review.py` generates paired forecasts from the frozen model and a five-game baseline. Run `python3 -m nfl.review --refresh` to refresh free sources, archive pregame status/weather, collect and grade; omit `--refresh` to use cached inputs and still-fresh game confirmations. It does not place bets or choose stakes.

## What is frozen

`PaperJournal.record_forecast(payload)` assigns `observed_at` from the actual server clock. The payload cannot backdate that timestamp. Recording at or after kickoff fails. Model freezing, training cutoff, and every known source timestamp must precede the observation and kickoff. Date-only training cutoffs are interpreted conservatively as the end of that Eastern calendar date.

Required payload fields:

```python
{
    "game_id": "2026_12_NO_CIN",        # exact identifier used by outcome rows
    "player_id": "00-player",          # GSIS ID when using the nflverse cohort
    "market": "completions",
    "kickoff": "2026-11-29T18:00:00Z",
    "prediction": 24.4,                # finite point prediction, not a win probability
    "model_hash": "<64-character SHA-256>",
    "model_frozen_at": "2026-11-27T20:00:00Z",
    "trained_through": "2026-11-26",
    "features_hash": "<64-character SHA-256>",
    "data_hashes": {"input_snapshot": "<64-character SHA-256>"},
    "source_as_of": {"stats": "2026-11-27T19:04:30Z", "publication_unknown": None},
    "source_artifacts": ["/absolute/path/to/immutable/snapshot.json"],
    "batch_id": "2026-11-27T21:00:00+00:00",
    "model_name": "candidate label",
    "interval": {"lower": 13.1, "upper": 30.5, "nominal_coverage": 0.8},
}
```

The optional batch ID defaults to the UTC hour containing the actual observation. The database permits only one forecast per `(game, player, market, model hash, batch)`. Identical retries return the original record; changed predictions or provenance in an already frozen batch are rejected. New hourly batches retain earlier forecasts. Snapshot files should be stored under their hashes so later downloads do not overwrite the evidence behind a prior forecast.

The default file is `data/nfl-paper.sqlite3`. Forecasts and their JSON payload hashes are immutable through database triggers that reject updates/deletes. The injected clock supported by the constructor is for tests; the production collector must use the actual server clock.

Unknown source publication times remain unknown and are recorded as such. Passing a timestamp validation does not prove that the source is accurate or historically complete. Current injury/depth-chart information is valid for a new forecast only when genuinely observed before that game's kickoff; it must not be inserted into older predictions.

## Outcomes and corrections

`record_outcome(payload)` requires:

- The same exact game/player/market identifiers as an existing prospective forecast.
- `completed=True` and `verified=True`, a finite explicit `actual`, and source provenance containing a SHA-256 hash plus a path or URL.
- The kickoff must already have passed. Known source timestamps must be after kickoff and no later than the grading observation. A supplied completion timestamp must also fall after kickoff and before observation.

`grade_rows(rows, source)` can consume normalized merged outcome rows. The collector must first join final schedule status and set `completed=True`; raw player-stat rows alone do not prove that the game finished. Missing or duplicated player/game outcomes remain ungraded. Explicitly reported zero production can be graded, including independently verified reconciliation-overlay rows. An absent source row is never graded as zero.

Verified later stat corrections append a new outcome record. Old outcomes remain immutable. Comparisons use the most recently recorded verified outcome, and the count of outcome revisions is visible.

## Fair comparisons

`compare_models(model_a, model_b, horizon=None)` compares only matched game/player/market/batch observations:

- Identical input snapshot hashes are required. The feature hashes may differ because one model uses additional permitted features.
- Observations must be within five minutes by default, with the same kickoff and derived horizon bucket (`0-1h`, `1-6h`, `6-24h`, `24-72h`, `72h+`).
- An explicit verified outcome must exist.
- Metrics remain separated by market; receptions and passing yards must not be averaged as if they had the same units.

The report includes matched count, MAE, RMSE, signed bias, paired change in MAE, unique games, unique players, and exclusions. Lower MAE is better. Errors are correlated within players and games; hourly observations of the same game are not independent trials. The journal does not automatically promote a candidate or claim statistical significance. A prospective promotion decision should specify its horizon, market, sample requirement, and uncertainty method before inspecting the reserved results.

No sportsbook execution prices, settlement rules, fees, or stakes are included. Forecast accuracy alone cannot establish profitable betting or a positive expected return.

## Checks

```sh
python3 -m unittest discover -s tests -p 'test_nfl_paper.py' -v
```

Fifteen tests cover backdating rejection, before-kickoff requirements, training/source cutoffs, malformed hashes and values, immutable batches and database rows, explicit-zero versus missing outcomes, final-status gates, outcome revisions, matched snapshots, and exclusion of future/ungraded results.

## Running collector and registered primary test

The collector began recording real forecasts on November 27, 2026. Initial setup captures cover 329 distinct player/game/market targets in 12 upcoming games. Successive setup and hourly captures remain separately timestamped; those records are not independent additional targets. The first setup capture used schedule evidence; subsequent captures require an ESPN pregame confirmation less than one hour old, with exact event, kickoff and team matches. Stale, started, rescheduled or mismatched games are withheld until reconciled. Known-Out players and non-active roster statuses are not filled with zero.

Input files, injury evidence, features, model and implementation files are stored by their content hashes under `data/nfl-paper-artifacts/`. Changes to the captured implementation produce a distinct model/pipeline hash; earlier forecasts retain their original evidence. Weather is collected for future research but is not presently fitted into the V2 point estimate.

`data/nfl-review/protocol.json` fixes four complete future regular-season weeks and exact model hashes before their outcomes. The primary comparison uses the latest compatible pair in the **6–24 hours before kickoff** bucket, once per player/game/market. It requires at least 40 unique games per market, plus 60 paired QB outcomes, 100 RB rushing outcomes, or 200 receiving outcomes as applicable. These are review thresholds, not a claim of adequate statistical power. Repeated hourly samples do not increase primary sample counts.

`nfl/future_eval.py` applies this registration. Each review writes coverage and the primary comparison into `data/nfl-review/report.json`; the broader hourly comparison remains explicitly separate. A changed candidate does not overwrite the existing registration. No automatic promotion is enabled. Completed-game source confirmation and explicit stat outcomes are required for grading; missing rows and DNPs remain ungraded.
