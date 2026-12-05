"""The season sim's calibration (plans/season-sim-plan.md, layer 3): how the
clubs' ratings-based strength (season/teams.py) turns into runs and wins,
fit on the game log.

Everything here uses only what was known on the forecast date: the ratings
snapshot, the league's run environment and park factors from the seasons
before. Games before the snapshot's date are left out.

    runs       a club's runs in a game, per park-adjusted game, on
               offense vs the starter's hand, the other side's pitching that
               game (the starter's innings at his ERA, the pen's for the rest)
               and fielding, and home field: one linear fit, `RunsFit`
    wins       Pythagenpat odds from the two expected run totals, then a
               logistic fit of results on their log-odds: the slope is the
               shrink (below 1) or stretch (above 1), `WinsFit`
    talent     the spread left in clubs' records after the luck of their
               schedule: each sim draws it once per club

    python -m season.fit --data-dir fly_data
"""
import argparse
import gzip
import hashlib
import json
import math
import shutil
import sys
import tempfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from scipy.optimize import minimize

from context import default_base_dir
from roster.hitters import HAND_WEIGHT
from roster.league import code_version
from season import games as G
from season import teams as T
from season.teams import FULL_GAME, HANDS

PYTHAGENPAT = 0.287
# seasons of park history pooled
PARK_SEASONS = 3


# ------------------------------------------------------------------ league context

def league_runs(games) -> float:
    """Runs a club a game in `games` (regular season)."""
    reg = [g for g in games if g.game_type == G.REGULAR]
    return sum(g.home_runs + g.away_runs for g in reg) / (2 * len(reg))


def _park_ratios(games) -> dict:
    """{club: runs a game in its home games / in its road games}."""
    home, home_n, road, road_n = Counter(), Counter(), Counter(), Counter()
    for g in games:
        if g.game_type != G.REGULAR:
            continue
        t = g.home_runs + g.away_runs
        home[g.home] += t
        home_n[g.home] += 1
        road[g.away] += t
        road_n[g.away] += 1
    return {c: (home[c] / home_n[c]) / (road[c] / road_n[c]) for c in home_n if road_n[c] and road[c]}


def park_factors(league, season, base=None, pooled=PARK_SEASONS, history=10) -> dict:
    """{club: park run factor} for `season`, from the `pooled` seasons before
    it, shrunk toward 1 by how well one season's ratio repeats in the next
    (measured over the `history` seasons before), stepped up for the seasons
    pooled (Spearman-Brown). The factor is the park's effect on a game there:
    half the home/road ratio's distance from 1 is the park, half the road
    parks' mirror of it, so the ratio's square root."""
    earlier = [s for s in G.seasons(league, base) if s < season]
    ratios = {s: _park_ratios(G.read(league, s, base)) for s in earlier[-history:]}
    years = sorted(ratios)
    rs = []
    for a, b in zip(years, years[1:]):
        common = [c for c in ratios[a] if c in ratios[b]]
        if len(common) > 3:
            rs.append(np.corrcoef([ratios[a][c] for c in common], [ratios[b][c] for c in common])[0, 1])
    r = max(0.0, float(np.mean(rs))) if rs else 0.0
    used = years[-pooled:]
    k = len(used)
    reliability = k * r / (1 + (k - 1) * r) if r > 0 else 0.0
    out = {}
    for c in {c for s in used for c in ratios[s]}:
        vals = [ratios[s][c] for s in used if c in ratios[s]]
        out[c] = math.sqrt(1 + reliability * (np.mean(vals) - 1))
    return out


# ------------------------------------------------------------------ design

@dataclass
class Case:
    """One backtest: a league's clubs as of a snapshot date, and the games
    after it."""
    league: str
    date: str
    teams: dict                 # {club: Team}
    games: list                 # [Game], regular season, on or after `date`
    runs: float                 # the run environment: runs a club a game, the season before
    parks: dict                 # {club: factor}
    label: str = ""

    @property
    def season(self) -> int:
        return int(self.date[:4])


@dataclass
class Rows:
    """One row per club per game: the batting side's view."""
    game: list = field(default_factory=list)       # index into case.games
    bat: list = field(default_factory=list)
    home: list = field(default_factory=list)       # 1 batting at home
    park: list = field(default_factory=list)
    off: list = field(default_factory=list)        # runs a game over the league's, vs this starter's hand
    pitch: list = field(default_factory=list)      # the other side's runs allowed a game over the league's
    fielding: list = field(default_factory=list)   # the other side's fielding runs a game over the league's
    runs: list = field(default_factory=list)       # what he scored
    matched: int = 0                               # starters found in the rotation

    def arrays(self) -> dict:
        return {k: np.asarray(v, dtype=float) for k, v in self.__dict__.items() if isinstance(v, list)}


def _means(teams) -> tuple:
    off = {h: np.mean([t.offense[h] for t in teams.values()]) for h in HANDS}
    pitch = np.mean([_staff_runs(t) for t in teams.values()])
    fielding = np.mean([t.defense for t in teams.values()])
    return off, pitch, fielding


def _game_runs(era, innings, pen) -> float:
    """Runs a game allowed by a starter going `innings` and the pen after him."""
    innings = min(innings, FULL_GAME)
    return (era * innings + pen * (FULL_GAME - innings)) / FULL_GAME


def _staff_runs(team) -> float:
    return np.mean([_game_runs(s.era, s.innings, team.pen) for s in team.rotation])


def design(case: Case, starters="actual") -> Rows:
    """`starters` "actual": each game's real starter when he's in the club's
    rotation (else the rotation's average and both hands mixed); "rotation":
    the rotation in turn, as a sim would pitch it."""
    teams = case.teams
    off_mean, pitch_mean, field_mean = _means(teams)
    turn = Counter()
    rows = Rows()
    for i, g in enumerate(case.games):
        if g.home not in teams or g.away not in teams:
            continue
        sides = ((g.home, g.away, g.away_starter, g.home_runs, 1), (g.away, g.home, g.home_starter, g.away_runs, 0))
        for bat, fld, starter_id, runs, at_home in sides:
            b, f = teams[bat], teams[fld]
            if starters == "rotation":
                s = f.rotation[turn[fld] % len(f.rotation)]
            else:
                s = next((x for x in f.rotation if x.id and x.id == starter_id), None)
                rows.matched += s is not None
            if s is None:
                off = sum(HAND_WEIGHT[h] * b.offense[h] for h in HANDS) - sum(HAND_WEIGHT[h] * off_mean[h] for h in HANDS)
                pitch = _staff_runs(f)
            else:
                off = b.offense[s.hand] - off_mean[s.hand]
                pitch = _game_runs(s.era, s.innings, f.pen)
            rows.game.append(i)
            rows.bat.append(bat)
            rows.home.append(at_home)
            rows.park.append(case.parks.get(g.home, 1.0))
            rows.off.append(off)
            rows.pitch.append(pitch - pitch_mean)
            rows.fielding.append(f.defense - field_mean)
            rows.runs.append(runs)
        turn[g.home] += 1
        turn[g.away] += 1
    return rows


# ------------------------------------------------------------------ fits

FEATURES = ("off", "pitch", "fielding", "home")


@dataclass
class RunsFit:
    """Runs a club scores in a game = park x (league runs + intercept +
    sum(coef x feature)), `home` centered at a half."""
    coef: dict
    intercept: float

    def expected(self, a: dict, runs: float) -> np.ndarray:
        x = sum(self.coef[k] * (a["home"] - 0.5 if k == "home" else a[k]) for k in FEATURES)
        return a["park"] * np.maximum(runs + self.intercept + x, 0.5)


def fit_runs(cases_rows) -> RunsFit:
    """OLS over [(case, rows)]: runs over park, less the league's, on the
    features."""
    X, y = [], []
    for case, rows in cases_rows:
        a = rows.arrays()
        X.append(np.column_stack([np.ones_like(a["off"]), a["off"], a["pitch"], a["fielding"], a["home"] - 0.5]))
        y.append(a["runs"] / a["park"] - case.runs)
    beta, *_ = np.linalg.lstsq(np.vstack(X), np.concatenate(y), rcond=None)
    return RunsFit(dict(zip(FEATURES, beta[1:].tolist())), float(beta[0]))


def pairs(case, rows, runs_fit) -> tuple:
    """(home expected runs, away expected runs, home won) per game."""
    a = rows.arrays()
    exp = runs_fit.expected(a, case.runs)
    by_game = defaultdict(dict)
    for g, home, e in zip(rows.game, rows.home, exp):
        by_game[g][home] = e
    keys = [g for g in by_game if len(by_game[g]) == 2]
    rh = np.array([by_game[g][1] for g in keys])
    ra = np.array([by_game[g][0] for g in keys])
    won = np.array([case.games[g].home_won for g in keys], dtype=float)
    return rh, ra, won, keys


def pythag(rh, ra) -> np.ndarray:
    x = (rh + ra) ** PYTHAGENPAT
    return rh ** x / (rh ** x + ra ** x)


def _logit(p):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return np.log(p / (1 - p))


@dataclass
class WinsFit:
    """logit P(home wins) = home + slope x logit(Pythagenpat odds)."""
    home: float
    slope: float

    def prob(self, p0) -> np.ndarray:
        return 1 / (1 + np.exp(-(self.home + self.slope * _logit(p0))))


def fit_wins(p0, won) -> WinsFit:
    z = _logit(p0)

    def nll(theta):
        q = 1 / (1 + np.exp(-(theta[0] + theta[1] * z)))
        q = np.clip(q, 1e-9, 1 - 1e-9)
        return -np.sum(won * np.log(q) + (1 - won) * np.log(1 - q))

    res = minimize(nll, np.array([0.0, 1.0]), method="Nelder-Mead")
    return WinsFit(float(res.x[0]), float(res.x[1]))


def log_loss(p, won) -> float:
    p = np.clip(p, 1e-9, 1 - 1e-9)
    return float(-np.mean(won * np.log(p) + (1 - won) * np.log(1 - p)))


def talent_sd(case, keys, p, won) -> tuple:
    """(club talent sd in W%, clubs' W% residual sd, luck sd): each club's
    actual W% less its expected W% over its own games, after the binomial
    variance of those games is taken out."""
    exp, act, var, n = Counter(), Counter(), Counter(), Counter()
    for g, q, w in zip(keys, p, won):
        game = case.games[g]
        for club, qq, ww in ((game.home, q, w), (game.away, 1 - q, 1 - w)):
            exp[club] += qq
            act[club] += ww
            var[club] += qq * (1 - qq)
            n[club] += 1
    clubs = list(n)
    resid = np.array([(act[c] - exp[c]) / n[c] for c in clubs])
    luck = np.array([var[c] / n[c] ** 2 for c in clubs])
    total = float(np.mean(resid ** 2))
    return math.sqrt(max(total - float(np.mean(luck)), 0.0)), math.sqrt(total), math.sqrt(float(np.mean(luck)))


def calibration_table(p, won, bins=10) -> list:
    """[(mean predicted, actual, games)] by decile of predicted home odds."""
    order = np.argsort(p)
    out = []
    for chunk in np.array_split(order, bins):
        out.append((float(p[chunk].mean()), float(won[chunk].mean()), len(chunk)))
    return out


# ------------------------------------------------------------------ cases

def case(league, date, teams, base=None, label="") -> Case:
    season = int(date[:4])
    games = [g for g in G.read(league, season, base) if g.game_type == G.REGULAR and g.date >= date]
    prior = G.read(league, season - 1, base)
    return Case(league, date, teams, games, league_runs(prior), park_factors(league, season, base),
                label or f"{league} {date}")


# ------------------------------------------------------------------ snapshots and cases

ARTIFACT = Path(__file__).resolve().parent / "artifacts" / "calibration_v1.json"
# a case needs this many games after its snapshot to test on
MIN_GAMES = 300


def snapshots(league, base=None) -> list:
    """[(in-game date, snapshot path)]: the season archives and the forecast
    copies (`league_snapshots/<league>/forecast/<date>.csv.gz`), oldest first."""
    root = Path(base or default_base_dir()) / "league_snapshots" / league
    found = []
    for path in sorted((root / "archive").glob("*.csv.gz")):
        meta = path.with_name(path.name.split(".")[0] + ".json")
        if meta.exists():
            found.append((json.loads(meta.read_text())["league_date"][:10], path))
    for path in sorted((root / "forecast").glob("*.csv.gz")):
        found.append((path.name.split(".")[0], path))
    return sorted(found)


def club_names(league, base=None) -> dict:
    return {c.id: c.name for c in G.clubs(G.read_lgdata(league, base)).values()}


def teams_version() -> str:
    """The roster solve's version (roster/league.py) and season/teams.py's."""
    return code_version()[:8] + hashlib.sha1(Path(T.__file__).read_bytes()).hexdigest()[:4]


def teams_for(league, date, path, base=None, log=print) -> dict:
    """{club: Team} for a snapshot, cached under `season/teams/` by the roster
    code's version (a change to the solve or the models rebuilds it)."""
    cache = Path(base or default_base_dir()) / "season" / "teams" / f"{league}-{date}-{teams_version()}.json"
    if cache.exists():
        return T.load(cache)
    log(f"solving {league} {date} ...")
    with tempfile.TemporaryDirectory() as tmp:
        csv_path = Path(tmp) / "players.csv"
        with gzip.open(path, "rb") as src, open(csv_path, "wb") as dst:
            shutil.copyfileobj(src, dst)
        teams = T.solve(csv_path, club_names(league, base), league=league, league_date=date)
    cache.parent.mkdir(parents=True, exist_ok=True)
    T.save(teams, cache)
    return teams


def cases(leagues, base=None, log=print) -> list:
    """One case a league-season: its earliest snapshot with MIN_GAMES regular
    games after it. A snapshot taken after its season ended tests on the whole
    season and is marked in-sample (its ratings saw the games)."""
    out = []
    for league in leagues:
        done = set()
        for date, path in snapshots(league, base):
            season = int(date[:4])
            if season in done:
                continue
            games = [g for g in G.read(league, season, base) if g.game_type == G.REGULAR]
            after = [g for g in games if g.date >= date]
            in_sample = not after and len(games) >= MIN_GAMES
            if len(after) < MIN_GAMES and not in_sample:
                continue
            c = case(league, f"{season}-01-01" if in_sample else date, teams_for(league, date, path, base, log),
                     base, f"{league} {date}" + (" (in-sample)" if in_sample else ""))
            c.in_sample = in_sample
            out.append(c)
            done.add(season)
    return out


# ------------------------------------------------------------------ the fit

def fit(train) -> tuple:
    """(RunsFit, WinsFit) on `train` cases, starters as actually used."""
    pairs_ = [(c, design(c)) for c in train]
    runs_fit = fit_runs(pairs_)
    p0, won = [], []
    for c, rows in pairs_:
        rh, ra, w, _ = pairs(c, rows, runs_fit)
        p0.append(pythag(rh, ra))
        won.append(w)
    return runs_fit, fit_wins(np.concatenate(p0), np.concatenate(won))


def score(c, runs_fit, wins_fit, starters="rotation") -> dict:
    rows = design(c, starters)
    rh, ra, won, keys = pairs(c, rows, runs_fit)
    p = wins_fit.prob(pythag(rh, ra))
    talent, resid, luck = talent_sd(c, keys, p, won)
    return {"case": c.label, "games": len(keys), "log_loss": round(log_loss(p, won), 4),
            "home_rate_log_loss": round(log_loss(np.full(len(won), won.mean()), won), 4),
            "talent_sd": round(talent, 4), "resid_sd": round(resid, 4), "luck_sd": round(luck, 4)}


def _fit_dict(runs_fit, wins_fit) -> dict:
    return {"runs": {"intercept": round(runs_fit.intercept, 4), **{k: round(v, 4) for k, v in runs_fit.coef.items()}},
            "wins": {"home": round(wins_fit.home, 4), "slope": round(wins_fit.slope, 4)}}


def calibrate(all_cases) -> dict:
    """Leave one case out for the checks and the talent spread; then each
    league's own fit on all its cases, and a pooled fit for a league with
    none."""
    checks = []
    for c in all_cases:
        train = [x for x in all_cases if x is not c]
        if train:
            checks.append(score(c, *fit(train)))
    # the talent spread is pooled over the checks: one league-season's is noisy
    talent = float(np.sqrt(np.mean([x["talent_sd"] ** 2 for x in checks]))) if checks else 0.035
    leagues = {}
    for league in sorted({c.league for c in all_cases}):
        own = [c for c in all_cases if c.league == league]
        leagues[league] = {**_fit_dict(*fit(own)), "cases": [c.label for c in own]}
    return {"version": "v1", "talent_sd": round(talent, 4), "pythagenpat": PYTHAGENPAT,
            "leagues": leagues, "pooled": _fit_dict(*fit(all_cases)), "checks": checks}


@dataclass
class Calibration:
    runs: RunsFit
    wins: WinsFit
    talent_sd: float        # W% a club, drawn once per sim


def load(league, path=ARTIFACT) -> Calibration:
    a = json.loads(Path(path).read_text())
    d = a["leagues"].get(league) or a["pooled"]
    runs = dict(d["runs"])
    intercept = runs.pop("intercept")
    return Calibration(RunsFit(runs, intercept), WinsFit(**d["wins"]), a["talent_sd"])


def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", help="a DATA_DIR copy, e.g. fly_data (default: the app's)")
    p.add_argument("--leagues", default="yfmlb,wbf")
    p.add_argument("--out", default=str(ARTIFACT))
    args = p.parse_args(argv)
    base = Path(args.data_dir) if args.data_dir else default_base_dir()
    found = cases(args.leagues.split(","), base)
    if not found:
        sys.exit("No snapshot has a season's games after it.")
    artifact = calibrate(found)
    for x in artifact["checks"]:
        print(f"{x['case']:<34} {x['games']:>5} games  log loss {x['log_loss']:.4f} (home rate {x['home_rate_log_loss']:.4f})  "
              f"talent left {x['talent_sd']:.3f} W% ({x['talent_sd'] * 162:.1f} wins)")
    print(f"talent sd (pooled): {artifact['talent_sd']:.3f} W%")
    for league, d in artifact["leagues"].items():
        print(league, d["runs"], d["wins"])
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(artifact, indent=1) + "\n")
    print("wrote", args.out)


if __name__ == "__main__":
    main()
