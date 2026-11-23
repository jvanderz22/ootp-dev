"""The hitter program (plans/roster-optimizer-plan.md, step 2): the 13 hitters
that make the most WAR across two lineups, vs RHP and vs LHP, with every
position's rest days covered by a bench player who can play it, or by a
regular who slides over while a bench player takes his spot.

    maximize  sum_h w_h sum_{i,p} s[i,p,h] (1 - rest_p) start(i, p, h)
              + sum_{i,p} b[i,p] rest_p war(i, p, blended)
              + sum_{j,q,p} v[j,q,p] rest_p (war(j, p, blended) - war(j, q, blended))
              + sum_{i,q} f[i,q] war(i, q, blended)
              + sum_{i,p,h,r} ph[i,p,h,r] (rest_of_game(i, p, h, r) - pinch_h PINCH_MARGIN)
                              - out[i,p,h,r] rest_of_game(i, p, h, r)
              - HOLE_WAR x (each unfilled start and rest day)

    x[i]      on the 26 (13 of them)
    s[i,p,h]  starts at p against hand h: one a position a lineup, at most
              one position a player a lineup, only on the 26
    b[i,p]    his share of p's rest days: only a player who covers p and
              isn't a vs-RHP regular, at most BACKUP_CAP of a season in all
    v[j,q,p]  a slide: the share of p's rest days the vs-RHP regular at q,
              who covers p, plays p instead
    f[i,q]    the share of a season bench player i plays q while its
              regular is away (one who covers q, or anyone at DH): it
              balances sum_p rest_p v[., q, p], and counts toward his
              BACKUP_CAP like b. Each p's rest days are b's, v's and the
              hole's, summing to 1.

    ph[i,p,h,r]   his share of lineup h's games he pinch hits at p against a
                  reliever of hand r: only off lineup h, at a position he
                  plays (or DH), once a game, MAX_PINCH a game in all
    out[j,p,h,r]  the share starter j is hit for there: only j starting at
                  p, at most the share of relievers of hand r; ph and out
                  balance at each p, h, r

Pinch hitting (plans/batting-order-plan.md, "Bench construction"): the late
PAs a bench bat takes from a starter who can't hit the reliever's hand. It's
what makes a lefty-heavy lineup carry a righty bat, and a platoon bat earn
his spot off the bench in the games he doesn't start. `bat(x, r)` is his
batting WAR a PA against r, and pinch_h lineup h's games times PINCH_PA
(`pinch_value`). `rest_of_game` is the hitting and the glove that's in the
game after the switch (`late`): the pinch hitter stays in. The 3 innings and change of relievers come at
the opponent's matchups: the hand that's worse for each three in a row
MATCHUP of the time, else the league's share of lefties (`relievers`). That
depends on the lineup, so the solve runs twice: on the league's mix, then on
the mix against the lineups it picked.

A starter's own PAs against the bullpen count the same way (`start_war`):
RELIEF_SHARE of them at the relievers' hands, the rest at the starter's.
Otherwise a regular who crushes lefties would only be paid for it off the
bench, and the solve would sit him against righties to pinch hit him late.

Batting order is set after the solve (`order`).
"""
from dataclasses import dataclass, field

from roster.inputs import HANDS, POSITIONS
from roster.lineup import STARTER_INNINGS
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
# pinch hitting:
# - PINCH_PA: the PAs a pinch hitter gets against the reliever he's sent up
#   for. Calibrated to roster/simulate.py, which plays them out: at two a
#   game the solve credits about 70% of the simulator's runs, the gap mostly
#   the margin below, which the simulator doesn't charge (nor the glove).
# - MAX_PINCH: pinch hits a game, decided 2026-11-22: up to three is how a
#   bench is best used. It rarely binds: each bench bat hits once a game,
#   and the margin and the glove decide the rest (yfmlb: a median 0.5 WAR a
#   club at two or three, 0.4 at one).
# - PINCH_MARGIN: the edge a PA he needs over the hitter due up, WAR: 0.02
#   runs at 0.088 WAR a run, about 16 points of wRC+. It stands for the
#   bench spent (the glove is scored on its own).
# - PINCH_FIELD: the share of a game he fields after he's in: about three
#   innings, from when the starter's out (roster/lineup.py STARTER_INNINGS).
PINCH_PA = 1.3
MAX_PINCH = 3
PINCH_MARGIN = 0.0018
PINCH_FIELD = 1 / 3
GAMES = 162
# relievers by hand: the league's lefties (roster/lineup.py LEFTY_RELIEVERS,
# yfmlb 2042), and how often the opponent gets the hand he wants (MATCHUP)
LEFTY_RELIEVERS = 0.284
MATCHUP = 0.7
LEAGUE_MIX = {"vR": 1 - LEFTY_RELIEVERS, "vL": LEFTY_RELIEVERS}
# the share of a starter's PAs against the bullpen: the innings after the
# starting pitcher's
RELIEF_SHARE = (9 - STARTER_INNINGS) / 9


def rest(position) -> float:
    return REST.get(position, REST_ELSEWHERE)


def blended(hitter, position) -> float:
    return sum(HAND_WEIGHT[h] * hitter.war(position, h) for h in HANDS)


def start_war(hitter, position, hand, mix) -> float:
    """A full season starting at `position` in lineup `hand`: his PAs against
    the starter at `hand`, RELIEF_SHARE of them against the relievers in
    `mix[hand]`."""
    late = sum(mix[hand][r] * (hitter.batting[r] - hitter.batting[hand]) for r in HANDS)
    return hitter.war(position, hand) + RELIEF_SHARE * late


def bat(hitter, hand) -> float:
    """His batting WAR a PA against `hand`."""
    return hitter.batting[hand] / hitter.pa


def pinch_hitter(hitter) -> bool:
    """Whether he pinch hits: not a bench player who only catches (the
    backup catcher stays put)."""
    return bool(set(hitter.fielding) - {"C", "DH"})


def pinch_spots(hitter) -> list:
    """The positions he can pinch hit at and stay in the game."""
    return [p for p in POSITIONS if p in hitter.fielding or p == "DH"]


def relievers(lineup) -> dict:
    """{hand: share of the relievers} that face `lineup` ([(position,
    Hitter)]): for each three in a row in the usual order, the hand that's
    worse for them MATCHUP of the time, else the league's mix."""
    players = [x for _, x in order(lineup, "vR")]
    if not players:
        return LEAGUE_MIX
    n = len(players)
    lefty = sum(sum(bat(players[(k + j) % n], "vL") - bat(players[(k + j) % n], "vR") for j in range(3)) < 0
                for k in range(n)) / n
    left = MATCHUP * lefty + (1 - MATCHUP) * LEFTY_RELIEVERS
    return {"vR": 1 - left, "vL": left}


def pinch_value(hand) -> float:
    """WAR a season for a share of 1 at `hand`'s lineup: its games times the
    PAs a pinch hit."""
    return GAMES * HAND_WEIGHT[hand] * PINCH_PA


def late(hitter, position, hand, reliever) -> float:
    """WAR a season for `hitter` playing the rest of every `hand` game at
    `position` against a `reliever`: his PAs and his glove."""
    return pinch_value(hand) * bat(hitter, reliever) + HAND_WEIGHT[hand] * PINCH_FIELD * hitter.fielding[position]


@dataclass
class Lineups:
    roster: list            # the 13 Hitters
    lineups: dict           # {hand: [(position, Hitter)] in batting order}
    backups: dict           # {position: [(Hitter, share of its rest days)]}, sliding regulars in
    holes: list             # ("start", position, hand) / ("backup", position)
    war: float              # season WAR from the 13, holes at 0, pinch hitting in
    # pinch hitting: {position: [(Hitter, pinch hits a game there, WAR)]}
    pinch: dict = field(default_factory=dict)
    # {lineup hand: {reliever hand: share}} the solve priced the bullpen at
    mix: dict = field(default_factory=lambda: {h: LEAGUE_MIX for h in HANDS})
    # slides: [(regular, from position, to position, share of its rest days)]
    slides: list = field(default_factory=list)
    # {position: [(bench Hitter, share of a season's games)]} he plays there
    # while its regular slides over
    fills: dict = field(default_factory=dict)

    def start_war(self, hitter, position, hand) -> float:
        return start_war(hitter, position, hand, self.mix)

    @property
    def pinch_war(self) -> float:
        return sum(w for rows in self.pinch.values() for _, _, w in rows)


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
    first = _solve(pool, size, {h: LEAGUE_MIX for h in HANDS}, slides=False)
    return _solve(pool, size, {h: relievers(first.lineups[h]) for h in HANDS})


def _solve(pool, size, mix, slides=True) -> Lineups:
    """The program, relievers by hand `mix[h]` against lineup h. The first
    pass, which only sets the mix, skips the slides: they make the search
    two to three times slower."""
    m = Program()
    for x in pool:
        m.binary(("x", x.id))
        for p in x.fielding:
            for h in HANDS:
                m.binary(("s", x.id, p, h), HAND_WEIGHT[h] * (1 - rest(p)) * start_war(x, p, h, mix))
            if rest(p) and p in x.covers:
                m.var(("b", x.id, p), rest(p) * blended(x, p))
    if slides:
        _slides(m, pool)
    for p in POSITIONS:
        for h in HANDS:
            m.var(("hole", p, h), -HOLE_WAR * HAND_WEIGHT[h] * (1 - rest(p)))
            m.row({("hole", p, h): 1, **{("s", x.id, p, h): 1 for x in pool if p in x.fielding}}, 1, 1)
        if rest(p):
            m.var(("hole", p), -HOLE_WAR * rest(p))
            m.row({("hole", p): 1, **{("b", x.id, p): 1 for x in pool if ("b", x.id, p) in m},
                   **{k: 1 for k in m.index if k[0] == "v" and k[3] == p}}, 1, 1)
    m.row({("x", x.id): 1 for x in pool}, min(size, len(pool)), min(size, len(pool)))
    for x in pool:
        for h in HANDS:
            m.row({("x", x.id): -1, **{("s", x.id, p, h): 1 for p in x.fielding}}, hi=0)
        regular = {("s", x.id, p, "vR"): 1 for p in x.fielding}
        backs = {("b", x.id, p): rest(p) for p in POSITIONS if ("b", x.id, p) in m}
        backs.update({("f", x.id, q): 1 for q in POSITIONS if ("f", x.id, q) in m})
        for k in backs:
            m.row({k: 1, ("x", x.id): -1, **regular}, hi=0)
        if backs:
            m.row({**backs, ("x", x.id): -BACKUP_CAP, **{k: BACKUP_CAP for k in regular}}, hi=0)
    _pinch(m, pool, mix)
    got, _ = m.solve()
    return _read(pool, got, mix)


def _slides(m, pool):
    """The slides (module docstring): on p's rest days the vs-RHP regular at
    q moves to p (v), and a bench player takes q (f)."""
    for q in POSITIONS:
        fillers = [x for x in pool if q in x.fielding and (q == "DH" or q in x.covers)]
        moves = [(x, p) for p in POSITIONS if rest(p) and p != q
                 for x in pool if q in x.fielding and p in x.covers and p in x.fielding]
        if not fillers or not moves:
            continue
        for x, p in moves:
            m.var(("v", x.id, q, p), rest(p) * (blended(x, p) - blended(x, q)))
            m.row({("v", x.id, q, p): 1, ("s", x.id, q, "vR"): -1}, hi=0)
        for x in fillers:
            m.var(("f", x.id, q), blended(x, q))
        m.row({**{("v", x.id, q, p): rest(p) for x, p in moves},
               **{("f", x.id, q): -1 for x in fillers}}, 0, 0)


def _pinch(m, pool, mix):
    """The pinch-hitting flows (module docstring)."""
    for h in HANDS:
        scale = pinch_value(h)
        for r in HANDS:
            for p in POSITIONS:
                hit = [x for x in pool if pinch_hitter(x) and p in pinch_spots(x)]
                starters = [x for x in pool if p in x.fielding]
                if not hit:
                    continue
                for x in hit:
                    m.var(("ph", x.id, p, h, r), late(x, p, h, r) - scale * PINCH_MARGIN)
                for x in starters:
                    m.var(("out", x.id, p, h, r), -late(x, p, h, r))
                    m.row({("out", x.id, p, h, r): 1, ("s", x.id, p, h): -mix[h][r]}, hi=0)
                m.row({**{("ph", x.id, p, h, r): 1 for x in hit},
                       **{("out", x.id, p, h, r): -1 for x in starters}}, 0, 0)
        for x in pool:
            keys = [("ph", x.id, p, h, r) for p in POSITIONS for r in HANDS if ("ph", x.id, p, h, r) in m]
            if keys:   # once a game, and only when he isn't in the lineup
                m.row({**{k: 1 for k in keys}, ("x", x.id): -1,
                       **{("s", x.id, p, h): 1 for p in x.fielding}}, hi=0)
        m.row({k: 1 for k in m.index if k[0] == "ph" and k[3] == h}, hi=MAX_PINCH)


def _read(pool, got, mix) -> Lineups:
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
            war += HAND_WEIGHT[h] * (1 - rest(p)) * start_war(starter, p, h, mix)
        lineups[h] = order(lineup, h)
    backups, slides, fills = {}, [], {}
    for p in POSITIONS:
        if not rest(p):
            continue
        shares = [(x, got[("b", x.id, p)]) for x in roster if got.get(("b", x.id, p), 0.0) > 1e-6]
        war += sum(share * rest(p) * blended(x, p) for x, share in shares)
        for x in roster:
            for q in POSITIONS:
                share = got.get(("v", x.id, q, p), 0.0)
                if share > 1e-6:
                    slides.append((x, q, p, share))
                    shares.append((x, share))
                    war += share * rest(p) * (blended(x, p) - blended(x, q))
        backups[p] = sorted(shares, key=lambda t: -t[1])
        if got.get(("hole", p), 0.0) > 1e-6:
            holes.append(("backup", p))
    for q in POSITIONS:
        rows = [(x, got[("f", x.id, q)]) for x in roster if got.get(("f", x.id, q), 0.0) > 1e-6]
        if rows:
            fills[q] = sorted(rows, key=lambda t: -t[1])
            war += sum(games * blended(x, q) for x, games in rows)
    pinch = {}
    for h in HANDS:
        for p, starter in lineups[h]:
            for r in HANDS:
                for x in roster:
                    share = got.get(("ph", x.id, p, h, r), 0.0)
                    if share > 1e-6:
                        w = share * (late(x, p, h, r) - pinch_value(h) * PINCH_MARGIN - late(starter, p, h, r))
                        pinch.setdefault(p, []).append((x, HAND_WEIGHT[h] * share, w))
    for p, rows in pinch.items():
        merged = {}
        for x, games, w in rows:
            e = merged.setdefault(x.id, [x, 0.0, 0.0])
            e[1] += games
            e[2] += w
        pinch[p] = sorted((tuple(e) for e in merged.values()), key=lambda t: -t[2])
    war += sum(w for rows in pinch.values() for _, _, w in rows)
    return Lineups(roster, lineups, backups, holes, war, pinch, mix, slides, fills)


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
