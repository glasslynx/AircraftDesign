"""WP5.1 + WP5.2: margins of safety of every rib bay for every failure mode.

Failure modes (reader WP5.1 p. 12, WP5.2 p. 13, App. F):
    web      shear buckling of the spar webs                    tau_cr = pi^2 k_s E/(12(1-nu^2)) (t/b)^2
    skin     compression buckling of the skin panels            sigma_cr = pi^2 k_c E/(12(1-nu^2)) (t/b)^2
    column   column buckling of the stringers                   sigma_cr = K pi^2 E I/(L^2 A)
    compr    compressive strength of every component            sigma_yc
    tension  tensile strength of every component (WP5.2)        sigma_t (yield or ultimate, wp5.toml)

Margin of safety = failure stress / applied stress (reader definition, a ratio; >= 1 required).
Applied stresses are at ULTIMATE load (limit x safety factor). Per bay the smallest margin over
all stations in the bay, all elements and all load cases is kept (reader footnote 3).

Section data come from the WP4 tool (wp4.section.compute_section), loads from wp4.loads, so the
WP5 margins use exactly the WP4 M, N, S, T, I_xx and centroid.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from wp4.section import compute_section, torsion_constant

from .inputs import WP5Config, StringerSpec, l_section

MODES = ("web", "skin", "column", "compr", "tension")
MODE_LABEL = {"web": "spar web shear buckling", "skin": "skin buckling",
              "column": "stringer column buckling", "compr": "compressive strength",
              "tension": "tensile strength"}
_D = 1e-6            # evaluation points just inside a bay at its ribs [m]


# --------------------------------------------------------------------------- #
#  plate buckling coefficients (Bruhn charts as closed forms)                   #
# --------------------------------------------------------------------------- #
def kc_ss(a_over_b):
    """Compression, all four edges simply supported (Bruhn Fig. C5.2 curve 'ss'):
    k_c = min_m (m b/a + a/(m b))^2, a = length in the load direction, b = loaded width.
    Tends to 4.0 for long panels."""
    r = np.atleast_1d(np.asarray(a_over_b, float))
    m = np.arange(1, 41)[:, None]
    k = (m / r + r / m) ** 2
    return k.min(axis=0)


def ks_ss(long_over_short):
    """Shear, all edges simply supported (Bruhn Fig. C5.11): k_s = 5.35 + 4 (b/a)^2, b short side."""
    r = np.maximum(np.asarray(long_over_short, float), 1.0)
    return 5.35 + 4.0 / r**2


def ks_clamped(long_over_short):
    """Shear, all edges clamped (Bruhn Fig. C5.11): k_s = 8.98 + 5.6 (b/a)^2."""
    r = np.maximum(np.asarray(long_over_short, float), 1.0)
    return 8.98 + 5.6 / r**2


def kc_clamped(a_over_b):
    """Compression, unloaded edges clamped (Bruhn Fig. C5.2): long-plate value 6.98 for a/b >= 1;
    below that the ss curve scaled by 6.98/4 (an approximation of the chart, not exact)."""
    r = np.atleast_1d(np.asarray(a_over_b, float))
    return np.where(r >= 1.0, 6.98, kc_ss(r) * 6.98 / 4.0)


def plate_k(kind, ratio, which):
    """which = 'c' (compression, ratio a/b) or 's' (shear, ratio long/short)."""
    if isinstance(kind, (int, float)):
        return np.full(np.shape(np.atleast_1d(ratio)), float(kind))
    f = {("ss", "c"): kc_ss, ("clamped", "c"): kc_clamped,
         ("ss", "s"): ks_ss, ("clamped", "s"): ks_clamped}[(kind, which)]
    return np.atleast_1d(f(ratio))


def plate_sigma_cr(k, E, nu, t, b):
    """Reader App. F.1/F.2: pi^2 k E / (12 (1 - nu^2)) (t/b)^2."""
    return math.pi**2 * np.asarray(k) * E / (12.0 * (1.0 - nu**2)) * (np.asarray(t) / np.asarray(b)) ** 2


# --------------------------------------------------------------------------- #
#  station data (design dependent, case independent)                            #
# --------------------------------------------------------------------------- #
@dataclass
class Station:
    y: float
    z_c: float
    I_xx: float
    area: float
    z_corners: np.ndarray           # FU, FL, RL, RU heights
    z_str: dict                     # side -> stringer heights
    n_str: dict                     # side -> count
    panels: dict                    # side -> (b widths [m], z at both edges (n,2), t skin)
    webs: list                      # (name, h, t, q per unit torque [1/m2])
    sum_ht: float
    col: dict                       # side -> (A, I, a, b, t) of one stringer
    A_enc: float = 0.0              # enclosed box area [m2] (rib size)


def station_data(y, design, geom, spec: StringerSpec) -> Station:
    s = compute_section(float(y), design, geom)
    lay = geom.layout
    eta = y / geom.planform.half_span
    FU, FL, RL, RU = s["corners"]
    xf, xr = FU[0], RU[0]
    has_mid = s["n_cells"] == 2
    x_mid = design.mid_spar.x_c * s["chord"] if has_mid else None

    def zline(P, Q, x):
        return P[1] + (Q[1] - P[1]) * (x - P[0]) / (Q[0] - P[0])

    panels = {}
    for side, (P, Q), key, t in (("top", (FU, RU), "stringers_top", s["t_skin_top"]),
                                 ("bot", (FL, RL), "stringers_bot", s["t_skin_bot"])):
        xs = list(s[key][:, 0]) + [xf, xr] + ([x_mid] if has_mid else [])
        xs = np.unique(np.round(xs, 9))
        zs = zline(P, Q, xs)
        slope = math.hypot(Q[0] - P[0], Q[1] - P[1]) / (Q[0] - P[0])
        b = np.diff(xs) * slope                                   # width along the skin
        panels[side] = (b, np.column_stack([zs[:-1], zs[1:]]), t)

    # torsion shear flow per web for a unit torque (same call as wp4.section)
    f_mid = ((design.mid_spar.x_c - lay.x_front_spar) / (lay.x_rear_spar - lay.x_front_spar)) if has_mid else None
    t_mid = s["t_mid_spar"] if has_mid else None
    _, q = torsion_constant(s["corners"], [s["t_skin_top"], s["t_rear_spar"], s["t_skin_bot"], s["t_front_spar"]],
                            t_mid, f_mid)
    webs = [("front spar", s["h_f"], s["t_front_spar"], q[0])]
    if has_mid:
        webs.append(("mid spar", s["h_mid"], t_mid, q[1]))
    webs.append(("rear spar", s["h_r"], s["t_rear_spar"], q[-1]))

    col = {}
    for side in ("top", "bot"):
        a, b, t = spec.legs(design, side, eta)
        A, _, I = l_section(a, b, t)
        col[side] = (float(A), float(I), float(a), float(b), float(t))
    return Station(y=float(y), z_c=s["z_c"], I_xx=s["I_xx"], area=s["area"],
                   z_corners=np.array([FU[1], FL[1], RL[1], RU[1]]),
                   z_str={"top": s["stringers_top"][:, 1], "bot": s["stringers_bot"][:, 1]},
                   n_str={"top": s["n_str_top"], "bot": s["n_str_bot"]},
                   panels=panels, webs=webs, sum_ht=s["sum_ht_spars"], col=col,
                   A_enc=s["width"] * (s["h_f"] + s["h_r"]) / 2)


class StationCache:
    """compute_section is the expensive part; cache it per y for one design."""

    def __init__(self, design, geom, spec):
        self.design, self.geom, self.spec, self._c = design, geom, spec, {}

    def __call__(self, y) -> Station:
        k = round(float(y), 9)
        if k not in self._c:
            self._c[k] = station_data(k, self.design, self.geom, self.spec)
        return self._c[k]


# --------------------------------------------------------------------------- #
#  loads at arbitrary stations                                                  #
# --------------------------------------------------------------------------- #
@dataclass
class CaseArrays:
    ids: list
    grid: np.ndarray
    M: np.ndarray          # (ncase, ngrid)
    N: np.ndarray
    S: np.ndarray
    T: np.ndarray

    def at(self, y):
        """Loads of all cases at stations y: M, S, T linear; N is a step function."""
        y = np.atleast_1d(y)
        M = np.array([np.interp(y, self.grid, m) for m in self.M])
        S = np.array([np.interp(y, self.grid, s) for s in self.S])
        T = np.array([np.interp(y, self.grid, t) for t in self.T])
        idx = np.clip(np.searchsorted(self.grid, y, side="right") - 1, 0, len(self.grid) - 1)
        N = self.N[:, idx]
        return M, N, S, T


def case_arrays(case_loads, x_sc) -> CaseArrays:
    return CaseArrays([cl.case.id for cl in case_loads], case_loads[0].y,
                      np.array([cl.bending() for cl in case_loads]),
                      np.array([cl.axial() for cl in case_loads]),
                      np.array([cl.shear() for cl in case_loads]),
                      np.array([cl.torque(x_sc) for cl in case_loads]))


# --------------------------------------------------------------------------- #
#  margins of one bay                                                           #
# --------------------------------------------------------------------------- #
@dataclass
class ModeResult:
    MS: float = math.inf
    case: str = ""
    y: float = math.nan
    where: str = ""
    fail: float = math.nan          # failure (critical) stress at the critical point [Pa]
    app: float = 0.0                # applied stress at the critical point [Pa]

    def update(self, ms, case, y, where, fail, app):
        if ms < self.MS:
            self.MS, self.case, self.y, self.where, self.fail, self.app = ms, case, y, where, fail, app


@dataclass
class BayMargins:
    bay: int
    y_in: float
    y_out: float
    modes: dict = field(default_factory=dict)      # mode -> ModeResult
    n_str_top: int = 0
    n_str_bot: int = 0
    web_ms: dict = field(default_factory=dict)     # spar web name -> lowest web MS in the bay

    @property
    def L(self):
        return self.y_out - self.y_in

    @property
    def MS_min(self):
        return min(m.MS for m in self.modes.values())

    @property
    def governing(self):
        return min(self.modes, key=lambda k: self.modes[k].MS)


def _ms(fail, app):
    return fail / app if app > 1e-6 else math.inf


def bay_margins(j, ya, yb, grid, cache: StationCache, loads: CaseArrays, cfg: WP5Config, mat, sf) -> BayMargins:
    E, nu = mat.E, mat.nu
    a = yb - ya
    ys = np.unique(np.concatenate([[ya + _D], grid[(grid > ya + _D) & (grid < yb - _D)], [yb - _D]]))
    M, N, S, T = loads.at(ys)
    res = {m: ModeResult() for m in MODES}
    web_ms = {}
    sig_t = cfg.sigma_t(mat)
    st0 = cache(ys[0])
    for i, y in enumerate(ys):
        st = cache(y)
        # ---- normal stresses (tension +) at corners, stringers, panel edges for every case
        k = sf / st.I_xx
        base = sf * N[:, i] / st.area                                     # (ncase,)
        sig = lambda z: (k * M[:, i])[:, None] * (np.asarray(z)[None, :] - st.z_c) + base[:, None]
        s_corner = sig(st.z_corners)                                      # (ncase, 4)
        # compressive / tensile strength (every component; the corners are the extreme fibres)
        c_comp = -s_corner.min(axis=1)
        c_tens = s_corner.max(axis=1)
        ic, it = int(np.argmax(c_comp)), int(np.argmax(c_tens))
        res["compr"].update(_ms(cfg.sigma_yc, c_comp[ic]), loads.ids[ic], y, "box corner", cfg.sigma_yc, c_comp[ic])
        res["tension"].update(_ms(sig_t, c_tens[it]), loads.ids[it], y, "box corner", sig_t, c_tens[it])
        for side in ("top", "bot"):
            # ---- stringer column buckling (L = bay length)
            A, I, *_ = st.col[side]
            if len(st.z_str[side]):
                comp = -sig(st.z_str[side]).min(axis=1)
                ic = int(np.argmax(comp))
                scr = cfg.K * math.pi**2 * E * I / (a**2 * A)
                res["column"].update(_ms(scr, comp[ic]), loads.ids[ic], y, f"{side} stringers", scr, comp[ic])
            # ---- skin panels between stringers / spars and two ribs
            b, zedge, t = st.panels[side]
            comp = np.maximum(-sig(zedge[:, 0]), -sig(zedge[:, 1]))       # (ncase, npanel)
            kc = plate_k(cfg.skin_edges, a / b, "c")
            scr = plate_sigma_cr(kc, E, nu, t, b)                         # (npanel,)
            with np.errstate(divide="ignore"):
                ms = np.where(comp > 1e-6, scr[None, :] / np.maximum(comp, 1e-12), np.inf)
            ic, ip = np.unravel_index(np.argmin(ms), ms.shape)
            res["skin"].update(float(ms[ic, ip]), loads.ids[ic], y, f"{side} panel {ip + 1}/{len(b)}",
                               float(scr[ip]), float(comp[ic, ip]))
        # ---- spar webs in shear: k_v * average shear-force stress + torsion (magnitudes added)
        for name, h, t, q in st.webs:
            tau = sf * (cfg.k_v * np.abs(S[:, i]) / st.sum_ht + np.abs(T[:, i] * q) / t)
            ks = plate_k(cfg.web_edges, max(a, h) / min(a, h), "s")[0]
            tcr = float(plate_sigma_cr(ks, E, nu, t, min(a, h)))
            ic = int(np.argmax(tau))
            ms = _ms(tcr, tau[ic])
            web_ms[name] = min(web_ms.get(name, math.inf), ms)
            res["web"].update(ms, loads.ids[ic], y, name, tcr, float(tau[ic]))
    return BayMargins(j + 1, float(ya), float(yb), res, int(st0.n_str["top"]), int(st0.n_str["bot"]), web_ms)


def design_margins(model, design, spec, cfg: WP5Config, case_loads, ribs, x_sc, cache=None):
    """Margins of every bay of one design. Returns (bays, cache)."""
    cache = cache or StationCache(design, model.geom, spec)
    loads = case_arrays(case_loads, x_sc)
    grid = case_loads[0].y
    ac = model.ac
    bays = [bay_margins(j, ya, yb, grid, cache, loads, cfg, ac.material, ac.vn.safety_factor)
            for j, (ya, yb) in enumerate(zip(ribs[:-1], ribs[1:]))]
    return bays, cache
