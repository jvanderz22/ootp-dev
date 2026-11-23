# Plan: the roster optimizer — the best 26 from your org

Feature 2 of plans/gm-tools-plan.md, in detail. The question: from
everyone in my org, which 13 hitters and 13 pitchers make the best
26-man roster, and how are they used? That means two lineups (vs RHP and
vs LHP), a backup at every position, a rotation of 5, and a bullpen of 8
by leverage.

Status: steps 1-3 and 5 built 2026-11-22 and deployed; 4 (tuning), 6
(v2 roster data) and 7 open.
- Optimizer in `roster/` (6781c94), CLI `python -m roster --league yfmlb
  --org <id or name> [--data-dir fly_data]`, tests in tests/test_roster.py.
  All 32 yfmlb orgs solve in ~0.2s each with no holes.
- The league tabs and the Roster page (UI section below). The image needs
  `COPY roster/` in the Dockerfile, so it's there.
- Built beyond the design: the bullpen fills only the spots the org has
  arms for (low-leverage ones go first), so a tiny org still solves; and
  the rotation's next man up re-solves the staff (The Roster page, below).
- League-wide view (every org's 26, by WAR and by position):
  plans/league-rosters-plan.md, proposed 2026-11-22.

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
- **Slides** (added 2026-11-23, your call):
  - A position's rest days can also go to a vs-RHP regular who covers it.
    He slides over, and a bench player plays his spot: one who covers it,
    or anyone at DH. The bench player's days count toward his cap.
  - Before, Berlin (WBF) showed "No backup CF". Lien Duong, its LF, covers
    CF but starts against righties, and Takuma Akao (OF range 60) is too
    far below average in CF to cover it. Now Duong slides to CF, Natividade
    Codorniga plays LF, and the hole is gone.
  - On prod's WBF snapshot, slides fill 18 of the 44 holes in the best 26s,
    with clubs up a median 0.13 WAR. yfmlb clubs are up a median 0.12.
  - Kansas City gains the most in yfmlb. Its 1B covers the outfield, so its
    bench can carry two righty platoon bats.
  - A few weak WBF clubs lose up to 0.8 WAR. They now pay to fill a hole,
    which the hole penalty is there to make them do.
  - Slides make the search slower, so the first pass (which only sets the
    reliever mix) leaves them out.
  - Hitter solves take about 2.2× as long: 14s for yfmlb's 32 clubs, the
    slowest club 2.9s.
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
- **Next man up** when a starter goes down, for hitters, the rotation and
  the bullpen (laid out under "The Roster page" below).
- **Moves** (v2): the changes from the actual roster, with the WAR of each.
- Team total: roster WAR, plus the cost of any forced choice (the lefty
  nudge, a hole).

## UI: the league page, reorganized around tabs

Proposed 2026-11-22, and decided the same day (see the end of this
section). The Roster page is the first view that
belongs to one org. Rather than add a fifth button to the league header, the
league pages get rethought as nav tabs, and the in-page toggles become
tabs too.

### What was there before (replaced 2026-11-22)

- A segmented header: **League · System · Targets · Classes**.
- On League, two toggles: **Current / Prospects** (which model) and
  **Whole league / By org**, plus an org dropdown and a club dropdown
  ("Full org" or one affiliate).
- Draft classes open at `/class/:name`, outside the league shell, so the
  league nav disappears there.

Problems:
- The toggles hide two different questions inside one tab: what am I
  ranking (current vs prospects) and whose players (league vs one org).
- An org's view is split three ways: League (By org), System (its farm
  rank) and nothing for its 26.

### Proposed tabs

Tabs are organized by the question you're asking, and your org comes first.

| Tab | Holds | Replaces |
|---|---|---|
| **Org** | One org's hub: picker in the tab header, your org by default. Sub-tabs **Roster · Players · Prospects** | League → By org, and the new Roster page |
| **Players** | The whole league's ranked table. Sub-tabs **Current · Prospects**: current ratings, and the prospect board beside it | League → Whole league, both models |
| **League** | The orgs ranked against each other: **Roster WAR · Farm Systems** (plans/league-rosters-plan.md; the positions sit on the Roster WAR leaderboard). Farm Systems links each org to its Org → Prospects. Replaced the Prospects tab 2026-11-22 | System |
| **Targets** | Trade lists, unchanged | Targets |
| **Draft** | Classes, and each class page inside the shell (`/league/:id/draft/:name`) | Classes, and `/class/:name` |

- The **Org** tab works for any org, not just yours. Another team's
  optimal 26, its holes and its next man up show what it needs, which is
  useful for trades.
- The **club dropdown** goes away. Inside Org → Players, the table's
  existing Level filter does the same job.
- **Org → Prospects** is the org's slice of the prospect board, with its
  system rank in the header ("#7 system · 3 top-100").
- The snapshot bar (refreshed time, Refresh) stays in the shell on every
  tab except Draft, as now.

```
 yfmlb                                       Refreshed Nov 7 · ⟳
 ─────────────────────────────────────────────────────────────────
  Org    League    Players    Targets    Draft
 ━━━━
  [Arizona Diamondbacks ▾]  ★ my org        41.8 WAR
  Roster   Players   Prospects
  ━━━━━━
```

### Tabs, not toggles

- **One tab style, two levels.** A shared `app-tabs` component takes
  `{label, short, link}` items and renders anchor tabs with an underline on
  the active one (`routerLinkActive`, `role="tablist"`). It's used for the
  top tabs and the sub-tabs, so every view has a URL and Back works. Plain
  links, not PrimeNG `p-tabs`, which is built for in-page panels.
- **Phones:** the top row shows the short labels (all five fit at 390px) and scrolls sideways if it must, with no
  wrapping. Sub-tabs fill the width, and tabs are 44px tap targets.
- **What stays a control:** filters, pickers and sorts (org picker, level,
  position) are still controls. Only views become tabs.

### Routes

| Route | View |
|---|---|
| `/league/:id` | Redirects to `org` when "my org" is set, else `players` |
| `/league/:id/org/:orgId/roster` · `/players` · `/prospects` | Org sub-tabs (`/org` alone opens your org's Roster) |
| `/league/:id/players` · `/players/prospects` | League table: Current · Prospects |
| `/league/:id/league` · `/league/roster-war` · `/league/systems` | League: Roster WAR · Farm Systems (`prospects` and `system` redirect to `systems`) |
| `/league/:id/targets` | Trade lists |
| `/league/:id/draft` · `/draft/:name` | Classes · one class |

Old links redirect: `?org=…&team=…` to `org/:orgId/players` (or
`/prospects` without `method=overall`), `?method=overall` to `players`,
other old query links to `players/prospects`, `system` to `prospects`,
`classes` to
`draft`, and `/class/:name` to its league's `draft/:name`. System's org
links point at `org/:orgId/prospects`.

### The Roster page (Org → Roster)

The Output list above, laid out:

- **Header:** roster WAR (hitters + pitchers), then any callouts on their
  own line: "No backup SS", "LHP Silagi over Mccrory −0.15 WAR".
- **Lineups:** vs RHP and vs LHP side by side on desktop, as two sub-tabs
  on a phone. Columns: # · Pos · Player · B · wRC+ · WAR.
- **Bench:** Role · Player · B · wRC+ vR/vL (no Days column; the rest
  days are in the role's tooltip). The role is from what
  he can cover (2026-11-22): "C2" when he backs up the catcher, "IF Util"
  for two or more of 2B/3B/SS, "OF Util" for two or more outfield spots,
  "Util" for both, else the positions he backs up ("1B, LF"); then any
  platoon starts ("IF Util / vL 2B"). A utility role carries an SS or "no
  SS" chip (IF) and CF or "no CF" (OF). The role is tappable: a bubble
  lists every position he covers and his rest days by position (also the
  hover tooltip on desktop). On a phone the role and chips sit under his
  name.
- **Rotation:** SP1–5 · Player · T · Stamina · WAR.
- **Bullpen:** Role (CL for spot 1, SU for 2–4, MR for 5–8) · Player · T ·
  LI · LHB% · ERA vR/vL · WAR. Splits read vR then vL everywhere, as the
  lineups do.
- **Phones:** the bench role, and a reliever's LI and LHB share, move to a
  line under the name; the tables keep their key columns with no sideways
  scroll, and rows are tap-sized.
- **Three groups, each with its own header rule (2026-11-22):** Hitting
  (its WAR: vs RHP · vs LHP · Bench across on a wide screen), Pitching (its
  WAR: Rotation · Bullpen), then Next man up.
- **Next man up**, split the same way:
  - Hitters: each position's best bench player (anyone on the 26 who isn't a
    vs-RHP regular) and best call-up off the 26, each at a full season there.
  - Rotation: the next three starters, numbered 1-3 (not rotation spots).
    Each is the staff re-solved a starter short with the ones above him
    ruled out, so a reliever moving up (the pen re-sorted behind him) and
    a call-up rank together by what each adds to the staff over the empty
    spot. Columns: # · Player · Pen (his role, blank for a call-up, whose
    level badge says it) · WAR (as a starter) · Net. No backfill shown.
  - Bullpen: the best ten relievers off the 26, in a middle-relief spot.
- A minor leaguer's level shows as a badge after his name (no Lev
  column), so a call-up stands out.
- A name opens the existing player card (with its StatsPlus link): a side
  panel on desktop, full screen on a phone.
- Wording follows the app's voice: terse labels, no model internals ("LHP
  over X", not "nudge").

### Backend

- **"My org":** `leagues.my_org_id` in app.db (migration 10), set in
  Settings next to Organisation scope, or by the ★ beside the Org picker.
- **GraphQL** `roster(leagueId, orgId)` returns the lineups, bench,
  rotation, bullpen, next man up (`hitters`, `rotation`, `bullpen`), totals
  and callouts, built by `roster/plan.py`, which the CLI shares. It's solved on
  demand (~0.3s) and cached by snapshot time and org.
- The **Org → Players** and **Prospects** sub-tabs reuse
  `leagueSnapshotPlayers` with `groupBy: ORG`. No new queries.

### Decided (2026-11-22)

1. **Default tab:** Org, once "my org" is set. Players until then.
2. **Prospects:** the farm system rankings move under the Prospects tab.
   The prospect board stays a player ranking, beside Current under Players.
   Changed the same day: Farm Systems moved to the League tab, beside Roster
   WAR, and the Prospects tab went away.
3. **Bullpen roles:** CL (spot 1), SU (2–4), MR (5–8).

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
| 5a | League tabs (UI section above): `app-tabs`, the Org / Players / Prospects / Targets / Draft routes, redirects from the old links, toggles removed. Built 2026-11-22 |
| 5b | "My org" setting, GraphQL `roster(leagueId, orgId)`, the Roster page under Org. Built 2026-11-22 (migration 10 adds `leagues.my_org_id`) |
| 6 | v2: injuries, 40-man, moves list. Active view and Moves built 2026-11-22 (plans/roster-moves-plan.md); contracts and options open |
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

## Later: durability, toward a full-season projection

Raised 2026-11-22 by San Diego's CF. Reddon (injury-prone "Wrecked") starts
against both hands over Brewer ("Durable"): even against RHP, Reddon's +0.9
baserunning makes up Brewer's batting edge, and Reddon is +1.9 WAR against
LHP. The solve assumes everyone plays a full season, so Reddon's injury risk
costs him nothing.
- **Availability by proneness:** discount each player's starts by his
  expected games missed, and give the extra days to the backups. A fragile
  regular then needs a good backup, and a durable one is worth more.
  Starters' innings and the rotation's sixth man get the same treatment.
- **Rates:** games missed by Prone level, from StatsPlus injury history if
  it has it, otherwise a fixed table. Check what the API has first.
- **Where it matters:** in a full-season prediction engine (team WAR to
  wins, over 162 games with injuries drawn), more than in the healthy 26.
  This is the input that engine needs, so build it there and feed the
  expected availability back into the roster solve.

## Decided (2026-11-22)

1. **DH:** universal in yfmlb and WBF.
2. **Pool:** the whole org, minors included. Since 2026-11-23 (your
   call), Best 26 leaves off the injured by the Active view's rule: out
   over 15 days, or in the offseason not back by opening day.
   - On prod's WBF snapshot, 66 of 100 clubs' best 26 changes.
   - Tokyo drops the most, 5.9 WAR.
   - The league leaderboard and the header ranks follow the same rule.
3. **Lineup weights:** the league's LHP share of starts (0.29) for now.
   The schedule-based week ahead comes later (phase 7).
4. **Rest days:** 0.20 at C and 0.06 elsewhere.
5. **Lefties:** no minimum. A tuned penalty for an all-righty pen pushes
   for one when there's a decent option.
6. **Batting order:** in v1.
