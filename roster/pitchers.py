"""The pitcher program (plans/roster-optimizer-plan.md, step 3): a rotation of
5 at their starter WAR, and 8 relievers in the bullpen's spots by leverage,
sharing the left-handed batters each leverage group faces.

    r[j]      in the rotation (5)
    a[j,k]    pitches bullpen spot k (one each; a pitcher takes one role)
    y[j,k]    a[j,k] x the share of his batters that are left-handed: within
              TILT of the group's share at his spot (how far a manager can
              steer matchups there), and the group's left-handers fixed, so
              relievers compete for the same left-handed pockets
    z         the pen has a lefty; an all-righty pen costs NO_LEFTY_PENALTY

A reliever at spot k facing a share q of left-handers is worth his runs saved
against that mix, at the spot's leverage credited as StatsPlus's WAR credits
it, plus the innings credit, all under his Control floor - linear in q, so
the value is c a[j,k] - d y[j,k].
"""
from dataclasses import dataclass

from ranking import value
from ranking.fitting.replacement import TILT_GROUPS
from roster.program import Program

ROTATION, BULLPEN = value.ROTATION, value.BULLPEN
# measured (2026-11-22): the share of left-handed batters bullpen spots 1-2,
# 3-4 and 5-8 faced in 2042 (a team's 8 busiest relievers, by leverage)
LHB_SHARE = {(1, 2): 0.335, (3, 4): 0.321, (5, 8): 0.330}
# the most a reliever's share of left-handers moves from his group's, by spot:
# RELIEF_TILT, read as the spot's freedom
TILT = value.RELIEF_TILT
# judgment (2026-11-22), tuned in phase 4: what an all-righty pen costs past
# what the pockets price - the AI stacks left-handed pinch hitters against it
NO_LEFTY_PENALTY = 0.25
MIN_LEFTIES = 0
# a nudge that costs less than this (WAR) only broke a tie
TIE = 0.005
# candidates kept: the best starters, relievers, and lefty relievers
SP_POOL, RP_POOL, LHP_POOL = 12, 25, 8


def group(k) -> tuple:
    return next(g for g in TILT_GROUPS if g[0] <= k <= g[1])


@dataclass
class Staff:
    rotation: list          # [Pitcher], best first
    bullpen: list           # [(spot, Pitcher, his share of left-handers)]
    war: float              # season WAR from the 13
    lefty_cost: float       # WAR the lefty nudge cost (0 when it didn't decide)
    nudged: tuple = None    # (lefty added, the righty he displaced) when it decided


class Pen:
    """The value of a reliever at each bullpen spot."""

    def __init__(self, model=None, replacement=None):
        model = model or value.load()
        replacement = replacement or value.replacement()
        self.leverage = replacement.bullpen
        rp = model.pitcher["rp"]
        self.league_era, self.weight = model.pitcher["league_era"], rp["statsplus_leverage_weight"]
        self.per_run = rp["per_run"] * model.workloads["reliever_ip"] / 9
        self.innings = rp["per_nine"] * model.workloads["reliever_ip"] / 9

    def credit(self, k) -> float:
        return 1 + self.weight * (self.leverage[k - 1] - 1)

    def terms(self, p, k) -> tuple:
        """(c, d): his WAR at spot k is c - d x his share of left-handers."""
        c = (self.per_run * (self.league_era - p.era["RHB"]) * self.credit(k) + self.innings) * p.floor
        d = self.per_run * (p.era["LHB"] - p.era["RHB"]) * self.credit(k) * p.floor
        return c, d

    def war(self, p, k, lefties) -> float:
        c, d = self.terms(p, k)
        return c - d * lefties

    def usual(self, p, k=1) -> float:
        """His WAR at spot k at the group's share, for ordering candidates."""
        return self.war(p, k, LHB_SHARE[group(k)])


def starter(p) -> float:
    return p.starter_war * p.floor


def candidates(pitchers, pen) -> list:
    keep = {p.id for p in sorted((p for p in pitchers if p.starter_war > 0), key=lambda p: -starter(p))[:SP_POOL]}
    by_relief = sorted(pitchers, key=lambda p: -pen.usual(p))
    keep.update(p.id for p in by_relief[:RP_POOL])
    keep.update(p.id for p in [p for p in by_relief if p.throws == "L"][:LHP_POOL])
    return [p for p in pitchers if p.id in keep]


def _program(pool, pen, penalty, min_lefties) -> tuple:
    m = Program()
    for p in pool:
        if p.starter_war > 0:
            m.binary(("r", p.id), starter(p))
        for k in range(1, BULLPEN + 1):
            c, d = pen.terms(p, k)
            share, t = LHB_SHARE[group(k)], TILT[k - 1]
            m.binary(("a", p.id, k), c)
            m.var(("y", p.id, k), -d, ub=1.0)
            m.row({("y", p.id, k): 1, ("a", p.id, k): -(share + t)}, hi=0)
            m.row({("y", p.id, k): -1, ("a", p.id, k): share - t}, hi=0)
    starters = [p for p in pool if p.starter_war > 0]
    m.row({("r", p.id): 1 for p in starters}, min(ROTATION, len(starters)), min(ROTATION, len(starters)))
    for k in range(1, BULLPEN + 1):
        m.row({("a", p.id, k): 1 for p in pool}, 1, 1)
    for p in pool:
        m.row({("r", p.id): 1 if ("r", p.id) in m else 0, **{("a", p.id, k): 1 for k in range(1, BULLPEN + 1)}}, hi=1)
    for g in TILT_GROUPS:
        spots = range(g[0], g[1] + 1)
        total = LHB_SHARE[g] * len(spots)
        m.row({("y", p.id, k): 1 for p in pool for k in spots}, total, total)
    lefty_spots = {("a", p.id, k): 1 for p in pool if p.throws == "L" for k in range(1, BULLPEN + 1)}
    m.binary("z", penalty)
    m.row({"z": 1, **{key: -1 for key in lefty_spots}}, hi=0)
    if min_lefties:
        m.row(lefty_spots, lo=min_lefties)
    got, objective = m.solve()
    return got, objective - penalty   # the objective counts penalty x z; an all-righty pen pays it


def _read(pool, pen, got) -> tuple:
    on = lambda key: got.get(key, 0.0) > 0.5
    rotation = sorted((p for p in pool if on(("r", p.id))), key=lambda p: -starter(p))
    bullpen, war = [], sum(starter(p) for p in rotation)
    for k in range(1, BULLPEN + 1):
        p = next(p for p in pool if on(("a", p.id, k)))
        lefties = got[("y", p.id, k)]
        bullpen.append((k, p, lefties))
        war += pen.war(p, k, lefties)
    return rotation, bullpen, war


def solve(pitchers, pen=None, penalty=NO_LEFTY_PENALTY, min_lefties=MIN_LEFTIES) -> Staff:
    pen = pen or Pen()
    pool = candidates(pitchers, pen)
    got, _ = _program(pool, pen, penalty, min_lefties)
    rotation, bullpen, war = _read(pool, pen, got)
    cost, nudged = 0.0, None
    if penalty and any(p.throws == "L" for _, p, _ in bullpen):
        free, _ = _program(pool, pen, 0.0, min_lefties)
        _, free_pen, free_war = _read(pool, pen, free)
        if not any(p.throws == "L" for _, p, _ in free_pen) and free_war - war > TIE:
            cost = free_war - war
            added = {p.id for _, p, _ in bullpen} - {p.id for _, p, _ in free_pen}
            dropped = {p.id for _, p, _ in free_pen} - {p.id for _, p, _ in bullpen}
            by_id = {p.id: p for p in pool}
            lefty = next((by_id[i] for i in added if by_id[i].throws == "L"), None)
            righty = max((by_id[i] for i in dropped), key=lambda p: pen.usual(p), default=None)
            nudged = (lefty, righty)
    return Staff(rotation, bullpen, war, cost, nudged)
