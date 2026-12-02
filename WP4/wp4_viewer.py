"""WP4 results viewer, group A11 (AE2111-I).

A desktop window that shows everything run_wp4.py computes: an overview of the wing-box
designs (mass, compliance, utilisation), every figure (zoom / pan / save), every CSV table
(sortable, searchable, filter by design, plot any column) and the full WP4_results.md.

Put this file in the WP4 folder, next to run_wp4.py, and start it with

    python wp4_viewer.py              # open the viewer on output/ (run WP4 from the window)
    python wp4_viewer.py --run        # run run_wp4.py first, then show the results
    python wp4_viewer.py --dark       # start in dark mode (the moon button toggles it)
    python wp4_viewer.py --out DIR    # look at another output folder

It only reads the files that run_wp4.py writes (output/figures, output/tables,
output/WP4_results.md); it does not change or import the analysis code. "Run WP4" starts
run_wp4.py as a separate process with the chosen designs file and reloads when it finishes.

Needs: Python 3.11+, numpy and matplotlib (already needed by WP4), tkinter (part of the
standard Windows Python). Recommended for the modern Windows 11 look:

    pip install sv-ttk

Without sv-ttk the viewer still runs, with a simpler built-in theme.
"""
from __future__ import annotations

import argparse
import csv
import os
import queue
import re
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import matplotlib

matplotlib.use("TkAgg")
import matplotlib.image as mpimg  # noqa: E402
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

try:
    import sv_ttk  # Sun Valley theme (Windows 11 look)
except ImportError:  # pragma: no cover
    sv_ttk = None

if os.name == "nt":  # sharp text on high-DPI Windows screens
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass

WP4_DIR = Path(__file__).resolve().parent

# --------------------------------------------------------------------------- #
#  colours                                                                    #
# --------------------------------------------------------------------------- #
PALETTES = {
    "light": dict(bg="#fafafa", card="#ffffff", text="#111827", muted="#6b7280", border="#e5e7eb",
                  track="#e5e7eb", accent="#2563eb", ok="#15803d", ok_bg="#dcfce7", warn="#b45309",
                  warn_bg="#fef3c7", bad="#b91c1c", bad_bg="#fee2e2", stripe="#f9fafb", plot_bg="#ffffff",
                  grid="#e5e7eb", header="#ffffff"),
    "dark": dict(bg="#1c1c1c", card="#262626", text="#f3f4f6", muted="#9ca3af", border="#3a3a3a",
                 track="#3f3f46", accent="#60a5fa", ok="#4ade80", ok_bg="#14532d", warn="#fbbf24",
                 warn_bg="#713f12", bad="#f87171", bad_bg="#7f1d1d", stripe="#2c2c2c", plot_bg="#262626",
                 grid="#3a3a3a", header="#202020"),
}
DESIGN_COLORS = {"A": "#2563eb", "B": "#dc2626", "C": "#16a34a", "D": "#9333ea", "E": "#ea580c"}


def design_color(name: str, i: int = 0) -> str:
    return DESIGN_COLORS.get(name, ["#2563eb", "#dc2626", "#16a34a", "#9333ea", "#ea580c"][i % 5])


def util_color(u: float, P: dict) -> tuple[str, str]:
    if u <= 0.8:
        return P["ok"], P["ok_bg"]
    if u <= 1.0:
        return P["warn"], P["warn_bg"]
    return P["bad"], P["bad_bg"]


# --------------------------------------------------------------------------- #
#  what each output file is                                                   #
# --------------------------------------------------------------------------- #
FIG_GROUPS = [  # (group title, regex on the file stem)
    ("V-n diagrams", r"^vn_"),
    ("Loads", r"^(inputs_|load_cases|distributed_loads|diagram_)"),
    ("Wing-box sections", r"^(stiffness|cross_section|section_)"),
    ("Deflection and twist", r"^deflection_"),
    ("Compliance", r"^(utilisation|strength_)"),
]
FIG_TITLES = {
    "vn_overview": ("All V-n diagrams", "Manoeuvre envelopes for every weight and altitude, side by side"),
    "inputs_aero_mass": ("Aerodynamic and mass inputs", "Section c_l and c_m from flow5, wing and fuel mass per unit span"),
    "load_cases_root": ("Root loads, all load cases", "Root shear and bending moment of every case; critical cases starred"),
    "distributed_loads": ("Distributed loads", "Aerodynamic, wing and fuel loads of the critical cases"),
    "diagram_shear": ("Shear force S(y)", "Internal shear force along the span, critical cases"),
    "diagram_bending": ("Bending moment M(y)", "Internal bending moment along the span, critical cases"),
    "diagram_torque": ("Torque T(y)", "Torque about the shear centre, one line per design"),
    "diagram_axial": ("Axial force N(y)", "Axial force from engine thrust, critical cases"),
    "stiffness_Ixx_J": ("Section stiffness", "I_xx, torsional constant J and shear-centre position along the span"),
    "cross_sections": ("Cross-sections", "Wing-box sections at the root, 35 % and 70 % semi-span"),
    "utilisation": ("Requirement utilisation", "Applied / allowed for every requirement, worst load case"),
}
TABLE_TITLES = {
    "designs": ("Design summary", "One row per design: mass, worst values and utilisations"),
    "vn_speeds": ("V-n speeds", "Characteristic speeds per diagram, m/s EAS"),
    "load_cases": ("Load cases", "Every load case with flight condition and root loads"),
    "design_x_loadcase": ("Design x load case", "Tip values, peak stresses and utilisations for every combination"),
    "model_checks": ("Model checks", "Verification of the model against closed-form results"),
}
TABLE_ORDER = ["designs", "vn_speeds", "load_cases", "design_x_loadcase", "model_checks"]


def fig_info(stem: str) -> tuple[str, str]:
    if stem in FIG_TITLES:
        return FIG_TITLES[stem]
    m = re.match(r"^vn_(\w+?)_([\d.]+)km$", stem)
    if m:
        return f"V-n, {m.group(1)} at {m.group(2)} km", f"Manoeuvre diagram for {m.group(1)} at h = {m.group(2)} km"
    m = re.match(r"^deflection_(\w+)$", stem)
    if m:
        return f"Deflection, design {m.group(1)}", "Bending deflection and twist along the span, critical cases"
    return stem.replace("_", " ").capitalize(), stem


def table_info(stem: str) -> tuple[str, str]:
    if stem in TABLE_TITLES:
        return TABLE_TITLES[stem]
    m = re.match(r"^spanwise_(\w+)$", stem)
    if m:
        return f"Spanwise, design {m.group(1)}", "Section properties and S, M, T, N, v, θ, σ, τ of the critical cases along y"
    return stem.replace("_", " ").capitalize(), stem


def design_of(stem: str) -> str | None:
    m = re.match(r"^(deflection|spanwise|section)_(\w+)$", stem)
    return m.group(2) if m else None


# --------------------------------------------------------------------------- #
#  reading the output folder                                                  #
# --------------------------------------------------------------------------- #
def to_number(s):
    try:
        return float(s)
    except (TypeError, ValueError):
        return None


def fmt(s: str) -> str:
    """Format a CSV cell like WP4_results.md (about 4 significant digits)."""
    if s in ("True", "False"):
        return "yes" if s == "True" else "NO"
    v = to_number(s)
    if v is None or s.strip().lstrip("-").isdigit():
        return s
    a = abs(v)
    if a == 0:
        return "0"
    if a >= 1e5 or a < 1e-3:
        return f"{v:.4g}"
    if a >= 1000:
        return f"{v:,.0f}"
    return f"{v:.4g}"


class Table:
    def __init__(self, path: Path):
        self.path, self.stem = path, path.stem
        with open(path, newline="") as fh:
            rows = list(csv.reader(fh))
        self.cols = rows[0] if rows else []
        self.rows = rows[1:]

    def col(self, name, rows=None):
        j = self.cols.index(name)
        return [to_number(r[j]) for r in (self.rows if rows is None else rows)]

    def numeric_cols(self):
        return [c for j, c in enumerate(self.cols)
                if self.rows and all(to_number(r[j]) is not None for r in self.rows[:20])]

    def as_dicts(self):
        return [dict(zip(self.cols, r)) for r in self.rows]


class Results:
    def __init__(self, out: Path):
        self.out = out
        self.figures = sorted((out / "figures").glob("*.png")) if (out / "figures").is_dir() else []
        self.tables: dict[str, Table] = {}
        if (out / "tables").is_dir():
            for p in sorted((out / "tables").glob("*.csv")):
                try:
                    self.tables[p.stem] = Table(p)
                except Exception as e:  # noqa: BLE001  (a half-written CSV must not kill the viewer)
                    print(f"could not read {p}: {e}")
        md = out / "WP4_results.md"
        self.report = md.read_text(encoding="utf-8", errors="replace") if md.exists() else ""
        stamps = [p.stat().st_mtime for p in self.figures + [t.path for t in self.tables.values()]]
        self.time = datetime.fromtimestamp(max(stamps)) if stamps else None

    @property
    def empty(self) -> bool:
        return not (self.figures or self.tables or self.report)

    def designs(self) -> list[str]:
        if "designs" in self.tables:
            return [d["design"] for d in self.tables["designs"].as_dicts()]
        return sorted({design_of(p.stem) for p in self.figures} - {None})

    def critical(self) -> list[tuple[str, str, str]]:
        """[(kind, case id, details)] from section 1 of WP4_results.md."""
        out = []
        for m in re.finditer(r"Critical (\w+) case: \*\*(LC-\d+)\*\* \((.*?)\)\s*$", self.report, re.M):
            out.append((m.group(1), m.group(2), m.group(3)))
        return out


# --------------------------------------------------------------------------- #
#  small widgets                                                              #
# --------------------------------------------------------------------------- #
class Card(tk.Frame):
    """White rounded-look panel with a thin border."""

    def __init__(self, master, app, pad=16, **kw):
        P = app.P
        super().__init__(master, bg=P["card"], highlightthickness=1, highlightbackground=P["border"],
                         highlightcolor=P["border"], **kw)
        self.body = tk.Frame(self, bg=P["card"])
        self.body.pack(fill="both", expand=True, padx=pad, pady=pad)


def label(master, app, text, font="base", fg="text", bg="card", **kw):
    return tk.Label(master, text=text, font=app.fonts[font], fg=app.P.get(fg, fg), bg=app.P.get(bg, bg),
                    anchor="w", justify="left", **kw)


def pill(master, app, text, fg, bg):
    return tk.Label(master, text=f"  {text}  ", font=app.fonts["small_bold"], fg=fg, bg=bg, pady=2)


class UtilBar(tk.Canvas):
    """Horizontal utilisation bar that fills its cell; the tick marks 1.0 (the limit)."""

    def __init__(self, master, app, value: float, height=8):
        super().__init__(master, width=60, height=height, bg=app.P["card"], highlightthickness=0)
        self.app, self.value, self.h = app, value, height
        self.bind("<Configure>", lambda e: self._draw(e.width))

    def _draw(self, width):
        P = self.app.P
        self.delete("all")
        full = width / 1.2  # 1.0 sits at 5/6 of the bar
        self.create_rectangle(0, 0, width, self.h, fill=P["track"], width=0)
        fg, _ = util_color(self.value, P)
        self.create_rectangle(0, 0, min(self.value, 1.2) * full, self.h, fill=fg, width=0)
        self.create_line(full, 0, full, self.h, fill=P["muted"], width=1)


class ScrollFrame(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.cv = tk.Canvas(self, highlightthickness=0, bd=0)
        self.sb = ttk.Scrollbar(self, orient="vertical", command=self.cv.yview)
        self.cv.configure(yscrollcommand=self.sb.set)
        self.sb.pack(side="right", fill="y")
        self.cv.pack(side="left", fill="both", expand=True)
        self.inner = tk.Frame(self.cv)
        self._win = self.cv.create_window(0, 0, window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", lambda e: self.cv.configure(scrollregion=self.cv.bbox("all")))
        self.cv.bind("<Configure>", lambda e: self.cv.itemconfigure(self._win, width=e.width))
        app.bind_all("<MouseWheel>", self._wheel, add="+")
        app.bind_all("<Button-4>", lambda e: self._wheel(e, -1), add="+")
        app.bind_all("<Button-5>", lambda e: self._wheel(e, +1), add="+")

    def _wheel(self, e, step=None):
        w = self.winfo_containing(e.x_root, e.y_root)
        if w is None or not str(w).startswith(str(self)):
            return
        if step is None:
            step = -1 if e.delta > 0 else 1
        self.cv.yview_scroll(step * 2, "units")

    def recolor(self):
        self.cv.configure(bg=self.app.P["bg"])
        self.inner.configure(bg=self.app.P["bg"])


# --------------------------------------------------------------------------- #
#  pages                                                                      #
# --------------------------------------------------------------------------- #
class PageHeader(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=(24, 18, 24, 8))
        self.app = app
        self.left = ttk.Frame(self)
        self.left.pack(side="left", fill="x", expand=True)
        self.title = ttk.Label(self.left, text="", font=app.fonts["h1"])
        self.title.pack(anchor="w")
        self.sub = ttk.Label(self.left, text="", font=app.fonts["base"], style="Muted.TLabel")
        self.sub.pack(anchor="w", pady=(2, 0))
        self.right = ttk.Frame(self)
        self.right.pack(side="right")

    def set(self, title, sub=""):
        self.title.configure(text=title)
        self.sub.configure(text=sub)


class OverviewPage(ttk.Frame):
    DETAIL = [  # (label, column, kind)
        ("Max tip deflection", "max_v_tip_m", "m"),
        ("Max tip twist", "max_theta_tip_deg", "deg"),
        ("Max normal stress (ultimate)", "max_sigma_ult_MPa", "MPa"),
        ("Max web shear stress (ultimate)", "max_tau_ult_MPa", "MPa"),
        ("Skin thickness, root / tip", ("t_skin_root_mm", "t_skin_tip_mm"), "mm"),
        ("Spar thickness, root / tip", ("t_spar_root_mm", "t_spar_tip_mm"), "mm"),
        ("Stringers per skin, root / tip", ("n_str_root", "n_str_tip"), ""),
        ("Stringer area at root", "A_str_root_mm2", "mm²"),
        ("Cells at root", "n_cells_root", ""),
        ("I_xx at root", "Ixx_root_m4", "m⁴"),
        ("J at root", "J_root_m4", "m⁴"),
    ]
    CASE_OF = {"max_v_tip_m": "case_v", "max_theta_tip_deg": "case_theta",
               "max_sigma_ult_MPa": "case_sigma", "max_tau_ult_MPa": "case_tau"}
    UTILS = [("Tip deflection", "util_v_tip"), ("Tip twist", "util_theta_tip"),
             ("Normal stress", "util_sigma"), ("Web shear", "util_tau")]

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.sf = ScrollFrame(self, app)
        self.sf.pack(fill="both", expand=True)

    def show(self, res: Results, design: str):
        app, P = self.app, self.app.P
        self.sf.recolor()
        root = self.sf.inner
        for w in root.winfo_children():
            w.destroy()
        page = tk.Frame(root, bg=P["bg"])
        page.pack(fill="both", expand=True, padx=24, pady=(18, 24))

        label(page, app, "Wing-box design overview", "h1", bg="bg").pack(anchor="w")
        if res.empty:
            label(page, app, f"No results found in {res.out}", "base", "muted", "bg").pack(anchor="w", pady=(4, 16))
            c = Card(page, app, pad=28)
            c.pack(fill="x")
            label(c.body, app, "Nothing computed yet", "h2").pack(anchor="w")
            label(c.body, app, "Press  ▶ Run WP4  in the top bar. The analysis takes about 10 seconds.",
                  "base", "muted").pack(anchor="w", pady=(4, 0))
            return
        when = res.time.strftime("%d %b %Y, %H:%M") if res.time else "?"
        label(page, app, f"Results written {when}   ·   {res.out}", "base", "muted", "bg").pack(anchor="w", pady=(2, 16))

        # critical cases
        crit = res.critical()
        if crit:
            row = tk.Frame(page, bg=P["bg"])
            row.pack(fill="x", pady=(0, 16))
            for i, (kind, cid, det) in enumerate(crit):
                c = Card(row, app)
                c.grid(row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
                row.columnconfigure(i, weight=1, uniform="crit")
                label(c.body, app, f"CRITICAL {kind.upper()} CASE", "caption", "muted").pack(anchor="w")
                line = tk.Frame(c.body, bg=P["card"])
                line.pack(anchor="w", fill="x", pady=(2, 2))
                label(line, app, cid, "big").pack(side="left")
                m = re.search(r"M_root = ([^)]+)", det)
                if m:
                    label(line, app, f"   M_root {m.group(1)}", "h3", "muted").pack(side="left", pady=(8, 0))
                label(c.body, app, re.sub(r",?\s*M_root = [^)]+", "", det), "base", "muted",
                      wraplength=560).pack(anchor="w")

        # design cards
        if "designs" in res.tables:
            rows = res.tables["designs"].as_dicts()
            all_rows = rows
            if design != "All":
                rows = [r for r in rows if r["design"] == design]
            lightest = min(all_rows, key=lambda r: to_number(r["box_mass_both_wings_kg"]) or 1e99)["design"]
            label(page, app, "Designs", "h2", bg="bg").pack(anchor="w", pady=(0, 8))
            grid = tk.Frame(page, bg=P["bg"])
            grid.pack(fill="x", pady=(0, 16))
            for i, r in enumerate(rows):
                self._design_card(grid, r, i, lightest if len(all_rows) > 1 else None).grid(
                    row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
                grid.columnconfigure(i, weight=1, uniform="design")
            self._detail_table(page, rows)

        # bottom row: V-n speeds and model checks
        bottom = tk.Frame(page, bg=P["bg"])
        bottom.pack(fill="x", pady=(16, 0))
        col = 0
        if "vn_speeds" in res.tables:
            self._vn_card(bottom, res.tables["vn_speeds"]).grid(row=0, column=col, sticky="nsew")
            bottom.columnconfigure(col, weight=1, uniform="bot")
            col += 1
        if "model_checks" in res.tables:
            self._checks_card(bottom, res.tables["model_checks"]).grid(row=0, column=col, sticky="nsew",
                                                                     padx=(8 if col else 0, 0))
            bottom.columnconfigure(col, weight=1, uniform="bot")

    def _design_card(self, master, r, i, lightest):
        app, P = self.app, self.app.P
        name = r["design"]
        outer = tk.Frame(master, bg=P["card"], highlightthickness=1, highlightbackground=P["border"])
        tk.Frame(outer, bg=design_color(name, i), height=4).pack(fill="x")
        b = tk.Frame(outer, bg=P["card"])
        b.pack(fill="both", expand=True, padx=16, pady=14)
        head = tk.Frame(b, bg=P["card"])
        head.pack(fill="x")
        label(head, app, f"Design {name}", "h2", fg=design_color(name, i)).pack(side="left")
        ok = r.get("compliant") == "True"
        pill(head, app, "✓ Compliant" if ok else "✗ Not compliant", P["ok"] if ok else P["bad"],
             P["ok_bg"] if ok else P["bad_bg"]).pack(side="right")
        lab = r.get("label", "")
        lab = lab.split(":", 1)[1].strip() if ":" in lab else lab
        label(b, app, lab.capitalize(), "base", "muted").pack(anchor="w", pady=(2, 10))
        mrow = tk.Frame(b, bg=P["card"])
        mrow.pack(fill="x")
        m = to_number(r["box_mass_both_wings_kg"]) or 0
        label(mrow, app, f"{m:,.0f}", "big").pack(side="left")
        label(mrow, app, " kg  wing box, both wings", "base", "muted").pack(side="left", pady=(10, 0))
        if lightest == name:
            pill(mrow, app, "lightest", P["accent"], P["stripe"]).pack(side="right", pady=(8, 0))
        tk.Frame(b, bg=P["border"], height=1).pack(fill="x", pady=12)
        label(b, app, "UTILISATION  (applied / allowed, worst case)", "caption", "muted").pack(anchor="w", pady=(0, 6))
        for txt, key in self.UTILS:
            if key not in r:
                continue
            u = to_number(r[key]) or 0.0
            line = tk.Frame(b, bg=P["card"])
            line.pack(fill="x", pady=3)
            line.columnconfigure(1, weight=1)
            label(line, app, txt, "base", width=13).grid(row=0, column=0, sticky="w")
            UtilBar(line, app, u).grid(row=0, column=1, sticky="ew", padx=(4, 10), pady=(2, 0))
            fg, _ = util_color(u, P)
            label(line, app, f"{u:.2f}", "base_bold", fg=fg, width=4).grid(row=0, column=2, sticky="e")
        return outer

    def _detail_table(self, master, rows):
        app = self.app
        c = Card(master, app, pad=0)
        c.pack(fill="x")
        head = tk.Frame(c.body, bg=app.P["card"])
        head.pack(fill="x", padx=16, pady=(14, 8))
        label(head, app, "Details per design", "h3").pack(side="left")
        label(head, app, "worst load case in brackets", "small", "muted").pack(side="right")
        cols = ["metric"] + [r["design"] for r in rows]
        tv = ttk.Treeview(c.body, columns=cols, show="headings", height=len(self.DETAIL), style="Card.Treeview")
        tv.heading("metric", text="")
        tv.column("metric", width=260, anchor="w", stretch=False)
        for r in rows:
            tv.heading(r["design"], text=f"Design {r['design']}")
            tv.column(r["design"], width=180, anchor="w")
        for i, (lab, key, unit) in enumerate(self.DETAIL):
            if isinstance(key, str) and key not in rows[0]:
                continue
            vals = []
            for r in rows:
                if isinstance(key, tuple):
                    v = f"{fmt(r[key[0]])} / {fmt(r[key[1]])}"
                else:
                    v = fmt(r[key])
                    if key in self.CASE_OF and self.CASE_OF[key] in r:
                        v += f" {unit}   ({r[self.CASE_OF[key]]})"
                        vals.append(v)
                        continue
                vals.append(f"{v} {unit}".strip())
            tv.insert("", "end", values=[lab] + vals, tags=("odd",) if i % 2 else ())
        tv.tag_configure("odd", background=app.P["stripe"])
        tv.pack(fill="x", padx=1, pady=(0, 1))

    def _vn_card(self, master, t: Table):
        app = self.app
        c = Card(master, app, pad=0)
        label(c.body, app, "V-n speeds  [m/s EAS]", "h3").pack(anchor="w", padx=16, pady=(14, 8))
        cols = [x for x in ("diagram", "VS1", "VA", "VC", "VD", "VF") if x in t.cols]
        tv = ttk.Treeview(c.body, columns=cols, show="headings", height=len(t.rows), style="Card.Treeview")
        for x in cols:
            tv.heading(x, text=x)
            tv.column(x, width=110 if x == "diagram" else 64, anchor="w" if x == "diagram" else "e")
        for i, r in enumerate(t.as_dicts()):
            tv.insert("", "end", values=[fmt(r[x]) for x in cols], tags=("odd",) if i % 2 else ())
        tv.tag_configure("odd", background=app.P["stripe"])
        tv.pack(fill="both", expand=True, padx=1, pady=(0, 1))
        return c

    def _checks_card(self, master, t: Table):
        app, P = self.app, self.app.P
        rows = t.as_dicts()
        n_ok = sum(r.get("ok") == "True" for r in rows)
        c = Card(master, app)
        head = tk.Frame(c.body, bg=P["card"])
        head.pack(fill="x", pady=(0, 8))
        label(head, app, "Model verification", "h3").pack(side="left")
        good = n_ok == len(rows)
        pill(head, app, f"{n_ok} / {len(rows)} passed", P["ok"] if good else P["bad"],
             P["ok_bg"] if good else P["bad_bg"]).pack(side="right")
        for r in rows:
            ok = r.get("ok") == "True"
            line = tk.Frame(c.body, bg=P["card"])
            line.pack(fill="x", pady=1)
            label(line, app, "✓" if ok else "✗", "base_bold", fg=P["ok"] if ok else P["bad"], width=2).pack(side="left")
            label(line, app, r["check"], "small", wraplength=520).pack(side="left", fill="x")
        return c


class FigurePage(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self._cache: dict[Path, object] = {}
        self.path: Path | None = None
        self.header = PageHeader(self, app)
        self.header.pack(fill="x")
        r = self.header.right
        ttk.Button(r, text="‹", width=3, command=lambda: app.step(-1)).pack(side="left")
        ttk.Button(r, text="›", width=3, command=lambda: app.step(+1)).pack(side="left", padx=(4, 0))
        self.counter = ttk.Label(r, text="", style="Muted.TLabel", width=8, anchor="center")
        self.counter.pack(side="left", padx=6)

        tools = ttk.Frame(self, padding=(24, 0, 24, 8))
        tools.pack(fill="x")
        self.mode = tk.StringVar(value="")
        ttk.Button(tools, text="⤢  Fit", command=self._home).pack(side="left")
        self.zoom_btn = ttk.Checkbutton(tools, text="🔍  Zoom", style="Toggle.TButton", command=self._zoom)
        self.zoom_btn.pack(side="left", padx=(6, 0))
        self.pan_btn = ttk.Checkbutton(tools, text="✥  Pan", style="Toggle.TButton", command=self._pan)
        self.pan_btn.pack(side="left", padx=(6, 0))
        ttk.Button(tools, text="⭳  Save as…", command=self._save).pack(side="left", padx=(6, 0))
        ttk.Button(tools, text="Open file", command=lambda: self.path and open_path(self.path)).pack(side="right")
        self.hint = ttk.Label(tools, text="", style="Muted.TLabel")
        self.hint.pack(side="right", padx=12)

        self.card = Card(self, app, pad=8)
        self.card.pack(fill="both", expand=True, padx=24, pady=(0, 20))
        self.fig = Figure(figsize=(9, 6), dpi=100)
        self.ax = self.fig.add_axes([0, 0, 1, 1])
        self.canvas = FigureCanvasTkAgg(self.fig, master=self.card.body)
        self.canvas.get_tk_widget().configure(highlightthickness=0, bd=0)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        self.toolbar = NavigationToolbar2Tk(self.canvas, self, pack_toolbar=False)  # hidden; drives zoom/pan

    def recolor(self):
        P = self.app.P
        self.card.configure(bg=P["card"], highlightbackground=P["border"])
        self.card.body.configure(bg=P["card"])
        self.fig.set_facecolor(P["card"])
        self.canvas.get_tk_widget().configure(bg=P["card"])

    def show(self, path: Path, index: int, total: int):
        self.recolor()
        self.path = path
        if path not in self._cache:
            self._cache[path] = mpimg.imread(str(path))
        self.ax.clear()
        self.ax.imshow(self._cache[path], interpolation="antialiased")
        self.ax.set_axis_off()
        title, sub = fig_info(path.stem)
        self.header.set(title, sub)
        self.counter.configure(text=f"{index + 1} / {total}")
        self.hint.configure(text=f"{path.name}   ·   ← → to browse")
        self._set_mode("")
        self.canvas.draw_idle()
        self.toolbar.update()

    def clear_cache(self):
        self._cache.clear()

    def _set_mode(self, mode):
        cur = str(self.toolbar.mode)
        if cur and "zoom" in cur.lower() and mode != "zoom" or cur and "pan" in cur.lower() and mode != "pan":
            (self.toolbar.zoom if "zoom" in cur.lower() else self.toolbar.pan)()
        self.zoom_btn.state(["selected"] if mode == "zoom" else ["!selected"])
        self.pan_btn.state(["selected"] if mode == "pan" else ["!selected"])

    def _zoom(self):
        on = "selected" in self.zoom_btn.state()
        if "pan" in str(self.toolbar.mode).lower():
            self.toolbar.pan()
        self.pan_btn.state(["!selected"])
        if on != ("zoom" in str(self.toolbar.mode).lower()):
            self.toolbar.zoom()

    def _pan(self):
        on = "selected" in self.pan_btn.state()
        if "zoom" in str(self.toolbar.mode).lower():
            self.toolbar.zoom()
        self.zoom_btn.state(["!selected"])
        if on != ("pan" in str(self.toolbar.mode).lower()):
            self.toolbar.pan()

    def _home(self):
        self.toolbar.home()

    def _save(self):
        if not self.path:
            return
        p = filedialog.asksaveasfilename(initialfile=self.path.name, defaultextension=".png",
                                         filetypes=[("PNG image", "*.png")])
        if p:
            import shutil
            shutil.copyfile(self.path, p)
            self.app.set_status(f"saved {p}")


class TablePage(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.table: Table | None = None
        self.rows: list[list[str]] = []
        self._sort = (None, False)
        self.header = PageHeader(self, app)
        self.header.pack(fill="x")
        r = self.header.right
        self.find = tk.StringVar()
        ent = ttk.Entry(r, textvariable=self.find, width=22)
        ent.pack(side="left")
        self.find.trace_add("write", lambda *_: self._fill())
        ttk.Button(r, text="Open CSV", command=lambda: self.table and open_path(self.table.path)).pack(
            side="left", padx=(8, 0))
        ttk.Label(r, text="Search", style="Muted.TLabel").pack(side="left", before=ent, padx=(0, 8))

        self.info = ttk.Label(self, text="", style="Muted.TLabel", padding=(24, 0, 24, 6))
        self.info.pack(fill="x")
        pane = ttk.PanedWindow(self, orient="vertical")
        pane.pack(fill="both", expand=True, padx=24, pady=(0, 20))

        top = ttk.Frame(pane)
        self.tree = ttk.Treeview(top, show="headings", selectmode="extended")
        ys = ttk.Scrollbar(top, orient="vertical", command=self.tree.yview)
        xs = ttk.Scrollbar(top, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        top.rowconfigure(0, weight=1)
        top.columnconfigure(0, weight=1)
        pane.add(top, weight=3)

        bot = ttk.Frame(pane, padding=(0, 12, 0, 0))
        ctl = ttk.Frame(bot)
        ctl.pack(side="left", fill="y", padx=(0, 12))
        ttk.Label(ctl, text="PLOT", style="Caption.TLabel").pack(anchor="w")
        ttk.Label(ctl, text="x axis").pack(anchor="w", pady=(6, 2))
        self.xvar = tk.StringVar()
        self.xbox = ttk.Combobox(ctl, textvariable=self.xvar, state="readonly", width=24)
        self.xbox.pack(anchor="w", fill="x")
        self.xbox.bind("<<ComboboxSelected>>", lambda e: self._plot())
        ttk.Label(ctl, text="y axis  (Ctrl-click for more)").pack(anchor="w", pady=(10, 2))
        lbf = ttk.Frame(ctl)
        lbf.pack(fill="both", expand=True)
        self.ylist = tk.Listbox(lbf, selectmode="extended", exportselection=False, width=26, height=8,
                                activestyle="none", relief="flat", highlightthickness=1, font=app.fonts["small"])
        lsb = ttk.Scrollbar(lbf, orient="vertical", command=self.ylist.yview)
        self.ylist.configure(yscrollcommand=lsb.set)
        self.ylist.pack(side="left", fill="both", expand=True)
        lsb.pack(side="left", fill="y")
        self.ylist.bind("<<ListboxSelect>>", lambda e: self._plot())
        self.pcard = Card(bot, app, pad=4)
        self.pcard.pack(side="left", fill="both", expand=True)
        self.fig = Figure(figsize=(7, 3), dpi=100)
        self.ax = self.fig.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.fig, master=self.pcard.body)
        self.canvas.get_tk_widget().configure(highlightthickness=0, bd=0)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        self.toolbar = NavigationToolbar2Tk(self.canvas, bot, pack_toolbar=False)
        pane.add(bot, weight=2)

    def recolor(self):
        P = self.app.P
        self.pcard.configure(bg=P["card"], highlightbackground=P["border"])
        self.pcard.body.configure(bg=P["card"])
        self.ylist.configure(bg=P["card"], fg=P["text"], selectbackground=P["accent"], selectforeground="white",
                             highlightbackground=P["border"], highlightcolor=P["accent"])
        self.tree.tag_configure("odd", background=P["stripe"])
        self.tree.tag_configure("bad", background=P["bad_bg"], foreground=P["bad"])
        self.canvas.get_tk_widget().configure(bg=P["card"])

    def show(self, t: Table, design: str):
        self.recolor()
        self.table = t
        self._sort = (None, False)
        title, sub = table_info(t.stem)
        self.header.set(title, sub)
        rows = t.rows
        if design != "All" and "design" in t.cols:
            j = t.cols.index("design")
            rows = [r for r in rows if r[j] == design]
        self.rows = rows
        self.tree.configure(columns=t.cols)
        text_cols = ("design", "label", "description", "check", "id", "case", "diagram", "weight")
        for c in t.cols:
            w = max(80, min(280, 8 * max(len(c), 7)))
            if c in ("description", "check", "label"):
                w = 260
            self.tree.heading(c, text=c, command=lambda c=c: self._sort_by(c),
                              anchor="w" if c in text_cols else "e")
            self.tree.column(c, width=w, minwidth=50, stretch=False, anchor="w" if c in text_cols else "e")
        self._fill()
        num = t.numeric_cols()
        default_x = next((c for c in ("y_m", "n", "V_EAS") if c in num), num[0] if num else "")
        self.xbox.configure(values=num)
        self.xvar.set(default_x)
        self.ylist.delete(0, "end")
        for c in num:
            self.ylist.insert("end", c)
        for c in self._default_y(t.stem, num):
            self.ylist.selection_set(num.index(c))
        self._plot()

    @staticmethod
    def _default_y(stem, num):
        if stem.startswith("spanwise_"):
            return [c for c in num if c.endswith("_M_Nm")][:2]
        return {"load_cases": ["M_root_kNm"], "design_x_loadcase": ["util_sigma"]}.get(stem, []) if stem in (
            "load_cases", "design_x_loadcase") and any(c in num for c in ("M_root_kNm", "util_sigma")) else []

    def _fill(self):
        t = self.table
        if t is None:
            return
        self.tree.delete(*self.tree.get_children())
        q = self.find.get().strip().lower()
        rows = [r for r in self.rows if not q or any(q in v.lower() for v in r)]
        okj = next((t.cols.index(c) for c in ("ok", "compliant") if c in t.cols), None)
        for i, r in enumerate(rows):
            tags = ("odd",) if i % 2 else ()
            if okj is not None and r[okj] == "False":
                tags = ("bad",)
            self.tree.insert("", "end", values=[fmt(v) for v in r], tags=tags)
        self.info.configure(text=f"{t.path.name}   ·   {len(rows)} of {len(t.rows)} rows   ·   "
                                 f"{len(t.cols)} columns   ·   click a header to sort")

    def _sort_by(self, c):
        j = self.table.cols.index(c)
        rev = self._sort == (c, False)
        self._sort = (c, rev)

        def key(r):
            v = to_number(r[j])
            return (0, v, "") if v is not None else (1, 0.0, r[j])
        self.rows = sorted(self.rows, key=key, reverse=rev)
        for col in self.table.cols:
            self.tree.heading(col, text=col + ((" ▼" if rev else " ▲") if col == c else ""))
        self._fill()

    def _plot(self):
        t, ax, P = self.table, self.ax, self.app.P
        ax.clear()
        self.fig.set_facecolor(P["plot_bg"])
        ax.set_facecolor(P["plot_bg"])
        xs = self.xvar.get()
        ys = [self.ylist.get(i) for i in self.ylist.curselection()]
        if t is None or not xs or not ys:
            ax.text(0.5, 0.5, "Pick one or more columns on the left to plot them", ha="center", va="center",
                    transform=ax.transAxes, color=P["muted"], fontsize=10)
            ax.set_axis_off()
            self.canvas.draw_idle()
            return
        ax.set_axis_on()
        groups = {"": self.rows}
        if "design" in t.cols:
            j = t.cols.index("design")
            groups = {}
            for r in self.rows:
                groups.setdefault(r[j], []).append(r)
        scatter = t.stem in ("load_cases", "design_x_loadcase", "vn_speeds", "designs", "model_checks")
        xj = t.cols.index(xs)
        for gi, (g, rows) in enumerate(groups.items()):
            rows = sorted(rows, key=lambda r: to_number(r[xj]) or 0.0)
            x = t.col(xs, rows)
            for yc in ys:
                y = t.col(yc, rows)
                lab = f"{yc}  ({g})" if g else yc
                kw = dict(color=design_color(g, gi)) if g and len(ys) == 1 else {}
                if scatter:
                    ax.plot(x, y, "o", ms=5, alpha=0.85, label=lab, **kw)
                else:
                    ax.plot(x, y, "-", lw=2, label=lab, **kw)
        style_axes(ax, P)
        ax.set_xlabel(xs, color=P["muted"])
        ax.axhline(0, color=P["muted"], lw=0.6)
        leg = ax.legend(fontsize=8, frameon=False)
        for txt in leg.get_texts():
            txt.set_color(P["text"])
        self.fig.tight_layout()
        self.canvas.draw_idle()


class TextPage(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.header = PageHeader(self, app)
        self.header.pack(fill="x")
        self.open_btn = ttk.Button(self.header.right, text="Open file")
        self.open_btn.pack(side="left")
        self.card = Card(self, app, pad=0)
        self.card.pack(fill="both", expand=True, padx=24, pady=(4, 20))
        body = self.card.body
        self.text = tk.Text(body, wrap="none", font=app.fonts["mono"], padx=18, pady=14, relief="flat",
                            borderwidth=0, highlightthickness=0)
        ys = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        xs = ttk.Scrollbar(body, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        xs.grid(row=1, column=0, sticky="ew")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)

    def recolor(self):
        P, f = self.app.P, self.app.fonts
        self.card.configure(bg=P["card"], highlightbackground=P["border"])
        self.card.body.configure(bg=P["card"])
        self.text.configure(bg=P["card"], fg=P["text"], insertbackground=P["text"],
                            selectbackground=P["accent"], selectforeground="white")
        self.text.tag_configure("h1", font=f["h1"], spacing3=8, foreground=P["text"])
        self.text.tag_configure("h2", font=f["h2"], spacing1=14, spacing3=6, foreground=P["accent"])
        self.text.tag_configure("bullet", font=f["base"], lmargin1=8, lmargin2=24, spacing1=2)
        self.text.tag_configure("para", font=f["base"], spacing1=2, foreground=P["muted"])
        self.text.tag_configure("table_head", font=f["mono_bold"], foreground=P["text"])
        self.text.tag_configure("table_odd", background=P["stripe"])
        self.text.tag_configure("bad", foreground=P["bad"])
        self.text.tag_configure("ok", foreground=P["ok"])

    def show(self, title: str, sub: str, content: str, path: Path | None = None, markdown=True):
        self.recolor()
        self.header.set(title, sub)
        self.open_btn.configure(command=lambda: path and open_path(path),
                                state="normal" if path and path.exists() else "disabled")
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        if markdown:
            self._markdown(content)
        else:
            for ln in content.splitlines(True):
                self.append(ln, keep_state=True)
        self.text.configure(state="disabled")

    def _markdown(self, content):
        """Light Markdown rendering: headings, bullets, and pipe tables aligned in columns."""
        lines = content.splitlines()
        i = 0
        while i < len(lines):
            ln = lines[i]
            if ln.startswith("|"):
                block = []
                while i < len(lines) and lines[i].startswith("|"):
                    block.append(lines[i])
                    i += 1
                self._table(block)
                continue
            clean = ln.replace("**", "").replace("`", "")
            if ln.startswith("# "):
                self.text.insert("end", clean[2:] + "\n", "h1")
            elif ln.startswith("#"):
                self.text.insert("end", clean.lstrip("#").strip() + "\n", "h2")
            elif ln.lstrip().startswith("* ") or ln.lstrip().startswith("- "):
                tag = ("bullet", "bad") if re.search(r"\bNO\b|not meet|FAIL", ln) else ("bullet",)
                self.text.insert("end", "•  " + clean.lstrip()[2:] + "\n", tag)
            else:
                self.text.insert("end", clean + "\n", "para")
            i += 1

    def _table(self, block):
        rows = [[c.strip().replace("**", "").replace("`", "") for c in ln.strip().strip("|").split("|")]
                for ln in block if not re.match(r"^\|\s*:?-{2,}", ln)]
        if not rows:
            return
        n = max(len(r) for r in rows)
        widths = [max(len(r[j]) if j < len(r) else 0 for r in rows) for j in range(n)]
        self.text.insert("end", "\n")
        for k, r in enumerate(rows):
            cells = [(r[j] if j < len(r) else "").ljust(widths[j]) for j in range(n)]
            line = "  " + "   ".join(cells) + "  \n"
            tags = ["table_head"] if k == 0 else (["table_odd"] if k % 2 == 0 else [])
            if k and re.search(r"\bNO\b|FAIL", line):
                tags.append("bad")
            self.text.insert("end", line, tuple(tags))
        self.text.insert("end", "\n")

    def append(self, line: str, keep_state=False):
        if not keep_state:
            self.text.configure(state="normal")
        tag = ("bad",) if re.search(r"FAIL|Traceback|Error|exit code [1-9]", line) else \
              ("ok",) if re.search(r"compliant = True|all passed|exit code 0", line) else ()
        self.text.insert("end", line, tag)
        self.text.see("end")
        if not keep_state:
            self.text.configure(state="disabled")


def style_axes(ax, P):
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    for s in ("left", "bottom"):
        ax.spines[s].set_color(P["border"])
    ax.tick_params(colors=P["muted"], labelsize=8)
    ax.grid(True, color=P["grid"], lw=0.7)
    ax.set_axisbelow(True)


def open_path(p: Path):
    try:
        if os.name == "nt":
            os.startfile(str(p))  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
    except Exception as e:  # noqa: BLE001
        messagebox.showerror("Open", f"Could not open {p}:\n{e}")


# --------------------------------------------------------------------------- #
#  main window                                                                #
# --------------------------------------------------------------------------- #
class App(tk.Tk):
    def __init__(self, out: Path, designs_file: Path, theme: str = "light"):
        super().__init__()
        self.title("WP4 Wing-Box Results  ·  Group A11")
        self.geometry("1440x900")
        self.minsize(1000, 640)
        self.out, self.theme = out, theme
        self.P = PALETTES[theme]
        self._make_fonts()
        self._apply_theme()
        self.res = Results(out)
        self.proc: subprocess.Popen | None = None
        self.q: queue.Queue = queue.Queue()
        self.log_text = ""
        self.nodes: dict[str, tuple] = {}
        self.fig_order: list[str] = []

        # --- top bar ---------------------------------------------------- #
        bar = ttk.Frame(self, padding=(20, 12), style="Header.TFrame")
        bar.pack(fill="x")
        brand = ttk.Frame(bar, style="Header.TFrame")
        brand.pack(side="left")
        ttk.Label(brand, text="WP4 Wing-Box Results", font=self.fonts["title"], style="Header.TLabel").pack(anchor="w")
        ttk.Label(brand, text="AE2111-I  ·  Group A11", style="HeaderMuted.TLabel").pack(anchor="w")

        right = ttk.Frame(bar, style="Header.TFrame")
        right.pack(side="right")
        self.theme_btn = ttk.Button(right, text="☾" if theme == "light" else "☀", width=3, command=self.toggle_theme)
        self.theme_btn.pack(side="right", padx=(8, 0))
        self.design_var = tk.StringVar(value="All")
        self.design_box = ttk.Combobox(right, textvariable=self.design_var, state="readonly", width=7)
        self.design_box.pack(side="right")
        self.design_box.bind("<<ComboboxSelected>>", lambda e: self._rebuild_nav(keep=True))
        ttk.Label(right, text="Design", style="HeaderMuted.TLabel").pack(side="right", padx=(18, 6))
        ttk.Button(right, text="Output folder", command=lambda: open_path(self.out)).pack(side="right", padx=(8, 0))
        ttk.Button(right, text="⟳  Reload", command=self.reload).pack(side="right", padx=(8, 0))
        self.run_btn = ttk.Button(right, text="▶  Run WP4", style="Accent.TButton", command=self.run_wp4)
        self.run_btn.pack(side="right", padx=(8, 0))
        ttk.Button(right, text="…", width=3, command=self._browse).pack(side="right")
        self.designs_var = tk.StringVar(value=str(designs_file))
        self.designs_lbl = ttk.Label(right, text="", style="HeaderMuted.TLabel")
        self.designs_lbl.pack(side="right", padx=(0, 6))
        self._show_designs_file()
        ttk.Separator(self, orient="horizontal").pack(fill="x")

        # --- status bar ----------------------------------------------------- #
        sbar = ttk.Frame(self, padding=(20, 5), style="Header.TFrame")
        sbar.pack(fill="x", side="bottom")
        self.status = ttk.Label(sbar, text="", style="HeaderMuted.TLabel")
        self.status.pack(side="left")
        self.prog = ttk.Progressbar(sbar, mode="indeterminate", length=160)
        ttk.Separator(self, orient="horizontal").pack(fill="x", side="bottom")

        # --- body ------------------------------------------------------------ #
        body = ttk.Frame(self)
        body.pack(fill="both", expand=True)
        nav = ttk.Frame(body, padding=(10, 12, 0, 12), style="Header.TFrame", width=270)
        nav.pack(side="left", fill="y")
        nav.pack_propagate(False)
        self.tree = ttk.Treeview(nav, show="tree", selectmode="browse", style="Nav.Treeview")
        nsb = ttk.Scrollbar(nav, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=nsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        nsb.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        ttk.Separator(body, orient="vertical").pack(side="left", fill="y")
        self.holder = ttk.Frame(body)
        self.holder.pack(side="left", fill="both", expand=True)
        self.pages = {"overview": OverviewPage(self.holder, self), "figure": FigurePage(self.holder, self),
                      "table": TablePage(self.holder, self), "text": TextPage(self.holder, self)}
        self.current = None
        self.bind("<Left>", lambda e: self._key_step(e, -1))
        self.bind("<Right>", lambda e: self._key_step(e, +1))
        self._rebuild_nav()
        self.after(100, self._poll)

    # ----- look ---------------------------------------------------------------- #
    def _make_fonts(self):
        fams = set(tkfont.families(self))
        sans = next((f for f in ("Segoe UI Variable Text", "Segoe UI", "Inter", "Helvetica Neue", "DejaVu Sans")
                     if f in fams), "TkDefaultFont")
        disp = next((f for f in ("Segoe UI Variable Display", "Segoe UI Semibold", "Inter Display", sans)
                     if f in fams), sans)
        mono = next((f for f in ("Cascadia Mono", "Consolas", "JetBrains Mono", "DejaVu Sans Mono") if f in fams),
                    "TkFixedFont")
        self.fonts = {
            "base": (sans, 10), "base_bold": (sans, 10, "bold"), "small": (sans, 9),
            "small_bold": (sans, 9, "bold"), "caption": (sans, 8, "bold"), "h3": (disp, 11, "bold"),
            "h2": (disp, 13, "bold"), "h1": (disp, 19, "bold"), "big": (disp, 24, "bold"),
            "title": (disp, 14, "bold"), "mono": (mono, 10), "mono_bold": (mono, 10, "bold"),
            "nav": (sans, 10), "nav_head": (sans, 9, "bold"),
        }
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            try:
                tkfont.nametofont(name).configure(family=sans, size=10)
            except tk.TclError:
                pass

    def _apply_theme(self):
        P = self.P
        if sv_ttk is not None:
            sv_ttk.set_theme(self.theme, self)
        else:
            st = ttk.Style(self)
            st.theme_use("clam")
            st.configure(".", background=P["bg"], foreground=P["text"], fieldbackground=P["card"],
                         bordercolor=P["border"], lightcolor=P["card"], darkcolor=P["border"])
            st.configure("TButton", padding=(12, 6), background=P["card"])
            st.map("TButton", background=[("active", P["stripe"])])
            st.configure("Accent.TButton", background=P["accent"], foreground="white")
            st.map("Accent.TButton", background=[("active", P["accent"]), ("disabled", P["border"])])
            st.configure("Toggle.TButton", padding=(12, 6), background=P["card"])
            st.map("Toggle.TButton", background=[("selected", P["accent"])], foreground=[("selected", "white")])
            st.configure("Treeview", background=P["card"], fieldbackground=P["card"], foreground=P["text"])
            st.configure("Treeview.Heading", background=P["bg"], foreground=P["muted"], relief="flat")
            st.map("Treeview", background=[("selected", P["accent"])], foreground=[("selected", "white")])
        st = ttk.Style(self)
        f = self.fonts
        st.configure("TFrame", background=P["bg"])
        st.configure("TLabel", background=P["bg"], foreground=P["text"], font=f["base"])
        st.configure("Muted.TLabel", background=P["bg"], foreground=P["muted"], font=f["base"])
        st.configure("Caption.TLabel", background=P["bg"], foreground=P["muted"], font=f["caption"])
        st.configure("Header.TFrame", background=P["header"])
        st.configure("Header.TLabel", background=P["header"], foreground=P["text"])
        st.configure("HeaderMuted.TLabel", background=P["header"], foreground=P["muted"], font=f["small"])
        st.configure("Treeview", rowheight=28, font=f["base"])
        st.configure("Treeview.Heading", font=f["small_bold"])
        st.configure("Card.Treeview", rowheight=28, font=f["base"], background=P["card"],
                     fieldbackground=P["card"], borderwidth=0)
        st.configure("Nav.Treeview", rowheight=30, font=f["nav"], background=P["header"],
                     fieldbackground=P["header"], borderwidth=0, indent=14)
        st.layout("Nav.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        st.layout("Card.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        self.configure(bg=P["bg"])
        self.option_add("*TCombobox*Listbox.font", f["base"])

    def toggle_theme(self):
        self.theme = "dark" if self.theme == "light" else "light"
        self.P = PALETTES[self.theme]
        self._apply_theme()
        self.theme_btn.configure(text="☾" if self.theme == "light" else "☀")
        self._style_nav()
        self._show_node(self.tree.focus())

    def _style_nav(self):
        P = self.P
        self.tree.tag_configure("section", font=self.fonts["nav_head"], foreground=P["muted"])
        self.tree.tag_configure("group", font=self.fonts["small_bold"], foreground=P["muted"])
        self.tree.tag_configure("item", font=self.fonts["nav"], foreground=P["text"])
        self.tree.tag_configure("top", font=self.fonts["base_bold"], foreground=P["text"])

    def _show_designs_file(self):
        p = Path(self.designs_var.get())
        try:
            shown = p.relative_to(WP4_DIR)
        except ValueError:
            shown = p
        self.designs_lbl.configure(text=f"designs: {shown}")

    # ----- navigation --------------------------------------------------------- #
    def _rebuild_nav(self, keep=False):
        sel = self.nodes.get(self.tree.focus()) if keep else None
        designs = self.res.designs()
        self.design_box.configure(values=["All"] + designs)
        if self.design_var.get() not in ["All"] + designs:
            self.design_var.set("All")
        d = self.design_var.get()
        self.tree.delete(*self.tree.get_children())
        self.nodes, self.fig_order = {}, []
        self._style_nav()

        def add(parent, text, kind=None, payload=None, tag="item", open_=True):
            iid = self.tree.insert(parent, "end", text=text, open=open_, tags=(tag,))
            if kind:
                self.nodes[iid] = (kind, payload)
            return iid

        first = add("", "⌂   Overview", "overview", tag="top")
        figs = [p for p in self.res.figures if d == "All" or design_of(p.stem) in (None, d)]
        if figs:
            froot = add("", f"FIGURES  ·  {len(figs)}", tag="section")
            used = set()
            for title, pat in FIG_GROUPS + [("Other", r".")]:
                members = [p for p in figs if p not in used and re.search(pat, p.stem)]
                members.sort(key=lambda p: (p.stem != "vn_overview", p.stem))
                if not members:
                    continue
                g = add(froot, title, tag="group")
                for p in members:
                    used.add(p)
                    self.fig_order.append(add(g, fig_info(p.stem)[0], "figure", p))
        tabs = {k: t for k, t in self.res.tables.items() if d == "All" or design_of(k) in (None, d)}
        if tabs:
            troot = add("", f"TABLES  ·  {len(tabs)}", tag="section")
            for k in sorted(tabs, key=lambda k: (TABLE_ORDER.index(k) if k in TABLE_ORDER else 99, k)):
                add(troot, table_info(k)[0], "table", tabs[k])
        oroot = add("", "OTHER", tag="section")
        if self.res.report:
            add(oroot, "Full report", "report")
        add(oroot, "Run log", "log")

        target = first
        if sel:
            target = next((iid for iid, n in self.nodes.items() if n == sel), first)
        self.tree.selection_set(target)
        self.tree.focus(target)
        self.tree.see(target)
        self._show_node(target)
        when = self.res.time.strftime("%d %b %Y, %H:%M") if self.res.time else "no results yet"
        self.set_status(f"{len(self.res.figures)} figures  ·  {len(self.res.tables)} tables  ·  {when}")

    def _on_select(self, _e=None):
        sel = self.tree.selection()
        if not sel:
            return
        if sel[0] not in self.nodes:  # a section / group heading: jump to its first item
            kids = self.tree.get_children(sel[0])
            while kids and kids[0] not in self.nodes:
                kids = self.tree.get_children(kids[0])
            if kids:
                self.tree.selection_set(kids[0])
                self.tree.focus(kids[0])
            return
        self._show_node(sel[0])

    def _show_node(self, iid):
        node = self.nodes.get(iid)
        if not node:
            return
        kind, payload = node
        d = self.design_var.get()
        page = {"overview": "overview", "figure": "figure", "table": "table"}.get(kind, "text")
        if self.current is not self.pages[page]:
            if self.current is not None:
                self.current.pack_forget()
            self.current = self.pages[page]
            self.current.pack(fill="both", expand=True)
        if kind == "overview":
            self.pages["overview"].show(self.res, d)
        elif kind == "figure":
            self.pages["figure"].show(payload, self.fig_order.index(iid), len(self.fig_order))
        elif kind == "table":
            self.pages["table"].show(payload, d)
        elif kind == "report":
            self.pages["text"].show("Full report", "WP4_results.md, as written by run_wp4.py",
                                    self.res.report, self.out / "WP4_results.md")
        elif kind == "log":
            self.pages["text"].show("Run log", "Output of the last run started from this window",
                                    self.log_text or "Nothing run from this window yet.\n", markdown=False)

    def step(self, k):
        if not self.fig_order:
            return
        cur = self.tree.selection()[0] if self.tree.selection() else None
        i = self.fig_order.index(cur) if cur in self.fig_order else -1
        nxt = self.fig_order[(i + k) % len(self.fig_order)]
        self.tree.selection_set(nxt)
        self.tree.focus(nxt)
        self.tree.see(nxt)

    def _key_step(self, e, k):
        if isinstance(e.widget, (tk.Entry, ttk.Entry, tk.Text, tk.Listbox, ttk.Combobox)):
            return None
        if self.current is self.pages["figure"]:
            self.step(k)
            return "break"
        return None

    # ----- running -------------------------------------------------------------- #
    def _browse(self):
        p = filedialog.askopenfilename(initialdir=WP4_DIR / "config", title="Choose the designs file",
                                       filetypes=[("TOML", "*.toml"), ("All files", "*.*")])
        if p:
            self.designs_var.set(p)
            self._show_designs_file()

    def reload(self):
        self.pages["figure"].clear_cache()
        self.res = Results(self.out)
        self._rebuild_nav(keep=True)

    def run_wp4(self):
        if self.proc is not None:
            return
        script = WP4_DIR / "run_wp4.py"
        if not script.exists():
            messagebox.showerror("Run WP4", f"run_wp4.py not found next to this file:\n{script}")
            return
        cmd = [sys.executable, "-u", str(script), "--designs", self.designs_var.get(), "--out", str(self.out)]
        self.log_text = f"$ {' '.join(cmd)}\n\n"
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        try:
            self.proc = subprocess.Popen(cmd, cwd=WP4_DIR, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, bufsize=1, **kw)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror("Run WP4", str(e))
            return
        self.run_btn.state(["disabled"])
        self.run_btn.configure(text="Running…")
        self.prog.pack(side="right")
        self.prog.start(12)
        self.set_status("Running run_wp4.py …")
        log_iid = next(i for i, n in self.nodes.items() if n[0] == "log")
        self.tree.selection_set(log_iid)
        self.tree.focus(log_iid)
        threading.Thread(target=self._reader, args=(self.proc,), daemon=True).start()

    def _reader(self, proc):
        for line in proc.stdout:
            self.q.put(("line", line))
        self.q.put(("done", proc.wait()))

    def _poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "line":
                    self.log_text += val
                    if self.nodes.get(self.tree.focus(), ("",))[0] == "log":
                        self.pages["text"].append(val)
                    self.set_status(val.strip()[:160])
                else:
                    self.proc = None
                    self.prog.stop()
                    self.prog.pack_forget()
                    self.run_btn.state(["!disabled"])
                    self.run_btn.configure(text="▶  Run WP4")
                    self.log_text += f"\n[finished with exit code {val}]\n"
                    if val == 0:
                        self.reload()
                        self.set_status("Run finished  ·  results reloaded")
                    else:
                        log_iid = next(i for i, n in self.nodes.items() if n[0] == "log")
                        self.tree.selection_set(log_iid)
                        self._show_node(log_iid)
                        self.set_status(f"run_wp4.py failed (exit code {val})  ·  see the run log")
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def set_status(self, s):
        self.status.configure(text=s)


# --------------------------------------------------------------------------- #
def main(argv=None):
    ap = argparse.ArgumentParser(description="WP4 results viewer (reads the files run_wp4.py writes).")
    ap.add_argument("--out", default=WP4_DIR / "output", help="output folder of run_wp4.py (default output/)")
    ap.add_argument("--designs", default=WP4_DIR / "config" / "designs.toml", help="designs file for 'Run WP4'")
    ap.add_argument("--run", action="store_true", help="run run_wp4.py when the window opens")
    ap.add_argument("--dark", action="store_true", help="start in dark mode")
    ap.add_argument("--selftest", action="store_true", help="open every page once and exit (for testing)")
    a = ap.parse_args(argv)
    app = App(Path(a.out).resolve(), Path(a.designs).resolve(), "dark" if a.dark else "light")
    if a.run:
        app.after(300, app.run_wp4)
    if a.selftest:
        app.after(500, lambda: _selftest(app))
    app.mainloop()


def _selftest(app: App):
    """Visit every page (all designs, then each design, both themes) and report errors."""
    errors, shots = [], os.environ.get("WP4_VIEWER_SHOTS")
    for theme_pass in range(2):
        for d in ["All"] + app.res.designs():
            app.design_var.set(d)
            app._rebuild_nav()
            for iid in list(app.nodes):
                try:
                    app.tree.selection_set(iid)
                    app.tree.focus(iid)
                    app._show_node(iid)
                    app.update()
                    kind, payload = app.nodes[iid]
                    name = {"overview": "overview", "report": "report", "log": "log"}.get(
                        kind, getattr(payload, "stem", kind))
                    want = ("overview", "report", "spanwise_A", "deflection_B", "load_cases") if theme_pass == 0 \
                        else ("overview", "cross_sections")
                    if shots and d == "All" and name in want:
                        _grab(app, Path(shots) / f"{app.theme}_{name}.png")
                except Exception as e:  # noqa: BLE001
                    import traceback
                    errors.append(f"{app.theme} {d} {app.nodes[iid]}: {traceback.format_exc()}")
        app.toggle_theme()
    print(f"selftest: {len(app.res.figures)} figures, {len(app.res.tables)} tables, "
          f"theme package: {'sv-ttk' if sv_ttk else 'none'}, errors: {len(errors)}")
    for e in errors[:5]:
        print("  ", e)
    app.destroy()


def _grab(app, path: Path):
    try:
        from PIL import ImageGrab
        path.parent.mkdir(parents=True, exist_ok=True)
        app.update()
        x, y = app.winfo_rootx(), app.winfo_rooty()
        ImageGrab.grab(bbox=(x, y, x + app.winfo_width(), y + app.winfo_height())).save(path)
    except Exception as e:  # noqa: BLE001
        print("screenshot failed:", e)


if __name__ == "__main__":
    main()
