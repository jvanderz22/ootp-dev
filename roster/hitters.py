"""The hitter program (plans/roster-optimizer-plan.md, step 2): the 13 hitters
that make the most WAR across two lineups, vs RHP and vs LHP, with every
position's rest days covered by a bench player who can play it.

    maximize  sum_h w_h sum_{i,p} s[i,p,h] (1 - rest_p) war(i, p, h)
              + sum_{i,p} b[i,p] rest_p war(i, p, blended)
              - HOLE_WAR x (each unfilled start and rest day)

    x[i]      on the 26 (13 of them)
    s[i,p,h]  starts at p against hand h: one a position a lineup, at most
              one position a player a lineup, only on the 26
    b[i,p]    his share of p's rest days: only a player who covers p and
              isn't a vs-RHP regular, at most BACKUP_CAP of a season in all

Batting order is set after the solve (`order`).
"""
from dataclasses import dataclass

from roster.inputs import HANDS, POSITIONS
from roster.program import Program

HITTERS = 13
# decided 2026-11-22: the share of games a starter sits; none at DH
REST = {"C": 0.20, "DH": 0.0}
REST_ELSEWHERE = 0.06
# the share of games against each starter's hand: 2042 MLB starts, 1,484 of
# 5,179 by left-handers
HAND_WEIGHT = {"vR": 0.71, "vL": 0.29}
# judgment: one bench player covers at most a third of a season's games
BACKUP_CAP = 1 / 3
# the price of a start or rest day nobody fills, WAR a full season: big
# enough that a hole is only ever the org having no one
HOLE_WAR = 10.0
# candidates kept: the best this many at each position and hand to start,
# and to back up
START_POOL, BACKUP_POOL = 12, 8


def rest(position) -> float:
    return REST.get(position, REST_ELSEWHERE)


def blended(hitter, position) -> float:
    return sum(HAND_WEIGHT[h] * hitter.war(position, h) for h in HANDS)


@dataclass
class Lineups:
    roster: list            # the 13 Hitters
    lineups: dict           # {hand: [(position, Hitter)] in batting order}
    backups: dict           # {position: [(Hitter, share of its rest days)]}
    holes: list             # ("start", position, hand) / ("backup", position)
    war: float              # season WAR from the 13, holes at 0


def candidates(hitters) -> list:
    keep = set()
    for p in POSITIONS:
        for h in HANDS:
            able = [x for x in hitters if p in x.fielding]
            keep.update(x.id for x in sorted(able, key=lambda x: -x.war(p, h))[:START_POOL])
        if rest(p):
            able = [x for x in hitters if p in x.covers and p in x.fielding]
            keep.update(x.id for x in sorted(able, key=lambda x: -blended(x, p))[:BACKUP_POOL])
    return [x for x in hitters if x.id in keep]


def solve(hitters, size=HITTERS) -> Lineups:
    pool = candidates(hitters)
    m = Program()
    for x in pool:
        m.binary(("x", x.id))
        for p in x.fielding:
            for h in HANDS:
                m.binary(("s", x.id, p, h), HAND_WEIGHT[h] * (1 - rest(p)) * x.war(p, h))
            if rest(p) and p in x.covers:
                m.var(("b", x.id, p), rest(p) * blended(x, p))
    for p in POSITIONS:
        for h in HANDS:
            m.var(("hole", p, h), -HOLE_WAR * HAND_WEIGHT[h] * (1 - rest(p)))
            m.row({("hole", p, h): 1, **{("s", x.id, p, h): 1 for x in pool if p in x.fielding}}, 1, 1)
        if rest(p):
            m.var(("hole", p), -HOLE_WAR * rest(p))
            m.row({("hole", p): 1, **{("b", x.id, p): 1 for x in pool if ("b", x.id, p) in m}}, 1, 1)
    m.row({("x", x.id): 1 for x in pool}, min(size, len(pool)), min(size, len(pool)))
    for x in pool:
        for h in HANDS:
            m.row({("x", x.id): -1, **{("s", x.id, p, h): 1 for p in x.fielding}}, hi=0)
        regular = {("s", x.id, p, "vR"): 1 for p in x.fielding}
        backs = [p for p in POSITIONS if ("b", x.id, p) in m]
        for p in backs:
            m.row({("b", x.id, p): 1, ("x", x.id): -1, **regular}, hi=0)
        if backs:
            m.row({**{("b", x.id, p): rest(p) for p in backs}, ("x", x.id): -BACKUP_CAP,
                   **{k: BACKUP_CAP for k in regular}}, hi=0)
    got, _ = m.solve()
    return _read(pool, got)


def _read(pool, got) -> Lineups:
    on = lambda key: got.get(key, 0.0) > 0.5
    roster = [x for x in pool if on(("x", x.id))]
    lineups, war, holes = {}, 0.0, []
    for h in HANDS:
        lineup = []
        for p in POSITIONS:
            starter = next((x for x in roster if on(("s", x.id, p, h))), None)
            if starter is None:
                holes.append(("start", p, h))
                continue
            lineup.append((p, starter))
            war += HAND_WEIGHT[h] * (1 - rest(p)) * starter.war(p, h)
        lineups[h] = order(lineup, h)
    backups = {}
    for p in POSITIONS:
        if not rest(p):
            continue
        shares = [(x, got[("b", x.id, p)]) for x in roster if got.get(("b", x.id, p), 0.0) > 1e-6]
        backups[p] = sorted(shares, key=lambda t: -t[1])
        war += sum(share * rest(p) * blended(x, p) for x, share in shares)
        if got.get(("hole", p), 0.0) > 1e-6:
            holes.append(("backup", p))
    return Lineups(roster, lineups, backups, holes, war)


def order(lineup, hand) -> list:
    """The solve's quick order, and the batting order search's starting point
    (the Roster page's order comes from roster/lineup.py). The usual
    pattern: the best two hitters bat 2nd and 4th, the best on-base
    read of the top three leads off, then down the order by wRC+ against
    `hand` (the on-base read is Eye + Contact against it)."""
    ranked = sorted(lineup, key=lambda t: -t[1].wrc[hand])
    top = ranked[:3]
    if not top:
        return []
    lead = max(top, key=lambda t: t[1].on_base.get(hand, 0))
    best = [t for t in top if t is not lead]
    after = ranked[3:]
    return [lead] + best[:1] + after[:1] + best[1:] + after[1:]
