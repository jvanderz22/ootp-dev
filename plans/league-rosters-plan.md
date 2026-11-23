# Plan: every org's best 26, league-wide

Proposed 2026-11-22. A follow-on to plans/roster-optimizer-plan.md. The
Roster page solves one org. This page solves all of them and compares them:
- a leaderboard of roster WAR, split into hitters, rotation and bullpen;
- each org's WAR at every lineup position, weighted by who actually plays
  there.

Status: all five steps built 2026-11-22: the leaderboard, with the
positions on it rather than a tab of their own (your call), and the
org's ranks in the Roster page header.
- `roster/league.py`, `positions()` and the staff split; CLI `python -m
  roster --league yfmlb --all`. The GraphQL `leagueRosters` already carries
  each org's positions, for step 4.
- Timed on Fly: 32 yfmlb orgs in 9.2s, so no process pool.
- The stored solve is stamped with the snapshot's version and fetched time,
  the league URL, and a hash of the roster, ranking and scoring code, so a
  deploy that changes the model re-solves.
- Phones: the nickname, or the club name when the nickname isn't one on its
  own ("Diablos Rojos", not "de CDMX").
- Placed under a new **League** tab (2026-11-22, below), not a tab of its
  own.

## What the solve already gives us

Both splits add up exactly. Nothing new has to be modeled.

- **Team WAR** = hitter WAR + staff WAR (`Plan.war`).
- **Rotation / Bullpen:** staff WAR = Σ `starter(p)` over the rotation +
  Σ `pen.war(p, k, lefties)` over the pen. Both terms come from
  `pitchers._read`. Baltimore, for example: SP 11.9 + RP 4.6.
- **By position:** hitter WAR is already a sum over positions, from
  `hitters._read`:

  ```
  WAR(p) = Σ_h w_h (1 − rest_p) war(starter_h, p, h)      the two starters
         + Σ_backups share · rest_p · blended(x, p)        their rest days
  ```

  w is vR 0.71 / vL 0.29. rest_p is 0.20 at C, 0.06 in the field and 0 at
  DH. Summed over the nine positions this gives the hitter total. Checked
  on yfmlb: the nine cells add to 28.88, the same as `Lineups.war`.
- **Playing time** at a position is each player's share of its games:
  - a starter against both hands: `1 − rest_p`;
  - a platoon starter: `w_h (1 − rest_p)`;
  - a backup: `share · rest_p`.

  So "SS: Henderson 94% · Ortiz 6%", or "1B: Diaz 67% (vR) · Ruiz 27%
  (vL) · Ortiz 6%".
- Bench players who don't back anyone up add 0. Pinch hitting isn't
  modeled, as on the Roster page.

## Cost: about 8 seconds a league

Measured on fly_data, reading the CSV once and running the hitter and
pitcher solves per org:

| League | Orgs | Solve |
|---|---|---|
| yfmlb | 33 | 8.4s |
| WBF | 41 | 6.4s |

- That's on a laptop. Fly's shared CPU will be slower, so measure it there
  in step 1.
- The league view skips the next-man-up solves.
- The org list is `list_league_orgs`, which drops free agents (org 0) and
  stub franchises.

Too slow to run on every request, but fine once per snapshot. Same pattern
as the league table:
- **On demand, with progress.** The first request solves the league under
  a lock and writes a progress line: "Solving rosters — 12 of 32 orgs". The
  page polls `leagueScoringProgress(method: "rosters")`, the same query and
  dict the league table uses.
- **Cached by snapshot.** Memory, plus `league_snapshots/<id>/rosters.json`
  stamped with `fetched_at`, so a restart or deploy doesn't re-solve.
- **Warmed after a refresh.** When a refresh finishes, solve in the
  background thread the refresh already runs on. Usually the page is ready
  before anyone opens it.
- **Each org's Roster page from the league solve** (added 2026-11-23):
  - Once the leaderboard is stored, a background thread builds each
    org's Roster page from the plans the solve already has. Building a page
    takes about 2s an org, mostly its batting orders and next man up.
  - It writes each page to `roster-pages/<view>-<org>.json`, with the
    leaderboard's stamp. A Roster page reads it before it solves, so it
    opens without a solve after a refresh, a restart or a woken machine.
  - Moves still solve on demand.

## The page

Changed 2026-11-22 (your call): a top-level **League** tab after Org holds
the views that rank the orgs against each other, and replaces the Prospects
tab:

**Org · League · Players · Targets · Draft**

League's sub-tabs: **Roster WAR · Farm Systems**. Roster WAR ranks orgs on
their 26, with the position breakdown on the same leaderboard; Farm Systems
ranks them on their farm (the old Prospects → Systems page). Routes:
`/league/:id/league` (opens Roster WAR), `/league/roster-war` (`?pos=SS`
for a phone's position), `/league/systems`. The old `prospects`, `system`
and `roster-war` links redirect.

### League → Roster WAR

| # | Org | WAR | Hit | SP | RP | |
|---|---|---|---|---|---|---|
| 1 | Los Angeles Dodgers | 56.3 | 38.1 | 13.0 | 5.2 | ▇▇▇▇▇▇▅▅▂ |
| 2 | … | | | | | |

- Sorted by WAR. Every column is sortable, and each split shows its league
  rank in small type ("38.1 ₃").
- A stacked bar shows hit / SP / RP, on one scale for every row, so a
  short bar is a weak roster at a glance.
- Your org's row is highlighted.
- A row opens Org → Roster for that org.
- A hole ("No SS vs LHP") shows as a ⚠ beside the org's name. Its tooltip
  is the Roster page's callout.
- **Phone:** # · Org (nickname only, "Dodgers") · WAR · Hit · SP · RP. No
  bar, no split ranks. That fits at 390px.

### Positions, on the leaderboard (built 2026-11-22)

**Desktop: nine columns after RP.**
- C 1B 2B 3B SS LF CF RF DH, after the parts. The stacked bar follows them
  on a screen 1300px or wider; narrower, it and its legend drop out, and
  from 641 to 999px the table scrolls sideways inside its box.
- Each cell is the org's WAR there. Its tint is its rank within that
  column, so DH and C aren't always cold. Use the `--ok` → `--tone-weak`
  tones the app already uses.
- Hover or tap a cell for who plays it, with their shares and WAR:

  ```
  SS  4.1 WAR  (#3)
  Henderson     94%   4.0
  Ortiz          6%   0.1
  ```

- Click a column header to sort by it.
- Your org's row is highlighted.

**Phone: one position at a time.**
- Tabs **WAR · C · 1B … DH** (sub-level `app-tabs` value items; all ten fit
  at 390px). WAR is the parts table.
- Under the chips, a ranked list: # · Org · WAR. The players and shares
  sit under the org name ("Henderson 94% · Ortiz 6%"), so no tooltip is
  needed.

### Roster page tie-in

The Roster header gets the org's league ranks once the league is solved,
for example "#4 · Hit #2 · SP #9 · RP #15". Each rank links to Roster WAR.
Nothing extra is solved for this: it's read from the league cache when
that cache is there.

Built 2026-11-22:
- **Where it shows:** the Best 26 view only, since the ranks are of the
  best 26. It reads "#1  Hit #1  SP #4  RP #2" beside the total, linking
  to Roster WAR.
- **When it shows:** only when the stored solve matches the current
  snapshot and code (`service.league_ranks`). Until the League tab or a
  refresh solves the league, the header has no ranks.

## Backend

- **`roster/league.py`:**
  - `solve_league(players_csv, orgs, progress)` reads the CSV once, splits
    the rows by org, and runs `hitter_program.solve` and
    `pitcher_program.solve` for each.
  - It returns one summary per org: `war`, `hitter_war`, `starter_war`,
    `reliever_war`, `holes`, and `positions`.
  - Each entry in `positions` is `[{position, war, players: [{player,
    share, war}]}]`.
- **`roster/plan.py`:**
  - `positions(lineups)` does the per-position sum above. The Roster
    payload and the league summary both use it, so the numbers match.
  - Split `staff.war` into `starter_war` and `reliever_war` on `Staff`.
- **`web/service.py`:**
  - `league_rosters(league_id)` handles the cache, lock, progress and
    file.
  - The refresh thread warms it.
- **GraphQL:** `leagueRosters(leagueId): LeagueRosters`, returning
  `{fetchedAt, teams: [RosterTeam]}`.
  - `RosterTeam` is `{orgId, orgName, war, hitterWar, starterWar,
    relieverWar, holes, positions: [RosterPositionWar]}`.
  - `RosterPositionWar` is `{position, war, rank, players: [{player:
    RosterPlayer, share, war}]}`.
  - Ranks are computed on the server so phone and desktop agree.
- **CLI:** `python -m roster --league yfmlb --all` prints the leaderboard
  and the position grid. Step 4 of the roster plan (optimal WAR vs win%)
  needs the same thing.

## Checking that it's right

1. Each org's leaderboard row equals its Roster page total, split for
   split.
2. The nine position cells add up to Hit, and each position's shares add
   up to 100%. Both go in tests/test_roster.py.
3. Eyeball check: the best and worst orgs at each position should look
   right to someone who knows the league.
4. Time the solve on Fly. If it's over ~30s, solve orgs in a process pool.

## Phases

| Step | Work |
|---|---|
| 1 | `positions(lineups)`, the starter/reliever split, `roster/league.py`, the CLI `--all`, tests; time it on Fly. Built 2026-11-22 |
| 2 | Service cache and progress, rosters.json, warm after refresh, GraphQL `leagueRosters`. Built 2026-11-22 |
| 3 | League → Roster WAR: the leaderboard, desktop and phone. Built 2026-11-22 |
| 4 | Positions on the leaderboard: tinted columns on desktop, position tabs on phones, the tap tooltip. Built 2026-11-22 |
| 5 | League ranks in the Roster page header |

## Later

- **Change since the last refresh.** `players.prev.csv` is already kept.
  Solving it would show "+1.8 since Nov 7" per org and per position.
- **Actual vs best 26.** Needs the real active rosters (roster plan step
  6). The gap says how well each org is run.
- **Standings beside WAR.** Needs W-L from StatsPlus. Not checked whether
  the API has it.

## Decided (2026-11-22)

1. **Placement:** a top-level tab after Org, then changed the same day to
   a League tab holding Roster WAR, Positions and Farm Systems.
2. **Name:** Roster WAR.
3. **Pitching by role:** not in the Positions grid. The leaderboard's
   SP / RP columns cover it.
