"""WP5.1: column buckling of the stringers, group A11 (AE2111-I).

The third failure mode of the reader's WP5.1 list (p. 12; formula in App. F.3). It runs on
a COPY of the WP4 tool (the wp4/ package next to this file); the WP4 folder is not touched.

    python columnbuckling.py               # all designs in config/designs_wp5.toml
    python columnbuckling.py --check       # self-checks only (formulas, rib layout, stresses)

Options:
    --aircraft PATH   aircraft input file    (default config/aircraft.toml)
    --designs  PATH   wing-box designs       (default config/designs_wp5.toml; WP4: config/designs.toml)
    --stringers PATH  ribs + L-stringers for WP4-format designs (default config/stringers.toml)
    --out      DIR    output folder          (default output/wp5/column_only/)

run_wp5.py runs this mode together with all other WP5 modes (output/wp5/); this script is the
stand-alone version of mode 3 (it uses the smallest stringer of a bay with the worst stress of the bay,
so it is slightly more conservative where stringers taper).

Method (reader WP5.1 + App. F.3)
--------------------------------
* Each stringer is an Euler column between two ribs:
      sigma_cr = K pi^2 E I / (L^2 A)
  L = rib pitch of the bay, K = 1 (pinned at the ribs), I of the L-section ALONE about its own
  centroidal axis parallel to the skin (no effective skin), A = stringer area.
* Column-buckling margin MS = sigma_cr / sigma_applied (this mode, plotted). The compressive
  strength of the stringer (reader mode 4) is reported next to it as sigma_yc / sigma_applied;
  crippling is ignored, as the reader allows.
* Applied stress at ULTIMATE load (limit x 1.5) in every stringer, tension positive:
      sigma = 1.5 (M (z - z_c) / I_xx + N / A_box)
  Reader sign: an upward-bending wing has M < 0, so the top stringers are in compression for
  positive n and the bottom ones for negative n. Every load case and both skins are checked.
* Margin of safety = failure stress / applied compressive stress (reader definition, a ratio).
  Per bay the smallest value over all stringers, all stations in the bay, both skins and all
  load cases is kept ("most critical location", reader footnote 3). MS >= 1 is required.
* A stringer's section may change inside a bay (tapered areas); the bay uses the smallest
  radius of gyration found in it (conservative).
* First buckling = failure of the box (App. F.4): no post-buckling redistribution.
"""
from __future__ import annotations

import argparse
import csv
import math
import sys
import time
import tomllib
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from wp4.config import DEFAULT_AIRCRAFT, DEFAULT_DESIGNS  # noqa: E402
from wp4.design import MM, MM2, SpanwiseVar, WingBoxDesign, _var, load_designs  # noqa: E402
from wp4.model import build_model  # noqa: E402
from wp4.section import compute_section  # noqa: E402
from wp4.verify import evaluate_design  # noqa: E402

DEFAULT_STRINGERS = HERE / "config" / "stringers.toml"
SIDES = ("top", "bot")


# --------------------------------------------------------------------------- #
#  1. L-stringer cross-section                                                 #
# --------------------------------------------------------------------------- #
def l_section(a, b, t):
    """Properties of an L (angle) section, all arguments in m (scalars or arrays).

    a : flange lying on the skin (full width, including the corner)
    b : standing leg (full height, including the flange thickness)
    t : wall thickness of both legs
    Returns (A, z_bar, I): area [m2], centroid height above the skin face [m], and the
    second moment of area about the centroidal axis PARALLEL TO THE SKIN [m4].
    """
    a, b, t = (np.asarray(v, float) for v in (a, b, t))
    A1, z1 = a * t, t / 2                       # flange on the skin
    h2 = b - t                                  # standing leg above the flange
    A2, z2 = h2 * t, t + h2 / 2
    A = A1 + A2
    zb = (A1 * z1 + A2 * z2) / A
    I = a * t**3 / 12 + A1 * (z1 - zb) ** 2 + t * h2**3 / 12 + A2 * (z2 - zb) ** 2
    return A, zb, I


def dims_from_area(A, b_over_a, a_over_t):
    """Legs (a, b, t) of an L-section with area A and the given shape ratios.

    A = a t + (b - t) t with b = r a, t = a / k  ->  a = sqrt(A / ((1 + r)/k - 1/k^2)).
    """
    r, k = float(b_over_a), float(a_over_t)
    a = np.sqrt(np.asarray(A, float) / ((1 + r) / k - 1 / k**2))
    return a, r * a, a / k


def euler_sigma_cr(I, A, L, E, K=1.0):
    """Critical column stress, reader App. F.3: K pi^2 E I / (L^2 A)."""
    return K * math.pi**2 * E * np.asarray(I) / (np.asarray(L) ** 2 * np.asarray(A))


# --------------------------------------------------------------------------- #
#  2. stringer specification per design (config/stringers.toml)                #
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class StringerSpec:
    """How the L-section of one design's stringers is defined (see stringers.toml)."""
    shape: str                                     # "from_area" | "dims"
    b_over_a: float = 1.0
    a_over_t: float = 12.0
    dims: dict | None = None                       # side -> (SpanwiseVar a, b, t) [m]

    def legs(self, design: WingBoxDesign, side: str, eta) -> tuple[np.ndarray, ...]:
        """(a, b, t) [m] of one stringer on 'top' or 'bot' at eta."""
        if self.shape == "dims":
            a, b, t = self.dims[side]
            return a(eta), b(eta), t(eta)
        A = (design.A_str_top if side == "top" else design.A_str_bot)(eta)
        return dims_from_area(A, self.b_over_a, self.a_over_t)

    def apply(self, design: WingBoxDesign) -> WingBoxDesign:
        """With explicit dimensions the stringer AREAS of the design become the L-section
        areas, so I_xx, stresses and mass all use the real stringer."""
        if self.shape != "dims":
            return design
        new = {}
        for side, key in (("top", "A_str_top"), ("bot", "A_str_bot")):
            a, b, t = self.dims[side]
            if a.kind == b.kind == t.kind == "previous":      # stepwise (sectioned layout)
                eta = np.unique(np.concatenate([a.eta, b.eta, t.eta]))
                A = l_section(a(eta), b(eta), t(eta))[0]
                new[key] = SpanwiseVar(tuple(eta), tuple(A), "previous")
                continue
            eta = np.unique(np.concatenate([a.eta, b.eta, t.eta, [0.0, 1.0]]))
            A = l_section(a(eta), b(eta), t(eta))[0]
            new[key] = SpanwiseVar(tuple(eta), tuple(A), "linear")
        return replace(design, **new)


def _spec_from_dict(d: dict) -> StringerSpec:
    shape = d.get("shape", "from_area")
    if shape == "from_area":
        return StringerSpec(shape, float(d.get("b_over_a", 1.0)), float(d.get("a_over_t", 12.0)))
    if shape != "dims":
        raise ValueError(f"unknown stringer shape {shape!r} (use 'from_area' or 'dims')")
    top = tuple(_var(d[f"{k}_mm"], MM, "linear") for k in "abt")
    missing = [f"{k}_bottom_mm" for k in "abt" if f"{k}_bottom_mm" not in d]
    if missing:
        raise ValueError("stringer dims: give the bottom-skin stringer explicitly too (" + ", ".join(missing) + ")")
    bot = tuple(_var(d[f"{k}_bottom_mm"], MM, "linear") for k in "abt")
    for side, (a, b, t) in (("top", top), ("bot", bot)):
        e = np.linspace(0, 1, 101)
        if np.any(t(e) >= np.minimum(a(e), b(e))):
            raise ValueError(f"stringer {side}: wall t must be smaller than both legs")
    return StringerSpec(shape, dims={"top": top, "bot": bot})


@dataclass(frozen=True)
class WP5Inputs:
    K: float
    sigma_yc: float
    pitch: SpanwiseVar          # target rib pitch [m] vs eta
    extra_y: tuple[float, ...]  # extra fixed ribs [m]
    specs: dict                 # design name -> StringerSpec


def load_wp5_inputs(path: Path | str = DEFAULT_STRINGERS) -> WP5Inputs:
    with open(path, "rb") as fh:
        d = tomllib.load(fh)
    col, ribs = d.get("column", {}), d.get("ribs", {})
    specs = {name: _spec_from_dict(s) for name, s in d.get("stringer", {}).items()}
    return WP5Inputs(K=float(col.get("K", 1.0)), sigma_yc=float(col.get("sigma_yc", 450e6)),
                     pitch=_var(ribs.get("pitch_mm", 500.0), MM, "linear"),
                     extra_y=tuple(float(v) for v in ribs.get("extra_y_m", [])), specs=specs)


# --------------------------------------------------------------------------- #
#  3. rib layout                                                               #
# --------------------------------------------------------------------------- #
def rib_stations(ac, design: WingBoxDesign, pitch: SpanwiseVar, extra_y=()) -> tuple[np.ndarray, list[str]]:
    """Rib positions y [m] from the root to the tip, and why each fixed rib is there.

    Fixed ribs: root, tip, main gear (if on the wing), engine pylon, fuel-tank end, every
    station where the design's stringer count steps or its mid spar ends, plus extra_y.
    Each segment between fixed ribs is split into equal bays no longer than the target
    pitch at the segment's middle.
    """
    p = ac.planform
    y0, y1 = p.y_root, p.half_span
    fixed = {y0: "root", y1: "tip", ac.engine.y_engine: "engine pylon",
             ac.fuel.tank_eta_end * y1: "tank end"}
    if ac.gear.include:
        fixed[ac.gear.y] = "main gear"
    for e in design.eta_breaks():
        fixed.setdefault(e * y1, "stringer step / mid-spar end")
    for y in extra_y:
        fixed.setdefault(float(y), "extra (stringers.toml)")
    ys = sorted(y for y in fixed if y0 <= y <= y1)
    # merge fixed ribs closer than 1 mm
    merged = [ys[0]]
    for y in ys[1:]:
        if y - merged[-1] > 1e-3:
            merged.append(y)
    ribs = [merged[0]]
    for a, b in zip(merged[:-1], merged[1:]):
        L_target = float(pitch(0.5 * (a + b) / y1))
        n = max(1, math.ceil((b - a) / L_target - 1e-9))
        ribs += list(np.linspace(a, b, n + 1)[1:])
    reasons = [fixed.get(y, "") for y in merged]
    return np.array(ribs), [f"{y:.3f} m: {r}" for y, r in zip(merged, reasons)]


# --------------------------------------------------------------------------- #
#  4. applied stresses and margins                                             #
# --------------------------------------------------------------------------- #
@dataclass
class BayResult:
    bay: int
    y_in: float
    y_out: float
    L: float
    MS: float                 # column-buckling margin sigma_cr / sigma_app (min over sides, cases, stations)
    MS_top: float
    MS_bot: float
    MS_yield: float           # compressive-strength margin sigma_yc / sigma_app (same worst point)
    side: str                 # where the governing margin is
    case: str
    y_crit: float
    n_str: int
    a: float                  # stringer legs/wall at the governing side (min r in the bay) [m]
    b: float
    t: float
    A: float
    I: float
    sigma_cr: float           # Euler critical stress [Pa]
    sigma_yc: float           # compressive yield [Pa]
    sigma_app: float          # applied ultimate compressive stress at the critical point [Pa]
    governs: str              # which of the two fails first: "column buckling" | "compressive yield"


def _sections(design, geom, y):
    """Section data at the evaluation points: z_c, I_xx, area, stringer heights per side."""
    out = []
    for yi in y:
        s = compute_section(float(yi), design, geom)
        out.append((s["z_c"], s["I_xx"], s["area"], s["stringers_top"][:, 1], s["stringers_bot"][:, 1],
                    s["n_str_top"], s["n_str_bot"]))
    return out


def stringer_compression(M, N, sec, sf):
    """Largest ULTIMATE compressive stress [Pa, + = compression] in the top and bottom
    stringers at one station, for one load case (M, N at that station)."""
    z_c, I, A, z_top, z_bot = sec[:5]
    res = {}
    for side, z in (("top", z_top), ("bot", z_bot)):
        if len(z) == 0:
            res[side] = 0.0
            continue
        sigma = sf * (M * (z - z_c) / I + N / A)            # tension positive
        res[side] = float(max(0.0, -sigma.min()))
    return res


def column_margins(model, design: WingBoxDesign, spec: StringerSpec, inp: WP5Inputs,
                   case_loads, ribs=None) -> tuple[list[BayResult], np.ndarray, list[str]]:
    """Column-buckling margin of every rib bay of one design over all load cases.
    ribs: explicit rib positions [m] (sectioned designs); default from the rib pitch in stringers.toml."""
    ac, geom = model.ac, model.geom
    E, sf, y1 = ac.material.E, ac.vn.safety_factor, ac.planform.half_span
    if ribs is None:
        ribs, fixed = rib_stations(ac, design, inp.pitch, inp.extra_y)
    else:
        ribs, fixed = np.asarray(ribs, float), rib_stations(ac, design, SpanwiseVar.const(1e9), inp.extra_y)[1]
    grid = case_loads[0].y
    loads = [(cl.case.id, cl.bending(), cl.axial()) for cl in case_loads]
    d = 1e-6                                           # stay just inside the bay at the ribs
    out = []
    for j, (ya, yb) in enumerate(zip(ribs[:-1], ribs[1:])):
        y = np.unique(np.concatenate([[ya + d], grid[(grid > ya + d) & (grid < yb - d)], [yb - d]]))
        eta = y / y1
        secs = _sections(design, geom, y)
        L = yb - ya
        # column strength per side: smallest radius of gyration in the bay
        col = {}
        for side in SIDES:
            a, b, t = spec.legs(design, side, eta)
            A, _, I = l_section(a, b, t)
            k = int(np.argmin(I / A))
            s_cr = float(euler_sigma_cr(I[k], A[k], L, E, inp.K))
            col[side] = dict(a=float(a[k]), b=float(b[k]), t=float(t[k]), A=float(A[k]), I=float(I[k]),
                             sigma_cr=s_cr)
        # applied stress: worst station and case per side
        worst = {s: (0.0, "", ya) for s in SIDES}
        idx_prev = np.clip(np.searchsorted(grid, y, side="right") - 1, 0, len(grid) - 1)
        for cid, M, N in loads:
            Mi = np.interp(y, grid, M)
            Ni = N[idx_prev]                               # N is a step function
            for i, sec in enumerate(secs):
                c = stringer_compression(Mi[i], Ni[i], sec, sf)
                for s in SIDES:
                    if c[s] > worst[s][0]:
                        worst[s] = (c[s], cid, float(y[i]))
        ms = {s: (col[s]["sigma_cr"] / worst[s][0] if worst[s][0] > 0 else math.inf) for s in SIDES}
        s_app_max = max(worst[s][0] for s in SIDES)
        ms_y = inp.sigma_yc / s_app_max if s_app_max > 0 else math.inf
        g = min(SIDES, key=lambda s: ms[s])
        n_str = int(secs[0][5] if g == "top" else secs[0][6])
        cg = col[g]
        out.append(BayResult(
            bay=j + 1, y_in=float(ya), y_out=float(yb), L=float(L), MS=ms[g], MS_top=ms["top"],
            MS_bot=ms["bot"], MS_yield=ms_y, side=g, case=worst[g][1], y_crit=worst[g][2], n_str=n_str,
            a=cg["a"], b=cg["b"], t=cg["t"], A=cg["A"], I=cg["I"], sigma_cr=cg["sigma_cr"],
            sigma_yc=inp.sigma_yc, sigma_app=worst[g][0],
            governs="column buckling" if cg["sigma_cr"] < inp.sigma_yc else "compressive yield"))
    return out, ribs, fixed


# --------------------------------------------------------------------------- #
#  5. output: CSV, figure, summary                                             #
# --------------------------------------------------------------------------- #
def write_csv(rows: list[BayResult], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["bay", "y_in_m", "y_out_m", "L_mm", "MS_column", "MS_column_top", "MS_column_bottom",
                    "MS_compr_yield", "side", "case", "y_crit_m", "n_str", "a_mm", "b_mm", "t_mm", "A_mm2",
                    "I_mm4", "sigma_cr_MPa", "sigma_yc_MPa", "sigma_app_MPa", "fails_first_by"])
        for r in rows:
            w.writerow([r.bay, f"{r.y_in:.4f}", f"{r.y_out:.4f}", f"{r.L * 1e3:.1f}", f"{r.MS:.4f}",
                        f"{r.MS_top:.4f}", f"{r.MS_bot:.4f}", f"{r.MS_yield:.4f}", r.side, r.case, f"{r.y_crit:.4f}", r.n_str,
                        f"{r.a * 1e3:.2f}", f"{r.b * 1e3:.2f}", f"{r.t * 1e3:.2f}", f"{r.A * 1e6:.1f}",
                        f"{r.I * 1e12:.0f}", f"{r.sigma_cr / 1e6:.1f}", f"{r.sigma_yc / 1e6:.1f}",
                        f"{r.sigma_app / 1e6:.1f}", r.governs])


def plot_margins(results: dict, out: Path, y_cap: float = 6.0) -> list[Path]:
    """Spanwise step plot of the margin per bay, one figure per design and one overview."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    colors = {"A": "#1f77b4", "B": "#d62728", "C": "#2ca02c"}
    out.mkdir(parents=True, exist_ok=True)
    paths = []

    def steps(rows, key):
        x = np.array([[r.y_in, r.y_out] for r in rows]).ravel()
        v = np.repeat([min(getattr(r, key), 1e9) for r in rows], 2)
        return x, v

    def finish(ax, top):
        ax.axhline(1.0, color="k", lw=1.2, ls="--", label="MS = 1")
        ax.set_ylim(0, min(y_cap, max(1.5, top * 1.1)))
        ax.set_xlabel("spanwise position y [m]")
        ax.set_ylabel("margin of safety  σ_failure / σ_applied  [-]")
        ax.grid(alpha=0.3)
        ax.legend(loc="upper left", fontsize=8)

    for name, (rows, ribs) in results.items():
        fig, ax = plt.subplots(figsize=(8, 4.2))
        for key, ls, lab in (("MS_top", "-", "column buckling, top stringers"),
                             ("MS_bot", ":", "column buckling, bottom stringers")):
            x, v = steps(rows, key)
            ax.plot(x, v, ls, color=colors.get(name, "C0"), lw=1.8, label=lab)
        x, v = steps(rows, "MS_yield")
        ax.plot(x, v, "-", color="grey", lw=1.0, alpha=0.8, label="compressive yield (for reference)")
        for yr in ribs:
            ax.axvline(yr, color="grey", lw=0.4, alpha=0.5)
        worst = min(rows, key=lambda r: r.MS)
        ax.annotate(f"min column MS {worst.MS:.2f}\nbay {worst.bay}, {worst.case}",
                    ((worst.y_in + worst.y_out) / 2, min(worst.MS, y_cap)), xytext=(10, 18),
                    textcoords="offset points", fontsize=8, arrowprops=dict(arrowstyle="->", lw=0.8))
        finish(ax, max(min(r.MS_top, r.MS_bot) for r in rows))
        ax.set_title(f"Design {name}: column buckling of the stringers (grey lines = ribs)")
        p = out / f"column_buckling_{name}.png"
        fig.savefig(p, dpi=160, bbox_inches="tight")
        plt.close(fig)
        paths.append(p)

    fig, ax = plt.subplots(figsize=(8, 4.2))
    for name, (rows, _) in results.items():
        x, v = steps(rows, "MS")
        ax.plot(x, v, color=colors.get(name, "C0"), lw=1.8, label=f"design {name}")
    finish(ax, max(max(r.MS for r in rows) for rows, _ in results.values()))
    ax.set_title("Stringer column buckling: margin per bay (worst skin and load case)")
    p = out / "column_buckling_all.png"
    fig.savefig(p, dpi=160, bbox_inches="tight")
    plt.close(fig)
    return paths + [p]


def write_summary(results, fixed_ribs, inp: WP5Inputs, masses, path: Path) -> None:
    L = ["# WP5.1 stringer column buckling: results (auto-generated by columnbuckling.py)", ""]
    L += ["Column MS = Euler σ_cr / applied compressive stress at ultimate load (reader WP5.1, App. F.3), "
          f"K = {inp.K:g}, L = rib pitch, L-section alone about its axis parallel to the skin; worst stringer, "
          f"station, skin and load case per bay. Compressive-yield MS = σ_yc ({inp.sigma_yc / 1e6:.0f} MPa) / the "
          "same applied stress, shown for reference (reader mode 4).", ""]
    L += ["| design | box mass both wings [kg] | ribs (half wing) | min column MS | bay | y [m] | side | case | "
          "root stringer a×b×t [mm] | bays with column MS < 1 | min compr. yield MS |",
          "|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, (rows, ribs) in results.items():
        w = min(rows, key=lambda r: r.MS)
        r0 = rows[0]
        nfail = sum(r.MS < 1 for r in rows)
        L.append(f"| {name} | {masses[name]:,.0f} | {len(ribs)} | {w.MS:.2f} | {w.bay} | "
                 f"{w.y_in:.2f}–{w.y_out:.2f} | {w.side} | {w.case} | "
                 f"{r0.a * 1e3:.1f}×{r0.b * 1e3:.1f}×{r0.t * 1e3:.2f} | {nfail} | {min(r.MS_yield for r in rows):.2f} |")
    L += ["", "Box mass excludes ribs. Fixed ribs per design:", ""]
    for name, fx in fixed_ribs.items():
        L.append(f"- **{name}**: " + "; ".join(fx))
    L += ["", "Per-bay tables: `column_buckling_<design>.csv`. Figures: `column_buckling_<design>.png`, "
          "`column_buckling_all.png`.", ""]
    L += ["## Assumptions (reader deliverable a)", "",
          "1. Each stringer is an Euler column between two ribs, L = rib pitch (reader App. F.3).",
          "2. K = 1: the stringer is continuous over many equal bays, so every rib is an inflection point.",
          "3. L-stringer (reader WP5.1), I about its own centroidal axis parallel to the skin; the skin is not "
          "counted with the stringer (conservative).",
          "4. Crippling is ignored (reader WP5.1); compressive yield is checked separately (mode 4).",
          "5. Applied stress = 1.5 (M (z − z_c)/I_xx + N/A) at the stringer's height on the skin line, the "
          "stringer's own offset from the skin is ignored (slightly conservative).",
          "6. Within a bay the worst station and the smallest radius of gyration are used (most critical location).",
          "7. First buckling = failure of the box (App. F.4); no post-buckling redistribution.",
          "8. Material AL2024-T81, E 72.4 GPa; compressive yield taken equal to the tensile yield."]
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- #
#  6. self-checks                                                              #
# --------------------------------------------------------------------------- #
def self_checks(model=None, case_loads=None, designs=None, inp=None) -> list[tuple[str, bool, str]]:
    res = []

    def chk(name, ok, info=""):
        res.append((name, bool(ok), info))

    # thin equal angle: I/A -> 5 a^2 / 48
    a, t = 0.050, 0.001
    A, zb, I = l_section(a, a, t)
    chk("thin equal angle r^2 = 5a^2/48 (a/t 50, within 5 %)", abs((I / A) / (5 * a**2 / 48) - 1) < 0.05,
        f"ratio {(I / A) / (5 * a**2 / 48):.4f}")
    chk("thin equal angle centroid = a/4 (within 5 %)", abs(zb / (a / 4) - 1) < 0.05, f"ratio {zb / (a / 4):.4f}")
    # a flat bar (b = t) reduces to a t^3 / 12
    A, zb, I = l_section(0.04, 0.002, 0.002)
    chk("flat bar: I = a t^3/12", abs(I / (0.04 * 0.002**3 / 12) - 1) < 1e-12)
    # textbook Euler column: pinned, 1 m, E 70 GPa, I 1e-8, A 1e-4 -> 69.09 MPa
    s = float(euler_sigma_cr(1e-8, 1e-4, 1.0, 70e9, 1.0))
    chk("Euler pinned bar = 69.09 MPa", abs(s - math.pi**2 * 70e9 * 1e-8 / 1e-4) < 1, f"{s / 1e6:.2f} MPa")
    chk("doubling L quarters sigma_cr",
        abs(float(euler_sigma_cr(1e-8, 1e-4, 2.0, 70e9)) * 4 - s) < 1e-3)
    chk("clamped (K = 4) = 4 x pinned", abs(float(euler_sigma_cr(1e-8, 1e-4, 1.0, 70e9, 4.0)) - 4 * s) < 1e-3)
    # area round trip
    for r, k in ((1.0, 12.0), (1.5, 10.0)):
        a, b, t = dims_from_area(200e-6, r, k)
        chk(f"dims_from_area round trip (b/a {r}, a/t {k})", abs(float(l_section(a, b, t)[0]) - 200e-6) < 1e-12,
            f"a {float(a) * 1e3:.1f} mm")
    if model is None:
        return res
    ac, y1 = model.ac, model.ac.planform.half_span
    for d in designs:
        spec = inp.specs.get(d.name, StringerSpec("from_area"))
        dd = spec.apply(d)
        ribs, _ = rib_stations(ac, dd, inp.pitch, inp.extra_y)
        need = [ac.engine.y_engine, ac.fuel.tank_eta_end * y1] + [e * y1 for e in dd.eta_breaks()]
        if ac.gear.include:
            need.append(ac.gear.y)
        chk(f"{d.name}: fixed ribs present", all(np.min(np.abs(ribs - y)) < 1e-3 for y in need))
        pmax = max(float(inp.pitch(e)) for e in np.linspace(0, 1, 101))
        chk(f"{d.name}: every bay <= target pitch", np.all(np.diff(ribs) <= pmax + 1e-9),
            f"max bay {np.diff(ribs).max() * 1e3:.0f} mm")
        # stringer stress at the root <= WP4 corner stress (corner is the outermost fibre), and close to it
        dr = evaluate_design(ac, dd, model.geom, case_loads)
        r22 = max(dr.cases, key=lambda r: float(r.sigma[0]))
        sec = _sections(dd, model.geom, [case_loads[0].y[0]])[0]
        c = stringer_compression(float(r22.M[0]), float(r22.N[0]), sec, ac.vn.safety_factor)
        smax = max(c.values())
        ratio = smax / float(r22.sigma[0])
        chk(f"{d.name}: root stringer stress / WP4 corner stress in (0.8, 1]", 0.8 < ratio <= 1 + 1e-9,
            f"{smax / 1e6:.0f} / {float(r22.sigma[0]) / 1e6:.0f} MPa ({r22.case.id})")
    return res


# --------------------------------------------------------------------------- #
#  7. driver                                                                   #
# --------------------------------------------------------------------------- #
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--aircraft", default=DEFAULT_AIRCRAFT)
    ap.add_argument("--designs", default=HERE / "config" / "designs_wp5.toml")
    ap.add_argument("--stringers", default=DEFAULT_STRINGERS)
    ap.add_argument("--out", default=HERE / "output" / "wp5" / "column_only")
    ap.add_argument("--check", action="store_true", help="run the self-checks only")
    a = ap.parse_args(argv)
    out = Path(a.out)
    t0 = time.time()
    log = lambda m: print(f"[{time.time() - t0:5.1f} s] {m}", flush=True)

    inp = load_wp5_inputs(a.stringers)
    model = build_model(a.aircraft)
    # sectioned designs (optimise_wp5.py format) bring their own ribs and stringer types
    from wp4.design import design_from_dict
    from wp5.layout import expand_design, is_sectioned
    with open(a.designs, "rb") as fh:
        tables = tomllib.load(fh)["design"]
    designs, ribs_of = [], {}
    for x in tables:
        if is_sectioned(x):
            dd, spec, ribs_of[x["name"]] = expand_design(x, model.ac.planform.half_span)
            inp.specs[x["name"]] = spec
            designs.append(design_from_dict(dd))
        else:
            designs.append(design_from_dict(x))
    designs = [inp.specs.get(d.name, StringerSpec("from_area")).apply(d) for d in designs]
    case_loads = model.case_loads(designs)
    log(f"model built: {len(case_loads)} load cases, {len(designs)} designs")

    checks = self_checks(model, case_loads, designs, inp)
    for name, ok, info in checks:
        print(f"   {'ok  ' if ok else 'FAIL'} {name}" + (f"  ({info})" if info else ""))
    log("self-checks: " + ("all passed" if all(ok for _, ok, _ in checks) else "SOME FAILED"))
    if a.check:
        return

    results, fixed, masses = {}, {}, {}
    for d in designs:
        spec = inp.specs.get(d.name, StringerSpec("from_area"))
        rows, ribs, fx = column_margins(model, d, spec, inp, case_loads, ribs_of.get(d.name))
        results[d.name], fixed[d.name] = (rows, ribs), fx
        masses[d.name] = evaluate_design(model.ac, d, model.geom, case_loads).mass_total
        write_csv(rows, out / f"column_buckling_{d.name}.csv")
        w = min(rows, key=lambda r: r.MS)
        log(f"design {d.name}: {len(rows)} bays, min MS {w.MS:.2f} (bay {w.bay}, y {w.y_in:.2f}-{w.y_out:.2f} m, "
            f"{w.side}, {w.case}), {sum(r.MS < 1 for r in rows)} bays below 1")
    figs = plot_margins(results, out)
    write_summary(results, fixed, inp, masses, out / "column_buckling_summary.md")
    log(f"done: {len(figs)} figures, summary in {out / 'column_buckling_summary.md'}")


if __name__ == "__main__":
    main()
