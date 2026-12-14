# WP5 (group A11): buckling, tension and the minimum-mass wing box

This folder is a **copy** of the WP4 tool (WP4\WP4, 30 Nov). The `wp4/` package, `run_wp4.py` and the
WP4 inputs (`config/aircraft.toml`, `config/designs.toml`, `README.md`, `CHANGELOG.md`) describe WP4; the
original WP4 folder is not used. WP5 adds:

| file | what |
|---|---|
| `optimise_wp5.py` | **step 1**: minimum-mass design of concepts A, B, C → `config/designs_wp5.toml`, then runs step 2 |
| `run_wp5.py` | **step 2**: all WP5 checks of `config/designs_wp5.toml`, rib-pitch study, figures, tables |
| `config/optimiser.toml` | concepts (skin range, stringer range, third spar), stringer types, sections, pitch range, search windows |
| `config/designs_wp5.toml` | the WP5 designs (written by `optimise_wp5.py`; can be edited by hand and re-checked) |
| `config/wp5.toml` | plate edge conditions, k_v, tension failure stress, rib mass model, rib-pitch study |
| `config/stringers.toml` | column-buckling settings; ribs and stringer shape for WP4-format designs only |
| `wp5/optimise.py` | optimiser method (explained at the top of the file) |
| `wp5/layout.py` | the sectioned design format: ribs, stringer counts and types per section |
| `wp5/margins.py` | the five failure modes per rib bay (web, skin, column, compressive, tension) |
| `wp5/analysis.py` | rib layout, rib mass, trade-off metrics, rib-pitch study |
| `wp5/figures.py`, `wp5/report.py` | figures (names match the WP5 report template), CSV, Markdown, LaTeX tables |
| `columnbuckling.py` | stand-alone check of mode 3 only (output in `output/wp5/column_only/`) |

```bash
python optimise_wp5.py          # optimise A, B, C (~1 min on 4 cores) + full WP5 check (~20 s)
python optimise_wp5.py --full   # wide search, ignores the [search] windows (~4.5 min + check)
python run_wp5.py               # only the WP5 check of config/designs_wp5.toml (~25 s)
python run_wp5.py --designs config/designs.toml   # the WP4 designs (they fail WP5 buckling)
```

Start reading at `output/wp5/WP5_results.md` (section 1 says whether every margin is ≥ 1) and
`output/wp5/optimiser_summary.md`. Figures in `output/wp5/figures/` (copy them to the template's
`figures/wp5/`), per-bay tables in `output/wp5/tables/margins_<design>.csv`, LaTeX tables in `output/wp5/latex/`.

## What is checked (reader WP5.1, WP5.2, App. F)

Margin of safety = failure stress / applied stress at ultimate load (×1.5). One value per rib bay: the
worst station, element and load case in that bay (all 30 WP4 load cases, both skins).

| mode | failure stress | applied stress |
|---|---|---|
| spar web shear buckling | τ_cr = π² k_s E/(12(1−ν²)) (t/b)², b = min(web height, rib pitch), k_s = 5.35 + 4(b/a)² | 1.5 (k_v V/Σht + \|T\| q/t), q from the 1- or 2-cell WP4 torsion solution |
| skin buckling | σ_cr = π² k_c E/(12(1−ν²)) (t/b)², b = stringer pitch along the skin, a = rib pitch, k_c = min_m (mb/a + a/mb)² | bending + axial stress at the more compressed panel edge |
| stringer column buckling | σ_cr = K π² E I/(L² A), K = 1, L = rib bay length, L-section alone | bending + axial stress at the stringer |
| compressive strength | σ_yc = 450 MPa | largest compression in the section (box corner) |
| tensile strength (WP5.2) | σ_y = 450 MPa (or σ_u, `wp5.toml`) | largest tension in the section |

The assumptions list (IDs as in the report template) is at the end of `WP5_results.md`. Elastic buckling
stresses above 450 MPa are not plasticity-corrected; the compressive-strength check covers that range.

## Design rules (group decisions, all in `config/optimiser.toml`)

* **4 sections** between ribs that are needed anyway: root | main gear (2.403 m) | engine pylon (4.457 m) |
  fuel-tank closing rib (10.570 m) | tip (12.735 m).
* **Ribs**: one nominal pitch per section, 300–800 mm in 20 mm steps, not decreasing towards the tip. Ribs
  start at the inboard section rib; the last bay of a section takes the rest of its length (a shorter
  closing bay, or a longer last bay if the rest is under half a pitch). Every bay is checked with its real length.
* **Skin**: one thickness per section, top = bottom, a multiple of 0.5 mm (`[skin] step_mm`) within the
  concept's `skin_mm` range (A 5–10, B 3–6, C 4–8 mm, which keeps the philosophies apart). It may step at the
  section ribs (skin splices on a rib).
* **Stringers** (prescribed): 4 equal-leg L types for all concepts, legs multiples of 5 mm, walls of 0.5 mm:
  S1 60×60×5, S2 60×60×4, S3 35×35×3, S4 35×35×2.5. Per section one type and one count per skin.
* **Spar webs**: front, rear and (C) third spar each one thickness over the whole span, a multiple of 0.5 mm.
  C's third spar at 0.45c runs from the root to the pylon rib.

Optimised: per section the rib pitch, the skin and the stringer type and count per skin; the spar webs.

## Method (`wp5/optimise.py`)

Every margin depends only on the local cross-section and loads, so with the spar webs and the torque fixed
each section is optimised on its own (one parallel job per concept and section).

1. **Spar webs**: the thinnest constant webs with every web shear-buckling margin ≥ 1.01 in all sections at
   the largest pitch (800 mm, the worst case for web buckling; web buckling does not depend on the stringers).
2. **Skin and stringers per section and pitch**: for every skin in the range and every pair of stringer types (top, bottom) a staircase search
   over the counts (fewer top stringers → find the fewest feasible bottom stringers). The mass is linear in
   the counts, so any candidate (skin, types, counts) not lighter than the best one so far is skipped without a check.
3. **Pitches**: the lightest combination of section pitches that does not decrease towards the tip.
4. Pass 2 repeats 1–3 with the torque of the new shear centre; then each spar web is thinned in 0.5 mm
   steps while every margin of the chosen layout stays ≥ 1.01. Finally `run_wp5.py` checks the result at
   every station.

**Search windows** (`[search]`): to keep the run short, each section only tries the skins, stringer types,
counts and pitches around the optimum of the full search. If a result lands on a window edge the optimiser
prints a NOTE; then run `--full` once and widen the window.

## Current designs (`config/designs_wp5.toml`, 14 Dec)

All three pass every WP5 check (lowest MS 1.01) and the WP4 stiffness requirements. Mass = box + ribs,
both wings (full check). Per section: rib pitch, skin (top = bottom), stringers top / bottom.

| concept | spars front / rear / third | mass | ribs per half wing |
|---|---|---|---|
| A skin-dominated | 7.5 / 5 / – mm | 1,670 kg | 29 |
| B stringer-dominated | 7.5 / 5.5 / – mm | 1,671 kg | 28 |
| C spar-dominated | 6 / 4.5 / 5.5 mm | 1,662 kg | 28 |

| concept | root – gear | gear – pylon | pylon – tank end | tank end – tip |
|---|---|---|---|---|
| A | 420 mm, 8.5 mm, 10 S3 / 10 S3 | 440 mm, 7.5 mm, 8 S4 / 7 S4 | 440 mm, 6 mm, 9 S4 / 7 S3 | 800 mm, 5 mm, 4 S4 / 4 S4 |
| B | 440 mm, 6 mm, 12 S1 / 14 S2 | 440 mm, 6 mm, 22 S4 / 21 S4 | 440 mm, 6 mm, 10 S4 / 8 S4 | 800 mm, 3 mm, 8 S4 / 8 S4 |
| C | 440 mm, 7 mm, 10 S2 / 8 S1 | 440 mm, 7 mm, 11 S4 / 9 S3 | 440 mm, 6 mm, 9 S4 / 9 S4 | 800 mm, 4 mm, 6 S4 / 6 S4 |

The three masses are within 1 %: the root is set by the compressive / tensile strength (MS 1.01 in all
three), so each needs about the same bending material; the concepts differ in where it sits.

## Workflow

Change a rule in `config/optimiser.toml` (skin, stringer types, ranges) and run `optimise_wp5.py`, or edit
`config/designs_wp5.toml` by hand and run `run_wp5.py`. Note that `optimise_wp5.py` overwrites
`config/designs_wp5.toml`.
