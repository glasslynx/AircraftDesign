"""WP4.3: minimum-mass sizing of a wing-box layout (one design philosophy).

    minimise    m_box(x)                         (both half-wing boxes, no ribs)
    subject to  max_cases |v_tip|      <= 0.15 b          (limit load)
                max_cases |theta_tip|  <= 10 deg          (limit load)
                max_cases sigma(y)     <= sigma_y  for all y  (ultimate load)
                max_cases tau(y)       <= sigma_y/sqrt(3)     (ultimate load)
                lo <= x <= hi                              (min. gauges)

x = spanwise control-point values of the free parameters (skin and spar
thickness, stringer area, spar-cap area). The layout (number of spars,
stringer pitch) is fixed per philosophy. SciPy SLSQP on normalised variables
x_hat = x / hi; gradients by finite differences (each evaluation ~10 ms).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import minimize

from .analysis import DesignResult, evaluate_design
from .wingbox import MidSpar, SpanwiseVar, WingBoxDesign, section_properties


# --------------------------------------------------------------------------- #
#  parameterisation                                                           #
# --------------------------------------------------------------------------- #
@dataclass
class Parameterisation:
    spec: dict                      # one [[design]] block of designs.toml
    geom: object
    min_stringers: int = 2
    names: list = field(init=False)
    slices: dict = field(init=False)
    lo: np.ndarray = field(init=False)
    hi: np.ndarray = field(init=False)
    x0: np.ndarray = field(init=False)

    def __post_init__(self):
        self.names, self.slices, lo, hi, x0 = [], {}, [], [], []
        k = 0
        for name, v in self.spec["vars"].items():
            n = len(v["eta"])
            self.names.append(name)
            self.slices[name] = slice(k, k + n)
            lo += [v["lo"]] * n
            hi += [v["hi"]] * n
            x0 += list(v["x0"])
            k += n
        self.lo, self.hi, self.x0 = map(np.asarray, (lo, hi, x0))

    def stringer_count(self) -> SpanwiseVar:
        """Stepwise stringer count per skin: n = floor(w / pitch) - 1 at the start of each bay."""
        eta = np.asarray(self.spec["stringer_bays"], dtype=float)
        w = self.geom.box_width(eta * self.geom.planform.half_span)
        n = np.maximum(np.floor(w / self.spec["stringer_pitch"]) - 1, self.min_stringers)
        return SpanwiseVar(tuple(eta), tuple(float(v) for v in n), kind="previous")

    def design(self, x: np.ndarray) -> WingBoxDesign:
        sv = {}
        for name in self.names:
            eta = self.spec["vars"][name]["eta"]
            vals = x[self.slices[name]]
            sv[name] = SpanwiseVar.const(float(vals[0])) if len(eta) == 1 else \
                SpanwiseVar(tuple(eta), tuple(float(v) for v in vals))
        mids = tuple(MidSpar(**m) for m in self.spec.get("mid_spars", []))
        return WingBoxDesign(
            name=self.spec["name"], label=self.spec["label"],
            t_skin=sv["t_skin"], t_spar=sv["t_spar"], n_str=self.stringer_count(),
            A_str=sv["A_str"], A_cap=sv.get("A_cap", SpanwiseVar.const(0.0)),
            mid_spars=mids, philosophy=" ".join(self.spec.get("philosophy", "").split()),
        )

    def round_up(self, x: np.ndarray, t_step: float, A_step: float) -> np.ndarray:
        x = x.copy()
        for name in self.names:
            step = t_step if name.startswith("t_") else A_step
            s = self.slices[name]
            x[s] = np.ceil(x[s] / step - 1e-9) * step
        return np.minimum(np.maximum(x, self.lo), self.hi)


# --------------------------------------------------------------------------- #
#  optimiser                                                                  #
# --------------------------------------------------------------------------- #
@dataclass
class OptResult:
    spec: dict
    x_opt: np.ndarray
    x_final: np.ndarray          # after rounding to manufacturable values
    result: DesignResult         # evaluated on the fine analysis grid
    history: list                # (iteration, mass_total, max utilisation)
    message: str
    success: bool


class WingBoxOptimiser:
    def __init__(self, ac, geom, case_loads_coarse, case_loads_fine, opt_settings: dict):
        self.ac, self.geom = ac, geom
        self.cl_c, self.cl_f = case_loads_coarse, case_loads_fine
        self.s = opt_settings

    # constraint vector g(x) >= 0
    def _constraints(self, res: DesignResult) -> np.ndarray:
        lim = res.limits
        v = max(abs(r.defl.v_tip) for r in res.cases)
        th = max(abs(r.defl.theta_tip_deg) for r in res.cases)
        g = [1 - v / lim["v_tip"], 1 - th / lim["theta_tip"]]
        if lim["strength"]:
            sig = np.max([r.sigma for r in res.cases], axis=0)
            tau = np.max([r.tau for r in res.cases], axis=0)
            g = np.concatenate([g, 1 - sig / lim["sigma"], 1 - tau / lim["tau"]])
        return np.asarray(g)

    def run(self, spec: dict, verbose: bool = True) -> OptResult:
        par = Parameterisation(spec, self.geom, self.s.get("min_stringers", 2))
        hi = par.hi
        cache: dict = {}

        def evaluate(xh):
            key = tuple(np.round(xh, 12))
            if key not in cache:
                d = par.design(xh * hi)
                cache[key] = evaluate_design(self.ac, d, self.geom, self.cl_c)
            return cache[key]

        f = lambda xh: evaluate(xh).mass_total / 1000.0          # tonnes
        g = lambda xh: self._constraints(evaluate(xh))
        history = []

        def cb(xh, *_):
            r = evaluate(xh)
            history.append((len(history) + 1, r.mass_total, max(r.utilisation().values())))
            if verbose and len(history) % 10 == 1:
                print(f"    it {len(history):3d}  mass {r.mass_total:8.0f} kg  "
                      f"max util {history[-1][2]:.3f}")

        x0 = np.clip(par.x0, par.lo, par.hi) / hi
        bounds = list(zip(par.lo / hi, np.ones_like(hi)))
        # SLSQP can stall on the non-smooth max-envelope constraints; restart from
        # the last point (pushed slightly into the feasible side) up to 3 times.
        for attempt in range(3):
            sol = minimize(f, x0, method=self.s.get("method", "SLSQP"), bounds=bounds,
                           constraints=[{"type": "ineq", "fun": g}], callback=cb,
                           options={"maxiter": self.s.get("maxiter", 300), "ftol": self.s.get("ftol", 1e-7),
                                    "eps": 1e-6})
            if sol.success and g(sol.x).min() > -1e-4:
                break
            x0 = np.clip(sol.x * 1.05, par.lo / hi, 1.0)
            if verbose:
                print(f"    restart {attempt + 1}: {sol.message}")
        x_opt = sol.x * hi
        x_fin = par.round_up(x_opt, self.s.get("round_t_mm", 0.1) / 1e3, self.s.get("round_A_mm2", 1.0) / 1e6)
        final = evaluate_design(self.ac, par.design(x_fin), self.geom, self.cl_f)
        # rounding up + fine grid may still violate by a hair: bump uniformly until feasible
        bump = 0
        while not final.feasible and bump < 50:
            x_fin = par.round_up(x_fin * 1.01, self.s.get("round_t_mm", 0.1) / 1e3,
                                 self.s.get("round_A_mm2", 1.0) / 1e6)
            final = evaluate_design(self.ac, par.design(x_fin), self.geom, self.cl_f)
            bump += 1
        return OptResult(spec, x_opt, x_fin, final, history, sol.message, bool(sol.success))
