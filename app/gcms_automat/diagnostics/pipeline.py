"""The whole diagnostic analysis: from loaded runs to a Results object (no file output)."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date

import numpy as np

from ..analysis.cdf import Run
from ..analysis.params import AnalysisParams
from .drift_models import MODELS, RunModels, evaluate_run, fit_model
from .matching import (COPIED_FROM_IS, STATUS_LABELS, USED_FOR_DRIFT, Decision, ISResult, LandmarkResult, ManualRecord, Pair,
                       ReferenceEligibility, check_decision, decision_key, find_reference_is, locate_is,
                       manual_integration_pairs, match_landmarks, parse_key, reference_eligibility)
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
    decisions = dict(inputs.decisions)
    for key in decisions:
        parsed = parse_key(key)
        if parsed is None:
            warnings.append(f"Rozhodnutí {key}: neznámý formát klíče, nepoužito.")
        elif parsed[2] != reference:
            warnings.append(f"Rozhodnutí {key} patří k referenci {parsed[2]}, teď je reference {reference}: nepoužito.")

    eligibility = reference_eligibility(det, ref_peaks, P)
    eligible = {id(e.peak) for e in eligibility if e.eligible}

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
                key = decision_key(n, "is", ref_is)
                d = decisions.get(key)
                problem = check_decision(d, ref_is.rt, P.is_search_min) if d else None
                if problem:
                    warnings.append(f"Rozhodnutí {key}: {problem}, nepoužito.")
                    d = None
                is_results[n] = locate_is(det, ref_is, n, P, d)
                # The IS decision also holds for the IS peak as a landmark, but only if that
                # peak may be a landmark at all (eligible; RT inside the landmark window) and
                # the analyst has not decided that landmark row separately.
                lm_key = decision_key(n, "landmark", ref_is)
                if d is not None and lm_key not in decisions and id(ref_is) in eligible and \
                        check_decision(d, ref_is.rt, P.lm_search_min) is None:
                    decisions[lm_key] = Decision(lm_key, d.action, d.proposed_rt, d.corrected_rt,
                                                 COPIED_FROM_IS, d.date)

    # ---- Landmarks ----
    # IS decisions written for another IS peak (the IS RT was changed in the workbook).
    if ref_is is not None:
        for key in inputs.decisions:
            parsed = parse_key(key)
            if parsed and parsed[1] == "IS" and parsed[2] == reference and abs(parsed[3] - ref_is.rt) > 5e-4:
                warnings.append(f"Rozhodnutí {key} patří k jinému píku IS ({parsed[3]:.3f} min), nepoužito.")

    progress("Páruji orientační body s referencí…")
    landmarks = {}
    for n in others:
        lr = match_landmarks(det, eligibility, n, P, decisions)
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
    external = external_validation(manual_pairs, landmarks, is_results, rt_range, P)

    similarity_rows = build_similarity_rows(det, landmarks, is_results, manual_pairs, models, P)

    progress("Testuji citlivost stávajícího zarovnání (permutace, výšky, vynechání záznamů)…")
    treatments = {r.name: r.treatment for r in inputs.runs}
    corrections = {n: rm.models for n, rm in models.items()}
    order = run_order_sensitivity(det, names, A.rt_tolerance_min, A.min_similarity, P, treatments, corrections)

    return Results(inputs, det, names, reference, source, ranking, rt_range, ref_is, is_results, eligibility,
                   landmarks, models, manual_pairs, external, similarity_rows, order, warnings)


def external_validation(pairs: list[Pair], landmarks: dict[str, LandmarkResult], is_results: dict[str, ISResult],
                        rt_range: tuple[float, float], P: DiagnosticParams) -> list[dict]:
    """Errors of every model on the analyst's manual-integration pairs, out of sample.

    These points were not chosen by this tool. If the same reference peak is also a
    landmark of that run, the models are refitted WITHOUT it (otherwise model E would
    pass through it and show zero error). e = f(t_s) - t_r [min]; extrapolation flagged.
    """
    rows = []
    for p in pairs:
        lr = landmarks.get(p.run)
        if lr is None:
            continue
        used = lr.used()
        rest = [q for q in used if q.ref is not p.ref]
        ts = np.array([q.sample_rt for q in rest])
        tr = np.array([q.ref.rt for q in rest])
        isr = is_results.get(p.run)
        is_delta = isr.pair.delta_rt if isr is not None and isr.pair is not None and \
            isr.status in USED_FOR_DRIFT and isr.pair.ref is not p.ref else math.nan
        full = {m: fit_model(m, np.array([q.sample_rt for q in used]), np.array([q.ref.rt for q in used]),
                             is_delta, rt_range, P) for m in MODELS}
        for m in MODELS:
            if not full[m].supported:
                continue
            fitted = full[m] if m == "A" else fit_model(m, ts, tr, is_delta, rt_range, P, check_support=False)
            if not fitted.supported:
                continue
            t = np.array([p.sample_rt])
            rows.append({"run": p.run, "compound": p.reason.removeprefix("ruční integrace: "), "model": m,
                         "ref_rt": p.ref.rt, "sample_rt": p.sample_rt,
                         "error": float(fitted.correct(t)[0] - p.ref.rt),
                         "extrapolated": bool(fitted.extrapolated(t)[0]),
                         "landmark_left_out": len(rest) < len(used)})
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
    """(category, selected independently of this tool's similarity criteria).

    A confirmed automatic proposal stays NOT independent: the analyst confirmed it, but
    it was proposed because of its high similarity. Only pairs whose sample RT the
    analyst entered, and manual-integration pairs, count as independent.
    """
    if p.kind == "manual_integration":
        return "ruční integrace (nezávislá)", True
    if p.kind == "is":
        if p.status == "corrected":
            return "IS – ručně zadaný", True
        if p.status == "manual":
            return "IS – ručně potvrzený návrh (vybrán podle shody)", False
        if p.status == "accepted":
            return "IS – automaticky (vybrán podle shody)", False
        if p.status == "ambiguous":
            return "IS – nejednoznačný", False
        return "IS – konkurenční kandidát", False
    if p.status == "accepted":
        return "automatický orientační bod (vybrán podle shody)", False
    if p.status == "corrected":
        return "ručně zadaná shoda", True
    if p.status == "manual":
        return "ručně potvrzený návrh (vybrán podle shody)", False
    return STATUS_LABELS[p.status], p.status == "non_match"


def build_similarity_rows(det: Detector, landmarks: dict[str, LandmarkResult], is_results: dict[str, ISResult],
                          manual_pairs: list[Pair], models: dict[str, RunModels], P: DiagnosticParams) -> list[dict]:
    """One row per pair with similarity, raw and corrected dRT, S/N, area and purity."""
    # An IS that is also a landmark is listed once, as IS.
    pairs: list[Pair] = [p for lr in landmarks.values() for p in lr.pairs
                         if not (p.is_internal_standard and p.run in is_results)] + list(manual_pairs)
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
