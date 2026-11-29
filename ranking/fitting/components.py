"""One component rate as a function of its rating, fit on every level at once.

logit(rate) = f(rating) + g(term) + ... - f monotone in the rating, and each
extra term (level, role) its own additive part: they never share a tree. The
extra terms soak up competition, run environment and role, so the low-rated
players in the low minors pin down the bottom of f. A fitted rate is kept as a
table over ratings 20-80 with the terms held at given values (MLB, a role).

A `joint` rating may share trees with the rate's own rating, monotone in its
given direction, for an effect that depends on both (elite Power with elite
Eye walks more than Eye alone says). It's kept as a grid of logit shifts over
both ratings in OOTP's steps of 5, from the joint rating at JOINT_REFERENCE,
and the rate's table is read with it held there.
"""
import numpy as np
import xgboost as xgb

LOW, HIGH = 20, 80
RATINGS = np.arange(LOW, HIGH + 1)
PARAMS = dict(
    objective="reg:logistic", n_estimators=300, max_depth=2, learning_rate=0.05,
    min_child_weight=100, reg_lambda=1.0,
)


JOINT_REFERENCE = 50
STEPS = np.arange(LOW, HIGH + 1, 5)


def _logit(p):
    return np.log(p / (1 - p))


class Rate:
    def __init__(self, rows, rating, num, den, sign, terms, joint=None):
        """`joint`: {other rating: its direction (1 / -1)}, sharing trees with
        `rating`."""
        rows = rows[rows[den] > 0]
        self.terms = list(terms)
        self.joint = dict(joint or {})
        columns = [rating, *self.joint, *self.terms]
        signs = [sign, *self.joint.values()] + [0] * len(self.terms)
        joint_at = list(range(1, 1 + len(self.joint)))
        alone = [[i] for i in range(1 + len(self.joint), len(columns))]
        self.model = xgb.XGBRegressor(
            **PARAMS,
            monotone_constraints="(" + ",".join(str(s) for s in signs) + ")",
            interaction_constraints=str([[0, *joint_at], *alone]),
            base_score=float(rows[num].sum() / rows[den].sum()),
        )
        self.model.fit(rows[columns].to_numpy(float), rows[num] / rows[den], sample_weight=rows[den])

    def _predict(self, own, joint: dict, at: dict) -> np.ndarray:
        n = len(own)
        columns = [own, *(joint.get(r, np.full(n, JOINT_REFERENCE)) for r in self.joint)]
        columns += [np.full(n, at[t]) for t in self.terms]
        return self.model.predict(np.column_stack(columns).astype(float))

    def table(self, **at) -> list:
        """The rate at every rating, with the terms held at `at` and the joint
        ratings at JOINT_REFERENCE."""
        return self._predict(RATINGS, {}, at).round(5).tolist()

    def joint_grids(self, **at) -> dict:
        """{joint rating: [[logit shift at (own STEPS[i], joint STEPS[j]) from
        the joint rating at JOINT_REFERENCE]]}."""
        own, other = np.repeat(STEPS, len(STEPS)), np.tile(STEPS, len(STEPS))
        base = _logit(self._predict(own, {}, at))
        out = {}
        for r in self.joint:
            shift = _logit(self._predict(own, {r: other}, at)) - base
            out[r] = shift.reshape(len(STEPS), len(STEPS)).round(5).tolist()
        return out


class Additive:
    """Runs (not a rate) as a sum of one monotone part per rating plus the
    terms: target = base + f_1(r_1) + ... + g(term). Kept as the value at
    `REFERENCE` ratings plus, per rating, its change from the reference."""

    REFERENCE = 50

    def __init__(self, rows, ratings, target, weight, signs, terms):
        self.ratings, self.terms = list(ratings), list(terms)
        columns = self.ratings + self.terms
        self.model = xgb.XGBRegressor(
            **{**PARAMS, "objective": "reg:squarederror"},
            monotone_constraints="(" + ",".join([str(s) for s in signs] + ["0"] * len(self.terms)) + ")",
            interaction_constraints=str([[i] for i in range(len(columns))]),
            base_score=float((rows[target] * rows[weight]).sum() / rows[weight].sum()),
        )
        self.model.fit(rows[columns].to_numpy(float), rows[target], sample_weight=rows[weight])

    def _predict(self, values: dict, at: dict) -> np.ndarray:
        n = len(next(iter(values.values())))
        columns = [values.get(r, np.full(n, self.REFERENCE)) for r in self.ratings]
        columns += [np.full(n, at[t]) for t in self.terms]
        return self.model.predict(np.column_stack(columns).astype(float))

    def tables(self, **at) -> dict:
        """{"base": value at the reference ratings, rating: [change from the
        reference at every rating 20-80]} with the terms held at `at`."""
        base = float(self._predict({r: np.array([self.REFERENCE]) for r in self.ratings}, at)[0])
        out = {"base": round(base, 4)}
        for r in self.ratings:
            out[r] = (self._predict({r: RATINGS}, at) - base).round(4).tolist()
        return out
