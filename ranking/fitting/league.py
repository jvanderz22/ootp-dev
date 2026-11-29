"""Fit a league its own models (plans/league-models-plan.md, "Training").

    python -m ranking.fitting.league --league wbf --data-dir fly_data [--dry-run]

For each artifact, in dependency order:

1. Readiness: what the league has against the artifact's minimums. Too little
   and it's skipped: the league stays on the default league's.
2. Fit, on the league's data only, with the artifact's own fitter.
3. Gate: the fit must pass the rules suite and beat the default league's model
   on the league's own lines, held out (folds grouped by player): binomial
   deviance on every component rate at MLB, and the spearman of runs per PA
   at MLB no worse than the default's.
4. Write it to ranking/artifacts/leagues/<league>/, with the gate's numbers in
   its meta, if it passed. A failed gate writes nothing, so the league keeps
   whatever it scored on before.

Only hitter talent is wired so far; the rest report "not yet" and stay on the
default. The default league's own artifacts are written by their fitters.
"""
import argparse
import json
import sys
import tempfile
from pathlib import Path

import numpy as np
from scipy.stats import spearmanr
from sklearn.model_selection import GroupKFold

from context import default_base_dir
from ranking import artifacts, hitter_talent
from ranking.fitting import hitter_talent as hitter_fit
from ranking.fitting.datasets import hitter_rows, season_snapshots
from ranking.fitting.stats import LEVEL_MLB, runs

FOLDS = 5
GATE_MIN_PA = 50
SPEARMAN_MIN_PA = 200
# the spearman may sit this far under the default's and still pass: it's noisy
# season to season, and the deviance is the main test
SPEARMAN_SLACK = 0.01
# the full tier's minimums (first guesses, plans/league-models-plan.md)
HITTER_MIN_LINES, HITTER_MIN_MLB = 1200, 300


def _deviance(p, y, n) -> float:
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(-2 * (y * np.log(p) + (n - y) * np.log(1 - p)).sum())


class HitterArtifact:
    name = hitter_talent.ARTIFACT

    def __init__(self, base: Path, league: str):
        self.base, self.league = base, league
        self.snapshots = season_snapshots(base / "league_snapshots" / league)
        self.stats_dir = base / "league_stats" / league
        self._rows = None

    @property
    def rows(self):
        if self._rows is None:
            self._rows = hitter_rows(self.snapshots, self.stats_dir) if self.snapshots else None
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
        return len(rows) >= HITTER_MIN_LINES and mlb >= HITTER_MIN_MLB, have

    def fit(self, out: Path) -> dict:
        hitter_fit.main(["--league", self.league, "--data-dir", str(self.base), "--out", str(out)])
        return json.loads(out.read_text())

    def gate(self, artifact: dict) -> dict:
        """The league's fit, held out, against the default league's model on
        the league's MLB lines."""
        rows = self.rows[self.rows.pa >= GATE_MIN_PA].reset_index(drop=True)
        base = {k: v for k, v in artifact.items() if k not in ("tables", "joint", "meta")}
        mlb = (rows.level_id == LEVEL_MLB).to_numpy()
        own = {c: np.full(len(rows), np.nan) for c in hitter_fit.TARGETS}
        own_runs = np.full(len(rows), np.nan)
        for train, test in GroupKFold(FOLDS).split(rows, groups=rows.player_id):
            model = hitter_talent.HitterTalent({**base, **hitter_fit.fit_tables(rows.iloc[train])})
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
        own_total = default_total = 0.0
        for c, (num, den, _) in hitter_fit.TARGETS.items():
            ok = (sub[den] > 0).to_numpy()
            y, n = sub[num].to_numpy(float)[ok], sub[den].to_numpy(float)[ok]
            o, d = _deviance(own[c][mlb][ok], y, n), _deviance(d_rates[c][ok], y, n)
            out["components"][c] = {"own": round(o, 1), "default": round(d, 1)}
            own_total, default_total = own_total + o, default_total + d
        actual = (runs(sub, artifact["linear_weights"]) / sub.pa).to_numpy()
        big = (sub.pa >= SPEARMAN_MIN_PA).to_numpy()
        out["deviance"] = {"own": round(own_total, 1), "default": round(default_total, 1)}
        out["spearman"] = {
            "own": round(float(spearmanr(own_runs[mlb][big], actual[big]).correlation), 3),
            "default": round(float(spearmanr(d_runs[big], actual[big]).correlation), 3),
        }
        rules = artifact["meta"]["rules"]
        out["rules_failed"] = [r for r, v in rules.items() if not v["passed"]]
        out["mlb_lines"] = int(mlb.sum())
        out["passed"] = (
            not out["rules_failed"]
            and own_total < default_total
            and out["spearman"]["own"] >= out["spearman"]["default"] - SPEARMAN_SLACK
        )
        return out


# dependency order (plans/league-models-plan.md); None: not wired yet
ARTIFACTS = [
    ("hitter_talent", HitterArtifact),
    ("pitcher_talent", None),
    ("running_talent", None),
    ("fielding_talent", None),
    ("value", None),
    ("draft_odds", None),
    ("prospect_odds", None),
]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--league", required=True)
    p.add_argument("--data-dir", help="a DATA_DIR copy, e.g. fly_data (default: the app's)")
    p.add_argument("--only", action="append", help="artifact names to fit (default: every wired one)")
    p.add_argument("--dry-run", action="store_true", help="report only, write nothing")
    args = p.parse_args(argv)
    if args.league == artifacts.DEFAULT_LEAGUE:
        sys.exit(f"{args.league} is the default league: its artifacts are written by their own fitters.")
    base = Path(args.data_dir) if args.data_dir else default_base_dir()

    report = []
    for key, spec in ARTIFACTS:
        if args.only and key not in args.only:
            continue
        if spec is None:
            report.append((key, "default", "not wired yet"))
            continue
        a = spec(base, args.league)
        ready, have = a.readiness()
        if not ready:
            report.append((key, "default", f"not enough data: {have}"))
            continue
        with tempfile.TemporaryDirectory() as tmp:
            artifact = a.fit(Path(tmp) / f"{a.name}.json")
        gate = a.gate(artifact)
        print(f"\n{key} gate: {json.dumps(gate, indent=1)}")
        if not gate["passed"]:
            report.append((key, "default (gate failed)", have))
            continue
        artifact["meta"]["tier"] = "full"
        artifact["meta"]["gate"] = gate
        target = artifacts.LEAGUES_DIR / args.league / f"{a.name}.json"
        if args.dry_run:
            report.append((key, "own (dry run, not written)", have))
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(artifact, indent=1) + "\n")
        report.append((key, f"own, written to {target.relative_to(artifacts.ARTIFACTS_DIR.parent.parent)}", have))

    print(f"\n{args.league}:")
    for key, outcome, detail in report:
        print(f"  {key:16s} {outcome:40s} {detail}")


if __name__ == "__main__":
    main()
