"""Peak detection for the diagnostics: the production functions, unchanged, plus
spectral-purity indicators.

Every peak is found exactly as GC-MS Automat finds it (Analysis._compute):
process_trace -> pick_peaks -> peak_spectrum, with the same AnalysisParams.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from ..analysis.cdf import Run
from ..analysis.params import AnalysisParams
from ..analysis.signal import ProcessedTrace, WindowRule, pick_peaks, process_trace
from ..analysis.spectra import MzAxis, is_co2_noise, peak_spectrum, similarity


@dataclass(eq=False)
class DPeak:
    """One detected peak of one run, with its spectrum and purity indicators.

    eq=False: peaks compare (and hash) by identity, so they can be dict keys.
    """

    run: str
    index: int               # position in the run's peak list (sorted by RT)
    apex: int                # apex scan
    start: int               # window start scan
    end: int                 # window end scan
    rt: float                # apex RT refined between scans [min]
    t0: float                # window start [min]
    t1: float                # window end [min]
    height: float            # baseline-corrected apex height [counts]
    snr: float               # height / noise [-]
    area: float              # area [counts * s], production integration
    spectrum: np.ndarray     # background-subtracted apex spectrum [% of base ion]
    is_co2: bool = False     # CO2 noise by the production rule
    front_tail_similarity: float = math.nan   # spectrum at rising vs falling half height
    ion_apex_spread: float = math.nan         # scans between apexes of the main ions
    valley_ratio: float = math.nan            # valley / smaller apex to a touching neighbour

    @property
    def key(self) -> str:
        """Stable identifier: run name + apex RT (3 decimals)."""
        return f"{self.run}@{self.rt:.3f}"


@dataclass
class RunPeaks:
    """All detected peaks of one run with its processed chromatogram."""

    run: Run
    trace: ProcessedTrace
    peaks: list[DPeak]


class Detector:
    """Detects peaks in runs with the production parameters and functions."""

    def __init__(self, runs: list[Run], params: AnalysisParams, purity_ion_count: int = 5,
                 purity_ion_min_pct: float = 10.0):
        self.params = params
        self.axis = MzAxis.covering(runs)
        # Same window rule as Analysis.__init__ builds it.
        self.rule = WindowRule(params.window_end_pct, params.window_end_noise_sigma, params.window_end_slope_pct,
                               params.integration_baseline, params.integration_lift_factor)
        self.purity_ion_count = purity_ion_count
        self.purity_ion_min_pct = purity_ion_min_pct
        self.runs = {r.name: self._detect(r) for r in runs}

    def sim(self, a: np.ndarray, b: np.ndarray) -> float:
        """Spectral similarity with the user's (production) weighting, 0-1."""
        return similarity(a, b, self.axis, self.params.weight_intensity_power, self.params.weight_mz_power)

    # ------------------------------------------------------------ detection
    def _detect(self, run: Run) -> RunPeaks:
        P = self.params
        # This reproduces the production peak list of one run (see Analysis._compute).
        trace = process_trace(run.rt_min, run.tic(), P.baseline_log_lambda, P.smooth_points)
        found = pick_peaks(trace, P.min_height_pct, P.min_snr, P.rt_min, P.rt_max, self.rule)
        peaks = []
        for k, p in enumerate(found):
            spec = peak_spectrum(run, p.apex, p.start, p.end, self.axis, P.spectrum_background_scans)
            peaks.append(DPeak(run.name, k, p.apex, p.start, p.end, p.rt, p.t0, p.t1, p.height, p.snr, p.area,
                               spec, is_co2=is_co2_noise(spec, self.axis, P.co2_ion_pct, P.co2_min_other_ions)))
        for k, peak in enumerate(peaks):
            self._purity(run, trace, peaks, k)
        return RunPeaks(run, trace, peaks)

    # ------------------------------------------------------------ purity indicators
    def _purity(self, run: Run, trace: ProcessedTrace, peaks: list[DPeak], k: int) -> None:
        """Fill the three purity indicators of peak k (newly proposed heuristics).

        1. front_tail_similarity = similarity(spectrum at the rising half-height scan,
           spectrum at the falling half-height scan); both background-subtracted like
           the apex spectrum. A pure peak keeps its spectrum across the peak (~1).
        2. ion_apex_spread = max - min of the apex scans of the most intense ions
           (>= purity_ion_min_pct % of the base ion, at most purity_ion_count ions)
           inside the window [scans]. A coeluting compound pulls some ions earlier
           or later. Adaptation of the principle that the ions of one component maximise
           simultaneously (Biller J. E., Biemann K. (1974) Anal. Lett. 7, 515-528; as
           summarised in S. E. Stein's AMDIS overview, NIST, and extended by Stein (1999)
           J. Am. Soc. Mass Spectrom. 10, 770-781). The spread limit is a new heuristic.
        3. valley_ratio = signal at a shared window edge / smaller of the two apex
           heights, for a neighbour whose window touches; NaN = no touching neighbour.
        """
        p = peaks[k]
        y = trace.corrected
        half = p.height / 2.0
        # 1. Scans nearest to half height on each side of the apex.
        if p.apex - p.start >= 2 and p.end - p.apex >= 2:
            left = p.start + int(np.argmin(np.abs(y[p.start:p.apex] - half)))
            right = p.apex + 1 + int(np.argmin(np.abs(y[p.apex + 1:p.end + 1] - half)))
            bg = self.params.spectrum_background_scans
            s_left = peak_spectrum(run, left, p.start, p.end, self.axis, bg)
            s_right = peak_spectrum(run, right, p.start, p.end, self.axis, bg)
            if s_left.max() > 0 and s_right.max() > 0:
                p.front_tail_similarity = self.sim(s_left, s_right)
        # 2. Apex scans of the main ions inside the window.
        order = np.argsort(-p.spectrum, kind="stable")[:self.purity_ion_count]
        ions = [int(i) for i in order if p.spectrum[i] >= self.purity_ion_min_pct]
        apexes = []
        for i in ions:
            column = self.axis.lo + i - run.mz_min
            if 0 <= column < run.spectra.shape[1]:
                ion_trace = run.spectra[p.start:p.end + 1, column].toarray().ravel()
                apexes.append(int(np.argmax(ion_trace)))
        if len(apexes) >= 2:
            p.ion_apex_spread = float(max(apexes) - min(apexes))
        # 3. Valley to a touching neighbour.
        ratios = []
        for j in (k - 1, k + 1):
            if 0 <= j < len(peaks):
                q = peaks[j]
                shared = p.start if j < k else p.end
                if (j < k and q.end == p.start) or (j > k and q.start == p.end):
                    ratios.append(float(y[shared]) / max(min(p.height, q.height), 1e-12))
        if ratios:
            p.valley_ratio = max(ratios)


def nearest_peak(peaks: list[DPeak], rt: float, max_distance: float) -> DPeak | None:
    """The detected peak whose apex is closest to `rt`, if within max_distance [min]."""
    best = min(peaks, key=lambda q: abs(q.rt - rt), default=None)
    return best if best is not None and abs(best.rt - rt) <= max_distance else None


def suggest_reference(detector: Detector, names: list[str]) -> list[tuple[str, float]]:
    """Rank runs as reference candidates: total height of their detected peaks.

    Heuristic requested in decision D5 ("the run that contains the highest peaks"):
    score = sum of apex heights of all non-CO2 peaks [counts]. It favours runs with
    many and large peaks, which give the most landmarks. Highest first.
    """
    scores = [(n, float(sum(p.height for p in detector.runs[n].peaks if not p.is_co2))) for n in names]
    return sorted(scores, key=lambda s: -s[1])
