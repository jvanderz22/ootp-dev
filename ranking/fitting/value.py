"""Fit the value layer (ranking/value.py) and write its artifact.

    python -m ranking.fitting.value --data-dir fly_data

Everything is StatsPlus's own WAR taken apart, on MLB lines:

- hitters: WAR per batting run, per defense run, and the allowance per 600 PA
  (ranking.fitting.stats.hitter_war); the value layer uses the allowance
  averaged over the nine positions, since the fielding model's value already
  carries each position's adjustment against that average.
- pitchers: WAR per run saved against the league's ERA (FIP-based, as
  StatsPlus does) and per nine innings, for starters and relievers apart.
- full-time workloads (decided 2026-11-08): the median PA of hitters with
  502+, the median IP of relievers with 50+ games (a reliever under
  RELIEF_FULL_STAMINA gives up innings by the point, fit on the snapshot's
  relievers over its two seasons), and starters' innings per start by stamina
  (a line through MLB starters, 15+ starts, level past STARTER_FULL_STAMINA)
  times the median starts of starters with 25+.
- leverage: relief seasons' leverage index per batter faced, given out by
  talent as an optimal manager would - the best reliever in the snapshot's
  MLB bullpens (scored as the talent stage scores him, splits and all) gets
  the top of the leverage distribution, and so on down.
- calibration: the snapshot's players scored as the value stage reads them
  (before calibration), against their MLB season that year - weighted least
  squares of actual on predicted for wRC+ (linear weights against the
  league), baserunning runs per 600 PA, and each role's ERA against FIP.
  Fielding is fit within position, apart from the position adjustment:
  every MLB fielder's zone rating + framing per season at each position he
  played CALIBRATION_FIELD_INNINGS+ over the snapshot's two seasons, against
  the fielding model's runs for him there - one stretch, a level per
  position. The position adjustments aren't refit here: they come from where
  managers play regulars (ranking/fitting/fielding_talent.py, 2026-11-09).
  Then one line for every position: regulars who played their best position,
  their fielding plus position as their WAR leaves it (after batting,
  baserunning, the allowance and utility) against the calibrated runs plus the
  adjustment. The same stretch everywhere keeps each player's best position.
  Regulars only: CALIBRATION_PA,
  starters CALIBRATION_SP_IP, relievers CALIBRATION_RP_IP. Then starters'
  innings per start are refit on stamina and the starter's predicted
  strikeouts, walks and home runs per PA together.
"""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from context import default_base_dir
from ranking.fitting.datasets import season_snapshots
from ranking.fitting.hitter_talent import data_hash
from ranking.fitting.pitcher_talent import _players
from ranking.fitting.stats import (
    LEVEL_MLB, hitter_seasons, hitter_war, load_batting, load_fielding, load_pitching,
)
from ranking.hitter_talent import ARTIFACTS_DIR
from ranking.stages.talent import PitcherTalent
from ranking.value import (
    ARTIFACT, CONTROL_FLOOR, FLOOR_RAMP, ValueModel, LEVERAGE_WEIGHT, RELIEF_FULL_STAMINA, STARTER_FULL_STAMINA,
    STARTER_LOW_IP, STARTER_LOW_STAMINA, STARTER_MIN_PITCHES, STARTER_MIN_STAMINA, TWO_WAY_FLOOR, TWO_WAY_FULL, TWO_WAY_SHARE,
)
from scoring.runtime_components import runtime_components_scope

YEARS = 8                  # seasons of stats behind the WAR anatomy
QUALIFIED_PA = 502
FULL_TIME_RELIEF_GAMES = 50
FULL_TIME_STARTS = 25
STAMINA_FIT_STARTS = 15
RELIEF_MIN_IP = 30
STARTER_SHARE = 0.5
RELIEF_SHARE = 0.2
# leverage-map knots: talent percentiles among MLB relievers
LEVERAGE_KNOTS = np.linspace(0.01, 0.99, 50)
CALIBRATION_PA = 300
# a season with fewer MLB PA than this share of the one before is still being
# played: the calibration reads the season before instead (2026-11-29: WBF's
# 2122 snapshot came with 40% of a season, and 7 hitters to calibrate on)
IN_PROGRESS_SHARE = 0.8
CALIBRATION_SP_IP, CALIBRATION_RP_IP = 60, 30
CALIBRATION_FIELD_INNINGS = 400
# what sets a starter's depth beyond stamina: walks most (they drive pitches
# per inning), then home runs and strikeouts
STARTER_RATES = ("k", "bb", "hr")


def pitching_lines(stats_dir, years) -> pd.DataFrame:
    pit = load_pitching(stats_dir, years)
    p = pit[pit.level_id == LEVEL_MLB].copy()
    p["ip"] = p.outs / 3
    p["role"] = np.where(p.gs >= STARTER_SHARE * p.g, "sp", np.where(p.gs <= RELIEF_SHARE * p.g, "rp", "sw"))
    p["li_bf"] = p.li / p.bf
    return p


def pitcher_war(p) -> dict:
    """Per role: WAR per run saved (FIP against the league ERA, x IP / 9) and
    per nine innings, fit on lines of 20+ IP."""
    lg = p[["er", "outs", "hr", "bb", "k"]].sum()
    lg_ip = lg.outs / 3
    lg_era = 9 * lg.er / lg_ip
    fip_c = lg_era - (13 * lg.hr + 3 * lg.bb - 2 * lg.k) / lg_ip
    p = p[p.ip >= 20].copy()
    p["saved"] = (lg_era - ((13 * p.hr + 3 * p.bb - 2 * p.k) / p.ip + fip_c)) * p.ip / 9
    out = {"league_era": float(lg_era)}
    sp = p[p.role == "sp"]
    coef, *_ = np.linalg.lstsq(np.column_stack([sp.saved, sp.ip / 9]), sp.war, rcond=None)
    out["sp"] = {"per_run": float(coef[0]), "per_nine": float(coef[1])}
    # relievers' WAR counts part of their leverage; split it out, so per_run is
    # a run saved at average leverage and the value layer adds its own
    rp = p[p.role == "rp"]
    coef, *_ = np.linalg.lstsq(np.column_stack([rp.saved, rp.saved * (rp.li_bf - 1), rp.ip / 9]), rp.war, rcond=None)
    out["rp"] = {"per_run": float(coef[0]), "per_nine": float(coef[2]),
                 "statsplus_leverage_weight": float(coef[1] / coef[0])}
    return out


def relief_per_stamina(seasons, full) -> float:
    """Innings a full-time reliever gives up per point of stamina under
    RELIEF_FULL_STAMINA, from the `full` workload: least squares through it,
    on relievers who never started."""
    low = seasons[(seasons.gs == 0) & (seasons.g >= FULL_TIME_RELIEF_GAMES) & (seasons.STM < RELIEF_FULL_STAMINA)]
    short = RELIEF_FULL_STAMINA - low.STM
    return max(float((short * (full - low.ip)).sum() / (short ** 2).sum()), 0.0)


def workloads(bat, p, snapshot_path) -> dict:
    hitters = bat[bat.level_id == LEVEL_MLB].groupby(["player_id", "year"]).pa.sum()
    seasons = p.groupby(["player_id", "year"]).agg(g=("g", "sum"), gs=("gs", "sum"), ip=("ip", "sum")).reset_index()
    relief = seasons[(seasons.gs <= RELIEF_SHARE * seasons.g) & (seasons.g >= FULL_TIME_RELIEF_GAMES)]
    snap = pd.read_csv(snapshot_path, low_memory=False, usecols=["ID", "STM"]).rename(columns={"ID": "player_id"})
    snap["STM"] = pd.to_numeric(snap.STM, errors="coerce")
    starts = seasons[(seasons.gs >= STAMINA_FIT_STARTS) & (seasons.gs >= 0.8 * seasons.g)].merge(snap, on="player_id")
    starts = starts.dropna(subset=["STM"])
    starts = starts[starts.year >= starts.year.max() - 1]   # the snapshot's stamina, its seasons
    slope, intercept = np.polyfit(starts.STM.clip(upper=STARTER_FULL_STAMINA), starts.ip / starts.gs, 1, w=starts.gs)
    recent = seasons[seasons.year >= starts.year.max() - 1].merge(snap, on="player_id").dropna(subset=["STM"])
    full = float(relief.ip.median())
    return {
        "hitter_pa": float(hitters[hitters >= QUALIFIED_PA].median()),
        "reliever_ip": full,
        "reliever_ip_per_stamina": round(relief_per_stamina(recent, full), 4),
        "starts": float(seasons[seasons.gs >= FULL_TIME_STARTS].gs.median()),
        "ip_per_start": {"intercept": round(float(intercept), 4), "per_stamina": round(float(slope), 5)},
        "stamina_fit_starters": int(len(starts)),
    }


def leverage_map(p, snapshot_path, league=None) -> dict:
    """{"runs_index": [...], "leverage": [...]}: a reliever's runs allowed index
    (as a reliever) -> the leverage he'd pitch at, by matching his talent
    percentile among the snapshot's MLB relievers to the same percentile of
    relief seasons' leverage (batters-faced weighted)."""
    relief = p[(p.role == "rp") & (p.ip >= RELIEF_MIN_IP)].sort_values("li_bf")
    cum = np.cumsum(relief.bf.to_numpy()) / relief.bf.sum()
    leverage = np.interp(LEVERAGE_KNOTS, cum, relief.li_bf.to_numpy())
    snap = pd.read_csv(snapshot_path, low_memory=False, usecols=["ID", "POS", "Lev"]).rename(columns={"ID": "player_id"})
    pen = snap[(snap.Lev == "MLB") & snap.POS.isin(["RP", "CL"])].player_id
    with runtime_components_scope():
        scored = PitcherTalent(SimpleNamespace(ratings="overall"), league=league).score(_players(snapshot_path, pen))
    index = np.array([f.rp_index for f in scored if f is not None])
    # the best reliever (lowest index) is the top percentile
    talent = np.quantile(index, 1 - LEVERAGE_KNOTS)
    order = np.argsort(talent)
    return {"runs_index": np.round(talent[order], 2).tolist(), "leverage": np.round(leverage[order], 3).tolist(),
            "relievers": int(len(index)), "relief_seasons": int(len(relief))}


def _wls(x, y, w) -> list:
    """[a, b] of y = a + b x, weighted."""
    x, y, w = (np.asarray(v, dtype=float) for v in (x, y, w))
    design = np.column_stack([np.ones_like(x), x]) * np.sqrt(w)[:, None]
    a, b = np.linalg.lstsq(design, y * np.sqrt(w), rcond=None)[0]
    return [round(float(a), 4), round(float(b), 4)]


def _reads(model, snapshot_path, player_ids, league=None) -> dict:
    """{player_id: (hitter reads, pitcher reads)} as the current-ratings
    value stage reads them, before calibration."""
    from ranking.profiles import CURRENT
    from ranking.stages.talent import Talent
    from ranking.stages.value import Value
    from ranking.state import PlayerState

    players = _players(snapshot_path, player_ids)
    stage = Talent(CURRENT, league)
    value_stage = Value(CURRENT, model=model, league=league)
    with runtime_components_scope():
        states = [PlayerState(p) for p in players]
        stage.run(states, CURRENT)
        return {int(s.player.id): (value_stage.hitter_reads(s), value_stage.pitcher_reads(s)) for s in states}


def fielding_calibration(stats_dir, snapshot_path, season, league=None) -> dict:
    """{"per_run", "by_position"}: MLB fielders' runs at each position they
    played CALIBRATION_FIELD_INNINGS+ (zone rating + framing per season, the
    snapshot's seasons) against the fielding model's runs for them there -
    one stretch for all positions, a level per position."""
    from ranking import fielding_talent

    field = load_fielding(stats_dir, range(season - 1, season + 1))
    field = field[field.level_id == LEVEL_MLB].groupby(["player_id", "position"]).agg(
        ip=("ip", "sum"), runs=("runs", "sum")).reset_index()
    snap = pd.read_csv(snapshot_path, low_memory=False, usecols=["ID"]).rename(columns={"ID": "player_id"})
    field = field[(field.ip >= CALIBRATION_FIELD_INNINGS) & field.player_id.isin(snap.player_id)].copy()
    ids = sorted(set(field.player_id))
    players = _players(snapshot_path, ids)
    predicted = fielding_talent.load(league=league).runs(fielding_talent.ratings_of(players))
    row = {int(p.id): i for i, p in enumerate(players)}
    field["predicted"] = [float(predicted[pos][row[pid]]) for pid, pos in zip(field.player_id, field.position)]
    field["actual"] = field.runs / field.ip * fielding_talent.SEASON_INNINGS
    positions = list(fielding_talent.POSITIONS)
    w = np.sqrt(field.ip.to_numpy(float))
    design = np.column_stack([field.predicted] + [(field.position == p).astype(float) for p in positions])
    coef = np.linalg.lstsq(design * w[:, None], field.actual.to_numpy(float) * w, rcond=None)[0]
    return {"per_run": round(float(coef[0]), 4),
            "by_position": {p: round(float(c), 3) for p, c in zip(positions, coef[1:])},
            "fielders": int(len(field))}


def fielding_value(model, fielding, hitters, hit, stats_dir, season, league=None) -> list:
    """[a, b]: what regulars who played their best position most were worth
    for fielding and the position - what their WAR leaves after batting,
    baserunning, the allowance and the utility line, in defense runs a full
    season - against the calibrated runs plus the position's adjustment. One
    line for every position (2026-11-09): the same stretch everywhere keeps
    each player's best position, while StatsPlus's WAR spreads fielding and
    position ~0.76x as wide as the usage-based adjustments do."""
    from ranking import fielding_talent

    adjustment = fielding_talent.load(league=league).position_adjustment
    field = load_fielding(stats_dir, [season])
    field = field[field.level_id == LEVEL_MLB].sort_values("ip").groupby("player_id").tail(1)
    played = dict(zip(field.player_id, field.position))
    h, per_run, per_defense = model.hitter, model.hitter["per_batting_run"], model.hitter["per_defense_run"]
    full = model.hitter_pa / hitters.pa
    actual = (hitters.war - per_run * hitters.batting - per_defense * hitters.baserunning) * full
    actual = (actual - h["allowance_600"] * model.hitter_pa / 600) / per_defense
    runs = fielding["per_run"] * hit.fielding + hit.position.map(fielding["by_position"])
    predicted = runs + hit.position.map(adjustment)
    own = hitters.player_id.map(played) == hit.position
    return _wls(predicted[own], (actual - hit.utility / per_defense)[own], hitters.pa[own])


def calibration(model, stats_dir, snapshot_path, season, lines, league=None) -> tuple:
    """(calibration, starters' innings per start on stamina and his rates,
    report): see the module docstring."""
    hitters = hitter_seasons(stats_dir, range(season - YEARS + 1, season + 1))
    hitters = hitters[(hitters.year == season) & (hitters.pa >= CALIBRATION_PA)].copy()
    snap = pd.read_csv(snapshot_path, low_memory=False, usecols=["ID", "POS", "STM"]).rename(columns={"ID": "player_id"})
    hitters = hitters[hitters.player_id.isin(snap[~snap.POS.isin(["SP", "RP", "CL"])].player_id)]
    season_lines = lines[lines.year == season]
    pitchers = season_lines.groupby(["player_id", "role"]).agg(
        ip=("ip", "sum"), hr=("hr", "sum"), bb=("bb", "sum"), k=("k", "sum")).reset_index()
    ids = set(hitters.player_id) | set(pitchers.player_id) | set(lines[lines.year >= season - 1].player_id)
    reads = _reads(model, snapshot_path, ids, league)

    hitters = hitters[hitters.player_id.map(lambda i: i in reads and reads[i][0] is not None)]
    hit = pd.DataFrame([reads[i][0] for i in hitters.player_id], index=hitters.index)
    actual_wrc = 100 * hitters.lw / hitters.pa / hitters.league
    out = {
        "wrc_plus": _wls(hit.wrc, actual_wrc, hitters.pa),
        "fielding": fielding_calibration(stats_dir, snapshot_path, season, league),
        "baserunning": _wls(hit.baserunning, hitters.baserunning / hitters.pa * 600, hitters.pa),
        "era": {},
    }
    out["fielding"]["value"] = fielding_value(model, out["fielding"], hitters, hit, stats_dir, season, league)
    lg = season_lines[["er", "outs", "hr", "bb", "k"]].sum()
    lg_ip = lg.outs / 3
    fip_c = 9 * lg.er / lg_ip - (13 * lg.hr + 3 * lg.bb - 2 * lg.k) / lg_ip
    report = {"hitters": len(hitters)}
    for role, min_ip in (("sp", CALIBRATION_SP_IP), ("rp", CALIBRATION_RP_IP)):
        g = pitchers[(pitchers.role == role) & (pitchers.ip >= min_ip)
                     & pitchers.player_id.map(lambda i: i in reads and reads[i][1] is not None)]
        predicted = [reads[i][1][role] for i in g.player_id]
        fip = (13 * g.hr + 3 * g.bb - 2 * g.k) / g.ip + fip_c
        out["era"][role] = _wls(predicted, fip, g.ip)
        report[role] = len(g)

    # starters' depth: stamina and how efficient he is, the snapshot's seasons
    seasons = lines[lines.year >= season - 1].groupby(["player_id", "year"]).agg(
        g=("g", "sum"), gs=("gs", "sum"), ip=("ip", "sum")).reset_index()
    starts = seasons[(seasons.gs >= STAMINA_FIT_STARTS) & (seasons.gs >= 0.8 * seasons.g)]
    starts = starts[starts.player_id.map(lambda i: i in reads and reads[i][1] is not None)]
    starts = starts.merge(snap[["player_id", "STM"]], on="player_id")
    starts["STM"] = pd.to_numeric(starts.STM, errors="coerce")
    starts = starts.dropna(subset=["STM"])
    rates = pd.DataFrame([reads[i][1]["rates"] for i in starts.player_id], index=starts.index)[list(STARTER_RATES)]
    rates_at = {e: round(float(np.average(rates[e], weights=starts.gs)), 5) for e in STARTER_RATES}
    w = np.sqrt(starts.gs.to_numpy(float))
    design = np.column_stack([np.ones(len(starts)), starts.STM.clip(upper=STARTER_FULL_STAMINA),
                              *(rates[e] - rates_at[e] for e in STARTER_RATES)])
    coef = np.linalg.lstsq(design * w[:, None], (starts.ip / starts.gs).to_numpy(float) * w, rcond=None)[0]
    ip_per_start = {"intercept": round(float(coef[0]), 4), "per_stamina": round(float(coef[1]), 5),
                    "per_rate": {e: round(float(c), 3) for e, c in zip(STARTER_RATES, coef[2:])},
                    "rates_at": rates_at}
    report["starters"] = len(starts)
    return out, ip_per_start, report


def calibration_season(stats_dir, snapshot_season) -> int:
    """The snapshot's season, or the one before while it's still in progress.
    A season-start archive's ratings are the ones the season before ended on."""
    bat = load_batting(stats_dir, [snapshot_season - 1, snapshot_season])
    pa = bat[bat.level_id == LEVEL_MLB].groupby("year").pa.sum()
    if pa.get(snapshot_season, 0) < IN_PROGRESS_SHARE * pa.get(snapshot_season - 1, 0):
        print(f"{snapshot_season} is in progress ({int(pa.get(snapshot_season, 0))} MLB PA against "
              f"{int(pa.get(snapshot_season - 1, 0))}): calibrating on {snapshot_season - 1}")
        return snapshot_season - 1
    return snapshot_season


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--league", default="yfmlb")
    p.add_argument("--data-dir", help="a DATA_DIR copy, e.g. fly_data (default: the app's)")
    p.add_argument("--out", default=str(ARTIFACTS_DIR / f"{ARTIFACT}.json"))
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)

    base = Path(args.data_dir) if args.data_dir else default_base_dir()
    stats_dir = base / "league_stats" / args.league
    snapshots = season_snapshots(base / "league_snapshots" / args.league)
    if not snapshots:
        sys.exit("No ratings snapshot: archive one first.")
    snapshot = snapshots[max(snapshots)]
    latest = max(int(f.stem) for f in (stats_dir / "bat").glob("*.csv"))
    years = range(latest - YEARS + 1, latest + 1)

    hitters = hitter_war(stats_dir, years)
    lines = pitching_lines(stats_dir, years)
    pitchers = pitcher_war(lines)
    work = workloads(load_batting(stats_dir, years), lines, snapshot)
    leverage = leverage_map(lines, snapshot, args.league)
    allowance = float(np.mean(list(hitters["allowance_600"].values())))
    # (calibration below)

    artifact = {
        "version": ARTIFACT,
        "hitter": {"per_batting_run": round(hitters["per_batting_run"], 5),
                   "per_defense_run": round(hitters["per_defense_run"], 5),
                   "allowance_600": round(allowance, 4)},
        "pitcher": {"league_era": round(pitchers["league_era"], 4),
                    **{role: {k: round(v, 5) for k, v in pitchers[role].items()} for role in ("sp", "rp")}},
        "workloads": work,
        "leverage": leverage,
    }
    # the league's own talent models where it has them (ranking/artifacts.py)
    season = calibration_season(stats_dir, max(snapshots))
    fit, ip_per_start, counts = calibration(ValueModel(artifact), stats_dir, snapshot, season, lines,
                                            args.league)
    artifact["calibration"] = fit
    artifact["workloads"]["ip_per_start"] = ip_per_start
    ips = artifact["workloads"]["ip_per_start"]
    print(f"calibration (actual = a + b x predicted; {counts}): {json.dumps(fit)}")
    print(json.dumps({k: v for k, v in artifact.items() if k != "leverage"}, indent=1))
    print("starter IP by stamina, league-typical rates:",
          {s: round(ValueModel(artifact).starter_innings(s, STARTER_MIN_PITCHES)) for s in (35, 40, 50, 60, 70, 80)},
          f"per rate {ips['per_rate']} at {ips['rates_at']}")
    print("reliever IP by stamina:", {s: round(ValueModel(artifact).reliever_innings(s)) for s in (20, 25, 30, 35, 40)})
    print("leverage by reliever runs index:", {round(i): round(l, 2) for i, l in
                                               zip(leverage["runs_index"][::7], leverage["leverage"][::7])})
    artifact["meta"] = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "league": args.league,
        "stat_years": [years.start, years.stop - 1],
        "snapshot_season": max(snapshots),
        "calibration_season": season,
        "data_hash": data_hash({max(snapshots): snapshot}, stats_dir, years, kinds=("bat", "pitch", "field")),
        "judgment": {"leverage_weight": LEVERAGE_WEIGHT, "two_way_share": TWO_WAY_SHARE,
                     "two_way_ramp_war": [TWO_WAY_FLOOR, TWO_WAY_FULL],
                     "starter_min_stamina": STARTER_MIN_STAMINA, "starter_min_pitches": STARTER_MIN_PITCHES,
                     "starter_full_stamina": STARTER_FULL_STAMINA,
                     "starter_low_stamina": [STARTER_LOW_STAMINA, STARTER_LOW_IP],
                     "relief_full_stamina": RELIEF_FULL_STAMINA,
                     "control_floor": [CONTROL_FLOOR, FLOOR_RAMP]},
    }
    if args.dry_run:
        return
    Path(args.out).write_text(json.dumps(artifact, indent=1) + "\n")
    print(f"\nwrote {args.out}")


if __name__ == "__main__":
    main()
