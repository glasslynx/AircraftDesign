import numpy as np
import matplotlib.pyplot as plt

from deflection_and_intergration import bending_deflection, twist, check_requirements, plot_results
from Geometry_and_Bending import I_xx_func, y_points
from torsion import J_func

b = 25.47                                   # full span [m], aircraft.toml

# --- PLACEHOLDERS until WP4.1 delivers M(y) and T(y) as functions ---
M = lambda y: 2.0e6 * (1 - y / (b / 2))**2  # [Nm], WP4.1 sign: positive for upward lift
T = lambda y: 5.0e4 * (1 - y / (b / 2))     # [Nm]

# WP4.1's M is positive for upward lift, the reader's (and our) convention is negative -> flip
slope, v = bending_deflection(y_points, lambda y: -M(y), I_xx_func)
theta = twist(y_points, T, J_func)

print(check_requirements(v, theta, b))
plot_results([("Placeholder load", v, theta)], b)
plt.show()
