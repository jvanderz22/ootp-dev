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
it, plus the innings credit - linear in q, so the value is c a[j,k] - d y[j,k].
His Control floor shrinks that value only when it's above replacement: a
pitcher with no Control is worth nothing to a ranking, but on a roster he
pitches the innings and costs every run (Control-30 MLB arms ran -0.8 WAR per
100 IP in 2042, ranking/value.py).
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


def pen_role(spot) -> str:
    """Decided 2026-11-22: CL for spot 1, SU for 2-4, MR for 5-8."""
    return "CL" if spot == 1 else "SU" if spot <= 4 else "MR"


def group(k) -> tuple:
    return next(g for g in TILT_GROUPS if g[0] <= k <= g[1])


@dataclass
class Staff:
    rotation: list          # [Pitcher], best first
    bullpen: list           # [(spot, Pitcher, his share of left-handers)]
    war: float              # season WAR from the 13
    lefty_cost: float       # WAR the lefty nudge cost (0 when it didn't decide)
    nudged: tuple = None    # (lefty added, the righty he displaced) when it decided

    @property
    def starter_war(self) -> float:
        return sum(starter(p) for p in self.rotation)

    @property
    def reliever_war(self) -> float:
        return self.war - self.starter_war


class Pen:
    """The value of a reliever at each bullpen spot."""

    def __init__(self, model=None, replacement=None, league=None):
        """`league`: whose value model and spots (the default league's where
        it has none of its own)."""
        model = model or value.load(league=league)
        replacement = replacement or value.replacement(league)
        self.leverage = replacement.bullpen
        rp = model.pitcher["rp"]
        self.league_era, self.weight = model.pitcher["league_era"], rp["statsplus_leverage_weight"]
        self.per_run, self.per_nine, self.innings = rp["per_run"], rp["per_nine"], model.reliever_innings

    def credit(self, k) -> float:
        return 1 + self.weight * (self.leverage[k - 1] - 1)

    def terms(self, p, k) -> tuple:
        """(c, d): his WAR at spot k is c - d x his share of left-handers."""
        nines = self.innings(p.stamina) / 9
        c = nines * (self.per_run * (self.league_era - p.era["RHB"]) * self.credit(k) + self.per_nine)
        d = nines * self.per_run * (p.era["LHB"] - p.era["RHB"]) * self.credit(k)
        # the sign at the group's share decides, which keeps it linear in q
        q = floored(p, c - d * LHB_SHARE[group(k)])
        return c * q, d * q

    def war(self, p, k, lefties) -> float:
        c, d = self.terms(p, k)
        return c - d * lefties

    @staticmethod
    def era(p, lefties) -> float:
        """His relief ERA at `lefties` share of left-handed batters."""
        return p.era["RHB"] + lefties * (p.era["LHB"] - p.era["RHB"])

    def usual(self, p, k=1) -> float:
        """His WAR at spot k at the group's share, for ordering candidates."""
        return self.war(p, k, LHB_SHARE[group(k)])


def floored(p, war) -> float:
    """The factor on `war`: his Control floor above replacement, 1 below."""
    return p.floor if war > 0 else 1.0


def starter(p) -> float:
    return p.starter_war * floored(p, p.starter_war)


def candidates(pitchers, pen) -> list:
    keep = {p.id for p in sorted((p for p in pitchers if p.starter_war > 0), key=lambda p: -starter(p))[:SP_POOL]}
    by_relief = sorted(pitchers, key=lambda p: -pen.usual(p))
    keep.update(p.id for p in by_relief[:RP_POOL])
    keep.update(p.id for p in [p for p in by_relief if p.throws == "L"][:LHP_POOL])
    return [p for p in pitchers if p.id in keep]


def _program(pool, pen, penalty, min_lefties, lock=(), forbid=(), need_from=()) -> tuple:
    """The staff program over `pool`. For the rotation's next man up: `lock`
    ids must start, `forbid` ids can't, and at least one starter must come
    from `need_from` when it's given."""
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
    rotation = min(ROTATION, len(starters))
    m.row({("r", p.id): 1 for p in starters}, rotation, rotation)
    # every spot filled, unless the org hasn't the arms (then the low ones go)
    filled = min(BULLPEN, len(pool) - rotation)
    for k in range(1, BULLPEN + 1):
        m.row({("a", p.id, k): 1 for p in pool}, hi=1)
    m.row({("a", p.id, k): 1 for p in pool for k in range(1, BULLPEN + 1)}, filled, filled)
    for p in pool:
        m.row({("r", p.id): 1 if ("r", p.id) in m else 0, **{("a", p.id, k): 1 for k in range(1, BULLPEN + 1)}}, hi=1)
    for g in TILT_GROUPS:
        # the group's left-handers: its share of the batters its filled spots face
        spots = range(g[0], g[1] + 1)
        m.row({**{("y", p.id, k): 1 for p in pool for k in spots},
               **{("a", p.id, k): -LHB_SHARE[g] for p in pool for k in spots}}, 0, 0)
    for p in pool:
        if ("r", p.id) in m and p.id in lock:
            m.row({("r", p.id): 1}, 1, 1)
        if ("r", p.id) in m and p.id in forbid:
            m.row({("r", p.id): 1}, 0, 0)
    if need_from:
        m.row({("r", p.id): 1 for p in pool if p.id in need_from and ("r", p.id) in m}, lo=1)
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
        p = next((p for p in pool if on(("a", p.id, k))), None)
        if p is None:
            continue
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


@dataclass
class RotationOption:
    """Who takes a rotation spot when a starter goes down."""
    player: object              # the new starter
    promoted: bool              # from the bullpen (else a call-up)
    pen_role: str = None        # his bullpen role before, when promoted
    net: float = 0.0            # staff WAR over the staff a starter short
    backfill: object = None     # who takes his bullpen spot, when promoted


# the rotation's depth past its five: SP6-SP8
ROTATION_DEPTH = 3


def rotation_next(pitchers, staff, pen=None, penalty=NO_LEFTY_PENALTY, min_lefties=MIN_LEFTIES,
                  depth=ROTATION_DEPTH) -> list:
    """The rotation's depth chart past its five: re-solve the staff a starter
    short for the best way to fill the spot - a reliever moving up (the pen
    re-sorted behind him) or a call-up - then again with him ruled out, and
    so on, `depth` deep. Each is credited with what it adds to the staff over
    leaving the spot empty, so the list runs best first."""
    pen = pen or Pen()
    if len(staff.rotation) < ROTATION:
        return []
    lost = staff.rotation[-1]
    keep = {p.id for p in staff.rotation if p is not lost}
    in_pen = {p.id: k for k, p, _ in staff.bullpen}
    pool = candidates([p for p in pitchers if p.id != lost.id], pen)
    by_id = {p.id for p in pool}
    for p in staff.rotation + [p for _, p, _ in staff.bullpen]:
        if p is not lost and p.id not in by_id:
            pool.append(p)
            by_id.add(p.id)
    short = staff.war - starter(lost)
    out, ruled_out = [], set()
    for _ in range(depth):
        try:
            got, _ = _program(pool, pen, penalty, min_lefties, lock=keep, forbid=ruled_out)
        except RuntimeError:
            break
        rotation, bullpen, war = _read(pool, pen, got)
        new = next((p for p in rotation if p.id not in keep), None)
        if new is None:
            break
        promoted = new.id in in_pen
        backfill = next((p for _, p, _ in bullpen if p.id not in in_pen), None) if promoted else None
        out.append(RotationOption(new, promoted, pen_role(in_pen[new.id]) if promoted else None,
                                  war - short, backfill))
        ruled_out.add(new.id)
    return out
