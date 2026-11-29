"""The league harness's fallback tiers (ranking/fitting/league.py): the
default's pitcher tables refit to a league's lines."""
import json

import numpy as np
import pandas as pd

from ranking import artifacts, pitcher_talent
from ranking.fitting import pitcher_talent as pitcher_fit
from ranking.fitting.league import PitcherArtifact


def _lines(model, truth, n=4000, seed=7):
    """Synthetic MLB lines whose rates are the model's moved by `truth`
    ({component: (shift, slope)} in logit around the lines' centre)."""
    rng = np.random.default_rng(seed)
    frames = []
    for role in pitcher_talent.ROLES:
        ratings = {k: rng.integers(25, 76, n).astype(float) for k in pitcher_talent.COMPONENTS.values()}
        rates = model.rates(ratings, role)
        df = pd.DataFrame(ratings).assign(sp=pitcher_fit.ROLE_SP[role])
        for c, (num, den, _) in pitcher_fit.TARGETS.items():
            logit = np.log(rates[c] / (1 - rates[c]))
            shift, slope = truth.get(c, (0.0, 1.0))
            centre = logit.mean()
            p = 1 / (1 + np.exp(-(centre + shift + slope * (logit - centre))))
            df[den] = 400
            df[num] = rng.binomial(400, p)
        frames.append(df)
    return pd.concat(frames, ignore_index=True)


def test_the_scaled_tier_refits_steepness_but_keeps_pbabip_the_defaults():
    model = pitcher_talent.load()
    rows = _lines(model, {"k": (0.1, 1.4), "hit": (-0.05, 3.0)})
    refit = PitcherArtifact._refit(model, rows, steep=True)
    for role in pitcher_talent.ROLES:
        _, shift, slope = refit[role]["k"]
        assert abs(slope - 1.4) < 0.1 and abs(shift - 0.1) < 0.03
        assert refit[role]["hit"][2] == 1.0
        assert abs(refit[role]["bb"][2] - 1.0) < 0.1


def test_the_environment_tier_moves_the_level_alone():
    model = pitcher_talent.load()
    refit = PitcherArtifact._refit(model, _lines(model, {"k": (0.1, 1.4)}), steep=False)
    assert all(v[2] == 1.0 for role in refit.values() for v in role.values())


def test_a_refit_of_nothing_leaves_the_defaults_tables():
    default = json.loads(artifacts.resolve(pitcher_talent.ARTIFACT)[0].read_text())
    still = {role: {c: [0.0, 0.0, 1.0] for c in pitcher_fit.TARGETS} for role in pitcher_talent.ROLES}
    out = PitcherArtifact._refitted(default, {}, still)
    for role, tables in default["tables"].items():
        for c, table in tables.items():
            assert np.allclose(out["tables"][role][c], table, atol=1e-5)
