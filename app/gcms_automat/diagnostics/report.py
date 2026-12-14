"""Writes the self-contained results folder of one diagnostic analysis.

    exporty/diagnostika_<YYYYmmdd_HHMMSS>/
        diagnostika_vysledky.xlsx   all numbers (full precision; display format only)
        zprava.html                 human-readable report (opens offline in any browser)
        reprodukovatelnost.json     version, commit, hashes, parameters, seeds, decisions
        obrazky/                    PNG figures (+ SVG if chosen)

Missing values are empty cells (never 0) and every table that can have them has a
status or reason column saying why.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import platform
import subprocess
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version as package_version
from pathlib import Path

import numpy as np
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font

from .. import APP_NAME, __version__
from ..analysis.params import PARAMETERS
from ..export import RECORDED_LIBRARIES
from ..xlsx_export import methods_table, safe_text
from . import figures as F
from .drift_models import MODEL_NAMES, MODELS
from .matching import ACTION_LABELS, IS_STATUS_LABELS, STATUS_LABELS, USED_FOR_DRIFT, Pair, decision_key
from .params import DIAG_PARAMETERS

TOOL_NAME = "Diagnostika posunu RT a shody spekter"
HEADER_FONT = Font(bold=True)

# Methods of the diagnostic tool: (step, method, implementation, status / citation).
DIAG_METHODS = [
    ("Detekce píků, integrace, spektra", "unchanged production functions",
     "gcms_automat.analysis (process_trace, pick_peaks, peak_spectrum)", "see the main methods table below"),
    ("Shoda spekter", "weighted cosine similarity (unchanged)", "gcms_automat.analysis.spectra.similarity",
     "Stein S. E., Scott D. R. (1994) J. Am. Soc. Mass Spectrom. 5, 859–866"),
    ("Přiřazení dvojic 1:1", "linear sum assignment (maximum total similarity, rectangular)",
     "scipy.optimize.linear_sum_assignment; only pairs passing the mandatory criteria",
     "Crouse D. F. (2016) IEEE Trans. Aerosp. Electron. Syst. 52, 1679–1696 (algorithm cited by SciPy)"),
    ("Pořadí eluce", "weighted longest increasing subsequence (dynamic programming)",
     "this tool (gcms_automat.diagnostics.matching._enforce_order)",
     "adaptation; ordered peak-list alignment by dynamic programming: Robinson M. D. et al. (2007) "
     "BMC Bioinformatics 8, 419"),
    ("Kontrola souladu bodů", "median and scaled MAD of neighbouring dRT",
     "numpy.median, scipy.stats.median_abs_deviation(scale='normal')", "newly proposed heuristic (flag only)"),
    ("Čistota píku", "front-to-tail spectral similarity; ion-apex spread; valley ratio",
     "this tool (gcms_automat.diagnostics.peaks)",
     "newly proposed heuristics; ion-apex spread adapts the principle that ions of one component maximise "
     "simultaneously: Biller J. E., Biemann K. (1974) Anal. Lett. 7, 515–528 (as summarised by Stein's AMDIS "
     "overview, NIST); extended in Stein S. E. (1999) J. Am. Soc. Mass Spectrom. 10, 770–781"),
    ("Model C", "median shift", "numpy.median", "established robust estimator"),
    ("Model D", "Theil–Sen line (OLS alongside)", "scipy.stats.theilslopes; numpy.polyfit(deg=1)",
     "Sen P. K. (1968) J. Am. Stat. Assoc. 63, 1379–1389 (cited by SciPy)"),
    ("Model E", "piecewise-linear interpolation, constant beyond outer landmarks", "numpy.interp",
     "simpler adaptation of landmark-based nonlinear RT correction (Smith C. A. et al. (2006) Anal. Chem. 78, "
     "779–787, which uses LOESS)"),
    ("Hodnocení modelů", "leave-one-out cross-validation; common validation set", "this tool",
     "established procedure; common-set rule = this tool"),
    ("Shoda seskupení", "adjusted Rand index", "sklearn.metrics.adjusted_rand_score",
     "Hubert L., Arabie P. (1985) J. Classification 2, 193–218 (cited by scikit-learn)"),
    ("Stávající zarovnání", "greedy RT + spectral-similarity clustering (unchanged)",
     "gcms_automat.analysis.align.align_peaks", "production method (benchmark)"),
]


# ---------------------------------------------------------------- helpers
def git_commit(root: Path) -> str:
    """Git commit of the code, if the program runs from a git checkout."""
    try:
        out = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                             timeout=5)
        if out.returncode == 0:
            dirty = subprocess.run(["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
                                   capture_output=True, text=True, timeout=5).stdout.strip()
            return out.stdout.strip() + (" (s neuloženými změnami)" if dirty else "")
    except (OSError, subprocess.SubprocessError):
        pass
    return "není k dispozici (přenosná verze bez gitu)"


def sha256(path: Path) -> str:
    """SHA-256 of a file (proves which exact data file was analysed)."""
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def libraries() -> dict[str, str]:
    out = {}
    for name in RECORDED_LIBRARIES + ("matplotlib",):
        try:
            out[name] = package_version(name)
        except PackageNotFoundError:
            out[name] = "not installed"
    return out


def cell_value(v):
    """Excel value: NaN/None -> empty (missing, not zero); bool -> ano/ne."""
    if v is None:
        return None
    if isinstance(v, (bool, np.bool_)):
        return "ano" if v else "ne"
    if isinstance(v, (float, np.floating)):
        return float(v) if math.isfinite(v) else None
    if isinstance(v, (np.integer,)):
        return int(v)
    return v


def write_table(wb: Workbook, title: str, headers: list[str], rows: list[list], note: str = "",
                formats: dict[int, str] | None = None) -> None:
    """A sheet with a bold header row; numbers stored at full precision."""
    ws = wb.create_sheet(title)
    start = 1
    if note:
        ws.cell(row=1, column=1, value=note).font = Font(italic=True)
        start = 3
    for j, h in enumerate(headers, start=1):
        c = ws.cell(row=start, column=j, value=h)
        c.font = HEADER_FONT
        c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.column_dimensions[c.column_letter].width = min(max(10, len(h) + 2), 40)
    for i, row in enumerate(rows, start=start + 1):
        for j, v in enumerate(row, start=1):
            c = ws.cell(row=i, column=j)
            value = cell_value(v)
            if isinstance(value, str):
                safe_text(c, value)
            else:
                c.value = value
            if formats and j in formats and isinstance(value, float):
                c.number_format = formats[j]
    ws.freeze_panes = ws.cell(row=start + 1, column=1)


def f4(x) -> str:
    return f"{x:.4f}" if isinstance(x, (int, float)) and math.isfinite(x) else "–"


# ---------------------------------------------------------------- main entry
def write_results(res, out_dir: Path, input_path: Path, root: Path, started: datetime) -> dict:
    """Write every output; returns the reproducibility record (also saved as JSON)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    P = res.inputs.params
    footer = f"{APP_NAME} {__version__} · {TOOL_NAME} · {started.isoformat(timespec='seconds')}"
    fw = F.FigureWriter(out_dir / "obrazky", footer, P.save_svg)

    # ---- Figures ----
    drift_figs = {n: F.drift_run(fw, res, n) for n in res.names if n != res.reference}
    F.drift_overview(fw, res)
    F.is_vs_date(fw, res)
    F.landmarks_vs_date(fw, res)
    F.loo_residuals(fw, res)
    F.model_comparison(fw, res)
    if res.similarity_rows:
        F.similarity_histograms(fw, res)
        F.similarity_scatter(fw, res, "delta_rt", "ΔRT bez korekce [min]", "shoda_vs_drt",
                             "Shoda spekter a posun RT bez korekce")
        F.similarity_scatter(fw, res, "delta_rt_corr_C", "ΔRT po korekci modelem C [min]", "shoda_vs_drt_korigovane",
                             "Shoda spekter a posun RT po korekci (model C)")
        F.similarity_scatter(fw, res, "sample_snr", "S/N píku ve vzorku (log)", "shoda_vs_sn",
                             "Shoda spekter a poměr signál/šum", log_x=True)
        F.similarity_scatter(fw, res, "sample_area", "plocha píku ve vzorku [counts·s] (log)", "shoda_vs_plocha",
                             "Shoda spekter a plocha píku", log_x=True)
    F.order_sensitivity(fw, res)
    mirrors = {}
    for i, pair in enumerate(mirror_selection(res, P.max_mirror_plots), start=1):
        mirrors[id(pair)] = F.mirror_plot(fw, res, pair, i)

    # ---- Workbook ----
    hashes = {r.name: sha256(Path(r.path)) for r in res.inputs.runs if r.use and r.name in res.names}
    record = reproducibility(res, input_path, root, started, hashes)
    wb = build_workbook(res, record)
    wb.save(out_dir / "diagnostika_vysledky.xlsx")

    # ---- Report and reproducibility record ----
    (out_dir / "zprava.html").write_text(build_html(res, record, fw.saved, drift_figs), encoding="utf-8")
    (out_dir / "reprodukovatelnost.json").write_text(
        json.dumps(_json_safe(record), ensure_ascii=False, indent=2, default=str, allow_nan=False), encoding="utf-8")
    record["decision_rows"] = decision_rows(res, mirrors, drift_figs)
    return record


def _json_safe(value):
    """NaN/inf -> null, so the record is strict JSON (missing is not a number)."""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


# ---------------------------------------------------------------- selections
def mirror_selection(res, limit: int) -> list[Pair]:
    """Pairs worth looking at, most doubtful first: IS problems, uncertain, order
    conflicts, suspects, lowest-similarity used landmarks, manual-integration pairs."""
    picked: list[Pair] = []
    for n, r in res.is_results.items():
        if r.status not in USED_FOR_DRIFT:
            if r.pair is not None:
                picked.append(r.pair)
            elif r.candidates:
                peak, sim = r.candidates[0]
                picked.append(Pair(n, "is", res.ref_is, peak, peak.rt, sim, "missing", reason="nejlepší kandidát IS"))
    every = [p for lr in res.landmarks.values() for p in lr.pairs]
    picked += [p for p in every if p.status == "uncertain"]
    picked += [p for p in every if p.status == "order_conflict"]
    picked += [p for p in every if p.status in USED_FOR_DRIFT and p.suspect]
    used = sorted((p for p in every if p.status in USED_FOR_DRIFT and not p.suspect), key=lambda p: p.similarity)
    picked += used[:5]
    picked += sorted(res.manual_pairs, key=lambda p: p.similarity if math.isfinite(p.similarity) else -1)[:5]
    seen, out = set(), []
    for p in picked:
        if id(p) not in seen:
            seen.add(id(p))
            out.append(p)
    return out[:limit]


def decision_rows(res, mirrors: dict, drift_figs: dict) -> list[dict]:
    """Rows for the Rozhodnutí sheet: every IS result and every landmark pair worth deciding."""
    rows = []
    order = {"ambiguous": 0, "missing": 1, "uncertain": 2, "order_conflict": 3}
    for n, r in sorted(res.is_results.items(), key=lambda kv: order.get(kv[1].status, 5)):
        p = r.pair
        if p is None and r.candidates:
            peak, sim = r.candidates[0]
            p = Pair(n, "is", res.ref_is, peak, peak.rt, sim, r.status)
        rows.append({"key": decision_key(n, "is", res.ref_is), "run": n, "type": "IS", "ref_rt": res.ref_is.rt,
                     "sample_rt": p.sample_rt if p else None, "delta_rt": p.delta_rt if p else None,
                     "similarity": p.similarity if p else None, "snr": p.sample.snr if p and p.sample else None,
                     "status": IS_STATUS_LABELS.get(r.status, r.status), "reason": r.reason,
                     "figure": mirrors.get(id(r.pair)) or drift_figs.get(n)})
    pairs = [p for lr in res.landmarks.values() for p in lr.pairs
             if p.status in ("accepted", "uncertain", "order_conflict", "manual", "corrected", "rejected", "non_match")]
    rank = lambda p: (0 if p.status in ("uncertain", "order_conflict") else 1 if p.suspect else 2)  # noqa: E731
    for p in sorted(pairs, key=lambda p: (rank(p), p.run, p.ref.rt)):
        status = STATUS_LABELS[p.status] + (", podezřelý" if p.suspect else "")
        rows.append({"key": p.key, "run": p.run, "type": "orientační bod", "ref_rt": p.ref.rt, "sample_rt": p.sample_rt,
                     "delta_rt": p.delta_rt, "similarity": p.similarity, "snr": p.sample.snr if p.sample else None,
                     "status": status, "reason": p.reason, "figure": mirrors.get(id(p)) or drift_figs.get(p.run)})
    return rows


# ---------------------------------------------------------------- reproducibility
def reproducibility(res, input_path: Path, root: Path, started: datetime, hashes: dict) -> dict:
    inp = res.inputs
    return {
        "program": APP_NAME, "version": __version__, "tool": TOOL_NAME, "git_commit": git_commit(root),
        "analysis_time": started.isoformat(timespec="seconds"), "python": platform.python_version(),
        "libraries": libraries(), "input_workbook": str(input_path),
        "input_workbook_sha256": sha256(input_path) if input_path.exists() else None,
        "files": [{"run": r.name, "path": r.path, "sha256": hashes.get(r.name), "date": r.measured,
                   "batch": r.batch, "sample": r.sample, "treatment": r.treatment, "used": r.name in res.names}
                  for r in inp.runs],
        "reference": res.reference, "reference_source": "uživatel" if res.reference_source == "user" else "návrh programu",
        "reference_ranking": res.reference_ranking,
        "internal_standard": {"name": inp.is_name, "approx_rt": inp.is_rt,
                              "reference_rt": res.ref_is.rt if res.ref_is else None},
        "analysis_params": inp.analysis_params.to_dict(), "diagnostic_params": inp.params.to_dict(),
        "random_seed": inp.params.random_seed,
        "condition_seeds": {c.name: c.seed for c in res.order.conditions if c.seed},
        "decisions": [{"key": d.key, "action": ACTION_LABELS[d.action], "proposed_rt": d.proposed_rt, "corrected_rt": d.corrected_rt,
                       "note": d.note, "date": d.date} for d in inp.decisions.values()],
        "landmark_criteria": {k: getattr(inp.params, k) for k in (
            "lm_search_min", "lm_min_snr", "lm_min_similarity", "lm_min_margin", "lm_self_similarity")},
        "warnings": res.warnings,
    }


# ---------------------------------------------------------------- workbook
def build_workbook(res, record: dict) -> Workbook:
    wb = Workbook()
    wb.remove(wb.active)
    P = res.inputs.params
    rt4, sim3 = "0.0000", "0.000"

    # ---- Souhrn ----
    rows = []
    for n in res.names:
        if n == res.reference:
            continue
        used = res.landmarks[n].used()
        d = np.array([p.delta_rt for p in used])
        isr = res.is_results.get(n)
        best = _best_model(res.models[n])
        rows.append([n, len(used), float(np.median(d)) if d.size else None, float(d.min()) if d.size else None,
                     float(d.max()) if d.size else None, IS_STATUS_LABELS.get(isr.status, isr.status) if isr else "bez IS",
                     isr.pair.delta_rt if isr and isr.pair else None, res.models[n].common_points, best])
    write_table(wb, "Souhrn", ["Záznam", "Použité orientační body", "Medián ΔRT [min]", "Min ΔRT [min]",
                               "Max ΔRT [min]", "Vnitřní standard", "ΔRT IS [min]", "Společné validační body",
                               "Nejmenší chyba na společných bodech (model)"], rows,
                note=f"Reference: {res.reference} ({record['reference_source']}). ΔRT = RT vzorku − RT reference.",
                formats={3: rt4, 4: rt4, 5: rt4, 7: rt4})

    # ---- Vstupy a parametry ----
    ws = wb.create_sheet("Vstupy a parametry")
    info = [("Program", APP_NAME), ("Verze", __version__), ("Nástroj", TOOL_NAME), ("Git commit", record["git_commit"]),
            ("Čas analýzy", record["analysis_time"]), ("Python", record["python"]),
            ("Vstupní sešit", record["input_workbook"]), ("SHA-256 vstupního sešitu", record["input_workbook_sha256"]),
            ("Reference", f"{res.reference} ({record['reference_source']})"),
            ("Vnitřní standard", f"{res.inputs.is_name or '–'}; RT v referenci "
                                 f"{f4(res.ref_is.rt) if res.ref_is else 'nezadáno / nenalezeno'}"),
            ("Seed", P.random_seed)]
    info += [(f"Knihovna {k}", v) for k, v in record["libraries"].items()]
    for r, (k, v) in enumerate(info, start=1):
        ws.cell(row=r, column=1, value=k).font = HEADER_FONT
        safe_text(ws.cell(row=r, column=2), str(v))
    r0 = len(info) + 2
    for j, h in enumerate(["Soubor", "Cesta", "SHA-256", "Datum", "Série", "Vzorek", "Ošetření", "Použit"], start=1):
        ws.cell(row=r0, column=j, value=h).font = HEADER_FONT
    for i, f in enumerate(record["files"], start=r0 + 1):
        for j, v in enumerate([f["run"], f["path"], f["sha256"], f["date"], f["batch"], f["sample"], f["treatment"],
                               f["used"]], start=1):
            safe_text(ws.cell(row=i, column=j), cell_value(v) if not hasattr(v, "isoformat") else v)
    r1 = r0 + len(record["files"]) + 2
    for j, h in enumerate(["Klíč", "Parametr", "Hodnota", "Jednotka", "Stav"], start=1):
        ws.cell(row=r1, column=j, value=h).font = HEADER_FONT
    rr = r1 + 1
    ap = res.inputs.analysis_params
    for pinfo in PARAMETERS:
        if pinfo.stage == "pipeline":
            for j, v in enumerate([pinfo.key, pinfo.label, str(getattr(ap, pinfo.key)), pinfo.unit,
                                   "existující (hlavní aplikace)"], start=1):
                safe_text(ws.cell(row=rr, column=j), v)
            rr += 1
    for pinfo in DIAG_PARAMETERS:
        for j, v in enumerate([pinfo.key, pinfo.label, str(getattr(P, pinfo.key)), pinfo.unit, pinfo.status], start=1):
            safe_text(ws.cell(row=rr, column=j), v)
        rr += 1
    for col, w in zip("ABCDEFGH", (34, 50, 66, 12, 12, 14, 14, 8)):
        ws.column_dimensions[col].width = w

    # ---- Vnitřní standard ----
    rows = []
    for n, r in res.is_results.items():
        p = r.pair
        rows.append([n, IS_STATUS_LABELS.get(r.status, r.status), res.ref_is.rt, p.sample_rt if p else None,
                     p.delta_rt if p else None, p.similarity if p else None, r.candidates[1][1] if len(r.candidates) > 1
                     else None, len(r.candidates), p.sample.snr if p and p.sample else None,
                     p.sample.area if p and p.sample else None, r.reason])
    write_table(wb, "Vnitřní standard", ["Záznam", "Stav", "RT reference [min]", "RT vzorku [min]", "ΔRT [min]",
                                         "Shoda spektra", "Shoda 2. kandidáta", "Kandidátů v okně", "S/N",
                                         "Plocha [counts·s]", "Důvod"], rows,
                note="Kandidáti = píky v okně hledání. IS se nepřijme automaticky bez dostatečného náskoku shody.",
                formats={3: rt4, 4: rt4, 5: rt4, 6: sim3, 7: sim3})

    # ---- Landmarks ----
    head = ["Záznam", "RT reference [min]", "RT vzorku [min]", "ΔRT [min]", "Shoda spektra", "Shoda konkurenta",
            "Stav", "Podezřelý", "Je IS", "S/N reference", "S/N vzorku", "Plocha vzorku [counts·s]",
            "Shoda náběh/sestup", "Rozptyl vrcholů iontů [skeny]", "Údolí k sousedovi", "Důvod", "Rozhodnutí"]

    def pair_row(p: Pair) -> list:
        s = p.sample
        return [p.run, p.ref.rt, p.sample_rt, p.delta_rt, p.similarity, p.competitor_similarity,
                STATUS_LABELS.get(p.status, p.status), p.suspect, p.is_internal_standard, p.ref.snr,
                s.snr if s else None, s.area if s else None, s.front_tail_similarity if s else None,
                s.ion_apex_spread if s else None, s.valley_ratio if s else None, p.reason,
                f"{ACTION_LABELS[p.decision.action]} ({p.decision.date})" if p.decision else None]
    every = [p for lr in res.landmarks.values() for p in lr.pairs]
    fmts = {2: rt4, 3: rt4, 4: rt4, 5: sim3, 6: sim3, 13: sim3}
    write_table(wb, "Orientační body", head, [pair_row(p) for p in every if p.status in USED_FOR_DRIFT],
                note="Použité pro odhad posunu. Jde o předpokládanou korespondenci píků, ne o identifikaci látky.",
                formats=fmts)
    hidden = sum(lr.n_failed_hidden for lr in res.landmarks.values())
    write_table(wb, "Nejisté a zamítnuté", head, [pair_row(p) for p in every if p.status not in USED_FOR_DRIFT],
                note=f"Jen „potvrzená neshoda“ znamená různé látky; ostatní stavy jen nedostatek důkazů. "
                     f"Navíc {hidden} dvojic se shodou < {P.pair_similarity_low:g} jen započítáno (neuvedeno).",
                formats=fmts)
    write_table(wb, "Reference – způsobilost", ["RT reference [min]", "S/N", "Způsobilý orientační bod", "Důvod"],
                [[e.peak.rt, e.peak.snr, e.eligible, e.reason] for e in res.eligibility], formats={1: rt4})

    # ---- Models ----
    rows = []
    for n, rm in res.models.items():
        for row in rm.summary:
            m = rm.models[row["model"]]
            c, s, o = row.get("common", {}), row.get("specific", {}), row.get("own_points", {})
            brackets = [c.get(f"within_{b:g}") for b in P.rt_error_brackets]
            rows.append([n, MODEL_NAMES[row["model"]], row["supported"], row["reason"], row["n_landmarks"],
                         rm.span_pct, rm.max_gap_pct, m.shift if row["model"] in "BC" else None,
                         m.intercept if row["model"] == "D" else None, m.slope if row["model"] == "D" else None,
                         m.slope_ols if row["model"] == "D" else None,
                         c.get("n"), c.get("mean_abs"), c.get("median_abs"), c.get("rmse"), c.get("max_abs"),
                         *brackets, s.get("n"), s.get("mean_abs"), s.get("rmse"), row.get("coverage_pct"),
                         row.get("n_extrapolated"), o.get("mean_abs")])
    write_table(wb, "Modely korekce",
                ["Záznam", "Model", "Podporován", "Důvod", "Orientačních bodů", "Rozpětí bodů [% RT]",
                 "Max. mezera [% RT]", "Posun [min]", "D: a [min]", "D: b [-]", "D: b (OLS) [-]",
                 "Společné body n", "Společné: průměr |e| [min]", "Společné: medián |e| [min]",
                 "Společné: RMSE [min]", "Společné: max |e| [min]",
                 *[f"Společné: |e| ≤ {b:g} min" for b in P.rt_error_brackets],
                 "Vlastní body modelu n", "Vlastní: průměr |e| [min]", "Vlastní: RMSE [min]", "Pokrytí [%]",
                 "Extrapolováno", "Chyba na kalibračních bodech (NEpoužívat k porovnání) [min]"], rows,
                note="Chyby e = f(RT vzorku) − RT reference po vynechání bodu (leave-one-out). Společné body = body, "
                     "které predikují všechny podporované modely bez extrapolace; porovnávejte modely na nich.")
    rows = [[n, r.model, r.ref_rt, r.sample_rt, r.error, r.extrapolated, r.common]
            for n, rm in res.models.items() for r in rm.residuals]
    write_table(wb, "Rezidua LOO", ["Záznam", "Model", "RT reference [min]", "RT vzorku [min]", "Chyba [min]",
                                    "Extrapolace", "Společný bod"], rows, formats={3: rt4, 4: rt4, 5: rt4})
    if res.external_validation:
        write_table(wb, "Nezávislá validace", ["Záznam", "Látka", "Model", "RT reference [min]", "RT vzorku [min]",
                                              "Chyba [min]", "Extrapolace", "Bod vynechán z modelu"],
                    [[r["run"], r["compound"], r["model"], r["ref_rt"], r["sample_rt"], r["error"], r["extrapolated"],
                      r["landmark_left_out"]] for r in res.external_validation],
                    note="Body z ruční integrace (nevybrané tímto nástrojem). Je-li týž pík i orientačním bodem, "
                         "model je odhadnut bez něj (jinak by model E měl na tomto bodě nulovou chybu); pak může "
                         "stát na menším počtu bodů než minimum modelu (stejně jako leave-one-out).")

    # ---- Similarity ----
    keys = ["run", "category", "independent", "status", "ref_rt", "sample_rt", "delta_rt", "delta_rt_corr_C",
            "delta_rt_corr_D", "delta_rt_corr_E", "similarity", "sample_snr", "sample_area", "low_snr",
            "front_tail_similarity", "ion_apex_spread", "valley_ratio", "possible_coelution", "used_for_drift", "reason"]
    write_table(wb, "Shoda spekter",
                ["Záznam", "Kategorie", "Nezávislý výběr", "Stav", "RT reference [min]", "RT vzorku [min]",
                 "ΔRT [min]", "ΔRT po C [min]", "ΔRT po D [min]", "ΔRT po E [min]", "Shoda spektra", "S/N vzorku",
                 "Plocha vzorku", "Nízké S/N", "Shoda náběh/sestup", "Rozptyl vrcholů iontů", "Údolí",
                 "Možná koeluce", "Použit pro korekci", "Důvod"],
                [[r[k] for k in keys] for r in res.similarity_rows],
                note="„Nezávislý výběr“ = dvojice nevybraná podle shody spekter. Jen ty popisují shodu skutečně "
                     "odpovídajících si píků bez kruhového argumentu. ΔRT po korekci u bodů použitých pro korekci je "
                     "kruhové (model jimi prochází).", formats={5: rt4, 6: rt4, 7: rt4, 11: sim3})
    write_table(wb, "Shoda – souhrn", ["Kategorie", "Nezávislý výběr", "n", "Medián", "10. percentil", "Minimum"],
                similarity_summary(res))

    # ---- Order sensitivity ----
    write_table(wb, "Citlivost na pořadí", ["Podmínka", "Kategorie", "Seed", "Počet skupin", "ARI",
                                            "Píků se změněnými sousedy", "Spojené výchozí skupiny", "Poznámka"],
                [[c.name, c.category, c.seed, c.n_groups, c.ari, c.n_changed,
                  "; ".join("+".join(str(g + 1) for g in j) for j in c.joined[:20]), c.note]
                 for c in res.order.conditions],
                note=f"Výchozí běh: {len(res.order.baseline.groups)} skupin. ARI 1 = stejné členství ve skupinách.")
    write_table(wb, "Nestabilní píky", ["Pík", "Záznam", "RT [min]", "Výška", "Počet podmínek se změnou", "Podle kategorie"],
                [[r["peak"], r["run"], r["rt"], r["height"], r["n_conditions"], r["categories"]]
                 for r in res.order.unstable], formats={3: rt4})
    g_keys = ["group", "n_runs", "rt_min", "rt_max", "rt_mean", "rt_range", "rt_sd", "exceeds_tolerance", "sim_min",
              "sim_median", "reference_peak", "co2_noise", "members"]
    write_table(wb, "Skupiny zarovnání", ["Skupina", "Záznamů", "Min RT [min]", "Max RT [min]", "Průměr RT [min]",
                                          "Rozpětí RT [min]", "SD RT [min]", "Rozpětí > tolerance", "Min. shoda",
                                          "Medián shody", "Referenční pík", "Šum CO₂ (v produkci vyřazen)", "Členové"],
                [[r[k] for k in g_keys] for r in res.order.group_stats],
                note=f"Výchozí běh stávajícího zarovnání (tolerance ±{res.inputs.analysis_params.rt_tolerance_min:g} min). "
                     "Překročení tolerance je pozorování, ne automaticky chyba: algoritmus porovnává s průběžným "
                     "průměrem skupiny, takže rozpětí až asi 2× tolerance je u něj očekávatelné.",
                formats={3: rt4, 4: rt4, 5: rt4, 6: rt4, 7: rt4})
    write_table(wb, "Rozdělené skupiny", ["Skupina A", "Skupina B", "RT A [min]", "RT B [min]", "ΔRT [min]",
                                          "Shoda spekter", "Záznamů A", "Záznamů B", "Zablokováno"],
                [[r["group_a"], r["group_b"], r["rt_a"], r["rt_b"], r["delta_rt"], r["similarity"], r["n_runs_a"],
                  r["n_runs_b"], r["blocked_by"]] for r in res.order.split_pairs],
                note="Dvojice skupin bez společného záznamu, které mohou být jedna látka rozdělená prahem.")

    # ---- Warnings, methods ----
    write_table(wb, "Varování a omezení", ["Text"], [[w] for w in res.warnings + LIMITATIONS])
    write_table(wb, "Metody a citace", ["Krok", "Metoda", "Implementace", "Status / citace"],
                [list(m) for m in DIAG_METHODS] + [[""] * 4] + [list(m) for m in methods_table(res.inputs.analysis_params)])
    return wb


LIMITATIONS = [
    "Korespondence píků je předpokládaná, nejde o identifikaci látek.",
    "Všechny prahy nástroje jsou provizorní výchozí hodnoty, ne ověřené vědecké konstanty.",
    "Orientační body jsou čisté píky s vysokým S/N; posun koeluujících nebo malých píků může být jiný.",
    "Shoda spekter automatických bodů je kruhová (vybrány podle shody).",
    "Syntetické testy ověřují výpočty, ne analytickou validitu.",
    "Ruční integrace je nezávislý důkaz, ne jediná objektivní pravda; pokud vznikla s pomocí automatického "
    "zarovnání, není nezávislá na shodě spekter úplně.",
    "Ručně potvrzené návrhy programu se počítají mezi kruhové (vybrané podle shody); nezávislé jsou jen ručně "
    "zadaná RT a ruční integrace.",
]


def _best_model(rm) -> str:
    rows = [r for r in rm.summary if r["supported"] and r["common"]["n"] > 0]
    if not rows:
        return "–"
    best = min(rows, key=lambda r: r["common"]["mean_abs"])
    return best["model"]


def similarity_summary(res) -> list[list]:
    cats: dict = {}
    for r in res.similarity_rows:
        if math.isfinite(r["similarity"]):
            cats.setdefault((r["category"], r["independent"]), []).append(r["similarity"])
    return [[c, ind, len(v), float(np.median(v)), float(np.percentile(v, 10)), float(min(v))]
            for (c, ind), v in sorted(cats.items())]


# ---------------------------------------------------------------- HTML report
def build_html(res, record: dict, figs: list[tuple[str, str]], drift_figs: dict) -> str:
    """Report: measured observations first, then interpretation and recommendations."""
    P, A = res.inputs.params, res.inputs.analysis_params
    others = [n for n in res.names if n != res.reference]
    med = {n: float(np.median([p.delta_rt for p in res.landmarks[n].used()])) for n in others if res.landmarks[n].used()}
    abs_med = [abs(v) for v in med.values()]
    scan_min = float(np.median(np.diff(res.det.runs[res.reference].run.rt_min)))
    is_counts: dict = {}
    for r in res.is_results.values():
        label = IS_STATUS_LABELS.get(r.status, r.status)
        is_counts[label] = is_counts.get(label, 0) + 1
    best = {}
    for n, rm in res.models.items():
        b = _best_model(rm)
        best[b] = best.get(b, 0) + 1
    n_common = [rm.common_points for rm in res.models.values()]
    cats = {}
    for c in res.order.conditions:
        cats.setdefault(c.category, []).append(c)
    exceed = sum(1 for g in res.order.group_stats if g["exceeds_tolerance"])

    def li(items):
        return "<ul>" + "".join(f"<li>{x}</li>" for x in items) + "</ul>"
    e = html.escape

    obs = [
        f"Analyzováno {len(res.names)} záznamů; reference <b>{e(res.reference)}</b> ({e(record['reference_source'])}).",
        f"Medián posunu RT (medián ΔRT použitých bodů v záznamu): |ΔRT| od {f4(min(abs_med) if abs_med else math.nan)} "
        f"do {f4(max(abs_med) if abs_med else math.nan)} min; {sum(v > A.rt_tolerance_min for v in abs_med)} z "
        f"{len(abs_med)} záznamů nad toleranci zarovnání {A.rt_tolerance_min:g} min.",
        "Vnitřní standard: " + (", ".join(f"{k}: {v}" for k, v in is_counts.items()) if is_counts else "nezadán."),
        "Model s nejmenší průměrnou chybou na společných bodech (počet záznamů): " +
        ", ".join(f"{e(MODEL_NAMES.get(k, k))}: {v}" for k, v in sorted(best.items())) +
        (f" (společných validačních bodů na záznam: medián {int(np.median(n_common))}, min. {min(n_common)})"
         if n_common else "") +
        f". Interval mezi skeny je {scan_min:.4f} min; menší rozdíly jsou na hranici rozlišení dat.",
        "Stávající zarovnání, nejmenší ARI podle kategorie: " +
        "; ".join(f"{e(k)}: {min((c.ari for c in v if math.isfinite(c.ari)), default=math.nan):.3f} "
                  f"(max. {max(c.n_changed for c in v)} píků se změněnými sousedy)" for k, v in cats.items()),
        f"Výchozí zarovnání: {len(res.order.baseline.groups)} skupin, {exceed} s rozpětím RT nad tolerancí, "
        f"{len(res.order.split_pairs)} dvojic skupin, které mohou být jedna rozdělená látka.",
    ]
    sim_rows = similarity_summary(res)
    sim_table = "<table><tr><th>Kategorie</th><th>Nezávislý výběr</th><th>n</th><th>Medián</th>" \
                "<th>10. percentil</th><th>Min.</th></tr>" + "".join(
                    f"<tr><td>{e(c)}</td><td>{'ano' if i else 'ne'}</td><td>{n}</td><td>{m:.3f}</td><td>{p:.3f}</td>"
                    f"<td>{mn:.3f}</td></tr>" for c, i, n, m, p, mn in sim_rows) + "</table>"

    interp = []
    if cats.get("pořadí souborů") and all(c.n_changed == 0 for c in cats["pořadí souborů"]):
        interp.append("Pořadí souborů seskupení nemění (očekávané: algoritmus řadí píky podle výšky).")
    for k in ("výšky po záznamech", "výšky po píkách", "výšky po ošetření a látce"):
        if any(c.n_changed for c in cats.get(k, [])):
            interp.append(f"Seskupení se mění se změnou výšek ({e(k)}): výsledek stávajícího zarovnání závisí na "
                          "koncentracích, tedy i na ošetření.")
    if any(c.n_groups < len(res.order.baseline.groups) for c in cats.get("korekce RT", [])):
        interp.append("Po diagnostické korekci RT vzniká méně skupin: část rozdělení je pravděpodobně způsobena posunem RT. "
                      "Ověřte spojené skupiny (list Citlivost na pořadí) – spojení může být i chybné.")
    interp.append("Rozdíly mezi modely posuzujte na společných bodech a s ohledem na počet a rozložení bodů; "
                  "složitější model není lepší jen proto, že lépe prochází svými kalibračními body.")
    recs = ["Zkontrolujte list Rozhodnutí ve vstupním sešitu (nejisté IS a body jsou nahoře) a spusťte znovu.",
            "Zopakujte analýzu s referencí z jiné série a porovnejte závěry.",
            "Vyhodnoťte na nezávislé sérii dat (rozhodnutí D7) před změnou hlavního algoritmu.",
            "Změny hlavního zarovnání navrhovat až po posouzení těchto výsledků (Stage 5)."]
    warn = li([e(w) for w in res.warnings]) if res.warnings else "<p>Žádná.</p>"
    gallery = "".join(f"<figure><img src='obrazky/{e(f)}' alt='{e(c)}'><figcaption>{e(c)}</figcaption></figure>"
                      for f, c in figs if not f.startswith(("drift_", "spektra_")) or f == "drift_prehled.png")
    per_run = "".join(f"<figure><img src='obrazky/{e(f)}' alt='posun {e(n)}'><figcaption>{e(n)}</figcaption></figure>"
                      for n, f in drift_figs.items())
    spectra = "".join(f"<figure><img src='obrazky/{e(f)}' alt='{e(c)}'><figcaption>{e(c)}</figcaption></figure>"
                      for f, c in figs if f.startswith("spektra_"))
    return f"""<!DOCTYPE html><html lang="cs"><head><meta charset="utf-8"><title>{e(TOOL_NAME)}</title>
<meta name="viewport" content="width=device-width">
<style>body{{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;color:#191919}}
h1{{font-size:26px}}h2{{margin-top:32px;border-bottom:1px solid #ddd}}figure{{margin:16px 0}}img{{max-width:100%}}
figcaption{{color:#666;font-size:13px}}table{{border-collapse:collapse;font-size:13px}}td,th{{border:1px solid #ddd;padding:3px 8px;text-align:left}}
.meta{{color:#666;font-size:13px}}</style></head><body>
<h1>{e(TOOL_NAME)}</h1>
<p class="meta">{e(APP_NAME)} {e(__version__)} · commit {e(record['git_commit'])} · {e(record['analysis_time'])}</p>
<h2>1. Naměřená pozorování</h2>{li(obs)}
<h3>Shoda spekter podle kategorie</h3>{sim_table}
<p class="meta">Kategorie vybrané podle shody (automatické body, automaticky přijatý IS) nepopisují shodu všech skutečně
odpovídajících si píků. Shoda spekter není pravděpodobnost identity látky.</p>
<h2>2. Interpretace (k posouzení analytikem)</h2>{li([e(x) for x in interp])}
<h2>3. Doporučené další kroky</h2>{li([e(x) for x in recs])}
<h2>4. Varování a omezení dat</h2>{warn}{li([e(x) for x in LIMITATIONS])}
<h2>5. Obrázky</h2>{gallery}
<h2>6. Posun RT po záznamech</h2>{per_run}
<h2>7. Zrcadlová spektra vybraných dvojic</h2>{spectra or '<p>Žádná.</p>'}
<p class="meta">Všechna čísla jsou v sešitu diagnostika_vysledky.xlsx; parametry, otisky souborů a rozhodnutí
v reprodukovatelnost.json.</p></body></html>"""
