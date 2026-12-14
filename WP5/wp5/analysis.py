"""WP5 per-design analysis: rib layout, margins of all modes, rib mass, trade-off metrics, rib-pitch sweep."""
from __future__ import annotations

import math

import numpy as np

from wp4.design import SpanwiseVar
from wp4.verify import evaluate_design

from .inputs import WP5Config, rib_stations
from .margins import MODES, StationCache, design_margins

BUCKLING = ("web", "skin", "column")


def rib_mass_half(ribs, cache: StationCache, cfg: WP5Config, rho: float) -> float:
    """Mass of the ribs of ONE half wing [kg]: plate t_rib over the enclosed box area x solidity."""
    return float(sum(rho * cfg.t_rib * cfg.rib_solidity * cache(y).A_enc for y in ribs))


def rib_mass_both(ribs, cache, cfg, rho) -> float:
    """Both wings; the root rib at the centreline (y = 0) is shared and counted once."""
    m_half = rib_mass_half(ribs, cache, cfg, rho)
    m_root = rib_mass_half([ribs[0]], cache, cfg, rho) if abs(ribs[0]) < 1e-9 else 0.0
    return 2 * m_half - m_root


def analyse_design(model, design, cfg: WP5Config, case_loads, pitch=None, ribs=None):
    """Everything WP5 needs for one design. pitch: override the rib pitch (SpanwiseVar or metres);
    ribs: explicit rib positions [m] (sectioned designs), overrides the pitch."""
    ac, geom = model.ac, model.geom
    dr = evaluate_design(ac, design, geom, case_loads)
    if ribs is not None:
        ribs = np.asarray(ribs, float)
        _, fixed = rib_stations(ac, design, SpanwiseVar.const(1e9), cfg.extra_y)
    else:
        pv = cfg.pitch if pitch is None else (pitch if isinstance(pitch, SpanwiseVar) else SpanwiseVar.const(pitch))
        ribs, fixed = rib_stations(ac, design, pv, cfg.extra_y)
    bays, cache = design_margins(model, design, cfg.spec(design.name), cfg, case_loads, ribs, dr.props.x_c)
    return dict(design=design, dr=dr, ribs=ribs, fixed=fixed, bays=bays, cache=cache,
                metrics=metrics(model, design, dr, ribs, bays, cache, cfg))


def metrics(model, design, dr, ribs, bays, cache, cfg) -> dict:
    ac = model.ac
    rho = ac.material.rho
    m_ribs = rib_mass_both(ribs, cache, cfg, rho)
    y, area = dr.props.y, dr.props.area
    y1 = ac.planform.half_span
    tank = (y >= ac.fuel.tank_eta_start * y1) & (y <= ac.fuel.tank_eta_end * y1)
    vol_struct = 2 * float(np.trapezoid(np.where(tank, area, 0.0), y))
    u = dr.utilisation()
    worst = {m: min(bays, key=lambda b: b.modes[m].MS) for m in MODES}
    n_str_root = int(dr.props.n_str_top[0] + dr.props.n_str_bot[0])
    return dict(
        mass_box=dr.mass_total, mass_ribs=m_ribs, mass_total=dr.mass_total + m_ribs,
        n_ribs_half=len(ribs), n_bays=len(bays), pitch_max=float(np.diff(ribs).max()),
        n_spars=2 + (design.mid_spar is not None), n_str_root=n_str_root,
        n_runouts=len(design.n_str_top.breaks) + len(design.n_str_bot.breaks),
        vol_struct_tank=vol_struct, util_v=u["v_tip"], util_theta=u["theta_tip"],
        min_ms={m: worst[m].modes[m].MS for m in MODES}, worst=worst,
        min_ms_all=min(b.MS_min for b in bays),
        min_ms_buckling=min(worst[m].modes[m].MS for m in BUCKLING),
        n_bays_fail=sum(b.MS_min < 1 for b in bays),
        compliant=all(b.MS_min >= 1 for b in bays) and u["v_tip"] <= 1 and u["theta_tip"] <= 1,
    )


def pitch_sweep(model, design, cfg: WP5Config, case_loads, cache=None):
    """Lowest buckling MS and total mass for every pitch in wp5.toml [sweep] (same skins/spars/stringers)."""
    ac = model.ac
    dr = evaluate_design(ac, design, model.geom, case_loads)
    rows = []
    for p in cfg.sweep_pitches:
        ribs, _ = rib_stations(ac, design, SpanwiseVar.const(p), cfg.extra_y)
        bays, cache = design_margins(model, design, cfg.spec(design.name), cfg, case_loads, ribs,
                                     dr.props.x_c, cache)
        ms = {m: min(b.modes[m].MS for b in bays) for m in MODES}
        m_ribs = rib_mass_both(ribs, cache, cfg, ac.material.rho)
        rows.append(dict(pitch=p, n_ribs=len(ribs), MS_buckling=min(ms[m] for m in BUCKLING), ms=ms,
                         mass_ribs=m_ribs, mass_total=dr.mass_total + m_ribs))
    return rows


def best_pitch(rows):
    """Largest pitch whose buckling margins are all >= 1 (None if none)."""
    ok = [r for r in rows if r["MS_buckling"] >= 1 and not math.isinf(r["MS_buckling"])]
    return max(ok, key=lambda r: r["pitch"]) if ok else None
