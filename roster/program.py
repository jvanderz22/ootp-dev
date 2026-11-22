"""A small mixed-integer program by name, solved with scipy's HiGHS
(`scipy.optimize.milp`): variables and rows keyed by any hashable, maximized."""
import warnings

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp
from scipy.sparse import lil_matrix

TIME_LIMIT = 60.0


class Program:
    def __init__(self):
        self.index = {}
        self.cost, self.lb, self.ub, self.integral = [], [], [], []
        self.rows = []

    def var(self, key, value=0.0, lb=0.0, ub=1.0, integer=False):
        """A variable worth `value` a unit in the objective."""
        if key in self.index:
            raise KeyError(f"duplicate variable {key!r}")
        self.index[key] = len(self.cost)
        self.cost.append(float(value))
        self.lb.append(lb)
        self.ub.append(ub)
        self.integral.append(1 if integer else 0)
        return key

    def binary(self, key, value=0.0):
        return self.var(key, value, integer=True)

    def __contains__(self, key):
        return key in self.index

    def row(self, coefs: dict, lo=-np.inf, hi=np.inf):
        """lo <= sum(coef x var) <= hi, over `coefs` {var: coef}."""
        coefs = {k: c for k, c in coefs.items() if c}
        if coefs:
            self.rows.append((coefs, lo, hi))

    def solve(self) -> tuple:
        """({var: value}, the objective) at the maximum."""
        a = lil_matrix((len(self.rows), len(self.cost)))
        lo, hi = np.empty(len(self.rows)), np.empty(len(self.rows))
        for r, (coefs, l, h) in enumerate(self.rows):
            for k, c in coefs.items():
                a[r, self.index[k]] = c
            lo[r], hi[r] = l, h
        out = milp(-np.asarray(self.cost), integrality=np.asarray(self.integral),
                   bounds=Bounds(self.lb, self.ub),
                   constraints=[LinearConstraint(a.tocsr(), lo, hi)] if self.rows else None,
                   options={"time_limit": TIME_LIMIT, "mip_rel_gap": 1e-7})
        if out.x is None:
            raise RuntimeError(f"roster program failed: {out.message}")
        if out.status != 0:
            warnings.warn(f"roster program not proven optimal: {out.message}")
        x = {k: float(out.x[i]) for k, i in self.index.items()}
        return x, -float(out.fun)
