# AircraftDesign

AE2111-I Aircraft Design and Systems Engineering Elements, group A11 (TU Delft, 2026).
Conceptual design of an 80-passenger regional jet (two GE CF34-8E5 engines under the wing),
from Class I sizing (WP1) to the minimum-mass wing box (WP5).

## Layout

| Folder | Work package | Start here |
|---|---|---|
| `WP1/` | Class I weight estimate, matching diagram, payload-range | `wp1_sizing.py` |
| `WP2/` | Wing planform, airfoil (NASA SC(2)-0612) critical Mach and flow5 compressibility corrections | `Wing_planform_design_INITIAL.py` |
| `WP3/` | Engine re-sizing, Class II drag and weights, HLD/aileron sizing, fuselage cross-section, three-view, W/S sweep and the WP3.4 design-point optimiser | `wp3_4_optimiser.py` |
| `WP3/wp3_4_codeV4/` | Final self-contained WP3.4 bundle (V4) with its figures and generated report tables | `wp3_4_optimiser.py`, then `wp3_4_report_values.py` |
| `WP4/` | Wing-box loads (V-n, load cases, S/M/T/N), section properties, deflection and twist, stiffness checks of designs A/B/C | `run_wp4.py` |
| `WP5/` | Buckling (web, skin, stringer column), compressive and tensile strength, rib pitch, minimum-mass optimiser | `optimise_wp5.py`, `run_wp5.py` |

`WP4/` and `WP5/` each have their own README with the full description, assumptions and conventions.

## Design point

Final WP3.4 design point (`WP3/wp3_4_codeV4/optimiser/optimum_summary.txt`): W/S 5,046 N/m², AR 10.6,
MTOM about 31,490 kg, S 61.2 m², b 25.5 m, mid-cruise L/D 16.0. WP4 and WP5 take their inputs from
`config/aircraft.toml` in their own folder.

## Requirements

Python 3.11 or newer (the WP4/WP5 tools use `tomllib`).

```bash
pip install numpy scipy matplotlib
```

`WP4/requirements.txt` and `WP5/requirements.txt` list the same three packages. The old root
`V-n_diagrams.py` also needs `astropy`; the WP4/WP5 V-n module does not.

## How to run

Run each script from inside its own folder.

```bash
# WP1: Class I sizing
cd WP1 && python wp1_sizing.py

# WP3.4: final bundle (self-contained, has its own copies of WP1/WP3 modules and the airfoil file)
cd WP3/wp3_4_codeV4 && python wp3_4_optimiser.py && python wp3_4_report_values.py

# WP4: loads and stiffness of the hand-sized designs (~10 s)
cd WP4 && python run_wp4.py            # results in output/WP4_results.md
python wp4_viewer.py                   # optional results viewer (tkinter)

# WP5: optimise A, B, C and run the full check (~1.5 min)
cd WP5 && python optimise_wp5.py       # writes config/designs_wp5.toml, then runs run_wp5.py
python run_wp5.py                      # check config/designs_wp5.toml only (~25 s)
```

Scripts in `WP3/` (outside `wp3_4_codeV4/`) import `wp1_sizing` from `../WP1` and read the airfoil
file from `../WP2`, so keep the folder structure as it is.

## Results

| WP | Where |
|---|---|
| WP3.4 | `WP3/wp3_4_codeV4/optimiser/`, `report/generated/*.tex`, `report/figures/` |
| WP4 | `WP4/output/WP4_results.md`, `output/tables/*.csv`, `output/figures/` |
| WP5 | `WP5/output/wp5/WP5_results.md`, `optimiser_summary.md`, `tables/`, `latex/`, `figures/` |

Current WP5 designs (14 Dec, box + ribs, both wings, all margins ≥ 1.01):
A skin-dominated 1,670 kg, B stringer-dominated 1,671 kg, C spar-dominated 1,662 kg.

## Notes

* `WP5/` started as a copy of `WP4/` (its own `wp4/` package and `run_wp4.py`); `WP4/` is kept unchanged as submitted.
* Root `V-n_diagrams.py` is the group's original V-n script (needs a `V-n diagram settings.txt` that is not in the repo);
  it is superseded by `WP4/wp4/vn.py`. `engine loads.py` at the root is empty.
