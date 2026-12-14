"""Figures of the diagnostic report (matplotlib, non-interactive backend, PNG/SVG).

Colours: the first three slots of a validated categorical palette (blue, orange,
aqua; adjacent and all-pairs colour-vision checks passed for these three), plus
neutral greys. Identity is never colour alone: every category also has its own
marker shape, and figures with more categories are split into small multiples.
Sequential (date) colouring uses a single blue hue, light -> dark.
"""

from __future__ import annotations

import math
from pathlib import Path

import os

from ..paths import RUNTIME_DIR

# matplotlib keeps a font cache: inside the application folder, never the home folder
# (CLAUDE.md rule 2). Must be set before matplotlib is imported.
os.environ.setdefault("MPLCONFIGDIR", str(RUNTIME_DIR / "matplotlib"))

import matplotlib  # noqa: E402

matplotlib.use("Agg")  # no screen needed; must be set before pyplot is imported
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from matplotlib.colors import LinearSegmentedColormap  # noqa: E402

from .drift_models import MODEL_NAMES  # noqa: E402
from .matching import IS_STATUS_LABELS, STATUS_LABELS, USED_FOR_DRIFT  # noqa: E402

BLUE, ORANGE, AQUA = "#257de0", "#f47230", "#00b894"
INK, MUTED, GRID = "#191919", "#666666", "#dddddd"
DATE_CMAP = LinearSegmentedColormap.from_list("date", ["#a9cdf5", "#0b3d78"])
RT_LABEL = "RT v referenci [min]"
DRT_LABEL = "ΔRT = RT vzorku − RT reference [min]"

plt.rcParams.update({
    "font.size": 9, "axes.edgecolor": MUTED, "axes.labelcolor": INK, "xtick.color": MUTED,
    "ytick.color": MUTED, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6,
    "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False,
    "figure.dpi": 110, "savefig.dpi": 150, "lines.linewidth": 1.6,
})


class FigureWriter:
    """Saves figures into one folder; remembers the file names for the report."""

    def __init__(self, folder: Path, footer: str, svg: bool):
        self.folder = folder
        self.footer = footer
        self.svg = svg
        self.saved: list[tuple[str, str]] = []   # (file name, caption)
        folder.mkdir(parents=True, exist_ok=True)

    def save(self, fig, name: str, caption: str) -> str:
        # Every figure carries the program version and analysis time (provenance).
        # Placed below the axes; bbox_inches="tight" extends the saved image to include it.
        fig.text(0.995, -0.09, self.footer, ha="right", va="bottom", fontsize=6.5, color=MUTED)
        fig.savefig(self.folder / f"{name}.png", bbox_inches="tight")
        if self.svg:
            fig.savefig(self.folder / f"{name}.svg", bbox_inches="tight")
        plt.close(fig)
        self.saved.append((f"{name}.png", caption))
        return f"{name}.png"


def safe_name(text: str) -> str:
    """File-name-safe version of a run name (letters, digits, - and _)."""
    return "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in text)[:60]


# ---------------------------------------------------------------- drift
def drift_run(fw: FigureWriter, res, run: str) -> str:
    """dRT against reference RT for one run, with the fitted models."""
    lr, rm = res.landmarks[run], res.models[run]
    fig, ax = plt.subplots(figsize=(8, 4.2))
    ax.axhline(0, color=INK, lw=0.9, zorder=1)
    used = [p for p in lr.pairs if p.status in USED_FOR_DRIFT]
    auto = [p for p in used if p.status == "accepted" and not p.is_internal_standard]
    manual = [p for p in used if p.status in ("manual", "corrected") and not p.is_internal_standard]
    other = [p for p in lr.pairs if p.status in ("uncertain", "order_conflict", "rejected", "non_match")]
    if other:
        ax.scatter([p.ref.rt for p in other], [p.delta_rt for p in other], marker="x", s=30, color=MUTED, lw=1,
                   label="nejistý / zamítnutý / konflikt pořadí (nepoužit)", zorder=2)
    if auto:
        ax.scatter([p.ref.rt for p in auto], [p.delta_rt for p in auto], s=34, color=BLUE,
                   edgecolor="white", lw=0.8, label="automatický orientační bod", zorder=4)
    if manual:
        ax.scatter([p.ref.rt for p in manual], [p.delta_rt for p in manual], marker="s", s=38, color=ORANGE,
                   edgecolor="white", lw=0.8, label="ručně potvrzený / opravený", zorder=4)
    isr = res.is_results.get(run)
    if isr is not None and isr.pair is not None:
        ok = isr.status in USED_FOR_DRIFT
        ax.scatter([isr.pair.ref.rt], [isr.pair.delta_rt], marker="*", s=150, color=AQUA if ok else "white",
                   edgecolor=AQUA, lw=1.2, label=f"vnitřní standard ({'potvrzen' if ok else 'nepotvrzen'})", zorder=5)
    suspects = [p for p in used if p.suspect]
    if suspects:
        ax.scatter([p.ref.rt for p in suspects], [p.delta_rt for p in suspects], s=150, facecolor="none",
                   edgecolor=INK, lw=1, label="podezřelý (liší se od sousedů)", zorder=6)
    # Model curves over the evaluated range, dashed where extrapolated. dRT is plotted
    # at the reference time t_r = f(t_s) of each sample time t_s.
    t_s = np.linspace(res.rt_range[0], res.rt_range[1], 400)
    styles = {"C": ("-.", 1.2), "D": ("--", 1.4), "E": ("-", 2.0)}
    labels = {"C": "model C (konstantní)", "D": "model D (lineární)", "E": "model E (lokální)"}
    for m, (ls, lw) in styles.items():
        model = rm.models[m]
        if not model.supported:
            continue
        drift = model.drift(t_s)
        t_r = t_s - drift
        ext = model.extrapolated(t_s)
        ax.plot(np.where(ext, np.nan, t_r), np.where(ext, np.nan, drift), ls=ls, lw=lw, color=INK, alpha=0.7,
                label=labels[m], zorder=3)
        if ext.any():
            ax.plot(np.where(ext, t_r, np.nan), np.where(ext, drift, np.nan), ls=":", lw=1, color=MUTED)
    title = run
    info = next((r for r in res.inputs.runs if r.name == run), None)
    if info is not None and info.measured:
        title += f"  (měřeno {info.measured:%d.%m.%Y})"
    ax.set_title(f"Posun RT vůči referenci {res.reference}: {title}", loc="left", fontsize=10)
    ax.set_xlabel(RT_LABEL)
    ax.set_ylabel(DRT_LABEL)
    if ax.get_legend_handles_labels()[0]:
        ax.legend(loc="upper left", bbox_to_anchor=(1.01, 1), fontsize=7.5)
    if not used:
        ax.text(0.5, 0.5, "žádné použitelné orientační body", transform=ax.transAxes, ha="center", color=MUTED)
    fig.text(0.01, -0.03, "Tečkovaně = extrapolace mimo krajní orientační body.",
             fontsize=7, color=MUTED)
    return fw.save(fig, f"drift_{safe_name(run)}", f"Posun RT v záznamu {run}")


def drift_overview(fw: FigureWriter, res) -> str:
    """All runs in one plot; colour = measurement order (date if given), one hue."""
    fig, ax = plt.subplots(figsize=(8, 4.6))
    ax.axhline(0, color=INK, lw=0.9)
    runs = [n for n in res.names if n != res.reference]
    dates = {r.name: r.measured for r in res.inputs.runs}
    by_date = all(dates.get(n) for n in runs)
    order = sorted(runs, key=lambda n: (dates.get(n) or 0, runs.index(n))) if by_date else runs
    colors = DATE_CMAP(np.linspace(0, 1, max(len(order), 2)))
    for i, n in enumerate(order):
        used = res.landmarks[n].used()
        if not used:
            continue
        x = [p.ref.rt for p in used]
        y = [p.delta_rt for p in used]
        ax.plot(x, y, "-o", ms=3, lw=1, color=colors[i], alpha=0.9)
    sm = plt.cm.ScalarMappable(cmap=DATE_CMAP, norm=plt.Normalize(0, max(len(order) - 1, 1)))
    bar = fig.colorbar(sm, ax=ax, pad=0.01)
    if by_date and order:
        ticks = sorted({0, len(order) - 1})
        bar.set_ticks(ticks)
        bar.set_ticklabels([f"{dates[order[t]]:%d.%m.%Y}" for t in ticks])
        bar.set_label("datum měření")
    else:
        bar.set_label("pořadí v listu Soubory")
    ax.set_title(f"Posun RT všech záznamů vůči referenci {res.reference} (použité orientační body)",
                 loc="left", fontsize=10)
    ax.set_xlabel(RT_LABEL)
    ax.set_ylabel(DRT_LABEL)
    return fw.save(fig, "drift_prehled", "Přehled posunu RT ve všech záznamech")


def _time_axis(res, runs: list[str]):
    """x positions: dates if every run has one, else the order in the Soubory sheet."""
    dates = {r.name: r.measured for r in res.inputs.runs}
    if runs and all(dates.get(n) for n in runs):
        return [dates[n] for n in runs], "datum měření"
    batches = {r.name: r.batch for r in res.inputs.runs}
    return list(range(len(runs))), "pořadí v listu Soubory" + (" (série v popisku)" if any(batches.values()) else "")


def is_vs_date(fw: FigureWriter, res) -> str | None:
    """IS dRT against measurement date (or order)."""
    if not res.is_results:
        return None
    runs = [n for n in res.names if n in res.is_results]
    x, xlabel = _time_axis(res, runs)
    fig, ax = plt.subplots(figsize=(8, 3.8))
    ax.axhline(0, color=INK, lw=0.9)
    for xi, n in zip(x, runs):
        r = res.is_results[n]
        if r.pair is None:
            # No value: marked on the x axis itself, never drawn as dRT = 0 (missing is not zero).
            ax.scatter([xi], [0.02], marker="x", color=MUTED, s=30, transform=ax.get_xaxis_transform(), clip_on=False)
            ax.annotate(IS_STATUS_LABELS.get(r.status, r.status).split(" (")[0], (xi, 0.02), xycoords=ax.get_xaxis_transform(),
                        xytext=(0, 7), textcoords="offset points", ha="center", fontsize=6.5, color=MUTED)
            continue
        ok = r.status in USED_FOR_DRIFT
        ax.scatter([xi], [r.pair.delta_rt], marker="*", s=120, color=AQUA if ok else "white", edgecolor=AQUA, lw=1.2)
        if not ok:
            ax.annotate(r.status, (xi, r.pair.delta_rt), xytext=(0, 8), textcoords="offset points", ha="center",
                        fontsize=7, color=MUTED)
    if not isinstance(x[0], (int, np.integer)):
        fig.autofmt_xdate()
    else:
        ax.set_xticks(x)
        ax.set_xticklabels(runs, rotation=60, ha="right", fontsize=6.5)
    ax.set_title("Vnitřní standard: posun RT podle data (plná hvězda = potvrzen, prázdná = nejistý, × = bez hodnoty)",
                 loc="left", fontsize=10)
    ax.set_xlabel(xlabel)
    ax.set_ylabel("ΔRT vnitřního standardu [min]")
    return fw.save(fig, "is_podle_data", "Posun RT vnitřního standardu podle data")


def landmarks_vs_date(fw: FigureWriter, res, n_select: int = 3) -> str | None:
    """dRT of a few landmarks against date: the reference peaks used in most runs,
    picked from the early, middle and late part of the chromatogram (at most 3 lines,
    the all-pairs-validated colour slots)."""
    runs = [n for n in res.names if n != res.reference]
    counts: dict = {}
    for n in runs:
        for p in res.landmarks[n].used():
            counts.setdefault(p.ref, {})[n] = p.delta_rt
    if not counts:
        return None
    lo, hi = res.rt_range
    thirds = [(lo + (hi - lo) * k / 3, lo + (hi - lo) * (k + 1) / 3) for k in range(3)]
    chosen = []
    for a, b in thirds:
        inside = [r for r in counts if a <= r.rt <= b]
        if inside:
            chosen.append(max(inside, key=lambda r: (len(counts[r]), -abs(r.rt - (a + b) / 2))))
    x, xlabel = _time_axis(res, runs)
    fig, ax = plt.subplots(figsize=(8, 3.8))
    ax.axhline(0, color=INK, lw=0.9)
    for ref, color, marker in zip(chosen[:n_select], (BLUE, ORANGE, AQUA), ("o", "s", "^")):
        xs = [xi for xi, n in zip(x, runs) if n in counts[ref]]
        ys = [counts[ref][n] for n in runs if n in counts[ref]]
        ax.plot(xs, ys, marker=marker, ms=5, lw=1.2, color=color, label=f"pík {ref.rt:.3f} min ({len(xs)} záznamů)")
    if x and not isinstance(x[0], (int, np.integer)):
        fig.autofmt_xdate()
    ax.legend(fontsize=7.5)
    ax.set_title("Posun RT vybraných orientačních bodů podle data měření", loc="left", fontsize=10)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(DRT_LABEL)
    return fw.save(fig, "orientacni_body_podle_data", "Posun RT vybraných orientačních bodů podle data")


# ---------------------------------------------------------------- models
def loo_residuals(fw: FigureWriter, res) -> str:
    """Leave-one-out errors against RT, one panel per model (small multiples)."""
    fig, axes = plt.subplots(1, 5, figsize=(13, 3.6), sharey=True)
    for ax, m in zip(axes, ("A", "B", "C", "D", "E")):
        ax.axhline(0, color=INK, lw=0.9)
        pts = [r for rm in res.models.values() for r in rm.residuals if r.model == m and math.isfinite(r.error)]
        common = [r for r in pts if r.common]
        rest = [r for r in pts if not r.common and not r.extrapolated]
        ext = [r for r in pts if r.extrapolated]
        if common:
            ax.scatter([r.ref_rt for r in common], [r.error for r in common], s=14, color=BLUE, label="společné body")
        if rest:
            ax.scatter([r.ref_rt for r in rest], [r.error for r in rest], s=14, facecolor="none", edgecolor=BLUE,
                       label="jen tento model")
        if ext:
            ax.scatter([r.ref_rt for r in ext], [r.error for r in ext], marker="x", s=18, color=MUTED,
                       label="extrapolace")
        ax.set_title(MODEL_NAMES[m], loc="left", fontsize=8.5)
        ax.set_xlabel(RT_LABEL, fontsize=8)
        if not pts:
            ax.text(0.5, 0.5, "model nepodporován", transform=ax.transAxes, ha="center", color=MUTED)
    axes[0].set_ylabel("chyba po korekci, vynechaný bod [min]")
    from matplotlib.lines import Line2D
    handles = [Line2D([], [], ls="", marker="o", color=BLUE, label="společné body (všechny modely)"),
               Line2D([], [], ls="", marker="o", mfc="none", color=BLUE, label="jen tento model"),
               Line2D([], [], ls="", marker="x", color=MUTED, label="extrapolace")]
    fig.legend(handles=handles, loc="upper right", fontsize=7.5, ncol=3)
    fig.suptitle("Chyba korekce na bodech, které model při odhadu neviděl (leave-one-out)", x=0.01, ha="left",
                 fontsize=10)
    return fw.save(fig, "modely_rezidua", "Chyby modelů korekce (leave-one-out) podle RT")


def model_comparison(fw: FigureWriter, res) -> str:
    """Mean |error| on the COMMON validation points per run and model (strip plot).

    Only runs in which every shown model is supported, so each model is summarised
    over the same runs. Model B is shown only if it is supported in those runs too.
    """
    fig, ax = plt.subplots(figsize=(8, 3.8))
    def ok(rm, models):
        return all(r["supported"] and r["common"]["n"] > 0 for r in rm.summary if r["model"] in models)
    shown = ("A", "B", "C", "D", "E")
    runs = [rm for rm in res.models.values() if ok(rm, shown)]
    if not runs:
        shown = ("A", "C", "D", "E")
        runs = [rm for rm in res.models.values() if ok(rm, shown)]
    rng = np.random.default_rng(0)   # jitter only (display), fixed for reproducible figures
    ticks = []
    for i, m in enumerate(shown):
        values = [row["common"]["mean_abs"] for rm in runs for row in rm.summary if row["model"] == m]
        if values:
            ax.scatter(i + rng.uniform(-0.12, 0.12, len(values)), values, s=16, color=BLUE, alpha=0.8)
            ax.plot([i - 0.25, i + 0.25], [np.median(values)] * 2, color=INK, lw=2)
        name = MODEL_NAMES[m].split(" – ")
        ticks.append(f"{name[0]} – {name[1].split(' (')[0]}\n{len(values)} záznamů")
    ax.set_xticks(range(len(shown)))
    ax.set_xticklabels(ticks, fontsize=7.5)
    ax.set_ylabel("průměrná |chyba| na společných bodech [min]")
    ax.set_title(f"Modely na stejných bodech a stejných {len(runs)} záznamech (čára = medián záznamů)", loc="left",
                 fontsize=10)
    ax.set_ylim(bottom=0)
    return fw.save(fig, "modely_porovnani", "Porovnání modelů na společných validačních bodech")


# ---------------------------------------------------------------- spectral similarity
GROUPS = [
    ("nezávislé (ručně zadané RT, ruční integrace)", BLUE, "o"),
    ("vybrané podle shody (automatické a potvrzené návrhy, IS) – kruhové", ORANGE, "s"),
    ("nepřijaté (nejisté, konkurenční, nesplnily kritéria, zamítnuté)", AQUA, "^"),
]


def _group_of(row: dict) -> int:
    if row["independent"] and row["category"] != STATUS_LABELS["non_match"]:
        return 0
    if row["category"].startswith(("automatický", "IS – automaticky", "ručně potvrzený návrh", "IS – ručně potvrzený")):
        return 1
    return 2


def similarity_histograms(fw: FigureWriter, res) -> str:
    """Histogram of similarity per category (small multiples, shared x)."""
    cats = sorted({r["category"] for r in res.similarity_rows})
    n = max(len(cats), 1)
    cols = 3
    rows_n = math.ceil(n / cols)
    fig, axes = plt.subplots(rows_n, cols, figsize=(12, 2.4 * rows_n), sharex=True, squeeze=False)
    bins = np.linspace(0, 1, 41)
    for ax, cat in zip(axes.flat, cats):
        values = [r["similarity"] for r in res.similarity_rows if r["category"] == cat and math.isfinite(r["similarity"])]
        g = _group_of(next(r for r in res.similarity_rows if r["category"] == cat))
        ax.hist(values, bins=bins, color=GROUPS[g][1], edgecolor="white", linewidth=0.5)
        ax.set_title(f"{cat} (n = {len(values)})", loc="left", fontsize=7.5)
    for ax in list(axes.flat)[len(cats):]:
        ax.axis("off")
    for ax in axes[-1]:
        ax.set_xlabel("shoda spekter (0–1)")
    fig.suptitle("Rozdělení shody spekter podle toho, jak byla dvojice vybrána", x=0.01, ha="left", fontsize=10)
    fig.text(0.01, -0.01, "Oranžové kategorie jsou vybrané podle vysoké shody, nepopisují proto shodu všech "
             "skutečně odpovídajících si píků (kruhový argument).", fontsize=7, color=MUTED)
    return fw.save(fig, "shoda_histogramy", "Rozdělení shody spekter podle kategorií")


def similarity_scatter(fw: FigureWriter, res, x_key: str, x_label: str, name: str, caption: str,
                       log_x: bool = False) -> str:
    """Similarity against one variable, three category groups with colour + marker."""
    fig, ax = plt.subplots(figsize=(8, 4.2))
    for g, (label, color, marker) in enumerate(GROUPS):
        pts = [(r[x_key], r["similarity"]) for r in res.similarity_rows if _group_of(r) == g
               and r[x_key] is not None and math.isfinite(r[x_key]) and math.isfinite(r["similarity"])
               and (not log_x or r[x_key] > 0)]
        if pts:
            ax.scatter(*zip(*pts), s=14, marker=marker, color=color, alpha=0.75, edgecolor="none",
                       label=f"{label} (n = {len(pts)})")
    if log_x:
        ax.set_xscale("log")
    ax.set_ylim(-0.02, 1.02)
    ax.set_xlabel(x_label)
    ax.set_ylabel("shoda spekter (0–1)")
    ax.set_title(caption, loc="left", fontsize=10)
    if ax.get_legend_handles_labels()[0]:
        ax.legend(fontsize=7, loc="lower left")
    return fw.save(fig, name, caption)


def mirror_plot(fw: FigureWriter, res, pair, index: int) -> str:
    """Reference spectrum up, sample spectrum down (relative intensity, % of base ion)."""
    axis = res.det.axis.values
    fig, ax = plt.subplots(figsize=(8, 3.6))
    ref = pair.ref.spectrum
    ax.vlines(axis[ref > 0.5], 0, ref[ref > 0.5], color=BLUE, lw=1.2)
    if pair.sample is not None:
        smp = pair.sample.spectrum
        ax.vlines(axis[smp > 0.5], 0, -smp[smp > 0.5], color=ORANGE, lw=1.2)
    ax.axhline(0, color=INK, lw=0.8)
    for spec, sign in ((ref, 1), (pair.sample.spectrum if pair.sample is not None else None, -1)):
        if spec is None:
            continue
        for i in np.argsort(-spec)[:5]:
            if spec[i] > 5:
                ax.annotate(str(int(axis[i])), (axis[i], sign * spec[i]), xytext=(0, 3 * sign),
                            textcoords="offset points", ha="center", va="bottom" if sign > 0 else "top", fontsize=7)
    ax.set_ylim(-115, 115)
    ax.set_yticks([-100, -50, 0, 50, 100])
    ax.set_yticklabels(["100", "50", "0", "50", "100"])
    ax.set_xlabel("m/z")
    ax.set_ylabel("relativní intenzita [%]")
    sim = f"{pair.similarity:.3f}" if math.isfinite(pair.similarity) else "–"
    ax.set_title(f"{pair.run}: reference {pair.ref.rt:.3f} min (nahoře) / vzorek {pair.sample_rt:.3f} min (dole), "
                 f"shoda {sim}", loc="left", fontsize=9)
    labels = IS_STATUS_LABELS if pair.kind == "is" else STATUS_LABELS
    ax.text(0.01, 0.97, f"{'IS' if pair.kind == 'is' else 'stav'}: {labels.get(pair.status, pair.status)}  {pair.reason}", transform=ax.transAxes, fontsize=7, color=MUTED,
            va="top")
    return fw.save(fig, f"spektra_{index:03d}_{safe_name(pair.run)}", f"Zrcadlová spektra: {pair.run}, "
                   f"{pair.ref.rt:.3f} min")


# ---------------------------------------------------------------- order sensitivity
def order_sensitivity(fw: FigureWriter, res) -> str:
    """Adjusted Rand index per condition, grouped by category (1 = same grouping)."""
    conds = res.order.conditions
    cats = list(dict.fromkeys(c.category for c in conds))
    fig, ax = plt.subplots(figsize=(9.5, 4.2))
    rng = np.random.default_rng(0)   # jitter only (display)
    for i, cat in enumerate(cats):
        values = [c.ari for c in conds if c.category == cat and math.isfinite(c.ari)]
        ax.scatter(i + rng.uniform(-0.15, 0.15, len(values)), values, s=16, color=BLUE, alpha=0.8)
        changed = [c.n_changed for c in conds if c.category == cat]
        ax.annotate(f"max. {max(changed, default=0)} píků\nse změnou", (i, 1.0), xytext=(0, 8),
                    textcoords="offset points", ha="center", fontsize=7, color=MUTED)
    ax.set_xticks(range(len(cats)))
    ax.set_xticklabels([c.replace(" po ", "\npo ").replace(" záznamu", "\nzáznamu") for c in cats], fontsize=7.5)
    ax.set_ylim(min(0.0, ax.get_ylim()[0]), 1.15)
    ax.set_ylabel("adjusted Rand index (1 = stejné skupiny)")
    ax.set_title("Stávající zarovnání: shoda skupin s výchozím během za různých podmínek", loc="left", fontsize=10)
    return fw.save(fig, "zarovnani_citlivost", "Citlivost stávajícího zarovnání na pořadí, výšky a RT")
