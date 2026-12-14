"""Putative peak correspondences: internal standard (IS) and landmark pairs.

A correspondence ("pair") links one reference peak to one peak of another run. It
is NEVER a chemical identification. Statuses are kept apart on purpose:

  accepted       automatic landmark: passed every criterion (selected BY its high
                 similarity, so it cannot describe the similarity of all genuine pairs)
  manual         confirmed by the analyst
  corrected      sample RT entered by the analyst
  uncertain      assigned, but a competitor is nearly as similar
  order_conflict assigned, but breaks the elution order of the other landmarks
  competing      passed the mandatory criteria, not assigned (another pair won)
  failed         did not pass a mandatory criterion (similarity / S/N)
  rejected       rejected by the analyst: correspondence uncertain or unwanted
  non_match      the analyst states the two peaks are DIFFERENT compounds

Only "non_match" means "different compounds". Every other non-accepted status means
only that the evidence was not sufficient for this tool's purpose.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment
from scipy.stats import median_abs_deviation

from .params import DiagnosticParams
from .peaks import Detector, DPeak, nearest_peak

STATUS_LABELS = {
    "accepted": "automatický orientační bod",
    "manual": "ručně potvrzený",
    "corrected": "ručně opravený",
    "uncertain": "nejistý (konkurenční kandidát)",
    "order_conflict": "konflikt pořadí eluce",
    "competing": "konkurenční kandidát (nepřiřazený)",
    "failed": "nesplnil povinná kritéria",
    "rejected": "ručně zamítnutý (nejistá shoda)",
    "non_match": "potvrzená neshoda (různé látky)",
    "missing": "nenalezen",
    "ambiguous": "nejednoznačný",
}
# IS results use their own wording (an IS match is not a landmark).
IS_STATUS_LABELS = {
    "accepted": "přijat automaticky",
    "ambiguous": "nejednoznačný (ruční kontrola)",
    "missing": "nenalezen (ruční kontrola)",
    "manual": "ručně potvrzený",
    "corrected": "ručně opravený",
    "rejected": "ručně zamítnutý",
    "non_match": "ručně: není IS",
}
# Note on a landmark decision copied from the IS decision of the same peak.
COPIED_FROM_IS = "převzato z rozhodnutí u IS"
# Czech names of the analyst's actions (for outputs).
ACTION_LABELS = {"confirm": "potvrdit", "reject": "zamítnout", "non_match": "není shoda", "correct": "opravit"}
# Statuses whose pairs are used to estimate drift.
USED_FOR_DRIFT = ("accepted", "manual", "corrected")
# Statuses set by the analyst (independent of this tool's similarity criteria).
MANUAL_STATUSES = ("manual", "corrected", "rejected", "non_match")

# Czech decision words in the input workbook -> internal action.
ACTIONS = {"potvrdit": "confirm", "zamítnout": "reject", "zamitnout": "reject",
           "není shoda": "non_match", "neni shoda": "non_match", "opravit": "correct"}


@dataclass
class Decision:
    """One manual decision from the input workbook."""

    key: str
    action: str                       # confirm | reject | non_match | correct
    proposed_rt: float = math.nan     # sample RT shown when the analyst decided [min]
    corrected_rt: float = math.nan    # RT typed by the analyst (action "correct") [min]
    note: str = ""
    date: str = ""


@dataclass
class Pair:
    """A putative correspondence between a reference peak and a peak of a sample run."""

    run: str
    kind: str                         # "landmark" | "is"
    ref: DPeak
    sample: DPeak | None
    sample_rt: float                  # [min]; = sample.rt unless typed by the analyst
    similarity: float                 # NaN when no sample spectrum is available
    status: str
    reason: str = ""
    competitor_similarity: float = math.nan
    suspect: bool = False             # local-consistency flag (not a rejection)
    is_internal_standard: bool = False
    decision: Decision | None = None

    @property
    def delta_rt(self) -> float:
        """dRT = RT_sample - RT_reference [min]."""
        return self.sample_rt - self.ref.rt

    @property
    def key(self) -> str:
        """Key of the decision row in the input workbook."""
        return decision_key(self.run, self.kind, self.ref)


def decision_key(run: str, kind: str, ref: DPeak) -> str:
    """Stable decision key: run | IS or LM | reference run | reference RT (3 decimals).

    The reference run and RT are part of the key, so a decision made for one
    reference (or for one IS) is never applied to another.
    """
    return f"{run}|{'IS' if kind == 'is' else 'LM'}|{ref.run}|{ref.rt:.3f}"


def parse_key(key: str) -> tuple[str, str, str, float] | None:
    """(run, IS|LM, reference run, reference RT) or None for an unknown format."""
    parts = key.split("|")
    if len(parts) != 4 or parts[1] not in ("IS", "LM"):
        return None
    try:
        return parts[0], parts[1], parts[2], float(parts[3])
    except ValueError:
        return None


def check_decision(d: Decision, ref_rt: float, window: float) -> str | None:
    """Why a decision cannot be applied (Czech), or None if it is plausible.

    A confirmed or corrected RT must be a number inside the search window around the
    reference RT; otherwise a typo (e.g. 1.5 instead of 14.5) would silently create a
    wrong pair that can push correct landmarks out of the elution order.
    """
    if d.action not in ("confirm", "correct"):
        return None
    rt = d.corrected_rt if d.action == "correct" else d.proposed_rt
    if not math.isfinite(rt):
        return "chybí RT vzorku"
    if abs(rt - ref_rt) > window:
        return f"RT {rt:.3f} min je dál než ±{window:g} min od reference {ref_rt:.3f} min"
    return None


# ---------------------------------------------------------------- internal standard
@dataclass
class ISResult:
    """IS recognition in one run."""

    run: str
    pair: Pair | None                       # None = missing (no usable candidate)
    status: str                             # accepted | ambiguous | missing | manual | corrected | rejected | non_match
    candidates: list[tuple[DPeak, float]] = field(default_factory=list)   # (peak, similarity), best first
    reason: str = ""


def find_reference_is(ref_peaks: list[DPeak], approx_rt: float, params: DiagnosticParams) -> DPeak | None:
    """The reference peak the analyst means by the approximate IS RT (or None)."""
    return nearest_peak([p for p in ref_peaks if not p.is_co2], approx_rt, params.is_snap_min)


def locate_is(det: Detector, ref_is: DPeak, run: str, params: DiagnosticParams,
              decision: Decision | None) -> ISResult:
    """Find the IS in one run: candidates in the RT window, scored by spectral similarity.

    accepted  = best similarity >= is_min_similarity AND best - second >= is_min_margin
    ambiguous = a candidate passes the similarity limit but the margin is too small
    missing   = no candidate passes the similarity limit
    The nearest peak in RT is never preferred by default: RT only bounds the window.
    """
    peaks = det.runs[run].peaks
    window = [p for p in peaks if not p.is_co2 and abs(p.rt - ref_is.rt) <= params.is_search_min]
    scored = sorted(((p, det.sim(ref_is.spectrum, p.spectrum)) for p in window), key=lambda c: -c[1])
    best = scored[0] if scored else None
    second = scored[1][1] if len(scored) > 1 else math.nan

    # This applies the analyst's decision first (it overrides the automatic result).
    if decision is not None:
        return _is_from_decision(det, ref_is, run, params, decision, scored)

    if best is None or best[1] < params.is_min_similarity:
        top = f"{best[1]:.3f}" if best else "žádný pík v okně"
        return ISResult(run, None, "missing", scored, f"nejlepší shoda {top} < {params.is_min_similarity:g}")
    margin = best[1] - second if math.isfinite(second) else math.inf
    pair = Pair(run, "is", ref_is, best[0], best[0].rt, best[1], "accepted", competitor_similarity=second,
                is_internal_standard=True)
    if margin < params.is_min_margin:
        pair.status = "ambiguous"
        pair.reason = f"2. kandidát má shodu {second:.3f} (náskok {margin:.3f} < {params.is_min_margin:g})"
        return ISResult(run, pair, "ambiguous", scored, pair.reason)
    return ISResult(run, pair, "accepted", scored)


def _is_from_decision(det: Detector, ref_is: DPeak, run: str, params: DiagnosticParams,
                      decision: Decision, scored: list) -> ISResult:
    """IS result set by the analyst's decision."""
    if decision.action in ("reject", "non_match"):
        status = "rejected" if decision.action == "reject" else "non_match"
        return ISResult(run, None, status, scored, f"ručně: {STATUS_LABELS[status]}")
    target = decision.corrected_rt if decision.action == "correct" else decision.proposed_rt
    pair = _manual_pair(det, ref_is, run, "is", target, params, decision)
    pair.is_internal_standard = True
    return ISResult(run, pair, pair.status, scored, pair.reason)


def _manual_pair(det: Detector, ref: DPeak, run: str, kind: str, rt: float, params: DiagnosticParams,
                 decision: Decision) -> Pair:
    """Pair built from an analyst's RT: snapped to a detected peak when one is near."""
    status = "corrected" if decision.action == "correct" else "manual"
    peak = nearest_peak(det.runs[run].peaks, rt, params.manual_snap_min) if math.isfinite(rt) else None
    if peak is not None:
        return Pair(run, kind, ref, peak, peak.rt, det.sim(ref.spectrum, peak.spectrum), status,
                    reason="ruční rozhodnutí", decision=decision)
    reason = "ruční RT bez nalezeného píku (spektrum nedostupné)"
    return Pair(run, kind, ref, None, rt, math.nan, status, reason=reason, decision=decision)


# ---------------------------------------------------------------- landmarks
@dataclass
class ReferenceEligibility:
    """Whether a reference peak can serve as a landmark, and why not."""

    peak: DPeak
    eligible: bool
    reason: str = ""


def reference_eligibility(det: Detector, ref_peaks: list[DPeak], params: DiagnosticParams) -> list[ReferenceEligibility]:
    """Eligible reference peaks: not CO2 noise, S/N >= lm_min_snr, and no other reference
    peak within +-lm_search_min whose spectrum is >= lm_self_similarity similar (then
    the RT order alone would decide which is which, e.g. siloxanes, homologues)."""
    out = []
    for r in ref_peaks:
        if r.is_co2:
            out.append(ReferenceEligibility(r, False, "šum CO₂"))
            continue
        if r.snr < params.lm_min_snr:
            out.append(ReferenceEligibility(r, False, f"S/N {r.snr:.1f} < {params.lm_min_snr:g}"))
            continue
        twins = [q for q in ref_peaks if q is not r and not q.is_co2 and abs(q.rt - r.rt) <= params.lm_search_min
                 and det.sim(r.spectrum, q.spectrum) >= params.lm_self_similarity]
        if twins:
            out.append(ReferenceEligibility(r, False, f"podobné spektrum v referenci u {twins[0].rt:.3f} min"))
            continue
        out.append(ReferenceEligibility(r, True))
    return out


@dataclass
class LandmarkResult:
    """All pairs between the reference and one run."""

    run: str
    pairs: list[Pair]
    n_failed_hidden: int = 0          # failed pairs below pair_similarity_low (counted, not listed)
    warnings: list[str] = field(default_factory=list)

    def used(self) -> list[Pair]:
        """Pairs used to estimate drift, sorted by reference RT."""
        return sorted((p for p in self.pairs if p.status in USED_FOR_DRIFT), key=lambda p: p.ref.rt)


def match_landmarks(det: Detector, eligibility: list[ReferenceEligibility], run: str,
                    params: DiagnosticParams, decisions: dict[str, Decision]) -> LandmarkResult:
    """Landmark pairs between the reference and one run (see module description).

    1. candidates: non-CO2 sample peaks within +-lm_search_min of an eligible reference peak
    2. mandatory criteria: similarity >= lm_min_similarity and sample S/N >= lm_min_snr.
       Only pairs that pass enter the assignment, so a failing pair can never take a
       peak away from an acceptable pair; any peak may stay unmatched.
    3. one-to-one assignment maximising total similarity (scipy linear_sum_assignment,
       a rectangular assignment; non-admissible pairs carry weight 0 and are dropped)
    4. uniqueness: a competitor within lm_min_margin -> "uncertain"
    5. analyst decisions are applied
    6. elution order: largest order-consistent subset kept; the rest "order_conflict"
    7. local-consistency flag "suspect" (flag only)
    """
    refs = [e.peak for e in eligibility if e.eligible]
    sample = [p for p in det.runs[run].peaks if not p.is_co2]
    result = LandmarkResult(run, [])

    # ---- 1-2: candidate pairs, similarity and mandatory criteria ----
    sims: dict[tuple[int, int], float] = {}
    for i, r in enumerate(refs):
        for j, s in enumerate(sample):
            if abs(s.rt - r.rt) <= params.lm_search_min:
                sims[(i, j)] = det.sim(r.spectrum, s.spectrum)

    def admissible(i: int, j: int) -> bool:
        return sims[(i, j)] >= params.lm_min_similarity and sample[j].snr >= params.lm_min_snr

    # ---- 3: one-to-one assignment over admissible pairs only ----
    assigned: dict[int, int] = {}
    if sims:
        weight = np.zeros((len(refs), len(sample)))
        for (i, j), value in sims.items():
            if admissible(i, j):
                weight[i, j] = value
        rows, cols = linear_sum_assignment(weight, maximize=True)
        assigned = {int(i): int(j) for i, j in zip(rows, cols) if weight[i, j] > 0}
    taken = set(assigned.values())

    # ---- 4: status of every candidate pair ----
    for (i, j), value in sorted(sims.items()):
        r, s = refs[i], sample[j]
        if assigned.get(i) == j:
            # Competitors: other sample peaks in r's window and other ELIGIBLE reference peaks
            # in s's window, counted only if they pass the mandatory criteria themselves
            # (similarity, S/N): a candidate the gate rejected cannot demote a pair.
            others = [sims[(i, k)] for k in range(len(sample)) if k != j and (i, k) in sims and admissible(i, k)]
            others += [sims[(k, j)] for k in range(len(refs)) if k != i and (k, j) in sims and admissible(k, j)]
            comp = max(others, default=math.nan)
            pair = Pair(run, "landmark", r, s, s.rt, value, "accepted", competitor_similarity=comp)
            if math.isfinite(comp) and value - comp < params.lm_min_margin:
                pair.status = "uncertain"
                pair.reason = f"konkurent se shodou {comp:.3f} (náskok < {params.lm_min_margin:g})"
            result.pairs.append(pair)
        elif admissible(i, j):
            why = "pík vzorku přiřazen jinému bodu" if j in taken else "referenční pík přiřazen jinému píku"
            result.pairs.append(Pair(run, "landmark", r, s, s.rt, value, "competing", reason=why))
        elif value >= params.pair_similarity_low:
            reasons = []
            if value < params.lm_min_similarity:
                reasons.append(f"shoda {value:.3f} < {params.lm_min_similarity:g}")
            if s.snr < params.lm_min_snr:
                reasons.append(f"S/N vzorku {s.snr:.1f} < {params.lm_min_snr:g}")
            result.pairs.append(Pair(run, "landmark", r, s, s.rt, value, "failed", reason="; ".join(reasons)))
        else:
            result.n_failed_hidden += 1

    # ---- 5: analyst decisions ----
    _apply_decisions(det, result, eligibility, run, params, decisions)

    # ---- 6: elution order ----
    _enforce_order(result)

    # ---- 7: local consistency ----
    flag_suspects(result.used(), params)
    return result


def _apply_decisions(det: Detector, result: LandmarkResult, eligibility: list[ReferenceEligibility], run: str,
                     params: DiagnosticParams, decisions: dict[str, Decision]) -> None:
    """Apply confirm / reject / non-match / correct decisions to the run's pairs."""
    by_ref_rt = {f"{e.peak.rt:.3f}": e.peak for e in eligibility}
    for key, d in decisions.items():
        parsed = parse_key(key)
        if parsed is None or parsed[0] != run or parsed[1] != "LM":
            continue
        reference_run = eligibility[0].peak.run if eligibility else None
        if parsed[2] != reference_run:
            continue   # decision for another reference: reported once by the pipeline
        copied = d.note == COPIED_FROM_IS
        ref = by_ref_rt.get(f"{parsed[3]:.3f}")
        if ref is None:
            result.warnings.append(f"Rozhodnutí {key}: referenční pík už neexistuje (jiná reference nebo "
                                   "změněné parametry?), nepoužito.")
            continue
        problem = check_decision(d, ref.rt, params.lm_search_min)
        if problem:
            result.warnings.append(f"Rozhodnutí {key}: {problem}, nepoužito.")
            continue
        main = [p for p in result.pairs if p.ref is ref and p.status in ("accepted", "uncertain")]
        if d.action in ("reject", "non_match"):
            status = "rejected" if d.action == "reject" else "non_match"
            target = main[0] if main else nearest_pair(result, ref, d.proposed_rt)
            if target is None:
                if not copied:   # an IS decision without a landmark pair needs no warning
                    result.warnings.append(f"Rozhodnutí {key}: navržená dvojice už neexistuje, nepoužito.")
                continue
            target.status, target.reason, target.decision = status, "ruční rozhodnutí", d
            continue
        rt = d.corrected_rt if d.action == "correct" else d.proposed_rt
        manual = _manual_pair(det, ref, run, "landmark", rt, params, d)
        # The manual pair replaces the automatic one; a sample peak used elsewhere is released.
        for p in result.pairs:
            if p.ref is ref and p.status in ("accepted", "uncertain"):
                p.status, p.reason = "competing", "nahrazeno ručním rozhodnutím"
            elif manual.sample is not None and p.sample is manual.sample and p.status in ("accepted", "uncertain"):
                p.status, p.reason = "competing", "pík vzorku ručně přiřazen jinému bodu"
        result.pairs.append(manual)


def nearest_pair(result: LandmarkResult, ref: DPeak, rt: float) -> Pair | None:
    """The listed pair of `ref` whose sample RT is closest to rt."""
    pairs = [p for p in result.pairs if p.ref is ref]
    if not pairs or not math.isfinite(rt):
        return None
    return min(pairs, key=lambda p: abs(p.sample_rt - rt))


def _enforce_order(result: LandmarkResult) -> None:
    """Keep the largest order-consistent set of used pairs; mark the rest "order_conflict".

    Weighted longest increasing subsequence (dynamic programming, O(n^2)):
    pairs sorted by reference RT; best[i] = weight_i + max(best[k]) over k < i with
    sample RT_k < sample RT_i. Weight = similarity for automatic pairs and 1e6 for
    the analyst's pairs, so manual pairs are only dropped if they contradict each other
    (then they are kept anyway and a warning is written).
    """
    used = result.used()
    if len(used) < 2:
        return
    sims = [p.similarity if math.isfinite(p.similarity) else 0.0 for p in used]
    manual = [p.status in ("manual", "corrected") for p in used]
    keep = _longest_order_consistent(used, [1e6 if m else w for m, w in zip(manual, sims)])
    # The same check with manual pairs weighted like automatic ones shows whether the
    # analyst's points are what pushes automatic landmarks out (a typo in an RT, say).
    neutral = _longest_order_consistent(used, [1.0 if m else w for m, w in zip(manual, sims)])
    pushed = sum(1 for i in range(len(used)) if i not in keep and not manual[i]) - \
        sum(1 for i in range(len(used)) if i not in neutral and not manual[i])
    if any(manual) and pushed > 0:
        result.warnings.append(f"{result.run}: ruční body vyřadily {pushed} automatických bodů jako konflikt "
                               "pořadí eluce. Zkontrolujte ručně zadaná RT.")
    for i, p in enumerate(used):
        if i in keep:
            continue
        if p.status in ("manual", "corrected"):
            result.warnings.append(f"Ruční body v {result.run} si odporují v pořadí eluce (u {p.ref.rt:.3f} min).")
            continue
        p.status, p.reason = "order_conflict", "porušuje pořadí eluce ostatních bodů"


def _longest_order_consistent(used: list[Pair], weight: list[float]) -> set[int]:
    """Indices of the max-weight subset whose sample RTs increase with reference RT."""
    best = list(weight)
    prev = [-1] * len(used)
    for i in range(len(used)):
        for k in range(i):
            if used[k].sample_rt < used[i].sample_rt and best[k] + weight[i] > best[i]:
                best[i], prev[i] = best[k] + weight[i], k
    i = int(np.argmax(best))
    keep = set()
    while i >= 0:
        keep.add(i)
        i = prev[i]
    return keep


def flag_suspects(used: list[Pair], params: DiagnosticParams) -> None:
    """Flag a landmark whose dRT differs from its neighbours'.

    For landmark i: the lm_neighbours landmarks nearest in reference RT (i excluded);
    m = median(dRT), s = max(MAD(dRT) x 1.4826, lm_suspect_floor_min) [min];
    suspect if |dRT_i - m| > lm_suspect_k x s. Needs >= 2 neighbours.
    (scipy median_abs_deviation with scale="normal" = MAD x 1.4826.)
    """
    for p in used:
        p.suspect = False
    if len(used) < 3:
        return
    rts = np.array([p.ref.rt for p in used])
    deltas = np.array([p.delta_rt for p in used])
    for i, p in enumerate(used):
        order = [k for k in np.argsort(np.abs(rts - rts[i]), kind="stable") if k != i][:params.lm_neighbours]
        if len(order) < 2:
            continue
        neighbours = deltas[order]
        spread = max(float(median_abs_deviation(neighbours, scale="normal")), params.lm_suspect_floor_min)
        p.suspect = bool(abs(deltas[i] - float(np.median(neighbours))) > params.lm_suspect_k * spread)


# ---------------------------------------------------------------- manual integration evidence
@dataclass
class ManualRecord:
    """One row of the analyst's previous manual integration (input workbook)."""

    compound: str
    run: str
    rt: float
    reliable: bool = True


def manual_integration_pairs(det: Detector, reference: str, records: list[ManualRecord],
                             params: DiagnosticParams) -> tuple[list[Pair], list[str]]:
    """Independent correspondences from the analyst's manual integration (decision D2).

    Used only where the compound has a per-run RT in the reference AND in the sample,
    and the analyst marked the correspondence reliable. Each RT snaps to a detected
    peak within manual_snap_min (for the spectrum); manual integration is evidence,
    not the only objective truth.
    """
    notes: list[str] = []
    by_compound: dict[str, dict[str, ManualRecord]] = {}
    for rec in records:
        if rec.reliable and rec.run in det.runs and math.isfinite(rec.rt):
            by_compound.setdefault(rec.compound, {})[rec.run] = rec
    pairs = []
    for compound, runs in by_compound.items():
        if reference not in runs:
            notes.append(f"Ruční integrace: „{compound}“ nemá RT v referenci, nepoužito.")
            continue
        ref_peak = nearest_peak(det.runs[reference].peaks, runs[reference].rt, params.manual_snap_min)
        if ref_peak is None:
            notes.append(f"Ruční integrace: „{compound}“ v referenci bez nalezeného píku, nepoužito.")
            continue
        for run, rec in runs.items():
            if run == reference:
                continue
            peak = nearest_peak(det.runs[run].peaks, rec.rt, params.manual_snap_min)
            sim = det.sim(ref_peak.spectrum, peak.spectrum) if peak is not None else math.nan
            pair = Pair(run, "manual_integration", ref_peak, peak, peak.rt if peak else rec.rt, sim, "manual",
                        reason=f"ruční integrace: {compound}")
            pairs.append(pair)
    return pairs, notes
