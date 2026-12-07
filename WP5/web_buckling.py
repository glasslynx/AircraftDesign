import astropy.units as u
import numpy as np
import math

# 1. Define the load case parameters (matching make_load_case inputs)
n = 2.5
rho = 0.380          # [kg/m^3] (use 1.225 if V is V_EAS)
V = 228.3            # [m/s]    (use V_EAS if rho is 1.225)

E = 72.4 * u.GPa
v = 0.33

# Matching spanwise stations from root (0 m) to tip (b/2 = 12.735 m) [m]
y_values = np.array([
    0.00, 0.91, 1.82, 2.73, 3.64,
    4.45, 4.47,  # jump across engine mount (~4.46 m)
    5.46, 6.37, 7.28, 8.19, 9.10, 10.01, 10.92, 12.735
])

# Dummy shear force array in Newtons [N] (same 1D float ndarray form as S_values)
S_values = np.array([
    315000.0, 292400.0, 268900.0, 244500.0, 219200.0,
    196100.0, 231000.0,
    202500.0, 173200.0, 143100.0, 112400.0, 81500.0, 51200.0, 23400.0, 0.0
])


# Safety factor on limit loads (CS25.303, reader Appendix E).
# Set to 1.0 if the V and T you pass in are already ultimate loads (i.e. already x1.5).
SAFETY_FACTOR = 1.5

# Shear buckling coefficient k_s versus panel aspect ratio a/b (a = long side,
# b = short side), read from Figure 16 of the reader (Bruhn, 1973).
KS_ASPECT_RATIO = np.array([1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0])
KS_HINGED       = np.array([9.35, 7.13, 6.35, 5.99, 5.79, 5.68, 5.60, 5.55, 5.51])
KS_CLAMPED      = np.array([14.58, 11.47, 10.38, 9.88, 9.60, 9.44, 9.33, 9.26, 9.20])
# Value each curve tends to for very long panels; used beyond a/b = 5 (conservative)
KS_HINGED_LONG  = 5.35
KS_CLAMPED_LONG = 8.98


def shear_buckling_coefficient(a, b, edges="hinged"):
    ratio = max(a, b) / min(a, b)
    if edges == "hinged":
        table, long_value = KS_HINGED, KS_HINGED_LONG
    elif edges == "clamped":
        table, long_value = KS_CLAMPED, KS_CLAMPED_LONG
    else:
        raise ValueError('edges must be "hinged" or "clamped".')
    return float(np.interp(ratio, KS_ASPECT_RATIO, table, right=long_value))


def shear_crit (k_s, E, v, t, b):
    shear_stress = ((math.pi**2 * k_s * E) / (12 * (1 - v**2))) * (t / b)**2
    return shear_stress


def margin_of_safety (tau_applied, tau_cr, safety_factor=SAFETY_FACTOR):
    tau_applied = u.Quantity(tau_applied, u.Pa)  # plain numbers are taken as Pa
    tau_cr = u.Quantity(tau_cr, u.Pa)
    with np.errstate(divide="ignore"):
        ms = tau_cr / (safety_factor * tau_applied)
    return ms.to_value(u.dimensionless_unscaled)


def failure_check (tau_applied, k_s, E, v, t, b, safety_factor=SAFETY_FACTOR):
    tau_cr = shear_crit(k_s, E, v, t, b)
    return margin_of_safety(tau_applied, tau_cr, safety_factor) <= 1.0


def polygon_area(Q):
    x, z = Q[:, 0], Q[:, 1]
    return 0.5 * abs(np.dot(x, np.roll(z, -1)) - np.dot(z, np.roll(x, -1)))

def shear (
    y,
    V,
    T,
    has_third_spar,
    k_v,
    corners_fn,
    t,
    t_mid,
    f_mid
    ):
    # Reorder corners from [UL, BL, BR, UR] to [UL, UR, BR, BL]
    P = np.asarray(corners_fn(y), dtype=float)[[0, 3, 2, 1]]
    UL, UR, BR, BL = P

    t_up, t_rear, t_low, t_front = t
    L = lambda p, q: np.linalg.norm(q - p)

    # y-dependent spar heights
    h_front = L(BL, UL)
    h_rear = L(UR, BR)

    # =========================================================================
    # PART 1: 3 SPARS (2-CELL WING BOX)
    # =========================================================================
    if has_third_spar:
        if t_mid is None:
            raise ValueError("t_mid must be provided when has_third_spar is True.")

        # Middle spar endpoints and y-dependent height
        MT = UL + f_mid * (UR - UL)
        MB = BL + f_mid * (BR - BL)
        h_mid = L(MT, MB)

        # 1. Vertical shear stress (distributed over all 3 spar web areas)
        tau_ave_shear = abs(V) / (h_front * t_front + h_rear * t_rear + h_mid * t_mid)
        tau_max_shear = k_v * tau_ave_shear

        # 2. Torsional shear flows q1, q2 from multi-cell compatibility + torque balance
        A1 = polygon_area(np.array([UL, MT, MB, BL]))
        A2 = polygon_area(np.array([MT, UR, BR, MB]))

        s1 = L(UL, MT) / t_up + L(MB, BL) / t_low + h_front / t_front
        s2 = L(MT, UR) / t_up + h_rear / t_rear + L(BR, MB) / t_low
        sm = h_mid / t_mid

        M = np.array([
            [s1 + sm, -sm,     -2.0 * A1],
            [-sm,     s2 + sm, -2.0 * A2],
            [2.0 * A1, 2.0 * A2, 0.0],
        ])
        q1, q2, _ = np.linalg.solve(M, np.array([0.0, 0.0, abs(T)]))

        tau_torsion_front = abs(q1) / t_front
        tau_torsion_rear  = abs(q2) / t_rear
        tau_torsion_mid   = abs(q1 - q2) / t_mid

        # 3. Superposition (worst-case magnitude sum per spar web)
        return {
            "front": tau_max_shear + tau_torsion_front,
            "rear":  tau_max_shear + tau_torsion_rear,
            "mid":   tau_max_shear + tau_torsion_mid,
        }

    # =========================================================================
    # PART 2: 2 SPARS (1-CELL WING BOX)
    # =========================================================================
    else:
        # 1. Vertical shear stress (distributed over front and rear spar web areas)
        tau_ave_shear = abs(V) / (h_front * t_front + h_rear * t_rear)
        tau_max_shear = k_v * tau_ave_shear

        # 2. Torsional shear flow q = T / (2 * A)
        A = polygon_area(P)
        q = abs(T) / (2.0 * A)

        tau_torsion_front = q / t_front
        tau_torsion_rear  = q / t_rear

        # 3. Superposition (worst-case magnitude sum per spar web)
        return {
            "front": tau_max_shear + tau_torsion_front,
            "rear":  tau_max_shear + tau_torsion_rear,
        }


def spar_heights(y, corners_fn, has_third_spar, f_mid):
    """
    Spar web heights [m] at spanwise station y, using the same geometry as shear().

    Returns
    -------
    dict
        Height of each spar web ("front", "rear", and "mid" if 3 spars).
    """
    P = np.asarray(corners_fn(y), dtype=float)[[0, 3, 2, 1]]
    UL, UR, BR, BL = P
    heights = {
        "front": np.linalg.norm(UL - BL),
        "rear":  np.linalg.norm(BR - UR),
    }
    if has_third_spar:
        MT = UL + f_mid * (UR - UL)
        MB = BL + f_mid * (BR - BL)
        heights["mid"] = np.linalg.norm(MB - MT)
    return heights


def web_margins(
    y,
    V,
    T,
    has_third_spar,
    k_v,
    corners_fn,
    t,
    t_mid,
    f_mid,
    rib_spacing,
    edges="hinged",
    E=E,
    v=v,
    safety_factor=SAFETY_FACTOR,
    ):
    t_up, t_rear, t_low, t_front = t
    thickness = {"front": t_front, "rear": t_rear, "mid": t_mid}

    tau_applied = shear(y, V, T, has_third_spar, k_v, corners_fn, t, t_mid, f_mid)
    heights = spar_heights(y, corners_fn, has_third_spar, f_mid)

    margins = {}
    for spar, tau in tau_applied.items():
        h = heights[spar]
        k_s = shear_buckling_coefficient(rib_spacing, h, edges)
        tau_cr = shear_crit(k_s, E, v, thickness[spar], min(h, rib_spacing))
        margins[spar] = margin_of_safety(tau, tau_cr, safety_factor)
    return margins


def web_margins_per_bay(
    rib_positions,
    V_fn,
    T_fn,
    has_third_spar,
    k_v,
    corners_fn,
    t,
    t_mid,
    f_mid,
    n_points=20,
    edges="hinged",
    E=E,
    v=v,
    safety_factor=SAFETY_FACTOR,
    ):
    ribs = np.asarray(rib_positions, dtype=float)
    third = has_third_spar if callable(has_third_spar) else (lambda y: has_third_spar)

    result = {key: [] for key in ("y_start", "y_end", "front", "rear", "mid", "min")}
    for y0, y1 in zip(ribs[:-1], ribs[1:]):
        rib_spacing = y1 - y0
        worst = {"front": np.inf, "rear": np.inf, "mid": np.inf}
        has_mid = False

        for y in np.linspace(y0, y1, n_points):
            three = bool(third(y))
            margins = web_margins(
                y, float(V_fn(y)), float(T_fn(y)), three, k_v, corners_fn,
                t, t_mid, f_mid, rib_spacing, edges, E, v, safety_factor,
            )
            for spar, ms in margins.items():
                worst[spar] = min(worst[spar], ms)
            has_mid = has_mid or three

        if not has_mid:
            worst["mid"] = np.nan
        result["y_start"].append(y0)
        result["y_end"].append(y1)
        for spar in ("front", "rear", "mid"):
            result[spar].append(worst[spar])
        result["min"].append(np.nanmin([worst["front"], worst["rear"], worst["mid"]]))

    return {key: np.array(val) for key, val in result.items()}


def plot_margins(bay_margins, title="Spar web shear buckling", ax=None):
    import matplotlib.pyplot as plt

    if ax is None:
        _, ax = plt.subplots()
    edges_y = np.append(bay_margins["y_start"], bay_margins["y_end"][-1])
    for spar in ("front", "rear", "mid"):
        ms = bay_margins[spar]
        if np.all(np.isnan(ms)):
            continue
        ax.stairs(ms, edges_y, label=f"{spar} spar")
    ax.axhline(1.0, color="k", linestyle="--", linewidth=1, label="MS = 1")
    ax.set_xlabel("Spanwise position y [m]")
    ax.set_ylabel("Margin of safety [-]")
    ax.set_title(title)
    ax.legend()
    return ax