"""Injuries for the season sim (plans/season-sim-plan.md, layer 4): how often
a player gets hurt by his Prone rating, how long he's out, and the draws.

The data is the injuries a snapshot holds (who's hurt today and for how many
more days), logged at every refresh:

    $DATA_DIR/league_stats/<league>/injuries/<league date>.csv   ID, side, level, prone, days

StatsPlus keeps no injury history (`dl_days_this_year` counts only
big-league IL days), so the log is the history. What a log tells, in season
(May to September, levels MLB to R):

- **Lengths** come from the days left on the injuries in progress. An
  injury seen part-way has the "residual" density S(r) / E[L] (longer ones
  are likelier to be caught), so the length distribution comes back from
  the days left. A day plus a lognormal, by side, its median shifting with
  Prone.
- **Hazards** (new injuries a day) by side and Prone. Hurt on a date: 1 -
  exp(-lambda C(t)), C(t) the days an injury since opening day would still
  be running, t days in (the season's long injuries pile up, so it's no
  steady state). From one log to the next, a healthy player is hurt with 1
  - exp(-lambda C(days between)). Neighboring Prone levels are smoothed (a
  penalty on the log hazards' second differences), so Iron Man and
  Wrecked, thin in any league, borrow from the line.

Each league is fit from its own logs (leagues run different OOTP injury
settings; your note, 2026-12-05). A league with no in-season log borrows
another's fit at a scale (yfmlb: WBF's x 1.5 until its season starts; your
call, 2026-12-05). The fits are in `season/artifacts/injuries_v1.json`:

    python -m season.injuries --data-dir fly_data
"""
import argparse
import csv
import json
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

import numpy as np
from scipy import optimize, stats

from context import default_base_dir

PRONE = ("Iron Man", "Durable", "Normal", "Fragile", "Wrecked")
NORMAL = PRONE.index("Normal")
SIDES = ("H", "P")
PITCHERS = {"SP", "RP", "CL", "P"}
PLAYING = {"MLB", "AAA", "AA", "A", "A-", "R"}
# in season: a log from these dates sees the season's injuries, not spring's
IN_SEASON = ("05-01", "09-30")
# a residual past this is a season-ender either way
CAP = 365
# the penalty on the log hazards' second differences across Prone
SMOOTH = 4.0
# logs further apart than this aren't read as a transition
MAX_GAP = 60

ARTIFACT = Path(__file__).parent / "artifacts" / "injuries_v1.json"
# a league with no in-season log of its own (your call, 2026-12-05)
BORROW = {"yfmlb": ("wbf", 1.5)}


def side(pos) -> str:
    return "P" if (pos or "").strip() in PITCHERS else "H"


def prone_index(prone) -> int:
    try:
        return PRONE.index((prone or "").strip())
    except ValueError:
        return NORMAL


# ------------------------------------------------------------------ the log

FIELDS = ("ID", "side", "level", "prone", "days")


def log_dir(league_id, base=None) -> Path:
    return Path(base or default_base_dir()) / "league_stats" / league_id / "injuries"


def write_log(league_id, league_date, rows, base=None) -> "Path | None":
    """Log today's injuries from snapshot rows (players.csv's: ID, POS, Lev,
    Prone, injury_days); every player at a playing level, hurt or not. None
    when the rows have no injury columns (a snapshot from before them)."""
    out = []
    for r in rows:
        days = r.get("injury_days")
        if days is None or days == "":
            return None
        if (r.get("Lev") or "") not in PLAYING:
            continue
        out.append((r["ID"], side(r.get("POS")), r["Lev"], (r.get("Prone") or "").strip(), int(float(days or 0))))
    if not out:
        return None
    path = log_dir(league_id, base) / f"{str(league_date)[:10]}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(FIELDS)
        w.writerows(out)
    tmp.replace(path)
    return path


def read_logs(league_id, base=None) -> list:
    """[(date, {ID: (side, prone index, days)})], oldest first."""
    folder = log_dir(league_id, base)
    out = []
    for path in sorted(folder.glob("*.csv")) if folder.exists() else []:
        with open(path, newline="") as f:
            rows = {r["ID"]: (r["side"], prone_index(r["prone"]), int(r["days"])) for r in csv.DictReader(f)}
        out.append((date.fromisoformat(path.stem), rows))
    return out


def in_season(day: date) -> bool:
    return IN_SEASON[0] <= day.strftime("%m-%d") <= IN_SEASON[1]


# ------------------------------------------------------------------ the fit

@dataclass
class Rates:
    """`hazard[side][prone index]`: new injuries a day. Lengths are
    lognormal: log-median `mu[side] + slope x (prone index - Normal)`,
    `sigma[side]`. `source`: the league whose logs it was fit on."""
    hazard: dict
    mu: dict
    sigma: dict
    slope: float
    source: str
    scale: float = 1.0
    logs: int = 0
    players: int = 0

    def scaled(self) -> "Rates":
        return Rates({s: [h * self.scale for h in v] for s, v in self.hazard.items()},
                     self.mu, self.sigma, self.slope, self.source, 1.0, self.logs, self.players)

    def median(self, s, k) -> float:
        return 1 + float(np.exp(self.mu[s] + self.slope * (k - NORMAL)))

    def survival(self, s, k, days) -> np.ndarray:
        """P(an injury lasts past each of `days`)."""
        return _survival(np.asarray(days, float), self.mu[s] + self.slope * (k - NORMAL), self.sigma[s])

    def mean_length(self, s, k) -> float:
        """E[min(L, CAP)] in days."""
        return float(self.survival(s, k, np.arange(CAP) + 0.5).sum())

    def share_out(self, s, k) -> float:
        """The share of the season a player is out, in the long run."""
        x = self.hazard[s][k] * self.mean_length(s, k)
        return x / (1 + x)

    def per_season(self, s, k, days=180) -> float:
        return self.hazard[s][k] * days


def _survival(u, mu, sigma):
    """An injury lasts a day plus a lognormal: P(it runs past u)."""
    x = np.log(np.maximum(u - 1.0, 1e-9))
    return np.where(u < 1.0, 1.0, stats.norm.sf((x - mu) / sigma))


def _observations(logs, opening):
    """(residuals, cross-sections, transitions) from in-season logs:
    residuals [(side, k, days left)], cross [(side, k, days since opening
    day, hurt)], and transitions [(side, k, days between, days left at the
    first log (0 healthy), hurt at the second)]. `opening` {year: opening
    day}; a log in a year without one is left out."""
    resid, cross, trans = [], [], []
    seasonal = [(d, rows) for d, rows in logs if in_season(d) and d.year in opening]
    for n, (d, rows) in enumerate(seasonal):
        prev = seasonal[n - 1] if n else None
        gap = (d - prev[0]).days if prev else None
        linked = prev is not None and 0 < gap <= MAX_GAP and prev[0].year == d.year
        for pid, (s, k, days) in rows.items():
            before = prev[1].get(pid) if linked else None
            if before is not None:
                trans.append((s, k, gap, before[2], days > 0))
                # the same injury seen again isn't a new residual
                if days > 0 and before[2] > gap:
                    continue
            else:
                cross.append((s, k, (d - opening[d.year]).days, days > 0))
            if days > 0:
                resid.append((s, k, min(days, CAP)))
    return resid, cross, trans


def _unpack(th):
    """th: per side mu, log sigma, 5 log hazards (per day); then the length
    slope."""
    out = {}
    for i, s in enumerate(SIDES):
        o = i * 7
        out[s] = (th[o], np.exp(th[o + 1]), th[o + 2:o + 7])
    return out, th[-1]


def fit(logs, opening, source="") -> Rates:
    resid, cross, trans = _observations(logs, opening)
    if not resid or not (cross or trans):
        raise ValueError("no in-season injury logs")
    R = {s: np.array([(k, r) for ss, k, r in resid if ss == s], float).reshape(-1, 2) for s in SIDES}
    C = {s: np.array([(k, t, h) for ss, k, t, h in cross if ss == s], float).reshape(-1, 3) for s in SIDES}
    T = {s: np.array([(k, g, r0, h) for ss, k, g, r0, h in trans if ss == s], float).reshape(-1, 4) for s in SIDES}
    grid = np.arange(CAP) + 0.5

    def nll(th):
        parts, slope = _unpack(th)
        total = 0.0
        for s, (mu, sg, logh) in parts.items():
            mus = mu + slope * (np.arange(len(PRONE)) - NORMAL)
            surv = _survival(grid[None, :], mus[:, None], sg)                    # (prone, day)
            cum = np.concatenate([np.zeros((len(PRONE), 1)), np.cumsum(surv, axis=1)], axis=1)
            mean = cum[:, -1]
            lam = np.exp(logh)
            if len(R[s]):
                k, r = R[s][:, 0].astype(int), R[s][:, 1]
                sr = _survival(r - 0.5, mus[k], sg)
                total -= np.sum(np.log(np.maximum(sr, 1e-300)) - np.log(mean[k]))
            if len(C[s]):
                k, t, h = C[s][:, 0].astype(int), np.clip(C[s][:, 1], 0, CAP).astype(int), C[s][:, 2]
                p = np.clip(1 - np.exp(-lam[k] * cum[k, t]), 1e-12, 1 - 1e-12)
                total -= np.sum(h * np.log(p) + (1 - h) * np.log(1 - p))
            if len(T[s]):
                k, g, r0, h = T[s][:, 0].astype(int), T[s][:, 1], T[s][:, 2], T[s][:, 3]
                still = r0 > g
                span = np.clip(g - r0, 0, CAP).astype(int)
                p = 1 - np.exp(-lam[k] * cum[k, span])
                p = np.clip(np.where(still, 1.0, p), 1e-12, 1 - 1e-12)
                total -= np.sum(np.where(still, 0.0, h * np.log(p) + (1 - h) * np.log(1 - p)))
            total += SMOOTH * np.sum(np.diff(logh, 2) ** 2)
        return total

    start = np.concatenate([[np.log(6.0), np.log(1.4), *np.log([5e-4, 1e-3, 2.5e-3, 8e-3, 1.5e-2])] * 2, [0.0]])
    res = optimize.minimize(nll, start, method="L-BFGS-B")
    parts, slope = _unpack(res.x)
    players = len(cross) + len(trans)
    return Rates({s: np.exp(parts[s][2]).tolist() for s in SIDES}, {s: float(parts[s][0]) for s in SIDES},
                 {s: float(parts[s][1]) for s in SIDES}, float(slope), source,
                 logs=sum(in_season(d) and d.year in opening for d, _ in logs), players=players)


def opening_days(league_id, base=None) -> dict:
    """{season: opening day} from the game log, else the schedule grid."""
    from season import games as G
    from season import schedule as season_schedule

    out = {}
    for season in {d.year for d, _ in read_logs(league_id, base)}:
        games = [g for g in G.read(league_id, season, base) if g.game_type == G.REGULAR]
        games = games or [g for g in season_schedule.read(league_id, season, base) if g.game_type == G.REGULAR]
        if games:
            out[season] = date.fromisoformat(min(g.date for g in games))
    return out


def check(logs, opening, rates) -> list:
    """Out of the fit's own shape: each transition's new injuries against
    what the rates say, by side and Prone. [(side, prone, healthy, seen,
    expected)]."""
    _, _, trans = _observations(logs, opening)
    out = []
    for s in SIDES:
        for k, prone in enumerate(PRONE):
            rows = [(g, r0, h) for ss, kk, g, r0, h in trans if ss == s and kk == k and r0 == 0]
            if not rows:
                continue
            exp = sum(1 - np.exp(-rates.hazard[s][k] * rates.survival(s, k, np.arange(int(g)) + 0.5).sum())
                      for g, _, _ in rows)
            out.append((s, prone, len(rows), int(sum(h for _, _, h in rows)), float(exp)))
    return out


def load(league_id, path=ARTIFACT) -> "Rates | None":
    """The league's rates (a borrowed fit already scaled); None when there's
    no fit for it."""
    try:
        data = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    entry = data.get("leagues", {}).get(league_id)
    if entry is None:
        return None
    if "borrow" in entry:
        base = data["leagues"].get(entry["borrow"])
        if base is None or "borrow" in base:
            return None
        rates = Rates(**base)
        rates.scale = entry["scale"]
        return rates.scaled()
    return Rates(**entry)


# ------------------------------------------------------------------ draws

def outages(rng, sims, sides, prones, now_out, days, rates, most=8) -> tuple:
    """Who's out when: (sim, player, start day, end day) arrays, an interval
    each, ends exclusive, inside [0, days). Today's injuries first (`now_out`
    days), then injuries drawn at each player's hazard, each after he's
    back, lengths drawn."""
    n = len(sides)
    lam = np.array([rates.hazard[s][k] for s, k in zip(sides, prones)])
    mu = np.array([rates.mu[s] + rates.slope * (k - NORMAL) for s, k in zip(sides, prones)])
    sg = np.array([rates.sigma[s] for s in sides])
    first = np.minimum(np.maximum(np.asarray(now_out, float), 0), days)
    parts = []
    t = np.tile(first, (sims, 1))
    parts.append((np.zeros((sims, n)), t.copy()))
    for _ in range(most):
        start = t + rng.exponential(1.0, (sims, n)) / np.maximum(lam, 1e-12)
        end = start + np.round(1 + np.exp(mu + sg * rng.standard_normal((sims, n))))
        if not (start < days).any():
            break
        parts.append((start, end))
        t = end
    sim_i, player_i = np.indices((sims, n))
    out = [[], [], [], []]
    for start, end in parts:
        a = np.floor(np.minimum(start, days)).astype(np.int32)
        b = np.ceil(np.minimum(end, days)).astype(np.int32)
        keep = b > a
        for lst, x in zip(out, (sim_i, player_i, a, b)):
            lst.append(x[keep])
    return tuple(np.concatenate(x) for x in out)


class Effects:
    """What injuries do to each remaining game, sim by sim, in runs: the
    batting side's offense, the fielding side's starter (the depth chart
    taking a hurt one's slot, in order), pen and gloves. Centered on the
    league's long-run injury losses, which the runs fit already has in it
    (it was fit on healthy profiles against games played hurt)."""

    def __init__(self, clubs, teams, games, start, rates, coef):
        """`games` the remaining games, oldest first; `start` the date day 0
        is; `coef` the runs fit's coefficients."""
        from roster.hitters import HAND_WEIGHT
        from season.teams import FULL_GAME, F_runs

        self.rates, self.coef = rates, coef
        at = {c: i for i, c in enumerate(clubs)}
        self.clubs = len(clubs)
        self.day = np.array([(date.fromisoformat(g.date) - start).days for g in games])
        self.days = int(self.day.max()) + 1 if len(games) else 1
        players = [(at[c], x) for c in clubs for x in teams[c].players]
        self.club = np.array([c for c, _ in players], dtype=np.int32)
        self.sides = [x.side for _, x in players]
        self.prones = [x.prone for _, x in players]
        self.now = np.array([x.days for _, x in players], float)
        self.back = np.array([x.back for _, x in players])
        # linear values, the change while he's out: offense vR / vL, fielding, pen ERA
        self.lin = np.array([[-x.off.get("vR", 0.0), -x.off.get("vL", 0.0), -x.field, x.pen] for _, x in players],
                            float).reshape(-1, 4)
        # a returning starter: the runs he saves his slot while he's in
        self.back_slot = np.array([x.slot if x.back and x.starter else -1 for _, x in players])
        slots = max(len(teams[c].rotation) for c in clubs)
        depth = max(len(teams[c].depth) for c in clubs)
        self.slot_runs = np.zeros((self.clubs, slots))
        self.slot_inn = np.zeros((self.clubs, slots))
        self.depth_runs = np.zeros((self.clubs, depth))
        for c in clubs:
            t = teams[c]
            self.slot_runs[at[c], :len(t.rotation)] = [F_runs(s, t.pen) for s in t.rotation]
            self.slot_inn[at[c], :len(t.rotation)] = [min(s.innings, FULL_GAME) for s in t.rotation]
            self.depth_runs[at[c], :len(t.depth)] = [F_runs(s, t.pen) for s in t.depth]
        self.back_gain = np.zeros(len(players))
        for i, (c, x) in enumerate(players):
            if self.back_slot[i] >= 0:
                from season.teams import Starter

                self.back_gain[i] = F_runs(Starter(**x.starter), teams[clubs[c]].pen) - self.slot_runs[c, self.back_slot[i]]
        # the starters (a slot's, or one coming back to take one): the only
        # players whose days out are kept day by day
        self.arms = np.flatnonzero([x.slot >= 0 for _, x in players])
        self.col = np.full(len(players), -1)
        self.col[self.arms] = np.arange(len(self.arms))
        # each rotation slot's starter, as a column of the starters' days (-1 none)
        self.slot_player = np.full((self.clubs, slots), -1)
        for i, (c, x) in enumerate(players):
            if x.slot >= 0 and not x.back:
                self.slot_player[c, x.slot] = self.col[i]
        # the games: each side's slot in turn and the batting side's opponent hand
        turn = np.zeros(self.clubs, dtype=int)
        self.home = np.array([at[g.home] for g in games])
        self.away = np.array([at[g.away] for g in games])
        n_rot = np.array([len(teams[c].rotation) for c in clubs])
        hand = {c: [s.hand for s in teams[c].rotation] for c in clubs}
        self.slot = np.zeros((len(games), 2), dtype=int)       # [home staff's slot, away staff's slot]
        self.vs_left = np.zeros((len(games), 2), dtype=bool)   # [home batting vs a lefty, away batting vs a lefty]
        for g, (h, a) in enumerate(zip(self.home, self.away)):
            sh, sa = turn[h] % n_rot[h], turn[a] % n_rot[a]
            self.slot[g] = (sh, sa)
            self.vs_left[g] = (hand[clubs[a]][sa] == "vL", hand[clubs[h]][sh] == "vL")
            turn[h] += 1
            turn[a] += 1
        self.weight = HAND_WEIGHT
        self.center = self._center()

    # the long-run losses, a game, the league's average club: what's centered out
    def _center(self) -> np.ndarray:
        share = np.array([self.rates.share_out(s, k) for s, k in zip(self.sides, self.prones)])
        share = np.where(self.back, 0.0, share)
        lin = np.zeros((self.clubs, 4))
        np.add.at(lin, self.club, share[:, None] * self.lin)
        sp = np.zeros(self.clubs)
        for c in range(self.clubs):
            for k, i in enumerate(self.slot_player[c]):
                if i >= 0:
                    sp[c] += share[self.arms[i]] * (self.depth_runs[c, 0] - self.slot_runs[c, k]) / self.slot_player.shape[1]
        return np.concatenate([lin.mean(axis=0), [sp.mean()]])

    def _club_days(self, sims, rng, days, now, back):
        """(linear (sims, clubs, 4, days), starters out (sims, players with
        a slot, days)) for one draw."""
        sim_i, p_i, a, b = outages(rng, sims, self.sides, self.prones, now, days, self.rates)
        width = days + 1
        cells = sims * self.clubs * 4 * width
        row = ((sim_i * self.clubs + self.club[p_i]) * 4)[:, None] + np.arange(4)[None, :]     # (intervals, 4)
        v = self.lin[p_i]
        lin = (np.bincount((row * width + a[:, None]).ravel(), v.ravel(), cells)
               - np.bincount((row * width + b[:, None]).ravel(), v.ravel(), cells))
        lin = np.cumsum(lin.reshape(sims, self.clubs, 4, width), axis=3)[..., :days].astype(np.float32)
        # one coming back adds his value once he's in: the opposite of out
        if back.any():
            base = np.zeros((self.clubs, 4))
            np.add.at(base, self.club[back], -self.lin[back])
            lin += base[None, :, :, None].astype(np.float32)
        col = self.col[p_i]
        arm = col >= 0
        cells = sims * len(self.arms) * width
        at = (sim_i[arm] * len(self.arms) + col[arm]) * width
        out = (np.bincount(at + a[arm], minlength=cells) - np.bincount(at + b[arm], minlength=cells)).astype(np.int16)
        return lin, np.cumsum(out.reshape(sims, len(self.arms), width), axis=2)[..., :days] > 0

    def draw(self, rng, sims) -> tuple:
        """(home runs change, away runs change), each (sims, games), parks
        out."""
        lin, out = self._club_days(sims, rng, self.days, self.now, self.back)
        return self._runs(lin, out, self.back, self.day)

    def _runs(self, lin, out, back, day) -> tuple:
        c = self.coef
        g = np.arange(len(self.home))
        changes = []
        for side, (bat, fld) in enumerate(((self.home, self.away), (self.away, self.home))):
            left = self.vs_left[:, side]
            off = np.where(left, lin[:, bat, 1, day], lin[:, bat, 0, day]) - np.where(
                left, self.center[1], self.center[0])
            field = lin[:, fld, 2, day] - self.center[2]
            slot = self.slot[:, 1 - side]
            inn = self.slot_inn[fld, slot]
            pen = (lin[:, fld, 3, day] - self.center[3]) * (9.0 - inn) / 9.0
            pitch = pen + self._slot_change(out, fld, slot, day, back) - self.center[4]
            changes.append(c["off"] * off + c["pitch"] * pitch + c["fielding"] * field)
        return changes[0], changes[1]

    def _slot_change(self, out, fld, slot, day, back) -> np.ndarray:
        """The fielding staff's runs a game over its slot starter's: the
        depth chart in when he's out (the k-th starter out takes the k-th
        man up), a returning starter in once he's back."""
        sims = out.shape[0]
        players = self.slot_player[fld]                        # (games, slots)
        has = players >= 0
        downs = np.where(has[None], out[:, np.maximum(players, 0), day[:, None]], False)   # (sims, games, slots)
        mine = np.take_along_axis(downs, slot[None, :, None].repeat(sims, 0), 2)[..., 0]
        before = (downs & (np.arange(players.shape[1])[None, None, :] < slot[None, :, None])).sum(axis=2)
        rank = np.minimum(before, self.depth_runs.shape[1] - 1)
        change = np.where(mine, self.depth_runs[fld[None, :], rank] - self.slot_runs[fld, slot][None, :], 0.0)
        for i in np.flatnonzero(self.back_slot >= 0):
            if not back[i]:
                continue
            hits = (self.club[i] == fld) & (self.back_slot[i] == slot)
            if hits.any():
                live = ~out[:, self.col[i], day]
                change = change + np.where(hits[None, :] & live, self.back_gain[i], 0.0)
        return change

    def spread(self, rng, sims=1000, season=180, chunk=500) -> np.ndarray:
        """What injuries alone do to each club's runs a game (for less
        against), a season from opening day (no one hurt yet, no one due
        back): (sims, clubs), centered. The part of the calibration's talent
        spread the draws now carry."""
        return np.concatenate([self._spread(rng, min(chunk, sims - lo), season) for lo in range(0, sims, chunk)])

    def _spread(self, rng, sims, season) -> np.ndarray:
        none = np.zeros(len(self.sides))
        nobody = np.zeros(len(self.sides), dtype=bool)
        lin, out = self._club_days(sims, rng, season, none, nobody)
        c = self.coef
        w = self.weight
        off = w["vR"] * (lin[:, :, 0] - self.center[0]) + w["vL"] * (lin[:, :, 1] - self.center[1])
        field = lin[:, :, 2] - self.center[2]
        pen = (lin[:, :, 3] - self.center[3]) * (9.0 - self.slot_inn.mean(axis=1))[None, :, None] / 9.0
        sp = np.zeros_like(pen)
        for cl in range(self.clubs):
            for k, i in enumerate(self.slot_player[cl]):
                if i >= 0:
                    sp[:, cl] += out[:, i] * (self.depth_runs[cl, 0] - self.slot_runs[cl, k]) / self.slot_player.shape[1]
        net = c["off"] * off - c["pitch"] * (pen + sp - self.center[4]) - c["fielding"] * field
        return net.mean(axis=2)          # (sims, clubs): runs a game, the season's average


# ------------------------------------------------------------------ CLI

def main(argv=None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", default=None)
    p.add_argument("--leagues", nargs="*", default=["wbf", "yfmlb"])
    p.add_argument("--out", default=str(ARTIFACT))
    args = p.parse_args(argv)
    entries, checks = {}, {}
    for lg in args.leagues:
        logs = read_logs(lg, args.data_dir)
        opening = opening_days(lg, args.data_dir)
        if not any(in_season(d) and d.year in opening for d, _ in logs):
            print(f"{lg}: no in-season log ({len(logs)} logs)")
            continue
        rates = fit(logs, opening, lg)
        entries[lg] = asdict(rates)
        checks[lg] = check(logs, opening, rates)
        print(f"{lg}: {rates.logs} in-season logs, {rates.players} player-logs")
        for s in SIDES:
            row = " ".join(f"{PRONE[k]} {rates.per_season(s, k):.2f}" for k in range(len(PRONE)))
            print(f"  {s} injuries a season: {row}")
            print(f"    length median {rates.median(s, NORMAL):.1f}d (Normal), sigma {rates.sigma[s]:.2f}, "
                  f"slope {rates.slope:+.2f} a Prone level; out {100 * rates.share_out(s, NORMAL):.1f}% (Normal)")
        for s, prone, n, seen, exp in checks[lg]:
            print(f"  check {s} {prone:8s} healthy {n:5d}: hurt {seen:4d}, expected {exp:6.1f}")
    for lg, (src, scale) in BORROW.items():
        if lg in args.leagues and lg not in entries and src in entries:
            entries[lg] = {"borrow": src, "scale": scale}
            print(f"{lg}: {src}'s rates x {scale}")
    Path(args.out).write_text(json.dumps({"version": 1, "leagues": entries,
                                          "checks": {lg: [list(c) for c in v] for lg, v in checks.items()}},
                                         indent=1))
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
