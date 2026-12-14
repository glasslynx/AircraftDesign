"""WP5 figures (output/wp5/figures/). File names match the WP5 report template (figures/wp5/...)."""
from __future__ import annotations

import shutil
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

from .inputs import l_section  # noqa: E402
from .margins import MODE_LABEL, MODES, kc_clamped, kc_ss, ks_clamped, ks_ss  # noqa: E402

COLORS = {"A": "#1f77b4", "B": "#d62728", "C": "#2ca02c"}
MODE_COLORS = {"web": "#9467bd", "skin": "#ff7f0e", "column": "#1f77b4", "compr": "#2ca02c", "tension": "#7f7f7f"}
FILE = {"web": "ms_web_{}.png", "skin": "ms_skin_{}.png", "column": "column_buckling_{}.png",
        "compr": "ms_compr_{}.png", "tension": "ms_tension_{}.png"}
Y_CAP = 5.0


def _save(fig, out: Path, name: str) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    p = out / name
    fig.savefig(p, dpi=160, bbox_inches="tight")
    plt.close(fig)
    return p


def _c(name, i=0):
    return COLORS.get(name, f"C{i}")


def _steps(bays, mode):
    x = np.array([[b.y_in, b.y_out] for b in bays]).ravel()
    v = np.repeat([min(b.modes[mode].MS, 1e6) for b in bays], 2)
    return x, v


def _finish(ax, vmax, ylabel=True):
    ax.axhline(1.0, color="k", lw=1.2, ls="--", label="MS = 1")
    ax.set_ylim(0, min(Y_CAP, max(1.6, vmax * 1.1)))
    ax.set_xlabel("spanwise position y [m]")
    if ylabel:
        ax.set_ylabel("margin of safety  σ_fail / σ_applied  [-]")
    ax.grid(alpha=0.3)


def fig_mode(name, bays, ribs, mode, out) -> Path:
    """One mode, one design: step plot per bay (reader deliverable WP5.1 c / WP5.2 b)."""
    fig, ax = plt.subplots(figsize=(8, 4.0))
    x, v = _steps(bays, mode)
    ax.plot(x, v, color=_c(name), lw=1.9, label=f"design {name}")
    for yr in ribs:
        ax.axvline(yr, color="grey", lw=0.4, alpha=0.5)
    w = min(bays, key=lambda b: b.modes[mode].MS)
    r = w.modes[mode]
    ax.annotate(f"min MS {r.MS:.2f}\nbay {w.bay}, {r.case}\n{r.where}",
                ((w.y_in + w.y_out) / 2, min(r.MS, Y_CAP * 0.95)), xytext=(18, 22), textcoords="offset points",
                fontsize=8, arrowprops=dict(arrowstyle="->", lw=0.8))
    _finish(ax, float(np.nanmax(np.minimum(v, Y_CAP))))
    ax.legend(loc="upper left", fontsize=8)
    ax.set_title(f"Design {name}: {MODE_LABEL[mode]} (grey lines = ribs; values above {Y_CAP:g} clipped)",
                 fontsize=10)
    return _save(fig, out, FILE[mode].format(name))


def fig_all_modes(name, bays, ribs, out, fname=None) -> Path:
    fig, ax = plt.subplots(figsize=(8.5, 4.4))
    for m in MODES:
        x, v = _steps(bays, m)
        ax.plot(x, v, color=MODE_COLORS[m], lw=1.7, label=MODE_LABEL[m])
    for yr in ribs:
        ax.axvline(yr, color="grey", lw=0.4, alpha=0.5)
    _finish(ax, Y_CAP)
    ax.legend(loc="upper left", fontsize=8, ncol=2)
    w = min(bays, key=lambda b: b.MS_min)
    ax.set_title(f"Design {name}: margin of safety per bay, all failure modes "
                 f"(min {w.MS_min:.2f}, {MODE_LABEL[w.governing]}, bay {w.bay})", fontsize=10)
    return _save(fig, out, fname or f"ms_all_modes_{name}.png")


def fig_min_all_designs(results, out) -> Path:
    fig, ax = plt.subplots(figsize=(8, 4.0))
    for i, (name, r) in enumerate(results.items()):
        x = np.array([[b.y_in, b.y_out] for b in r["bays"]]).ravel()
        v = np.repeat([b.MS_min for b in r["bays"]], 2)
        ax.plot(x, v, color=_c(name, i), lw=1.8, label=f"design {name}")
    _finish(ax, Y_CAP)
    ax.legend(loc="upper left", fontsize=8)
    ax.set_title("Lowest margin of any failure mode per bay", fontsize=10)
    return _save(fig, out, "ms_min_all_designs.png")


def fig_k_curves(out) -> list[Path]:
    r = np.linspace(0.3, 5, 400)
    fig, ax = plt.subplots(figsize=(5.5, 3.6))
    ax.plot(r, kc_ss(r), "k-", label="all edges simply supported (used)")
    ax.plot(r, kc_clamped(r), "k--", label="unloaded edges clamped (option)")
    ax.set_ylim(0, 15)
    ax.set_xlabel("panel aspect ratio a/b  (a = rib pitch, b = stringer pitch)")
    ax.set_ylabel("k_c [-]")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    ax.set_title("Compression buckling coefficient (Bruhn Fig. C5.2)", fontsize=10)
    p1 = _save(fig, out, "kc_curve.png")
    r = np.linspace(1, 5, 300)
    fig, ax = plt.subplots(figsize=(5.5, 3.6))
    ax.plot(r, ks_ss(r), "k-", label="hinged edges: 5.35 + 4 (b/a)² (used)")
    ax.plot(r, ks_clamped(r), "k--", label="clamped edges: 8.98 + 5.6 (b/a)² (option)")
    ax.set_ylim(0, 16)
    ax.set_xlabel("panel aspect ratio a/b  (long side / short side)")
    ax.set_ylabel("k_s [-]")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    ax.set_title("Shear buckling coefficient (Bruhn Fig. C5.11)", fontsize=10)
    return [p1, _save(fig, out, "ks_curve.png")]


def fig_rib_layout(ac, geom, results, out) -> Path:
    """Planform of the half wing with spars, ribs and the subsystem positions, one panel per design."""
    n = len(results)
    fig, axs = plt.subplots(n, 1, figsize=(10, 2.6 * n), squeeze=False)
    y = np.linspace(0, ac.planform.half_span, 200)
    xle = geom.x_LE_swept(y)
    c = geom.chord(y)
    lay = geom.layout
    for ax, (name, r) in zip(axs[:, 0], results.items()):
        ax.plot(y, -xle, "k-", lw=1.2)
        ax.plot(y, -(xle + c), "k-", lw=1.2)
        ax.plot([y[-1], y[-1]], [-xle[-1], -(xle[-1] + c[-1])], "k-", lw=1.2)
        for f, lab in ((lay.x_front_spar, "front spar"), (lay.x_rear_spar, "rear spar")):
            ax.plot(y, -(xle + f * c), color="#444", lw=1.6)
        d = r["design"]
        if d.mid_spar is not None:
            ym = y[y <= d.mid_spar.eta_end * ac.planform.half_span + 1e-9]
            ax.plot(ym, -(geom.x_LE_swept(ym) + d.mid_spar.x_c * geom.chord(ym)), color="#444", lw=1.2, ls="--")
        for yr in r["ribs"]:
            xl, cc = float(geom.x_LE_swept(yr)), float(geom.chord(yr))
            ax.plot([yr, yr], [-(xl + lay.x_front_spar * cc), -(xl + lay.x_rear_spar * cc)], color=_c(name), lw=0.9)
        marks = [(ac.engine.y_engine, "engine pylon"), (ac.fuel.tank_eta_end * ac.planform.half_span, "tank end")]
        if ac.gear.include:
            marks.append((ac.gear.y, "main gear"))
        for ym, lab in marks:
            ax.annotate(lab, (ym, -float(geom.x_LE_swept(ym))), xytext=(0, 10), textcoords="offset points",
                        ha="center", fontsize=7, arrowprops=dict(arrowstyle="-", lw=0.6))
        ax.set_aspect("equal")
        ax.set_ylabel("x [m] (aft down)")
        ax.set_title(f"Design {name}: {len(r['ribs'])} ribs per half wing (spars dark, ribs coloured)", fontsize=9)
    axs[-1, 0].set_xlabel("spanwise position y [m]")
    fig.tight_layout()
    return _save(fig, out, "rib_layout.png")


def fig_l_stringer(a, b, t, out, title="") -> Path:
    A, zb, I = l_section(a, b, t)
    s = 1e3
    fig, ax = plt.subplots(figsize=(4.4, 4.0))
    ax.fill_between([-0.4 * a * s, 1.3 * a * s], -0.25 * b * s, 0, color="#ddd", label="skin")
    poly = np.array([[0, 0], [a, 0], [a, t], [t, t], [t, b], [0, b], [0, 0]]) * s
    ax.fill(poly[:, 0], poly[:, 1], color="#4a78b5", alpha=0.85, label="stringer")
    ax.axhline(float(zb) * s, color="r", ls="--", lw=1, label=f"centroidal axis (z̄ = {float(zb) * s:.1f} mm)")
    ax.annotate("", (0, -0.12 * b * s), (a * s, -0.12 * b * s), arrowprops=dict(arrowstyle="<->"))
    ax.text(a * s / 2, -0.2 * b * s, f"a = {a * s:.1f}", ha="center", fontsize=8)
    ax.annotate("", (-0.12 * a * s, 0), (-0.12 * a * s, b * s), arrowprops=dict(arrowstyle="<->"))
    ax.text(-0.2 * a * s, b * s / 2, f"b = {b * s:.1f}", rotation=90, va="center", fontsize=8)
    ax.text(t * s * 1.6, b * s * 0.85, f"t = {t * s:.2f}", fontsize=8)
    ax.set_aspect("equal")
    ax.set_xlabel("[mm]")
    ax.legend(fontsize=7, loc="upper right")
    ax.set_title(f"{title}\nA = {float(A) * 1e6:.0f} mm², I = {float(I) * 1e12:,.0f} mm⁴", fontsize=9)
    return _save(fig, out, "l_stringer.png")


def fig_cross_sections(drs, geom, out) -> Path:
    from wp4.plots import fig_cross_sections as f
    p = f(drs, geom, out)
    q = out / "options_cross_sections.png"
    shutil.move(p, q)
    return q


def fig_sweep(sweep, out) -> Path:
    """Rib-pitch study: lowest buckling margin and total mass versus rib pitch."""
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4))
    for i, (name, rows) in enumerate(sweep.items()):
        p = [r["pitch"] * 1e3 for r in rows]
        a1.plot(p, [r["MS_buckling"] for r in rows], "o-", color=_c(name, i), label=f"design {name}")
        a2.plot(p, [r["mass_total"] for r in rows], "o-", color=_c(name, i), label=f"design {name}")
    a1.axhline(1, color="k", ls="--", lw=1)
    a1.set_xlabel("target rib pitch [mm]")
    a1.set_ylabel("lowest buckling MS (web, skin, column) [-]")
    a1.set_ylim(0, None)
    a1.grid(alpha=0.3)
    a1.legend(fontsize=8)
    a1.set_title("Buckling margin vs rib pitch", fontsize=10)
    a2.set_xlabel("target rib pitch [mm]")
    a2.set_ylabel("box + rib mass, both wings [kg]")
    a2.grid(alpha=0.3)
    a2.legend(fontsize=8)
    a2.set_title("Structural mass vs rib pitch (same skins, spars, stringers)", fontsize=10)
    fig.tight_layout()
    return _save(fig, out, "rib_pitch_sweep.png")
