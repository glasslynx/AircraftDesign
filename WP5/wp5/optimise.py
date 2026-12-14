"""WP5 minimum-mass optimiser for the sectioned, manufacturable wing box (driven by optimise_wp5.py).

Design rules (group decisions, settings in config/optimiser.toml)
* 4 sections between ribs that are needed anyway:
  root | main gear | engine pylon | fuel-tank end (tank closing rib) | tip.
* Inside a section: one nominal rib pitch, one stringer type and a constant stringer count per
  skin. The pitch is a multiple of 20 mm (300-800 mm) and does not decrease towards the tip.
  Ribs start at the inboard section rib; the last bay of a section takes the rest of the length
  (a shorter closing bay, or, if that would be shorter than half a pitch, a longer last bay).
  Every bay is checked with its real length.
* Skin: one thickness per section (top = bottom), a multiple of 0.5 mm within the concept's
  skin_mm range; it may step at the section ribs. PRESCRIBED, not optimised: the 4 equal-leg
  L-stringer types shared by all concepts.
* Spar webs: front, rear and third spar each have ONE thickness over the whole span (multiple
  of 0.5 mm), chosen by the optimiser.

What is optimised: the rib pitch, the skin thickness and the stringer type and count on each skin
per section, and the constant spar web thicknesses.

Why the problem splits into sections
    Every margin at a station depends only on the cross-section there and the loads there
    (M, S, N fixed by the load cases; the torque through the shear-centre position only).
    With the spar webs and the torque fixed, each section is optimised on its own.

Procedure (per pass; pass 2 repeats it with the torque of the new shear centre)
  1. Spar webs: the thinnest constant webs (0.5 mm steps) with every web shear-buckling margin
     >= ms_target in all sections at the LARGEST allowed pitch. Web buckling does not depend on
     the stringers, and the largest pitch is the worst case (k_s falls with a/b), so these webs
     are safe for any pitch chosen later (pass 1 uses the middle of each skin range).
  2. Per section, pitch and skin thickness (one parallel job per concept and section), for every
     pair of stringer types (top, bottom) a staircase search over the counts: going down in top
     count, the smallest feasible bottom count (more stringers never lowers a margin). The
     lightest feasible (skin, types, counts) per pitch is kept.
     The mass is linear in the counts, so a candidate that is not lighter than the best one so far
     is skipped without computing its margins; a skin whose lightest possible layout is already
     heavier than the best of the skins tried before is skipped the same way.
  3. Per concept the lightest combination of section pitches that does not decrease outboard.
Search windows ([search] in the toml, ignored with --full): each section only tries the pitches,
skins, stringer types and counts around the optimum of the full search, to keep the run short.
After the last pass each spar web is thinned in 0.5 mm steps while every margin (all modes, all
sections, at the chosen pitches and stringers) stays >= ms_target. The result is written to
config/designs_wp5.toml and checked by the full WP5 analysis (run_wp5.py).
"""
from __future__ import annotations

import itertools
import math
import os
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

import numpy as np

from wp4.design import MM, SpanwiseVar, design_from_dict
from wp4.model import build_model
from wp4.verify import evaluate_design

from columnbuckling import StringerSpec
from .inputs import load_config
from .layout import pitch_ribs, type_area_mm2
from .margins import MODES, StationCache, bay_margins, case_arrays

MS_CAP = 5.0
_D = 1e-6
SPAR_KEYS = {"front spar": "t_front_spar_mm", "rear spar": "t_rear_spar_mm", "mid spar": "mid_spar_t_mm"}
SPAR_NAME = {v: k.replace("mid", "third") for k, v in SPAR_KEYS.items()}


# --------------------------------------------------------------------------- #
#  settings                                                                    #
# --------------------------------------------------------------------------- #
@dataclass
class Concept:
    name: str
    label: str
    philosophy: str
    skins: list                    # allowed skin thicknesses [mm] (top = bottom), full search
    skin_window: list              # per section: skins actually searched ([search] in the toml)
    count_range: tuple             # stringers per skin per section (lo, hi), full search
    count_window: list             # per section (lo, hi) actually searched ([search] in the toml)
    third_spar: dict | None        # {"x_c": .., "end": section rib name or y [m]}


@dataclass
class Opts:
    bounds_y: list                 # section ribs [m]
    names: list
    pitches: list                  # all allowed nominal pitches [m]
    monotonic: bool
    types: dict                    # name -> (leg, wall) [mm]
    sec_pitches: list              # per section: pitches searched [m]
    sec_types: list                # per section: stringer types searched
    narrowed: bool                 # True = [search] windows used, False = full search (--full)
    concepts: list
    spar: tuple                    # bounds [mm]
    spar_step: float               # [mm]
    ms_target: float
    passes: int
    workers: int


def section_bounds(ac, spec) -> tuple[list, list]:
    y1 = ac.planform.half_span
    named = {"root": ac.planform.y_root, "tip": y1, "gear": ac.gear.y, "pylon": ac.engine.y_engine,
             "tank_end": ac.fuel.tank_eta_end * y1}
    ys, names = [], []
    for b in spec:
        ys.append(float(named[b]) if isinstance(b, str) else float(b))
        names.append(b if isinstance(b, str) else f"{float(b):.3f} m")
    return ys, names


def load_opts(oc: dict, ac, full: bool = False) -> Opts:
    """Settings from optimiser.toml. Unless full=True, the [search] windows narrow the pitches,
    stringer types, counts and skins tried per section (the full ranges stay the hard limits)."""
    sec, st, sp, so = oc["sections"], oc["stringers"], oc["spars"], oc["solver"]
    ys, names = section_bounds(ac, sec["boundaries"])
    ns = len(ys) - 1
    lo, hi = sec["pitch_mm"]
    step = float(sec["pitch_step_mm"])
    grid = lambda a, b: [p * 1e-3 for p in np.arange(a, b + 1e-9, step)]
    pitches = grid(lo, hi)
    types = {k: (float(v[0]), float(v[1])) for k, v in st["types"].items()}
    se = {} if full else oc.get("search", {})
    narrowed = bool(se)
    sec_p = [grid(max(lo, a), min(hi, b)) for a, b in se["pitch_mm"]] if "pitch_mm" in se else [pitches] * ns
    sec_t = [list(t) for t in se["types"]] if "types" in se else [list(types)] * ns
    concepts = []
    for c in oc["concept"]:
        cr = tuple(int(v) for v in c["stringer_count"])
        w = se.get("count", {}).get(c["name"])
        cw = [(max(cr[0], int(a)), min(cr[1], int(b))) for a, b in w] if w else [cr] * ns
        sk_step = float(oc["skin"]["step_mm"])
        sgrid = lambda a, b: [round(float(t), 3) for t in np.arange(a, b + 1e-9, sk_step)]
        skins = sgrid(*c["skin_mm"])
        ws = se.get("skin", {}).get(c["name"])
        sw = [[t for t in sgrid(a, b) if skins[0] - 1e-9 <= t <= skins[-1] + 1e-9] for a, b in ws] if ws else [skins] * ns
        concepts.append(Concept(c["name"], c.get("label", c["name"]), c.get("philosophy", ""), skins, sw,
                                cr, cw, c.get("third_spar")))
    for name, v in (("pitch_mm", sec_p), ("types", sec_t)):
        if len(v) != ns:
            raise ValueError(f"optimiser.toml [search] {name} needs {ns} entries (one per section)")
    return Opts(ys, names, pitches, bool(sec.get("monotonic", True)), types, sec_p, sec_t, narrowed, concepts,
                tuple(sp["t_mm"]), float(sp["step_mm"]), float(so["ms_target"]), int(so["passes"]),
                int(oc.get("workers", 0)))


def _round_up(v, step):
    return round(math.ceil(v / step - 1e-9) * step, 6)


# --------------------------------------------------------------------------- #
#  layout of one concept                                                       #
# --------------------------------------------------------------------------- #
@dataclass
class Layout:
    c: Concept
    mid_sections: int               # number of inboard sections with the third spar (0 = none)
    pitch: list                     # per section [m]
    skin: list                      # per section [mm], top = bottom
    type_top: list
    type_bot: list
    n_top: list
    n_bot: list
    spars: dict                     # key -> constant thickness [mm]
    mass: list = field(default_factory=list)

    @property
    def name(self):
        return self.c.name

    def section_spars(self, s) -> dict:
        return {k: v for k, v in self.spars.items() if k != "mid_spar_t_mm" or s < self.mid_sections}


def start_layout(c: Concept, opts: Opts) -> Layout:
    ns = len(opts.bounds_y) - 1
    mid = 0
    spars = {"t_front_spar_mm": 8.0, "t_rear_spar_mm": 8.0}
    if c.third_spar:
        end = c.third_spar["end"]
        mid = opts.names.index(end) if isinstance(end, str) else int(np.argmin([abs(y - end) for y in opts.bounds_y]))
        spars["mid_spar_t_mm"] = 8.0
    big = max(opts.types, key=lambda k: opts.types[k][0] * opts.types[k][1])
    hi = [w[1] for w in c.count_window]
    return Layout(c, mid, [p[len(p) // 2] for p in opts.sec_pitches], [w[len(w) // 2] for w in c.skin_window],
                  [big] * ns, [big] * ns, list(hi), list(hi), spars, [0.0] * ns)


def layout_table(L: Layout, opts: Opts, half_span: float) -> dict:
    """The [[design]] table of a layout (format: wp5/layout.py)."""
    c = L.c
    d = {"name": c.name, "label": c.label, "philosophy": c.philosophy,
         "t_front_spar_mm": L.spars["t_front_spar_mm"], "t_rear_spar_mm": L.spars["t_rear_spar_mm"]}
    if L.mid_sections:
        d["mid_spar"] = {"x_c": float(c.third_spar["x_c"]), "eta_end": opts.bounds_y[L.mid_sections] / half_span,
                         "t_mm": L.spars["mid_spar_t_mm"]}
    d["sections"] = {"y_m": [round(y, 4) for y in opts.bounds_y],
                     "pitch_mm": [round(p * 1e3) for p in L.pitch],
                     "t_skin_mm": [float(t) for t in L.skin],
                     "n_stringers_top": list(L.n_top), "n_stringers_bottom": list(L.n_bot),
                     "stringer_top": list(L.type_top), "stringer_bottom": list(L.type_bot)}
    used = set(L.type_top) | set(L.type_bot)
    d["stringer_types"] = {k: list(opts.types[k]) for k in sorted(opts.types) if k in used}
    return d


# --------------------------------------------------------------------------- #
#  one section                                                                 #
# --------------------------------------------------------------------------- #
class SectionModel:
    def __init__(self, model, cfg, case_loads, opts: Opts):
        self.m, self.cfg, self.cl, self.o = model, cfg, case_loads, opts
        self.ac, self.y1 = model.ac, model.ac.planform.half_span
        self._loads = {}

    def loads(self, key, x_sc):
        if key not in self._loads:
            self._loads = {key: case_arrays(self.cl, x_sc)}
        return self._loads[key]

    def bays(self, s, pitch, skin, spars: dict, tt, tb, n_top, n_bot, mid_xc, loads):
        """(mass [kg, both wings], list of BayMargins) of section s."""
        ya, yb = self.o.bounds_y[s], self.o.bounds_y[s + 1]
        (ht, wt), (hb, wb) = self.o.types[tt], self.o.types[tb]
        d = {"name": "sec", "n_stringers_top": int(n_top), "n_stringers_bottom": int(n_bot),
             "A_stringer_top_mm2": 100.0, "A_stringer_bottom_mm2": 100.0,
             "t_skin_top_mm": skin, "t_skin_bottom_mm": skin,
             "t_front_spar_mm": spars["t_front_spar_mm"], "t_rear_spar_mm": spars["t_rear_spar_mm"]}
        if "mid_spar_t_mm" in spars:
            d["mid_spar"] = {"x_c": mid_xc, "eta_end": 1.0, "t_mm": spars["mid_spar_t_mm"]}
        c = lambda v: SpanwiseVar.const(v * MM)
        spec = StringerSpec("dims", dims={"top": (c(ht), c(ht), c(wt)), "bot": (c(hb), c(hb), c(wb))})
        cache = StationCache(spec.apply(design_from_dict(d)), self.m.geom, spec)
        ribs = np.array([ya] + pitch_ribs(ya, yb, pitch))
        mat, sf = self.ac.material, self.ac.vn.safety_factor
        empty = np.array([])
        bays = [bay_margins(j, a, b, empty, cache, loads, self.cfg, mat, sf)
                for j, (a, b) in enumerate(zip(ribs[:-1], ribs[1:]))]
        ys = np.array([v for a, b in zip(ribs[:-1], ribs[1:]) for v in (a + _D, b - _D)])
        area = np.array([cache(y).area for y in ys])
        m_box = 2 * mat.rho * float(np.trapezoid(area, ys))
        m_rib = 2 * sum(mat.rho * self.cfg.t_rib * self.cfg.rib_solidity * cache(y - _D).A_enc for y in ribs[1:])
        return m_box + m_rib, bays

    def evaluate(self, s, pitch, skin, spars, tt, tb, n_top, n_bot, mid_xc, loads):
        """(mass [kg, both wings], MS array (bays x modes)) of section s."""
        m, bays = self.bays(s, pitch, skin, spars, tt, tb, n_top, n_bot, mid_xc, loads)
        return m, np.array([[min(b.modes[k].MS, MS_CAP) for k in MODES] for b in bays])


def _web_ms(sm: SectionModel, L: Layout, pitch, mid_xc, loads) -> dict:
    """Lowest web shear-buckling MS of every spar over all sections (key -> MS)."""
    out = {k: math.inf for k in L.spars}
    t0 = next(iter(sm.o.types))
    for s in range(len(sm.o.bounds_y) - 1):
        _, bays = sm.bays(s, pitch, L.skin[s], L.section_spars(s), t0, t0, 10, 10, mid_xc, loads)
        for b in bays:
            for name, ms in b.web_ms.items():
                out[SPAR_KEYS[name]] = min(out[SPAR_KEYS[name]], ms)
    return out


def size_spars(sm: SectionModel, L: Layout, mid_xc, loads) -> dict:
    """Thinnest constant spar webs with every web shear-buckling MS >= target at the largest pitch.
    tau_cr ~ t^2 and tau ~ 1/t, so MS ~ t^3: the first guess is t (target/MS)^(1/3), then
    any web still short is thickened in 0.5 mm steps."""
    o, p = sm.o, max(sm.o.pitches)
    lo, hi = o.spar
    L.spars = {k: 5.0 for k in L.spars}
    ms = _web_ms(sm, L, p, mid_xc, loads)
    L.spars = {k: min(hi, max(lo, _round_up(5.0 * (o.ms_target / ms[k]) ** (1 / 3), o.spar_step))) for k in L.spars}
    for _ in range(40):
        ms = _web_ms(sm, L, p, mid_xc, loads)
        short = [k for k in L.spars if ms[k] < o.ms_target and L.spars[k] < hi]
        if not short:
            break
        for k in short:
            L.spars[k] = min(hi, max(L.spars[k] + o.spar_step,
                                     _round_up(L.spars[k] * (o.ms_target / ms[k]) ** (1 / 3), o.spar_step)))
    return dict(L.spars)


def layout_ok(sm: SectionModel, L: Layout, mid_xc, loads) -> bool:
    """Every margin of every section >= target for the layout as it stands."""
    for s in range(len(sm.o.bounds_y) - 1):
        _, ms = sm.evaluate(s, L.pitch[s], L.skin[s], L.section_spars(s), L.type_top[s], L.type_bot[s],
                            L.n_top[s], L.n_bot[s], mid_xc, loads)
        if float(ms.min()) < sm.o.ms_target:
            return False
    return True


def trim_spars(sm: SectionModel, L: Layout, mid_xc, loads, log=print) -> None:
    """Thin each spar web in 0.5 mm steps while the whole layout still passes (all modes)."""
    o = sm.o
    for k in sorted(L.spars, key=lambda k: -L.spars[k]):
        t0 = L.spars[k]
        while L.spars[k] - o.spar_step >= o.spar[0] - 1e-9:
            L.spars[k] -= o.spar_step
            if not layout_ok(sm, L, mid_xc, loads):
                L.spars[k] += o.spar_step
                break
        if L.spars[k] < t0:
            log(f"   {L.name}: {SPAR_NAME[k]} {t0:g} -> {L.spars[k]:g} mm at the chosen layout")


def best_stringers(sm: SectionModel, s, pitch, skin, spars, types, counts, mid_xc, loads, bound=math.inf):
    """Lightest feasible (type_top, type_bot, n_top, n_bot) for one section and pitch, or None.

    The mass is linear in the stringer counts (constant stringers along the section), so it is
    computed exactly from one reference evaluation; only the margins need a full evaluation.
    A (type, count) pair that is not lighter than the best one found so far (or than `bound`, the
    best of the skins already tried) is never checked."""
    o = sm.o
    lo, hi = counts
    L = o.bounds_y[s + 1] - o.bounds_y[s]
    rho = sm.ac.material.rho
    A = {k: type_area_mm2(*o.types[k]) * 1e-6 for k in types}
    t0 = types[0]
    m_ref = sm.bays(s, pitch, skin, spars, t0, t0, lo, lo, mid_xc, loads)[0]
    mass = lambda tt, tb, nt, nb: m_ref + 2 * rho * L * (nt * A[tt] + nb * A[tb] - lo * 2 * A[t0])
    best, n_eval = None, 0
    cap = lambda: best["mass"] if best is not None else bound
    pairs = sorted(itertools.product(types, repeat=2), key=lambda q: mass(q[0], q[1], lo, lo))
    for tt, tb in pairs:
        if mass(tt, tb, lo, lo) >= cap():
            continue
        cache = {}

        def ok(nt, nb):
            nonlocal n_eval
            if (nt, nb) not in cache:
                n_eval += 1
                _, ms = sm.evaluate(s, pitch, skin, spars, tt, tb, nt, nb, mid_xc, loads)
                cache[(nt, nb)] = float(ms.min()) >= o.ms_target
            return cache[(nt, nb)]

        if not ok(hi, hi):
            continue
        nb = lo
        for nt in range(hi, lo - 1, -1):       # staircase: smallest feasible bottom count per top count
            while nb <= hi:
                if mass(tt, tb, nt, nb) >= cap():
                    break                     # nothing lighter for this top count (nb stays a lower bound)
                if ok(nt, nb):
                    best = dict(mass=mass(tt, tb, nt, nb), type_top=tt, type_bot=tb, n_top=nt, n_bot=nb)
                    break
                nb += 1
            if nb > hi:
                break
    return best, n_eval


# --------------------------------------------------------------------------- #
#  worker processes                                                            #
# --------------------------------------------------------------------------- #
_W = {}


def _init(opts, tables):
    model = build_model()
    cfg = load_config(k_v_default=model.ac.req.k_shear)
    from .layout import expand_design
    designs = []
    for t in tables:
        dd, spec, _ = expand_design(t, model.ac.planform.half_span, check=False)
        designs.append(spec.apply(design_from_dict(dd)))
    _W.update(sm=SectionModel(model, cfg, model.case_loads(designs), opts))


def _job(args):
    """One concept and section: the best skin and stringers for every pitch in the list."""
    key, s, x_sc, pitches, skins, spars, types, counts, mid_xc = args
    sm = _W["sm"]
    loads = sm.loads((key, hash(x_sc.tobytes())), x_sc)
    t0, out, n = time.time(), [], 0
    for p in pitches:
        best = None
        for t in skins:
            b, k = best_stringers(sm, s, p, t, spars, types, counts, mid_xc, loads,
                                  best["mass"] if best else math.inf)
            n += k
            if b:
                best = dict(skin=t, **b)
        out.append(dict(pitch=p, **best) if best else dict(pitch=p, mass=math.inf))
    return key, s, out, n, time.time() - t0


# --------------------------------------------------------------------------- #
#  driver                                                                      #
# --------------------------------------------------------------------------- #
def choose_pitches(rows_per_section, opts: Opts):
    """Lightest feasible combination of section pitches, pitch not decreasing towards the tip."""
    best, best_m = None, math.inf
    ok = [[r for r in rows if math.isfinite(r["mass"])] for rows in rows_per_section]

    def rec(s, prev, acc, chosen):
        nonlocal best, best_m
        if acc >= best_m:
            return
        if s == len(ok):
            best, best_m = list(chosen), acc
            return
        for r in sorted(ok[s], key=lambda r: r["mass"]):
            if opts.monotonic and r["pitch"] < prev - 1e-9:
                continue
            chosen.append(r)
            rec(s + 1, r["pitch"], acc + r["mass"], chosen)
            chosen.pop()

    rec(0, 0.0, 0.0, [])
    return best, best_m


@dataclass
class OptResult:
    name: str
    table: dict
    mass_est: float
    rows: list                     # per section: results per pitch
    n_eval: int
    seconds: float


def optimise_all(model, cfg, oc, only=None, full=False, log=print):
    from .layout import expand_design
    t0 = time.time()
    opts = load_opts(oc, model.ac, full)
    y1 = model.ac.planform.half_span
    ns = len(opts.bounds_y) - 1
    layouts = {c.name: start_layout(c, opts) for c in opts.concepts if not only or c.name in only}
    log("sections: " + " | ".join(f"{n} {y:.3f} m" for n, y in zip(opts.names, opts.bounds_y))
        + f"; pitch {opts.pitches[0] * 1e3:.0f}-{opts.pitches[-1] * 1e3:.0f} mm in "
        f"{(opts.pitches[1] - opts.pitches[0]) * 1e3:.0f} mm steps ({len(opts.pitches)} values)")
    log("stringer types: " + ", ".join(f"{k} {h:g}x{h:g}x{t:g}" for k, (h, t) in opts.types.items())
        + "; skin ranges: " + ", ".join(f"{n} {L.c.skins[0]:g}-{L.c.skins[-1]:g} mm" for n, L in layouts.items()))

    def assembled(L):
        dd, spec, _ = expand_design(layout_table(L, opts, y1), y1, check=False)
        return spec.apply(design_from_dict(dd))

    tables0 = [layout_table(L, opts, y1) for L in layouts.values()]
    cl = model.case_loads([assembled(L) for L in layouts.values()])
    sm = SectionModel(model, cfg, cl, opts)
    x_sc = {n: evaluate_design(model.ac, assembled(L), model.geom, cl).props.x_c for n, L in layouts.items()}
    mid_xc = {n: float(L.c.third_spar["x_c"]) if L.mid_sections else 0.0 for n, L in layouts.items()}
    rows = {n: [None] * ns for n in layouts}
    n_eval = {n: 0 for n in layouts}
    nproc = opts.workers or os.cpu_count() or 1

    with ProcessPoolExecutor(max_workers=nproc, initializer=_init, initargs=(opts, tables0)) as ex:
        for p in range(opts.passes):
            for n, L in layouts.items():
                sp = size_spars(sm, L, mid_xc[n], case_arrays(cl, x_sc[n]))
                log(f"   {n}: constant spar webs " + ", ".join(f"{SPAR_NAME[k]} {v:g} mm" for k, v in sp.items())
                    + f" (web buckling at {max(opts.pitches) * 1e3:.0f} mm pitch)")
            jobs = []
            for n, L in layouts.items():
                for s in range(ns):
                    pl = opts.sec_pitches[s] if p == 0 else [L.pitch[s]]
                    jobs.append((n, s, x_sc[n], pl, L.c.skin_window[s] if p == 0 else [L.skin[s]], L.section_spars(s), opts.sec_types[s],
                                 L.c.count_window[s], mid_xc[n]))
            if p == 0:
                jobs.sort(key=lambda j: -(opts.bounds_y[j[1] + 1] - opts.bounds_y[j[1]]))
                log(f"pass 1: {'narrowed search ([search] windows)' if opts.narrowed else 'full search'}, "
                    f"{len(jobs)} jobs on {nproc} processes")
            for n, s, out, k, sec in ex.map(_job, jobs):
                n_eval[n] += k
                L = layouts[n]
                if p == 0:
                    rows[n][s] = out
                    ok = [r for r in out if math.isfinite(r["mass"])]
                    b = min(ok, key=lambda r: r["mass"]) if ok else None
                    log(f"   {n} section {s + 1}: {k} evaluations in {sec:.0f} s; " + (
                        f"lightest at {b['pitch'] * 1e3:.0f} mm, skin {b['skin']:g} mm: {b['n_top']} x {b['type_top']} / {b['n_bot']} x "
                        f"{b['type_bot']}, {b['mass']:,.0f} kg" if b else "NOTHING feasible (more stringers or skin?)"))
                elif math.isfinite(out[0]["mass"]):
                    r = out[0]
                    L.type_top[s], L.type_bot[s], L.skin[s] = r["type_top"], r["type_bot"], r["skin"]
                    L.n_top[s], L.n_bot[s], L.mass[s] = r["n_top"], r["n_bot"], r["mass"]
                else:
                    log(f"   WARNING {n} section {s + 1}: infeasible after the torque update; kept pass-1 layout")
            if p == 0:
                for n, L in layouts.items():
                    rs, _ = choose_pitches(rows[n], opts)
                    if rs is None:
                        raise RuntimeError(f"concept {n}: no feasible layout with non-decreasing pitch; "
                                           "raise the stringer count range or the skin range")
                    L.pitch = [r["pitch"] for r in rs]
                    L.skin = [r["skin"] for r in rs]
                    L.type_top, L.type_bot = [r["type_top"] for r in rs], [r["type_bot"] for r in rs]
                    L.n_top, L.n_bot = [r["n_top"] for r in rs], [r["n_bot"] for r in rs]
                    L.mass = [r["mass"] for r in rs]
            for n, L in layouts.items():
                x_sc[n] = evaluate_design(model.ac, assembled(L), model.geom, cl).props.x_c
            log(f"pass {p + 1} done: " + ", ".join(
                f"{n} {sum(L.mass):,.0f} kg (pitch " + "/".join(f"{q * 1e3:.0f}" for q in L.pitch) + " mm, skin "
                + "/".join(f"{t:g}" for t in L.skin) + " mm)"
                for n, L in layouts.items()))

    log("thinning the spar webs at the chosen layout")
    res = []
    for n, L in layouts.items():
        loads = case_arrays(cl, x_sc[n])
        trim_spars(sm, L, mid_xc[n], loads, log)
        L.mass = [sm.evaluate(s, L.pitch[s], L.skin[s], L.section_spars(s), L.type_top[s], L.type_bot[s],
                              L.n_top[s], L.n_bot[s], mid_xc[n], loads)[0] for s in range(ns)]
        if opts.narrowed:
            for s in range(ns):
                w, full_r = L.c.count_window[s], L.c.count_range
                for side, v in (("top", L.n_top[s]), ("bottom", L.n_bot[s])):
                    if v in w and v not in full_r:
                        log(f"   NOTE {n} section {s + 1}: {side} count {v} is on the edge of the search window "
                            f"{list(w)}; run with --full to make sure nothing lighter lies outside it")
                ps = opts.sec_pitches[s]
                if L.pitch[s] in (ps[0], ps[-1]) and L.pitch[s] not in (opts.pitches[0], opts.pitches[-1]):
                    log(f"   NOTE {n} section {s + 1}: pitch {L.pitch[s] * 1e3:.0f} mm is on the edge of the search "
                        "window; run with --full to make sure nothing lighter lies outside it")
                sw = L.c.skin_window[s]
                if L.skin[s] in (sw[0], sw[-1]) and L.skin[s] not in (L.c.skins[0], L.c.skins[-1]):
                    log(f"   NOTE {n} section {s + 1}: skin {L.skin[s]:g} mm is on the edge of the search "
                        "window; run with --full to make sure nothing lighter lies outside it")
        res.append(OptResult(n, layout_table(L, opts, y1), sum(L.mass), rows[n], n_eval[n], time.time() - t0))
    return res, opts


# --------------------------------------------------------------------------- #
#  toml writer                                                                 #
# --------------------------------------------------------------------------- #
def _fmt(v):
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{k} = {_fmt(x)}" for k, x in v.items()) + " }"
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(_fmt(x) for x in v) + "]"
    if isinstance(v, str):
        return '"""' + v + '"""' if "\n" in v or len(v) > 60 else f'"{v}"'
    if isinstance(v, float):
        return f"{v:.8g}"
    return str(v)


def write_designs_toml(tables: list, path, header: str) -> None:
    L = [header, ""]
    for d in tables:
        L += ["# " + "-" * 77, "[[design]]"]
        for k, v in d.items():
            if k not in ("mid_spar", "sections", "stringer_types"):
                L.append(f"{k} = {_fmt(v)}")
        for sub in ("mid_spar", "sections", "stringer_types"):
            if sub in d:
                L.append(f"  [design.{sub}]")
                L += [f"  {k} = {_fmt(v)}" for k, v in d[sub].items()]
        L.append("")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
