# NBA one-unit pick tracker

The user requested a separate performance record for selected picks. Each selection is tracked independently at one unit risked. The user's actual parlay and cash amounts are excluded.

The first three selections are November 28, 2026:

| Selection | User-reported odds | Units risked | Win profit | Loss |
|---|---:|---:|---:|---:|
| Tristan da Silva over 2.5 three-pointers, ORL at WSH | +100 | 1u | +1.00u | −1.00u |
| Brooklyn at Charlotte over 212.5 total points | −110 | 1u | +0.9091u | −1.00u |
| Chicago −2.5 against Indiana | −110 | 1u | +0.9091u | −1.00u |

Original prices and selections are saved in `data/user-bets.sqlite3`. These are the user's corrected prices, not the earlier ESPN reference quotes. Each record retains its identity, reporting provenance and audit trail. Repeated refreshes do not add duplicate picks or replace their odds with current market prices.

Open **My picks** in CourtSide, or use **Check results** to request a fresh result check. The scheduled 8 a.m. Eastern review also checks these records through `nba.bets.refresh_bets`. The local workspace must be available for scheduled checks. Reading the scorecard does not imply that upstream results have just refreshed; source and check timestamps stay separate.

Grading uses verified completed NBA results with matching game, team, date and player identities. Full-game totals and spreads include overtime. The spread is signed from the selected team's perspective: Chicago's final margin plus −2.5 must be positive to win. Made-threes outcomes require the exact player's completed appearance and an explicitly available statistic.

Live games remain pending. Missing or conflicting results, DNPs, cancellations and unclear participation require review; they do not automatically become losses or voids. Routine refresh checks unresolved picks only. If a conflicting final result is supplied later, it is flagged rather than silently overwriting the original grade; settled picks are not automatically monitored for statistical corrections. Pushes return the unit and contribute zero profit. Win rate uses wins divided by wins plus losses, excluding pending, review, push and void records.

Unit profit is a standardized scorecard calculation, not actual cash or parlay returns. At positive American odds, a one-unit win earns odds/100; at negative odds it earns 100/abs(odds). This user-selected sample remains separate from frozen model-validation cohorts and is not evidence of a proven betting edge.

Verified November 28, 2026: 231 NBA tests passed, including 21 ledger-specific tests. The live desktop and mobile scorecard showed the three recorded selections, and its result-refresh button preserved their original prices and identities without duplicates. All three were pending at verification.
