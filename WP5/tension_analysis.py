"""WP5.2: tension analysis (tensile strength failure at ULTIMATE load), group A11.

    python tension_analysis.py                         # all designs, margin of safety per station
    python tension_analysis.py --ribs 0 0.1 0.2 ... 1  # also per bay (rib stations as eta = y/(b/2))

Method (reader WP5.2; crack propagation is dropped by the reader):
    applied stress   sigma(x, z) = SF * ( M (z - z_c) / I_xx + N / A )      SF = 1.5 (CS 25.303)
                     reader sign convention: M < 0 when the wing bends up, z + up,
                     N + tension  ->  sigma > 0 is TENSION, signs are kept
    failure stress   sigma_u of the material (AL2024-T81, 485 MPa), ultimate load -> no failure
    margin of safety MS = sigma_u / sigma_applied        (reader definition, failure / applied)

Points checked in every section: the four box corners (skin/spar junctions) and every
stringer (point areas on the skin lines). The stringers lie on the skin line between the
corners, so a corner always governs; they are kept in to show that explicitly.
Only tensile stress (sigma > 0) is a tension failure; compression belongs to WP5.1.
For every station the worst of all load cases is taken (envelope); with --ribs the
smallest margin inside each bay is taken (no assumption on where in the bay it sits).
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

from wp4.config import DEFAULT_AIRCRAFT, DEFAULT_DESIGNS
from wp4.design import WingBoxDesign, load_designs
from wp4.loads import CaseLoads
from wp4.model import build_model
from wp4.section import compute_section

WP5_DIR = Path(__file__).resolve().parent


# --------------------------------------------------------------------------- #
#  section points                                                             #
# --------------------------------------------------------------------------- #
def section_points(y: np.ndarray, design: WingBoxDesign, geom) -> list[dict]:
    """For every station: z_c, I_xx, A and the checked points (label, z from the chord line)."""
    out = []
    for yi in y:
        s = compute_section(float(yi), design, geom)
        FU, FL, RL, RU = s["corners"]
        pts = [("top skin / front spar corner", FU[1]), ("bottom skin / front spar corner", FL[1]),
               ("bottom skin / rear spar corner", RL[1]), ("top skin / rear spar corner", RU[1])]
        pts += [("top stringer", z) for z in s["stringers_top"][:, 1]]
        pts += [("bottom stringer", z) for z in s["stringers_bot"][:, 1]]
        out.append(dict(z_c=s["z_c"], I_xx=s["I_xx"], A=s["area"],
                        labels=[p[0] for p in pts], z=np.array([p[1] for p in pts])))
    return out


# --------------------------------------------------------------------------- #
#  tension analysis of one design                                             #
# --------------------------------------------------------------------------- #
def tension_envelope(design: WingBoxDesign, geom, case_loads: list[CaseLoads],
                     sigma_fail: float, sf: float) -> dict:
    """Largest ultimate tensile stress at every station over all load cases, and MS."""
    y = case_loads[0].y
    sec = section_points(y, design, geom)
    sigma = np.zeros(len(y))                 # 0 = no tension anywhere
    case_id = np.array(["-"] * len(y), dtype=object)
    where = np.array(["-"] * len(y), dtype=object)
    for cl in case_loads:
        M, N = cl.bending(), cl.axial()
        for i, s in enumerate(sec):
            st = sf * (M[i] * (s["z"] - s["z_c"]) / s["I_xx"] + N[i] / s["A"])
            k = int(np.argmax(st))
            if st[k] > sigma[i]:
                sigma[i], case_id[i], where[i] = st[k], cl.case.id, s["labels"][k]
    with np.errstate(divide="ignore"):
        ms = np.where(sigma > 0, sigma_fail / np.where(sigma > 0, sigma, 1.0), np.inf)
    return dict(design=design, y=y, sigma=sigma, ms=ms, case=case_id, where=where)


def per_bay(res: dict, rib_y: np.ndarray) -> list[dict]:
    """Smallest MS inside each bay [rib_y[j], rib_y[j+1]] (stations on a rib count for both bays)."""
    y, ms = res["y"], res["ms"]
    bays = []
    for a, b in zip(rib_y[:-1], rib_y[1:]):
        m = (y >= a - 1e-9) & (y <= b + 1e-9)
        if not m.any():
            continue
        i = np.flatnonzero(m)[np.argmin(ms[m])]
        bays.append(dict(y0=a, y1=b, ms=ms[i], y_crit=y[i], case=res["case"][i], where=res["where"][i]))
    return bays


# --------------------------------------------------------------------------- #
#  output                                                                     #
# --------------------------------------------------------------------------- #
def plot(results: list[dict], bays: dict, half_span: float, path: Path) -> Path:
    fig, axes = plt.subplots(1, 2, figsize=(12, 4.5))
    for r in results:
        line, = axes[0].plot(r["y"], r["sigma"] / 1e6, label=r["design"].label)
        ms = np.where(np.isfinite(r["ms"]), r["ms"], np.nan)
        axes[1].plot(r["y"], ms, color=line.get_color(), lw=1.2,
                     alpha=0.35 if bays else 1.0, label=None if bays else r["design"].label)
        if bays:
            b = bays[r["design"].name]
            axes[1].stairs([x["ms"] for x in b], [b[0]["y0"]] + [x["y1"] for x in b],
                           color=line.get_color(), lw=2, label=r["design"].label + " (per bay)")
    axes[0].set(xlabel="spanwise position y [m]", ylabel="max tensile stress at ultimate load [MPa]",
                title="Applied tensile stress (1.5 x limit), envelope of all load cases")
    axes[1].axhline(1.0, color="k", ls="--", lw=1, label="MS = 1 (failure)")
    axes[1].set(xlabel="spanwise position y [m]", ylabel="margin of safety  sigma_u / sigma_applied [-]",
                title="Tensile strength margin of safety", ylim=(0, 6), xlim=(0, half_span))
    axes[0].set_xlim(0, half_span)
    for ax in axes:
        ax.grid(alpha=0.3)
        ax.legend(fontsize=8)
    fig.tight_layout()
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=200)
    plt.close(fig)
    return path


def write_csv(results: list[dict], path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["design", "y_m", "sigma_tension_ult_MPa", "MS", "governing_case", "location"])
        for r in results:
            for i in range(len(r["y"])):
                w.writerow([r["design"].name, f"{r['y'][i]:.4f}", f"{r['sigma'][i] / 1e6:.2f}",
                            f"{r['ms'][i]:.4f}" if np.isfinite(r["ms"][i]) else "inf",
                            r["case"][i], r["where"][i]])
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--aircraft", default=DEFAULT_AIRCRAFT)
    ap.add_argument("--designs", default=DEFAULT_DESIGNS)
    ap.add_argument("--ribs", type=float, nargs="*", default=None,
                    help="rib stations as eta = y/(b/2), from 0 to 1 (WP5.3 rib spacing)")
    ap.add_argument("--out", default=WP5_DIR / "output")
    a = ap.parse_args(argv)
    out = Path(a.out)

    model = build_model(a.aircraft)
    ac = model.ac
    designs = load_designs(a.designs)
    sf, sigma_u = ac.vn.safety_factor, ac.material.sigma_u
    extra_eta = tuple(a.ribs) if a.ribs else ()
    y = model.loads.grid(tuple(sorted({e for d in designs for e in d.eta_breaks()} | set(extra_eta))))
    case_loads = [model.loads.build(c, y) for c in model.cases]
    half = ac.planform.half_span
    print(f"{len(case_loads)} load cases, {len(y)} stations, SF = {sf}, "
          f"failure stress sigma_u = {sigma_u / 1e6:.0f} MPa ({ac.material.name})")

    results = [tension_envelope(d, model.geom, case_loads, sigma_u, sf) for d in designs]
    bays = {}
    if a.ribs:
        rib_y = np.asarray(sorted(a.ribs)) * half
        bays = {r["design"].name: per_bay(r, rib_y) for r in results}

    for r in results:
        i = int(np.argmin(r["ms"]))
        print(f"\nDesign {r['design'].label}")
        print(f"  min MS = {r['ms'][i]:.3f} at y = {r['y'][i]:.2f} m, {r['case'][i]}, {r['where'][i]}"
              f"  (sigma_applied = {r['sigma'][i] / 1e6:.0f} MPa)")
        print(f"  status: {'OK (MS > 1)' if r['ms'][i] > 1 else 'FAILS (MS <= 1)'}")
        for b in bays.get(r["design"].name, []):
            print(f"    bay {b['y0']:6.2f}-{b['y1']:6.2f} m: MS = {b['ms']:.3f} at y = {b['y_crit']:.2f} m"
                  f" ({b['case']}, {b['where']})")

    fig = plot(results, bays, half, out / "figures" / "tension_margin_of_safety.png")
    tab = write_csv(results, out / "tables" / "tension_margin_of_safety.csv")
    print(f"\nfigure: {fig}\ntable:  {tab}")
    return results


if __name__ == "__main__":
    main()

