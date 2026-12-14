"""Synthetic run sets with KNOWN retention-time drift for the diagnostic tests.

Each compound gets its own five ions, never shared with another compound, so the
true correspondence is known exactly: compound k in one run corresponds to compound
k in every other run, and to nothing else. Drift functions give the true dRT [min]
as a function of the reference RT.
"""

from __future__ import annotations

from typing import Callable

import numpy as np

from gcms_automat.analysis.cdf import Run
from synthetic import Compound, make_run

SIGMA = 0.02          # peak sigma [min] (~3.4 scans at 0.35 s/scan)
HEIGHT = 20000.0      # base-ion height [counts]


def distinct_compounds(n: int, seed: int = 1) -> list[Compound]:
    """n compounds with disjoint ion sets (no ion in common), base ion = 100 %."""
    rng = np.random.default_rng(seed)
    pool = [m for m in range(41, 400) if m != 44]
    rng.shuffle(pool)
    out = []
    for k in range(n):
        ions = pool[5 * k:5 * k + 5]
        rel = [100.0, 70.0, 45.0, 25.0, 12.0]
        out.append(Compound(dict(zip(ions, rel))))
    return out


def reference_rts(n: int, first: float = 2.0, last: float = 18.0) -> list[float]:
    """Evenly spaced reference RTs [min]."""
    return list(np.linspace(first, last, n))


def drifted_run(name: str, compounds: list[Compound], rts: list[float], drift: Callable[[float], float],
                heights: list[float] | None = None, present: list[bool] | None = None,
                extra: list[tuple] | None = None, seed: int = 0, minutes: float = 20.0) -> Run:
    """A run where compound k elutes at rts[k] + drift(rts[k])."""
    heights = heights or [HEIGHT] * len(compounds)
    present = present or [True] * len(compounds)
    peaks = [(c, rt + drift(rt), h, SIGMA) for c, rt, h, ok in zip(compounds, rts, heights, present) if ok]
    peaks += extra or []
    return make_run(name, peaks, minutes=minutes, seed=seed)


def run_set(drift: Callable[[float], float], n_compounds: int = 14, n_samples: int = 3,
            seed: int = 1) -> tuple[list[Run], list[Compound], list[float]]:
    """Reference ('ref') + n_samples runs ('s1', 's2', ...) with the same drift."""
    compounds = distinct_compounds(n_compounds, seed)
    rts = reference_rts(n_compounds)
    runs = [drifted_run("ref", compounds, rts, lambda t: 0.0, seed=100)]
    runs += [drifted_run(f"s{i + 1}", compounds, rts, drift, seed=101 + i) for i in range(n_samples)]
    return runs, compounds, rts


def save_cdf(run: Run, path) -> None:
    """Write a synthetic run as an AIA .CDF file (only non-zero intensities)."""
    from gcms_automat.analysis.cdf import write_cdf
    csr = run.spectra.tocsr()
    scans = []
    for i in range(run.n_scans):
        row = csr.getrow(i)
        scans.append((row.indices + run.mz_min, row.data))
    write_cdf(path, run.rt_min, scans, title=run.name)
