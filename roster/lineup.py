"""The batting order (plans/batting-order-plan.md): a Markov model of a game
for a lineup's per-PA events, and a search for the order that scores most.

Each hitter carries his per-PA events against each pitcher hand (walk,
single, double, triple, home run, strikeout, other out; from the hitter
talent model), his Speed and his baserunning (RUN). The model plays a
half-inning through the 24 base-out states, a batter at a time, and a game is
nine innings in which each inning starts with whoever follows the last out.
The starter's hand holds for his innings; after that the opponent's bullpen
plays matchups three batters at a time (`Game`), so bunching hitters who
can't hit the same hand costs runs late.
So a slot's value comes from the game itself rather than a rule of thumb: the
top of the order bats most often, the leadoff man most often with the bases
empty, the hitters behind the best on-base men with runners on.

Baserunning is simplified the standard way: a runner takes the extra base on
a hit, scores from third on an out, or is doubled off at the rates below,
scaled by speed from a 20 to an 80. The chain doesn't know who's on base, so
each base's runner is a blend of the hitters batting ahead, weighted by how
often each is the one there (RUNNER_AHEAD, from the simulator): first is
mostly the man just ahead, third mostly two or three ahead. The rates are
linear in the rating, so a blend of ratings is the same as a mix over who's
on. Steals, errors and wild pitches aren't modeled; they barely move an
order.

The search starts from the usual order (`hitters.order`) and from the
lineup by wRC+, and swaps and moves hitters while anything scores more. The
lineup research puts the best order at 5-15 runs a season over a typical
one, so the gains here are a few runs, not wins.
"""
from functools import lru_cache

import numpy as np
from threadpoolctl import threadpool_limits

EVENTS = ("bb", "single", "double", "triple", "hr", "k", "out")
INNINGS = 9
GAMES = 162

HANDS = ("vR", "vL")
# the starter's innings: the value model's workload fit for a 60-Stamina
# starter (ranking/value.py ip_per_start, 4.33 + 0.0214 x 60)
STARTER_INNINGS = 5.6
# the league's relievers who are left-handed (yfmlb's active MLB pens,
# 2042-11: 83 of 292)
LEFTY_RELIEVERS = 0.284
# how often the opponent gets the reliever hand he wants for an inning
MATCHUP = 0.7

# (slow, fast): a 20 and an 80 runner
FIRST_TO_THIRD = (0.15, 0.45)       # on a single
SECOND_TO_HOME = (0.50, 0.85)       # on a single
FIRST_TO_HOME = (0.20, 0.60)        # on a double
DOUBLE_PLAY = (0.32, 0.10)          # an in-play out, runner on first, under two outs (the batter's speed)
TAG_FROM_THIRD = (0.40, 0.60)       # scores on an in-play out, under two outs
MOVE_UP = 0.30                      # another runner moves up on such an out

# who's on each base when a hitter bats, by how many slots ahead of him he
# bats: 1, 2, 3, ... (roster/simulate.py's runners by name, eight yfmlb
# clubs' lineups, 2026-11-30)
RUNNER_AHEAD = (
    (0.72, 0.23, 0.05),                 # first
    (0.24, 0.44, 0.26, 0.06),           # second
    (0.06, 0.31, 0.37, 0.21, 0.05),     # third
)
# a PA's transitions in the runners' ratings, x (0-1 from a 20 to an 80) on
# first, second and third: T0 + x1 T1 + x2 T2 + x3 T3 + x1 x2 T12. They're
# linear in each runner (so a blend of ratings is a mix over who's on), only
# first and second meet (on a single), and each term touches only the states
# with those bases taken (ROWS). The inning's end doesn't depend on them.
TERMS = ((1,), (2,), (3,), (1, 2))
ROWS = {bases: [s for s in range(24) if all(s & (1 << (b - 1)) for b in bases)] for bases in TERMS}

# the search widens around this many of the best orders it finds: a step
# from a runner-up sometimes beats the best (13 of 64 yfmlb lineups,
# 2026-11-30, by up to 1.9 runs a season), and the Roster page's top five
# then lead with the lineup's own order
WIDEN = 5

# run values a PA by event, for the opposing manager's read of a matchup (the
# hitter talent model's linear weights, rounded)
LINEAR_WEIGHTS = {"bb": 0.38, "single": 0.39, "double": 0.79, "triple": 1.2, "hr": 1.59, "k": -0.12, "out": -0.08}


def _x(rating) -> float:
    """A rating as a 0-1 share of the way from a 20 to an 80."""
    return (min(max(float(rating or 50), 20.0), 80.0) - 20.0) / 60.0


def scale(rating, slow_fast) -> float:
    return slow_fast[0] + (slow_fast[1] - slow_fast[0]) * _x(rating)


def _force(bases):
    """A walk: (bases after, runs)."""
    if not bases & 1:
        return bases | 1, 0
    if not bases & 2:
        return bases | 3, 0
    if not bases & 4:
        return 7, 0
    return 7, 1


def _outcomes(event, outs, bases, batter_speed, runners):
    """[(chance, outs after, bases after, runs)] for one PA's `event`;
    `runners` the ratings of the runners on first, second and third."""
    on1, on2, on3 = bases & 1, bases & 2, bases & 4
    first, second, third = runners
    if event == "bb":
        b, r = _force(bases)
        return [(1.0, outs, b, r)]
    if event == "hr":
        return [(1.0, outs, 0, 1 + bin(bases).count("1"))]
    if event == "triple":
        return [(1.0, outs, 4, bin(bases).count("1"))]
    if event == "double":
        runs = (1 if on2 else 0) + (1 if on3 else 0)
        if not on1:
            return [(1.0, outs, 2, runs)]
        p = scale(first, FIRST_TO_HOME)
        return [(p, outs, 2, runs + 1), (1 - p, outs, 6, runs)]
    if event == "single":
        runs = 1 if on3 else 0
        out = []
        # the runner on second: scores, or holds at third
        home = scale(second, SECOND_TO_HOME)
        for p2, scored in ([(home, True), (1 - home, False)] if on2 else [(1.0, None)]):
            r, b = runs + (1 if scored else 0), 1
            if scored is False:
                b |= 4
            if on1:
                if scored is False:   # third is taken: he stops at second
                    out.append((p2, outs, b | 2, r))
                else:
                    p13 = scale(first, FIRST_TO_THIRD)
                    out.append((p2 * p13, outs, b | 4, r))
                    out.append((p2 * (1 - p13), outs, b | 2, r))
            else:
                out.append((p2, outs, b, r))
        return out
    # an out: a strikeout, or a ball in play
    if outs == 2:
        return [(1.0, 3, 0, 0)]
    if event == "k":
        return [(1.0, outs + 1, bases, 0)]
    out = []
    dp = scale(batter_speed, DOUBLE_PLAY) if on1 else 0.0
    if dp:
        out.append((dp, outs + 2, bases & ~1, 0) if outs == 0 else (dp, 3, 0, 0))
    # no double play: the runner on third may score, the others may move up
    rest = 1 - dp
    tag = scale(third, TAG_FROM_THIRD) if on3 else 0.0
    for p3, scored in ([(tag, True), (1 - tag, False)] if on3 else [(1.0, False)]):
        b = bases & ~4 if scored else bases
        moves = [(MOVE_UP, True), (1 - MOVE_UP, False)] if (b & 3) else [(1.0, False)]
        for pm, up in moves:
            nb = b
            if up:   # second to third if it's free, then first to second
                if nb & 2 and not nb & 4:
                    nb = (nb & ~2) | 4
                if nb & 1 and not nb & 2:
                    nb = (nb & ~1) | 2
            out.append((rest * p3 * pm, outs + 1, nb, 1 if scored else 0))
    return out


@lru_cache(maxsize=4096)
def _by_event(batter_speed, runners) -> tuple:
    """(T, R, A) per event, [event, ...]: transitions' terms for a PA that
    is that event for sure. They depend only on the batter's speed and the
    runners' ratings, so they're shared by both hands and every Game."""
    T, R, A = np.zeros((len(EVENTS), 24, 24)), np.zeros((len(EVENTS), 24)), np.zeros((len(EVENTS), 24))
    for e, event in enumerate(EVENTS):
        for outs in range(3):
            for bases in range(8):
                s = outs * 8 + bases
                for q, o, b, r in _outcomes(event, outs, bases, batter_speed, runners):
                    if o >= 3:
                        A[e, s] += q
                    else:
                        T[e, s, o * 8 + b] += q
                        R[e, s] += q * r
    return T, R, A


def transitions(events: dict, batter_speed, runners=(50, 50, 50)):
    """(T, R, A) for one batter: T[s, s'] the chance of each base-out state
    after his PA from state s (outs * 8 + bases, under three outs), R[s] his
    expected runs, A[s] the chance the inning ends. `runners` are the
    ratings of the runners on first, second and third."""
    p = np.array([max(float(events.get(event, 0.0)), 0.0) for event in EVENTS])
    T, R, A = _by_event(batter_speed, tuple(runners))
    return np.tensordot(p, T, 1), p @ R, p @ A


class Game:
    """Runs a game for any order of one lineup's hitters against a starter of
    hand `starter` ("vR" | "vL"). `hitters` are (events, speed, baserunning)
    tuples; `events` is {"vR" | "vL": per-PA events}, or one set for both.

    The starter goes STARTER_INNINGS. After that the opponent's relievers
    face three batters at a time, the three-batter minimum: for each three in
    a row, the hand they hit worse `matchup` of the time, otherwise whoever's
    up, at the league's share of left-handed relievers (the simulator's
    manager, and roster/hitters.py's). The chain doesn't know where a
    reliever came in, so a hitter's chance of facing a lefty is the average
    over the three threes he's part of. So a lineup that bunches hitters who
    can't hit the same hand gives a matchup reliever three of them in a row;
    `matchup=0` turns it off.
    """

    def __init__(self, hitters, starter="vR", matchup=None):
        self.hitters = hitters
        self.starter = starter
        self.matchup = MATCHUP if matchup is None else matchup
        self._x = np.array([_x(h[2]) for h in hitters])
        # how much better each hitter does against a lefty than a righty, in
        # runs a PA: the manager's read
        self._edge = np.array([value(self._events(i, "vL")) - value(self._events(i, "vR"))
                               for i in range(len(hitters))])
        self._hands, self._stacked = {}, {}
        self._scores = {}

    def _events(self, i, hand):
        events = self.hitters[i][0]
        return events.get(hand, events) if "vR" in events or "vL" in events else events

    def _hand(self, hand) -> tuple:
        """Each hitter's transitions against `hand` as TERMS, stacked [i]:
        (T0, T1, T2, T3, T12, R0, R1, R2, R3, R12, A), from the runners'
        20/80 corners."""
        if hand not in self._hands:
            corners = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 1, 0)]
            per = [[transitions(self._events(i, hand), self.hitters[i][1],
                                tuple(80 if fast else 20 for fast in c)) for c in corners]
                   for i in range(len(self.hitters))]
            out = []
            for k in (0, 1):   # T, then R
                at = [np.array([p[c][k] for p in per]) for c in range(len(corners))]
                t0 = at[0]
                terms = [at[1] - t0, at[2] - t0, at[3] - t0, at[4] - at[1] - at[2] + t0]
                out += [t0] + [term[:, ROWS[bases]] for term, bases in zip(terms, TERMS)]
            self._hands[hand] = (*out, np.array([p[0][2] for p in per]))
        return self._hands[hand]

    def _stack(self, lefties) -> tuple:
        """`_hand`'s terms for a hitter facing a lefty each of the `lefties`
        shares of the time, stacked [i, level], for indexing by whole orders."""
        if lefties not in self._stacked:
            vl, vr = self._hand("vL"), self._hand("vR")
            self._stacked[lefties] = tuple(np.stack([w * a + (1 - w) * b for w in lefties], axis=1)
                                           for a, b in zip(vl, vr))
        return self._stacked[lefties]

    def runners(self, orders) -> np.ndarray:
        """[m, n, 3]: the runner on first, second and third for each slot of
        each of `orders`, a blend of the hitters batting ahead (RUNNER_AHEAD),
        as a 0-1 share of the way from a 20 to an 80."""
        x = self._x[orders]
        out = np.zeros(orders.shape + (3,))
        for base, weights in enumerate(RUNNER_AHEAD):
            for ahead, w in enumerate(weights, 1):
                out[..., base] += w * np.roll(x, ahead, axis=1)
        return out

    def pen_levels(self) -> tuple:
        """The chance a slot faces a lefty reliever when 0, 1, 2 or 3 of the
        threes it's in draw a matchup lefty."""
        return tuple((1 - self.matchup) * LEFTY_RELIEVERS + self.matchup * c / 3 for c in range(4))

    def pen_lefties(self, orders) -> np.ndarray:
        """[m, n]: how many of the three threes in a row each slot of each of
        `orders` is in (from slot k - 2, k - 1 and k) hit lefties worse and
        so draw a matchup lefty: an index into `pen_levels`."""
        edge = self._edge[orders]
        three = edge + np.roll(edge, -1, axis=1) + np.roll(edge, -2, axis=1)
        left = (three < 0).astype(np.intp)
        return left + np.roll(left, 1, axis=1) + np.roll(left, 2, axis=1)

    def _slots(self, orders, lefties, level) -> tuple:
        """(T, R, A) for each slot of each of `orders`: its hitter's facing a
        lefty `lefties[level]` of the time, with his blended runners."""
        T0, T1, T2, T3, T12, R0, R1, R2, R3, R12, A = self._stack(lefties)
        x = self.runners(orders)
        Ts, Rs = T0[orders, level], R0[orders, level]
        for bases, w, T, R in zip(TERMS, (x[..., 0], x[..., 1], x[..., 2], x[..., 0] * x[..., 1]),
                                  (T1, T2, T3, T12), (R1, R2, R3, R12)):
            Ts[:, :, ROWS[bases]] += w[..., None, None] * T[orders, level]
            Rs[:, :, ROWS[bases]] += w[..., None] * R[orders, level]
        return Ts, Rs, A[orders, level]

    def innings(self, orders, lefties, level) -> tuple:
        """(runs[m, L], ends[m, L, L']) for an inning led off by slot L of
        each of the m `orders` (an [m, n] array of hitter indexes): its
        expected runs, and the chance slot L' leads off the next. Each slot
        faces a lefty `lefties[level]` of the time (`level` [m, n])."""
        m, n = orders.shape
        # an absorbing chain over (slot up, base-out state): slot k's batter
        # moves the state (T[k]) and hands the bat to slot k + 1, until three
        # outs. It cycles through the slots, so from leadoff slot L its runs
        # and where it ends solve on one lap: x = acc[L] + lap[L] x, with
        # lap[L] = T[L] ... T[L+n-1] and acc[L] = b[L] + T[L] b[L+1] + ...
        # b carries the runs (column 0) and the chance the inning ends with
        # slot j up next (column 1 + j). Each lap is a suffix of the order
        # times a prefix (lap[L] = S[L] P[L]), so all n come from one pass
        # each way rather than n products of n.
        Ts, Rk, Ak = self._slots(orders, lefties, level)
        B = np.zeros((m, n, 24, 1 + n))
        B[:, :, :, 0] = Rk
        for k in range(n):
            B[:, k, :, 1 + (k + 1) % n] = Ak[:, k]
        # S[k] = T[k] ... T[n-1], Rs[k] = b[k] + T[k] b[k+1] + ... + T[k] ... T[n-2] b[n-1]
        S, Rs = [None] * n, [None] * n
        S[n - 1], Rs[n - 1] = Ts[:, n - 1], B[:, n - 1]
        for k in range(n - 2, -1, -1):
            S[k] = Ts[:, k] @ S[k + 1]
            Rs[k] = B[:, k] + Ts[:, k] @ Rs[k + 1]
        # P = T[0] ... T[L-1], Q = b[0] + T[0] b[1] + ... + T[0] ... T[L-2] b[L-1]
        lap, acc = np.empty((m, n, 24, 24)), np.empty((m, n, 24, 1 + n))
        lap[:, 0], acc[:, 0] = S[0], Rs[0]
        P, Q = Ts[:, 0], B[:, 0]
        for L in range(1, n):
            lap[:, L] = S[L] @ P
            acc[:, L] = Rs[L] + S[L] @ Q
            if L < n - 1:
                Q = Q + P @ B[:, L]
                P = P @ Ts[:, L]
        # bases empty, none out: row 0 of (I - lap)^-1 acc
        e0 = np.zeros((24, 1))
        e0[0] = 1.0
        y = np.linalg.solve(np.swapaxes(np.eye(24) - lap, -1, -2), np.broadcast_to(e0, (m, n, 24, 1)))
        got = np.swapaxes(y, -1, -2) @ acc                       # [m, n, 1, 1 + n]
        return got[:, :, 0, 0], got[:, :, 0, 1:]

    def without_matchups(self) -> "Game":
        """The same game with the opponent's bullpen at the usual mix
        (matchup=0), sharing this one's transitions."""
        out = Game(self.hitters, self.starter, matchup=0.0)
        out._hands, out._stacked = self._hands, self._stacked
        return out

    def runs_many(self, orders) -> np.ndarray:
        """Expected runs a game for each of `orders` (indexes into the
        hitters), every order the same length."""
        orders = np.asarray(orders, dtype=np.intp).reshape(len(orders), -1)
        m, n = orders.shape
        start = (1.0 if self.starter == "vL" else 0.0,)
        start_runs, start_ends = self.innings(orders, start, np.zeros_like(orders))
        pen_runs, pen_ends = self.innings(orders, self.pen_levels(), self.pen_lefties(orders))
        lead, total = np.zeros((m, n)), np.zeros(m)
        lead[:, 0] = 1.0
        for inning in range(INNINGS):
            f = min(max(STARTER_INNINGS - inning, 0.0), 1.0)   # the starter's share of it
            total += np.einsum("ml,ml->m", lead, f * start_runs + (1 - f) * pen_runs)
            lead = np.einsum("ml,mlk->mk", lead, f * start_ends + (1 - f) * pen_ends)
        return total

    def runs(self, order) -> float:
        """Expected runs a game for `order` (indexes into the hitters)."""
        return float(self.score([tuple(order)])[0])

    # orders scored in one batch: bounds the stacked arrays (~25 MB at 9)
    BATCH = 256

    def score(self, orders) -> list:
        """runs_many for `orders` (tuples), each order scored once per
        Game: the search comes back to the same orders."""
        new = list(dict.fromkeys(o for o in orders if o not in self._scores))
        for at in range(0, len(new), self.BATCH):
            chunk = new[at:at + self.BATCH]
            self._scores.update(zip(chunk, self.runs_many(chunk).tolist()))
        return [self._scores[o] for o in orders]


def neighbors(order) -> list:
    """Every order one step from `order` (tuples): two hitters swapped, or
    one moved to another slot."""
    order, tries = list(order), set()
    for i in range(len(order)):
        for j in range(len(order)):
            if i == j:
                continue
            swapped = order[:]
            swapped[i], swapped[j] = swapped[j], swapped[i]
            moved = order[:]
            moved.insert(j, moved.pop(i))
            tries |= {tuple(swapped), tuple(moved)}
    return list(tries)


def search(game, starts) -> tuple:
    """(order, runs a game): the best order found from each of `starts` by
    swapping two hitters or moving one to another slot while anything
    scores more."""
    best, best_runs = None, -np.inf
    for start in starts:
        order, runs = list(start), game.runs(start)
        while len(order) > 1:
            tries = neighbors(order)
            scored = max(zip(game.score(tries), tries), key=lambda x: x[0])
            if scored[0] <= runs + 1e-9:
                break
            runs, order = scored[0], list(scored[1])
        if runs > best_runs:
            best, best_runs = order, runs
    return best, best_runs


def top_orders(game, starts, count) -> list:
    """[(order, runs a game)]: the `count` best orders, best first. `search`
    finds the best; then every order in the running top `count` has each
    order a step from it scored, until all of them have been."""
    search(game, starts)
    done = set()
    while True:
        ranked = sorted(game._scores.items(), key=lambda kv: -kv[1])[:count]
        todo = [order for order, _ in ranked if order not in done]
        if not todo:
            return ranked
        for order in todo:
            game.score(neighbors(order))
            done.add(order)


@lru_cache(maxsize=1)
def average_events() -> dict:
    """A 50 across the board: the stand-in for a hitter without his reads."""
    from ranking import hitter_talent

    model = hitter_talent.load()
    return {k: float(v) for k, v in model.events({r: 50 for r in hitter_talent.RATINGS}).items()}


def value(events) -> float:
    """Run value a PA (LINEAR_WEIGHTS)."""
    return sum(events.get(e, 0.0) * w for e, w in LINEAR_WEIGHTS.items())


def on_base(events) -> float:
    return 1.0 - events.get("k", 0.0) - events.get("out", 0.0)


def best(lineup, hand) -> dict:
    """The best order for `lineup` ([(position, Hitter)], in the usual order)
    against a `hand` starter, the opponent's bullpen playing matchups late:
    {"order": [(position, Hitter)], "runs": runs a game, "usual": the usual
    order's, "by_wrc": batting them best to worst by wRC+, "exposure": runs a
    game the matchup relievers take from this order}."""
    players = [x for _, x in lineup]
    if not players:
        return {"order": [], "runs": 0.0, "usual": 0.0, "by_wrc": 0.0, "exposure": 0.0}
    hitters = [({h: x.events.get(h) or average_events() for h in HANDS}, x.speed, x.running_rating)
               for x in players]
    game = Game(hitters, hand)
    usual = list(range(len(players)))
    by_wrc = sorted(usual, key=lambda i: -players[i].wrc[hand])
    # many tiny solves: the math library's threads only get in each other's way
    with threadpool_limits(1):
        order, runs = top_orders(game, [usual, by_wrc], WIDEN)[0]
    return {"order": [lineup[i] for i in order], "runs": runs,
            "usual": game.runs(usual), "by_wrc": game.runs(by_wrc),
            "exposure": game.without_matchups().runs(order) - runs}


def top(lineup, hand, count=5) -> tuple:
    """([{"order": [(position, Hitter)], "runs": runs a game}], runs a game in
    the order given): the `count` best orders for `lineup` ([(position,
    Hitter)], in the order on the page) against a `hand` starter, best
    first, then the order given when it isn't among them."""
    players = [x for _, x in lineup]
    if not players:
        return [], 0.0
    hitters = [({h: x.events.get(h) or average_events() for h in HANDS}, x.speed, x.running_rating)
               for x in players]
    game = Game(hitters, hand)
    given = list(range(len(players)))
    by_wrc = sorted(given, key=lambda i: -players[i].wrc[hand])
    with threadpool_limits(1):
        ranked = top_orders(game, [given, by_wrc], count)
    if tuple(given) not in {order for order, _ in ranked}:
        ranked.append((tuple(given), game.runs(given)))
    return [{"order": [lineup[i] for i in order], "runs": runs} for order, runs in ranked], game.runs(given)
