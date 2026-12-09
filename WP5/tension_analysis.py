import os
import sys
import matplotlib.pyplot as plt
import numpy as np

# --- where the group's wp4 package lives (folder that CONTAINS the "wp4" folder) ---
# Clone/download the GitHub repo and point this to its WP5 folder, or set env var WP5_DIR.
WP5_DIR = os.environ.get("WP5_DIR", r"C:\path\to\AircraftDesign\WP5")
sys.path.insert(0, WP5_DIR)

from wp4.model import build_model
from wp4.design import load_designs
from wp4.verify import evaluate_design, critical_cases
from wp4.section import compute_section

# --- imports from the WP4/WP5 model ---------------------------------------------
model = build_model()                      # reads config/aircraft.toml
designs = load_designs()                   # reads config/designs.toml (designs A, B, C)
design = designs[0]                        # choose design A, B or C
crit = critical_cases(model.case_loads(designs))["positive"]   # worst positive load case
res = evaluate_design(model.ac, design, model.geom, [crit])
r = res.cases[0]

y = res.props.y                            # spanwise grid
y_max = model.ac.planform.half_span        # y of span (b/2)
M = r.M                                    # Bending as function of y (import)
I = res.props.I_xx                         # Moment of Inertia (import)
N = r.N                                    # axial load as function of y (import)
A_tot = res.props.area                     # cross sectional area (import)
z_c = res.props.z_c                        # centroid height: z is measured from here

o_ult = int(485000000)
o_yield = int(450000000)
S_fail_stringer = o_ult  # tension failure for material
S_fail_spar = o_ult


def SafetyMargin(M, z, I, N, A_tot, S_fail):
    S_applied = 1.5 * (M*z/I + N/A_tot)
    # margin = failure / applied (reader); only tension (S_applied > 0) can fail here
    if S_applied <= 0:
        return np.inf
    return S_fail/S_applied


lowest_MS = np.full(len(y), np.inf)
for k, yk in enumerate(y):
    sec = compute_section(float(yk), design, model.geom)
    stringer = np.vstack([sec["stringers_top"], sec["stringers_bot"]])  # (x, z) pairs
    spar = sec["corners"]                                               # (x, z) pairs
    for i in range(len(stringer)):
        z_stringer = stringer[i][1] - z_c[k]
        MS = SafetyMargin(M[k], z_stringer, I[k], N[k], A_tot[k], S_fail_stringer)
        lowest_MS[k] = min(lowest_MS[k], MS)

    for i in range(len(spar)):
        z_spar = spar[i][1] - z_c[k]
        MS = SafetyMargin(M[k], z_spar, I[k], N[k], A_tot[k], S_fail_spar)
        lowest_MS[k] = min(lowest_MS[k], MS)

plt.figure(figsize=(8, 4.5))
plt.plot(y, lowest_MS, label="Lowest MS")
plt.xlabel("Spanwise position y")
plt.ylabel("Lowest Margin of Safety (MS)")
plt.title("Lowest Safety Margin along y")
plt.grid(True)
plt.legend()
plt.tight_layout()
plt.show()
