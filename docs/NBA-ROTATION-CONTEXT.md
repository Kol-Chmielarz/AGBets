# Rotation and teammate context

The player research view adds descriptive rotation history from the completed team-boxscore archive. It does not change the active 3PM forecast, the frozen challenger, game predictions, or prospective ledgers.

The two team tables use up to ten completed regular-season games in the selected season, strictly before the selected Eastern game date. They show observed starts and appearances, recent minutes, the change between the most recent five and preceding five team games, and three-point attempts per 36 observed minutes. DNPs and unknown minutes are not converted to zero-minute performances. The archive cutoff and latest included game date are displayed.

Current roster IDs filter the displayed role tables. This is today's membership, including on historical game pages; it is not a reconstructed historical roster. A current roster member without prior observed appearances has unknown role statistics. An unavailable roster withholds that team's role table. Recorded starts describe past games and do not establish tonight's starting lineup or defensive assignments.

For the selected player, starter/bench summaries and teammate comparisons use up to twenty prior appearances on the selected team. Each teammate comparison separates games in which the teammate explicitly played positive minutes, was explicitly marked did-not-play, or had unknown participation. A missing player row, missing minutes or an unexplained zero is not proof of absence. The groups show their own game and statistic sample counts; incomplete shooting or scoring fields never become zeros. Teammates are ordered by prior minutes, not by the most favorable observed difference.

These are whole-game associations. They are not court-stint on/off statistics, causal injury effects, a promise of redistributed minutes, or estimates of tonight's availability. Opponents, role changes, game scripts and other teammate absences can differ between groups. Small groups remain visible with their denominators instead of being presented as strong evidence.

The archive contains later-retrieved historical boxscores, which may incorporate corrections. Strictly earlier game dates prevent target-game performance from entering these summaries; they do not make the summaries a historical as-of backtest. Source receipt times and archive warnings stay attached to the research snapshot.

Implementation: `nba/rotation.py`, integrated by `server.py`, with regression fixtures in `tests/test_nba_rotation.py` and `tests/test_nba_server.py`.

## Verification — November 28, 2026

All 209 NBA tests passed, including 14 rotation-specific regression tests and the server integration test. Independent review caught nested unfinished-game markers and conflicting duplicate eligibility metadata; both are covered by regression tests. The live Desmond Bane page returned ten games per team, sixteen player appearances and eight teammate comparisons. Desktop (1440px), mobile (390px), expanded comparisons and the unavailable-data renderer passed without JavaScript errors or page overflow. Frozen player and game implementation fingerprints still match their saved artifacts.
