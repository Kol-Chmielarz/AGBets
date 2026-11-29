# NFL checkpoint — November 27, 2026

The app runs locally at http://127.0.0.1:8766 via `python3 run_nfl.py`. Keep the separate NBA work untouched. The user explicitly corrected the scope to NFL only.

Current additions: verified missing-outcome reconciliation; timestamp-safe injury history; workload/defense V2 research forecasts; prior-game play-by-play and Next Gen tracking; QB/RB/WR/TE defensive splits; kickoff-hour venue-city weather; immutable pregame forecast collection with fresh kickoff/team/status checks; explicit final-outcome grading; and an hourly Codex heartbeat.

Verified: 150 NFL tests pass; frontend syntax passes; browser player research, tracking, positional context and the future evaluation display work. At a 390px viewport there is no horizontal document overflow and no browser runtime exception. Evidence is under `data/nfl-checks/`.

The journal currently covers 329 distinct player/game/market targets in 12 upcoming games. Several setup captures remain as separate immutable snapshots; total rows must not be called independent bets or independent outcomes. All 12 game identities/kickoffs and city-weather forecasts were verified in the latest context capture. No future outcomes are graded yet.

The primary protocol is registered for 2026 weeks 13–16. It uses the latest compatible forecast pair 6–24 hours before kickoff, once per player/game/market. It ends with the scheduled December 28 game and still requires explicit final outcomes. No automatic model promotion occurs.

- Baseline hash: `0eab9e3859a97a1b95189d97e66f5f1cff0d42ea87e5c9ccf1f59cbc335e699d`
- Candidate/pipeline hash: `1203de63375fed42f28695affdb2dffe7aebdfe9915f378c80770c1f522dc38a`
- Registration: `2026-11-27T22:16:46.114807+00:00`
- Authoritative protocol: `data/nfl-review/protocol.json`

The candidate hash includes model and implementation snapshots. An implementation change can create a new hash. Preserve the registered version and disclose any necessary amendment; do not silently pool changed candidates or call the observed 2026 backtest unseen. Source or feature corrections require appropriate checks and archived prior evidence.

Run `python3 -m nfl.review --refresh` for hourly work. It respects free-source cache ages, preserves prior evidence and skips model tuning. Cached-only collection requires a matching pregame confirmation less than an hour old. Current-week injury gaps remain unknown; unpublished future reports are not evidence of health.

Remaining work: prospective results as games finish; actual offered lines and prices (manual Hard Rock Florida input currently works; optional Odds API key not configured); a separately registered experiment for positional defense/NGS/weather/role-change features. Exact shadow coverage, routes, official inactive alerts, live betting forecasts and direct exchange order books are not implemented. Weather and positional context should not be assumed to improve forecasts until tested.

## Availability update — November 28, 2026

Latest collection: 323 active player/game/market targets across 12 upcoming games. Six forecasts are withheld for Justin Herbert, Brock Purdy and Jordan Watkins following timestamp-eligible Out reports. Prior immutable forecasts remain preserved; no DNP is assigned a zero result. The official report revision was captured Friday evening, so this is not presented as a new Saturday announcement.

ESPN's current injury feed omitted direct athlete IDs. The adapter now recovers unique IDs from trusted ESPN player links and rejects conflicting identities. Current live coverage is 800 identified entries out of 800. The player API and dashboard also withhold the legacy estimate when the V2 availability gate reports Out, while retaining historical stats.

All 154 NFL tests pass; JavaScript syntax and the live Herbert/ injury API checks pass. Frozen model and registered pipeline hashes remain unchanged. The outcome overlay now has 2,127 verified rows. The upcoming week 13 report remains unavailable and is treated as unknown. Audit evidence: `data/nfl-review/latest-check.json` and `availability-check.json`.


## Red-zone and current-news context — November 28, 2026, 12:43 PM ET

Added `OpportunityStore`, a separate descriptive dataset derived from cached nflverse play-by-play and schedules. It covers 168 explicitly completed games through November 27, with 3,280 identified player-game records. The dashboard shows targets/carries inside the 20 and 5, identified team opportunity shares, carry mix and a team hit-or-sack contact proxy. The sample is the last five observed PBP games, not necessarily five consecutive appearances. Missing appearances are never manufactured as zero. Contact is not a complete pressure measure.

Source age, failed refreshes and source/code hash mismatches now mark opportunity context stale. Completed-game evidence requires a matching END GAME marker and schedule final scores. The manual advanced-data sync and hourly free-source refresh rebuild the dataset only when inputs change. The refresh integration was run successfully with no errors or paid calls; all 12 upcoming game identities/kickoffs and weather forecasts were reverified.

Player research now displays current injury reporting ahead of forecasts, including ambiguous matches, missing statuses and stale Active reports. Davis Allen's live API/browser check shows the reported Out/impending-IR news separately from the unconfirmed week 13 game-specific designation; the existing conditional preview remains explicitly conditional. This is not a confirmed roster transaction, a historical status reconstruction, or a change to the frozen availability gate.

Verification: 178 NFL tests pass, JavaScript syntax passes, real API and browser research passes, and the 390px layout has no document overflow. Screenshots and API evidence are in `data/nfl-checks/opportunities-*`; refresh evidence is `data/nfl-opportunities-refresh-check.json`. All six implementation files in the registered candidate manifest match their original hashes. No model fitting, future-test protocol edits, paid calls or NBA changes were made. New descriptive context does not establish improved prediction accuracy or betting profit.


## Carolina availability — November 28, 2026, 1:17 PM ET

The 18:15 UTC refresh captured the official week 12 article revised at 17:43:48 UTC, now including Carolina. Bobby Okereke and Patrick Jones II are Out; Jonathon Brooks, Feleipe Franks and Thomas Incoom are Questionable. Brooks remains on IR and needs activation; no appearance is assumed. ESPN’s 17:32 UTC McMillan report explicitly says he has no injury designation for Monday versus Tampa Bay. Tampa Bay is not yet present in the official roundup; missing reporting remains unknown. Waller/Evans Active feed labels were observed, but their descriptions are from Friday and are not represented as new independently confirmed clearance.

The 323-target, 12-game forecast set and every point estimate are unchanged. Added 646 immutable rows (323 model pairs), with zero verified outcomes available to grade. Those additional captures are not independent player outcomes. All registered implementation hashes remain unchanged, opportunity context is fresh and input-matched, and no paid calls or code/model changes occurred. The week 13 official report remains unavailable. Evidence: `data/nfl-review/check-ins/20261128T181731Z-carolina-availability.json` and `hourly-comparison.json`.


## Released-player roster safeguard — November 28, 2026, 2:30 PM ET

The Falcons officially announced Tua Tagovailoa’s release at 18:29:20 UTC. Raw official HTML, publication/revision timestamps and SHA256 are archived under `data/nfl-roster-audit/`. ESPN’s fresh Atlanta roster omits athlete 4241479 and lists Michael Penix Jr. active. One targeted current-season nflverse roster re-download still reports Tua ACT (upstream revision 09:35 UTC); its prior version remains preserved in the immutable paper artifacts. This source mismatch is real and must not be called fixed at the upstream feed.

The dashboard/API now checks the selected player against a fresh current team roster for upcoming games. Canonical event kickoff and exact event/team identity prevent a supplied cutoff or mismatched team from bypassing the guard. Absent, inactive, stale, malformed or ambiguous evidence withholds previews while retaining historical stats. Absence alone is not classified as release/injury, and no DNP is assigned zero. Withheld responses contain no nested forecast estimates. Rechecking clears old projections immediately, including on failure. Past-game analysis does not receive today’s roster gate.

All 191 NFL tests and real API/browser controls pass: Tua withheld, Penix available, and 390px mobile layout without document overflow. The registered model/pipeline file hashes remain unchanged. The frozen conditional collector still includes Tua’s two targets until its roster source updates; this is a documented journal limitation, not a usable betting selection. Existing journal entries are immutable and missing/DNP results remain ungraded. The two refresh/collection passes produced 1,292 rows for the same 323 targets across 12 games, with unchanged point predictions and no graded outcomes. No paid calls or NBA changes occurred.

Also captured: Minnesota LB Blake Cashman newly Questionable (back); Jets DL David Onyemata Questionable→Out (abdomen), per the official report revised 18:16:39 UTC. Tampa final designations were newly included in the official roundup but mostly repeat already-observed ESPN status. Future week 13 reporting remains unavailable. Latest audit: `data/nfl-review/check-ins/20261128T193042Z-roster-guard.json`.


## Phillips official status — November 28, 2026, 4:36 PM ET

The official week 12 report revised at 21:09:13 UTC now explicitly lists Giants CB Andru/Dru Phillips Questionable with a neck injury for NYG–IND. Exact identity GSIS00-0039821 / ESPN4431321; captured21:22:23UTC. This resolves the earlier ESPN status-versus-narrative conflict without assuming he will miss the game. Ronnie Harrison remains uncertain because the current ESPN narrative and league listing differ; no activation or clearance is inferred. Davis Allen’s confirmed IR placement and other Out-to-IR labels preserve already-known absences.

The completed collection retains323 targets in12 games, with unchanged point estimates, unchanged registered implementation hashes and zero graded outcomes. Free-source refresh is healthy apart from the known unavailable week13 report. No code/model changes or paid calls. Audit: `data/nfl-review/check-ins/20261128T213605Z-phillips-status.json`.


## Official-source comparison and Sunday recovery — November 29, 2026, 9:29 AM ET

Added cache-only `nfl/official_context.py` to the matchup API and dashboard. It matches current-season regular-season event ID, both teams and kickoff exactly, validates source/season/week and publication/retrieval timestamps, and shows official designations alongside the current ESPN feed. Only exact unique identities and different explicit game statuses produce comparison warnings. Active/IR roster labels are not equivalent game statuses. Missing/partial/stale reports and unresolved identities remain unknown; past/live games are not reconstructed. The first real example is Luter: official Questionable versus ESPN Out.

All 201 NFL tests passed; focused renderer tests passed after adding warnings above stale data. Real desktop and 390px browser checks show both official panels, the exact-ID disagreement, source/retrieval times, missing Week 13 report and no document overflow. Screenshots and browser assertions: `data/nfl-checks/official-*`.

The session resumed Sunday morning with local DNS/timeout failures. The 13:41 UTC refresh correctly withheld all 12 games from new collection. After retry, game-status/weather capture recovered for all 12 and the 13:57 UTC review collected 323 conditional model pairs. Current injury, official-report, player-stat and advanced refreshes did not fully recover; relevant caches remain flagged stale. Official and ESPN injury evidence still dates to Saturday 22:26 UTC, so do not call Saturday activations or disputed statuses fresh Sunday information. No overnight availability changes were independently verified.

All registered implementation hashes remain unchanged. 103 point estimates shifted by less than 0.0065 stat units because the rolling 365-day league window dropped both 2025_13_CHI_PHI team rows when the date advanced; exact feature-delta audit reproduced this behavior. This is not model tuning or a failed-source default. Audit: `data/nfl-review/prediction-window-audit.json`. No outcomes were graded, no paid calls made, and NBA files were not modified. Latest check: `data/nfl-review/check-ins/20261129T142957Z-official-comparison.json`.
