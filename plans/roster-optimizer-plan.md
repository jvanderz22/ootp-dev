# Plan: the roster optimizer — the best 26 from your org

Feature 2 of plans/gm-tools-plan.md, in detail. The question: from
everyone in my org, which 13 hitters and 13 pitchers make the best
26-man roster, and how are they used? That means two lineups (vs RHP and
vs LHP), a backup at every position, a rotation of 5, and a bullpen of 8
by leverage.

Status: design, questions answered 2026-11-22 (at the end). Steps 1-3
built 2026-11-22 in `roster/` (uncommitted): `python -m roster --league
yfmlb --org <id or name> [--data-dir fly_data]`, tests in
tests/test_roster.py. All 32 yfmlb orgs solve in ~0.2s each with no holes.

## The shape: one integer program, in WAR

The league-replacement fit (ranking/fitting/replacement.py) already
assigns players to spots for the most WAR, as an LP solved with HiGHS.
The roster is the same problem for one team, with real roster rules on
top. That makes it a small mixed-integer program, solved with
`scipy.optimize.milp` (scipy 1.11 is installed and ships HiGHS, so no new
dependency). About 150 org hitters and 150 org pitchers, cut first to
the top ~15 at each position and role, solves in well under a second.

**The objective is the team's season WAR from the 26.** The hitter and
pitcher halves only interact through the 13/13 split, so they are two
programs solved separately.

**It reads the value model's parts, not a player's ranking WAR.** The
ranking value already folds in things the roster decides for itself, so
the optimizer would count them twice:

| Ranking line | Why the optimizer drops it |
|---|---|
| `platoon` (share of starts by side) | The two lineups decide who starts against each hand |
| `utility` (flat UTILITY_WAR for positions covered) | The backup slots price coverage directly |
| league replacement (spot prices) | The program fills the spots itself; prices are for comparing across the league |
| relief `matchups` (RELIEF_TILT per pitcher) | The bullpen's handedness pool replaces it (below) |

What it reads, per player, from the value stage:
- **Hitter:** batting runs vs LHP and vs RHP (calibrated wRC+ by side,
  `batting.value.wrc_vl/vr`), fielding value at each position with its
  adjustment (`batting.positions.<pos>.value`, already written for the
  card), baserunning, the position-player allowance, and `covers` (clears
  the floors at a position and is worth at least COVER_RUNS there).
- **Pitcher:** starter WAR (innings by stamina, his `sp` matchups
  included), relief runs per batter against LHB and RHB (`_side_eras` in
  the reliever role), throwing hand, stamina.

## Hitters: two lineups and a bench

**Variables:**
- `x[i]`: on the 26 (binary).
- `s[i,p,h]`: starts at position p (C, 1B, 2B, 3B, SS, LF, CF, RF, DH)
  against pitcher hand h (binary).
- `b[i,p]`: his share of position p's rest days (continuous, 0–1).

**Rules:**
- 13 hitters: Σ x = 13.
- Each lineup has one starter per position, and a player plays at most
  one position per lineup: `s[i,p,h] ≤ x[i]`.
- The vs-LHP lineup is free to differ: a platoon bat starts only there,
  and a regular can move positions.
- **Rest days:** a starter plays (1 − rest_p) of the games. Judged:
  rest_C ≈ 0.20, rest ≈ 0.06 elsewhere, none at DH. In 2042 the top
  starter at a position started a median 66–73% of its games, but that
  includes injuries and trades, so those numbers only cap the judgment.
- **Backups:** each position's rest days are covered in full,
  Σᵢ b[i,p] = 1, only by players who `cover` p and don't start in the
  vs-RHP lineup. That's the "reasonable backup" rule, and it forces a
  second catcher. Capacity: one bench player's total backup days ≤ about
  a third of a season, so a utility man can cover the infield but not
  every position at once.
- **Holes:** a slack variable per position at a large WAR penalty, so the
  program always solves and reports "no backup SS" instead of failing.

**Value:**

    Σₕ wₕ Σᵢ,ₚ s[i,p,h] · (1 − rest_p) · v[i,p,h]   + Σᵢ,ₚ b[i,p] · rest_p · v̄[i,p]

`v[i,p,h]` is batting runs against h plus fielding at p plus
baserunning, on a full season. `v̄` is the same with both hands blended.
The weights are the share of games against each starter's hand:
**w_vR = 0.71, w_vL = 0.29**, which is the share of 2042 MLB starts by
left-handers (1,484 of 5,179).

What this gets right without extra rules:
- A bat that's average only against RHP starts only in the vs-RHP lineup,
  and the program looks for a partner who hits LHP at that position (or
  at a position someone can slide off).
- A utility glove who covers SS/2B/3B is worth a bench spot over a better
  bat who covers nothing, by exactly the rest-day value he protects.
- A bench bat is worth only his platoon starts plus his backup days, so
  a 4th DH-only bat rarely makes it.

Left out of v1: pinch-hitting and defensive substitutes (small, and the
game's AI makes those calls).

**Batting order** (in v1, decided 2026-11-22): set after the solve, not
inside it, for each lineup:
- The usual pattern: best OBP leads off, the best two hitters bat 2nd
  and 4th, then down the order.
- It's worth a few runs a season, so a heuristic is enough.
- It needs an OBP read by side. Today we have wRC+, so the first version
  orders by wRC+ against that hand, and the best Eye/Contact of the top 3
  leads off.
- A switch to OBP/SLG reads by side can come later if the talent model
  exposes them.

## Pitchers: a rotation and a bullpen that shares the lefty pockets

**Rotation:** 5 starters, each worth his starter WAR. The rotation gets
no handedness rule. Lineups stack against a starter's weak side, which
his `sp` matchups already price, and a team can't choose which hand its
opponent's lineup faces. In 2042, 28 of 32 rotations had 1–3 lefties
anyway.

**Bullpen:** 8 spots, each with the leverage and innings measured in
`replacement_v1` (1.86 down to 0.71). Relievers are assigned to spots
(binary `a[j,k]`), and each one's batters are split by hand:

- Each leverage group (1–2, 3–4, 5–8, as in TILT_GROUPS) faces a fixed
  number of batters, a fixed share λ of them left-handed (measured from
  the 2042 bullpen lines: 0.335, 0.321 and 0.330 for spots 1-2, 3-4 and
  5-8, not the 0.38 guessed here first).
- A reliever's LHB share in spot k can move up to `t_k` from λ. That's
  how far a manager can steer matchups there: little for the closer, more
  in the middle innings (RELIEF_TILT's values, now used as the spot's
  freedom instead of each pitcher's gain).
- The group's LHB total is fixed, so **relievers compete for the same
  left-handed pockets.**

Value: Σ batters × runs saved per batter against that hand × the spot's
leverage credit (the 0.418 weight).

That pool gives you "a lefty or two" from the splits, without a quota:
- The first good lefty takes the LHB pockets, which also keeps the
  right-handers off the hitters they're weakest against. That's worth
  more than his own line, so he can beat a slightly better righty.
- A second lefty gets what's left. A third gets almost nothing, because
  the pockets are used up.
- If the org's righties are even-split, a lefty adds little. That's
  correct.

**A nudge toward one lefty, not a quota** (decided 2026-11-22: no
minimum, with a push for one when there's a decent option). A binary
`z` is 1 when the pen has at least one LHP, and the objective adds
NO_LEFTY_PENALTY × (1 − z). A lefty within the penalty of the righty he
replaces makes the pen. A bad one doesn't, and the pen goes without.
- The penalty is judgment, starting around 0.25 WAR. It covers what the
  pool misses: the game's AI managers stack left-handed pinch hitters
  and lineups against an all-righty pen.
- Tuned in phase 4 by how often it decides the pen across the 32 orgs.
  It should decide rarely, and only when the lefty is close. The 2042
  bullpen lines can't settle it, because only 2 teams went without a
  lefty.
- When it decides the pen, the page says so with its cost ("LHP over
  Smith: −0.12 WAR"), so you can make the call.
- A hard "min lefties" setting stays available, default 0.

**Long man (optional):** spot 8 values innings, so a reliever with
starter stamina gets credit for the extra innings he can cover. That
also makes him the 6th starter in a pinch.

## What it needs from step 0 (gm-tools-plan.md)

- **v1, ratings only:** the "my org" setting and the org's players
  (`snap_org_id`, already in the snapshot). The pool is the whole org,
  minors included (decided 2026-11-22). This gives "the ideal 26 if
  everyone is healthy". Each player shows his level, so a call-up is
  visible. Until v2 it can't see whether a call-up costs a 40-man spot.
- **v2, real roster:** injuries (`injury_left`, to drop a player hurt
  past the planning window), 40-man status (`is_on_secondary`, so a
  non-40-man call-up costs a 40-man spot), and options. None of these are
  stored in the snapshot yet (step 0, item 2).

## Output: a Roster page per league, for your org

- **vs RHP** and **vs LHP** lineups side by side: order, position, the
  player, wRC+ against that hand, and WAR.
- **Bench:** each player's role ("C2", "IF", "OF / vL 1B") and the rest
  days he covers.
- **Rotation**, then the **Bullpen** by leverage, with hand and LHB share.
- **Next man up** at each position and role: the best player left off.
- **Moves** (v2): the changes from the actual roster, with the WAR of each.
- Team total: roster WAR, plus the cost of any forced choice (the lefty
  nudge, a hole).

## Checking that it's right

1. **Against the league:** run it for all 32 yfmlb orgs on their own
   players. Optimal roster WAR should track win% about as well as the
   teams' actual WAR does, and the gap between optimal and actual should
   be largest for badly run teams.
2. **Against your judgment:** your org's optimal 26 next to the actual
   one, with every disagreement explained by a WAR line.
3. **Lefty pool:** remove your best lefty and re-solve; the pen should
   take in another lefty only when the splits support it. Sweep λ and
   `t_k` to see how sensitive the count is.
4. **Rest days:** sweep rest_C from 0.15 to 0.25. The backup C choice
   shouldn't flip on small changes.

## Phases

| Step | Work |
|---|---|
| 1 | Per-player inputs: a function returning the parts above for a list of players (the value stage with replacement off, utility and the platoon line split out) |
| 2 | Hitter program: two lineups, rest days, backups via `covers`, holes, batting order; CLI `python -m roster --league yfmlb --org <id>` printing the result |
| 3 | Pitcher program: rotation, bullpen spots, the LHB pool, the lefty nudge |
| 4 | League check (32 orgs vs win%) and tuning: rest days, λ, `t_k`, NO_LEFTY_PENALTY |
| 5 | "My org" setting, GraphQL `roster(leagueId)`, Roster page |
| 6 | v2: injuries, 40-man, moves list (needs step 0) |
| 7 | Later: the week ahead (below) |

## Later: moves for the week ahead

Your idea (2026-11-22). Instead of the league's 29% LHP starts, weight
the two lineups by the opposing starters in the next week's games, and
suggest moves for that week: for example, carry a second platoon bat
over a 13th pitcher for a week of five lefties, or pick the order of
the rotation around off days.
- Needs the schedule and each opponent's rotation order from StatsPlus.
  Not checked yet whether the API has either.
- The weights become per game, not per season. Swaps are judged against
  the cost of making them, so it doesn't churn the roster for a
  0.02-WAR edge: an option costs one of the player's options, and a
  call-up may cost a 40-man spot (v2).

## Decided (2026-11-22)

1. **DH:** universal in yfmlb and WBF.
2. **Pool:** the whole org, minors included.
3. **Lineup weights:** the league's LHP share of starts (0.29) for now.
   The schedule-based week ahead comes later (phase 7).
4. **Rest days:** 0.20 at C and 0.06 elsewhere.
5. **Lefties:** no minimum. A tuned penalty for an all-righty pen pushes
   for one when there's a decent option.
6. **Batting order:** in v1.
