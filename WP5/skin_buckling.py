import numpy as np
import math
import tomllib
import csv

from wp4.config import WP4_DIR
from wp4.design import load_designs
from wp4.model import build_model
from wp4.section import compute_section


# =========================================================================
# SETTINGS
# =========================================================================
DESIGNS_FILE   = WP4_DIR / "config" / "designs.toml"
STRINGERS_FILE = WP4_DIR / "config" / "stringers.toml"
OUT_DIR        = WP4_DIR / "output" / "skin_buckling"

INCLUDE_AXIAL   = True
SAMPLES_PER_BAY = 5
KC_TABLE        = None

COLORS = {"A": "#1f77b4", "B": "#d62728", "C": "#2ca02c"}


# =========================================================================
# BUCKLING COEFFICIENT AND CRITICAL STRESS
# =========================================================================
def kc_simply_supported(a_over_b, m_max=50):
    r = np.atleast_1d(np.asarray(a_over_b, dtype=float))[:, None]
    m = np.arange(1, m_max + 1)[None, :]
    return ((m / r + r / m) ** 2).min(axis=1)


def compressive_buckling_coefficient(a_over_b):
    if KC_TABLE is None:
        return kc_simply_supported(a_over_b)
    return np.interp(np.atleast_1d(a_over_b), KC_TABLE[0], KC_TABLE[1])


def skin_crit(k_c, E, v, t, b):
    sigma_cr = ((math.pi**2 * np.asarray(k_c) * E) / (12 * (1 - v**2))) * (np.asarray(t) / np.asarray(b))**2
    return sigma_cr


def margin_of_safety(sigma_applied, sigma_cr):
    ms = np.full_like(sigma_cr, np.inf)
    mask = sigma_applied > 0
    ms[mask] = sigma_cr[mask] / sigma_applied[mask]
    return ms


# =========================================================================
# RIB POSITIONS
# =========================================================================
def rib_positions(ac, design, stringers_file=STRINGERS_FILE):
    with open(stringers_file, "rb") as fh:
        ribs_cfg = tomllib.load(fh)["ribs"]
    half_span = ac.planform.half_span

    p = ribs_cfg["pitch_mm"]
    if isinstance(p, (int, float)):
        pitch = lambda eta: float(p) * 1e-3
    else:
        pitch = lambda eta: float(np.interp(eta, p["eta"], p["val"])) * 1e-3

    fixed = [ac.planform.y_root, half_span, ac.engine.y_engine, ac.fuel.tank_eta_end * half_span]
    fixed += [float(y) for y in ribs_cfg.get("extra_y_m", [])]
    if ac.gear.include:
        fixed.append(ac.gear.y)
    fixed += [eta * half_span for eta in design.eta_breaks()]
    fixed = np.unique(np.clip(np.round(fixed, 9), ac.planform.y_root, half_span))
    fixed = fixed[np.concatenate([[True], np.diff(fixed) > 1e-6])]

    ribs = [fixed[0]]
    for y0, y1 in zip(fixed[:-1], fixed[1:]):
        p_min = min(pitch(y0 / half_span), pitch(y1 / half_span))
        n = max(1, math.ceil((y1 - y0) / p_min - 1e-9))
        ribs += list(np.linspace(y0, y1, n + 1)[1:])
    return np.array(ribs)


# =========================================================================
# SKIN PANELS
# =========================================================================
def skin_panels(section, design, skin):
    UL, BL, BR, UR = section["corners"]

    if skin == "top":
        P, Q = UL, UR
        stringers = section["stringers_top"]
        t = section["t_skin_top"]
    else:
        P, Q = BL, BR
        stringers = section["stringers_bot"]
        t = section["t_skin_bot"]

    x_edges = [P[0], Q[0], *stringers[:, 0]]
    if section["n_cells"] == 2:
        x_edges.append(design.mid_spar.x_c * section["chord"])
    x_edges = np.unique(np.round(x_edges, 12))
    z_edges = P[1] + (Q[1] - P[1]) * (x_edges - P[0]) / (Q[0] - P[0])

    b = np.hypot(np.diff(x_edges), np.diff(z_edges))
    return b, z_edges[:-1], z_edges[1:], t


# =========================================================================
# APPLIED STRESS
# =========================================================================
def skin_stress(M, N, z, z_c, I_xx, A_tot, safety_factor):
    sigma = -safety_factor * (M * (z - z_c) / I_xx + N / A_tot)
    return sigma


# =========================================================================
# MARGINS PER BAY
# =========================================================================
def skin_margins_per_bay(ac, design, geom, case_loads, ribs):
    E = ac.material.E
    v = ac.material.nu
    safety_factor = ac.vn.safety_factor
    rows = []

    for i, (y0, y1) in enumerate(zip(ribs[:-1], ribs[1:])):
        y_bay = np.linspace(y0 + 1e-6, y1 - 1e-6, SAMPLES_PER_BAY)
        sections = [compute_section(float(y), design, geom) for y in y_bay]
        a = y1 - y0

        for skin in ("top", "bot"):
            panels = [skin_panels(sec, design, skin) for sec in sections]
            b = np.max([p[0] for p in panels], axis=0)
            t = min(p[3] for p in panels)
            k_c = compressive_buckling_coefficient(a / b)
            sigma_cr = skin_crit(k_c, E, v, t, b)

            worst = {"MS": np.inf, "panel": 0, "sigma": 0.0, "case": "-"}
            for cl in case_loads:
                M = np.interp(y_bay, cl.y, cl.bending())
                if INCLUDE_AXIAL:
                    N = -cl.F_axial * (y_bay < cl.y_engine)
                else:
                    N = np.zeros_like(y_bay)

                sigma = np.zeros_like(b)
                for k, sec in enumerate(sections):
                    _, z_left, z_right, _ = panels[k]
                    for z in (z_left, z_right):
                        s = skin_stress(M[k], N[k], z, sec["z_c"], sec["I_xx"], sec["area"], safety_factor)
                        sigma = np.maximum(sigma, s)

                ms = margin_of_safety(sigma, sigma_cr)
                j = int(np.argmin(ms))
                if ms[j] < worst["MS"]:
                    worst = {"MS": float(ms[j]), "panel": j, "sigma": float(sigma[j]), "case": cl.case.id}

            j = worst["panel"]
            rows.append({
                "design": design.name,
                "bay": i + 1,
                "skin": skin,
                "y_start_m": y0,
                "y_end_m": y1,
                "a_mm": a * 1e3,
                "panel": j,
                "b_mm": b[j] * 1e3,
                "t_mm": t * 1e3,
                "a_over_b": a / b[j],
                "k_c": float(k_c[j]),
                "sigma_cr_MPa": sigma_cr[j] / 1e6,
                "sigma_MPa": worst["sigma"] / 1e6,
                "MS": worst["MS"],
                "critical_case": worst["case"],
            })
    return rows


# =========================================================================
# CHECKS
# =========================================================================
def checks():
    cases = [
        ("k_c(a/b = 1) = 4",         kc_simply_supported(1.0)[0], 4.0),
        ("k_c(a/b = 3) = 4",         kc_simply_supported(3.0)[0], 4.0),
        ("k_c(a/b = sqrt 2) = 4.5",  kc_simply_supported(math.sqrt(2))[0], 4.5),
        ("k_c(a/b = 0.5) = 6.25",    kc_simply_supported(0.5)[0], 6.25),
        ("k_c(a/b = 20) = 4",        kc_simply_supported(20.0)[0], 4.0),
        ("sigma_cr = 190.07 MPa",    skin_crit(4.0, 72.4e9, 0.33, 0.004, 0.150) / 1e6, 190.07),
    ]
    for name, value, reference in cases:
        ok = abs(value - reference) / reference < 1e-3
        print(f"  check {'ok  ' if ok else 'FAIL'} {name}: {float(value):.4f}")


# =========================================================================
# PLOTS
# =========================================================================
def plot_margins(rows, ribs, label="", ax=None):
    import matplotlib.pyplot as plt

    if ax is None:
        _, ax = plt.subplots(figsize=(8, 4.2))
    color = COLORS.get(rows[0]["design"])
    for skin, ls, text in (("top", "-", "top skin (n > 0)"), ("bot", "--", "bottom skin (n < 0)")):
        ms = np.array([r["MS"] for r in rows if r["skin"] == skin])
        ax.stairs(np.where(np.isfinite(ms), ms, np.nan), ribs, color=color, linestyle=ls, linewidth=1.6,
                  label=f"{label}{text}")
    ax.axhline(1.0, color="k", linestyle="--", linewidth=1)
    ax.set_yscale("log")
    ax.set_xlim(ribs[0], ribs[-1])
    ax.set_xlabel("Spanwise position y [m]")
    ax.set_ylabel("Margin of safety [-]")
    ax.grid(True, which="both", linestyle=":", alpha=0.6)
    return ax


# =========================================================================
# RUN
# =========================================================================
if __name__ == "__main__":
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    model = build_model()
    designs = load_designs(DESIGNS_FILE)
    case_loads = model.case_loads(designs)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    print(f"{len(case_loads)} load cases, {len(designs)} designs")
    checks()

    fig_all, ax_all = plt.subplots(figsize=(8, 4.5))
    for d in designs:
        ribs = rib_positions(model.ac, d)
        rows = skin_margins_per_bay(model.ac, d, model.geom, case_loads, ribs)

        with open(OUT_DIR / f"skin_buckling_{d.name}.csv", "w", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

        fig, ax = plt.subplots(figsize=(8, 4.2))
        plot_margins(rows, ribs, ax=ax)
        worst = min(rows, key=lambda r: r["MS"])
        ax.set_title(f"Skin buckling, design {d.label}: min MS = {worst['MS']:.2f} "
                     f"(bay {worst['bay']}, {worst['skin']}, {worst['critical_case']})", fontsize=10)
        ax.legend(fontsize=8, loc="upper left")
        fig.savefig(OUT_DIR / f"ms_skin_{d.name}.png", dpi=160, bbox_inches="tight")
        plt.close(fig)
        plot_margins(rows, ribs, label=f"{d.name}: ", ax=ax_all)

        for skin in ("top", "bot"):
            r = min((x for x in rows if x["skin"] == skin), key=lambda x: x["MS"])
            print(f"design {d.name} {skin}: min MS {r['MS']:.2f} in bay {r['bay']} "
                  f"({r['y_start_m']:.2f}-{r['y_end_m']:.2f} m), {r['critical_case']}, "
                  f"sigma_cr {r['sigma_cr_MPa']:.0f} MPa vs sigma {r['sigma_MPa']:.0f} MPa")

    ax_all.set_title("Skin buckling margin of safety per rib bay")
    ax_all.legend(fontsize=7, ncol=2, loc="upper left")
    fig_all.savefig(OUT_DIR / "ms_skin_all.png", dpi=160, bbox_inches="tight")
    plt.close(fig_all)
    print(f"results in {OUT_DIR}")
