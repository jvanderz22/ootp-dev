# Plan: the season simulator

Asked for 2026-12-05 (your request): a season simulator built on the player
and roster projections, following good modeling practice, with the sims
regressed in whatever way fits best. It answers:
- each club's projected wins, run differential and the spread around them,
- division, playoff, pennant and title odds,
- from today: games already played count, and the sims cover the rest.

It's also where durability goes (plans/roster-optimizer-plan.md, "Later:
durability"): injuries are drawn by Prone level, and each player's expected
availability goes back into the roster solve.

## What we already have

| Piece | Gives the season sim |
|---|---|
| Roster solve (`roster/plan.py`), every org (`roster/league.py`) | The vs-RHP and vs-LHP lineups, bench, rest days, rotation, and bullpen by leverage |
| Batting-order Markov model (`roster/lineup.py`) | Runs a game for each lineup against each starter hand, with the opponent's matchup pen |
| Starter and reliever ERA (`roster/inputs.py`) | Runs allowed per inning, overall and by batter hand |
| Next man up (`roster/plan.py`) | Who fills in when a regular, a starter or a reliever is out, and what it costs |
| Game simulator (`roster/simulate.py`) | A check on the run model (it matches the Markov model within ~1.5 runs) |

No new player model is needed. Player talent stays ratings-only (your rule
from 2026-11-29). The season sim adds team-level parts on top: the
schedule, games, injuries, uncertainty and playoffs.

## Baseline (run 2026-12-05)

The league solve (Best 26, whole org) was run on the archived ratings and
compared with each club's real record. This is the scale of signal the sim
starts from.

| Ratings snapshot | Season | Clubs | Games | r(Roster WAR, W%) | r(last year's W%, W%) | Wins per WAR | Error left after luck |
|---|---|---|---|---|---|---|---|
| WBF 2122-04-11 (opening week) | 2122 so far | 40 | 67 | 0.85 | 0.74 | 1.67 | (too few games) |
| WBF 2121-06-06 (June) | 2121 | 40 | 162 | 0.86 | 0.78 | 1.67 | 0.034 W% (5.5 wins) |
| yfmlb 2042-12-11 (after the season) | 2042 | 32 | 162 | 0.79 | 0.64 | 1.12 | 0.027 W% (4.4 wins) |

What it says:
- **Ratings beat last year's record** in every case. The two later
  snapshots were taken during or after the season they predict, so they
  flatter the model. Only WBF 2122 is a fair forecast.
- **The WAR-to-wins scale can't be assumed.** In WBF one Roster WAR is worth
  about 1.7 wins, not 1: the model spreads WBF clubs too little. In yfmlb
  it's close to 1. So the sim regresses on fitted numbers, not on a fixed
  percentage toward .500. The fit can widen the spread as well as narrow it.
- **The talent error is about 4–6 wins a club,** after the coin-flip luck
  of 162 games (6.3 wins) is removed. Each sim draws it once per club. A
  sim without it gives playoff odds that are too sure of themselves.
- Runs line up less well than wins (yfmlb: r 0.49 for Hit WAR vs runs
  scored). That's probably parks, which shift runs both ways and cancel in
  wins. Parks are fitted below.

## The model, in layers

### 1. Team talent, in runs

For each club, from its roster solve:
- **Runs scored a game** vs RHP and vs LHP: the lineup's Markov runs, with
  rest days and the bench in. The same matchup pen as now.
- **Runs allowed:** the starter's runs over his innings (by stamina), the
  bullpen's over the rest, weighted by leverage spot, plus the team's
  fielding runs from the lineup.
- **Starter by name.** Each game knows who's starting, since the rotation
  cycles through the schedule. That matters most in the playoffs.

Runs, not WAR. WAR has replacement level and the league's spot prices
built in, while a game is won on runs. It also lets a starter's turn and
the opponent's hand change a single game's odds.

### 2. One game

- **Expected runs** for each side: its lineup against the other starter's
  hand and quality, then against the other pen.
- **Win chance** from the two run rates by Pythagenpat, with the exponent
  set by the league's run environment.
- **Home field and park,** fitted from game results (`/api/gamehistory/`,
  below): the home side's edge, and each park's run factor.
- A game is one draw, won or lost. Run differential is the expected runs,
  plus noise of the right size for it.

### 3. Calibration: the regression

This is the fit that "regressed however is most appropriate" comes down to.
- **Game level:** a logistic fit of results on the model's log-odds, plus
  home field. Its slope is the shrink factor. Below 1 pulls toward .500,
  above 1 spreads clubs out (WBF looks like > 1 today). The fit is per
  league, with the two leagues pooled toward each other while there's
  little data.
- **Talent uncertainty:** each sim draws each club's true strength once:
  the calibrated rating plus N(0, σ), and σ comes from the table above (~0.03
  W%). That's held for the sim's whole season, so a club's good and bad
  luck carry from game to game.
- **Fitted parameters are few** (slope, home field, σ, the Pythag exponent),
  because the backtest has about 110 club-seasons. Parks are shrunk toward
  neutral by how many games they rest on.
- Players get no extra shrinkage. Their projections are already calibrated
  by tier in the talent models.

### 4. Injuries and depth

- **Rates by Prone level** (Durable … Wrecked): games missed per season,
  from `dl_days_this_year` in the end-of-season snapshots, and from the
  injuries a snapshot records at each refresh. Prone levels next to each
  other are smoothed, so a thin level borrows from them. Pitchers and
  hitters are fitted apart if the data supports it.
- **By league** (your note, 2026-12-05): leagues run different injury
  settings, so each league's rates come from its own data, like the
  calibration. Pooling across leagues could at most borrow the shape across
  Prone levels, and only if the data shows the leagues share it. The rates
  live in the league's calibration, and the talent sd is refit per league
  with injuries in.
- **In a sim,** each player gets injuries drawn at his rate, with lengths
  drawn too. Players hurt now come back on their return date.
- **Depth:** a missing regular costs his next-man-up difference
  (precomputed, not re-solved for every injury). A missing starter brings
  in the rotation's next man up. A run of injuries at one position chains
  down the depth chart.
- **Back into the roster solve:** each player's expected share of the
  season played. A fragile regular then needs a good backup, and a durable
  one is worth more.

### 5. During the season

- **Games played are banked.** Standings come from game results, and the
  sims play only what's left on the schedule.
- **Today's rosters:** the Active view, with call-ups from the 40-man for
  injuries.
- **Record vs ratings:** the rest of the season is ratings only (decided
  2026-12-05). The record counts only in the games already banked.

### 6. Playoffs

- The format (clubs, byes, series lengths) isn't in the API, so it's a
  per-league setting (decided 2026-12-05):

  | League | Clubs per league | Byes | Series |
  |---|---|---|---|
  | yfmlb | 6 | top 2 division winners skip round 1 | 3 / 5 / 7 / 7 |
  | WBF | 8 | none | 7 / 7 / 7 / 7 |

  Seeding, read off the game log's playoff games (yfmlb 2041–42, WBF
  2120–21): the 4 division winners are seeds 1–4 by record, then the wild
  cards by record.
  - **yfmlb:** round 1 is 3v6 and 4v5. It reseeds after that: the 1 seed
    plays the lowest seed left.
  - **WBF:** 1v8, 2v7, 3v6, 4v5, then a fixed bracket: the 1v8 winner plays
    the 4v5 winner.
- Playoff games use a 4-man rotation and lean on the top of the pen.
- Odds: division, playoff spot, bye, pennant, title.

## Data

| Need | Source | Status |
|---|---|---|
| Schedule, results, starting pitchers | `GET /api/gamehistory/`: every MLB game with `date`, `played`, scores, `starter0/1` | Checked live 2026-12-05. Below |
| Divisions, standings | `GET /api/lgdata/` (`teams[].sub_league_id`, `division_id`, `standings`) | Checked live 2026-12-05: 2 leagues of 4 divisions each in both (yfmlb 4 clubs a division, WBF 5) |
| Ratings at the forecast date | Season archives (`league_snapshots/<league>/archive/`) | yfmlb 2042 (after the season), WBF 2121 (June), 2122 (opening week) |
| Injuries | `Prone`, `injury_days`, `on_il` in the snapshot; `dl_days_this_year` in `/api/players/` | Prone and the current injuries are stored. Season DL days aren't |
| Playoff format | You | Per-league setting |

The game log (checked live 2026-12-05):
- **Every big-league game since the league began:** yfmlb from 2020
  (58,502 games), WBF from 2100 (75,028). `game_type` 0 is the regular
  season, 3 the playoffs. One call returns all of it. `?year=`, `?lid=`,
  `?start=` and `?end=` narrow it (the wiki). One request every 5 minutes
  per team; an early one answers "Request too soon", which is why the first
  `?year=` try looked empty.
- **No schedule anywhere in the API** (second pass, 2026-12-05):
  - The wiki's full endpoint list has none.
  - `/gamehistory/` from today to the end of the season returns only the
    header, in both leagues.
  - `/lgdata/` standings have games played and, in yfmlb, `magic_number`
    163 on opening day, but no opponents.
  - The website's pages (`/team/53?page=schedule`) answer automated
    fetches with 403, and getting around the bot filter isn't on.
- **The schedule API (2026-12-30) replaced the grid below:**
  `/api/schedule/` has every game of the loaded season, played or not, with
  its real `game_type`. yfmlb 2043 comes back the same: 480 spring games and
  2,592 regular-season ones. `season/schedule.py` reads it now and stores
  the same file.
- **The schedule grid (your find, 2026-12-05):** OOTP's own HTML reports
  on StatsPlus are public static files, and
  `reports/news/html/leagues/league_<lid>_schedule_grid.html` has the whole
  season on one page (yfmlb league 153, WBF 100; `season/schedule.py`):
  - One row a date (month and day, no year), one column a club. A cell
    names the opponent and links his club id. `gh` means the column's club
    is home, `ga` away, `go` an off day. All 6,144 yfmlb cells agree with
    their mirror cell, and on 4/10 the `gh` clubs are the scoreboard's home
    clubs.
  - It includes spring training (3/2–4/2 in both leagues). The regular
    season starts after the first league-wide break of 2+ days before May:
    yfmlb 2043 has 480 spring games, then 2,592 regular-season games from
    4/6 to 10/4, 162 a club.
  - Checked against WBF 2122's 1,839 games played: 99.9% are on the grid on
    the same day with the same home club, and every grid game up to the
    league date was played.
  - Stored per season (`league_stats/<league>/schedule/<season>.csv`,
    `python -m season.schedule <league> <season>`). The sims play the grid
    from the forecast date on, after the games banked.
- **Fallback, when no grid is stored:** last season's schedule (same
  matchups and home/away), less the games already played between each
  pair. Its cost was measured by projecting a season on its real schedule
  and on the year before's:

  | Projected from | Games left | Wins off per club, sd | Most off |
  |---|---|---|---|
  | yfmlb opening day 2042 | 2593 | 1.0 | 2.1 |
  | WBF opening day 2121 | 3241 | 1.3 | 2.5 |
  | WBF 2121-06-06 | 2157 | 1.1 | 3.0 |

  The schedule is redrawn every season: 77–90% of yfmlb's home/away
  pairings repeat year to year and almost none of the dates, while WBF
  repeats 83–99%. The format itself changes too (yfmlb went from 20 games
  within a division in 2040 to 16–18 in 2041), and the interleague
  opponents rotate, so the real schedule can't be rebuilt from the
  league's structure.
- **`/ballparks/`** (JSON) has OOTP's own park factors for every club:
  `avg_r` / `avg_l` (by batter hand), `d`, `t`, `hr_r` / `hr_l`, plus
  capacity, roof and surface. They're the game's settings, so they can
  replace the parks fitted from home/road runs (yfmlb's are real, WBF's
  near neutral either way).
- **`runs0` / `starter0` are the away club's,** `runs1` / `starter1` the
  home club's, the reverse of the public client's notes. This was checked
  against the 2042 stats: runs scored match club by club, and `starter0`
  pitched for the away club in 489 of 489 games matched.
- Home clubs won 56% in yfmlb 2042.

Forecast snapshots kept so far (fly_data, `league_snapshots/<league>/forecast/`):
yfmlb 2043-04-06 (opening day 2043, with roster columns) and WBF 2122-06-20.

Two fixes to the data so the backtest grows each season:
- **Archive on opening day,** with the roster columns (`is_active`, `on_il`,
  …). The current archives don't have them, so the backtest can only use
  Best 26. Already handled going forward: the app archives the first
  snapshot on or after April 8 (`league_snapshot.SEASON_SNAPSHOT_FROM`),
  and snapshots carry the roster columns now.
- **Store each season's game log** when it's pulled, like `league_stats/`.

The API calls run **on the Fly machine**, never locally, because of the
token rotation (fly-data notes).

## Engine

- **Vectorized numpy:** every sim at once, one schedule day at a time. Each
  club's per-game numbers are computed once, then indexed by the day's
  starter and opposing hand.
- **10,000 sims.** A 50% odds number has a Monte Carlo error of 0.5 points.
  The seed is fixed per snapshot, so the same data gives the same answer.
- **Cost:** the roster solves are the expensive part, and they already run
  on the league's Solve button. The sim reads their stored result and should
  take a few seconds. It runs on a button and is stored, not run in the
  refresh, because of the Fly CPU budget.
- `season/` package and a CLI: `python -m season --league yfmlb [--data-dir
  fly_data] [--sims 10000]`.

## Checking that it's right

- **Out of sample:** fit on one league-season and test on another, then the
  other way round. Report both.
- **Forecast date:** use only what was known that day. The yfmlb 2042
  archive was taken after the season, so it's an in-sample check, never a
  test.
- **Against simple baselines:** every club at .500, last year's W%, last
  year's Pythag. The sim has to beat all three on wins error.
- **Game probabilities:** log loss and Brier, with a calibration table by
  decile. When the model says 60%, that side should win about 60%.
- **Spread:** the 80% interval on wins should hold about 80% of clubs,
  and the sims' spread of W% should match the real one.
- **Bookkeeping:** league wins = league losses; each club's mean wins ≈
  its calibrated rating over its schedule.
- **Rest of season:** from a date mid-season (from the game log), the sims
  against what happened next.

## Phases

| Step | Work |
|---|---|
| 0 | Live check of `/gamehistory/` and `/lgdata/` on the machine. Store the game log and divisions per season. Opening-day archive with roster columns |
| 1 | Team run model: runs scored and allowed from the roster solve, per game by starter and hand. Check team RS/RA against the stats, with parks |
| 2 | Calibration fit on the backtest seasons: slope, home field, Pythag exponent, σ. Report vs the baselines |
| 3 | Season engine: schedule, rotation turns, banked games, 10k sims, standings odds. CLI |
| 4 | Injuries by Prone and depth from next man up. Expected availability back into the roster solve |
| 5 | Playoffs: per-league format setting, playoff rotation and pen, title odds |
| 6 | App: a League → Standings tab (projected W-L, run diff, odds), on a button, stored |

All six steps built 2026-12-05 (below). Step 4's injury feedback into the
roster solve (expected share of the season played) is still open.

### Injuries (step 4)

`season/injuries.py`, fit in `season/artifacts/injuries_v1.json`
(`python -m season.injuries --data-dir fly_data`).

**Data.** StatsPlus keeps no injury history. `dl_days_this_year` only counts
big-league IL days (levels A to R read 0 while 5% of them are on the IL).
Past-date ratings carry no injuries. So the history is the snapshots'
injuries (who's hurt, days left), now logged at every refresh
(`league_stats/<league>/injuries/<date>.csv`, levels MLB to R). Seeded with
what there was:
- WBF: 2122-06-20 (the forecast copy) and 2122-07-20 (pulled on the
  machine), 8,100 players each.
- yfmlb: 2043-04-06, opening day. It's still there; no in-season log yet.

**Model**, fit by maximum likelihood on WBF's two logs:
- An injury lasts a day plus a lognormal, by side. Its median moves with
  Prone (×1.45 a level). The lengths come back from the days left on
  injuries in progress: one caught part-way has density S(r)/E[L].
- Hazards by side and Prone, smoothed across neighboring levels. Hurt on a
  date: 1 − exp(−λ C(t)), counting from opening day. Steady state fit
  badly: the share hurt in June is below the long run, because season-long
  injuries keep piling up.
- From one log to the next, a healthy player gets hurt with
  1 − exp(−λ C(days between)).

| WBF | Iron Man | Durable | Normal | Fragile | Wrecked |
|---|---|---|---|---|---|
| Hitters: injuries a season | 0.18 | 0.34 | 0.70 | 1.49 | 2.94 |
| Pitchers | 0.12 | 0.35 | 1.11 | 3.22 | 5.39 |

- Median length (Normal): hitters 5 days, pitchers 3, with heavy tails
  (sigma 1.6 and 2.2).
- A Normal hitter is out 4.8% of the season, a Normal pitcher 7.0%.
- Check, new injuries 6/20 → 7/20 against the fit: Durable to Wrecked
  within noise. Normal is about 20–30% above (hitters 129 vs 113,
  pitchers 154 vs 117), which suggests the hazard rises through the season.
  Refit as logs come in.

**yfmlb** borrows WBF's fit ×1.5 (your call, 2026-12-05: yfmlb injures
more than WBF), refit once it has in-season logs.
- Its opening day can't set the level: even if spring injured like the
  season, it would come out below WBF (Normal hitters 0.10 a season vs
  0.43). Spring injures far less.
- Its pattern across Prone is steeper than WBF's (likelihood ratio:
  hitters p 0.03, pitchers p 0.05). But opening day mixes spring injuries
  with long ones left from 2042, which load onto Fragile players. Taken at
  face value it would give a Fragile hitter about 6 injuries a season. Not
  used.

**In the sim:**
- Each club carries its players whose absence moves its runs, each valued
  against the next man up (`season/teams.py`):
  - a regular: his batting, running and fielding runs over the best
    hitter left at his position, per lineup
  - a starter: his slot, the depth chart (`rotation_next`) taking it over,
    the k-th starter out going to the k-th man up
  - a reliever: the pen ERA he saves over the best arm off the 26
- Today's injured are out to their return dates.
- Hurt players off the 26 (out past 15 days) come back on their date and
  add what they're worth then. Before, they were left out for the season:
  Delhi gets a bat and a starter back in 4 weeks, +2.3 wins.
- The league's long-run injury losses are centered out of the runs, since
  the runs fit was made on healthy profiles against games played hurt.
- The spread a season's injuries alone make (0.006 W%, about 1 win, in
  both leagues) comes out of the talent spread in quadrature: 0.039 →
  0.0386.
- 1,000 injury seasons are drawn, and each sim plays one of them (its games
  and talent are still its own): 7s for 10,000 sims, against 53s for one
  injury season a sim.

**Effect:** club projections move by 0.5–0.75 wins (sd), −1.9 to +2.3.
Playoffs still use the healthy top 4.

### The app (step 6)

- **League → Standings** (`pages/standings/`). Each division shows the
  record so far (once games are played), projected W and L, the 10–90 range
  of wins, RS and RA, then Div, Post, Bye (formats with byes), Pen and
  Title. On phones: nicknames, with the record and range under the club,
  and W, Div, Post and Title.
- **Runs on the Simulate button.** `simulateSeason` → `web/service.py`
  `simulate_season`:
  - the Best 26 run profiles: solves the league first when it hasn't been
  - pulls this season's games (every season the first time) and the
    schedule grid
  - 10,000 sims, stored as `season.json` in the snapshot dir
- **Stamped** by the rosters stamp, the `season/` code hash and the playoff
  format. `leagueSeason` never runs and reports `stale`. Progress shows
  under `leagueScoringProgress(method: "season")`.
- **The run profiles come with the Roster pages.** The Best 26 solve's
  background pages job reads each club's offense from its stored best
  orders and writes `season-teams.json`. A batting-order search costs about
  0.6s a lineup on Fly, so the sim never searches.
- **Pulls are tolerant.** StatsPlus allows one game-log pull every 5
  minutes per team. A refused pull is fine when games are stored. With no
  grid, the sim falls back to last season's schedule, shown as an "Est.
  schedule" chip.
- **Playoff format is a league setting** (Settings → league → Playoffs):
  - Built-in, or clubs a league, byes, series ("3/5/7/7") and reseed
  - checked by `season/playoffs.from_dict`
  - stored in `leagues.playoff_format` (migration 13)
- **Checked on real data** (a scratch copy, the 2043-04-06 snapshot): 67s
  including the Best 26 solve, using the grid. Same numbers as the CLI
  (Toronto 94.5).

## Built (2026-12-05)

`season/` package, CLI `python -m season --league yfmlb --data-dir fly_data`
(about 3 seconds for 10,000 sims once the clubs are solved).

| File | What it does |
|---|---|
| `season/games.py` | Fetch and store the game log (`league_stats/<league>/games/<season>.csv`, sides named) and lgdata; `python -m season.games <league>` on the machine |
| `season/teams.py` | Each club's run profile from its best 26: offense vs each starter hand (Markov runs of the best order), the five starters (ERA, innings by stamina), the pen's ERA, fielding runs |
| `season/fit.py` | Park factors, the runs and wins fits, the leave-one-out checks; writes `season/artifacts/calibration_v1.json`; `python -m season.fit --data-dir fly_data` |
| `season/sim.py` | Schedule (banked + the grid's rest, else last season's), game odds, talent draws, wins, division / playoff / bye / pennant / title odds |
| `season/schedule.py` | The season's schedule from OOTP's schedule grid report (`league_stats/<league>/schedule/<season>.csv`), spring training split off |
| `season/playoffs.py` | The formats (yfmlb, WBF, or the league's own setting) and the bracket, every sim at once |

Fixed on the way: the roster solve read every league's players with the
default (yfmlb) models. `roster/inputs.read` now takes the league, so WBF's
Roster pages and Roster WAR score on WBF's own fits (they redo themselves:
the stored solves are keyed by the code's hash).

### Parks

How well one season's home/road run ratio repeats the next, over the ten
seasons before:

| League | One-season sd | Year to year r | 3-season range after shrinking |
|---|---|---|---|
| yfmlb | 0.137 | 0.63 | 0.91–1.19 |
| WBF | 0.086 | 0.13 | 0.98–1.04 |

yfmlb's parks are real and stable (one plays at 1.5x before shrinking).
WBF's barely repeat, so they're shrunk almost to neutral. The shrink is the
measured r stepped up for three seasons pooled (Spearman-Brown).

### The fits

Runs a club scores in a game (park-adjusted, over the league's runs the
season before), against the features:

| Fit on | Offense | Opp. pitching | Opp. fielding | Home (runs) |
|---|---|---|---|---|
| WBF 2121 + 2122 | 0.93 | 1.51 | −1.10 | +0.35 |
| yfmlb 2042 | 0.74 | 0.99 | −2.23 | +0.28 |

- Offense near 1: the Markov runs are on the right scale.
- Pitching above 1 is expected: the ERA model leaves out unearned runs.
- Fielding counts 1–2x what the value model's fielding runs say.

Wins: logit P(home) = home + slope x logit(Pythagenpat odds). WBF: home
+0.09, **slope 1.20** (the ratings spread WBF's clubs too little); yfmlb:
home +0.14, slope 0.95.

### Out of sample (leave one league-season out)

| Test | Games | Log loss: home rate | Model | Talent left |
|---|---|---|---|---|
| yfmlb 2042 (in-sample ratings) | 2593 | 0.6859 | 0.6803 | 0.038 W% (6.2 wins) |
| WBF from 2121-06-06 | 2157 | 0.6870 | 0.6578 | 0.052 (8.4) |
| WBF from 2122-04-11 | 1745 | 0.6829 | 0.6590 | 0.020 (3.2) |

- Against last year's W% (regressed 30%) on the same games, from the first
  pass (each fit on one other league-season):
  - Game level: WBF 2122 0.6607 vs 0.6614 and WBF 2121 0.6561 vs 0.6593,
    so about even and better.
  - yfmlb 2042 (fit on WBF): 0.6803 vs 0.6765 with the rotation in turn,
    slightly worse. With the actual starters it's 0.6752, slightly better.
    So who starts each game matters, and the sim doesn't know the real turn.
  - Club level the model is better in every case: talent left 3.2–7.4 wins
    against 5.3–10.0.
- The calibration tables by quintile track within about 4 points.
- **Talent sd drawn in the sims: 0.039 W% (6.3 wins), pooled.** It already
  takes in the season's injuries, since the healthy 26 was what missed. When
  step 4 draws injuries, it has to be refit with them in, or they count twice.

### First forecasts

- yfmlb 2043 from opening day (2043-04-06): San Diego 97 wins, Toronto 95,
  Cincinnati 93 at the top; Washington 61 at the bottom. Club means spread
  8.4 wins (sd), each club's sims 8.8.
- WBF from 2122-06-20 (1,345 games banked): Seoul 114.5, Rome 113.1.
- Checks: every sim's wins add up to the games played; 12 (yfmlb) and 16
  (WBF) playoff spots and one title a sim.
- A few WBF clubs play 163–165: a banked game between clubs last season
  never paired comes off the rest only when both clubs are over their count.
  With the schedule grid stored (since 2026-12-05) every club plays
  161–162 and the rest is the real schedule.

### Left for later

- Every forecast is in-sample for yfmlb until 2043 games are played; refit
  with `python -m season.fit` as seasons come in (the opening-day archive
  adds a case each season).
- The rotation starts from the ace for every club; the real turn isn't in
  the API.
- Pythagenpat's exponent is the standard 0.287, not fitted.
- Injuries:
  - Refit `python -m season.injuries` as the refresh logs build up, on the
    machine's data. yfmlb gets its own fit once it has in-season logs.
  - The WBF seed logs are only local (fly_data).
  - A hazard that rises through the season (the 30-day check), and age.
  - The playoffs, played healthy.
  - Expected availability back into the roster solve.

## Decided (2026-12-05)

1. **Fully ratings-based.** No record or run differential in the talent,
   at any level. Games played are only banked.
2. **Optimal choices** for lineups, rotation and pen in this version. The
   AI's gap goes into the calibration.
3. **Playoffs are a league setting:** yfmlb 6 clubs a league, the top 2
   division winners get a bye, series 3/5/7/7; WBF 8 clubs a league, every
   series best of 7.
4. **Ratings and rosters fixed** at the snapshot for v1.

## Questions (answered above)

1. **Record during the season.** Should the rest-of-season sims also lean on
   how a club has actually played (its run differential, shrunk toward the
   ratings by a fitted weight)? It's a club-level stat blend, not a
   player-level one, but it's close to what you turned down for players.
   Default: ratings only, games played banked. Phase 2 can measure whether
   the record adds anything once the game log is in.
2. **Whose lineup.** The sim deploys each club's roster the way our solve
   would. The AI's real lineups and rotations are worse than that. Fit that
   gap in the calibration (default), or model the AI's choices?
3. **Playoff format** for yfmlb and WBF: clubs per league, byes and series
   lengths.
4. **During the season,** ratings and rosters stay as of the snapshot:
   no development, trades or call-ups past injury cover. Fine for v1?
