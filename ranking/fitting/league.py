"""Fit a league its own models (plans/league-models-plan.md, "Training").

    python -m ranking.fitting.league --league wbf --data-dir fly_data [--dry-run]

For each artifact, in dependency order:

1. Readiness: what the league has against the artifact's minimums. Too little
   and it's skipped: the league stays on the default league's.
2. Fit, on the league's data only, with the artifact's own fitter.
3. Gate. Hitter, pitcher and running talent each race the default league's
   model on the league's own lines, held out (folds grouped by player): the
   rules suite where the artifact has one, then a lower held-out error on
   the league's MLB lines and a spearman no worse than the default's.
   Pitcher talent that fails falls back a tier at a time: the default's
   tables with each component's level and steepness refit to the league
   ("scaled"), then its level alone ("environment").
   The value layer has no race: it's the league's own calibration of its own
   talent reads, so it's fit when the league has its own hitter and pitcher
   talent, and never without them. A league's talent and value ship together
   (2026-11-29: WBF's hitter fit alone put its hitters on WBF's run scale and
   its pitchers on yfmlb's).
4. Write it to ranking/artifacts/leagues/<league>/ if it passed, with the
   gate's numbers in its meta. A failed gate writes nothing.

Then, when the league has its own value layer, its replacement prices are
refit on its own models and merged into the shared replacement artifact.
Fielding and the draft / prospect odds stay on the default for now.

Every artifact is fit before any is written, so a failure partway leaves the
league as it was. The default league's own artifacts are written by their
fitters.
"""
import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

import numpy as np
from scipy.stats import spearmanr
from sklearn.model_selection import GroupKFold

from context import default_base_dir
from ranking import artifacts, hitter_talent, pitcher_talent, running_talent, value
from ranking.fitting import hitter_talent as hitter_fit
from ranking.fitting import pitcher_talent as pitcher_fit
from ranking.fitting import replacement as replacement_fit
from ranking.fitting import running_talent as running_fit
from ranking.fitting import value as value_fit
from ranking.fitting.datasets import hitter_rows, pitcher_rows, running_rows, season_snapshots
from ranking.fitting.stats import LEVEL_MLB, runs

FOLDS = 5
GATE_MIN_PA = 50
SPEARMAN_MIN_PA = 200
PITCHER_SPEARMAN_MIN_BF = 150
# the spearman may sit this far under the default's and still pass: it's noisy
# season to season, and the held-out error is the main test
SPEARMAN_SLACK = 0.01
# the full tier's minimums (first guesses, plans/league-models-plan.md)
MIN_LINES, MIN_MLB = 1200, 300


def _deviance(p, y, n) -> float:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(-2 * (y * np.log(p) + (n - y) * np.log(1 - p)).sum())


def _spearman(a, b) -> float:
    return round(float(spearmanr(a, b).correlation), 3)


class Fitted:
    """One artifact a league can have its own fit of."""

    name = None
    fitter = None

    def __init__(self, base: Path, league: str):
        self.base, self.league = base, league
        self.snapshots = season_snapshots(base / "league_snapshots" / league)
        self.stats_dir = base / "league_stats" / league
        self._rows = None

    def load_rows(self):
        raise NotImplementedError

    @property
    def rows(self):
        if self._rows is None:
            self._rows = self.load_rows()
        return self._rows

    def readiness(self) -> tuple:
        """(ready, what the league has)."""
        if not self.snapshots:
            return False, "no snapshot with BABIP"
        if not (self.stats_dir / "bat").is_dir():
            return False, "no stats"
        rows = self.rows
        mlb = int((rows.level_id == LEVEL_MLB).sum())
        have = f"{len(rows)} lines ({mlb} MLB), snapshots {sorted(self.snapshots)}"
        return len(rows) >= MIN_LINES and mlb >= MIN_MLB, have

    def fit(self, out: Path) -> dict:
        self.fitter.main(["--league", self.league, "--data-dir", str(self.base), "--out", str(out)])
        return json.loads(out.read_text())

    @staticmethod
    def _rules_failed(artifact) -> list:
        return [r for r, v in artifact["meta"].get("rules", {}).items() if not v["passed"]]


class HitterArtifact(Fitted):
    name, fitter = hitter_talent.ARTIFACT, hitter_fit

    def load_rows(self):
        return hitter_rows(self.snapshots, self.stats_dir)

    def gate(self, artifact: dict) -> dict:
        """Held out, against the default model on the league's MLB lines:
        binomial deviance on every component rate, and the spearman of runs
        per PA."""
        rows = self.rows[self.rows.pa >= GATE_MIN_PA].reset_index(drop=True)
        base = {k: v for k, v in artifact.items() if k not in ("tables", "joint", "meta")}
        mlb = (rows.level_id == LEVEL_MLB).to_numpy()
        own = {c: np.full(len(rows), np.nan) for c in hitter_fit.TARGETS}
        own_runs = np.full(len(rows), np.nan)
        for train, test in GroupKFold(FOLDS).split(rows, groups=rows.player_id):
            model = hitter_talent.HitterTalent({**base, **hitter_fit.fit_tables(rows.iloc[train], self.league)})
            test = test[mlb[test]]
            sub = rows.iloc[test]
            rates = model.rates({r: sub[r].to_numpy(float) for r in hitter_talent.RATINGS})
            for c in own:
                own[c][test] = rates[c]
            own_runs[test] = hitter_fit.predict_rows(model, sub)
        default = hitter_talent.load()
        sub = rows[mlb]
        d_rates = default.rates({r: sub[r].to_numpy(float) for r in hitter_talent.RATINGS})
        d_runs = hitter_fit.predict_rows(default, sub)

        out = {"components": {}}
        for c, (num, den, _) in hitter_fit.TARGETS.items():
            ok = (sub[den] > 0).to_numpy()
            y, n = sub[num].to_numpy(float)[ok], sub[den].to_numpy(float)[ok]
            out["components"][c] = {"own": round(_deviance(own[c][mlb][ok], y, n), 1),
                                    "default": round(_deviance(d_rates[c][ok], y, n), 1)}
        actual = (runs(sub, artifact["linear_weights"]) / sub.pa).to_numpy()
        big = (sub.pa >= SPEARMAN_MIN_PA).to_numpy()
        out["spearman"] = {"own": _spearman(own_runs[mlb][big], actual[big]),
                           "default": _spearman(d_runs[big], actual[big])}
        return _verdict(out, self._rules_failed(artifact), int(mlb.sum()))


class PitcherArtifact(Fitted):
    name, fitter = pitcher_talent.ARTIFACT, pitcher_fit

    def load_rows(self):
        return pitcher_rows(self.snapshots, self.stats_dir)

    def gate(self, artifact: dict) -> dict:
        """As the hitters', by role: binomial deviance on every component at
        MLB, and the spearman of runs allowed per BF (from the line's events)."""
        rows = pitcher_fit.in_line_role(self.rows, artifact["role_shift"])
        rows = rows[rows.bf >= GATE_MIN_PA].reset_index(drop=True)
        base = {k: v for k, v in artifact.items() if k not in ("tables", "movement_tables", "meta")}
        mlb = (rows.level_id == LEVEL_MLB).to_numpy()
        ratings = list(pitcher_talent.COMPONENTS.values())

        def rates(model, sub):
            out = {c: np.full(len(sub), np.nan) for c in pitcher_fit.TARGETS}
            for role in pitcher_talent.ROLES:
                mask = (sub.sp == pitcher_fit.ROLE_SP[role]).to_numpy()
                if mask.any():
                    r = model.rates({k: sub[k].to_numpy(float)[mask] for k in ratings}, role)
                    for c in out:
                        out[c][mask] = r[c]
            return out

        own = {c: np.full(len(rows), np.nan) for c in pitcher_fit.TARGETS}
        own_runs = np.full(len(rows), np.nan)
        for train, test in GroupKFold(FOLDS).split(rows, groups=rows.player_id):
            model = pitcher_talent.PitcherTalent({**base, **pitcher_fit.fit_tables(rows.iloc[train])})
            test = test[mlb[test]]
            sub = rows.iloc[test]
            for c, v in rates(model, sub).items():
                own[c][test] = v
            own_runs[test] = pitcher_fit.predict_rows(model, sub)
        default = pitcher_talent.load()
        sub = rows[mlb]
        d_rates = rates(default, sub)
        d_runs = pitcher_fit.predict_rows(default, sub)

        out = {"components": {}}
        for c, (num, den, _) in pitcher_fit.TARGETS.items():
            ok = (sub[den] > 0).to_numpy()
            y, n = sub[num].to_numpy(float)[ok], sub[den].to_numpy(float)[ok]
            out["components"][c] = {"own": round(_deviance(own[c][mlb][ok], y, n), 1),
                                    "default": round(_deviance(d_rates[c][ok], y, n), 1)}
        actual = pitcher_fit.line_runs(sub, artifact)
        big = (sub.bf >= PITCHER_SPEARMAN_MIN_BF).to_numpy()
        out["spearman"] = {"own": _spearman(own_runs[mlb][big], actual[big]),
                           "default": _spearman(d_runs[big], actual[big])}
        return _verdict(out, self._rules_failed(artifact), int(mlb.sum()))

    # the fallback tiers keep the default's tables and fit the league's run
    # environment over them
    ENVIRONMENT = ("linear_weights", "extra_base_share", "triple_share", "mlb_runs_per_pa", "platoon_mix",
                   "era_scale", "split_gap", "role_shift")
    # (tier, refit each component's steepness), tried in order after the full tier
    TIERS = (("scaled", True), ("environment", False))
    # PBABIP's steepness stays the default's: its effect is a judgment
    # (PBABIP_KEEP in ranking/fitting/pitcher_talent.py), and WBF's lines
    # would undo it (3-6x, worse held out; 2026-11-29)
    KEEP_STEEPNESS = ("hit",)

    def _rows_in_role(self, artifact):
        rows = pitcher_fit.in_line_role(self.rows, artifact["role_shift"])
        return rows[(rows.bf >= GATE_MIN_PA) & (rows.level_id == LEVEL_MLB)].reset_index(drop=True)

    @classmethod
    def _refit(cls, model, rows, steep: bool) -> dict:
        """{role: {component: [centre, shift, slope]}}: in logit, the model's
        rate at `centre + shift + slope * (logit - centre)` fits `rows` (MLB
        lines in their own role) by maximum likelihood. `centre` is the
        rows' mean logit, so the shift alone moves the league's total; the
        slope stays 1 unless `steep`."""
        ratings = list(pitcher_talent.COMPONENTS.values())
        out = {}
        for role in pitcher_talent.ROLES:
            sub = rows[rows.sp == pitcher_fit.ROLE_SP[role]]
            rates = model.rates({k: sub[k].to_numpy(float) for k in ratings}, role)
            out[role] = {}
            for c, (num, den, _) in pitcher_fit.TARGETS.items():
                ok = (sub[den] > 0).to_numpy()
                n, y = sub[den].to_numpy(float)[ok], sub[num].to_numpy(float)[ok]
                x = np.log(rates[c][ok] / (1 - rates[c][ok]))
                centre = float(np.average(x, weights=n))
                x = x - centre
                free = steep and c not in cls.KEEP_STEEPNESS
                theta = np.array([0.0, 1.0])
                for _ in range(100):   # Newton
                    p = 1 / (1 + np.exp(-(centre + theta[0] + theta[1] * x)))
                    w, r = n * p * (1 - p), y - n * p
                    if free:
                        step = np.linalg.solve([[w.sum(), (w * x).sum()], [(w * x).sum(), (w * x * x).sum()]],
                                               [r.sum(), (r * x).sum()])
                    else:
                        step = np.array([r.sum() / w.sum(), 0.0])
                    theta += step
                    if abs(step).max() < 1e-10:
                        break
                out[role][c] = [round(centre, 6), round(float(theta[0]), 6), round(float(theta[1]), 6)]
        return out

    @classmethod
    def _refitted(cls, default: dict, league: dict, refit: dict) -> dict:
        def move(table, centre, shift, slope):
            t = np.clip(np.asarray(table, float), 1e-6, 1 - 1e-6)
            logit = np.log(t / (1 - t))
            return np.round(1 / (1 + np.exp(-(centre + shift + slope * (logit - centre)))), 5).tolist()

        out = {**default, **{k: league[k] for k in cls.ENVIRONMENT if k in league}}
        for key in ("tables", "movement_tables"):
            out[key] = {role: {c: move(t, *refit[role].get(c, (0.0, 0.0, 1.0))) for c, t in tables.items()}
                        for role, tables in default[key].items()}
        return out

    def fallback(self, league_fit: dict, steep: bool) -> tuple:
        """(artifact, gate): the default's tables refit to the league's MLB
        lines (`_refit`), with its run environment; held out by fold like
        the full tier."""
        default = json.loads(artifacts.resolve(self.name)[0].read_text())
        rows = self._rows_in_role(league_fit)
        ratings = list(pitcher_talent.COMPONENTS.values())
        base = pitcher_talent.PitcherTalent({**default, **{k: league_fit[k] for k in self.ENVIRONMENT
                                                           if k in league_fit}})
        own = {c: np.full(len(rows), np.nan) for c in pitcher_fit.TARGETS}
        own_runs = np.full(len(rows), np.nan)
        for train, test in GroupKFold(FOLDS).split(rows, groups=rows.player_id):
            model = pitcher_talent.PitcherTalent(self._refitted(default, league_fit,
                                                                self._refit(base, rows.iloc[train], steep)))
            sub = rows.iloc[test]
            for role in pitcher_talent.ROLES:
                mask = (sub.sp == pitcher_fit.ROLE_SP[role]).to_numpy()
                r = model.rates({k: sub[k].to_numpy(float)[mask] for k in ratings}, role)
                for c in own:
                    own[c][test[mask]] = r[c]
            own_runs[test] = pitcher_fit.predict_rows(model, sub)
        d_model = pitcher_talent.load()
        d_rates = {c: np.full(len(rows), np.nan) for c in pitcher_fit.TARGETS}
        for role in pitcher_talent.ROLES:
            mask = (rows.sp == pitcher_fit.ROLE_SP[role]).to_numpy()
            r = d_model.rates({k: rows[k].to_numpy(float)[mask] for k in ratings}, role)
            for c in d_rates:
                d_rates[c][mask] = r[c]
        out = {"components": {}}
        for c, (num, den, _) in pitcher_fit.TARGETS.items():
            ok = (rows[den] > 0).to_numpy()
            y, n = rows[num].to_numpy(float)[ok], rows[den].to_numpy(float)[ok]
            out["components"][c] = {"own": round(_deviance(own[c][ok], y, n), 1),
                                    "default": round(_deviance(d_rates[c][ok], y, n), 1)}
        actual = pitcher_fit.line_runs(rows, league_fit)
        big = (rows.bf >= PITCHER_SPEARMAN_MIN_BF).to_numpy()
        out["spearman"] = {"own": _spearman(own_runs[big], actual[big]),
                           "default": _spearman(pitcher_fit.predict_rows(d_model, rows)[big], actual[big])}

        refit = self._refit(base, rows, steep)
        artifact = self._refitted(default, league_fit, refit)
        artifact["meta"] = {**league_fit["meta"], "refit": refit}
        model = pitcher_talent.PitcherTalent(artifact)

        def ra(stuff, control, movement, role, **parts):
            return float(model.runs_index({"stuff": stuff, "control": control, "hra": movement,
                                           "pbabip": movement, **parts}, role))

        failed = [r.rule for r in pitcher_fit.rules.check_pitching(ra) if not r.passed]
        return artifact, _verdict(out, failed, int(len(rows)))


class RunningArtifact(Fitted):
    name, fitter = running_talent.ARTIFACT, running_fit

    def load_rows(self):
        return running_fit.prepare(running_rows(self.snapshots, self.stats_dir))

    def readiness(self) -> tuple:
        if not self.snapshots:
            return False, "no snapshot"
        rows = self.rows
        return len(rows) >= MIN_LINES, f"{len(rows)} lines, snapshots {sorted(self.snapshots)}"

    def gate(self, artifact: dict) -> dict:
        """Held out on the league's MLB lines: the PA-weighted squared error of
        baserunning runs per 600 PA, and their spearman."""
        rows = self.rows[self.rows.pa >= GATE_MIN_PA].reset_index(drop=True)
        base = {k: artifact[k] for k in ("version", "aggressive_multiplier", "times_on_first")}
        mlb = (rows.level_id == LEVEL_MLB).to_numpy()
        keys = ("speed", "steal", "running_ability")
        own = np.full(len(rows), np.nan)
        for train, test in GroupKFold(FOLDS).split(rows, groups=rows.player_id):
            model = running_fit.model_from(running_fit.fit_tables(rows.iloc[train]), base)
            test = test[mlb[test]]
            sub = rows.iloc[test]
            own[test] = model.runs({k: sub[k].to_numpy() for k in keys})
        sub = rows[mlb]
        default = running_talent.load().runs({k: sub[k].to_numpy() for k in keys})
        actual = (sub.baserunning / sub.pa * running_fit.SEASON_PA).to_numpy()
        w = sub.pa.to_numpy(float)

        def error(pred):
            return round(float(np.average((pred - actual) ** 2, weights=w)), 3)

        out = {"components": {"runs_600": {"own": error(own[mlb]), "default": error(default)}}}
        big = (sub.pa >= SPEARMAN_MIN_PA).to_numpy()
        out["spearman"] = {"own": _spearman(own[mlb][big], actual[big]),
                           "default": _spearman(default[big], actual[big])}
        return _verdict(out, [], int(mlb.sum()))


class ValueArtifact(Fitted):
    name, fitter = value.ARTIFACT, value_fit
    needs = (hitter_talent.ARTIFACT, pitcher_talent.ARTIFACT)

    def load_rows(self):
        return None

    def readiness(self) -> tuple:
        if not self.snapshots:
            return False, "no snapshot"
        return True, f"snapshot {max(self.snapshots)}"

    def gate(self, artifact: dict, own: set) -> dict:
        missing = [n for n in self.needs if n not in own]
        return {"passed": not missing, "needs": list(self.needs), "missing": missing}


def _verdict(out: dict, rules_failed: list, mlb_lines: int) -> dict:
    own = sum(v["own"] for v in out["components"].values())
    default = sum(v["default"] for v in out["components"].values())
    out["total"] = {"own": round(own, 1), "default": round(default, 1)}
    out["rules_failed"] = rules_failed
    out["mlb_lines"] = mlb_lines
    out["passed"] = (
        not rules_failed and own < default
        and out["spearman"]["own"] >= out["spearman"]["default"] - SPEARMAN_SLACK
    )
    return out


# dependency order (plans/league-models-plan.md); None: stays on the default
ARTIFACTS = [
    ("hitter_talent", HitterArtifact),
    ("pitcher_talent", PitcherArtifact),
    ("running_talent", RunningArtifact),
    ("fielding_talent", None),
    ("value", ValueArtifact),
    ("draft_odds", None),
    ("prospect_odds", None),
]


def refit_replacement(base: Path, league: str) -> dict:
    """The league's spots priced on its own models, merged into the shared
    replacement artifact (the other leagues' entries and the spots kept)."""
    path = artifacts.ARTIFACTS_DIR / f"{value.REPLACEMENT_ARTIFACT}.json"
    shared = json.loads(path.read_text())
    entry = replacement_fit.fit_league(base / "league_snapshots" / league / "players.csv", shared["spots"], league)
    return {**shared, "leagues": {**shared["leagues"], league: entry}}


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--league", required=True)
    p.add_argument("--data-dir", help="a DATA_DIR copy, e.g. fly_data (default: the app's)")
    p.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    args = p.parse_args(argv)
    if args.league == artifacts.DEFAULT_LEAGUE:
        sys.exit(f"{args.league} is the default league: its artifacts are written by their own fitters.")
    base = Path(args.data_dir) if args.data_dir else default_base_dir()
    target_dir = artifacts.LEAGUES_DIR / args.league

    report, passed = [], {}
    with tempfile.TemporaryDirectory() as tmp:
        # stage the league's fits where the loaders find them, so the value fit
        # and the replacement prices read the league's own talent models
        staged = Path(tmp) / "leagues"
        (staged / args.league).mkdir(parents=True)
        real_leagues_dir = artifacts.LEAGUES_DIR
        artifacts.LEAGUES_DIR = staged
        artifacts._loaded.clear()
        try:
            for key, spec in ARTIFACTS:
                if spec is None:
                    report.append((key, "default", "not fit per league yet"))
                    continue
                a = spec(base, args.league)
                ready, have = a.readiness()
                if not ready:
                    report.append((key, "default", f"not enough data: {have}"))
                    continue
                if isinstance(a, ValueArtifact):
                    gate = a.gate(None, set(passed))
                    if not gate["passed"]:
                        report.append((key, "default", f"needs its own {', '.join(gate['missing'])}"))
                        continue
                artifact = a.fit(Path(tmp) / f"{a.name}.json")
                if not isinstance(a, ValueArtifact):
                    gate = a.gate(artifact)
                print(f"\n{key} gate: {json.dumps(gate)}")
                tier, league_fit = "full", artifact
                for name, steep in getattr(a, "TIERS", ()):
                    if gate["passed"]:
                        break
                    artifact, gate = a.fallback(league_fit, steep)
                    tier = name
                    print(f"{key} {name} tier gate: {json.dumps(gate)}")
                if not gate["passed"]:
                    report.append((key, "default (gate failed)", have))
                    continue
                artifact["meta"]["tier"] = tier
                artifact["meta"]["gate"] = gate
                (staged / args.league / f"{a.name}.json").write_text(json.dumps(artifact, indent=1) + "\n")
                artifacts._loaded.clear()
                passed[a.name] = artifact
                report.append((key, f"own ({tier})", have))
            if value.ARTIFACT not in passed:
                # talent without its value layer reads on the wrong scale: ship neither
                for name in ValueArtifact.needs:
                    if passed.pop(name, None) is not None:
                        report.append((name.rsplit("_", 1)[0], "default", "held back: no value layer to ship with"))
            replacement = refit_replacement(base, args.league) if value.ARTIFACT in passed else None
        finally:
            artifacts.LEAGUES_DIR = real_leagues_dir
            artifacts._loaded.clear()

        if replacement:
            report.append(("replacement", "own prices",
                           json.dumps(replacement["leagues"][args.league]["prices"])))
        if not args.dry_run:
            if target_dir.exists():
                shutil.rmtree(target_dir)
            if passed:
                target_dir.mkdir(parents=True)
                for name in passed:
                    shutil.copy(staged / args.league / f"{name}.json", target_dir / f"{name}.json")
            if replacement:
                path = artifacts.ARTIFACTS_DIR / f"{value.REPLACEMENT_ARTIFACT}.json"
                path.write_text(json.dumps(replacement, indent=1) + "\n")

    print(f"\n{args.league}{' (dry run, nothing written)' if args.dry_run else ''}:")
    for key, outcome, detail in report:
        print(f"  {key:16s} {outcome:24s} {detail}")


if __name__ == "__main__":
    main()
