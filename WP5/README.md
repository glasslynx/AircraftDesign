# WP4: preliminary wing-box design, group A11

One run file does everything:

```bash
pip install -r requirements.txt      # Python 3.11 or newer
python run_wp4.py                    # about 10 s
```

Then open **`output/WP4_results.md`**. It holds every number: inputs, V-n speeds, the load-case table, root loads, tip deflection and twist per case and design, section properties, the requirement compliance table and the model checks. The same data at full precision is in `output/tables/*.csv`, and all figures are in `output/figures/`.

Other commands: `python run_wp4.py vn` (V-n only) and `python run_wp4.py loads` (V-n, load cases and loads, no designs). The options `--aircraft`, `--designs` and `--out` select other input files or another output folder.

## How to use it for WP4.3 (no optimiser)

1. Edit the thicknesses, stringer counts and areas of design A, B or C in `config/designs.toml`.
2. Run `python run_wp4.py`.
3. Read section 2 of `output/WP4_results.md`. The requirement table shows the worst load case, its value and the utilisation (applied ÷ allowed) for each design. "compliant" means every utilisation is ≤ 1.
4. Adjust the design and run again.

The values now in `designs.toml` are the group's own designs (stringer counts 6 / 14 / 8, no spar caps, as in the reader). All three meet the requirements. `config/validation_18nov_designs.toml` is only for the comparison with the 18 Nov tool (CHANGELOG section 5).

## Folder structure

```
WP4/
├── run_wp4.py               run file (the only file you start)
├── config/
│   ├── aircraft.toml        all aircraft inputs (planform, masses, engine, gear, fuel, V-n, material, requirements)
│   ├── designs.toml         the three hand-chosen wing-box designs
│   └── validation_18nov_designs.toml   18 Nov tool designs A/B, for the comparison only
├── inputs/
│   ├── airfoil/             NASA SC(2)-0612 coordinates (spar heights, fuel-tank section)
│   └── flow5/               flow5 strip exports at alpha = 0 and 10 deg
├── wp4/                     the analysis package
│   ├── config.py            reads aircraft.toml into typed objects
│   ├── atmosphere.py        ISA
│   ├── geometry.py          chord, sweep, LEMAC, airfoil thickness/camber, spar heights
│   ├── wingcoefficients.py  aerodynamic loads from the two flow5 exports (reader App. B)
│   ├── fuel.py              wet wing-box tank: capacity and fuel mass per span
│   ├── vn.py                V-n diagrams (reader App. E)                       WP4.3.b
│   ├── loadcases.py         load-case table from the V-n corner points         WP4.3.c
│   ├── loads.py             distributed loads, shear, bending, torque, axial   WP4.1
│   ├── design.py            design description, reads designs.toml             WP4.3.e
│   ├── section.py           centroid, I_xx, J (1 or 2 cells), box mass         WP4.2.a/b
│   ├── deflection.py        bending deflection and twist (reader App. D)       WP4.2.c/d
│   ├── verify.py            checks one design against all load cases           WP4.3
│   ├── checks.py            model verification against closed-form results
│   ├── plots.py             all figures
│   └── report.py            WP4_results.md and the CSV tables
├── output/                  written by run_wp4.py (results, tables, figures)
├── README.md                this file
└── CHANGELOG.md             what changed relative to the group's code, and why
```

Data flow: `aircraft.toml` → `model.build_model()` (geometry, aero, fuel tank, V-n diagrams, load cases) → `loads.LoadModel.build()` gives each case's distributed loads → `verify.evaluate_design()` computes the section properties, S, M, T, N, the deflection, twist and stresses for every case → `report` and `plots`.

## Conventions (shared by every module)

| quantity | definition |
|---|---|
| y | spanwise, root (0, centreline) to tip (b/2) [m] |
| x | chordwise from the **local** leading edge, + aft [m] |
| z | normal to the chord plane, + up [m] |
| w(y) | distributed load per unit span, + up [N/m] |
| S(y) | shear force = net upward load outboard of y [N] (reader App. C) |
| M(y) | bending moment, reader sign: **negative when the wing bends up** [Nm] |
| T(y) | torque about the shear centre (= centroid), + nose-up [Nm] |
| N(y) | axial force from thrust, + tension [N] |
| v(y), θ(y) | deflection (+ up) [m] and twist (+ nose-up) [rad], from v'' = −M/EI and θ' = T/GJ |
| units | SI everywhere inside the code; designs.toml takes mm and mm² for convenience |

Loads are limit loads. The stiffness requirements are checked at limit load. The optional yield check uses ultimate load (× 1.5).

## Assumptions (for the report's assumption lists)

WP4.1 loads
* Equivalent trapezoidal wing analysed along y. Sweep enters only through the engine and gear positions (from LEMAC) and the thrust direction. Tip twist is inside the flow5 data.
* Aerodynamic load: linear interpolation in C_L between the α = 0° and 10° flow5 exports (reader B.3). Lift is normalised to n W / 2 per half wing. Prandtl–Glauert applies to α. N' = L' cos α + D' sin α (reader C.2). Induced drag only.
* Section pitching moment about c/4 from the flow5 c_m, interpolated in C_L.
* Wing structural weight (Class II, 3,270 kg) distributed in proportion to the chord, with its CG at 0.40c.
* Fuel uniformly distributed over the wet box volume (∝ c²) from the centreline to 0.83 b/2, with its CG at the box-section centroid (0.437c). OEW and ZFW carry no fuel. MTOW carries 2,841 kg, all of it in the wings.
* Engine and nacelle as a point mass at y_e with its CG ahead of the LE. Thrust is at maximum (lapse σ^0.75), 1.00 m below the chord: a nose-up couple T cos Λ z_t, plus an axial force T sin Λ inboard of the engine.
* Main gear (retracted) as a point mass on the wing.
* Shear centre = centroid of the box section (reader WP4.1).
* Only symmetric manoeuvres. No gusts, no control-surface deflections (reader).

WP4.2 stiffness
* Trapezoidal box between 0.20c and 0.70c with straight skins. Spar heights come from the airfoil thickness at the spars. Spar mid-points are on the chord line (`follow_camber = false`), as in reader Fig. 1.
* Thin walls. Stringers are point areas (Steiner term only); no separate spar caps, as in the reader's box model (skins, spar webs, stringers). The x axis through the centroid is a principal axis.
* Mid spar (design C) from the root to η = 0.40, which makes a two-cell box (Bredt–Batho with twist compatibility).
* Ribs are not modelled. Material AL2024-T81 (E 72.4 GPa, G 28.0 GPa, ρ 2,780 kg/m³, σ_y 450 MPa).
* Cantilever clamped at the centreline. Linear, small deflections, and bending–torsion coupling is ignored.
