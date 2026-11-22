"""A Monte Carlo game simulator for a batting order (plans/batting-order-plan.md),
to check the Markov model in roster/lineup.py and go where it can't.

What it does that the Markov model approximates:
- Runners are tracked by name, so the extra base and tagging up use the
  actual runner's baserunning, not the man batting ahead's.
- The opponent manages his bullpen batter by batter. When the starter's
  innings are up he brings in the hand that's worse for the next three
  hitters `matchup` of the time (else whoever's up, at the league's share of
  lefties). After a reliever's three batters he switches if the next three
  are worse against the other hand. That's the three-batter minimum.
- We answer with the bench (`bench`): against a reliever, an unused bench
  bat pinch hits when he's at least PH_MARGIN runs a PA better against that
  hand than the hitter due up and can play his position (`eligible`), and
  stays in the game. The fielding change itself isn't scored.

Same events, rates and league constants as the Markov model, so the two
should agree on runs a game. Use common random numbers (the same `seed`)
to compare two orders: the difference is much tighter than either total.

    python -m roster --league yfmlb --org 53 --simulate 20000
"""
import random

from roster import lineup as L

# a pinch hitter's edge over the hitter due up, in runs a PA, before he's
# used (0.02 is about 16 points of wRC+)
PH_MARGIN = 0.02
# pinch hits a game at most: a manager keeps the rest of his bench for later
# and for the field (DH-era teams use well under one a game)
MAX_PH = 2

# run values per PA used by the managers to judge a matchup (the hitter
# talent model's linear weights, rounded)
_WEIGHTS = {"bb": 0.38, "single": 0.39, "double": 0.79, "triple": 1.2, "hr": 1.59, "k": -0.12, "out": -0.08}


def _value(events) -> float:
    return sum(events.get(e, 0.0) * w for e, w in _WEIGHTS.items())


class Sim:
    def __init__(self, hitters, starter="vR", matchup=None, bench=(), eligible=None):
        """`hitters` as for `lineup.Game`, in batting order; `bench` the
        same, for pinch hitting; `eligible[b]` the slots bench bat b can
        take (his positions, and the DH), every slot when it's None."""
        self.hitters = list(hitters) + list(bench)
        self.starter = starter
        self.matchup = L.MATCHUP if matchup is None else matchup
        self.n = len(hitters)
        self.bench = list(range(self.n, len(self.hitters)))
        self.eligible = {self.n + b: set(slots) for b, slots in enumerate(eligible)} if eligible is not None \
            else {b: set(range(self.n)) for b in self.bench}
        game = L.Game(self.hitters, starter)
        m = len(self.hitters)
        self.events = [{h: game._events(i, h) for h in L.HANDS} for i in range(m)]
        self.cum = [{h: self._cumulative(self.events[i][h]) for h in L.HANDS} for i in range(m)]
        self.value = [{h: _value(self.events[i][h]) for h in L.HANDS} for i in range(m)]
        self.pinch_hits = 0

    @staticmethod
    def _cumulative(events):
        total, out = 0.0, []
        for e in L.EVENTS:
            total += events.get(e, 0.0)
            out.append((total, e))
        return out

    def _event(self, i, hand, rng):
        u, cum = rng.random() * self.cum[i][hand][-1][0], self.cum[i][hand]
        for edge, e in cum:
            if u < edge:
                return e
        return cum[-1][1]

    def _reliever(self, slots, up, rng):
        """The hand the opponent brings in for the next three hitters."""
        if rng.random() < self.matchup:
            nxt = [slots[(up + k) % self.n] for k in range(3)]
            return min(L.HANDS, key=lambda h: sum(self.value[i][h] for i in nxt))
        return "vL" if rng.random() < L.LEFTY_RELIEVERS else "vR"

    def _run(self, i, rng, table):
        return rng.random() < L.scale(self.hitters[i][2], table)

    def _pa(self, i, bases, outs, hand, rng):
        """One PA by hitter i: (bases after, outs after, runs). `bases` is
        [first, second, third], each a hitter index or None."""
        e = self._event(i, hand, rng)
        b1, b2, b3 = bases
        if e == "bb":
            if b1 is None:
                return [i, b2, b3], outs, 0
            if b2 is None:
                return [i, b1, b3], outs, 0
            if b3 is None:
                return [i, b1, b2], outs, 0
            return [i, b1, b2], outs, 1
        if e == "hr":
            return [None, None, None], outs, 1 + sum(b is not None for b in bases)
        if e == "triple":
            return [None, None, i], outs, sum(b is not None for b in bases)
        if e == "double":
            runs = (b2 is not None) + (b3 is not None)
            if b1 is not None and self._run(b1, rng, L.FIRST_TO_HOME):
                return [None, i, None], outs, runs + 1
            return [None, i, b1], outs, runs
        if e == "single":
            runs, third, second = (b3 is not None), None, None
            if b2 is not None:
                if self._run(b2, rng, L.SECOND_TO_HOME):
                    runs += 1
                else:
                    third = b2
            if b1 is not None:
                if third is None and self._run(b1, rng, L.FIRST_TO_THIRD):
                    third = b1
                else:
                    second = b1
            return [i, second, third], outs, runs
        # an out
        if outs == 2:
            return bases, 3, 0
        if e == "k":
            return bases, outs + 1, 0
        if b1 is not None and rng.random() < L.scale(self.hitters[i][1], L.DOUBLE_PLAY):
            return ([None, b2, b3], 2, 0) if outs == 0 else (bases, 3, 0)
        runs = 0
        if b3 is not None and self._run(b3, rng, L.TAG_FROM_THIRD):
            b3, runs = None, 1
        if (b1 is not None or b2 is not None) and rng.random() < L.MOVE_UP:
            if b2 is not None and b3 is None:
                b3, b2 = b2, None
            if b1 is not None and b2 is None:
                b2, b1 = b1, None
        return [b1, b2, b3], outs + 1, runs

    def game(self, rng) -> int:
        up, runs, reliever, faced = 0, 0, None, 0
        slots, bench = list(range(self.n)), list(self.bench)   # who bats in each slot, who's left
        # the starter's last inning: all of the 6th or none of it
        starter_innings = int(L.STARTER_INNINGS) + (rng.random() < L.STARTER_INNINGS % 1)
        for inning in range(L.INNINGS):
            bases, outs = [None, None, None], 0
            while outs < 3:
                if inning < starter_innings:
                    hand = self.starter
                else:
                    if reliever is None or (faced >= 3 and rng.random() < self.matchup
                                            and self._reliever(slots, up, rng) != reliever):
                        reliever, faced = self._reliever(slots, up, rng), 0
                    hand = reliever
                    used = len(self.bench) - len(bench)
                    able = [b for b in bench if up in self.eligible[b]] if used < MAX_PH else []
                    if able:   # a pinch hitter for a bad matchup
                        due = slots[up]
                        ph = max(able, key=lambda b: self.value[b][hand])
                        if self.value[ph][hand] - self.value[due][hand] >= PH_MARGIN:
                            slots[up] = ph
                            bench.remove(ph)
                            self.pinch_hits += 1
                bases, outs, r = self._pa(slots[up], bases, outs, hand, rng)
                runs += r
                faced += 1
                up = (up + 1) % self.n
            if inning >= starter_innings:
                faced = max(faced, 3)   # a new inning: he's done his three
        return runs

    def runs(self, games=20000, seed=7) -> tuple:
        """(runs a game, its standard error)."""
        rng = random.Random(seed)
        scores = [self.game(rng) for _ in range(games)]
        mean = sum(scores) / games
        var = sum((s - mean) ** 2 for s in scores) / (games - 1)
        return mean, (var / games) ** 0.5


def bench_value(hitters, bench, starter="vR", games=20000, seed=7, eligible=None) -> tuple:
    """(runs a game the bench adds by pinch hitting, its standard error,
    pinch hits a game) for `hitters` in order, on common random numbers."""
    with_bench, without = Sim(hitters, starter, bench=bench, eligible=eligible), Sim(hitters, starter)
    ra, rb = random.Random(seed), random.Random(seed)
    diffs = [with_bench.game(ra) - without.game(rb) for _ in range(games)]
    mean = sum(diffs) / games
    var = sum((d - mean) ** 2 for d in diffs) / (games - 1)
    return mean, (var / games) ** 0.5, with_bench.pinch_hits / games


def compare(hitters, a, b, starter="vR", games=20000, seed=7) -> tuple:
    """(a's runs a game - b's, its standard error) for two orders of the same
    `hitters`, on common random numbers."""
    sa = Sim([hitters[i] for i in a], starter)
    sb = Sim([hitters[i] for i in b], starter)
    ra, rb = random.Random(seed), random.Random(seed)
    diffs = [sa.game(ra) - sb.game(rb) for _ in range(games)]
    mean = sum(diffs) / games
    var = sum((d - mean) ** 2 for d in diffs) / (games - 1)
    return mean, (var / games) ** 0.5


def pinch_bench(order, bench):
    """(bench, eligible) for `bench_value` from a lineup ([(position,
    Hitter)], in order) and its bench: who can hit for whom. The backup
    catcher (a bench player who only catches) stays put."""
    keep = [x for x in bench if set(x.fielding) - {"C", "DH"}]
    eligible = [[k for k, (pos, _) in enumerate(order) if pos == "DH" or pos in x.fielding] for x in keep]
    return keep, eligible
