"""Fit the draft odds - the chance he gets there (plans/draft-odds-plan.md) -
and write their artifact.

    python -m ranking.fitting.draft_odds --data-dir fly_data [--table draftees.pkl]

The v2 board values a draftee at the WAR his potential ratings are worth in a
full-time role: his value if he gets there. This fits how much of that a
draftee like him actually realizes, from the league's past classes.

Every draftee is scored by v2 as of draft day, model lines only (before any
modifier): on his potential ratings (the ceiling, the draft profile) and on
his current ones (readiness - draft-day OVR is 20 for nearly all of them, so
it can't be used). Everything is on the full-time scale (ranking/profiles.py's
FULL_TIME for current ratings): WAR at a full-time role over StatsPlus's
replacement, with none of the league's roster pricing, as the ceiling is.
Two outcomes, as decided 2026-11-09:

- A, the fit: v2's full-time WAR on his current ratings in the latest
  snapshot, for everyone ARRIVAL_AGE or older by then, 0 once he's left the
  league.
- B, the check: his MLB WAR through age B_LAST_AGE, for players whose window
  is complete.

A Poisson regression (log link) of max(outcome, 0) on log potential WAR,
readiness, his role at potential (hitter, SP, RP), his draft age and makeup.
His draft age is his age on May 1 of the draft year, from his date of birth
(the exports' Age is as of whenever they were pulled), blended between
AGE_KNOTS - a straight line through the teens, then 21 to 22 - so a player
who's nearly 22 reads mostly as a 22 (decided 2026-11-11: whole ages moved
results a lot from one class to the next). The age factors change with
potential: a teen's runway is worth less the higher his ceiling already is,
and a college senior's penalty shrinks. Without that the fit drops 22-year-olds who went on to be stars and
ranks the top 25 no better than the board (step 2, 2026-11-09); velocity,
Stuff, pitch count, a potential curve per side and weighting the top didn't
help.
Readiness is how developed he is (decided 2026-11-20, you): a hitter's bat
WAR now alone (BAT_LINES), since his glove and legs have no potential ratings
and are at their ceiling already - read whole, a raw-bat catcher with a good
glove read as nearly ready - and a pitcher's WAR now, as the prospect fit
reads it (`developed`).
Readiness weighs by draft age, on the same knots (decided 2026-11-11): less
for teens, who are all raw, and more from 21 on, as the pooled draftees and
prospects show (plans/prospect-odds-plan.md, "On track"). On top of the fit,
three judgments: the teens' readiness weight is held at the flat fit's
(TEEN_READINESS), a 22-year-old's age factor is held at AGE_22_FACTOR, and a
draftee near MLB-ready from 21 on keeps only half the penalty of his age from
21.5 to 22 (POLISH). The checks judge the board with
them on.
The makeup columns are tapered by potential WAR as ranking/development.py
tapers them (decided 2026-11-09), so a fitted factor is its full-weight value;
a fragile draftee's isn't, and is held at FRAGILE's judgment by side
(2026-11-29).
Fit on draftees with MIN_POTENTIAL_WAR or more: below that the board barely
ranks them and neither outcome has anything to say.

The reliever factor alone is refit on RELIEVER_CLASSES (decided 2026-11-10):
the fit's classes rated almost no draftee reliever above 2 WAR at potential,
and the later exports rate dozens a class, so the fit's factor is read off
low ceilings and doesn't carry. It's how much of what the fit predicts
relievers realize there, against hitters in the same classes (whose careers
are as short), times the fit's factor.

A hitter's value then takes the playing-time factor (plans/draft-glove-plan.md,
2026-11-21): how much bat he needs to get on the field depends on his glove
and speed. The chance he plays is a logistic fit of his share of a regular's
season at PLAYS_AGES, on the bat's ceiling and WAR now, the glove and run at
potential and his draft age, on the hitters whose window is complete. The
factor is his chance over a hitter's with the same bat and an average glove
and run, to the shared strength (ranking/playing_time.py), so it never counts the bat twice. The board's
odds read the ceiling with the glove at GLOVE_WEIGHT (`odds_view`); the fit
itself is on the whole ceiling.

Then, leaving one class out at a time, the fit's ranking against today's board
(pre-demand) on both outcomes; and the pitcher share by rank bucket, with the
one side-balance factor on pitchers that brings the buckets to 50/50 on
average (the plan's "Risk" section). Both judge the board as it would ship:
the fit times the lines it doesn't replace (KEPT), then the balance.
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats
from scipy.stats import spearmanr
from sklearn.linear_model import LogisticRegression, PoissonRegressor

from context import default_base_dir
from ranking import development
from ranking import draft_odds as board_odds
from ranking.fitting import ceiling_panel
from ranking.fitting import playing_time as pt
from ranking.hitter_talent import ARTIFACTS_DIR
from ranking.stages.companion import BAT_LINES

ARTIFACT = "draft_odds_v1"
FIT_CLASSES = range(2033, 2038)     # old enough that outcome A has settled
B_LAST_AGE = 26
MIN_POTENTIAL_WAR = 0.5
LOG_FLOOR = 0.1                     # potential WAR floor inside the log
REFERENCE_WAR = 3.0                 # potential WAR the age factors are read at
READINESS_CLIP = (-4.0, 3.0)
ALPHA = 1e-4
BOOTSTRAPS = 200
# the draft age's knots: each age column is a knot's weight, a draft age
# shared linearly between the two knots around it. Smooth through the teens
# (a knot a year zig-zagged, 19 below 18 and 20); 21 is the reference
AGE_KNOTS = (18, 21, 22)
AGE_REFERENCE = 21
# each knot's age factor changes with potential, and readiness weighs by age
# (plans/prospect-odds-plan.md, "On track", 2026-11-11): the data weighs it
# least for teens, who are all raw, and most from 21 on
AGE_LABELS = [f"{k:g}" for k in AGE_KNOTS if k != AGE_REFERENCE]
# judgment (2026-11-11, you): the teens' weight a WAR, held at the flat fit's
# x1.34 rather than the data's x1.21, so a raw teen doesn't gain from it; the
# rest of the fit is fit around it. It's the 18 knot's, so it fades to 21's
TEEN_READINESS = 1.34
# judgment (2026-11-11, you): a draftee near MLB-ready keeps only half the
# penalty of his age from EASED's first age to its second - none eased at
# FROM WAR now, half from FULL up - at draft ages past ELIGIBLE's start, in
# full past its end. The data doesn't back it (draft-odds D, "Advanced
# college draftees"); it's the value of a player close to the majors in the
# org right after the draft. Eased from 21.5, where whole ages had the 21s on
# average, so blending ages doesn't grow it. FROM and FULL moved from -1 and
# 0 to -2 and -0.5 (2026-11-21, you) when readiness became the bat alone, which
# reads lower than the whole player did
POLISH = {"share": 0.5, "from": -2.0, "full": -0.5, "eligible": [20, 21], "eased": [21.5, 22]}
# judgment (2026-11-21, you): a 22-year-old draftee's factor against a 21's,
# held at this (the data's x0.41) - college bats like WBF 2122's Walata sat far
# below where you'd take them. Held out, with the polish above, MLB WAR to 26
# rose (top 25 4.73 -> 4.91, top 50 3.58 -> 3.67) and value now fell a little
# (rho 0.400 -> 0.392); x0.7 lost on both
AGE_22_FACTOR = 0.55
# judgment (2026-11-21, you): a 22-year-old pitcher on track or ahead isn't
# cut like a raw one. His 22 age factor eases toward AGE_22_FACTOR here, by
# his weight on the 22 knot and how advanced he is for a 22-year-old pitcher:
# his percentile of WAR now among them, none at NONE (behind the curve), in
# full from FULL (the truly advanced), on top of POLISH. PERCENTILES are
# 22-year-old pitchers' WAR now (ceiling 0.5+), pooled from yfmlb 2033-2041
# and WBF 2109-2122 (1,676). An advanced arm with a sound ceiling (WBF 2122's
# Doan, 55/45/65 at 22, the 73rd percentile, 68% of it) is nearer to paying
# off, with less time to lose, than a raw teen with a borderline one (Kent,
# 50/50/45 at 18). The data doesn't back it: held out, advanced 22-year-old
# pitchers realized below their odds already
PITCHER_POLISH = {
    "age_22_factor": 1.0, "none": 0.25, "full": 0.95,
    "percentiles": [[-1.23, 0.05], [-1.01, 0.1], [-0.72, 0.25], [-0.49, 0.5], [-0.16, 0.75], [0.38, 0.9], [0.82, 0.95]],
}
MAKEUP = {
    "WE H": lambda d: d.we == "H", "WE L": lambda d: d.we == "L",
    "INT H": lambda d: d["int"] == "H", "INT L": lambda d: d["int"] == "L",
    "fragile": lambda d: d.prone.isin(["Fragile", "Wrecked"]),
    "durable": lambda d: d.prone.isin(["Durable", "Iron Man"]),
}
# judgment (2026-11-29, you): a fragile draftee's factor by side, held fixed
# (an offset, so the rest is fit around it) and untapered - an injury costs a
# star as much as a fringe arm. Pooled and tapered, the fit had x0.72, x0.89
# at a 5+ WAR ceiling. By side, untapered, on classes 2033-37: pitchers x0.68
# (90% x0.46-0.99) on value now and x0.49 (x0.26-0.73) on MLB WAR to 26, the
# loss coming before the majors (established fragile starters make as many
# starts as normal ones); hitters, 18 of them, too few to read
FRAGILE = {"fragile P": 0.6, "fragile H": 0.85}
# the mean fit's makeup columns: MAKEUP's, with fragile split by side (FRAGILE)
MEAN_MAKEUP = [label for label in MAKEUP if label != "fragile"] + list(FRAGILE)
# the board's lines the odds don't replace (plans/draft-odds-plan.md, C2): they
# stay on top of the odds as judgment, so the balance and the held-out checks
# judge the board with them on - these as the ledger has them, and a
# pitcher's velocity upside (ranking/draft_odds.py) in place of the legacy
# velocity and Stuff modifiers (open question 4)
KEPT = ("ScoutingAccuracyModifier", "DraftSecondaryPersonalityModifier", "BatterHitProfileModifier", "switch hitter")
BUCKETS = [(1, 25), (26, 50), (51, 100), (101, 200), (201, 400)]
# the growth odds (B6): outgrowing the ceiling (ranking/fitting/ceiling_panel.py)
# fit on the panel's later classes, whose exports are closest to carrying
# potential velocity, and checked on outcome A's
GROWTH_PANEL_CLASSES = range(2035, 2042)
# the reliever factor's classes: the first exports that rate draftee relievers
# like today's, judged on the draftees settled by now
RELIEVER_CLASSES = range(2038, 2042)
GROWTH_C = 1.0                      # logistic regularisation: events are rare
REFERENCE_YEARS = 7                 # years after the draft the odds are read at
# judgment (2026-11-10): the data's sample is small, and you'd keep a work
# ethic and a velocity bump on outgrowing even where it doesn't fully show
# them (panel: WE H x1.06, x1.02 per mph; the POT look: x1.33, x1.11). Odds,
# held near these by a tight prior; the other columns are fit.
GROWTH_JUDGMENT = {"WE H": 1.30, "velocity": 1.06}
JUDGMENT_SD = 0.05
TOP_K = (25, 50, 100)
# the chance he plays (plans/draft-glove-plan.md; ranking/playing_time.py has
# the factor, its strength and cap): his share of a regular's season (each
# season's share capped at 1), averaged over PLAYS_AGES, for hitters whose
# window through B_LAST_AGE is complete
PLAYS_AGES = (24, 25, 26)
# the pitcher balance's ramp by value (2026-11-21, you: fix the mix): the
# value it's read at, and the ramps tried
RAMP_WAR = 1.0
RAMPS = np.round(np.arange(0.0, 1.01, 0.05), 2)
GLOVE_BANDS = ([-9, 0, 0.25, 0.45, 9], ["bat only", "glove 0-25%", "glove 25-45%", "glove 45%+"])


def _raw_war(ranked) -> dict:
    """{id: (WAR from the model lines alone, side, role)}, on StatsPlus's
    scale (the potential, draft and full-time profiles price no roster)."""
    from ranking.ledger import MODEL

    out = {}
    for r in ranked:
        points = sum(line.delta for line in r.ledger.lines if line.stage == MODEL and r.ledger.counted(line))
        out[r.id] = ((points - 50) / 10, r.ledger.side, r.ledger.role)
    return out


def _bat_war(ranked) -> dict:
    """{id: WAR from the batting side's bat lines (BAT_LINES)}."""
    from ranking.ledger import BATTING, MODEL

    return {r.id: sum(line.delta for line in r.ledger.lines if line.stage == MODEL and line.side == BATTING
                      and line.label in BAT_LINES) / 10 for r in ranked}


# a hitter's model lines by part (plans/draft-glove-plan.md): the bat has
# potential ratings and the range of outcomes; the glove and the run game are
# static
PARTS = {"bat": BAT_LINES, "glove": ("fielding", "utility"), "run": ("baserunning",)}


def _split_war(ranked) -> dict:
    """{id: {part: WAR from the batting side's model lines in PARTS}}, whichever
    side he's valued on; 0s for a pitcher without a batting side."""
    from ranking.ledger import BATTING, MODEL

    out = {}
    for r in ranked:
        lines = [line for line in r.ledger.lines if line.stage == MODEL and line.side == BATTING]
        out[r.id] = {part: sum(line.delta for line in lines if line.label in labels) / 10 for part, labels in PARTS.items()}
    return out


def odds_view(d: pd.DataFrame) -> pd.DataFrame:
    """The draftees as the board's odds read them: a hitter's ceiling with
    his glove, when worth anything, counted at GLOVE_WEIGHT (the fit itself
    is on the whole ceiling)."""
    glove = np.where(d.group == "hitter", d.pot_glove.clip(lower=0), 0.0)
    return d.assign(war_pot=d.war_pot - (1 - board_odds.GLOVE_WEIGHT) * glove)


def plays_share(d: pd.DataFrame) -> pd.Series:
    """His share of a regular's season over PLAYS_AGES."""
    return d.pa_by_age.apply(lambda m: pt.season_share(m, PLAYS_AGES))


def plays_design(d: pd.DataFrame) -> pd.DataFrame:
    """The chance he plays' columns: the bat's ceiling and how developed it
    is, the glove and run at potential, and his draft age on the odds' knots.
    Run counts for about as much as the glove per typical player (an SD of
    each: run's is a third of the glove's): speed reads as athleticism,
    which gets a player on the field (2026-11-21). A catcher (his best
    position at potential) plays less than his glove says: his glove carries
    the catcher adjustment, and catchers come up late (C, 2026-11-21; other
    positions add nothing held out)."""
    weights = board_odds.knot_weights(d.draft_age.values, AGE_KNOTS)
    cols = {"bat": d.pot_bat.values, "bat now": d.bat.clip(*READINESS_CLIP).values,
            "glove": d.pot_glove.values, "run": d.pot_run.values}
    for label, k in zip(AGE_LABELS, [k for k in AGE_KNOTS if k != AGE_REFERENCE]):
        cols[f"age {label}"] = weights[k]
    cols["C"] = (d.role == "C").values.astype(float)
    return pd.DataFrame(cols, index=d.index)


def fit_plays(d: pd.DataFrame) -> np.ndarray:
    """[intercept, coefficients] of the chance he plays, a logistic fit of
    his share of a regular's season, on `d`'s settled hitters."""
    t = d[(d.group == "hitter") & d.b_settled]
    return pt.fit(plays_design(t), plays_share(t).values)


def plays(w, d: pd.DataFrame) -> np.ndarray:
    return pt.chance(w, plays_design(d))


def plays_reference(d: pd.DataFrame) -> dict:
    """The average glove and run at potential, among `d`'s hitters: the
    draftee the playing-time factor compares a hitter to (a non-catcher)."""
    h = d[d.group == "hitter"]
    return pt.reference(h.pot_glove, h.pot_run)


def playing(plays_w, reference: dict, d: pd.DataFrame) -> np.ndarray:
    """The playing-time factor (plans/draft-glove-plan.md, 2026-11-21): his
    chance of playing over a non-catcher's with the same bat and age and the
    `reference` glove and run, to the shared strength, at most its cap; 1
    for a pitcher, and for a catcher until catchers are revisited (you,
    2026-11-21: his glove carries the catcher adjustment, so the factor
    lifted catchers, who realize less than predicted in every version)."""
    return pt.factor(plays_w, plays_design(d), reference, d.group == "hitter")


def predicted(d: pd.DataFrame, model, plays_w, reference: dict, balance=(1.0, 0.0)) -> np.ndarray:
    """What the board expects him to realize: the odds on the ceiling it
    reads (`odds_view`), the judgment lines (KEPT, POLISH), the playing-time
    factor and the soft cap on the share of his (whole) ceiling
    (board_odds.realistic); pitchers balanced by `balance` (factor, ramp)."""
    o = odds_view(d)
    value = model.predict(design(o).values) * kept(d) * polish(o, model.coef_) * playing(plays_w, reference, d)
    return balanced(d, board_odds.realistic(value, d.war_pot.values), *balance)


def catcher_factor(d: pd.DataFrame, model, plays_w, reference: dict) -> tuple:
    """(the factor, its 90% range over resampled hitters): catchers' realized
    share of their predicted MLB WAR to B_LAST_AGE over the other hitters',
    on `d`'s settled hitters (open question 4, read as the reliever factor
    was). A check, not applied: at any strength it ranked worse held out
    (2026-11-21), and catchers are to be revisited another way."""
    t = d[(d.group == "hitter") & d.b_settled]
    t = t.assign(pred=predicted(t, model, plays_w, reference), y=t.b.clip(lower=0), c=t.role == "C")

    def ratio(x):
        c, o = x[x.c], x[~x.c]
        return (c.y.sum() / c.pred.sum()) / (o.y.sum() / o.pred.sum())
    rng = np.random.default_rng(0)
    boots = [ratio(t.iloc[rng.integers(0, len(t), len(t))]) for _ in range(BOOTSTRAPS)]
    return float(ratio(t)), [float(x) for x in np.percentile(boots, [5, 95])]


def glove_bands(d: pd.DataFrame) -> pd.Series:
    """A hitter's band by his glove's share of the (whole) ceiling."""
    edges, labels = GLOVE_BANDS
    return pd.cut((d.pot_glove / d.war_pot.clip(lower=MIN_POTENTIAL_WAR)).clip(-1, 1.5), edges, labels=labels)


def stuff_cut(d: pd.DataFrame) -> np.ndarray:
    """Each draftee's Stuff floor (board_odds.stuff_factor of his potential
    Stuff and Control), 1 for a hitter."""
    cut = np.array([board_odds.stuff_factor(s, c) for s, c in zip(d.stuff, d.control)], dtype=float)
    return np.where(d.group == "hitter", 1.0, cut)


def developed(d: pd.DataFrame) -> pd.Series:
    """How developed he is, as the fit reads readiness: a hitter's bat WAR
    now alone, a pitcher's WAR now - its part above replacement under his
    Stuff floor (board_odds.floored, 2026-12-20), as the board reads it."""
    pitcher = board_odds.floored(d.readiness.to_numpy(float), stuff_cut(d))
    return pd.Series(np.where(d.group == "hitter", d.bat, pitcher), index=d.index)


def _factors(result) -> dict:
    """{label: factor} of the board's modifier and development lines on his side."""
    from ranking.ledger import DEVELOPMENT, MODIFIERS

    return {line.label: float(line.stat[1:]) for line in result.ledger.lines
            if line.stage in (MODIFIERS, DEVELOPMENT) and result.ledger.counted(line)
            and (line.stat or "").startswith("x")}


def _rank(method, players):
    from ranking import get_ranker

    return get_ranker(method).rank(players, batch_size=max(len(players), 1))


def _mlb_war_by_year(stats_dir) -> pd.DataFrame:
    frames = []
    for kind in ("bat", "pitch"):
        for path in sorted((Path(stats_dir) / kind).glob("*.csv")):
            x = pd.read_csv(path, usecols=["player_id", "year", "split_id", "level_id", "war"])
            frames.append(x[(x.split_id == 1) & (x.level_id == 1)])
    return pd.concat(frames).groupby(["player_id", "year"]).war.sum().reset_index()


def _mlb_pa_by_year(stats_dir) -> pd.DataFrame:
    frames = []
    for path in sorted((Path(stats_dir) / "bat").glob("*.csv")):
        x = pd.read_csv(path, usecols=["player_id", "year", "split_id", "level_id", "pa"])
        frames.append(x[(x.split_id == 1) & (x.level_id == 1)])
    return pd.concat(frames).groupby(["player_id", "year"]).pa.sum().reset_index()


def draftee_table(base: Path, league: str) -> pd.DataFrame:
    """One row per scored draftee of every class with an outcome to judge."""
    from eval_rankings import ARRIVAL_AGE, _class_players, read_classes, read_snapshot
    from models.game_players import GamePlayer

    snap_dir = base / "league_snapshots" / league
    season = int(json.loads((snap_dir / "meta.json").read_text())["league_date"][:4])
    snapshot = read_snapshot(snap_dir / "players.csv")
    snap_ranked = _rank("full_time", [GamePlayer(r) for r in snapshot.values()])
    now, now_split = _raw_war(snap_ranked), _split_war(snap_ranked)
    war = _mlb_war_by_year(base / "league_stats" / league)
    last_stats = int(war.year.max())
    seasons = {pid: dict(zip(g.year, g.war)) for pid, g in war.groupby("player_id")}
    pa = _mlb_pa_by_year(base / "league_stats" / league)
    pa_seasons = {pid: dict(zip(g.year, g.pa)) for pid, g in pa.groupby("player_id")}
    names = {f"{league}-{y}-draft" for y in range(FIT_CLASSES.start, season)}
    rows = []
    for name, class_rows in read_classes([Path("datasets"), base / "datasets"], league, names).items():
        year = int(name.split("-")[1])
        players = _class_players(class_rows)
        ages = {p.id: board_odds.draft_age(p, year) for p in players}
        board = {r.id: r for r in _rank("draft_class", players)}
        now_ranked = _rank("full_time", players)
        potential, current, bat = _raw_war(board.values()), _raw_war(now_ranked), _bat_war(now_ranked)
        pot_split = _split_war(board.values())
        for r in class_rows:
            pid = r["ID"]
            if pid not in board:
                continue
            age, snap = int(r["Age"]), snapshot.get(pid)
            age_now = int(snap["Age"]) if snap else age + season - year
            last_b = year + B_LAST_AGE - age
            rows.append({
                "class": year, "id": int(pid), "name": r["Name"], "pos": r["POS"], "age": age,
                "draft_age": ages[pid],
                "we": r["WE"], "int": r["INT"], "prone": r["Prone"],
                "velo": r.get("VT") or r.get("VELO"), "stuff": r.get("STU P"),
                "control": r.get("CONT P"), "pitches": r.get("PIT"),
                "stamina": r.get("STM"),
                "war_pot": potential[pid][0], "side": potential[pid][1], "role": potential[pid][2],
                "readiness": current[pid][0], "bat": bat[pid],
                "board": board[pid].pre_demand_score, "board_rank": board[pid].pre_demand_rank,
                "factors": _factors(board[pid]),
                "gone": snap is None, "age_now": age_now,
                "a": 0.0 if snap is None else now[pid][0], "a_settled": age_now >= ARRIVAL_AGE,
                "b": sum(w for y, w in seasons.get(int(pid), {}).items() if y <= last_b), "b_settled": last_b <= last_stats,
                # the ceiling and value now by part (PARTS), and his MLB PA
                # by his age that season, through B_LAST_AGE
                **{f"pot_{part}": w for part, w in pot_split[pid].items()},
                **{f"a_{part}": 0.0 if snap is None else now_split[pid][part] for part in PARTS},
                "a_side": None if snap is None else now[pid][1],
                "pa_by_age": {age + y - year: n for y, n in pa_seasons.get(int(pid), {}).items() if y <= last_b},
            })
        print(f"  {name}: {len(players)} draftees", file=sys.stderr)
    d = pd.DataFrame(rows)
    d["group"] = np.where(d.side == "batting", "hitter", d.role)
    return d


def design(d: pd.DataFrame) -> pd.DataFrame:
    """The regression's columns; the reference draftee is a hitter, 21.0 at
    the draft, REFERENCE_WAR at potential, 0 WAR on his current ratings,
    normal makeup."""
    taper = np.vectorize(development.weight)(d.war_pot)
    potential = np.log(d.war_pot.clip(lower=LOG_FLOOR) / REFERENCE_WAR)
    cols = {"log potential": potential, "readiness": d.readiness.clip(*READINESS_CLIP)}
    for g in ("SP", "RP"):
        cols[g] = (d.group == g).astype(float)
    weights = board_odds.knot_weights(d.draft_age.values, AGE_KNOTS)
    ages = {label: weights[k] for label, k in zip(AGE_LABELS, [k for k in AGE_KNOTS if k != AGE_REFERENCE])}
    for label, w in ages.items():
        cols[f"age {label}"] = w
    for label, w in ages.items():
        cols[f"age {label} x potential"] = potential * w
    for label, w in ages.items():
        cols[f"readiness x age {label}"] = cols["readiness"] * w
    for label, test in MAKEUP.items():
        if label != "fragile":
            cols[label] = test(d).astype(float) * taper
    fragile, pitcher = MAKEUP["fragile"](d).astype(float), (d.group != "hitter").astype(float)
    cols["fragile P"], cols["fragile H"] = fragile * pitcher, fragile * (1 - pitcher)
    return pd.DataFrame(cols, index=d.index)


def fit(d: pd.DataFrame, outcome: str, reliever: float = None) -> PoissonRegressor:
    """The Poisson fit, the teens' readiness weight held at TEEN_READINESS and
    a fragile draftee's at FRAGILE (offsets, so the rest is fit around them)
    and the reliever factor set to `reliever` when given."""
    x, y = design(d), d[outcome].clip(lower=0).values
    teen = x[f"readiness x age {AGE_LABELS[0]}"].values
    free = x.drop(columns=[f"readiness x age {AGE_LABELS[0]}", *FRAGILE]).assign(readiness=x.readiness - teen)
    log_offset = np.log(TEEN_READINESS) * teen + sum(np.log(f) * x[label].values for label, f in FRAGILE.items())
    offset = np.exp(log_offset)
    model = PoissonRegressor(alpha=ALPHA, max_iter=5000).fit(free.values, y / offset, sample_weight=offset)
    coef = dict(zip(free.columns, model.coef_))
    coef[f"readiness x age {AGE_LABELS[0]}"] = np.log(TEEN_READINESS) - coef["readiness"]
    coef.update({label: np.log(f) for label, f in FRAGILE.items()})
    model.coef_, model.n_features_in_ = np.array([coef[c] for c in x.columns]), x.shape[1]
    if reliever is not None:
        model.coef_[_column("RP")] = np.log(reliever)
    model.coef_[_column("age 22")] = np.log(AGE_22_FACTOR)
    return model


def _column(name) -> int:
    return list(design(pd.DataFrame({"war_pot": [1.0], "readiness": [0.0], "group": ["hitter"], "draft_age": [21.0],
                                     "we": ["N"], "int": ["N"], "prone": ["Normal"]})).columns).index(name)


def reliever_factor(d: pd.DataFrame, model: PoissonRegressor, plays_w, reference: dict) -> tuple:
    """(the factor, {group: realized / predicted}): on RELIEVER_CLASSES'
    settled draftees, the fit's reliever factor x relievers' realized share
    of their predicted A over hitters' - hitters as the board reads them
    (`odds_view`, the playing-time factor)."""
    t = d[d["class"].isin(RELIEVER_CLASSES) & d.a_settled & (d.war_pot >= MIN_POTENTIAL_WAR)]
    t = t.assign(pred=model.predict(design(odds_view(t)).values) * playing(plays_w, reference, t), y=t.a.clip(lower=0))
    ratio = {g: float(x.y.sum() / x.pred.sum()) for g, x in t.groupby("group")}
    return float(np.exp(model.coef_[_column("RP")]) * ratio["RP"] / ratio["hitter"]), ratio


def bootstrap(d: pd.DataFrame, outcome: str, seed=0) -> np.ndarray:
    """(2, n coefficients): the 5th and 95th percentiles over resampled draftees."""
    rng, x, y = np.random.default_rng(seed), design(d).values, d[outcome].clip(lower=0).values
    coefs = []
    for _ in range(BOOTSTRAPS):
        i = rng.integers(0, len(d), len(d))
        coefs.append(PoissonRegressor(alpha=ALPHA, max_iter=5000).fit(x[i], y[i]).coef_)
    return np.percentile(coefs, [5, 95], axis=0)


def _readable(name, c) -> str:
    if name == "log potential" or name.endswith("x potential"):
        return f"{c:+.2f}"
    return f"x{np.exp(c):.2f}"


def report_fit(label, d, outcome, model):
    lo, hi = bootstrap(d, outcome)
    print(f"\n{label}: n={len(d)}, mean outcome {d[outcome].clip(lower=0).mean():.2f}, "
          f"mean potential WAR {d.war_pot.mean():.2f}")
    for name, c, l, h in zip(design(d.head(1)).columns, model.coef_, lo, hi):
        print(f"  {name:>14} {_readable(name, c):>6}   90% {_readable(name, l)} to {_readable(name, h)}")


def kept(d: pd.DataFrame) -> np.ndarray:
    """The product of each draftee's KEPT factors (1 where a line is absent),
    and a pitcher's velocity upside (his low-Stuff cut is in the ceiling,
    with the Control floor)."""
    lines = np.array([np.prod([f.get(k, 1.0) for k in KEPT]) for f in d.factors])
    velocity = np.array([board_odds.velocity_factor(v) for v in d.velo])
    return lines * np.where(d.group == "hitter", 1.0, velocity)


def balanced(d: pd.DataFrame, pred, balance: float, ramp: float = 0.0) -> np.ndarray:
    """Pitchers x `balance`, ramped by their value: x (value / RAMP_WAR) ^
    `ramp` on top (2026-11-21), so the balance can lift the best pitchers
    more than the rest."""
    pred = np.asarray(pred, dtype=float)
    ramped = balance * (np.maximum(pred, 1e-6) / RAMP_WAR) ** ramp
    return np.where(d.group == "hitter", pred, pred * ramped)


def polish(d: pd.DataFrame, coef) -> np.ndarray:
    """The POLISH factor on each draftee's prediction: the share of his age
    penalty from EASED's first age to its second, at his ceiling (`coef`'s, a
    fit's), that his readiness eases."""
    names, lp = list(design(d.head(1)).columns), design(d)["log potential"].values

    def logit(age):
        weights = board_odds.knot_weights(age, AGE_KNOTS)
        return sum(weights[k] * (coef[names.index(f"age {label}")] + coef[names.index(f"age {label} x potential")] * lp)
                   for label, k in zip(AGE_LABELS, [k for k in AGE_KNOTS if k != AGE_REFERENCE]))
    penalty = logit(POLISH["eased"][1]) - logit(POLISH["eased"][0])
    lo, hi = POLISH["eligible"]
    ready = np.clip((d.readiness.values - POLISH["from"]) / (POLISH["full"] - POLISH["from"]), 0, 1)
    w = POLISH["share"] * ready * np.clip((d.draft_age.values - lo) / (hi - lo), 0, 1)
    # a floored pitcher's polish takes his Stuff floor (2026-12-20)
    return np.exp(stuff_cut(d) * (-w * np.minimum(penalty, 0) + np.log(pitcher_polish(d, coef))))


def pitcher_polish(d: pd.DataFrame, coef) -> np.ndarray:
    """The PITCHER_POLISH factor: a pitcher's 22 age factor (`coef`'s, a
    fit's) eased to PITCHER_POLISH's, by his readiness and his weight on the
    22 knot; 1 for a hitter."""
    ease = board_odds.pitcher_ease(d.readiness.values, PITCHER_POLISH)
    w22 = board_odds.knot_weights(d.draft_age.values, AGE_KNOTS)[22]
    lift = np.exp(ease * w22 * (np.log(PITCHER_POLISH["age_22_factor"]) - coef[_column("age 22")]))
    return np.where(d.group == "hitter", 1.0, lift)


def held_out(d: pd.DataFrame, pool: pd.DataFrame, outcome: str, balance: tuple, reliever: float) -> tuple:
    """Leaving each class of `d` out of the fit (the odds on A, the chance he
    plays on `pool`'s settled hitters; pitchers by `balance`, factor and ramp):
    (rho and the mean `outcome` of the top k, mean per class, for the board,
    the fit and the fit's hitters alone; the held-out predictions)."""
    out, preds = [], []
    for year in sorted(d["class"].unique()):
        train, test = d[(d["class"] != year) & d.a_settled], d[d["class"] == year].copy()
        test = test[test[f"{outcome}_settled"]]
        rest = pool[pool["class"] != year]
        model, plays_w, reference = fit(train, "a", reliever), fit_plays(rest), plays_reference(rest)
        test["ev"] = predicted(test, model, plays_w, reference, balance)
        test["fit"] = ranked(test, test.ev.values)
        y = test[outcome].clip(lower=0)
        hitters = test.group == "hitter"
        for key, sub in (("board", test), ("fit", test), ("fit, hitters", test[hitters])):
            score = sub["board" if key == "board" else "fit"]
            row = {"class": year, "key": key, "rho": spearmanr(score, y[sub.index])[0]}
            row.update({f"top {k}": y[score.nlargest(k).index].mean() for k in TOP_K})
            out.append(row)
        preds.append(test)
    return pd.DataFrame(out).groupby("key").mean().drop(columns="class"), pd.concat(preds)


def glove_check(preds: pd.DataFrame, outcome: str) -> pd.DataFrame:
    """Hitters' realized over predicted `outcome` by glove band and for
    catchers, the predictions scaled to the hitters' total (the ship check:
    flat across the bands, catchers near 1)."""
    h = preds[preds.group == "hitter"]
    h = h.assign(fit=h.ev) if "ev" in h else h
    y = h[outcome].clip(lower=0)
    scale = y.sum() / h.fit.sum()
    groups = {str(band): x.index for band, x in h.groupby(glove_bands(h), observed=True)}
    groups["catchers"] = h.index[h.role == "C"]
    return pd.DataFrame({label: {"n": len(i), "realized / predicted": y[i].sum() / (h.fit[i].sum() * scale)}
                         for label, i in groups.items()}).T


def pitcher_shares(d: pd.DataFrame, key: str) -> list:
    """The pitchers' share of each rank bucket, ranking `key` within each class."""
    rank = d.groupby("class")[key].rank(ascending=False, method="first")
    return [float((d.group[rank.between(lo, hi)] != "hitter").mean()) for lo, hi in BUCKETS]


def side_balance(d: pd.DataFrame, pred: pd.Series) -> float:
    """The factor on pitchers' predictions that brings the bucket shares to
    50% on average."""
    lo, hi = 0.2, 5.0
    for _ in range(40):
        k = np.sqrt(lo * hi)
        shares = pitcher_shares(d.assign(x=balanced(d, pred, k)), "x")
        lo, hi = (k, hi) if np.mean(shares) < 0.5 else (lo, k)
    return float(np.sqrt(lo * hi))


def ranked(d: pd.DataFrame, value, reference: float = 1.0) -> np.ndarray:
    """What the board ranks on: his value with the upside weight on his
    (whole) ceiling (board_odds.upside)."""
    return np.asarray(value) * board_odds.upside(value, d.war_pot.values, reference)


def side_ramp(d: pd.DataFrame, pred: pd.Series) -> tuple:
    """(factor, ramp): the pitcher balance with a ramp by value that brings
    every bucket nearest 50% (least squares over the buckets) as the board
    ranks (`ranked`), the factor set at each ramp so the buckets average
    50%. The playing-time factor spreads hitters' values, so one factor left
    the top 25 hitter-heavy (38% pitchers) and the 101-400 buckets
    pitcher-heavy."""
    best = None
    for ramp in RAMPS:
        lo, hi = 0.2, 5.0
        for _ in range(40):
            k = np.sqrt(lo * hi)
            shares = pitcher_shares(d.assign(x=ranked(d, balanced(d, pred, k, ramp))), "x")
            lo, hi = (k, hi) if np.mean(shares) < 0.5 else (lo, k)
        k = float(np.sqrt(lo * hi))
        miss = float(np.sum((np.array(pitcher_shares(d.assign(x=ranked(d, balanced(d, pred, k, ramp))), "x")) - 0.5) ** 2))
        if best is None or miss < best[0]:
            best = (miss, k, float(ramp))
    return best[1], best[2]


def growth_design(d: pd.DataFrame) -> pd.DataFrame:
    """The growth odds' columns, on draft-day inputs; the reference draftee
    is a hitter, 20-21 at the draft, REFERENCE_WAR at potential, 0 readiness,
    normal makeup, REFERENCE_YEARS on. A pitcher's velocity (the top of his
    range, from 93), potential Stuff (from 45) and pitch count (from 3) are 0
    for hitters."""
    pitcher = (d.group != "hitter").astype(float)
    velo = pd.to_numeric(d.velo.astype(str).str.split("-").str[-1], errors="coerce").fillna(93)
    cols = {
        "log potential": np.log(d.war_pot.clip(lower=LOG_FLOOR) / REFERENCE_WAR),
        "readiness": d.readiness.clip(*READINESS_CLIP),
        "SP": (d.group == "SP").astype(float), "RP": (d.group == "RP").astype(float),
        "age 19-": (np.floor(d.draft_age) <= 19).astype(float), "age 22+": (np.floor(d.draft_age) >= 22).astype(float),
        "years": d.years - REFERENCE_YEARS,
    }
    for label, test in {**MAKEUP, "AD H": lambda d: d.ad == "H", "AD L": lambda d: d.ad == "L"}.items():
        cols[label] = test(d).astype(float)
    cols["velocity"] = pitcher * (velo - 93)
    cols["Stuff P / 10"] = pitcher * (pd.to_numeric(d.stuff, errors="coerce").fillna(45) - 45) / 10
    cols["pitches"] = pitcher * (pd.to_numeric(d.pitches, errors="coerce").fillna(3) - 3)
    return pd.DataFrame(cols, index=d.index)


def growth_table(d: pd.DataFrame, base: Path, league: str, cache: str = None) -> pd.DataFrame:
    """The draftee table joined to the ceiling panel: per draftee (his last
    class), `outgrows` on the panel (his latest ceiling) and `outgrows_a` on
    outcome A (his value now, once settled), plus adaptability and years on."""
    draftees, looks = ceiling_panel.load(base, league, cache)
    regular = ceiling_panel.regular_thresholds(base, league)
    o = ceiling_panel.outcomes(draftees, looks, regular, ceiling_panel._season(base, league))
    o = o.assign(id=o.id.astype(int))[["id", "class", "ad", "years", "outgrows", "g_now"]]
    g = d.merge(o, on=["id", "class"])
    g["outgrows_a"] = g.a_settled & (g.a >= g.war_pot + ceiling_panel.MARGIN) & (g.a >= g.g_now.map(regular))
    return g


def _growth_prior(names) -> tuple:
    """(means, sds) of the growth coefficients' priors: the GROWTH_JUDGMENT
    columns pinned near their odds, the rest shrunk to 0 as GROWTH_C sets."""
    mean = np.array([np.log(GROWTH_JUDGMENT[n]) if n in GROWTH_JUDGMENT else 0.0 for n in names])
    sd = np.array([JUDGMENT_SD if n in GROWTH_JUDGMENT else np.sqrt(GROWTH_C) for n in names])
    return mean, sd


_map_logistic = pt.map_logistic


def fit_growth(g: pd.DataFrame, outcome: str, judgment=True) -> np.ndarray:
    """The growth odds: [intercept, coefficients] on `growth_design`."""
    x = growth_design(g)
    mean, sd = _growth_prior(x.columns)
    if not judgment:
        mean = np.zeros(len(mean))
        sd = np.full(len(sd), np.sqrt(GROWTH_C))
    return _map_logistic(x.values, g[outcome].values.astype(float), mean, sd)


def growth_logit(w, d: pd.DataFrame) -> np.ndarray:
    """The growth odds' log-odds for `d`, read REFERENCE_YEARS after the draft."""
    return w[0] + growth_design(d.assign(years=REFERENCE_YEARS)).values @ w[1:]


def report_plays(able: pd.DataFrame) -> np.ndarray:
    """The chance he plays: the fit on every settled hitter, its 90% range
    over resampled hitters, and held out a class at a time, predicted over
    observed by glove band and for catchers."""
    t = able[(able.group == "hitter") & able.b_settled]
    w, names = fit_plays(t), ["intercept"] + list(plays_design(t.head(1)).columns)
    rng = np.random.default_rng(0)
    lo, hi = np.percentile([fit_plays(t.iloc[rng.integers(0, len(t), len(t))]) for _ in range(BOOTSTRAPS)], [5, 95], axis=0)
    share = plays_share(t)
    print(f"\nthe chance he plays: share of a {pt.REGULAR_PA}-PA season at {PLAYS_AGES[0]}-{PLAYS_AGES[-1]}, "
          f"{len(t)} hitters, classes {t['class'].min()}-{t['class'].max()}, mean {share.mean():.3f}")
    for n, c, l, h in zip(names, w, lo, hi):
        print(f"  {n:>10} {c:+.2f}   90% {l:+.2f} to {h:+.2f}")
    p = pd.Series(np.nan, index=t.index)
    for year in sorted(t["class"].unique()):
        p[t["class"] == year] = plays(fit_plays(t[t["class"] != year]), t[t["class"] == year])
    groups = {str(band): x.index for band, x in t.groupby(glove_bands(t), observed=True)}
    groups["catchers"] = t.index[t.role == "C"]
    print("  held out, predicted / observed: " + "   ".join(
        f"{label} {p[i].mean():.3f}/{share[i].mean():.3f}" for label, i in groups.items()))
    return w


def report_growth(g: pd.DataFrame):
    panel = g[g["class"].isin(GROWTH_PANEL_CLASSES)]
    on_a = g[g["class"].isin(FIT_CLASSES) & g.a_settled]
    names = list(growth_design(g.head(1)).columns)
    fits = {}
    for label, sub, outcome, judgment in (("panel", panel, "outgrows", False), ("A", on_a, "outgrows_a", False),
                                          ("panel + judgment", panel, "outgrows", True)):
        rng = np.random.default_rng(0)
        boots = [fit_growth(sub.iloc[i], outcome, judgment)[1:]
                 for i in (rng.integers(0, len(sub), len(sub)) for _ in range(BOOTSTRAPS))]
        fits[label] = (fit_growth(sub, outcome, judgment)[1:], *np.percentile(boots, [5, 95], axis=0))
        if not judgment:
            print(f"  {label}: classes {sub['class'].min()}-{sub['class'].max()}, n={len(sub)}, "
                  f"outgrew {sub[outcome].mean():.1%} ({int(sub[outcome].sum())})")
    print(f"\n  {'odds of outgrowing':>18}" + "".join(f"  {label + ' (90%)':>24}" for label in fits))
    for i, name in enumerate(names):
        cells = [f"x{np.exp(w[i]):.2f} ({np.exp(lo[i]):.2f}-{np.exp(hi[i]):.2f})" for w, lo, hi in fits.values()]
        print(f"  {name:>18}" + "".join(f"  {c:>24}" for c in cells))
    print(f"  judgment: " + ", ".join(f"{n} x{v:.2f}" for n, v in GROWTH_JUDGMENT.items()))
    return fits


class Odds:
    """The three outcomes (B7): he outgrows his ceiling (the growth odds,
    borrowed from the panel and brought to outcome A's rate), or he doesn't,
    and then busts (A = 0) or lands short of it. Fit on outcome A's classes:

    - P(outgrows): the panel's growth odds with GROWTH_JUDGMENT, plus one
      shift fit on A - how often a ceiling that grows is realized
    - outgrowing, how far: A past ceiling + MARGIN, a gamma
    - otherwise: the Poisson mean of A, P(A > 0) by logistic regression, and
      A given A > 0 a gamma of that mean, its spread by side

    Everything scales with `scale` (the kept lines, and the balance on
    pitchers), as the board scales his value."""

    def fit(self, a: pd.DataFrame, a_all: pd.DataFrame, panel: pd.DataFrame, reliever: float = None):
        self.growth = fit_growth(panel, "outgrows")
        y = a_all.outgrows_a.values.astype(float)
        offset = growth_logit(self.growth, a_all)
        self.shift = float(_map_logistic(np.zeros((len(a_all), 0)), y, np.zeros(0), np.ones(0), offset)[0])
        grown = a[a.outgrows_a]
        excess = (grown.a - grown.war_pot - ceiling_panel.MARGIN).clip(lower=1e-3)
        self.excess = stats.gamma.fit(excess, floc=0)          # (shape, 0, scale)
        rest = a[~a.outgrows_a]
        x = design(rest).values
        self.sticks = LogisticRegression(C=1e4, max_iter=5000).fit(x, rest.a.values > 0)
        p, mu = self.sticks.predict_proba(x)[:, 1], fit(rest, "a").predict(x)
        pos = rest.a.values > 0
        resid = (rest.a.values[pos] - mu[pos] / p[pos]) / (mu[pos] / p[pos])
        self.shape = {g: 1 / np.mean(resid[rest.group.values[pos] == g] ** 2) for g in ("hitter", "SP", "RP")}
        # the spread is read against the fit's own mean; the board's mean
        # carries the refit reliever factor
        self.mean = fit(rest, "a", reliever)
        return self

    def describe(self, growth_names, mean_names) -> dict:
        """The artifact's distribution. The board's E[v] stays the Poisson
        mean (decided 2026-11-10); the card's distribution is this one, with
        the rest's mean set so the whole matches it: (E[v] - q x what
        outgrowing is worth) / (1 - q)."""
        return {
            "growth": {"intercept": round(float(self.growth[0]), 4),
                       "coef": {n: round(float(c), 4) for n, c in zip(growth_names, self.growth[1:])},
                       "judgment": GROWTH_JUDGMENT, "reference_years": REFERENCE_YEARS,
                       "realized_shift": round(self.shift, 4)},
            "outgrown": {"margin": ceiling_panel.MARGIN, "excess_gamma": [round(float(self.excess[0]), 4),
                                                                          round(float(self.excess[2]), 4)]},
            "sticks": {"intercept": round(float(self.sticks.intercept_[0]), 4),
                       "coef": {n: round(float(c), 4) for n, c in zip(mean_names, self.sticks.coef_[0])}},
            "gamma_shape": {g: round(float(k), 4) for g, k in self.shape.items()},
        }

    def outgrows(self, d) -> np.ndarray:
        return 1 / (1 + np.exp(-(growth_logit(self.growth, d) + self.shift)))

    def parts(self, d, scale=1.0) -> dict:
        x = design(d).values
        p = self.sticks.predict_proba(x)[:, 1]
        mean = self.mean.predict(x)
        return {"q": self.outgrows(d), "p": p, "mean": mean * scale, "k": d.group.map(self.shape).values,
                "floor": (d.war_pot.values + ceiling_panel.MARGIN) * scale, "excess": self.excess[2] * scale}

    def expected(self, d, scale=1.0) -> np.ndarray:
        c = self.parts(d, scale)
        grown = c["floor"] + self.excess[0] * c["excess"]
        return (1 - c["q"]) * c["mean"] + c["q"] * grown

    def from_growth(self, d, scale=1.0) -> np.ndarray:
        """The part of E[v] the outgrowing outcome adds over the rest."""
        c = self.parts(d, scale)
        return c["q"] * (c["floor"] + self.excess[0] * c["excess"] - c["mean"])

    def card(self, d, scale=1.0) -> dict:
        """The card's outcomes as the board reads them (board_odds.card): his
        expected WAR here, short of outgrowing cut off at his ceiling."""
        c = self.parts(d, scale)
        return board_odds.card(self.expected(d, scale), c["q"], c["p"], c["k"], d.war_pot.values,
                               ceiling_panel.MARGIN, (self.excess[0], self.excess[2]))

    def cdf(self, d, v, scale=1.0) -> np.ndarray:
        return board_odds.card_cdf(v, self.card(d, scale))

    def quantile(self, d, q, scale=1.0) -> np.ndarray:
        return board_odds.card_quantile(q, self.card(d, scale))


def report_odds(g: pd.DataFrame, regular: dict, reliever: float):
    """B7: the three outcomes, held out one class at a time, against the
    Poisson mean and the board."""
    able = g[g.war_pot >= MIN_POTENTIAL_WAR].assign(kept=lambda x: kept(x))
    a = able[able["class"].isin(FIT_CLASSES) & able.a_settled]
    a_all = g[g["class"].isin(FIT_CLASSES) & g.a_settled]
    panel = g[g["class"].isin(GROWTH_PANEL_CLASSES)]

    full = Odds().fit(a, a_all, panel, reliever)
    poisson = fit(a, "a", reliever)

    def scale(d, k):   # POLISH read on the full fit's age penalty
        return d.kept.values * polish(d, poisson.coef_) * np.where(d.group == "hitter", 1.0, k)

    k_odds = side_balance(able, pd.Series(full.expected(able, scale(able, 1.0)), index=able.index))
    k_pois = side_balance(able, pd.Series(poisson.predict(design(able).values) * able.kept.values, index=able.index))
    print(f"  realized share of grown ceilings: x{np.exp(full.shift):.2f} on the odds; "
          f"how far past ceiling + {ceiling_panel.MARGIN:g}: mean {full.excess[0] * full.excess[2]:.2f} WAR")
    print(f"  pitcher balance: odds x{k_odds:.2f}, Poisson x{k_pois:.2f}")
    ev = full.expected(able, scale(able, k_odds))
    print(_shares_line("the odds", pitcher_shares(able.assign(x=ev), "x")))

    rows, pooled = [], []
    for year in sorted(a["class"].unique()):
        train, test = a[a["class"] != year], a[a["class"] == year]
        m = Odds().fit(train, a_all[a_all["class"] != year], panel[panel["class"] != year], reliever)
        sc = scale(test, k_odds)
        ev = m.expected(test, sc)
        y = test.a.clip(lower=0).values
        scores = {"board": test.board.values, "Poisson": fit(train, "a", reliever).predict(design(test).values) * scale(test, k_pois),
                  "the odds": ev}
        for key, s in scores.items():
            order = np.argsort(-s)
            rows.append({"key": key, "rho": spearmanr(s, y)[0], **{f"top {k}": y[order[:k]].mean() for k in TOP_K}})
        reg = test.group.map(regular).values
        top = np.zeros(len(test), bool)
        top[np.argsort(-ev)[:100]] = True
        pooled.append(pd.DataFrame({"y": y, "p90": m.quantile(test, 0.9, sc), "q": m.outgrows(test),
                                    "grew": test.outgrows_a.values, "p_reg": 1 - m.cdf(test, reg, sc), "reg": y >= reg,
                                    "war_pot": test.war_pot.values, "top100": top}))
    print("\n  held out, mean per class, judged on A:")
    print("\n".join("    " + line for line in pd.DataFrame(rows).groupby("key").mean().round(3).to_string().splitlines()))
    h = pd.concat(pooled)
    print(f"\n  above P90 (target 10%): all {(h.y > h.p90).mean():.0%}, top 100 {(h.y > h.p90)[h.top100].mean():.0%}")
    band = pd.cut(h.war_pot, [MIN_POTENTIAL_WAR, 1.5, 2.5, 4, 99])
    by = h.groupby(band, observed=True).apply(lambda x: f"{(x.y > x.p90).mean():.0%} | {x.p_reg.mean():.2f}/{x.reg.mean():.2f}")
    print("  by ceiling (above P90 | P(regular) pred/obs): " + "   ".join(f"{b}: {v}" for b, v in by.items()))
    for label, pred, obs in (("P(regular)", "p_reg", "reg"), ("P(outgrows)", "q", "grew")):
        dec = h.groupby(pd.qcut(h[pred].rank(method="first"), 10, labels=False)).agg(a=(pred, "mean"), b=(obs, "mean"))
        print(f"  {label} by decile, pred/obs: " + " ".join(f"{x:.2f}/{z:.2f}" for x, z in dec.values))
    share = full.from_growth(able, scale(able, k_odds)) / full.expected(able, scale(able, k_odds))
    print(f"\n  share of E[v] from outgrowing: median {np.median(share):.0%}, P90 {np.percentile(share, 90):.0%}")
    checks = {
        "held_out": pd.DataFrame(rows).groupby("key").mean().round(3).to_dict(orient="index"),
        "above_p90": {"all": round(float((h.y > h.p90).mean()), 3), "top_100": round(float((h.y > h.p90)[h.top100].mean()), 3)},
        "growth_share_of_ev": {"median": round(float(np.median(share)), 3), "p90": round(float(np.percentile(share, 90)), 3)},
    }
    return full, checks


def _shares_line(label, shares) -> str:
    cells = "  ".join(f"{lo}-{hi}: {s:4.0%}" for (lo, hi), s in zip(BUCKETS, shares))
    flag = "" if all(0.4 <= s <= 0.6 for s in shares) else "   <- outside 40-60%"
    return f"  {label:>22}  {cells}{flag}"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--league", default="yfmlb")
    p.add_argument("--data-dir", help="a DATA_DIR copy, e.g. fly_data (default: the app's)")
    p.add_argument("--table", help="cache the draftee table here (a .pkl); read it when it exists")
    p.add_argument("--out", default=str(ARTIFACTS_DIR / f"{ARTIFACT}.json"))
    p.add_argument("--panel", help="cache the ceiling panel here (a .pkl); read it when it exists")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    base = Path(args.data_dir) if args.data_dir else default_base_dir()
    if not (base / "league_snapshots" / args.league / "players.csv").exists():
        sys.exit("No league snapshot to judge outcomes on.")

    if args.table and Path(args.table).exists():
        d = pd.read_pickle(args.table)
    else:
        d = draftee_table(base, args.league)
        if args.table:
            d.to_pickle(args.table)
    # every column and judgment that reads readiness reads how developed he is
    d = d.assign(whole_readiness=d.readiness, readiness=developed(d))
    able = d[d.war_pot >= MIN_POTENTIAL_WAR]
    mature = able[able["class"].isin(FIT_CLASSES)]
    a, b = mature[mature.a_settled], mature[mature.b_settled]
    print(f"{len(d)} draftees, {len(able)} with {MIN_POTENTIAL_WAR}+ potential WAR; "
          f"fit on classes {FIT_CLASSES.start}-{FIT_CLASSES.stop - 1}")
    plays_w, reference = report_plays(able), plays_reference(able)
    model_a, model_b = fit(a, "a"), fit(b, "b")
    report_fit("A: value now (the fit)", a, "a", model_a)
    report_fit(f"B: MLB WAR through {B_LAST_AGE} (the check)", b, "b", model_b)
    fitted = float(np.exp(model_a.coef_[_column("RP")]))
    catcher, catcher_90 = catcher_factor(able, model_a, plays_w, reference)
    print(f"\ncatchers, realized over predicted on MLB WAR to {B_LAST_AGE} against the other hitters (not applied): "
          f"x{catcher:.2f} (90% x{catcher_90[0]:.2f} to x{catcher_90[1]:.2f}, "
          f"{int(((able.group == 'hitter') & able.b_settled & (able.role == 'C')).sum())} catchers)")
    reliever, ratios = reliever_factor(d, model_a, plays_w, reference)
    print(f"\nreliever factor, refit on classes {RELIEVER_CLASSES.start}-{RELIEVER_CLASSES.stop - 1}: "
          f"x{fitted:.2f} -> x{reliever:.2f} (realized / predicted: "
          + ", ".join(f"{g} {r:.2f}" for g, r in ratios.items()) + ")")
    model_a = fit(a, "a", reliever)
    print(f"\nreference: hitter, 21 at the draft, {REFERENCE_WAR:g} WAR at potential, 0 WAR readiness, "
          "normal makeup (full weight)")

    pred = predicted(able, model_a, plays_w, reference)
    balance = side_ramp(able, pd.Series(pred, index=able.index))
    final = balanced(able, pred, *balance)
    # a typical top-100 draftee's ceiling over his value, so the top of the
    # board keeps its scale (the 1-100 draft score's anchors)
    top = (able.assign(x=final).groupby("class").x.rank(ascending=False) <= 100) & (final > 0)
    upside_reference = float(np.median(able.war_pot.clip(lower=board_odds.MIN_SHARE_CEILING)[top] / final[top]))
    print(f"\npitcher share by rank within class, classes {able['class'].min()}-{able['class'].max()}:")
    shares = {"board": pitcher_shares(able, "board"),
              "fit": pitcher_shares(able.assign(x=pred), "x"),
              "fit, no judgment lines": pitcher_shares(able.assign(x=model_a.predict(design(odds_view(able)).values)), "x"),
              "fit, one factor": pitcher_shares(able.assign(x=balanced(able, pred, side_balance(able, pd.Series(pred, index=able.index)))), "x"),
              "fit, balanced": pitcher_shares(able.assign(x=ranked(able, final)), "x")}
    for label, s in shares.items():
        print(_shares_line(label if label != "fit, balanced" else f"fit, pitchers x{balance[0]:.2f} ramp {balance[1]:g}", s))

    print("\nheld out, one class at a time (mean per class), the fit with the judgment lines, balanced:")
    checks = {}
    for outcome, label in (("a", "A: value now"), ("b", f"B: MLB WAR to {B_LAST_AGE}")):
        table, preds = held_out(mature, able, outcome, balance, reliever)
        glove = glove_check(preds, outcome)
        checks[outcome] = {"rank": table.round(3).to_dict(orient="index"), "glove": glove.round(3).to_dict(orient="index")}
        print(f"  judged on {label}, fit on A\n" + "\n".join("    " + line for line in table.round(3).to_string().splitlines()))
        print("  hitters' realized / predicted: " + "   ".join(
            f"{band} {r['realized / predicted']:.2f} (n {r['n']:.0f})" for band, r in glove.iterrows()))

    print(f"\ngrowth odds: outgrowing the ceiling (+{ceiling_panel.MARGIN:g} WAR past draft day, and a regular):")
    g = growth_table(d, base, args.league, args.panel)
    growth_fits = report_growth(g)
    regular = ceiling_panel.regular_thresholds(base, args.league)
    print("\nthe three outcomes (outgrows / short / bust), held out:")
    distribution, distribution_checks = report_odds(g, regular, reliever)

    names = list(design(able.head(1)).columns)
    coef = dict(zip(names, model_a.coef_))
    artifact = {
        "version": ARTIFACT,
        "outcome": "A: v2 full-time WAR on current ratings in the latest snapshot, 25+, 0 once gone",
        "min_potential_war": MIN_POTENTIAL_WAR,
        "log_floor": LOG_FLOOR,
        "reference_war": REFERENCE_WAR,
        # realized WAR = base x (potential WAR / reference) ^ exponent x the factors
        "base": round(float(np.exp(model_a.intercept_)), 5),
        "potential_exponent": round(float(coef["log potential"]), 4),
        # per WAR at 21; the factor per WAR at another age is per_war x by_age's
        # by_age: a knot's factor a WAR on top, his draft age's knot weights
        # the exponents
        "readiness": {"per_war": round(float(np.exp(coef["readiness"])), 4), "clip": list(READINESS_CLIP),
                      "by_age": {label: round(float(np.exp(coef[f"readiness x age {label}"])), 4) for label in AGE_LABELS}},
        "role": {g: round(float(np.exp(coef[g])), 4) for g in ("SP", "RP")},
        # his draft age (on `date`, [month, day], of the draft year) between
        # the knots; at a knot, factor x (potential WAR / reference) ^ by_potential
        "age": {"date": list(board_odds.AGE_DATE), "knots": list(AGE_KNOTS), "reference": AGE_REFERENCE,
                "factor": {label: round(float(np.exp(coef[f"age {label}"])), 4) for label in AGE_LABELS},
                "by_potential": {label: round(float(coef[f"age {label} x potential"]), 4) for label in AGE_LABELS}},
        # tapered by his ceiling, but for fragile (FRAGILE: by side, untapered)
        "makeup": {label: round(float(np.exp(coef[label])), 4) for label in MEAN_MAKEUP},
        "taper": [development.FULL_WEIGHT_WAR, development.TAPERED_WAR, development.TAPERED_WEIGHT],
        "pitcher_balance": round(balance[0], 4),
        # x (his value / war) ^ ramp on top, his value as the board has it
        # before the balance
        "pitcher_ramp": {"ramp": balance[1], "war": RAMP_WAR},
        # the board ranks on value x upside: (ceiling / value / reference) ^
        # weight, reference a typical draftee's ceiling over his value
        "upside": {"weight": board_odds.UPSIDE_WEIGHT, "reference": round(upside_reference, 4)},
        # the playing-time factor (ranking/playing_time.py): a logistic of
        # his share of a regular's season on these columns (plays_design),
        # the bat's ceiling and WAR now unlogged
        "plays": pt.block(plays_w, plays_design(able.head(1)).columns, reference,
                          regular_pa=pt.REGULAR_PA, ages=list(PLAYS_AGES), clip=list(READINESS_CLIP)),
        # the judgment on top of the odds (ranking/draft_odds.py): these
        # ledger lines kept, a pitcher's velocity upside, and what's replaced
        "judgment": {"kept": list(KEPT), "velocity_steps": [list(s) for s in board_odds.VELOCITY_STEPS],
                     "stuff_steps": [list(s) for s in board_odds.STUFF_STEPS],
                     "control_step": [board_odds.CONTROL_STEP, board_odds.CONTROL_SPLIT],
                     "replaces": list(board_odds.REPLACES), "polish": POLISH,
                     "pitcher_polish": PITCHER_POLISH,
                     "teen_readiness": TEEN_READINESS, "age_22_factor": AGE_22_FACTOR, "fragile": FRAGILE,
                     "glove_weight": board_odds.GLOVE_WEIGHT, "share_cap": board_odds.SHARE_CAP},
        # a regular, on the full-time scale: the card's "chance he becomes a regular"
        "regular": regular,
        "distribution": distribution.describe(list(growth_design(g.head(1)).columns), names),
        "check": {"held_out": checks, "pitcher_share": {k: [round(x, 3) for x in v] for k, v in shares.items()},
                  "catcher": [round(catcher, 3), [round(x, 3) for x in catcher_90]],
                  "reliever": {"fit": round(fitted, 4),
                               "realized_over_predicted": {g: round(r, 3) for g, r in ratios.items()}},
                  "b_fit": {n: round(float(c), 4) for n, c in zip(names, model_b.coef_)},
                  "distribution": distribution_checks,
                  "growth_90": {label: {n: [round(float(np.exp(l)), 3), round(float(np.exp(h)), 3)]
                                        for n, l, h in zip(growth_design(g.head(1)).columns, lo, hi)}
                                for label, (_, lo, hi) in growth_fits.items()}},
        "meta": {
            "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "league": args.league,
            "fit_classes": [FIT_CLASSES.start, FIT_CLASSES.stop - 1],
            "draftees": {"a": len(a), "b": len(b)},
        },
    }
    if args.dry_run:
        return
    Path(args.out).write_text(json.dumps(artifact, indent=1) + "\n")
    print(f"\nwrote {args.out}")


if __name__ == "__main__":
    main()
