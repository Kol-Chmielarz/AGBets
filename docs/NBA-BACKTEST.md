# NBA made-threes model evaluation

Generated 2026-11-27T20:38:30.275181+00:00. Scored data ends before 2026-11-27 (Eastern).

**Decision:** Retain original: relativeBrierImprovement, positivePairedCI.
**This evaluation does not demonstrate profitable betting or estimate ROI.**

## Cohort and time split

Top 90 players by cumulative three-point attempts in completed NBA regular-season games on Oct 22–28, 2024 (America/New_York). Ties sort by numeric ESPN player ID.

Cohort frozen as of 2024-10-29; 90 players and 11,673 valid appearances in the input.
Train: before Jan 1, 2025. Validation: Jan 1–Jun 30, 2025. Test: Jul 1, 2025–Jun 30, 2026. Later audit: Jul 1, 2026 onward.
History resets each season. At least five prior appearances are required; the whole target Eastern date is excluded from features.

## Validation selection

Selected configuration: **recent_season_blend**. Lowest mean validation Brier over fixed diagnostic half-lines; no test tuning.
Candidates were fixed before test evaluation. Lower Brier is better; five diagnostic half-lines (0.5–4.5) are averaged within each appearance.

| Configuration | Appearances | Brier | MAE | RMSE |
| --- | ---: | ---: | ---: | ---: |
| opportunity_m5_a20 | 3,304 | 0.1632 | 1.3125 | 1.6711 |
| opportunity_m10_a20 | 3,304 | 0.1622 | 1.3057 | 1.6616 |
| opportunity_m5_a10 | 3,304 | 0.1632 | 1.3116 | 1.6708 |
| recent20_mean | 3,304 | 0.1631 | 1.3115 | 1.6689 |
| season_mean | 3,304 | 0.1621 | 1.3054 | 1.6576 |
| recent_season_blend | 3,304 | 0.1618 | 1.3039 | 1.6563 |
| opportunity_nb4 | 3,304 | 0.1631 | 1.3125 | 1.6711 |
| opportunity_nb10 | 3,304 | 0.1626 | 1.3125 | 1.6711 |

## Test assessment

**Previously exposed test period:** No prior exposure recorded in the local registry.

| Model | Appearances | Brier | Log loss | Count MAE | Count RMSE |
| --- | ---: | ---: | ---: | ---: | ---: |
| baseline | 4,362 | 0.1561 | 0.4787 | 1.2399 | 1.5942 |
| candidate | 4,362 | 0.1560 | 0.4804 | 1.2425 | 1.5940 |

Absolute Brier improvement (original minus candidate): 0.000047.
Paired date-cluster bootstrap 95% interval: [-0.001030, 0.001110]; 157 date clusters, 1000 replicates, fixed seed 20261127.
This interval retains within-date dependence; it does not capture all dependence across dates or model-selection uncertainty.

### Diagnostic thresholds and calibration

| Fixed line | Appearances | Predicted Over | Observed Over | Candidate Brier |
| --- | ---: | ---: | ---: | ---: |
| 0.5 | 4362 | 0.8236 | 0.8010 | 0.1445 |
| 1.5 | 4362 | 0.5688 | 0.5495 | 0.2199 |
| 2.5 | 4362 | 0.3394 | 0.3363 | 0.1993 |
| 3.5 | 4362 | 0.1801 | 0.1882 | 0.1372 |
| 4.5 | 4362 | 0.0869 | 0.0933 | 0.0793 |

| Probability bin | Threshold observations | Predicted | Observed |
| --- | ---: | ---: | ---: |
| 0.0–0.1 | 5295 | 0.0391 | 0.0627 |
| 0.1–0.2 | 2844 | 0.1481 | 0.1730 |
| 0.2–0.3 | 2108 | 0.2464 | 0.2547 |
| 0.3–0.4 | 1722 | 0.3494 | 0.3554 |
| 0.4–0.5 | 1688 | 0.4497 | 0.4194 |
| 0.5–0.6 | 1454 | 0.5504 | 0.5172 |
| 0.6–0.7 | 1344 | 0.6522 | 0.6220 |
| 0.7–0.8 | 1786 | 0.7517 | 0.7083 |
| 0.8–0.9 | 1831 | 0.8497 | 0.8017 |
| 0.9–1.0 | 1738 | 0.9409 | 0.9114 |

Calibration observation counts include five correlated thresholds per appearance and must not be treated as independent sample sizes.

## Later audit

| Model | Appearances | Brier | MAE |
| --- | ---: | ---: | ---: |
| baseline | 745 | 0.1552 | 1.2213 |
| candidate | 745 | 0.1589 | 1.2352 |

The audit measures later behavior of the already selected configuration; it is not used to tune or select a model.

## Limits and reproducibility

- Opening game 401704678: excluded all-zero row for Skal Labissiere with unreported minutes; not counted as an appearance.
- 18 player-season responses have empty or unconfirmed appearance coverage; see emptyPlayerSeasons. These are separate from retrieval/validation failures and are not proof of DNPs or absence from the league.
- Historical outcomes were retrieved from ESPN now and may include later statistical corrections; fetchedAt is not when the data first became known.
- No archived pregame injury reports, projected minutes, sportsbook lines, odds, or defensive assignments are present. Backtests cannot claim betting profitability from this dataset alone.
- The cohort is fixed from October 22–28, 2024 appearances. It excludes players who missed that week and later debutants; it is an opening-week high-volume-shooter cohort, not the entire NBA.
- Opening-week cohort-selection rows are retained only as warm-up history. Scored validation must start on or after 2024-10-29.
- Only completed regular-season appearances with positive recorded minutes and valid three-point counts are included. DNPs and missing games are not zero outcomes.
- Five fixed half-lines are diagnostic thresholds, not observed historical sportsbook offers. No ROI, executable edge, or closing-line value is estimated.
- Features use prior completed appearances in the same season only; actual target minutes, injury updates, and present-day rosters are not inputs.
- Historical box scores were retrieved retrospectively and can contain corrections unavailable before the game. This is not an archived point-in-time market replay.
- Reported samples are unique player-game appearances; the five correlated threshold outcomes are averaged within each appearance.
- Model selection occurs only on validation; only the selected candidate and original are evaluated on test. Audit results do not alter selection.

Dataset fingerprint: `112544686ae65b8ed360a95fdcc109897a93b29a4065a70139edcbccae7d9f09`.
Configuration fingerprint: `b6c7a330e007a1afa9d20fdb1ef68769ea51ede8ddbb181d177f789c9bc81c5f`.
Machine-readable candidate parameters, per-line metrics, calibration, gate decisions, and fingerprints are retained in `data/backtests/latest.json` and the per-run archive.
Future runs reuse these same fixed splits and disclose exposure. They make no paid calls; collecting new outcomes does not make the old test period untouched again.
