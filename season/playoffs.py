"""Playoff formats, a league setting (plans/season-sim-plan.md, decided
2026-12-05), and the bracket played over every sim at once.

Seeding, read off the game log's playoff games (yfmlb 2041-42, WBF 2120-21):
the division winners are seeds 1-4 by record, then the wild cards by record.
yfmlb's top two sit out round 1 (3v6, 4v5) and the bracket reseeds after it.
WBF plays 1v8, 4v5, 2v7, 3v6 and a fixed bracket after that.
"""
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class Format:
    per_league: int             # clubs in from each league
    byes: int                   # top seeds that skip round 1
    series: tuple               # games in each round, the final last
    reseed: bool                # after round 1, the top seed plays the lowest left


FORMATS = {
    "yfmlb": Format(per_league=6, byes=2, series=(3, 5, 7, 7), reseed=True),
    "wbf": Format(per_league=8, byes=0, series=(7, 7, 7, 7), reseed=False),
}
DEFAULT = Format(per_league=6, byes=2, series=(3, 5, 7, 7), reseed=True)

# which games the better seed hosts, by series length
HOME = {
    1: (1,),
    3: (1, 1, 1),
    5: (1, 1, 0, 0, 1),
    7: (1, 1, 0, 0, 0, 1, 1),
}


def format_for(league_id, stored=None) -> Format:
    """The league's setting (`stored`, a dict as `to_dict` gives) when it has
    one, else its built-in format, else the default."""
    if stored:
        return from_dict(stored)
    return FORMATS.get(league_id, DEFAULT)


def to_dict(fmt: Format) -> dict:
    return {"per_league": fmt.per_league, "byes": fmt.byes, "series": list(fmt.series), "reseed": fmt.reseed}


def rounds(per_league, byes) -> int:
    """Rounds within a league (to the pennant), or 0 when the bracket doesn't
    come out even: after round 1 the clubs left must be a power of two."""
    if per_league < 2 or not 0 <= byes < per_league or (per_league - byes) % 2:
        return 0
    left = byes + (per_league - byes) // 2
    if left & (left - 1):
        return 0
    return 1 + left.bit_length() - 1


def from_dict(value) -> Format:
    """A Format from a setting, checked: raises ValueError with what's wrong."""
    try:
        per_league = int(value["per_league"])
        byes = int(value.get("byes") or 0)
        series = tuple(int(x) for x in value["series"])
        reseed = bool(value.get("reseed", True))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("A playoff format needs clubs per league, byes and series lengths.") from exc
    n = rounds(per_league, byes)
    if not n:
        raise ValueError(f"{per_league} clubs with {byes} byes doesn't make a bracket.")
    if len(series) != n + 1:
        raise ValueError(f"{per_league} clubs with {byes} byes plays {n + 1} rounds (the final too), "
                         f"not {len(series)}.")
    if any(x < 1 or x % 2 == 0 or x > 9 for x in series):
        raise ValueError("Series lengths are odd, 1 to 9.")
    if byes and not reseed:
        raise ValueError("A bracket with byes reseeds after round 1.")
    return Format(per_league, byes, series, reseed)


def bracket(n) -> list:
    """Seed order of a fixed bracket of n (a power of two), adjacent pairs
    meeting: 8 -> [1, 8, 4, 5, 2, 7, 3, 6]."""
    order = [1]
    while len(order) < n:
        size = len(order) * 2
        order = [x for s in order for x in (s, size + 1 - s)]
    return order


def series(p_home, hi, lo, length, rng, logit_shift=None) -> np.ndarray:
    """Winners of one series in each sim: `hi` / `lo` (arrays of club
    indexes) with `hi` holding home field. `p_home[i, j]` is i's chance of
    beating j at home; `logit_shift[s, club]` each sim's talent draw."""
    need = length // 2 + 1
    pattern = HOME.get(length) or tuple(1 if k % 2 == 0 else 0 for k in range(length))
    wins_hi = np.zeros(len(hi), dtype=int)
    wins_lo = np.zeros(len(hi), dtype=int)
    sims = np.arange(len(hi))
    for g in range(length):
        live = (wins_hi < need) & (wins_lo < need)
        if not live.any():
            break
        p = p_home[hi, lo] if pattern[g] else 1 - p_home[lo, hi]
        if logit_shift is not None:
            z = np.log(p / (1 - p)) + logit_shift[sims, hi] - logit_shift[sims, lo]
            p = 1 / (1 + np.exp(-z))
        won = rng.random(len(hi)) < p
        wins_hi += live & won
        wins_lo += live & ~won
    return np.where(wins_hi >= need, hi, lo)


def league_bracket(seeded, fmt, p_home, rng, shift=None) -> tuple:
    """`seeded[s]` one league's clubs in seed order in each sim (a (sims,
    per_league) array of club indexes). Seeds are carried through the rounds
    so the better seed always holds home field. Returns (the pennant winner
    in each sim, {round: (sims, clubs left) array} for rounds after the
    first)."""
    sims, n = seeded.shape
    idx = np.arange(sims)

    def club(seeds):
        return seeded[idx, seeds]

    def play(a, b, length):
        hi, lo = np.minimum(a, b), np.maximum(a, b)
        won = series(p_home, club(hi), club(lo), length, rng, shift)
        return np.where(won == club(hi), hi, lo)

    reached = {}
    if fmt.reseed:
        first = list(range(fmt.byes, n))
        winners = [play(np.full(sims, first[i]), np.full(sims, first[-1 - i]), fmt.series[0])
                   for i in range(len(first) // 2)]
        alive = np.column_stack([np.full(sims, s) for s in range(fmt.byes)] + winners)
        rnd = 1
        while alive.shape[1] > 1:
            reached[rnd] = seeded[idx[:, None], alive]
            alive = np.sort(alive, axis=1)
            k = alive.shape[1]
            alive = np.column_stack([play(alive[:, i], alive[:, k - 1 - i], fmt.series[rnd]) for i in range(k // 2)])
            rnd += 1
        champ = alive[:, 0]
    else:
        alive = [np.full(sims, s - 1) for s in bracket(n)]
        rnd = 0
        while len(alive) > 1:
            if rnd:
                reached[rnd] = seeded[idx[:, None], np.column_stack(alive)]
            alive = [play(alive[i], alive[i + 1], fmt.series[rnd]) for i in range(0, len(alive), 2)]
            rnd += 1
        champ = alive[0]
    return club(champ), reached
