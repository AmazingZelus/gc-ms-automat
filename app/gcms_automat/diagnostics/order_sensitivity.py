"""Sensitivity of the EXISTING alignment (analysis.align.align_peaks) to its inputs.

align_peaks is called unchanged on the same detected peaks. Only what it is given
changes: the order of the runs, the peak heights (heights only decide the
processing order and which member gives the reference spectrum), the set of runs,
or the retention times (diagnostically corrected). Groupings are compared by
MEMBERSHIP: each grouping is a partition of the detected peaks (run, peak index).

Agreement = adjusted Rand index (sklearn.metrics.adjusted_rand_score; 1 = the same
membership, about 0 = no better than chance), plus the list of peaks whose group
mates changed.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
from sklearn.metrics import adjusted_rand_score

from ..analysis.align import PeakRef, align_peaks
from .drift_models import FittedModel
from .params import DiagnosticParams
from .peaks import Detector

PeakKey = tuple[str, int]   # (run name, peak index)


@dataclass
class Grouping:
    """One alignment result as a partition of peak keys."""

    label: dict[PeakKey, int]          # peak -> group number
    groups: list[list[PeakKey]]


@dataclass
class Condition:
    """One alignment condition and how it differs from the baseline."""

    name: str
    category: str
    seed: str = ""
    n_groups: int = 0
    ari: float = math.nan
    n_changed: int = 0
    note: str = ""
    changed: list[PeakKey] = field(default_factory=list)
    joined: list[list[int]] = field(default_factory=list)   # baseline groups that end up together


@dataclass
class OrderResult:
    baseline: Grouping
    conditions: list[Condition]
    group_stats: list[dict]
    split_pairs: list[dict]
    unstable: list[dict]


class AlignmentProbe:
    """Runs align_peaks under different conditions on fixed detected peaks."""

    def __init__(self, det: Detector, names: list[str], rt_tolerance: float, min_similarity: float):
        self.det = det
        self.names = names
        self.rt_tolerance = rt_tolerance
        self.min_similarity = min_similarity
        self.keys: list[PeakKey] = [(n, p.index) for n in names for p in det.runs[n].peaks]
        self.peak = {(n, p.index): p for n in names for p in det.runs[n].peaks}
        # Cache of similarities: align_peaks only ever compares the peaks' own spectrum
        # arrays, so the same value is reused across the ~100 alignments (speed only).
        self._spectra = [p.spectrum for p in self.peak.values()]   # keeps ids valid
        self._cache: dict[tuple[int, int], float] = {}

    def sim(self, a: np.ndarray, b: np.ndarray) -> float:
        """Cached det.sim (identical values; similarity is symmetric)."""
        key = (id(a), id(b)) if id(a) <= id(b) else (id(b), id(a))
        value = self._cache.get(key)
        if value is None:
            value = self._cache[key] = self.det.sim(a, b)
        return value

    def align(self, order: list[str], height: Callable[[PeakKey], float] | None = None,
              rt: Callable[[PeakKey], float] | None = None) -> Grouping:
        """align_peaks on the runs in `order`, with optional changed heights / RTs."""
        refs = []
        for i, name in enumerate(order):
            for p in self.det.runs[name].peaks:
                key = (name, p.index)
                refs.append(PeakRef(i, p.index, rt(key) if rt else p.rt,
                                    height(key) if height else p.height, p.spectrum))
        clusters = align_peaks(refs, len(order), self.rt_tolerance, self.min_similarity, self.sim)
        groups = [[(order[m.run], m.index) for m in c.members.values()] for c in clusters]
        groups.sort(key=lambda g: (min(self.peak[k].rt for k in g), g))
        label = {k: gi for gi, g in enumerate(groups) for k in g}
        return Grouping(label, groups)


def compare(base: Grouping, other: Grouping, name: str, category: str) -> Condition:
    """Membership comparison on the peaks present in both groupings."""
    keys = [k for k in base.label if k in other.label]
    cond = Condition(name, category, n_groups=len(other.groups))
    if len(keys) < 2:
        cond.note = "méně než 2 společné píky"
        return cond
    a = [base.label[k] for k in keys]
    b = [other.label[k] for k in keys]
    cond.ari = float(adjusted_rand_score(a, b))
    # Group mates of each peak, restricted to the common peaks.
    common = set(keys)
    mates_a = {k: frozenset(x for x in base.groups[base.label[k]] if x in common) for k in keys}
    mates_b = {k: frozenset(x for x in other.groups[other.label[k]] if x in common) for k in keys}
    cond.changed = [k for k in keys if mates_a[k] != mates_b[k]]
    cond.n_changed = len(cond.changed)
    # Baseline groups that the condition puts together.
    joined = {}
    for g in other.groups:
        ids = sorted({base.label[k] for k in g if k in base.label})
        if len(ids) > 1:
            joined[tuple(ids)] = list(ids)
    cond.joined = list(joined.values())
    return cond


def log_uniform(rng: np.random.Generator, low: float, high: float, size=None):
    """Factor drawn log-uniformly: exp(U(ln low, ln high)) [-]."""
    lo, hi = math.log(min(low, high)), math.log(max(low, high))
    return np.exp(rng.uniform(lo, hi, size))


def run_order_sensitivity(det: Detector, names: list[str], rt_tolerance: float, min_similarity: float,
                          params: DiagnosticParams, treatments: dict[str, str],
                          corrections: dict[str, dict[str, FittedModel]]) -> OrderResult:
    """All conditions of Section 5.7 of the design (+ refinement 1: independent peak heights)."""
    probe = AlignmentProbe(det, names, rt_tolerance, min_similarity)
    base = probe.align(names)
    conditions: list[Condition] = []
    seed = params.random_seed

    # ---- 1. File order ----
    conditions.append(compare(base, probe.align(list(reversed(names))), "obrácené pořadí souborů", "pořadí souborů"))
    for i in range(params.n_permutations):
        rng = np.random.default_rng([seed, 1, i])
        order = [names[k] for k in rng.permutation(len(names))]
        c = compare(base, probe.align(order), f"náhodná permutace {i + 1}", "pořadí souborů")
        c.seed = f"[{seed}, 1, {i}]"
        conditions.append(c)

    # ---- 2. Heights: uniform factor per run ----
    for i in range(params.n_height_draws):
        rng = np.random.default_rng([seed, 2, i])
        factor = dict(zip(names, log_uniform(rng, params.run_factor_low, params.run_factor_high, len(names))))
        c = compare(base, probe.align(names, height=lambda k, f=factor: probe.peak[k].height * f[k[0]]),
                    f"výšky × faktor záznamu {i + 1}", "výšky po záznamech")
        c.seed = f"[{seed}, 2, {i}]"
        conditions.append(c)

    # ---- 3. Heights: independent factor per peak (compound-specific treatment effects) ----
    for i in range(params.n_height_draws):
        rng = np.random.default_rng([seed, 3, i])
        factor = dict(zip(probe.keys, log_uniform(rng, params.peak_factor_low, params.peak_factor_high, len(probe.keys))))
        c = compare(base, probe.align(names, height=lambda k, f=factor: probe.peak[k].height * f[k]),
                    f"výšky × nezávislý faktor píku {i + 1}", "výšky po píkách")
        c.seed = f"[{seed}, 3, {i}]"
        conditions.append(c)

    # ---- 4. Heights: one factor per treatment x baseline group (if treatments are given) ----
    if any(treatments.get(n) for n in names):
        for i in range(params.n_height_draws):
            rng = np.random.default_rng([seed, 4, i])
            cells = sorted({(treatments.get(k[0]) or k[0], base.label[k]) for k in probe.keys})
            factor = dict(zip(cells, log_uniform(rng, params.peak_factor_low, params.peak_factor_high, len(cells))))
            c = compare(base, probe.align(
                names, height=lambda k, f=factor: probe.peak[k].height * f[(treatments.get(k[0]) or k[0], base.label[k])]),
                f"výšky × faktor ošetření a látky {i + 1}", "výšky po ošetření a látce")
            c.seed = f"[{seed}, 4, {i}]"
            conditions.append(c)

    # ---- 5. Leave one run out ----
    for name in names:
        rest = [n for n in names if n != name]
        conditions.append(compare(base, probe.align(rest), f"bez záznamu {name}", "vynechání záznamu"))

    # ---- 6. Diagnostically corrected RT, one model at a time ----
    for model in ("B", "C", "D", "E"):
        uncorrected = [n for n in names if n in corrections and not corrections[n][model].supported]

        def corrected(k: PeakKey, m=model) -> float:
            fitted = corrections.get(k[0], {}).get(m)
            rt = probe.peak[k].rt
            return float(fitted.correct(np.array([rt]))[0]) if fitted is not None and fitted.supported else rt
        c = compare(base, probe.align(names, rt=corrected), f"korigované RT – model {model}", "korekce RT")
        notes = []
        if uncorrected:
            notes.append(f"bez korekce (model nepodporován): {len(uncorrected)} záznamů")
        extrapolated = sum(1 for k in probe.keys if k[0] in corrections and corrections[k[0]][model].supported
                           and corrections[k[0]][model].extrapolated(np.array([probe.peak[k].rt]))[0])
        if extrapolated:
            notes.append(f"{extrapolated} píků mimo krajní orientační body (extrapolace)")
        c.note = "; ".join(notes)
        conditions.append(c)

    return OrderResult(base, conditions, group_stats(det, probe, base, rt_tolerance),
                       split_pairs(det, probe, base, rt_tolerance, min_similarity, params),
                       unstable_peaks(probe, conditions))


def group_stats(det: Detector, probe: AlignmentProbe, base: Grouping, rt_tolerance: float) -> list[dict]:
    """Per baseline group: original RT statistics and spectral similarity to the group's
    reference spectrum (= its highest peak, as in production).

    SD = sample standard deviation (n - 1), NaN for a single peak.
    """
    rows = []
    for gi, g in enumerate(base.groups):
        peaks = [probe.peak[k] for k in g]
        rts = np.array([p.rt for p in peaks])
        ref = max(peaks, key=lambda p: p.height)
        sims = [det.sim(ref.spectrum, p.spectrum) for p in peaks if p is not ref]
        rows.append({
            "group": gi + 1, "n_runs": len(g), "rt_min": float(rts.min()), "rt_max": float(rts.max()),
            "rt_mean": float(rts.mean()), "rt_range": float(rts.max() - rts.min()),
            "rt_sd": float(np.std(rts, ddof=1)) if rts.size > 1 else math.nan,
            "exceeds_tolerance": bool(rts.max() - rts.min() > rt_tolerance + 1e-12),
            "sim_min": float(min(sims)) if sims else math.nan,
            "sim_median": float(np.median(sims)) if sims else math.nan,
            "reference_peak": ref.key, "co2_noise": ref.is_co2,
            "members": ", ".join(probe.peak[k].key for k in sorted(g, key=lambda k: probe.peak[k].rt)),
        })
    return rows


def split_pairs(det: Detector, probe: AlignmentProbe, base: Grouping, rt_tolerance: float,
                min_similarity: float, params: DiagnosticParams) -> list[dict]:
    """Baseline groups that may be one compound split in two: no shared run, centres
    within pair_rt_max, and blocked either by the similarity limit (similarity of their
    reference spectra in [pair_similarity_low, min_similarity)) or by the RT tolerance
    (similar spectra, centres further apart than the tolerance)."""
    info = []
    for gi, g in enumerate(base.groups):
        peaks = [probe.peak[k] for k in g]
        info.append((gi, {k[0] for k in g}, float(np.mean([p.rt for p in peaks])), max(peaks, key=lambda p: p.height)))
    rows = []
    for a in range(len(info)):
        for b in range(a + 1, len(info)):
            ga, runs_a, rt_a, ref_a = info[a]
            gb, runs_b, rt_b, ref_b = info[b]
            dist = abs(rt_b - rt_a)
            if dist > params.pair_rt_max or runs_a & runs_b:
                continue
            sim = det.sim(ref_a.spectrum, ref_b.spectrum)
            if params.pair_similarity_low <= sim < min_similarity:
                why = "shoda spekter pod prahem zarovnání"
            elif sim >= min_similarity and dist > rt_tolerance:
                why = "rozdíl RT nad tolerancí zarovnání"
            else:
                continue
            rows.append({"group_a": ga + 1, "group_b": gb + 1, "rt_a": rt_a, "rt_b": rt_b, "delta_rt": dist,
                         "similarity": sim, "n_runs_a": len(runs_a), "n_runs_b": len(runs_b), "blocked_by": why})
    return rows


def unstable_peaks(probe: AlignmentProbe, conditions: list[Condition]) -> list[dict]:
    """Peaks whose group mates changed in at least one condition, with counts per category."""
    counts: dict[PeakKey, dict[str, int]] = {}
    for c in conditions:
        for k in c.changed:
            counts.setdefault(k, {}).setdefault(c.category, 0)
            counts[k][c.category] += 1
    rows = []
    for k, by_cat in counts.items():
        p = probe.peak[k]
        rows.append({"peak": p.key, "run": k[0], "rt": p.rt, "height": p.height,
                     "n_conditions": sum(by_cat.values()),
                     "categories": "; ".join(f"{c}: {n}" for c, n in sorted(by_cat.items()))})
    rows.sort(key=lambda r: (-r["n_conditions"], r["rt"]))
    return rows
