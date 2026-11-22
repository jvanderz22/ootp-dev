"""Suggested moves for the active roster (plans/roster-moves-plan.md): the
call-ups worth the most WAR, one at a time.

Each step tries the org's best available players off the roster, one per
solve, with the roster otherwise as it is. The solve picks who he displaces.
The best of them is the move, and the next step starts from the roster after
it, so each move's WAR is what it adds on top of the ones before. Hitters
and pitchers are separate: a call-up displaces one of his own side.

In season the 26 is full, so the displaced player goes down. In the
offseason the MLB roster runs past 26, so a move puts a player on the MLB
roster (a 40-man spot) and the displaced one only drops out of the best 26.
"""
from dataclasses import dataclass

from roster import hitters as hitter_program
from roster import pitchers as pitcher_program
from roster.plan import ROSTER

# a move worth less than this isn't suggested
MIN_GAIN = 0.1
# at most this many moves a side
MOST = 6
# the off-roster players tried each step, by their value alone
CANDIDATES = 8


@dataclass
class Move:
    side: str                   # "hitters" | "pitchers"
    player: object              # comes up (or onto the MLB roster)
    out: object                 # goes down, or out of the best 26; None for an open spot
    war: float                  # what the move adds


def hitter_value(x) -> float:
    return max((hitter_program.blended(x, p) for p in x.fielding), default=0.0)


def pitcher_value(p, pen) -> float:
    return max(pitcher_program.starter(p), pen.usual(p, 5))


def moves(plan) -> list:
    """[Move] for an Active `plan` (roster/plan.py `active`), best first by
    side: hitters, then pitchers."""
    return _hitters(plan) + _pitchers(plan)


def _hitters(plan) -> list:
    pool, size, lineups = list(plan.bats), plan.size, plan.lineups
    in_season = not plan.offseason
    room = max(0, ROSTER - plan.carried) if in_season else 0   # open spots
    on = {x.id for x in pool}
    tried = sorted((x for x in plan.hitters if x.id not in on), key=lambda x: -hitter_value(x))[:CANDIDATES]
    out = []
    while tried and len(out) < MOST:
        n = size + 1 if room else size
        steps = [(c, hitter_program.solve(pool + [c], n)) for c in tried]
        steps = [(c, got) for c, got in steps if any(y is c for y in got.roster)]
        if not steps:
            break
        c, got = max(steps, key=lambda t: t[1].war)
        if got.war - lineups.war < MIN_GAIN:
            break
        kept = {y.id for y in got.roster}
        gone = next((y for y in lineups.roster if y.id not in kept), None)
        out.append(Move("hitters", c, gone, got.war - lineups.war))
        pool.append(c)
        if in_season and gone is not None:
            pool.remove(gone)
        if n > size:
            room -= 1
        size, lineups = n, got
        # a player who didn't make it this step won't next
        tried = [x for x, _ in steps if x is not c]
    return out


def _pitchers(plan) -> list:
    pool, staff, pen = list(plan.arms), plan.staff, plan.pen
    in_season = not plan.offseason
    on = {p.id for p in pool}
    tried = sorted((p for p in plan.pitchers if p.id not in on), key=lambda p: -pitcher_value(p, pen))[:CANDIDATES]
    staffed = lambda s: {p.id for p in s.rotation} | {p.id for _, p, _ in s.bullpen}
    out = []
    while tried and len(out) < MOST:
        steps = [(c, pitcher_program.solve(pool + [c], pen, min_lefties=plan.min_lefties)) for c in tried]
        steps = [(c, got) for c, got in steps if c.id in staffed(got)]
        if not steps:
            break
        c, got = max(steps, key=lambda t: t[1].war)
        if got.war - staff.war < MIN_GAIN:
            break
        kept, before = staffed(got), staffed(staff)
        gone = next((p for p in pool if p.id in before and p.id not in kept), None)
        out.append(Move("pitchers", c, gone, got.war - staff.war))
        pool.append(c)
        if in_season and gone is not None:
            pool.remove(gone)
        staff = got
        tried = [p for p, _ in steps if p is not c]
    return out


def payload(plan, found, url=None) -> dict:
    """The Moves view's data: the active roster's WAR and each move, with the
    running total."""
    from roster.plan import _player   # noqa: the payload helpers live there

    rows, total = [], plan.war
    for m in found:
        total += m.war
        rows.append({"side": m.side, "player": _player(m.player, url),
                     "out": _player(m.out, url) if m.out else None,
                     "war": round(m.war, 2), "total": round(total, 2),
                     "needs_forty_man": not m.player.status.on_40})
    return {"war": round(plan.war, 2), "offseason": plan.offseason, "moves": rows}
