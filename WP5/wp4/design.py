"""Wing-box design description (WP4.3 design options), read from config/designs.toml.

A design is chosen BY HAND (no optimiser in WP4): the layout (spars, stringers) follows
the design philosophy, and the thicknesses / areas are picked and then verified against
the requirements with the WP4.1 and WP4.2 tools (run_wp4.py).

Every sizing quantity is a spanwise distribution given at breakpoints eta = y / (b/2):
    linear   : linear interpolation between breakpoints (thicknesses, areas)
    previous : step function, the value holds until the next breakpoint (stringer counts)
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .config import DEFAULT_DESIGNS

MM, MM2 = 1e-3, 1e-6


@dataclass(frozen=True)
class SpanwiseVar:
    """Value defined at breakpoints eta = y/(b/2), linear or stepwise in between."""
    eta: tuple[float, ...]
    val: tuple[float, ...]
    kind: str = "linear"          # "linear" | "previous"

    def __call__(self, eta) -> np.ndarray:
        eta = np.asarray(eta, dtype=float)
        e, v = np.asarray(self.eta), np.asarray(self.val)
        if self.kind == "linear":
            return np.interp(eta, e, v)
        idx = np.clip(np.searchsorted(e, eta + 1e-9, side="right") - 1, 0, len(v) - 1)  # a station on a break takes the outboard value
        return v[idx]

    @property
    def breaks(self) -> tuple[float, ...]:
        """Breakpoints where a stepwise variable jumps (interior only)."""
        return tuple(e for e in self.eta[1:]) if self.kind == "previous" else ()

    def scaled(self, k: float) -> "SpanwiseVar":
        return SpanwiseVar(self.eta, tuple(k * x for x in self.val), self.kind)

    @staticmethod
    def const(v: float) -> "SpanwiseVar":
        return SpanwiseVar((0.0, 1.0), (v, v))


@dataclass(frozen=True)
class MidSpar:
    x_c: float            # chord position of the extra spar
    eta_end: float        # it ends (at a reinforced rib) at this eta
    t: SpanwiseVar        # web thickness [m]


@dataclass(frozen=True)
class WingBoxDesign:
    name: str
    label: str
    philosophy: str
    t_skin_top: SpanwiseVar       # [m]
    t_skin_bot: SpanwiseVar       # [m]
    t_front_spar: SpanwiseVar     # [m]
    t_rear_spar: SpanwiseVar      # [m]
    n_str_top: SpanwiseVar        # stringers on the top skin [-], stepwise
    n_str_bot: SpanwiseVar        # stringers on the bottom skin [-], stepwise
    A_str_top: SpanwiseVar        # area of ONE top stringer [m2]
    A_str_bot: SpanwiseVar        # area of ONE bottom stringer [m2]
    mid_spar: MidSpar | None = None

    def eta_breaks(self) -> tuple[float, ...]:
        """Spanwise stations where a property jumps (stringer count steps, mid-spar end)."""
        b = set(self.n_str_top.breaks) | set(self.n_str_bot.breaks)
        if self.mid_spar is not None:
            b.add(self.mid_spar.eta_end)
        return tuple(sorted(x for x in b if 0 < x < 1))


def _var(d: dict, scale: float, kind: str) -> SpanwiseVar:
    if isinstance(d, (int, float)):
        return SpanwiseVar.const(float(d) * scale)
    return SpanwiseVar(tuple(float(e) for e in d["eta"]), tuple(float(v) * scale for v in d["val"]),
                       d.get("kind", kind))


REQUIRED_KEYS = ("t_skin_top_mm", "t_skin_bottom_mm", "t_front_spar_mm", "t_rear_spar_mm",
                 "n_stringers_top", "n_stringers_bottom", "A_stringer_top_mm2", "A_stringer_bottom_mm2")


def design_from_dict(d: dict) -> WingBoxDesign:
    """Build a design from one [[design]] table. Every top/bottom and front/rear value must be
    given explicitly (WP5 copy, 9 Dec: nothing is copied from the top skin or the front spar);
    a third spar needs its own t_mm."""
    missing = [k for k in REQUIRED_KEYS if k not in d]
    if "mid_spar" in d:
        missing += [f"mid_spar.{k}" for k in ("x_c", "eta_end", "t_mm") if k not in d["mid_spar"]]
    if missing:
        raise ValueError(f"design {d.get('name', '?')}: missing " + ", ".join(missing)
                         + " (top and bottom, front and rear are no longer copied from each other)")
    ms = None
    if "mid_spar" in d:
        m = d["mid_spar"]
        ms = MidSpar(float(m["x_c"]), float(m["eta_end"]), _var(m["t_mm"], MM, "linear"))
    return WingBoxDesign(
        name=d["name"], label=d.get("label", d["name"]), philosophy=" ".join(d.get("philosophy", "").split()),
        t_skin_top=_var(d["t_skin_top_mm"], MM, "linear"),
        t_skin_bot=_var(d["t_skin_bottom_mm"], MM, "linear"),
        t_front_spar=_var(d["t_front_spar_mm"], MM, "linear"),
        t_rear_spar=_var(d["t_rear_spar_mm"], MM, "linear"),
        n_str_top=_var(d["n_stringers_top"], 1.0, "previous"),
        n_str_bot=_var(d["n_stringers_bottom"], 1.0, "previous"),
        A_str_top=_var(d["A_stringer_top_mm2"], MM2, "linear"),
        A_str_bot=_var(d["A_stringer_bottom_mm2"], MM2, "linear"),
        mid_spar=ms,
    )


def load_designs(path: Path | str = DEFAULT_DESIGNS) -> list[WingBoxDesign]:
    with open(path, "rb") as fh:
        d = tomllib.load(fh)
    return [design_from_dict(x) for x in d["design"]]
