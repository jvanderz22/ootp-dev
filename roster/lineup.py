"""The batting order (plans/batting-order-plan.md): a Markov model of a game
for a lineup's per-PA events, and a search for the order that scores most.

Each hitter carries his per-PA events against each pitcher hand (walk,
single, double, triple, home run, strikeout, other out; from the hitter
talent model), his Speed and his baserunning (RUN). The model plays a
half-inning through the 24 base-out states, a batter at a time, and a game is
nine innings in which each inning starts with whoever follows the last out.
The starter's hand holds for his innings; after that the opponent's bullpen
plays matchups (`Game`), so bunching hitters who can't hit the same hand
costs runs late.
So a slot's value comes from the game itself rather than a rule of thumb: the
top of the order bats most often, the leadoff man most often with the bases
empty, the hitters behind the best on-base men with runners on.

Baserunning is simplified the standard way: a runner takes the extra base on
a hit, scores from third on an out, or is doubled off at the rates below,
scaled by speed from a 20 to an 80. The runner's speed is read as that of the
hitter batting just ahead, the man most often on base for him. Steals,
errors and wild pitches aren't modeled; they barely move an order.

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


def scale(rating, slow_fast) -> float:
    x = (min(max(float(rating or 50), 20.0), 80.0) - 20.0) / 60.0
    return slow_fast[0] + (slow_fast[1] - slow_fast[0]) * x


def _force(bases):
    """A walk: (bases after, runs)."""
    if not bases & 1:
        return bases | 1, 0
    if not bases & 2:
        return bases | 3, 0
    if not bases & 4:
        return 7, 0
    return 7, 1


def _outcomes(event, outs, bases, batter_speed, runner_speed):
    """[(chance, outs after, bases after, runs)] for one PA's `event`."""
    on1, on2, on3 = bases & 1, bases & 2, bases & 4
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
        p = scale(runner_speed, FIRST_TO_HOME)
        return [(p, outs, 2, runs + 1), (1 - p, outs, 6, runs)]
    if event == "single":
        runs = 1 if on3 else 0
        out = []
        # the runner on second: scores, or holds at third
        second = [(scale(runner_speed, SECOND_TO_HOME), True), (1 - scale(runner_speed, SECOND_TO_HOME), False)] \
            if on2 else [(1.0, None)]
        for p2, scored in second:
            r, b = runs + (1 if scored else 0), 1
            if scored is False:
                b |= 4
            if on1:
                if scored is False:   # third is taken: he stops at second
                    out.append((p2, outs, b | 2, r))
                else:
                    p13 = scale(runner_speed, FIRST_TO_THIRD)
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
    tag = scale(runner_speed, TAG_FROM_THIRD) if on3 else 0.0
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


def transitions(events: dict, batter_speed, runner_speed):
    """(T, R, A) for one batter: T[s, s'] the chance of each base-out state
    after his PA from state s (outs * 8 + bases, under three outs), R[s] his
    expected runs, A[s] the chance the inning ends."""
    T, R, A = np.zeros((24, 24)), np.zeros(24), np.zeros(24)
    for outs in range(3):
        for bases in range(8):
            s = outs * 8 + bases
            for event in EVENTS:
                p = float(events.get(event, 0.0))
                if p <= 0:
                    continue
                for q, o, b, r in _outcomes(event, outs, bases, batter_speed, runner_speed):
                    if o >= 3:
                        A[s] += p * q
                    else:
                        T[s, o * 8 + b] += p * q
                        R[s] += p * q * r
    return T, R, A


class Game:
    """Runs a game for any order of one lineup's hitters against a starter of
    hand `starter` ("vR" | "vL"). `hitters` are (events, speed, baserunning)
    tuples; `events` is {"vR" | "vL": per-PA events}, or one set for both.

    The starter goes STARTER_INNINGS. Each later inning the opponent's
    reliever is the hand that holds that inning's hitters to the fewest runs
    `matchup` of the time, and otherwise whoever's up, at the league's
    share of left-handed relievers. A reliever works the inning, about what
    the three-batter minimum asks. So a lineup that bunches hitters who
    can't hit the same hand gives a matchup reliever an inning to attack;
    `matchup=0` turns it off.
    """

    def __init__(self, hitters, starter="vR", matchup=None):
        self.hitters = hitters
        self.starter = starter
        self.matchup = MATCHUP if matchup is None else matchup
        self._t = {}

    def _events(self, i, hand):
        events = self.hitters[i][0]
        return events.get(hand, events) if "vR" in events or "vL" in events else events

    def _step(self, i, before, hand):
        """Hitter i's transitions against `hand`, hitter `before` batting
        ahead of him."""
        key = (i, before, hand)
        if key not in self._t:
            self._t[key] = transitions(self._events(i, hand), self.hitters[i][1], self.hitters[before][2])
        return self._t[key]

    def innings(self, order, hand) -> tuple:
        """(runs[L], ends[L, L']) for an inning against `hand` led off by
        slot L: its expected runs, and the chance slot L' leads off the
        next."""
        n = len(order)
        # an absorbing chain over (slot up, base-out state): slot k's batter
        # moves the state (T[k]) and hands the bat to slot k + 1, until three
        # outs. It cycles through the slots, so from leadoff slot L its runs
        # and where it ends solve on one lap: x = b[L] + T[L] b[L+1] + ...
        # + (T[L] ... T[L+n-1]) x. b carries the runs (column 0) and the
        # chance the inning ends with slot j up next (column 1 + j).
        Ts, B = np.zeros((n, 24, 24)), np.zeros((n, 24, 1 + n))
        for k in range(n):
            T, r, a = self._step(order[k], order[k - 1], hand)
            Ts[k], B[k, :, 0], B[k, :, 1 + (k + 1) % n] = T, r, a
        lap, acc = np.broadcast_to(np.eye(24), (n, 24, 24)), np.zeros((n, 24, 1 + n))
        for j in range(n):
            k = (np.arange(n) + j) % n          # the slot up j batters after each leadoff
            acc = acc + lap @ B[k]
            lap = lap @ Ts[k]
        got = np.linalg.solve(np.eye(24) - lap, acc)[:, 0]   # bases empty, none out
        runs, ends = got[:, 0], got[:, 1:]
        return runs, ends

    def runs(self, order) -> float:
        """Expected runs a game for `order` (indexes into the hitters)."""
        n = len(order)
        tables = {h: self.innings(order, h) for h in HANDS}
        # the bullpen's innings: by leadoff, the matchup hand or the usual mix
        worst = np.where(tables["vL"][0] < tables["vR"][0], 0, 1)   # 0: a lefty holds them better
        w_left = self.matchup * (worst == 0) + (1 - self.matchup) * LEFTY_RELIEVERS
        pen_runs = w_left * tables["vL"][0] + (1 - w_left) * tables["vR"][0]
        pen_ends = w_left[:, None] * tables["vL"][1] + (1 - w_left)[:, None] * tables["vR"][1]
        start_runs, start_ends = tables[self.starter]
        lead, total = np.zeros(n), 0.0
        lead[0] = 1.0
        for inning in range(INNINGS):
            f = min(max(STARTER_INNINGS - inning, 0.0), 1.0)   # the starter's share of it
            total += lead @ (f * start_runs + (1 - f) * pen_runs)
            lead = lead @ (f * start_ends + (1 - f) * pen_ends)
        return float(total)


def search(game, starts) -> tuple:
    """(order, runs a game): the best order found from each of `starts` by
    swapping two hitters or moving one to another slot while anything
    scores more."""
    best, best_runs = None, -np.inf
    for start in starts:
        order, runs = list(start), game.runs(start)
        while len(order) > 1:
            tries = []
            for i in range(len(order)):
                for j in range(len(order)):
                    if i == j:
                        continue
                    swapped = order[:]
                    swapped[i], swapped[j] = swapped[j], swapped[i]
                    moved = order[:]
                    moved.insert(j, moved.pop(i))
                    tries += [swapped, moved]
            scored = max(((game.runs(t), t) for t in {tuple(t) for t in tries}), key=lambda x: x[0])
            if scored[0] <= runs + 1e-9:
                break
            runs, order = scored[0], list(scored[1])
        if runs > best_runs:
            best, best_runs = order, runs
    return best, best_runs


@lru_cache(maxsize=1)
def average_events() -> dict:
    """A 50 across the board: the stand-in for a hitter without his reads."""
    from ranking import hitter_talent

    model = hitter_talent.load()
    return {k: float(v) for k, v in model.events({r: 50 for r in hitter_talent.RATINGS}).items()}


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
        order, runs = search(game, [usual, by_wrc])
    return {"order": [lineup[i] for i in order], "runs": runs,
            "usual": game.runs(usual), "by_wrc": game.runs(by_wrc),
            "exposure": Game(hitters, hand, matchup=0.0).runs(order) - runs}
