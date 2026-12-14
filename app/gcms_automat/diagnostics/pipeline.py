"""The whole diagnostic analysis: from loaded runs to a Results object (no file output)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from ..analysis.cdf import Run
from ..analysis.params import AnalysisParams
from .drift_models import MODELS, RunModels, evaluate_run
from .matching import (STATUS_LABELS, USED_FOR_DRIFT, Decision, ISResult, LandmarkResult, ManualRecord, Pair,
                       ReferenceEligibility, find_reference_is, locate_is, manual_integration_pairs,
                       match_landmarks, reference_eligibility)
from .order_sensitivity import OrderResult, run_order_sensitivity
from .params import DiagnosticParams
from .peaks import Detector, DPeak, suggest_reference


@dataclass
class RunInfo:
    """One row of the input workbook's file sheet."""

    name: str                      # file name without extension (= run name)
    path: str
    use: bool = True
    is_reference: bool = False
    measured: date | None = None
    batch: str = ""
    sample: str = ""
    treatment: str = ""
    note: str = ""


@dataclass
class Inputs:
    """Everything read from the input workbook."""

    runs: list[RunInfo]
    is_name: str = ""
    is_rt: float = math.nan
    analysis_params: AnalysisParams = field(default_factory=AnalysisParams)
    params: DiagnosticParams = field(default_factory=DiagnosticParams)
    decisions: dict[str, Decision] = field(default_factory=dict)
    manual: list[ManualRecord] = field(default_factory=list)
    rejected_params: list[str] = field(default_factory=list)


@dataclass
class Results:
    inputs: Inputs
    det: Detector
    names: list[str]
    reference: str
    reference_source: str                       # "user" | "suggested"
    reference_ranking: list[tuple[str, float]]
    rt_range: tuple[float, float]
    ref_is: DPeak | None
    is_results: dict[str, ISResult]
    eligibility: list[ReferenceEligibility]
    landmarks: dict[str, LandmarkResult]
    models: dict[str, RunModels]
    manual_pairs: list[Pair]
    external_validation: list[dict]
    similarity_rows: list[dict]
    order: OrderResult
    warnings: list[str]


def analyse(inputs: Inputs, runs: list[Run], progress=print) -> Results:
    """Run every diagnostic step on the loaded runs (Section 5 of the design)."""
    P, A = inputs.params, inputs.analysis_params
    warnings: list[str] = [f"Neplatná hodnota parametru, použita výchozí: {r}" for r in inputs.rejected_params]

    progress("Hledám píky (stejné funkce a parametry jako hlavní aplikace)…")
    det = Detector(runs, A, P.purity_ion_count, P.purity_ion_min_pct)
    names = [r.name for r in runs]

    # ---- Reference chromatogram: the analyst's choice, else the suggestion (D5) ----
    ranking = suggest_reference(det, names)
    marked = [r.name for r in inputs.runs if r.is_reference and r.name in names]
    if len(marked) > 1:
        warnings.append(f"Označeno více referencí ({', '.join(marked)}), použita první.")
    reference, source = (marked[0], "user") if marked else (ranking[0][0], "suggested")
    if source == "suggested":
        warnings.append(f"Reference nebyla označena: použit navržený záznam {reference} "
                        "(nejvyšší součet výšek píků). Potvrďte ji v listu Soubory.")
    ref_peaks = det.runs[reference].peaks
    usable = [p.rt for p in ref_peaks if not p.is_co2]
    rt_range = (min(usable), max(usable)) if usable else (A.rt_min, A.rt_max)
    others = [n for n in names if n != reference]

    # ---- Internal standard ----
    ref_is, is_results = None, {}
    if math.isfinite(inputs.is_rt):
        ref_is = find_reference_is(ref_peaks, inputs.is_rt, P)
        if ref_is is None:
            warnings.append(f"Vnitřní standard: v referenci není pík do ±{P.is_snap_min:g} min od "
                            f"{inputs.is_rt:g} min. Analýza běží bez IS.")
        else:
            progress(f"Vnitřní standard: {ref_is.rt:.3f} min v referenci, hledám v ostatních záznamech…")
            for n in others:
                is_results[n] = locate_is(det, ref_is, n, P, inputs.decisions.get(f"{n}|IS"))

    # ---- Landmarks ----
    progress("Páruji orientační body s referencí…")
    eligibility = reference_eligibility(det, ref_peaks, P)
    landmarks = {}
    for n in others:
        lr = match_landmarks(det, eligibility, n, P, inputs.decisions)
        for pair in lr.pairs:
            pair.is_internal_standard = ref_is is not None and pair.ref is ref_is
        landmarks[n] = lr
        warnings.extend(lr.warnings)

    # ---- Correction models ----
    progress("Porovnávám modely korekce RT (A–E)…")
    models = {}
    for n in others:
        used = landmarks[n].used()
        ts = np.array([p.sample_rt for p in used])
        tr = np.array([p.ref.rt for p in used])
        is_mask = np.array([p.is_internal_standard for p in used], dtype=bool)
        isr = is_results.get(n)
        is_delta = isr.pair.delta_rt if isr is not None and isr.pair is not None and \
            isr.status in USED_FOR_DRIFT else math.nan
        models[n] = evaluate_run(n, ts, tr, is_mask, is_delta, rt_range, P)
        if len(used) < P.model_c_min_landmarks:
            warnings.append(f"{n}: jen {len(used)} použitelných orientačních bodů – drift nelze spolehlivě odhadnout.")

    # ---- Independent evidence: the analyst's manual integration (D2) ----
    manual_pairs, notes = manual_integration_pairs(det, reference, inputs.manual, P)
    warnings.extend(notes)
    external = external_validation(manual_pairs, models)

    similarity_rows = build_similarity_rows(det, landmarks, is_results, manual_pairs, models, P)

    progress("Testuji citlivost stávajícího zarovnání (permutace, výšky, vynechání záznamů)…")
    treatments = {r.name: r.treatment for r in inputs.runs}
    corrections = {n: rm.models for n, rm in models.items()}
    order = run_order_sensitivity(det, names, A.rt_tolerance_min, A.min_similarity, P, treatments, corrections)

    return Results(inputs, det, names, reference, source, ranking, rt_range, ref_is, is_results, eligibility,
                   landmarks, models, manual_pairs, external, similarity_rows, order, warnings)


def external_validation(pairs: list[Pair], models: dict[str, RunModels]) -> list[dict]:
    """Errors of every fully fitted model on the analyst's manual-integration pairs.

    These points were not chosen by this tool, so they test the models independently
    of the landmark selection. e = f(t_s) - t_r [min]; extrapolated points flagged.
    """
    rows = []
    for p in pairs:
        rm = models.get(p.run)
        if rm is None:
            continue
        for m in MODELS:
            fitted = rm.models[m]
            if not fitted.supported:
                continue
            t = np.array([p.sample_rt])
            rows.append({"run": p.run, "compound": p.reason.removeprefix("ruční integrace: "), "model": m,
                         "ref_rt": p.ref.rt, "sample_rt": p.sample_rt,
                         "error": float(fitted.correct(t)[0] - p.ref.rt),
                         "extrapolated": bool(fitted.extrapolated(t)[0])})
    return rows


def possible_coelution(peak: DPeak | None, P: DiagnosticParams) -> bool | None:
    """True if any purity indicator crosses its limit; None if no indicator is available."""
    if peak is None:
        return None
    checks = []
    if math.isfinite(peak.front_tail_similarity):
        checks.append(peak.front_tail_similarity < P.purity_min_front_tail)
    if math.isfinite(peak.ion_apex_spread):
        checks.append(peak.ion_apex_spread > P.purity_max_ion_spread)
    if math.isfinite(peak.valley_ratio):
        checks.append(peak.valley_ratio > P.purity_max_valley)
    return any(checks) if checks else None


# Category of a pair for the similarity diagnostics, and whether it was selected
# independently of this tool's similarity criteria (only those can describe the
# similarity of genuine corresponding peaks without circularity).
def pair_category(p: Pair) -> tuple[str, bool]:
    if p.kind == "manual_integration":
        return "ruční integrace (nezávislá)", True
    if p.kind == "is":
        if p.status in ("manual", "corrected"):
            return "IS – ručně potvrzený", True
        if p.status == "accepted":
            return "IS – automaticky (vybrán podle shody)", False
        if p.status == "ambiguous":
            return "IS – nejednoznačný", False
        return "IS – konkurenční kandidát", False
    if p.status == "accepted":
        return "automatický orientační bod (vybrán podle shody)", False
    if p.status in ("manual", "corrected"):
        return "ručně potvrzená shoda", True
    return STATUS_LABELS[p.status], p.status == "non_match"


def build_similarity_rows(det: Detector, landmarks: dict[str, LandmarkResult], is_results: dict[str, ISResult],
                          manual_pairs: list[Pair], models: dict[str, RunModels], P: DiagnosticParams) -> list[dict]:
    """One row per pair with similarity, raw and corrected dRT, S/N, area and purity."""
    pairs: list[Pair] = [p for lr in landmarks.values() for p in lr.pairs] + list(manual_pairs)
    for run, isr in is_results.items():
        if isr.pair is not None:
            pairs.append(isr.pair)
        chosen = isr.pair.sample if isr.pair is not None else None
        for peak, sim in isr.candidates:
            if peak is not chosen and isr.pair is not None:
                pairs.append(Pair(run, "is", isr.pair.ref, peak, peak.rt, sim, "competing"))
    rows = []
    for p in pairs:
        category, independent = pair_category(p)
        rm = models.get(p.run)
        row = {"run": p.run, "kind": p.kind, "category": category, "independent": independent,
               "status": STATUS_LABELS.get(p.status, p.status), "reason": p.reason,
               "ref_rt": p.ref.rt, "sample_rt": p.sample_rt, "delta_rt": p.delta_rt, "similarity": p.similarity,
               "used_for_drift": p.kind == "landmark" and p.status in USED_FOR_DRIFT,
               "suspect": p.suspect, "ref_snr": p.ref.snr}
        for m in ("C", "D", "E"):
            fitted = rm.models[m] if rm is not None else None
            row[f"delta_rt_corr_{m}"] = float(fitted.correct(np.array([p.sample_rt]))[0] - p.ref.rt) \
                if fitted is not None and fitted.supported else math.nan
        s = p.sample
        row.update({
            "sample_snr": s.snr if s else math.nan, "sample_area": s.area if s else math.nan,
            "low_snr": (s.snr < P.lm_min_snr) if s else None,
            "front_tail_similarity": s.front_tail_similarity if s else math.nan,
            "ion_apex_spread": s.ion_apex_spread if s else math.nan,
            "valley_ratio": s.valley_ratio if s else math.nan,
            "possible_coelution": possible_coelution(s, P),
        })
        rows.append(row)
    return rows
