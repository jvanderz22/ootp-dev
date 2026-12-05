"""The season sim (plans/season-sim-plan.md): the rest of the season and the
playoffs, played many times over from each club's ratings-based strength.

- **Games played are banked;** the rest is the season's own schedule, from
  OOTP's schedule grid report (season/schedule.py), or last season's less
  what each pair has played when the grid isn't stored.
- **Each game's odds** come from the clubs' run profiles (season/teams.py),
  the starters in turn, the home park, and the fitted calibration
  (season/fit.py): expected runs each way, Pythagenpat, then the fitted
  home edge and slope.
- **Talent uncertainty:** each sim draws each club's strength once, from the
  spread its calibrated rating missed by out of sample, and holds it all
  season and through the playoffs.
- **Injuries** (season/injuries.py): each sim draws who gets hurt and for
  how long, by Prone, today's injured out to their return dates; each game
  plays with the clubs' next men up in. The calibrated spread had a
  season's injuries in it, so the spread injuries alone make comes out of
  it (in quadrature), and the league's long-run losses are centered out of
  the runs, which the fit already had in them.
- Ratings only (decided 2026-12-05): the record counts in the games banked,
  never in a club's strength.
"""
from collections import Counter
from dataclasses import dataclass, field

import numpy as np

from season import fit as F
from season import games as G
from season import injuries as I
from season import playoffs as P
from season import schedule as season_schedule

SIMS = 10_000
CHUNK = 2_000
INJURY_CHUNK = 500
# injury seasons drawn: each sim plays one of them (its games and talent
# still drawn its own); injuries are a win or so of spread, which a thousand
# seasons pin down, at a tenth of the cost of one a sim
INJURY_SEASONS = 1_000
SEED = 2026
# the least talent spread left once injuries take theirs (W%)
MIN_TALENT_SD = 0.01


@dataclass
class Schedule:
    season: int
    banked: list            # [Game] played this season, before the date
    remaining: list         # [Game] still to play (scores blank)
    source: str = "grid"    # where the rest came from: "grid" / "last season"


def season_of(league, date, base=None) -> int:
    """The season a sim from `date` plays: `date`'s, or the next once its
    regular season and playoffs are over."""
    season = int(date[:4])
    games = G.read(league, season, base)
    played = [g for g in games if g.game_type == G.REGULAR]
    if played and date > played[-1].date and any(g.game_type == G.PLAYOFF for g in games):
        return season + 1
    return season


def schedule(league, date, base=None) -> Schedule:
    """The season `date` is in, or the next one when its regular season is
    over: the games banked before `date`, and the rest. The rest is the
    season's own schedule (season/schedule.py, OOTP's schedule grid) from
    `date` on when it's stored, else last season's less what's banked."""
    season = season_of(league, date, base)
    played = [g for g in G.read(league, season, base) if g.game_type == G.REGULAR]
    banked = [g for g in played if g.date < date]
    grid = [g for g in season_schedule.read(league, season, base) if g.game_type == G.REGULAR]
    if grid:
        return Schedule(season, banked, [g for g in grid if g.date >= date], "grid")
    template = [g for g in G.read(league, season - 1, base) if g.game_type == G.REGULAR]
    if not template:
        raise ValueError(f"No {season} schedule stored and no {season - 1} games to play it from.")
    return Schedule(season, banked, _rest(template, banked, season), "last season")


def _rest(template, banked, season) -> list:
    """Last season's games less the ones banked: the same pairing (home and
    away) first, then the same pair either way round. A banked game between
    clubs last season never paired (WBF's matchups rotate) is taken out of
    the rest as a game between two clubs both over their count, so each
    club still plays last season's number of games."""
    left = Counter((g.home, g.away) for g in banked)
    rest = []
    for g in template:
        if left[(g.home, g.away)] > 0:
            left[(g.home, g.away)] -= 1
        else:
            rest.append(g)
    either = Counter()
    for (h, a), n in left.items():
        either[frozenset((h, a))] += n
    kept = []
    for g in rest:
        key = frozenset((g.home, g.away))
        if either[key] > 0:
            either[key] -= 1
        else:
            kept.append(g)
    over = Counter()
    for key, n in either.items():
        for club in key:
            over[club] += n
    rest = []
    for g in kept:
        if over[g.home] > 0 and over[g.away] > 0:
            over[g.home] -= 1
            over[g.away] -= 1
        else:
            rest.append(g)
    return [G.Game(f"sim{i}", f"{season}{g.date[4:]}", G.REGULAR, g.home, g.away, 0, 0, "", "", 9)
            for i, g in enumerate(rest)]


@dataclass
class Result:
    clubs: list                         # club ids, in the arrays' order
    names: dict
    banked: dict                        # {club: (W, L, RS, RA)}
    wins: np.ndarray                    # (sims, clubs) final wins
    games: dict                         # {club: games in the season}
    runs: dict                          # {club: (RS, RA)} expected for the season
    odds: dict = field(default_factory=dict)    # {club: {"division", "playoffs", "bye", "pennant", "title"}}
    talent_sd: float = 0.0              # the W% spread drawn
    injury_sd: float = 0.0              # the W% spread a season's injuries make (0: no injuries)

    def table(self) -> list:
        out = []
        for i, c in enumerate(self.clubs):
            w = self.wins[:, i]
            n = self.games[c]
            out.append({"club": c, "name": self.names.get(c, str(c)), "wins": float(w.mean()),
                        "losses": n - float(w.mean()), "p10": float(np.percentile(w, 10)),
                        "p90": float(np.percentile(w, 90)), "rs": self.runs[c][0], "ra": self.runs[c][1],
                        "banked": self.banked[c], **self.odds.get(c, {})})
        return sorted(out, key=lambda r: -r["wins"])


def _sigmoid(z):
    return 1 / (1 + np.exp(-z))


def game_odds(case, cal) -> tuple:
    """(home win odds, home expected runs, away expected runs) for every game
    in `case.games`, the starters in turn from each club's ace."""
    rows = F.design(case, "rotation")
    rh, ra, _, keys = F.pairs(case, rows, cal.runs)
    if len(keys) != len(case.games):
        raise ValueError("a scheduled club has no roster profile")
    return cal.wins.prob(F.pythag(rh, ra)), rh, ra


def playoff_odds(case, cal, clubs) -> np.ndarray:
    """p[i, j]: club i's chance of beating j at i's park in October, each
    side starting its top four in turn."""
    teams = case.teams
    off_mean, pitch_mean, field_mean = F._means(teams)
    n = len(clubs)
    p = np.full((n, n), 0.5)
    for i, home in enumerate(clubs):
        for j, away in enumerate(clubs):
            if i == j:
                continue
            exp = {}
            for side, bat, fld in ((1, home, away), (0, away, home)):
                b, f = teams[bat], teams[fld]
                top = f.rotation[:4]
                a = {"off": np.array([np.mean([b.offense[s.hand] - off_mean[s.hand] for s in top])]),
                     "pitch": np.array([np.mean([F._game_runs(s.era, s.innings, f.pen) for s in top]) - pitch_mean]),
                     "fielding": np.array([f.defense - field_mean]),
                     "home": np.array([float(side)]), "park": np.array([case.parks.get(home, 1.0)])}
                exp[side] = cal.runs.expected(a, case.runs)
            p[i, j] = float(cal.wins.prob(F.pythag(exp[1], exp[0]))[0])
    return p


def run(league, date, teams, base=None, sims=SIMS, seed=SEED, cal=None, fmt=None, rates="league") -> Result:
    """Simulate `league`'s season from `date` with `teams` ({club: Team}).
    `rates` the injury rates (season/injuries.py): "league" its fit, None
    for no injuries."""
    cal = cal or F.load(league)
    fmt = fmt or P.format_for(league)
    structure = G.clubs(G.read_lgdata(league, base))
    sched = schedule(league, date, base)
    clubs = sorted(c for c in structure if c in teams)
    at = {c: i for i, c in enumerate(clubs)}
    prior = G.read(league, sched.season - 1, base)
    case = F.Case(league, date, teams, sched.remaining, F.league_runs(prior),
                  F.park_factors(league, sched.season, base))

    # banked
    bw, bl, brs, bra = Counter(), Counter(), Counter(), Counter()
    for g in sched.banked:
        bw[g.home if g.home_won else g.away] += 1
        bl[g.away if g.home_won else g.home] += 1
        brs[g.home] += g.home_runs
        bra[g.home] += g.away_runs
        brs[g.away] += g.away_runs
        bra[g.away] += g.home_runs

    p, rh, ra = game_odds(case, cal)
    home = np.array([at[g.home] for g in sched.remaining])
    away = np.array([at[g.away] for g in sched.remaining])
    z = np.log(p / (1 - p))
    rng = np.random.default_rng(seed)
    if rates == "league":
        rates = I.load(league)
    hurt = None
    if rates is not None and sched.remaining and any(teams[c].players for c in clubs):
        from datetime import date as _date

        hurt = I.Effects(clubs, teams, sched.remaining, _date.fromisoformat(str(date)[:10]), rates, cal.runs.coef)
    talent, injury_sd = cal.talent_sd, 0.0
    if hurt is not None:
        injury_sd = float(np.sqrt(np.mean((win_per_run(case, cal) * hurt.spread(rng)) ** 2)))
        talent = float(np.sqrt(max(cal.talent_sd ** 2 - injury_sd ** 2, MIN_TALENT_SD ** 2)))
    # a club's W% sd -> its logit sd, near .500
    shift = rng.normal(0.0, 4 * talent, (sims, len(clubs)))
    wins = np.tile(np.array([bw[c] for c in clubs], dtype=float), (sims, 1))
    to_home = np.eye(len(clubs), dtype=np.float32)[home]
    to_away = np.eye(len(clubs), dtype=np.float32)[away]
    seasons = None
    if hurt is not None:
        seasons, rh, ra = _injury_seasons(hurt, rng, case, cal, sched.remaining, rh, ra, min(sims, INJURY_SEASONS))
    for lo in range(0, sims, CHUNK):
        hi = min(sims, lo + CHUNK)
        s = shift[lo:hi]
        zz = z if seasons is None else seasons[np.arange(lo, hi) % len(seasons)]
        won = rng.random((hi - lo, len(z))) < _sigmoid(zz + s[:, home] - s[:, away])
        wins[lo:hi] += won @ to_home + (~won) @ to_away

    games_n = Counter()
    for g in (*sched.banked, *sched.remaining):
        games_n[g.home] += 1
        games_n[g.away] += 1
    exp_rs, exp_ra = Counter(), Counter()
    for g, h, a in zip(sched.remaining, rh, ra):
        exp_rs[g.home] += h
        exp_ra[g.home] += a
        exp_rs[g.away] += a
        exp_ra[g.away] += h
    result = Result(clubs, {c: structure[c].name for c in clubs},
                    {c: (bw[c], bl[c], brs[c], bra[c]) for c in clubs}, wins, dict(games_n),
                    {c: (brs[c] + exp_rs[c], bra[c] + exp_ra[c]) for c in clubs}, talent_sd=talent,
                    injury_sd=injury_sd)
    result.odds = _postseason(result, structure, fmt, playoff_odds(case, cal, clubs), shift, rng)
    return result


def _injury_seasons(hurt, rng, case, cal, games, rh, ra, n) -> tuple:
    """(n, games) home log-odds, an injury season a row; and the expected
    runs each way with injuries in."""
    park = np.array([case.parks.get(g.home, 1.0) for g in games])
    out = np.empty((n, len(games)), dtype=np.float32)
    sum_h, sum_a = np.zeros(len(games)), np.zeros(len(games))
    for lo in range(0, n, INJURY_CHUNK):
        hi = min(n, lo + INJURY_CHUNK)
        dh, da = hurt.draw(rng, hi - lo)
        h_runs = np.maximum(rh + park * dh, 0.5)
        a_runs = np.maximum(ra + park * da, 0.5)
        q = np.clip(cal.wins.prob(F.pythag(h_runs, a_runs)), 1e-9, 1 - 1e-9)
        out[lo:hi] = np.log(q / (1 - q))
        sum_h += h_runs.sum(axis=0)
        sum_a += a_runs.sum(axis=0)
    return out, sum_h / n, sum_a / n


def win_per_run(case, cal) -> float:
    """A club's W% for a run a game more than its opponents, near .500:
    Pythagenpat's slope there, then the fitted slope on its odds."""
    r = case.runs
    return cal.wins.slope * (2 * r) ** F.PYTHAGENPAT / (4 * r)


def _postseason(result, structure, fmt, p_home, shift, rng) -> dict:
    clubs = result.clubs
    sims = result.wins.shape[0]
    # ties broken at random
    w = result.wins + rng.random(result.wins.shape) * 0.1
    idx = np.arange(sims)
    counts = {k: np.zeros(len(clubs)) for k in ("division", "playoffs", "bye", "pennant", "title")}
    pennants = []
    for lg in sorted({structure[c].league for c in clubs}):
        members = [i for i, c in enumerate(clubs) if structure[c].league == lg]
        divisions = sorted({structure[clubs[i]].division for i in members})
        leaders = []
        for d in divisions:
            ds = [i for i in members if structure[clubs[i]].division == d]
            leaders.append(np.array(ds)[np.argmax(w[:, ds], axis=1)])
        leaders = np.column_stack(leaders)
        order = np.argsort(-w[idx[:, None], leaders], axis=1)
        leaders = leaders[idx[:, None], order]
        # wild cards: the best of the rest
        rest_w = w[:, members].copy()
        member_at = {m: k for k, m in enumerate(members)}
        for col in range(leaders.shape[1]):
            rest_w[idx, [member_at[m] for m in leaders[:, col]]] = -np.inf
        spots = fmt.per_league - leaders.shape[1]
        if spots >= 0:
            wild = np.array(members)[np.argsort(-rest_w, axis=1)[:, :spots]]
            seeded = np.column_stack([leaders, wild])
        else:   # fewer spots than divisions: the best division winners
            seeded = leaders[:, :fmt.per_league]
        for col in range(leaders.shape[1]):
            np.add.at(counts["division"], leaders[:, col], 1)
        for col in range(seeded.shape[1]):
            np.add.at(counts["playoffs"], seeded[:, col], 1)
        for col in range(fmt.byes):
            np.add.at(counts["bye"], seeded[:, col], 1)
        champ, _ = P.league_bracket(seeded, fmt, p_home, rng, shift)
        np.add.at(counts["pennant"], champ, 1)
        pennants.append(champ)
    if len(pennants) == 2:
        a, b = pennants
        better = w[idx, a] >= w[idx, b]
        hi, lo = np.where(better, a, b), np.where(better, b, a)
        title = P.series(p_home, hi, lo, fmt.series[-1], rng, shift)
        np.add.at(counts["title"], title, 1)
    return {c: {k: float(v[i] / sims) for k, v in counts.items()} for i, c in enumerate(clubs)}
