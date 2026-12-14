"""WP5 design format: a wing box in 4 spanwise sections, each with its own nominal rib pitch,
constant stringer counts and one stringer type per skin (written by optimise_wp5.py).

A design in config/designs_wp5.toml carries a [design.sections] and a [design.stringer_types]
table next to the usual WP4 keys. expand_design() turns it into the normal WP4 design table
(stepwise stringer counts and areas), the explicit L-stringer dimensions and the rib positions:

    [[design]]
    name = "B"
    t_front_spar_mm  = 7.5            # spar webs: constant (WP4 keys, required)
    t_rear_spar_mm   = 5.5
      [design.sections]
      y_m                = [0.0, 2.403, 4.457, 10.570, 12.735]   # section ribs, root to tip
      pitch_mm           = [420, 420, 420, 760]                  # nominal rib pitch per section
      t_skin_mm          = [6.0, 5.0, 4.5, 3.0]                  # skin per section, top = bottom
                                                                 # (or t_skin_top_mm / _bottom_mm above)
      n_stringers_top    = [18, 16, 22, 8]                       # per skin, constant in a section
      n_stringers_bottom = [18, 12, 22, 8]
      stringer_top       = ["S1", "S2", "S3", "S4"]              # stringer type per section
      stringer_bottom    = ["S1", "S1", "S3", "S4"]
      [design.stringer_types]                                    # equal-leg L: [leg a = b, wall t] in mm
      S1 = [60, 5.0]
      ...

Ribs start at the inboard rib of each section and repeat at the nominal pitch; the last bay of
a section takes the rest of its length (see pitch_ribs). Rules (checked here): sections from the
root to the tip, rib pitch not decreasing towards the tip, at most 4 stringer types with at most
2 leg sizes.
"""
from __future__ import annotations

import copy
import math

import numpy as np

from wp4.design import MM, SpanwiseVar

from columnbuckling import StringerSpec, l_section


def is_sectioned(d: dict) -> bool:
    return "sections" in d


ODD_BAY_MIN = 0.5      # a closing bay shorter than this fraction of the pitch is merged into the bay before


def pitch_ribs(a, b, p, odd_min=ODD_BAY_MIN) -> list:
    """Ribs (excluding a) from a to b at a constant nominal pitch p [m], starting at the inboard
    section rib. The section length is not a multiple of p, so the last bay (at the outboard section
    rib) takes the rest: a short closing bay if the rest is >= odd_min * p, otherwise it is added to
    the last full bay (which is then up to 1.5 p long). Every bay is checked with its real length."""
    L = b - a
    n = int(math.floor(L / p + 1e-9))
    r = L - n * p
    if n == 0:
        return [b]
    if r < 1e-6 or r >= odd_min * p:
        return [a + k * p for k in range(1, n + 1) if a + k * p < b - 1e-6] + [b]
    return [a + k * p for k in range(1, n)] + [b]


def section_ribs(y_bounds, n_bays=None, pitch=None) -> np.ndarray:
    """Rib positions [m]: n equal bays per section, or a nominal pitch [m] per section."""
    ribs = [float(y_bounds[0])]
    for i, (a, b) in enumerate(zip(y_bounds[:-1], y_bounds[1:])):
        if pitch is not None:
            ribs += pitch_ribs(float(a), float(b), float(pitch[i]))
        else:
            ribs += list(np.linspace(a, b, int(n_bays[i]) + 1)[1:])
    return np.array(ribs)


def nominal_pitch(s: dict) -> list:
    """Nominal rib pitch per section [m] of a [design.sections] table."""
    if "pitch_mm" in s:
        return [float(v) * 1e-3 for v in s["pitch_mm"]]
    y = [float(v) for v in s["y_m"]]
    return [(b - a) / int(n) for a, b, n in zip(y[:-1], y[1:], s["n_bays"])]


def ribs_of(s: dict) -> np.ndarray:
    y = [float(v) for v in s["y_m"]]
    return section_ribs(y, pitch=nominal_pitch(s)) if "pitch_mm" in s else section_ribs(y, n_bays=s["n_bays"])


def type_area_mm2(h, t) -> float:
    return float(l_section(h * MM, h * MM, t * MM)[0]) / 1e-6


def validate(d: dict, half_span: float) -> list[str]:
    s, ty = d["sections"], d.get("stringer_types", {})
    y = [float(v) for v in s["y_m"]]
    err = []
    if "pitch_mm" not in s and "n_bays" not in s:
        err.append("sections needs pitch_mm or n_bays")
        return err
    if abs(y[0]) > 1e-6 or abs(y[-1] - half_span) > 1e-3:
        err.append(f"sections must run from 0 to the tip ({half_span:.3f} m), got {y[0]}-{y[-1]}")
    if any(b <= a for a, b in zip(y[:-1], y[1:])):
        err.append("section boundaries must increase")
    ns = len(y) - 1
    for k in ("pitch_mm" if "pitch_mm" in s else "n_bays", "n_stringers_top", "n_stringers_bottom",
              "stringer_top", "stringer_bottom") + (("t_skin_mm",) if "t_skin_mm" in s else ()):
        if len(s[k]) != ns:
            err.append(f"sections.{k} needs {ns} entries")
    if err:
        return err
    p = nominal_pitch(s)
    if any(q < p0 - 1e-9 for p0, q in zip(p[:-1], p[1:])):
        err.append("rib pitch decreases towards the tip: " + ", ".join(f"{q * 1e3:.0f}" for q in p) + " mm")
    used = set(s["stringer_top"]) | set(s["stringer_bottom"])
    if missing := used - set(ty):
        err.append(f"unknown stringer types {sorted(missing)}")
    if len(used) > 4:
        err.append(f"{len(used)} stringer types used (max 4)")
    if len({float(ty[k][0]) for k in used if k in ty}) > 2:
        err.append("more than 2 stringer leg sizes used")
    for k, (h, t) in ty.items():
        if not 0 < t < h:
            err.append(f"stringer type {k}: wall must be smaller than the leg")
    return err


def expand_design(d: dict, half_span: float, check: bool = True):
    """(plain design table, StringerSpec with explicit dims, rib positions [m]) of a sectioned design."""
    err = validate(d, half_span) if check else []
    if err:
        raise ValueError(f"design {d.get('name')}: " + "; ".join(err))
    s, ty = d["sections"], d["stringer_types"]
    y = [float(v) for v in s["y_m"]]
    eta = [v / half_span for v in y[:-1]]
    out = copy.deepcopy({k: v for k, v in d.items() if k not in ("sections", "stringer_types")})
    # snap breakpoints written with rounded eta onto the exact section ribs, so that a thickness
    # step sits exactly on the rib where the stringer count / type changes
    se = [v / half_span for v in y]
    snap = lambda e: min(se, key=lambda x: abs(x - e)) if min(abs(x - e) for x in se) < 1e-4 else e
    for k in ("t_skin_top_mm", "t_skin_bottom_mm", "t_front_spar_mm", "t_rear_spar_mm"):
        if isinstance(out.get(k), dict):
            out[k]["eta"] = [snap(float(e)) for e in out[k]["eta"]]
    if "mid_spar" in out:
        out["mid_spar"]["eta_end"] = snap(float(out["mid_spar"]["eta_end"]))
        if isinstance(out["mid_spar"].get("t_mm"), dict):
            out["mid_spar"]["t_mm"]["eta"] = [snap(float(e)) for e in out["mid_spar"]["t_mm"]["eta"]]
    if "t_skin_mm" in s:          # skin per section (top = bottom), steps at the section ribs
        sk = [float(v) for v in s["t_skin_mm"]]
        out["t_skin_top_mm"] = {"eta": eta, "val": sk, "kind": "previous"}
        out["t_skin_bottom_mm"] = {"eta": eta, "val": list(sk), "kind": "previous"}
    out["n_stringers_top"] = {"eta": eta, "val": [int(v) for v in s["n_stringers_top"]], "kind": "previous"}
    out["n_stringers_bottom"] = {"eta": eta, "val": [int(v) for v in s["n_stringers_bottom"]], "kind": "previous"}
    dims = {}
    for side, key, akey in (("top", "stringer_top", "A_stringer_top_mm2"),
                            ("bot", "stringer_bottom", "A_stringer_bottom_mm2")):
        h = [float(ty[k][0]) for k in s[key]]
        t = [float(ty[k][1]) for k in s[key]]
        out[akey] = {"eta": eta, "val": [type_area_mm2(a, b) for a, b in zip(h, t)], "kind": "previous"}
        hv = SpanwiseVar(tuple(eta), tuple(v * MM for v in h), "previous")
        dims[side] = (hv, hv, SpanwiseVar(tuple(eta), tuple(v * MM for v in t), "previous"))
    return out, StringerSpec("dims", dims=dims), ribs_of(s)


def describe(d: dict) -> list[str]:
    """One line per section (for logs and summaries)."""
    s, ty = d["sections"], d["stringer_types"]
    y, rows = s["y_m"], []
    ribs, pn = ribs_of(s), nominal_pitch(s)
    for i in range(len(y) - 1):
        r = ribs[(ribs >= y[i] - 1e-6) & (ribs <= y[i + 1] + 1e-6)]
        L = np.diff(r)
        n, p = len(L), pn[i]
        odd = "" if np.allclose(L, L[0], atol=1e-4) else f" (last bay {L[-1] * 1e3:.0f} mm)"
        ft = lambda k: f"{k} {ty[k][0]:g}x{ty[k][0]:g}x{ty[k][1]:g}"
        sk = f"skin {s['t_skin_mm'][i]:g} mm, " if "t_skin_mm" in s else ""
        rows.append(f"section {i + 1} ({y[i]:.2f}-{y[i + 1]:.2f} m): {n} bays, pitch {p * 1e3:.0f} mm{odd}, {sk}"
                    f"top {s['n_stringers_top'][i]} x {ft(s['stringer_top'][i])}, "
                    f"bottom {s['n_stringers_bottom'][i]} x {ft(s['stringer_bottom'][i])}")
    return rows
