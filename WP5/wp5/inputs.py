"""WP5 inputs: config/stringers.toml (ribs, L-stringers) + config/wp5.toml (failure-mode settings,
rib mass, rib-pitch sweep). The L-section, stringer spec and rib layout come from columnbuckling.py,
so the WP5 driver and the stand-alone column-buckling script use the same definitions."""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

from columnbuckling import (DEFAULT_STRINGERS, HERE, StringerSpec, dims_from_area,  # noqa: F401
                            euler_sigma_cr, l_section, load_wp5_inputs, rib_stations)

DEFAULT_WP5 = HERE / "config" / "wp5.toml"
DEFAULT_DESIGNS_WP5 = HERE / "config" / "designs_wp5.toml"


@dataclass(frozen=True)
class WP5Config:
    # from stringers.toml
    K: float
    sigma_yc: float
    pitch: object                  # SpanwiseVar, target rib pitch [m]
    extra_y: tuple
    specs: dict
    # from wp5.toml
    skin_edges: object             # "ss" | "clamped" | number (k_c)
    web_edges: object              # "ss" | "clamped" | number (k_s)
    k_v: float
    tension_failure: str           # "yield" | "ultimate"
    t_rib: float                   # [m]
    rib_solidity: float            # fraction of the box cross-section that is rib material
    sweep_pitches: tuple           # [m]
    final: str

    def sigma_t(self, mat) -> float:
        return mat.sigma_u if self.tension_failure == "ultimate" else mat.sigma_y

    def spec(self, name) -> StringerSpec:
        return self.specs.get(name, StringerSpec("from_area"))


def load_config(stringers=DEFAULT_STRINGERS, wp5=DEFAULT_WP5, k_v_default=1.5) -> WP5Config:
    s = load_wp5_inputs(stringers)
    with open(wp5, "rb") as fh:
        d = tomllib.load(fh)
    pl, st, rb, sw = d.get("plates", {}), d.get("strength", {}), d.get("rib_mass", {}), d.get("sweep", {})
    tf = st.get("tension_failure", "yield")
    if tf not in ("yield", "ultimate"):
        raise ValueError("strength.tension_failure must be 'yield' or 'ultimate'")
    for k in ("skin_edges", "web_edges"):
        v = pl.get(k, "ss")
        if not isinstance(v, (int, float)) and v not in ("ss", "clamped"):
            raise ValueError(f"plates.{k} must be 'ss', 'clamped' or a number")
    return WP5Config(K=s.K, sigma_yc=s.sigma_yc, pitch=s.pitch, extra_y=s.extra_y, specs=s.specs,
                     skin_edges=pl.get("skin_edges", "ss"), web_edges=pl.get("web_edges", "ss"),
                     k_v=float(pl.get("k_v", k_v_default)), tension_failure=tf,
                     t_rib=float(rb.get("t_rib_mm", 3.0)) * 1e-3, rib_solidity=float(rb.get("solidity", 0.7)),
                     sweep_pitches=tuple(float(p) * 1e-3 for p in sw.get("pitch_mm", range(300, 901, 50))),
                     final=str(d.get("final", {}).get("design", "")))
