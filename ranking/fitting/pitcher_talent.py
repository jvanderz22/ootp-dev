"""Fit the pitcher talent model (ranking/pitcher_talent.py) and write its artifact.

    python -m ranking.fitting.pitcher_talent --data-dir fly_data

Each component rate is fit on every level at once with a level and a role
(starter / reliever) term (see ranking/fitting/components.py), weighted by its
denominator; the artifact keeps its MLB table for each role. `hr` and `hit`
are fit a second time on Movement, for classes exported without HRA / PBABIP.

Displayed Stuff is for the listed role (see ranking/pitcher_talent.py). The
role shift is fit from two exports of one org's pitchers, all set to SP and
all set to RP (`role_reference/all_starters.html`, `all_relievers.html` under
the data dir): reliever Stuff minus starter Stuff on the best four pitch
grades, current and potential each on their own grades. Its margin, taken off
on top when a reliever is scored as a starter, is the ROLE_SHIFT_MARGIN
quantile of what the formula misses (you'd rather take too much Stuff away
than too little, 2026-11-08). Before the rates are fit, each line's Stuff is
moved into the role he pitched (central shift, no margin).

The platoon mix - the share of left-handed batters each role and throwing
hand faces - is read off MLB lines' vs-L / vs-R batters faced; it blends a
pitcher's split scores (ranking/pitcher_talent.py). The throwing hand is the
latest snapshot's.

The split predictor - a pitcher's relief split (how much better he is against
same-handed batters, in runs index) from his hand, arm slot and pitch mix - is
a ridge fit on the latest snapshot's pitchers who have splits, scored as the
talent stage scores them; it stands in where there are no splits (potential
ratings, draft classes).

Where a table goes flat at the top because the data run out (few pitchers
rate that high), it's continued at the slope of the TAIL_LOOKBACK points
below, in logit (decided 2026-11-08): the fit had HR per contact flat from HRA
68, so Andy Spinner's 80 earned nothing past a 68; continued, HRA 80 gives
0.025 against his actual 0.024. Pitchers only - the hitter tables keep rising
on their own, and continuing theirs overshot.

Past the last rating with SUPPORT_BF batters faced at or above it (all
levels), a table keeps TAIL_KEEP of any further gain, in logit (decided
2026-12-30): the trees split on as little as 100 BF, so a handful of
pitchers set the top. Movement 70+ was 4 seasons (all Stuff 55+), yet it
took a Stuff 40 / Movement 80 draft arm (yfmlb 2043's Rivers) to a 3.30 ERA;
MLB Stuff 75-80 struck out .325 against the table's .346 (19 seasons). An 80
should still beat a 70 - a potential 80 is likelier to land at 70 - so the
gain is halved, not dropped. By the data the edges sit at Stuff and Control
75, HRA 70, Movement and PBABIP 65.

PBABIP's effect is kept at PBABIP_KEEP of what the fit finds (decided
2026-11-08): MLB BABIP spread is about what luck alone gives, so the stats
can't size it, and you judge it to matter little. The `hit` tables (and the
Movement `hit` tables, which carry the same effect) are shrunk toward the MLB
average.

The report: cross-validated (folds grouped by player), the spearman of the
predicted runs allowed with the actual line inside each level and role - both
runs from the line's own events, and runs actually charged; then the rules
suite and the hypotheses.
"""
import argparse
import csv
import gzip
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import spearmanr
from sklearn.linear_model import RidgeCV
from sklearn.model_selection import GroupKFold, KFold, cross_val_predict

from context import default_base_dir
from ranking.fitting.components import PARAMS, Rate
from ranking.fitting import ootp_export, rules
from ranking.fitting.datasets import (
    PITCH_COLUMNS, STARTER_SHARE, pitcher_rows, read_pitchers, season_snapshots,
)
from ranking.fitting.hitter_talent import data_hash
from ranking.fitting.stats import (
    LEVEL_MLB, extra_base_shares, fit_linear_weights, load_batting, mlb_era, mlb_events_per_pa,
    mlb_runs_per_pa, pitching_bf_by_side,
)
from ranking.hitter_talent import ARTIFACTS_DIR, HIGH, LOW, outcomes, runs_per_pa
from ranking.pitcher_talent import (
    ARTIFACT, COMPONENTS, MOVEMENT_COMPONENTS, ROLES, SHIFT_PITCHES, SPLIT_FEATURES, PitcherTalent, era_from,
    split_features, top_pitches,
)

# component -> (numerator, denominator, direction of its rating)
TARGETS = {
    "k": ("k", "bf", 1),
    "bb": ("bb", "bf", -1),
    "hr": ("hr", "contact", -1),
    "hit": ("hits_in_play", "in_play", -1),
}
ROLE_SP = {"sp": 1, "rp": 0}
# component -> {a rating that shares trees with its own: its direction}
# (2026-12-20). Control adds strikeouts on top of Stuff (logit +0.035 per 10
# Control against Stuff's 0.20, pooled over every level, no Stuff x Control
# interaction); without it the model was too kind to wild arms and too hard
# on precise ones, about 0.12 runs per 38 BF per 10 Control at every level
JOINT = {
    "k": {"control": 1},
}
# (component, joint rating) -> the share of its fitted logit shifts kept
JOINT_SCALE = {}
TERMS = ["level_id", "sp"]
FOLDS = 5
# the share of the fitted PBABIP -> hits-in-play effect that is kept
PBABIP_KEEP = 1 / 3
TAIL_LOOKBACK = 15
# the batters faced at or above a rating for a table to be read in full there,
# and the share of its gain past that kept
SUPPORT_BF, TAIL_KEEP = 5000, 0.5
ROLE_SHIFT_MARGIN = 0.75
# side -> (Stuff column, pitch grade columns) in an OOTP export
ROLE_SHIFT_SIDES = {
    "overall": ("STU", PITCH_COLUMNS),
    "potential": ("STU P", tuple(f"{c}P" for c in PITCH_COLUMNS)),
}
REPORT_MIN_BF = 150


def _tables(rows, components, joint=None, scale=None) -> tuple:
    """({role: {component: its MLB rate at every rating, the joint ratings at
    50}}, {role: {component: {rating: [[logit shift at (own, joint) in steps
    of 5]]}}}) with `joint` ({component: {rating: direction}}) fit with the
    component's own rating and kept at `scale`'s share."""
    joint, scale = joint or {}, JOINT_SCALE if scale is None else scale
    out, grids = {role: {} for role in ROLES}, {role: {} for role in ROLES}
    for name, rating in components.items():
        num, den, sign = TARGETS[name]
        rate = Rate(rows, rating, num, den, sign, TERMS, joint.get(name))
        for role in ROLES:
            at = dict(level_id=LEVEL_MLB, sp=ROLE_SP[role])
            out[role][name] = rate.table(**at)
            if rate.joint:
                grids[role][name] = {other: (np.asarray(g) * scale.get((name, other), 1.0)).round(5).tolist()
                                     for other, g in rate.joint_grids(**at).items()}
    return out, grids


def fit_role_shift(reference_dir) -> dict:
    """{side: {"coef", "margin", "pitchers", "rmse"}} from the all-SP and
    all-RP exports of the same pitchers."""
    starters = ootp_export.read(Path(reference_dir) / "all_starters.html")
    relievers = ootp_export.read(Path(reference_dir) / "all_relievers.html")
    pairs = starters.merge(relievers, on="ID", suffixes=("", "_rp"))
    out = {}
    for side, (stuff, grades) in ROLE_SHIFT_SIDES.items():
        values = pairs[list(grades)].apply(pd.to_numeric, errors="coerce").fillna(0).to_numpy()
        top = np.array([top_pitches(g) for g in values], dtype=float)
        shift = pd.to_numeric(pairs[f"{stuff}_rp"], errors="coerce") - pd.to_numeric(pairs[stuff], errors="coerce")
        ok = shift.notna().to_numpy() & (top[:, 0] > 0)
        design = np.column_stack([np.ones(ok.sum()), top[ok]])
        coef, *_ = np.linalg.lstsq(design, shift[ok].to_numpy(float), rcond=None)
        missed = shift[ok].to_numpy(float) - design @ coef
        out[side] = {
            "coef": np.round(coef, 4).tolist(),
            "margin": round(float(np.quantile(missed, ROLE_SHIFT_MARGIN)), 2),
            "pitchers": int(ok.sum()),
            "rmse": round(float(np.sqrt(np.mean(missed ** 2))), 2),
        }
    return out


def platoon_mix(stats_dir, years, snapshot_path) -> dict:
    """{role: {"R" | "L": share of batters faced who bat left}} over MLB lines."""
    lines = pitching_bf_by_side(stats_dir, years)
    lines = lines[lines.level_id == LEVEL_MLB]
    hands = pd.read_csv(snapshot_path, low_memory=False, usecols=["ID", "T"])
    hands = hands.assign(throws=hands["T"].astype(str).str[:1].str.upper()).rename(columns={"ID": "player_id"})
    lines = lines.merge(hands[["player_id", "throws"]], on="player_id")
    lines["role"] = np.where(lines.gs >= STARTER_SHARE * lines.g, "sp", "rp")
    out = {}
    for role in ROLES:
        out[role] = {}
        for hand in ("R", "L"):
            group = lines[(lines.role == role) & (lines.throws == hand)]
            out[role][hand] = round(float(group.bf_l.sum() / (group.bf_l.sum() + group.bf_r.sum())), 4)
    return out


def in_line_role(rows, role_shift) -> pd.DataFrame:
    """Rows with Stuff moved into the role each line was pitched in."""
    coef = np.asarray(role_shift["overall"]["coef"])
    shift = np.maximum(coef[0] + rows[[f"p{i + 1}" for i in range(SHIFT_PITCHES)]].to_numpy(float) @ coef[1:], 0)
    stuff = rows.stuff + np.where((rows.sp == 1) & (rows.listed_sp == 0), -shift, 0)
    stuff = stuff + np.where((rows.sp == 0) & (rows.listed_sp == 1), shift, 0)
    return rows.assign(stuff=np.rint(stuff).astype(int))


def fit_tables(rows, joint=JOINT, scale=None) -> dict:
    tables, grids = _tables(rows, COMPONENTS, joint, scale)
    out = {
        "tables": tables,
        "movement_tables": _tables(rows, MOVEMENT_COMPONENTS)[0],
    }
    if any(grids.values()):
        out["joint"] = grids
    mlb = rows[(rows.level_id == LEVEL_MLB) & (rows.in_play > 0)]
    for key, rating in (("tables", COMPONENTS["hit"]), ("movement_tables", MOVEMENT_COMPONENTS["hit"])):
        for role in ROLES:
            out[key][role]["hit"] = shrink(out[key][role]["hit"], mlb[rating], mlb.in_play)
    for key, components in (("tables", COMPONENTS), ("movement_tables", MOVEMENT_COMPONENTS)):
        for role in ROLES:
            out[key][role] = {
                name: temper_tail(extend_tail(t), support_edge(rows[components[name]], rows.bf))
                for name, t in out[key][role].items()
            }
    return out


def support_edge(ratings, weights, support=SUPPORT_BF) -> int:
    """The highest rating with `support` of `weights` at or above it (LOW
    when none has)."""
    r, w = np.asarray(ratings, dtype=float), np.asarray(weights, dtype=float)
    return next((g for g in range(HIGH, LOW, -1) if w[r >= g].sum() >= support), LOW)


def temper_tail(table, edge, keep=TAIL_KEEP) -> list:
    """`table` keeping `keep` of its logit change past rating `edge`."""
    t = np.asarray(table, dtype=float).copy()
    i = edge - LOW
    if i >= len(t) - 1:
        return t.round(5).tolist()
    logit = np.log(t / (1 - t))
    logit[i + 1:] = logit[i] + keep * (logit[i + 1:] - logit[i])
    return (1 / (1 + np.exp(-logit))).round(5).tolist()


def extend_tail(table, lookback=TAIL_LOOKBACK) -> list:
    """`table` with a flat top (the data ran out) continued at the logit slope
    of the `lookback` ratings below where it went flat."""
    t = np.asarray(table, dtype=float).copy()
    flat = len(t) - 1
    while flat > 0 and abs(t[flat] - t[flat - 1]) < 1e-9:
        flat -= 1
    if flat == len(t) - 1 or flat < lookback:
        return t.round(5).tolist()
    logit = np.log(t / (1 - t))
    slope = (logit[flat] - logit[flat - lookback]) / lookback
    steps = np.arange(1, len(t) - flat)
    t[flat + 1:] = 1 / (1 + np.exp(-(logit[flat] + slope * steps)))
    return t.round(5).tolist()


def shrink(table, ratings, weights, keep=PBABIP_KEEP) -> list:
    """`table` pulled toward its average over the MLB rows, keeping `keep` of
    each rating's distance from it."""
    table = np.asarray(table)
    centre = np.average(table[np.clip(ratings.to_numpy(int), LOW, HIGH) - LOW], weights=weights)
    return (centre + keep * (table - centre)).round(5).tolist()


def predict_rows(model: PitcherTalent, rows) -> np.ndarray:
    """Runs allowed per BF for each row in its own role."""
    out = np.zeros(len(rows))
    ratings = {r: rows[r].to_numpy() for r in COMPONENTS.values()}
    for role in ROLES:
        mask = (rows.sp == ROLE_SP[role]).to_numpy()
        if mask.any():
            out[mask] = model.runs_index({r: v[mask] for r, v in ratings.items()}, role)
    return out * model.mlb_runs_per_pa / 100


def line_runs(rows, artifact) -> np.ndarray:
    """Runs per BF from a line's own events, its hits split at the MLB rate."""
    w, xbh, triples = artifact["linear_weights"], artifact["extra_base_share"], artifact["triple_share"]
    extra = rows.hits_in_play * xbh
    runs = (
        (rows.hits_in_play - extra) * w["single"]
        + extra * ((1 - triples) * w["double"] + triples * w["triple"])
        + rows.hr * w["hr"] + rows.bb * w["bb"] + rows.k * w["k"]
        + (rows.in_play - rows.hits_in_play) * w["out"]
    )
    return (runs / rows.bf).to_numpy()


def _players(snapshot_path, player_ids):
    from models.game_players import GamePlayer

    wanted = {str(i) for i in player_ids}
    opener = gzip.open if str(snapshot_path).endswith(".gz") else open
    with opener(snapshot_path, "rt", newline="") as f:
        return [GamePlayer(r) for r in csv.DictReader(f) if r["ID"] in wanted]


SPLIT_ALPHAS = np.logspace(-2, 4, 25)


def split_gap(model: PitcherTalent, snapshot_path) -> dict:
    """The split predictor: a ridge fit of each snapshot pitcher's relief split
    (from his vL / vR ratings, as the talent stage scores it) on
    `split_features`, with its cross-validated R2."""
    from ranking.profiles import CURRENT
    from ranking.ratings import RatingsView
    from ranking.stages.talent import PitcherTalent as Stage
    from scoring.runtime_components import runtime_components_scope

    pitchers = read_pitchers(snapshot_path)
    players = _players(snapshot_path, pitchers.player_id)
    view = RatingsView("overall")
    with runtime_components_scope():
        scored = Stage(CURRENT, model=model).score(players)
    x, y = [], []
    for p, f in zip(players, scored):
        if f is not None and f.platoon:
            x.append(split_features(view.throws(p), view.arm_slot(p), view.pitch_mix(p)))
            y.append(f.rp_split)
    x, y = np.asarray(x, dtype=float), np.asarray(y)
    oof = cross_val_predict(RidgeCV(alphas=SPLIT_ALPHAS), x, y, cv=KFold(FOLDS, shuffle=True, random_state=0))
    fit = RidgeCV(alphas=SPLIT_ALPHAS).fit(x, y)
    return {
        "features": list(SPLIT_FEATURES),
        "intercept": round(float(fit.intercept_), 4),
        "coef": [round(float(c), 4) for c in fit.coef_],
        "alpha": round(float(fit.alpha_), 3),
        "pitchers": len(y),
        "cv_r2": round(float(1 - ((y - oof) ** 2).sum() / ((y - y.mean()) ** 2).sum()), 3),
        "split_percentiles": {q: round(float(np.percentile(np.abs(y), q)), 1) for q in (50, 75, 90, 95, 99)},
    }


def report(rows, artifact_base) -> dict:
    """Cross-validated, inside each level and role."""
    oof = np.zeros(len(rows))
    for train, test in GroupKFold(FOLDS).split(rows, groups=rows.player_id):
        model = PitcherTalent({**artifact_base, **fit_tables(rows.iloc[train])})
        oof[test] = predict_rows(model, rows.iloc[test])
    rows = rows.assign(predicted=oof, line=line_runs(rows, artifact_base), charged=rows.r / rows.bf)
    out = {}
    for (level, sp), group in rows[rows.bf >= REPORT_MIN_BF].groupby(["level_id", "sp"]):
        if len(group) < 40:
            continue

        def rho(score, actual):
            # higher score = fewer runs
            return round(float(spearmanr(score, -group[actual]).correlation), 3)

        out[f"{int(level)} {'SP' if sp else 'RP'}"] = {
            "rows": len(group),
            "fitted": [rho(-group.predicted, "line"), rho(-group.predicted, "charged")],
        }
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--league", default="yfmlb")
    p.add_argument("--data-dir", help="a DATA_DIR copy, e.g. fly_data (default: the app's)")
    p.add_argument("--snapshot", action="append", default=[], metavar="SEASON=PATH",
                   help="a ratings snapshot for SEASON, on top of the archived ones")
    p.add_argument("--role-reference", help="the all-SP / all-RP exports (default: <data dir>/role_reference)")
    p.add_argument("--out", default=str(ARTIFACTS_DIR / f"{ARTIFACT}.json"))
    p.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    args = p.parse_args(argv)

    base = Path(args.data_dir) if args.data_dir else default_base_dir()
    stats_dir = base / "league_stats" / args.league
    extra = dict(s.split("=", 1) for s in args.snapshot)
    snapshots = season_snapshots(base / "league_snapshots" / args.league, extra)
    if not snapshots:
        sys.exit("No ratings snapshot with BABIP: archive one, or pass --snapshot SEASON=PATH.")
    stat_years = sorted(int(f.stem) for f in (stats_dir / "bat").glob("*.csv"))

    bat = load_batting(stats_dir, stat_years)
    weights = fit_linear_weights(bat)
    latest = max(snapshots)
    extra_base, triples = extra_base_shares(bat, snapshots)
    reference = Path(args.role_reference) if args.role_reference else base / "role_reference"
    if not (reference / "all_starters.html").exists():
        sys.exit(f"No role exports under {reference}: save the all-SP / all-RP player lists there.")
    role_shift = fit_role_shift(reference)
    for side, f in role_shift.items():
        print(f"role shift ({side}, {f['pitchers']} pitchers): {f['coef']}, rmse {f['rmse']},"
              f" margin {f['margin']:+.2f} as a starter")
    mix = platoon_mix(stats_dir, stat_years, snapshots[latest])
    print("share of batters faced who bat left:", mix)
    rows = pitcher_rows(snapshots, stats_dir)
    moved = ((rows.sp == 1) != (rows.listed_sp == 1)).sum()
    rows = in_line_role(rows, role_shift)
    print(f"{moved} of {len(rows)} lines pitched outside the listed role; Stuff moved into it")
    artifact_base = {
        "version": ARTIFACT,
        "linear_weights": {k: round(v, 4) for k, v in weights.items()},
        "extra_base_share": round(extra_base, 4),
        "triple_share": round(triples, 4),
        "mlb_runs_per_pa": round(mlb_runs_per_pa(bat, weights, latest), 5),
        # the MLB average line's raw runs per nine -> the league's actual ERA
        "role_shift": role_shift,
        "platoon_mix": mix,
        "era_scale": round(
            mlb_era(stats_dir, latest) / era_from(mlb_events_per_pa(bat, latest), weights, 1.0), 5
        ),
    }
    print(f"{len(rows)} rows from seasons {sorted(rows.year.unique())}; snapshots {sorted(snapshots)}")

    cv = report(rows, artifact_base)
    print(f"\ncross-validated spearman with runs allowed per BF (from the line's events | charged),"
          f" rows with {REPORT_MIN_BF}+ BF:")
    print("  level role  rows   fitted")
    for key, r in cv.items():
        print(f"  {key:>10} {r['rows']:>5}   {r['fitted'][0]:.3f} | {r['fitted'][1]:.3f}")

    artifact = {**artifact_base, **fit_tables(rows)}
    artifact["split_gap"] = split_gap(PitcherTalent(artifact), snapshots[latest])
    split = artifact["split_gap"]
    print(f"\nsplit predictor ({split['pitchers']} pitchers with splits): cross-validated R2 {split['cv_r2']},"
          f" |split| percentiles {split['split_percentiles']}")
    model = PitcherTalent(artifact)

    def ra(stuff, control, movement, role, **parts):
        ratings = {"stuff": stuff, "control": control, "hra": movement, "pbabip": movement, **parts}
        return float(model.runs_index(ratings, role))

    results = rules.check_pitching(ra)
    hypotheses = rules.check_pitching_hypotheses(ra)
    print("\nrules suite:")
    for r in results:
        print(f"  {'pass' if r.passed else 'FAIL'}  {r.rule}: {r.detail}")
    print("hypotheses (reported, not enforced):")
    for r in hypotheses:
        print(f"  {'holds' if r.passed else 'not supported'}  {r.rule}: {r.detail}")
    print("\nruns allowed index, balanced (SP | RP):",
          {v: f"{ra(v, v, v, 'sp'):.0f} | {ra(v, v, v, 'rp'):.0f}" for v in (40, 50, 60, 70)})

    def era(v, role):
        return float(model.era({"stuff": v, "control": v, "hra": v, "pbabip": v}, role))

    print(f"modeled ERA, balanced (SP | RP), MLB ERA {mlb_era(stats_dir, latest):.2f}:",
          {v: f"{era(v, 'sp'):.2f} | {era(v, 'rp'):.2f}" for v in (40, 50, 60, 70)})

    artifact["meta"] = {
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "league": args.league,
        "snapshot_seasons": sorted(snapshots),
        "stat_years": stat_years,
        "rows": len(rows),
        "data_hash": data_hash(snapshots, stats_dir, stat_years, kinds=("bat", "pitch")),
        "params": PARAMS,
        "cv_by_level_role": cv,
        "rules": {r.rule: {"passed": r.passed, "detail": r.detail} for r in results},
        "hypotheses": {r.rule: {"holds": r.passed, "detail": r.detail} for r in hypotheses},
    }
    if args.dry_run:
        return
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(artifact, indent=1) + "\n")
    print(f"\nwrote {args.out}")


if __name__ == "__main__":
    main()
