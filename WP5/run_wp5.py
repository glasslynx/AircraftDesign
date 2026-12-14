"""WP5 run file, group A11 (AE2111-I): buckling (WP5.1), tension (WP5.2) and trade-off inputs (WP5.3).

    python run_wp5.py               # everything: margins of all modes, rib-pitch study, figures, tables
    python run_wp5.py --no-sweep    # skip the rib-pitch study (faster)
    python run_wp5.py --check       # self-checks only

Options:
    --designs   PATH  wing-box designs     (default config/designs_wp5.toml, written by optimise_wp5.py;
                                            the WP4 designs: config/designs.toml)
    --stringers PATH  column settings, ribs and L-stringers for plain (WP4-format) designs
                                           (default config/stringers.toml)
    --wp5       PATH  WP5 settings         (default config/wp5.toml)
    --aircraft  PATH  aircraft inputs      (default config/aircraft.toml)
    --out       DIR   output folder        (default output/wp5/)

A WP5 design ([design.sections] + [design.stringer_types], see wp5/layout.py) brings its own ribs
(nominal pitch per section) and L-stringer types. A plain WP4-format design (config/designs.toml)
uses the ribs and the L-stringer shape of config/stringers.toml.
The minimum-mass optimiser that writes config/designs_wp5.toml is optimise_wp5.py.
The wp4/ package is used unchanged for the loads and section properties.
"""
from __future__ import annotations

import argparse
import math
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import numpy as np  # noqa: E402

from wp4.config import DEFAULT_AIRCRAFT  # noqa: E402
from wp4.design import design_from_dict  # noqa: E402
from wp4.model import build_model  # noqa: E402
from wp4.section import compute_section  # noqa: E402
from wp5 import figures as F  # noqa: E402
from wp5 import report as R  # noqa: E402
from wp5.analysis import analyse_design, best_pitch, pitch_sweep  # noqa: E402
from wp5.layout import describe, expand_design, is_sectioned  # noqa: E402
from wp5.inputs import DEFAULT_DESIGNS_WP5, DEFAULT_STRINGERS, DEFAULT_WP5, load_config  # noqa: E402
from wp5.margins import MODES, kc_ss, ks_ss, plate_sigma_cr  # noqa: E402


def self_checks(model, case_loads, results, cfg):
    res = []

    def chk(name, ok, info=""):
        res.append((name, bool(ok), info))

    # plate coefficients against Bruhn / Timoshenko values
    chk("k_c (ss) = 4.00 for a square panel", abs(kc_ss(1.0)[0] - 4.0) < 1e-12)
    chk("k_c (ss) = 4.50 at a/b = sqrt(2) (m = 1/2 cusp)", abs(kc_ss(math.sqrt(2))[0] - 4.5) < 1e-9)
    chk("k_c (ss) -> 4 for a long panel", abs(kc_ss(20.0)[0] - 4.0) < 0.01)
    chk("k_s (ss) = 9.35 square, 5.35 long", abs(ks_ss(1.0) - 9.35) < 1e-12 and abs(ks_ss(1e6) - 5.35) < 1e-6)
    s = float(plate_sigma_cr(4.0, 72.4e9, 0.33, 0.004, 0.12))
    chk("plate formula: 4 mm skin, 120 mm pitch, k_c 4 = 297.4 MPa", abs(s / 1e6 - 297.4) < 0.5, f"{s / 1e6:.1f} MPa")
    ac, sf = model.ac, model.ac.vn.safety_factor
    for name, r in results.items():
        d, dr, b0 = r["design"], r["dr"], r["bays"][0]
        # largest root normal stress (compression or tension) = WP4 yield-check stress (same beam
        # model; WP4 takes the most remote corner, which is on the tension side for unequal skins)
        i = int(np.argmax([float(c.sigma[0]) for c in dr.cases]))
        s4 = float(dr.cases[i].sigma[0])
        s5 = max(b0.modes["compr"].app, b0.modes["tension"].app)
        chk(f"{name}: largest root normal stress = WP4 σ at the root (1 %)", abs(s5 / s4 - 1) < 0.01,
            f"{s5 / 1e6:.1f} vs {s4 / 1e6:.1f} MPa")
        # web shear at the root: single cell with equal webs -> same as the WP4 tau
        if d.mid_spar is None and abs(d.t_front_spar(0) - d.t_rear_spar(0)) < 1e-12:
            t4 = max(float(c.tau[0]) for c in dr.cases)
            chk(f"{name}: root web shear = WP4 τ at the root (2 %)", abs(b0.modes["web"].app / t4 - 1) < 0.02,
                f"{b0.modes['web'].app / 1e6:.1f} vs {t4 / 1e6:.1f} MPa")
        # hand check of the root skin panel: pitch and k_c recomputed from the section
        ysk = b0.modes["skin"].y if math.isfinite(b0.modes["skin"].y) else 1e-6
        sec = compute_section(float(ysk), d, model.geom)       # at the governing station of the root bay
        pts = np.vstack([sec["corners"][0], sec["stringers_top"], sec["corners"][3]])
        if d.mid_spar is None:
            b = float(np.hypot(*(pts[1] - pts[0])))
            k = float(kc_ss(b0.L / b)[0]) if cfg.skin_edges == "ss" else None
            if k is not None:
                scr = float(plate_sigma_cr(k, ac.material.E, ac.material.nu, sec["t_skin_top"], b))
                chk(f"{name}: root front skin panel σ_cr by hand", abs(b0.modes["skin"].fail / scr - 1) < 0.02
                    or b0.modes["skin"].where != "top panel 1/" + str(len(pts) - 1),
                    f"{scr / 1e6:.1f} MPa, b = {b * 1e3:.0f} mm")
        # rib layout
        fx = [ac.engine.y_engine, ac.fuel.tank_eta_end * ac.planform.half_span] + \
             [e * ac.planform.half_span for e in d.eta_breaks()] + ([ac.gear.y] if ac.gear.include else [])
        chk(f"{name}: ribs at all fixed stations", all(np.min(np.abs(r["ribs"] - y)) < 1e-3 for y in fx))
        chk(f"{name}: every MS is positive", all(b.MS_min > 0 for b in r["bays"]))
    return res


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--aircraft", default=DEFAULT_AIRCRAFT)
    ap.add_argument("--designs", default=DEFAULT_DESIGNS_WP5)
    ap.add_argument("--stringers", default=DEFAULT_STRINGERS)
    ap.add_argument("--wp5", default=DEFAULT_WP5)
    ap.add_argument("--out", default=HERE / "output" / "wp5")
    ap.add_argument("--no-sweep", action="store_true")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    out = Path(a.out)
    figs, tabs = out / "figures", out / "tables"
    t0 = time.time()
    log = lambda m: print(f"[{time.time() - t0:5.1f} s] {m}", flush=True)

    model = build_model(a.aircraft)
    cfg = load_config(a.stringers, a.wp5, model.ac.req.k_shear)
    import tomllib
    with open(a.designs, "rb") as fh:
        tables = tomllib.load(fh)["design"]
    # WP5 (sectioned) designs bring explicit ribs and stringer types
    ribs_of, sectioned, designs = {}, {}, []
    for x in tables:
        if is_sectioned(x):
            dd, spec, ribs = expand_design(x, model.ac.planform.half_span)
            cfg.specs[x["name"]] = spec          # replaces stringers.toml for this design
            ribs_of[x["name"]], sectioned[x["name"]] = ribs, x
            designs.append(spec.apply(design_from_dict(dd)))
        else:
            designs.append(cfg.spec(x["name"]).apply(design_from_dict(x)))
    case_loads = model.case_loads(designs)
    log(f"model built: {len(case_loads)} load cases, designs {', '.join(d.name for d in designs)} from {Path(a.designs).name}")

    results = {}
    for d in designs:
        r = analyse_design(model, d, cfg, case_loads, ribs=ribs_of.get(d.name))
        results[d.name] = r
        m = r["metrics"]
        log(f"design {d.name}: {m['mass_total']:,.0f} kg (box {m['mass_box']:,.0f} + ribs {m['mass_ribs']:,.0f}), "
            f"{m['n_ribs_half']} ribs, min MS " + ", ".join(f"{k} {m['min_ms'][k]:.2f}" for k in MODES)
            + f" -> {'COMPLIANT' if m['compliant'] else 'NOT compliant'}")
        if d.name in sectioned:
            for line in describe(sectioned[d.name]):
                log("      " + line)

    checks = self_checks(model, case_loads, results, cfg)
    bad = [c for c in checks if not c[1]]
    for n, ok, info in checks:
        if not ok:
            print(f"   FAIL {n} ({info})")
    log(f"self-checks: {len(checks) - len(bad)}/{len(checks)} passed")
    if a.check:
        return

    sweeps = {}
    if not a.no_sweep:
        for d in designs:
            sweeps[d.name] = pitch_sweep(model, d, cfg, case_loads, results[d.name]["cache"])
            bp = best_pitch(sweeps[d.name])
            log(f"rib-pitch study {d.name}: largest pitch with all buckling MS >= 1: "
                + (f"{bp['pitch'] * 1e3:.0f} mm ({bp['n_ribs']} ribs, {bp['mass_total']:,.0f} kg)" if bp else "none"))

    paths = []
    for name, r in results.items():
        R.write_bay_csv(name, r["bays"], tabs / f"margins_{name}.csv")
        paths += [F.fig_mode(name, r["bays"], r["ribs"], m, figs) for m in MODES]
        paths.append(F.fig_all_modes(name, r["bays"], r["ribs"], figs))
    final = cfg.final if cfg.final in results else min(results, key=lambda n: results[n]["metrics"]["mass_total"])
    paths.append(F.fig_all_modes(final, results[final]["bays"], results[final]["ribs"], figs, "ms_final_all_modes.png"))
    paths.append(F.fig_min_all_designs(results, figs))
    fixed_y = [float(f.split(" m")[0]) for f in results[final]["fixed"]]   # "2.403 m: main gear" -> 2.403
    paths.append(F.fig_stiffness(results, final, fixed_y, figs))
    paths += F.fig_k_curves(figs)
    paths.append(F.fig_rib_layout(model.ac, model.geom, results, figs))
    s0 = R.stringer_dims(cfg, results[final]["design"], (0.0,))[0]
    paths.append(F.fig_l_stringer(s0["a"], s0["b"], s0["t"], figs, f"Design {final}, root stringer"))
    paths.append(F.fig_cross_sections([r["dr"] for r in results.values()], model.geom, figs))
    if sweeps:
        paths.append(F.fig_sweep(sweeps, figs))
    R.write_latex(results, cfg, model, out / "latex")
    R.write_summary(results, sweeps, checks, cfg, model, out / "WP5_results.md")
    if sectioned:
        R.write_design_table(sectioned, {n: results[n] for n in sectioned}, out / "latex" / "tab_options.tex")   # replaces the plain options table
    if sectioned:   # add the sectioned layouts to the summary
        txt = ["", "## Sectioned layouts (ribs, stringer counts and types per section)", ""]
        for n, x in sectioned.items():
            txt += [f"**{n}** (stringer types: " + ", ".join(f"{k} = {v[0]:g} x {v[0]:g} x {v[1]:g} mm"
                                                               for k, v in x["stringer_types"].items()) + ")", ""]
            txt += [f"- {line}" for line in describe(x)] + [""]
        with open(out / "WP5_results.md", "a", encoding="utf-8") as fh:
            fh.write("\n".join(txt) + "\n")
    log(f"done: {len(paths)} figures; read {out / 'WP5_results.md'}")


if __name__ == "__main__":
    main()
