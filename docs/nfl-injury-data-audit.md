# Historical NFL injuries: temporal audit and model inputs

Verified and implemented November 27, 2026. The adapter is `nfl/injury_history.py`; it supplies 15 injury-context features without turning an absent report into a healthy player.

## Sources actually inspected

The [nflverse injury dictionary](https://nflreadr.nflverse.com/articles/dictionary_injuries.html) defines player game-status, practice-participation and injury-location fields, plus `date_modified`. Direct CSV downloads succeeded for all three requested seasons:

| Season | Regular-season rows | Rows with a modification timestamp |
|---|---:|---:|
| 2024 | 5,954 | 5,954 |
| 2025 | 5,783 | 0 |
| 2026 through the current Week 12 report | 3,824 | 0 |

The missing 2025–2026 timestamp is a real schema change, not a download failure. In [nflverse-rosters issue 100](https://github.com/nflverse/nflverse-rosters/issues/100), the maintainer confirms the new source does not provide it. The official [NFL reporting schedule](https://www.nfl.com/news/2026-27-national-football-league-important-dates) requires pregame status reports and subsequent updates. That reporting convention does **not** prove when the particular corrected CSV version now downloaded was available. Accordingly, undated weekly rows are excluded from the strict historical feature path.

## Timestamped official fallback

The implementation downloaded the official NFL.com weekly status roundup for **all 18 regular-season weeks of 2025 and the first 12 weeks of 2026**. Raw HTML, source hashes, retrieval times, parsed status lists, and JSON-LD publication/modification times are preserved locally.

For example, [2025 Week 11](https://www.nfl.com/news/nfl-week-11-injury-report-player-statuses-for-all-15-games) was published November 15 but revised November 16 at 18:10 UTC. Its currently retrieved contents are accepted only for games kicking off after that latest revision. They are rejected for earlier Sunday and Thursday games; the adapter never substitutes the earlier publication time to increase coverage. [2025 Week 3](https://www.nfl.com/news/nfl-week-3-injury-report-player-statuses-2025-season) and [2026 Week 11](https://www.nfl.com/news/nfl-week-11-injury-report-2026-season) provide additional timestamped official coverage.

Current strict coverage, counting one team's report for one completed game as a team-game:

| Season | Completed games | Complete team-game reports | Partial reports | Unknown team-game reports |
|---|---:|---:|---:|---:|
| 2024 | 272 | 542 / 544 | 1 | 1 |
| 2025 | 272 | 252 / 544 | 2 | 290 |
| 2026 through November 26 | 167 | 234 / 334 | 5 | 95 |

Most 2025–2026 gaps are caused by late article revisions, not an assumption of no injuries. Complete report parsing does not guarantee every player's identity was resolved. Position-group counts additionally require complete identities, and individual features stay unknown for ambiguous identities. The model's report should count actual feature availability separately from these report-level denominators.

## Features and their meaning

`InjuryHistory().features(game_id, player_id, team, cutoff=None, mode="strict")` returns `{"features": ..., "meta": ...}`. IDs are nflverse game IDs and GSIS player IDs. Omitted cutoff uses the scheduled kickoff in America/New_York; an explicit cutoff must be timezone-aware. The effective cutoff is capped at both scheduled kickoff and the present observation time. Reports at or after the cutoff are rejected. A later partial report supersedes an older complete report: its explicit player updates survive, while aggregate counts and absence-based conclusions remain unknown.

`FEATURE_NAMES` contains:

- Player listed in an observed report, plus Out / Doubtful / Questionable indicators.
- Practice DNP / limited / full indicators when a timestamped source actually supplies practice participation. The NFL.com game-status roundup does not supply practice fields, so they remain unknown there.
- Counts of Out and Questionable-or-Doubtful players among the selected player's other quarterbacks, skill-position teammates and offensive linemen.
- Corresponding counts among the opposing defense.

An explicit complete report with no player designation can establish **not listed in that report**. It does not establish medical health, a starting role, participation in the game, or a projected snap count. Incomplete reports, unparseable status sections, unresolved identities and missing practice fields remain `None`.

The [NFL's game-status definitions](https://www.nfl.com/news/competition-committee-approves-revisions-to-injury-report-0ap3000000688693) distinguish availability from practice participation. These are retained separately; a Questionable label is not converted into an invented probability of playing.

Player identity uses exact GSIS IDs or unique exact aliases constructed from the season roster's recorded full name, first/football name, last name and suffix. The injury dataset can supply a stable GSIS/name alias without contributing its undated status. Fuzzy name matches are not accepted. Group counts are not weighted by starting role, historical snaps or individual quality; that remains a later modeling choice.

## Prospective evidence

The November 27 downloads were also preserved as immutable, content-addressed snapshots. Their `observed_at` is the actual local retrieval time. These observations can inform later kickoffs in the matching season/week, but cannot be applied to earlier games.

Future refreshes preserve prior official report versions and raw HTML before replacing the current parsed article. Current-week articles refresh at most hourly; completed historical weeks use their saved versions. Source publication times and local observation times are labeled distinctly. Hourly refreshes therefore build evidence for future evaluations rather than pretending to recover unobserved historical states.

The optional `final_week_report` mode exposes undated weekly CSV data only as a separately labeled exploratory proxy at kickoff or later. It is not used by the strict model ablation and must not be promoted as timestamp-verified historical evidence.

## Files and reproducibility

- `data/nfl-injuries/2024-injuries.csv` and equivalent 2025/2026 files: original downloaded CSVs.
- `*.csv.meta.json`: URL, retrieval time, upstream Last-Modified, size and SHA256.
- `raw/` and `raw_snapshots/`: official article HTML and immutable revisions.
- `official/` and `official_snapshots/`: parsed dated reports and retained earlier versions.
- `snapshots/`: original CSV snapshots, first observed locally at the recorded time.
- `audit.json`: coverage counts and temporal limitations.

Refresh explicitly with `python3 -m nfl.injury_history --seasons 2024 2025 2026`. Use `--no-official` to refresh only the CSV source and prospective snapshots. This command makes no paid API requests.

The 14 focused tests cover publication-versus-revision time, timezone validation, cutoff exclusions, missing versus observed-zero status, latest partial reports superseding old complete reports, exact/ambiguous identity, CB/OLB parsing, players lacking an injury description, prospective observation time, and cached-result isolation. Run `python3 -m unittest discover -s tests -p test_nfl_injury_history.py -v`.

These features permit an honest injury ablation on the covered subset. They do not by themselves show that injuries improve forecast accuracy or establish betting profitability; that requires the separately reported chronological model comparison.
