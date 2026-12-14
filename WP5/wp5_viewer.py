"""WP5 results viewer, group A11 (AE2111-I).

A desktop window that shows everything the WP5 tools compute: an overview of the three
wing-box designs (mass, lowest margin of safety per failure mode, compliance), the full
definition of every design per wing section (rib pitch, skin, stringers, spars), every
figure (zoom / pan / save), the margin tables per rib bay (sortable, searchable, plot any
column against the span), WP5_results.md, the optimiser summary and the designs file.

Put this file in the WP5 folder, next to run_wp5.py, and start it with

    python wp5_viewer.py              # open the viewer on output/wp5
    python wp5_viewer.py --run        # run run_wp5.py first, then show the results
    python wp5_viewer.py --dark       # start in dark mode (the moon button toggles it)

It only reads the files the WP5 tools write (output/wp5/figures, output/wp5/tables,
output/wp5/WP5_results.md, output/wp5/optimiser_summary.md and config/designs_wp5.toml); it
does not import the analysis code. "Run WP5" starts run_wp5.py (about 20 s) and "Optimise"
starts optimise_wp5.py (about 1 min, then run_wp5.py) as separate processes; the window
reloads when they finish.

Needs: Python 3.11+, matplotlib (already needed by WP5) and tkinter (part of the standard
Windows Python). Optional, for the Windows 11 look:  pip install sv-ttk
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
import tomllib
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

HERE = Path(__file__).resolve().parent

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


def ms_color(ms: float, P: dict) -> tuple[str, str]:
    """Margin of safety: green with > 10 % reserve, amber just above 1, red below 1."""
    if ms >= 1.10:
        return P["ok"], P["ok_bg"]
    if ms >= 1.0:
        return P["warn"], P["warn_bg"]
    return P["bad"], P["bad_bg"]


MODES = [("Spar web shear buckling", "web"), ("Skin buckling", "skin"), ("Stringer column buckling", "column"),
         ("Compressive strength", "compr"), ("Tensile strength", "tension")]
SECTION_NAMES = ["root – main gear", "main gear – pylon", "pylon – tank end", "tank end – tip"]


# --------------------------------------------------------------------------- #
#  what each output file is                                                   #
# --------------------------------------------------------------------------- #
FIG_GROUPS = [  # (group title, regex on the file stem)
    ("Designs and layout", r"^(options_cross_sections|rib_layout|l_stringer|optimiser_sections|rib_pitch_sweep)$"),
    ("All modes", r"^ms_(all_modes|min_all|final)"),
    ("Spar web shear buckling", r"^(ms_web_|ks_curve)"),
    ("Skin buckling", r"^(ms_skin_|kc_curve)"),
    ("Stringer column buckling", r"^column_buckling"),
    ("Compressive strength", r"^ms_compr_"),
    ("Tensile strength", r"^ms_tension_"),
]
FIG_TITLES = {
    "options_cross_sections": ("Root cross-sections", "The three design options at the root, to scale"),
    "rib_layout": ("Rib layout", "Planform with spars, ribs and the subsystem positions"),
    "l_stringer": ("L-stringer section", "Equal-leg L-stringer geometry and axis for I"),
    "optimiser_sections": ("Optimiser: mass per section", "Lightest feasible section mass against rib pitch; star = chosen"),
    "rib_pitch_sweep": ("Rib-pitch study", "Lowest buckling MS and total mass for one uniform rib pitch"),
    "ms_min_all_designs": ("Lowest MS, all designs", "Lowest margin of any mode per bay, all designs"),
    "ms_final_all_modes": ("Final design, all modes", "Margin per mode along the span for the selected design"),
    "ks_curve": ("Shear buckling coefficient k_s", "k_s against panel aspect ratio, simply supported edges"),
    "kc_curve": ("Compression buckling coefficient k_c", "k_c against panel aspect ratio, simply supported edges"),
}
MODE_TITLES = {"web": "Spar web shear buckling", "skin": "Skin buckling", "compr": "Compressive strength",
               "tension": "Tensile strength", "all_modes": "All modes"}
TABLE_TITLES = {}
TABLE_ORDER = []


def fig_info(stem: str) -> tuple[str, str]:
    if stem in FIG_TITLES:
        return FIG_TITLES[stem]
    m = re.match(r"^ms_(web|skin|compr|tension|all_modes)_(\w+)$", stem)
    if m:
        return f"{MODE_TITLES[m.group(1)]}, design {m.group(2)}", "Margin of safety per rib bay along the span (MS ≥ 1 required)"
    m = re.match(r"^column_buckling_(\w+)$", stem)
    if m:
        d = m.group(1)
        return ("Column buckling, all designs" if d == "all" else f"Column buckling, design {d}",
                "Stringer column buckling margin per rib bay (Euler, K = 1, L = bay length)")
    return stem.replace("_", " ").capitalize(), stem


def table_info(stem: str) -> tuple[str, str]:
    m = re.match(r"^margins_(\w+)$", stem)
    if m:
        return f"Margins per bay, design {m.group(1)}", "Every rib bay: lowest MS of each mode, load case, element, failure / applied stress"
    return stem.replace("_", " ").capitalize(), stem


def design_of(stem: str) -> str | None:
    m = re.match(r"^(ms_\w+|column_buckling|margins)_([A-Z])$", stem)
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
    """Format a CSV cell like WP5_results.md (about 4 significant digits)."""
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


def md_tables(text: str) -> list[list[dict]]:
    """All pipe tables in a Markdown text, each as a list of row dicts."""
    out, block = [], []
    for ln in text.splitlines() + [""]:
        if ln.startswith("|"):
            block.append(ln)
            continue
        if block:
            rows = [[c.strip().replace("**", "") for c in b.strip().strip("|").split("|")]
                    for b in block if not re.match(r"^\|\s*:?-{2,}", b)]
            if len(rows) > 1:
                out.append([dict(zip(rows[0], r)) for r in rows[1:]])
            block = []
    return out


class Results:
    def __init__(self, out: Path, designs_file: Path):
        self.out, self.designs_file = out, designs_file
        self.figures = sorted((out / "figures").glob("*.png")) if (out / "figures").is_dir() else []
        self.tables: dict[str, Table] = {}
        if (out / "tables").is_dir():
            for p in sorted((out / "tables").glob("*.csv")):
                try:
                    self.tables[p.stem] = Table(p)
                except Exception as e:  # noqa: BLE001  (a half-written CSV must not kill the viewer)
                    print(f"could not read {p}: {e}")
        md = out / "WP5_results.md"
        self.report = md.read_text(encoding="utf-8", errors="replace") if md.exists() else ""
        om = out / "optimiser_summary.md"
        self.opt_summary = om.read_text(encoding="utf-8", errors="replace") if om.exists() else ""
        self.designs_text, self.defs = "", {}
        if designs_file.exists():
            self.designs_text = designs_file.read_text(encoding="utf-8", errors="replace")
            try:
                self.defs = {d["name"]: d for d in tomllib.loads(self.designs_text).get("design", [])}
            except Exception as e:  # noqa: BLE001
                print(f"could not read {designs_file}: {e}")
        self.final = None
        cfg = HERE / "config" / "wp5.toml"
        if cfg.exists():
            try:
                self.final = tomllib.loads(cfg.read_text(encoding="utf-8")).get("final", {}).get("design")
            except Exception:  # noqa: BLE001
                pass
        # summary tables of WP5_results.md: lowest MS per mode, trade-off inputs
        self.ms, self.quant = {}, {}
        for t in md_tables(self.report):
            if t and "design" in t[0] and "skin buckling" in t[0]:
                self.ms = {r["design"]: r for r in t}
            if t and "quantity" in t[0]:
                self.quant = {r["quantity"]: r for r in t}
        self.checks = [(m.group(1) == "ok", m.group(2)) for m in
                       re.finditer(r"^- (ok|FAIL\w*): (.*)$", self.report, re.M)]
        stamps = [p.stat().st_mtime for p in self.figures + [t.path for t in self.tables.values()]]
        self.time = datetime.fromtimestamp(max(stamps)) if stamps else None

    @property
    def empty(self) -> bool:
        return not (self.figures or self.tables or self.report)

    def designs(self) -> list[str]:
        names = list(self.defs) or list(self.ms)
        return names or sorted({design_of(k) for k in self.tables} - {None})

    def ms_of(self, design: str, mode: str) -> float | None:
        col = {"web": "spar web shear buckling", "skin": "skin buckling", "column": "stringer column buckling",
               "compr": "compressive strength", "tension": "tensile strength"}[mode]
        r = self.ms.get(design)
        if r and col in r:
            return to_number(r[col])
        t = self.tables.get(f"margins_{design}")
        if t and f"MS_{mode}" in t.cols:
            return min(v for v in t.col(f"MS_{mode}") if v is not None)
        return None

    def mass(self, design: str, which="total") -> float | None:
        key = {"total": "total structural mass [kg]", "box": "box mass excl. ribs [kg]", "ribs": "rib mass [kg]"}[which]
        r = self.quant.get(key)
        return to_number(r[design].replace(",", "")) if r and design in r else None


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


class MSBar(tk.Canvas):
    """Margin-of-safety bar: the tick marks MS = 1 (the limit), full width is MS = 2."""

    def __init__(self, master, app, value: float, height=8):
        super().__init__(master, width=60, height=height, bg=app.P["card"], highlightthickness=0)
        self.app, self.value, self.h = app, value, height
        self.bind("<Configure>", lambda e: self._draw(e.width))

    def _draw(self, width):
        P = self.app.P
        self.delete("all")
        self.create_rectangle(0, 0, width, self.h, fill=P["track"], width=0)
        fg, _ = ms_color(self.value, P)
        self.create_rectangle(0, 0, min(self.value, 2.0) / 2.0 * width, self.h, fill=fg, width=0)
        self.create_line(width / 2, 0, width / 2, self.h, fill=P["muted"], width=1)


class OverviewPage(ttk.Frame):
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

        label(page, app, "WP5 wing-box designs", "h1", bg="bg").pack(anchor="w")
        if res.empty:
            label(page, app, f"No results found in {res.out}", "base", "muted", "bg").pack(anchor="w", pady=(4, 16))
            c = Card(page, app, pad=28)
            c.pack(fill="x")
            label(c.body, app, "Nothing computed yet", "h2").pack(anchor="w")
            label(c.body, app, "Press  ▶ Run WP5  (about 20 s) or  Optimise  (about 1 min) in the top bar.",
                  "base", "muted").pack(anchor="w", pady=(4, 0))
            return
        when = res.time.strftime("%d %b %Y, %H:%M") if res.time else "?"
        label(page, app, f"Results written {when}   ·   {res.out}", "base", "muted", "bg").pack(anchor="w", pady=(2, 16))

        names = res.designs()
        shown = names if design == "All" else [design]
        masses = {d: res.mass(d) for d in names}
        known = {d: m for d, m in masses.items() if m}
        lightest = min(known, key=known.get) if len(known) > 1 else None

        grid = tk.Frame(page, bg=P["bg"])
        grid.pack(fill="x", pady=(0, 16))
        for i, d in enumerate(shown):
            self._design_card(grid, res, d, names.index(d), lightest).grid(
                row=0, column=i, sticky="nsew", padx=(0 if i == 0 else 8, 0))
            grid.columnconfigure(i, weight=1, uniform="design")

        if res.defs:
            self._definition(page, res, [d for d in shown if d in res.defs])
        bottom = tk.Frame(page, bg=P["bg"])
        bottom.pack(fill="x", pady=(16, 0))
        col = 0
        if res.quant:
            self._quant_card(bottom, res, shown).grid(row=0, column=col, sticky="nsew")
            bottom.columnconfigure(col, weight=3, uniform="bot")
            col += 1
        if res.checks:
            self._checks_card(bottom, res.checks).grid(row=0, column=col, sticky="nsew", padx=(8 if col else 0, 0))
            bottom.columnconfigure(col, weight=2, uniform="bot")

    def _design_card(self, master, res: Results, name, i, lightest):
        app, P = self.app, self.app.P
        r = res.ms.get(name, {})
        dfn = res.defs.get(name, {})
        outer = tk.Frame(master, bg=P["card"], highlightthickness=1, highlightbackground=P["border"])
        tk.Frame(outer, bg=design_color(name, i), height=4).pack(fill="x")
        b = tk.Frame(outer, bg=P["card"])
        b.pack(fill="both", expand=True, padx=16, pady=14)
        head = tk.Frame(b, bg=P["card"])
        head.pack(fill="x")
        label(head, app, f"Design {name}", "h2", fg=design_color(name, i)).pack(side="left")
        comp = r.get("compliant (all MS ≥ 1, stiffness)", "")
        if comp:
            ok = comp.strip().lower() == "yes"
            pill(head, app, "✓ Compliant" if ok else "✗ Not compliant", P["ok"] if ok else P["bad"],
                 P["ok_bg"] if ok else P["bad_bg"]).pack(side="right")
        if res.final == name:
            pill(head, app, "final design", P["accent"], P["stripe"]).pack(side="right", padx=(0, 6))
        lab = dfn.get("label", "")
        lab = lab.split(":", 1)[1].strip() if ":" in lab else lab
        label(b, app, lab.capitalize(), "base", "muted").pack(anchor="w", pady=(2, 10))
        mrow = tk.Frame(b, bg=P["card"])
        mrow.pack(fill="x")
        m = res.mass(name)
        label(mrow, app, f"{m:,.0f}" if m else "–", "big").pack(side="left")
        label(mrow, app, " kg  box + ribs, both wings", "base", "muted").pack(side="left", pady=(10, 0))
        if lightest == name:
            pill(mrow, app, "lightest", P["accent"], P["stripe"]).pack(side="right", pady=(8, 0))
        box, ribs = res.mass(name, "box"), res.mass(name, "ribs")
        if box and ribs:
            label(b, app, f"box {box:,.0f} kg  +  ribs {ribs:,.0f} kg", "small", "muted").pack(anchor="w")
        tk.Frame(b, bg=P["border"], height=1).pack(fill="x", pady=12)
        label(b, app, "LOWEST MARGIN OF SAFETY PER MODE  (≥ 1 required)", "caption", "muted").pack(anchor="w", pady=(0, 6))
        for txt, key in MODES:
            v = res.ms_of(name, key)
            if v is None:
                continue
            line = tk.Frame(b, bg=P["card"])
            line.pack(fill="x", pady=3)
            line.columnconfigure(1, weight=1)
            label(line, app, txt, "base", width=22).grid(row=0, column=0, sticky="w")
            MSBar(line, app, v).grid(row=0, column=1, sticky="ew", padx=(4, 10), pady=(2, 0))
            fg, _ = ms_color(v, P)
            label(line, app, f"{v:.2f}", "base_bold", fg=fg, width=4).grid(row=0, column=2, sticky="e")
        if dfn.get("philosophy"):
            tk.Frame(b, bg=P["border"], height=1).pack(fill="x", pady=12)
            ph = label(b, app, " ".join(dfn["philosophy"].split()), "small", "muted")
            ph.pack(anchor="w", fill="x")
            ph.bind("<Configure>", lambda e, w=ph: w.configure(wraplength=max(e.width - 4, 100)))
        return outer

    def _definition(self, master, res: Results, names):
        """One table: rows = parameter per section, columns = designs."""
        app = self.app
        if not names:
            return
        c = Card(master, app, pad=0)
        c.pack(fill="x")
        head = tk.Frame(c.body, bg=app.P["card"])
        head.pack(fill="x", padx=16, pady=(14, 8))
        label(head, app, "Design definition", "h3").pack(side="left")
        label(head, app, f"from {res.designs_file.name}   ·   skin upper = lower   ·   stringers: number × type, upper / lower",
              "small", "muted").pack(side="right")

        def types(d):
            return d.get("stringer_types", {})

        rows, all_types = [], {}
        spar = []
        for n in names:
            d = res.defs[n]
            t = f"{fmt(str(d.get('t_front_spar_mm', '')))} / {fmt(str(d.get('t_rear_spar_mm', '')))}"
            spar.append(t)
        rows.append(("Spar webs, front / rear [mm]", spar, "head"))
        third = []
        for n in names:
            ms_ = res.defs[n].get("mid_spar")
            if ms_:
                t = ms_.get("t_mm", ms_.get("t_mid_spar_mm", ""))
                end = ms_.get("y_end_m", "")
                ys_ = res.defs[n].get("sections", {}).get("y_m", [])
                if end == "" and "eta_end" in ms_ and ys_:
                    end = round(ms_["eta_end"] * ys_[-1], 2)
                txt = f"{fmt(str(t))} mm at {ms_.get('x_c', '?')}c" if t != "" else f"at {ms_.get('x_c', '?')}c"
                third.append(txt + (f", to {fmt(str(end))} m" if end != "" else ""))
            else:
                third.append("–")
        rows.append(("Third spar", third, "head"))
        nsec = max(len(res.defs[n].get("sections", {}).get("pitch_mm", [])) for n in names)
        for k in range(nsec):
            ys = res.defs[names[0]].get("sections", {}).get("y_m", [])
            span = f"  y = {ys[k]:.2f}–{ys[k + 1]:.2f} m" if len(ys) > k + 1 else ""
            nm = SECTION_NAMES[k] if k < len(SECTION_NAMES) else f"section {k + 1}"
            rows.append((f"Section {k + 1}: {nm}{span}", [""] * len(names), "sec"))
            vals = {"Rib pitch [mm]": [], "Skin thickness [mm]": [], "Stringers, upper / lower": []}
            for n in names:
                s_ = res.defs[n].get("sections", {})
                g = lambda key, default="": (s_.get(key, []) + [default] * 9)[k]  # noqa: E731
                vals["Rib pitch [mm]"].append(fmt(str(g("pitch_mm"))))
                vals["Skin thickness [mm]"].append(fmt(str(g("t_skin_mm"))))
                tt, tb = g("stringer_top"), g("stringer_bottom")

                for tp in (tt, tb):
                    dims = types(res.defs[n]).get(tp)
                    if dims:
                        all_types[tp] = f"{tp} {dims[0]:g}×{dims[0]:g}×{dims[1]:g}"

                def nice(tp):
                    return str(tp)
                vals["Stringers, upper / lower"].append(
                    f"{g('n_stringers_top')} × {nice(tt)}  /  {g('n_stringers_bottom')} × {nice(tb)}")
            for lab, v in vals.items():
                rows.append(("     " + lab, v, "row"))

        cols = ["metric"] + names
        tv = ttk.Treeview(c.body, columns=cols, show="headings", height=len(rows), style="Card.Treeview")
        tv.heading("metric", text="")
        tv.column("metric", width=330, anchor="w", stretch=False)
        for n in names:
            tv.heading(n, text=f"Design {n}")
            tv.column(n, width=250, anchor="w")
        for lab, v, kind in rows:
            tv.insert("", "end", values=[lab] + v, tags=(kind,))
        tv.tag_configure("sec", background=app.P["stripe"], foreground=app.P["accent"], font=app.fonts["base_bold"])
        tv.tag_configure("head", font=app.fonts["base"])
        tv.pack(fill="x", padx=1, pady=(0, 1))
        if all_types:
            label(c.body, app, "Stringer types, equal-leg L  leg × leg × wall [mm]:   " +
                  "   ·   ".join(all_types[k] for k in sorted(all_types)), "small", "muted").pack(
                anchor="w", padx=16, pady=(6, 12))

    def _quant_card(self, master, res: Results, names):
        app = self.app
        c = Card(master, app, pad=0)
        label(c.body, app, "Trade-off inputs  (from WP5_results.md)", "h3").pack(anchor="w", padx=16, pady=(14, 8))
        cols = ["quantity"] + names
        tv = ttk.Treeview(c.body, columns=cols, show="headings", height=len(res.quant), style="Card.Treeview")
        tv.heading("quantity", text="")
        tv.column("quantity", width=400, anchor="w", stretch=False)
        for n in names:
            tv.heading(n, text=n)
            tv.column(n, width=110, anchor="e")
        for i, (q, r) in enumerate(res.quant.items()):
            tv.insert("", "end", values=[q] + [r.get(n, "") for n in names], tags=("odd",) if i % 2 else ())
        tv.tag_configure("odd", background=app.P["stripe"])
        tv.pack(fill="both", expand=True, padx=1, pady=(0, 1))
        return c

    def _checks_card(self, master, checks):
        app, P = self.app, self.app.P
        n_ok = sum(ok for ok, _ in checks)
        c = Card(master, app)
        head = tk.Frame(c.body, bg=P["card"])
        head.pack(fill="x", pady=(0, 8))
        label(head, app, "Self-checks", "h3").pack(side="left")
        good = n_ok == len(checks)
        pill(head, app, f"{n_ok} / {len(checks)} passed", P["ok"] if good else P["bad"],
             P["ok_bg"] if good else P["bad_bg"]).pack(side="right")
        for ok, txt in checks:
            line = tk.Frame(c.body, bg=P["card"])
            line.pack(fill="x", pady=1)
            label(line, app, "✓" if ok else "✗", "base_bold", fg=P["ok"] if ok else P["bad"], width=2).pack(side="left")
            label(line, app, txt, "small", wraplength=480).pack(side="left", fill="x")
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
        text_cols = ("design", "governing") + tuple(c for c in t.cols if c.endswith(("_case", "_where")))
        for c in t.cols:
            w = max(80, min(280, 8 * max(len(c), 7)))
            if c.endswith("_where"):
                w = 150
            self.tree.heading(c, text=c, command=lambda c=c: self._sort_by(c),
                              anchor="w" if c in text_cols else "e")
            self.tree.column(c, width=w, minwidth=50, stretch=False, anchor="w" if c in text_cols else "e")
        self._fill()
        num = t.numeric_cols()
        default_x = next((c for c in ("y_in_m", "y_m") if c in num), num[0] if num else "")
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
        if stem.startswith("margins_"):
            return [c for c in ("MS_web", "MS_skin", "MS_column", "MS_compr", "MS_tension") if c in num]
        return []

    def _fill(self):
        t = self.table
        if t is None:
            return
        self.tree.delete(*self.tree.get_children())
        q = self.find.get().strip().lower()
        rows = [r for r in self.rows if not q or any(q in v.lower() for v in r)]
        msj = t.cols.index("MS_min") if "MS_min" in t.cols else None
        for i, r in enumerate(rows):
            tags = ("odd",) if i % 2 else ()
            if msj is not None and (to_number(r[msj]) or 9) < 1.0:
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
        scatter = False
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
                elif xs == "y_in_m" and "y_out_m" in t.cols:  # one step per rib bay
                    x2 = t.col("y_out_m", rows)
                    ax.step(x + x2[-1:], y + y[-1:], where="post", lw=2, label=lab, **kw)
                else:
                    ax.plot(x, y, "-", lw=2, label=lab, **kw)
        style_axes(ax, P)
        ax.set_xlabel(xs, color=P["muted"])
        if any(c.startswith("MS") for c in ys):
            ax.axhline(1.0, color=P["bad"], lw=1, ls="--")
            top = max([v for yc in ys for v in t.col(yc, self.rows) if v is not None] + [1.2])
            ax.set_ylim(0, min(top * 1.05, 3.0))
        else:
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
        self.title("WP5 Wing-Box Results  ·  Group A11")
        self.geometry("1440x900")
        self.minsize(1000, 640)
        self.out, self.theme = out, theme
        self.P = PALETTES[theme]
        self._make_fonts()
        self._apply_theme()
        self.designs_file = designs_file
        self.res = Results(out, designs_file)
        self.proc: subprocess.Popen | None = None
        self.proc_name = ""
        self.q: queue.Queue = queue.Queue()
        self.log_text = ""
        self.nodes: dict[str, tuple] = {}
        self.fig_order: list[str] = []

        # --- top bar ---------------------------------------------------- #
        bar = ttk.Frame(self, padding=(20, 12), style="Header.TFrame")
        bar.pack(fill="x")
        brand = ttk.Frame(bar, style="Header.TFrame")
        brand.pack(side="left")
        ttk.Label(brand, text="WP5 Wing-Box Results", font=self.fonts["title"], style="Header.TLabel").pack(anchor="w")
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
        self.opt_btn = ttk.Button(right, text="⚙  Optimise", command=self.run_optimiser)
        self.opt_btn.pack(side="right", padx=(8, 0))
        self.run_btn = ttk.Button(right, text="▶  Run WP5", style="Accent.TButton", command=self.run_wp5)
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
            shown = p.relative_to(HERE)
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
        oroot = add("", "TEXT", tag="section")
        if self.res.report:
            add(oroot, "Full results (WP5_results.md)", "report")
        if self.res.opt_summary:
            add(oroot, "Optimiser summary", "optsum")
        if self.res.designs_text:
            add(oroot, "Designs file", "designs")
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
            self.pages["text"].show("Full results", "WP5_results.md, as written by run_wp5.py",
                                    self.res.report, self.out / "WP5_results.md")
        elif kind == "optsum":
            self.pages["text"].show("Optimiser summary", "optimiser_summary.md, as written by optimise_wp5.py",
                                    self.res.opt_summary, self.out / "optimiser_summary.md")
        elif kind == "designs":
            self.pages["text"].show("Designs file", f"{self.designs_file}  ·  read by run_wp5.py",
                                    self.res.designs_text, self.designs_file, markdown=False)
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
        p = filedialog.askopenfilename(initialdir=HERE / "config", title="Choose the designs file",
                                       filetypes=[("TOML", "*.toml"), ("All files", "*.*")])
        if p:
            self.designs_var.set(p)
            self._show_designs_file()

    def reload(self):
        self.pages["figure"].clear_cache()
        self.res = Results(self.out, Path(self.designs_var.get()))
        self.designs_file = Path(self.designs_var.get())
        self._rebuild_nav(keep=True)

    def run_wp5(self):
        self._start("run_wp5.py", ["--designs", self.designs_var.get(), "--out", str(self.out)])

    def run_optimiser(self):
        if self.proc is None and not messagebox.askyesno(
                "Optimise", "Run optimise_wp5.py? It takes about 1 minute (plus 20 s for run_wp5.py) and "
                            "overwrites config/designs_wp5.toml with the new optimum."):
            return
        self._start("optimise_wp5.py", [])

    def _start(self, name, args):
        if self.proc is not None:
            return
        script = HERE / name
        if not script.exists():
            messagebox.showerror(name, f"{name} not found next to this file:\n{script}")
            return
        cmd = [sys.executable, "-u", str(script)] + args
        self.log_text = f"$ {' '.join(cmd)}\n\n"
        kw = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
        try:
            self.proc = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                         text=True, bufsize=1, **kw)
        except Exception as e:  # noqa: BLE001
            messagebox.showerror(name, str(e))
            return
        self.proc_name = name
        for btn in (self.run_btn, self.opt_btn):
            btn.state(["disabled"])
        (self.run_btn if name == "run_wp5.py" else self.opt_btn).configure(text="Running…")
        self.prog.pack(side="right")
        self.prog.start(12)
        self.set_status(f"Running {name} …")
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
                    for btn in (self.run_btn, self.opt_btn):
                        btn.state(["!disabled"])
                    self.run_btn.configure(text="▶  Run WP5")
                    self.opt_btn.configure(text="⚙  Optimise")
                    self.log_text += f"\n[finished with exit code {val}]\n"
                    if val == 0:
                        self.reload()
                        self.set_status("Run finished  ·  results reloaded")
                    else:
                        log_iid = next(i for i, n in self.nodes.items() if n[0] == "log")
                        self.tree.selection_set(log_iid)
                        self._show_node(log_iid)
                        self.set_status(f"{self.proc_name} failed (exit code {val})  ·  see the run log")
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def set_status(self, s):
        self.status.configure(text=s)


# --------------------------------------------------------------------------- #
def main(argv=None):
    ap = argparse.ArgumentParser(description="WP5 results viewer (reads the files run_wp5.py and optimise_wp5.py write).")
    ap.add_argument("--out", default=HERE / "output" / "wp5", help="output folder of run_wp5.py (default output/wp5)")
    ap.add_argument("--designs", default=HERE / "config" / "designs_wp5.toml", help="designs file shown and used by 'Run WP5'")
    ap.add_argument("--run", action="store_true", help="run run_wp5.py when the window opens")
    ap.add_argument("--dark", action="store_true", help="start in dark mode")
    ap.add_argument("--selftest", action="store_true", help="open every page once and exit (for testing)")
    a = ap.parse_args(argv)
    app = App(Path(a.out).resolve(), Path(a.designs).resolve(), "dark" if a.dark else "light")
    if a.run:
        app.after(300, app.run_wp5)
    if a.selftest:
        app.after(500, lambda: _selftest(app))
    app.mainloop()


def _selftest(app: App):
    """Visit every page (all designs, then each design, both themes) and report errors."""
    errors, shots = [], os.environ.get("WP5_VIEWER_SHOTS")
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
                    name = {"overview": "overview", "report": "report", "log": "log", "optsum": "optsum",
                            "designs": "designs"}.get(
                        kind, getattr(payload, "stem", kind))
                    want = ("overview", "report", "margins_A", "ms_all_modes_B", "options_cross_sections") \
                        if theme_pass == 0 else ("overview", "ms_min_all_designs")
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
