# Plan: the batting order

Built 2026-11-22 (your request): research on lineup construction, applied
to the Roster page's two lineups. Code in `roster/lineup.py`; the lineups
come from `roster/plan.py` `_lineup`.

## What the research says

- **The effect is small.** The best order is worth about 5–15 runs a season
  over a typical one, about a win at most. A FanGraphs experiment put the
  best-to-worst order for the same nine at about 26 runs a season (Studeman,
  THT, ["Constructing
  Lineups"](https://tht.fangraphs.com/constructing-lineups/); FanGraphs, ["How
  Significant Is Batting
  Order?"](https://blogs.fangraphs.com/how-significant-is-batting-order/)).
- **Plate appearances:** each slot down the order bats about 0.1 PA a game
  less, or ~20 a season.
- **The Book (Tango, Lichtman, Dolphin), chapter 5:**
  - Your three best hitters bat 1st, 2nd and 4th.
  - The leadoff man is the best on-base hitter, and power matters less
    there.
  - #3 bats most often with two out and nobody on, so every event but the
    home run is worth less there than in any other top-five slot. The 4th
    and 5th best hitters bat 3rd and 5th, with the better of them 5th.
  - Slots 6–9 go in descending order.
  - The run values by event and slot are its Tables 51–52. They're only in
    the printed book, so they aren't used here.
- **On-base over speed at leadoff.** The modern leadoff man walks and hits
  for power; speed matters less. Teams now bat their best hitters 1st and
  2nd far more often than they did.
- **Stacking lefties (Baseball Prospectus).** Carleton (2014, ["Should teams
  worry about lineup balance?"](https://sabr.org/?p=50293)): a matchup lefty
  makes lefty hitters slightly worse, not useless. A BP lineup simulation put
  three lefties in a row at about a quarter of a win.
- **The three-batter minimum hasn't changed much.** Platoon-advantage PAs
  held steady after it, and specialists are used a little differently
  (Goldstein 2020; Arthur 2021). A lefty who fails against his lefty has to
  face the righty after him (FanGraphs, ["The Three Batter Minimum Rule's
  Biggest
  Dilemma"](https://blogs.fangraphs.com/the-three-batter-minimum-rules-biggest-dilemma)).
- **Platoon-heavy vs balanced lineups** perform about the same league-wide;
  a platoon tilt pays more against weaker pitching (Teply 2026, ["Do Platoons
  Actually
  Work?"](https://mtheblindperspective.substack.com/p/rethinking-modern-baseball-lineup)).
- Most of BP's lineup work is paywalled. You have a subscription; the
  articles to pass along are listed under "Reading list" below.

## What we do: a Markov model of the game

Rather than a fixed rule per slot, `roster/lineup.py` scores any order by
playing it:
- **The game:** each batter's per-PA events take a half-inning through the
  24 base-out states. Nine innings make a game, and each inning starts with
  whoever follows the last out. This is the standard tool in the lineup
  literature (Bukiet, Harold and Palacios). Runs a game come out exactly,
  not simulated.
- **Events:** walk (with HBP), single, double, triple, HR, K, other out,
  against each pitcher hand, from the hitter talent model (his splits, else
  the expected ones for his batting hand).
- **The opponent's bullpen** (added 2026-11-22, your idea):
  - The starter goes 5.6 innings: the value model's workload fit for a
    60-Stamina starter.
  - After that, relievers face three batters at a time (rebuilt 2026-11-30;
    it was one reliever an inning). Each three in a row draws the hand they
    hit worse, 70% of the time. Otherwise it's whoever's up, at the league's
    28.4% lefty relievers (yfmlb, 83 of 292).
  - The chain doesn't know where a reliever came in, so a hitter's chance
    of facing a lefty averages the three threes he's in. So bunched hitters
    who can't hit the same hand give a matchup reliever three in a row.
  - It also rewards the counter you raised: a righty slotted where an
    opponent would bring in a lefty gets the platoon edge, because the
    reliever faces everyone due up that inning.
- **Baserunning:** the lead runner takes the extra base on a hit, tags from
  third, or is doubled off at rates scaled from a 20 to an 80. Each base's
  runner is a blend of the hitters batting ahead (rebuilt 2026-11-30; it
  was the man just ahead). The double play uses the batter's Speed; the
  extra base uses RUN. Steals, errors and wild pitches aren't modeled.
- **Exact innings:** each inning is an absorbing chain that cycles through
  the order, so its runs and the next leadoff solve exactly on one lap
  (24-state solves, no truncation).
- **Search:** start from the usual pattern (`hitters.order`) and from best
  to worst by wRC+. Swap two hitters, or move one to another slot, while
  anything scores more. About 1s a lineup, with the math library held to
  one thread (it's thousands of tiny solves).

Checks:
- **Scoring:** nine league-average hitters score 4.44 runs a game.
- **Plate appearances:** 4.74 PA a game for #1 down to 3.86 for #9, 0.11
  a slot, or 143 more for #1 than #9 over a season.
- **The Book's #3 vs #5:** a walk, single or double is worth less batting
  3rd than in any other top-five slot. HR and doubles are worth the most
  4th and 5th.
- **All 32 yfmlb orgs:** the best order gains a median of 4.5 runs a season
  over best-to-worst by wRC+ (max 10.8), and 3.6 over the usual pattern.
  The best hitter bats 1st–4th in 58 of 64 lineups.
- **Exhaustive:** San Diego vs RHP, all 362,880 orders. The search finds
  the best one exactly (5.878 runs a game). The best order is 34.8 runs a
  season over the worst, near the ~26 the FanGraphs experiment found.

Matchup relievers, all 64 yfmlb lineups:
- **What they cost** (against a pen that doesn't play matchups): a median of
  6.6 runs a season, from 0.9 to 39.6.
- **It's the mix, not the order:**

  | Lefties in the lineup | 0 | 1 | 2 | 3 | 4 | 5 |
  |---|---|---|---|---|---|---|
  | Runs a season the pen takes | 9.1 | 4.9 | 4.4 | 7.6 | 10.8 | 23.7 |

  Ordering with the pen in mind changes 26 of 64 orders but gains a median
  of 0 runs, at most 6.4. That agrees with BP's quarter of a win.
- **Most exposed:** San Diego vs RHP (39.6, five lefties, four in a row in
  2–5), the White Sox (25.4), the Diablos Rojos (19.6) and the Twins (17.6).

## Our own simulation (`roster/simulate.py`)

A Monte Carlo game, to check the Markov model and to go where it can't:
- **Runners by name:** each runner's own baserunning decides the extra base.
- **The opponent's bullpen, batter by batter:** the three-batter minimum,
  then a switch when the next three are worse against the other hand.
- **Our pinch hitters:** against a reliever, an unused bench bat hits when
  he's 0.02 runs a PA better against that hand (about 16 points of wRC+)
  and can play the position. He stays in. At most three a game (two when
  the runs below were taken). The backup
  catcher stays put.

`python -m roster --league yfmlb --org 53 --simulate 20000` prints each
lineup in both models.

It agrees with the Markov model:

| | Simulated | Markov |
|---|---|---|
| Nine average hitters | 4.409 ± 0.021 R/G | 4.436 |
| San Diego vs RHP, best order | 5.487 ± 0.024 | 5.495 |
| Matchup relievers' cost, SD vs RHP | 37.0 ± 6 R/yr | 39.6 |

Its order gain over wRC+ order runs a little higher (+10 ± 4 against +5).

Pinch hitting (20,000 games, runs a season):

| | vs RHP | vs LHP |
|---|---|---|
| San Diego | +10.7 | +10.0 |
| White Sox | +15.2 | +7.4 |
| Baltimore | +14.1 | +10.2 |

- **At two a game,** a bench of opposite-handed bats takes back a good part
  of what matchup relievers cost. That's an upper end: the fielding change
  isn't scored.
- **At one a game,** used at the first chance, it's worth about nothing.
  The value is in picking the spot, which needs the score and inning
  leverage the simulator doesn't track yet.

Platoon: each lineup is ordered on its own hand's events, so a platoon bat,
or a hitter whose on-base or power swings with the hand, lands in a
different slot against RHP than against LHP. In San Diego's lineups,
Avelar bats 4th both ways, but Davis goes from 5th vs RHP to 9th vs LHP.

## Pinch hitting in the roster solve (built 2026-11-22)

The bench used to be valued only for rest days. Now the hitter program
(`roster/hitters.py`) credits pinch hitting too:
- **The flows:** a bench bat can hit at a position he plays (or DH) for the
  starter there, against a reliever of either hand. He gains the difference
  in batting WAR a PA, less a margin of 0.02 runs a PA, over 1.3 PAs.
- **He stays in.** His glove replaces the starter's for the last third of
  the game, so a bad glove doesn't pinch hit at a position he can't field.
- **Limits:** once a game for each bench bat, and only in games he doesn't
  start. Three pinch hits a game in all. The backup catcher stays put.
- **The relievers he faces depend on the lineup.** For each three in a row,
  the opponent brings the worse hand 70% of the time, otherwise lefties at
  the league's 28.4%. The solve runs on the league's mix, then again on the
  mix against the lineups it picked.
- **It's linear,** so it fits the MILP: each lineup spot's starter is one
  binary, and the flows pair the pinch hitter with whoever starts there.
- **Starters face the same relievers** (fixed 2026-11-23, your catch):
  - A starter's PAs against the bullpen count at that mix, not at the
    starting pitcher's hand. That's 38% of his PAs, the innings after the
    starter's 5.6 (`start_war`).
  - Before the fix, a righty who crushes lefties was only paid for it off
    the bench. Moscow (WBF) sat Josef Rzehak (107/140 wRC+ vR/vL, a good
    2B glove) against righties so he could pinch hit late. It started Omar
    Bin Hatim, a first baseman, at 2B in his place, 0.03 WAR ahead.
  - Now Rzehak starts at 2B and Bin Hatim drops off.
  - Club hitting WAR is down a median 0.9 in yfmlb and 0.5 in WBF. Every
    lineup now pays for the matchup relievers it draws.
  - The best 26 changes for 23 of 32 yfmlb clubs and 76 of 100 WBF clubs,
    most by a platoon or position swap.
  - Pinch hitting falls to a median 0.33 WAR a club in yfmlb (from 0.51).
  - San Diego drops the most, 2.9 WAR: its lefty-heavy vR lineup draws
    lefty relievers. Chad Jackson now catches both ways, Danny Swanson
    (101/62) drops off, and Bill Montelongo is back as C2.
  - The tables and the San Diego notes below are from before the fix.

Calibration against the simulator, eight yfmlb orgs at two a game:
- Before the glove was scored, the solve credited about 70% of the
  simulator's runs, and ranked the orgs about the same.
- The gap is mostly the margin. The solve charges it; the simulator, an
  upper end, doesn't.

All 32 yfmlb orgs, glove scored:

| Pinch hits a game | WAR a club, median (range) | Rosters that change |
|---|---|---|
| 1 | 0.4 (0.0–1.0) | 7 |
| 2 | 0.5 (0.0–1.4) | 9 |
| 3 (what's used) | 0.5 (0.0–1.4) | 10 |

- **The cap is three a game** (your call: two or three is how a bench is
  best used). It rarely binds. Each bench bat hits once a game, and the
  margin and the glove decide the rest.
- **San Diego** also carries Jose Arellano (R, 91/120 wRC+ vR/vL) over Randy
  Intravaia, to hit for its lefties against left-handed relievers.
- **San Diego platoons its catchers:**
  - Danny Swanson (L, 101/62 wRC+ vR/vL) catches against righties.
  - Chad Jackson catches against lefties, and in the other games hits for
    Swanson against a left-handed reliever, then catches.
  - Bill Montelongo, the glove-first backup in A ball, drops off.
  - The hitting is +0.7 WAR, 0.55 of it Jackson's pinch hitting.
- A platoon side changes too: a platoon bat can start at 1B against lefties,
  so the regular there hits for him against a right-handed reliever.

On the pages:
- The Roster page's bench has a **PH** column (WAR).
- The League leaderboard has a **PH** column after DH. Its tooltip gives
  each pinch hitter's share of games. With it, the ten columns add up to Hit.

## Runners and the bullpen, rebuilt (2026-11-30)

Your question: why San Diego's vs-RHP order led off Tohias Melendez (Speed
20, RUN 25) and batted five lefties in a row, 2nd through 6th.

**Who's on base.** The simulator's runners by name, eight yfmlb clubs'
lineups: the share of the time each base's runner bats so many slots ahead.

| Base | 1 ahead | 2 | 3 | 4 | 5 |
|---|---|---|---|---|---|
| 1st | 72% | 23% | 6% | | |
| 2nd | 24% | 44% | 26% | 7% | |
| 3rd | 6% | 31% | 37% | 21% | 6% |

- The old model read every runner as the man just ahead, so a slow
  leadoff man's legs were charged only on #2's hits.
- Now each base blends those hitters (`RUNNER_AHEAD`). The rates are linear
  in a runner's rating, so the blend is exact for a mix over who's on.
- It barely moved San Diego. Even with runners tracked by name, the
  simulator with no matchup relievers has Melendez worth about 4 runs a
  season leading off: he bats with the bases empty, out of double plays.

**The bullpen was the gap.**
- With matchups off, the Markov game and the simulator agreed on moving
  Melendez: -4.2 and -3.0, -4.5 and -4.6 runs a season.
- With them on, the simulator had the alternatives 3-5 runs better than the
  Markov game did. One reliever an inning missed what three batters at a
  time do to a run of lefties: about 2.5-3.5 runs a season for each three
  in a row, near BP's quarter of a win.
- Now each three in a row draws its reliever, as in the simulator and the
  hitter program. The pen's cost on a toy nine (five platoon lefties, four
  platoon righties, runs a season):

| Order | Simulated | Markov now | Markov before |
|---|---|---|---|
| Lefties bunched | 49.2 ± 3.2 | 51.9 | 32.0 |
| Alternated | 27.1 ± 3.2 | 27.0 | 13.7 |

**San Diego vs RHP** (live, active roster), runs a season against the old
order (Melendez, Williams, Potthoff, Avelar, Davis, Koch, Reddon, Mcalpine,
Jackson):

| Order | Markov now | Simulated |
|---|---|---|
| Avelar 1, Melendez 2 | -0.1 | -0.1 ± 2.4 |
| Potthoff 1, Melendez 2 | +1.0 | +0.1 ± 2.4 |
| Avelar 1, Melendez 4 | -0.2 | +1.2 ± 2.4 |
| Potthoff 1, Avelar 2, Melendez 4 | +0.2 | +0.7 ± 2.4 |
| Melendez 5th | -0.2 | -1.4 ± 2.4 |

Before, the Markov game had all of these 2.5-4.6 runs behind.
- The new best: Potthoff, Melendez, Williams, Avelar, Davis, Reddon, Koch,
  Mcalpine, Jackson. Simulated +2.2 ± 2.4 over the old.
- Avelar 1st through 4th is within about 1.5 runs. The top of this order
  is a near tie, not a finding.

**All 64 yfmlb lineups:** the best order's gain over wRC+ order is a median
5.3 runs a season (max 15.5), from 4.4 (12.3). The pen's cost is a median
6.7. The best hitter bats 1st-4th in 59. A lineup's solve is 0.41s, from
0.26s.

Considered and dropped: a tie-break toward a conventional order within 3
runs, charging each three-in-a-row of one hand. With the bullpen fixed the
model prices those runs itself, so it would count them twice.

**A wider search** (same day, with the top five below):
- The swap/move search stops at the first order nothing a step away beats.
  Scoring the steps around the best five it finds too (`WIDEN`) beats it in
  13 of 64 yfmlb lineups, by a median 0.5 runs a season (max 1.9).
- A lineup's solve is 0.64s.
- San Diego vs RHP is now Melendez, Williams, Potthoff, Avelar, Davis,
  Reddon, Mcalpine, Koch, Jackson. Against the Potthoff-first order above:
  +0.9 Markov, +1.4 ± 2.0 simulated (150,000 games). With six lefties, four
  in a row costs no more than spreading them.

## On the Roster page

- Lineups are in the best order.
- **Top 5** under each lineup (2026-11-30): its five best orders, searched
  when opened (`rosterOrders`). Never stored or cached. Each row shows runs
  a season against the lineup's order, with the slots that differ in bold.
  The lineup's own order is added last if it isn't in the five.
- **OBP** column on desktop, the profile behind each slot.
- **"+N runs"** in each lineup's header: the order's gain over best to
  worst by wRC+, when it's at least half a run.
- Matchup exposure isn't shown (removed 2026-11-22 at your call: "Pen −N"
  read as a penalty and didn't help). It's still in the API (`exposure`)
  and the CLI.

## Later

- **Steals:** a runner who steals second helps the hitters behind him. It's
  small, but it's the one speed effect not in the model.
- **Pinch hitting by leverage:** track the score and the inning's leverage
  in the simulator, so the pinch hitter is saved for the spot that matters.
- **Our pen, their lineup:** the same model in reverse tells us when to use
  our lefty relievers.

## Reading list (Baseball Prospectus, paywalled)

You have a subscription; pasting these lets me check the model against
them:
- Carleton, ["Let's Talk About Lineups"](https://baseballprospectus.com/news/article/87482/lets-talk-about-lineups) (2024)
- Carleton, ["What Are Lineups Made Of?"](https://baseballprospectus.com/news/article/89733/baseball-therapy-what-are-lineups-made-of) (2024)
- Mains, ["A Second Opinion on Lineup Construction"](https://www.baseballprospectus.com/news/article/95488/a-second-opinion-on-lineup-construction/) (2024)
- Carleton, ["Re-Re-Thinking the Two-Spot"](https://www.baseballprospectus.com/news/article/58015/re-re-thinking-the-two-spot/) (2020)
- Carleton, ["Lost in the Shuffle"](https://baseballprospectus.com/news/article/83225/lost-in-the-shuffle) (2023)
- Goldstein, ["The Three-Batter Minimum Rule Has Minimal Impact"](https://www.baseballprospectus.com/news/article/62025/deep-but-playable-three-batter-minimum-rule-minimal-impact-loogy) (2020)
- Arthur, ["The Three-Batter Minimum Rule Hasn't Changed Much"](https://www.baseballprospectus.com/news/article/69921/moonshot-the-three-batter-minimum-rule-hasnt-changed-much/) (2021)
- Mains, ["Growing Pitching Staffs Destroyed Platooning"](https://www.baseballprospectus.com/news/article/38158/flu-like-symptoms-growing-pitching-staffs-destroyed-platooning/)
- ["Checking the Numbers: LOOGYing Around"](https://www.baseballprospectus.com/news/article/8840/checking-the-numbers-loogying-around/)
- **The schedule:** order against the week's actual starters (roster plan
  phase 7).
