# Plan: the active roster, and the moves that improve it

Built 2026-11-22 (your request): step 6 of plans/roster-optimizer-plan.md,
less contracts and options. The Best 26 view uses the whole org with
everyone healthy. This adds two Org sub-tabs:
- **Active:** the active roster as it stands, deployed optimally.
- **Moves:** the call-ups that add the most WAR to it.

Tabs: Org → **Best 26 · Active · Moves · Players · Prospects** (on phones:
Best, Active, Moves, Players, Farm).

## What StatsPlus gives us (checked live on yfmlb, 2026-11-22)

`/api/players/` carries, per player:

| Field | Use |
|---|---|
| `is_active` | On the active roster. Read only for players on the big-league club (team = org); affiliates have active rosters too |
| `Role` | OOTP's staff role: 11 SP, 12 RP, 13 CL (0 for hitters) |
| `injury_is_injured`, `injury_left` | Days until he's back |
| `is_on_dl`, `is_on_dl60` | On the injured list |
| `is_on_secondary` | On the 40-man |

Stored in the snapshot as `is_active`, `pitcher_role`, `injury_days`,
`on_il` and `on_40_man` (league_snapshot.SNAPSHOT_META_FIELDS). **A snapshot
pulled before this has none of them,** so Active and Moves ask for a
refresh.

Not in the API (the public client list was checked; the wiki page didn't
load): lineups, batting orders, depth charts, or the rotation order. The
closest are per-position fielding stats (`/playerfieldstatsv2/`) and past
games' starting pitchers (`/gamehistory/`). So **Active is the active roster
deployed the way the solve would**, not OOTP's actual lineup. "As used"
from the fielding stats is Later.

## Offseason

On 2042-11-07 every MLB club carries 23–41 players, all `is_active`: the
offseason roster is the 40-man, not a 26.
- **Over 26 active means offseason.** The view is the best 26 of the MLB
  roster ("Offseason · best 26 of 39 on the MLB roster").
- **Injuries are measured to opening day** (about April 1). A player back by
  then is available, so Morin at 105 days out in November still plays. In
  season, out over 15 days means unavailable; a day-to-day knock doesn't
  count.
- **A move** puts the player on the MLB roster (a 40-man spot), and the
  player he displaces only leaves the best 26. In season the 26 is full, so
  the displaced player goes down.

## Moves

Greedy, one side at a time (roster/moves.py):
1. Try the org's 8 best available players off the roster, each in its own
   solve, with the roster otherwise as it is. The solve picks who he
   displaces from his own side.
2. The best one is the move. The next step starts from the roster after
   it, so each move's WAR is what it adds on top of the ones before.
3. Stop below +0.1 WAR or after 6 moves. A player who didn't make the
   roster in one step isn't tried again.

An open roster spot (in season, under 26) takes a call-up with nobody sent
down.

It's quick (~0.3s an org), so it's solved on demand and cached by snapshot.
San Diego: active 53.3 → 54.2 with two moves, equal to its Best 26.

Each move shows who comes up, his level, a **40-man** chip if he isn't on
it, who he displaces, and the WAR it adds. Desktop also shows the running
total.

## Checked

- Moves close the gap: San Diego's two moves take it from 53.3 to its Best
  26 of 54.2. On Baltimore three moves add +1.3. Washington, with a −1.4
  bullpen, gets three pitcher call-ups.
- Tests cover:
  - the snapshot's status columns;
  - offseason vs in-season injuries;
  - a better call-up sending a regular down;
  - an open spot;
  - the GraphQL Active view and Moves.

## Later

- **Cross-side moves:** a 13th pitcher for a platoon bat. Today a call-up
  only displaces his own side.
- **Options and service time:** the API has no options remaining, so
  nothing checks whether a player can go down freely.
- **OOTP's roles beside ours:** `role` is in the data (SP / RP / CL) but
  not shown yet. Showing it would flag a starter the solve has in the pen.
- **"As used":** in season, each position's regulars from the fielding
  stats, beside the optimal deployment.
- **Durability** (roster-optimizer-plan.md, "Later: durability").
