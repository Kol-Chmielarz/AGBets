# Prospective forecast integrity review — November 28, 2026

The first completed night has 39 matched player comparisons and 11 matched game comparisons. These are one date of observations, below the preregistered 500-observation and 20-date assessment requirements. No statistical parameters were changed or model promoted.

An independent read-only audit checked 227 stored player forecasts, 117 graded player forecast records, 72 complete contextual pairs, 16 stored game comparison pairs and 11 graded games. It found no orphan pairs, snapshot mismatches, identity/date inconsistencies, DNP/zero-minute numeric outcomes, or invalid source-receipt timestamps in the existing records. Old forecasts and graded outcomes were preserved.

The audit also exposed weaknesses in the ledger interfaces that normal collectors had not triggered. Regression fixtures reproduced them; the ledger boundaries are now stricter:

- The frozen two-call contextual writer stages its baseline in memory. Both predictions are inserted in one SQLite transaction only after shared observation time, experiment/version, features, source metadata and thresholds agree. A failed second insert rolls back both. An old orphan cannot be joined to a new snapshot.
- Independent paired metrics require equal snapshot identity and the same actual made-threes outcome. Mismatched pairs are excluded and counted explicitly.
- Player grading checks game/player/date/season and available team identity, positive minutes, valid made/attempted counts, completion signals, and a fresh source receipt after tipoff. Numeric strings are normalized before storage. Previously graded outcomes cannot be silently overwritten.
- Game grading checks explicit completed status, matching game/home-away/date/season, valid scores and after-tipoff source receipt. Duplicate/ambiguous outcome IDs and incomplete or conflicting records stay ungraded.
- Actual receipt checks run again after acquiring SQLite's write lock, preventing a lock wait across tipoff from inserting a late forecast as pregame.

The frozen prediction, feature and model artifacts remain unchanged. Their fingerprints still validate: player version `fa00c9cc11bea844`; game training artifact `f7de044a213ee93d`. New receipt/grading checks do not refit or select models using interim results.

Counts and forecast-table fingerprints are saved in `data/models/heartbeat-20261128T000754Z-audit.json`. Detailed integrity tests use temporary databases only.

Verification: all 194 NBA tests passed on November 28. Summary artifacts were refreshed from the audited ledgers; before/after hashes confirmed forecasts and outcomes were unchanged.
