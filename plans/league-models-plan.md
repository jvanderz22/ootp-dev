# Plan: League-specific models

Every fitted artifact in `ranking/artifacts/` is fit on yfmlb, and every
league is scored with it. Only the replacement prices are per league
(`value.replacement(league)`, with yfmlb as the fallback). This plan fits a
league its own models where it has the data to train them, and keeps yfmlb's
where it doesn't. It covers how artifacts are laid out and resolved, how the
league reaches each stage, how a league's models are trained and gated, and
how its data gets pulled.

**Goal:** a league is scored on models fit to its own games wherever its data
supports a fit that beats yfmlb's on its own held-out lines. Everywhere else,
yfmlb's model is the default, the same as today. A league with no data at all
scores exactly as it does now.

## Decisions

| Date | Decision |
|---|---|
| 2026-11-29 | **Cross-rating terms land first** (step 0), so WBF's first fit has them. Only elite Power × Eye on walks shipped; Avoid K → homers is skipped (your call). |
| 2026-11-29 | **A league's own model replaces yfmlb's outright** once it passes the gate. No pooled fit, no shrinkage toward yfmlb. |
| 2026-11-29 | **Archives without BABIP stay out of the talent fits.** They may feed the environment tier. |
| 2026-11-29 | **The league settings page says which models a league scores on.** Nowhere else in the UI. |

## Why (2026-11-29)

WBF's own stats disagree with the yfmlb-fit hitter tables in ways that move
players. On WBF's 2121 MLB lines (562 hitters, June 2121 ratings, BABIP
from Contact), against the shipped tables:

| Avoid K | 25 | 30 | 35 | 40 | 50 | 70 | 75 |
|---|---|---|---|---|---|---|---|
| table K% | .353 | .330 | .296 | .266 | .220 | .149 | .135 |
| yfmlb actual | .365 | .333 | .299 | .268 | .221 | .147 | .134 |
| WBF actual | .384 | .343 | .309 | .274 | .220 | .138 | .125 |

WBF's strikeout curve is steeper at both ends, so low-Avoid-K WBF hitters
are scored 2-5 wRC+ too high, the gap you saw in the WBF 2122 draft class.
Its run environment differs too: hits per ball in play +.013, HR per contact
−.011, walks −.007 against the yfmlb tables at the same ratings.

The cross-rating effects (Avoid K → fewer HR per contact, Power → more
walks, Eye → fewer strikeouts) were the same in both leagues, so they belong
in the shared fitting code, not in a league's fit (see "Related").

## What's league-specific

| Artifact | League inputs | Data it needs | Without it |
|---|---|---|---|
| `hitter_talent` | rate tables (K, BB, HR, hit, XBH), linear weights, runs per PA, triple share, platoon mix, expected splits | a ratings snapshot with BABIP and its season's stats, all levels | yfmlb's |
| `pitcher_talent` | rate tables by role, platoon mix, split predictor | the same, pitchers | yfmlb's. The role shift (all-SP / all-RP exports) is a game mechanic: always yfmlb's |
| `running_talent` | UBR, steal success and attempt rates | a snapshot and its season's stats | yfmlb's |
| `fielding_talent` | per-position tables, position adjustments | MLB and AAA fielding lines at every position; your judged tables stay shared | yfmlb's (the most data-hungry) |
| `value` | WAR per run, allowances, workloads, leverage, calibration | MLB lines and a snapshot, plus the league's own talent models | yfmlb's |
| `replacement` | spot prices | already per league | yfmlb's (unchanged) |
| `draft_odds`, `prospect_odds` | realized share of ceiling | past classes, their outcomes and MLB WAR | yfmlb's |

**Shared by every league, always:** the rules suite and hypotheses, your
judgments (floors, PBABIP's third, leverage weight, age factors, polish,
fragile, the draft scale's anchors) and the modifier tables. A league's fit
must pass the same rules as yfmlb's.

## Design

### Artifact layout

- `ranking/artifacts/<name>.json` stays the default and is yfmlb's.
- A league's own artifact sits at
  `ranking/artifacts/leagues/<league>/<name>.json`. One file per artifact, so
  a league can have some and not others.
- `replacement_v1.json` keeps its `leagues` map as it is.

### Resolving

A new `ranking/artifacts.py`:

```python
DEFAULT_LEAGUE = "yfmlb"   # moves here from ranking/value.py

def resolve(name, league=None) -> tuple[Path, str]:
    """The league's own file when it has one, else the default; and the
    league it belongs to (for the manifest)."""
```

Each `load(name=ARTIFACT)` becomes `load(name=ARTIFACT, league=None)`,
`lru_cache`d on both. `league=None` and leagues with no file get the default,
so every caller that passes nothing behaves as today.

### Getting the league to each stage

The league already reaches `Ranker` (`ranking_engine.get_ranker(method,
engine, league)`) and the value stage. It needs to reach:

- `Talent(profile)` in `ranking/ranker.py` and `stages/companion.py`, and its
  four `*_talent.load()` calls in `stages/talent.py`
- the value stage's own `hitter_talent` / `fielding_talent` / `pitcher_talent`
  loads (`stages/value.py:81-83`)
- `scoring/splits.py` (the card's L/R), from the row's source
- `roster/pitchers.py` and anything else in `roster/` that loads a model,
  from the league being solved
- the draft and prospect odds' loads

**Classes:** a class scores with `leagues.league_for_class(name)`. An unpinned
class gets the default, as it would today. The local DB has `wbf-2121-draft`
unpinned; check that prod's WBF classes are pinned to `wbf`.

### Manifest and re-scoring

- `artifact_versions` records the league each artifact came from
  (`hitter_talent_v1@wbf`, or `hitter_talent_v1` for the default), as the
  replacement entry already does.
- `manifest.MODEL_DATA` globs `ranking/artifacts/*.json` only. It has to take
  `ranking/artifacts/leagues/**/*.json` too, or a league refit won't re-score
  anything. Any artifact change re-scores every league's stored runs; that's
  acceptable (a refit is rare).
- A league's artifact meta carries its tier and training summary (below), so
  `eval_rankings.py` and the fit reports can say what scored a run.

**UI:** a line on the league's settings page, from the resolver: each
artifact's source, the league's own fit (with its seasons) or yfmlb's. Terse,
per `ui-style`: "Models: own (2122) · fielding yfmlb". Nowhere else.

## Training

### One command per league

```
python -m ranking.fitting.league --league wbf --data-dir fly_data [--dry-run]
```

`ranking/fitting/league.py` runs the existing fitters (they already take
`--league`) in dependency order: hitter, pitcher, running and fielding
talent, then value (it scores the snapshot with the league's own talent
models), then replacement, then the draft and prospect odds. For each:

1. **Readiness:** count what the league has against the artifact's minimums
   (below). Too little and it's skipped: the league stays on the default.
2. **Fit**, with the league's data only.
3. **Gate:** the league fit must
   - pass the rules suite, and
   - beat the default on the league's own held-out lines: folds grouped by
     player, binomial deviance per component at MLB for the rate tables, the
     spearman with runs per PA within level (the hitter fit's report), and
     the equivalent per artifact.
4. **Write** to `ranking/artifacts/leagues/<league>/` only if it passes. A
   failed gate prints why and leaves the default in place.
5. **Report:** one table per league of artifact, tier, rows, seasons, the
   gate's numbers against the default, and what was written.

`--league yfmlb` writes the defaults, as the fitters do today.

### Tiers

A league with stats but too few rating-joined rows can still move off yfmlb
where it counts. Each talent artifact has two tiers:

- **Full:** the league's own tables. Needs the minimums below.
- **Environment:** yfmlb's tables with the league's environment fit over
  them: linear weights, runs per PA, triple share, platoon mix, expected
  splits, and an intercept per component and level so the league's totals
  match at MLB. Needs a season of stats and one snapshot. It fixes WBF's
  run environment (the hit/BIP, HR and walk offsets above) but not its
  steeper K curve, which needs the full tier.
- **Scaled** (pitchers, between the two; added 2026-11-29): the environment
  tier plus a slope per component and role, so the default's curve shapes
  keep their order but take the league's steepness. PBABIP keeps the
  default's steepness, since its size is a judgment (`KEEP_STEEPNESS`).
- **Default:** neither; yfmlb's artifact as is.

The fitter tries full, then scaled (pitchers), then environment, and keeps
the first tier that passes the gate. Tier, minimums and gate numbers go in the artifact's meta.

### Minimums (first guess; tune once WBF is fit)

yfmlb's shipped hitter fit uses one snapshot with BABIP (2042) and its 2041
veterans: 2,526 lines with 50+ PA, 683 at MLB. Start a league's full tier at
about half that and let the gate do the rest:

| Artifact | Full tier | Environment tier |
|---|---|---|
| hitter / pitcher talent | a BABIP snapshot; 1,200+ lines with 50+ PA (BF), 300+ at MLB | a season of stats and a snapshot |
| running talent | 1,200+ lines with 50+ PA | — |
| fielding talent | 60+ MLB/AAA lines with 300+ innings at each of 2B, SS, CF (yfmlb ships on 89-94) | — |
| value | 300+ MLB hitter seasons and 150+ pitcher seasons | — |
| draft / prospect odds | 4+ settled classes with MLB WAR through the outcome window | — |

**WBF today (2026-11-29, pulled from Fly):** one archive with BABIP (2122,
in-game April 11) and stats for 2100-2122 at levels 1-6 and 8. 2122 is in
progress: 105k MLB PA so far, against 253k in 2121.

| | yfmlb (shipped) | WBF |
|---|---|---|
| hitter lines, 50+ PA (MLB) | 2,526 (683) | 3,262 (755) |
| pitcher lines, 50+ BF (MLB) | 2,486 (706) | 3,153 (759) |
| MLB/AAA 300+ inn at 2B / SS / CF | 94 / 89 / 90 | 72 / 82 / 79 |
| draft classes in `datasets/` | 2033-2042 | 2109-2121, plus 2122 |

So WBF clears the full tier for hitter, pitcher and running talent and
value now, and fielding at about 80% of yfmlb's data. Refit once 2122 is
complete.

### Older archives

WBF's 2121 archive predates BABIP in the export. Contact can stand in
(2 × Contact − Avoid K, as scoring does), but it carries Avoid K inside it,
and it made spurious Avoid K → hit/BIP effects when fit on (2026-11-29).
**Leave archives without BABIP out of the talent fits.** They can still feed
the environment tier, which doesn't fit tables.

## Data

- **Snapshots:** the season archive (`archive_season_snapshot`, first snapshot
  on or after in-game April 8) already runs per league on Fly.
- **Stats:** `league_stats.py` is run by hand and writes to `DATA_DIR`. Fly
  doesn't keep them.
- **Pull stats on the Fly machine, never locally.** A StatsPlus token older
  than 7 days is rotated on its next use and the old one stops working at
  once (`statsplus_api.refresh_token`). Run against a copy of `app.db`, a
  local pull can rotate prod's token and break its refreshes. On
  2026-11-29 WBF 2100-2122 was pulled on the machine into `/tmp` and copied
  down. Make that a script: `scripts/pull_league_data.sh <league> [years]`
  starts the machine, keeps it awake (it auto-stops), runs the pull into
  `/tmp`, copies the stats, the snapshot and its archive into `fly_data/`,
  and cleans up.
- Later, maybe: keep `league_stats/` on the volume and pull the in-progress
  season with each snapshot refresh, so the archive and the stats stay in
  step without a manual pull.

## Steps

0. **Cross-rating terms** in the shared fit, refit yfmlb's hitter talent
   with them, and judge it on its own (see "Cross-rating terms" below).
1. **Resolver, no behavior change.** `ranking/artifacts.py`, `load(name,
   league)` on every artifact, the league threaded to every load above,
   manifest entries and the `MODEL_DATA` glob. Tests: a league without files
   scores identically to `league=None`; a league file is picked up; the
   manifest names the league; adding a league file changes
   `model_version()`.
   **Done (2026-11-29).** `ranking/artifacts.py` resolves and caches; every
   `load(name, league)` goes through it; the talent and value stages, the
   companion, the roster solves (`Pen`), the card's L/R and
   `eval_rankings.py --league` pass the league. A default run's manifest is
   unchanged; a league's own fit is named `<version>@<league>`. The goldens
   didn't move. One read stays on the default: `roster/lineup.average_events`,
   the 50s stand-in for a hitter with no reads, deep in the lineup math.
2. **Data script and settings line.** `scripts/pull_league_data.sh`; pin
   prod's WBF classes to `wbf` if they aren't; the models line on the league
   settings page.
3. **Training harness.** `ranking/fitting/league.py`: readiness, the gate
   (held-out comparison against the default per artifact), the tiers, writing
   and the report. `--dry-run` reports without writing.
   **Started (2026-11-29):** `ranking/fitting/league.py`, hitter talent only
   and the full tier only. The gate: rules suite, plus held-out binomial
   deviance on every component at MLB against the default model, and the
   runs-per-PA spearman within SPEARMAN_SLACK of the default's.
4. **WBF hitter talent.** The first real fit: expect the full tier from the
   2122 snapshot. Check the K curve against the table above, the rules suite,
   and the WBF 2122 class's movers (the low-Avoid-K hitters should drop).
   **Fit and gated (2026-11-29), not shipped.** It passes: held out on WBF's
   755 MLB lines it beats yfmlb's model on every rate (−2LL: K 94, BB 57, HR
   297, hit 118, XBH 14 lower), ties on the spearman (0.587), and passes
   every rule. But alone it moves every WBF hitter's score down (median −6%,
   p10 −15%) and no pitcher's: WBF's wRC+ is against WBF's run environment
   (a 50s hitter reads 93), while pitchers and the value layer are still on
   yfmlb's scale. **A league's talent and value artifacts ship together**:
   steps 4-6 land as one change, judged as one.
   **WBF set fit (2026-11-29), not shipped.** The harness now fits hitter,
   pitcher and running talent, then value (only with the league's own hitter
   and pitcher talent; otherwise neither ships), then refits the league's
   replacement prices into the shared artifact. WBF gets:
   - hitter talent, full tier (as above);
   - pitcher talent, **environment tier**: its own fit failed "PBABIP
     matters least" (Control is worth only 9.6 runs 35 -> 65 in WBF, PBABIP
     5.0) and ranked worse held out (0.476 vs 0.495). yfmlb's tables shifted
     to WBF's totals with WBF's run environment beat the default held out
     (−430) and pass every rule;
   - running talent, full tier (held-out error 10.0 vs 13.7 runs² per 600);
   - value, calibrated on 2121: the value fitter now calibrates on the season
     before when the snapshot's is still in progress (2122 had 40% of its PA,
     which left 7 hitters to calibrate on);
   - prices: an everyday bat 1.68 -> 1.32 WAR, a rotation spot 2.02 -> 2.45.

   Current ratings come out balanced and a little better (median score
   −0.1%; spearman vs OVR: hitters 0.872 -> 0.872, SP 0.898 -> 0.905, RP
   0.896 -> 0.905). **The draft boards get worse**: the top 100 tilts to
   pitchers (about 45 -> 70 a class, 2109-16) and the extra arms realize
   less (2112: pitchers' career WAR 5.67 -> 4.30); whole-class spearman on
   the OVR outcome drops in 11 of 12 classes. WBF's value calibration
   stretches pitchers' ERA (×1.16 SP, ×1.51 RP, against yfmlb's 1.07 / 1.10)
   because the environment tier keeps yfmlb's narrower curves, and the draft
   odds were fit on yfmlb's scale. Open: see "WBF draft boards" below.
5. **WBF pitcher and running talent.**
6. **WBF value.** Its run environment, workloads and calibration, scored with
   its own talent models.
7. **Fielding, then the draft and prospect odds.** Fielding has about 80% of
   yfmlb's lines, so the gate decides. The odds need settled classes scored
   on WBF's own models, so they come last.
8. **Re-check each season.** Run the harness for every league after its
   season-start archive and a stats pull; a league moves up a tier as its
   archive grows.

Each step is a commit; steps 4-7 each need an `eval_rankings.py` check on
WBF before they ship.

## Cross-rating terms (step 0)

The cross-rating effects (2026-11-29, both leagues, t of 3-9) are a change to
`ranking/fitting/components.py` that every league's fit picks up: a rate gets
the other ratings as extra monotone additive parts, the way it gets the level
term (HR: Power plus Avoid K; BB: Eye plus Power and Avoid K; K: Avoid K plus
Eye and Power). They land first (decided 2026-11-29), judged on yfmlb alone
before any league fit.

**Done (2026-11-29).** Each candidate was judged on held-out fit (folds
grouped by player, −2 log-likelihood against the rate's own rating alone):

- **Shipped: elite Power with elite Eye walks more** (`JOINT` in the hitter
  fit: the BB rate's Eye and Power share trees, kept as a 13×13 grid of logit
  shifts). Held out it gains 34.5 in yfmlb (26 of it in the Power 70+ / Eye
  65+ corner, whose walks go from 1.17× to 1.05× of the fit) and 5.8 in WBF.
  Up to +0.23 logit at 80/80, flat away from the corner. Every rule passes;
  `eval_rankings.py` is neutral (hitters' spearman vs OVR 0.800 → 0.800, draft
  top 100s within a rank or two, 2035's career-WAR top 100 3.89 → 3.58).
- **Left out: Avoid K → fewer homers per contact.** Real (t −8 and a held-out
  gain in both leagues), but it lifted low-Avoid-K sluggers, mostly high-Eye
  ones, and overrated raw power (Ralf Ejlersgaard, 116 wRC+, read 138); it
  also broke "archetypes keep the grid's order". Your call: skip it.
- **Left out: Power → walks and strikeouts, Eye → strikeouts** as additive
  parts: in-sample only, no held-out gain in both leagues.
- **Not there: Power × Eye on homers.** HR per contact matches a no-Eye fit
  in every Power / Eye band in both leagues.

## WBF draft boards (2026-11-29)

WBF's set improves its current-ratings board and hurts its draft boards
(step 4 above). Decided: 1 now, then 3; 2 waits for more settled classes.

**1 done.** A board with odds scores on the league's own models only where
the league has its own fit of those odds (`models_league` in
`ranking/ranker.py`), so WBF's draft and prospect boards read the default
models, readiness included, and its current-ratings board reads WBF's set.
WBF's set is committed in `ranking/artifacts/leagues/wbf/` with its prices
in `replacement_v1.json`.

**3 done: the pitcher spread is fixed, and the draft boards are not.** WBF's
full pitcher fit fails the PBABIP rule narrowly (PBABIP 5.0 against half of
Control's 9.6), and that's because Control matters less in WBF, not because
PBABIP matters more. It also ranks a little worse held out (spearman 0.476
against 0.495). Refit as slopes on yfmlb's curves, WBF wants Stuff -> K 1.36x
(SP) and 1.42x (RP) steeper, walks and homers about as steep, and PBABIP
3-6x, which undoes the shrink and is worse held out. So WBF's pitchers now
ship on the scaled tier: deviance 525 under the default's, spearman 0.486,
every rule passes. The value calibration no longer stretches them: SP ERA
x1.155 -> x1.000, RP x1.51 -> x1.19 (yfmlb x1.07 / x1.10). Current ratings
against OVR: SP spearman 0.905 -> 0.910, RP 0.905 -> 0.918, hitters 0.872.

The draft boards on WBF's set (odds rule off) are no better: whole-class
spearman vs outcome is about 0.01 under the environment set's, both well
under the default's. Taking WBF's artifacts one at a time on 2111-2116
(spearman, pitchers in the top 100): default 0.495 / 43, its pitcher talent
alone 0.494 / 45, hitter talent alone 0.489 / 58, value layer alone 0.446 /
60, the whole set 0.432 / 74. The value layer moves the boards, and no single
part of it does: its WAR scale isn't the one yfmlb's draft odds were fit on.
That is option 2's job, so the odds rule (1) stays.

Ways forward, as weighed:

1. **Ship WBF's set for current ratings only**: the draft and prospect
   boards keep reading the default models until WBF has draft odds fit on its
   own models. Consistent: the odds were fit on the default's WAR scale.
2. **Fit WBF its own draft odds** (step 7) on its own models: classes
   2109-2119 have outcomes. Most principled, most work, and the odds carry
   many judgments tuned on yfmlb.
3. **Fix the pitcher spread** first: give WBF's pitchers their own curves (a
   full fit that passes the PBABIP rule, e.g. more PBABIP shrink) so the
   value calibration doesn't have to stretch them, then re-judge both boards.

Separately: the shipped `value_v1` predates the last hitter refits. Refit now,
its wRC+ calibration moves from (+1.37, ×0.969) to (+2.53, ×0.958).

## Open questions

1. ~~**Hard switch or shrinkage?**~~ Outright replacement (2026-11-29).
2. **The minimums.** First guesses above; the gate is the real test.
3. ~~**Archives without BABIP**~~ Out of the talent fits (2026-11-29).
4. ~~**A Settings line**~~ On the league settings page (2026-11-29). Built:
   each league card lists its own models and, under them, the ones it reads
   from yfmlb (`League.models`); a league with no fits of its own shows none.
