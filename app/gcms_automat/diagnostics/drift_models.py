"""Retention-time correction models A-E, used ONLY for diagnostic matching.

Notation (all times in min):
    t_r   apex RT of a landmark in the reference chromatogram
    t_s   apex RT of the same landmark in the sample chromatogram
    dRT = t_s - t_r                       (positive = the sample elutes later)
A model maps sample time onto the reference time scale:
    t_corr = f(t_s) = t_s - dRT_hat(t_s)
The drift is modelled as a function of SAMPLE time, so no inversion is needed.
Residual of a landmark: e = f(t_s) - t_r.

    A  none          dRT_hat = 0
    B  IS            dRT_hat = dRT of the internal standard
    C  constant      dRT_hat = median(dRT_i)
    D  linear        dRT_hat = a + b t_s  (Theil-Sen: scipy.stats.theilslopes; OLS
                     numpy.polyfit reported alongside); f increasing only if b < 1
    E  local         dRT_hat = piecewise-linear interpolation of dRT_i over t_s_i
                     (numpy.interp), constant beyond the outermost landmarks
Measured RTs are never changed: corrected times exist only inside this module's results.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
from scipy.stats import theilslopes

from .params import DiagnosticParams

MODELS = ("A", "B", "C", "D", "E")
MODEL_NAMES = {
    "A": "A – bez korekce",
    "B": "B – vnitřní standard",
    "C": "C – konstantní posun (medián)",
    "D": "D – lineární (Theil–Sen)",
    "E": "E – lokální (po částech lineární)",
}


@dataclass
class FittedModel:
    """A correction model fitted to one run's landmarks."""

    name: str
    supported: bool
    reason: str = ""
    shift: float = math.nan          # B, C [min]
    mean_shift: float = math.nan     # C: mean dRT, for comparison [min]
    intercept: float = math.nan      # D: a [min]
    slope: float = math.nan          # D: b [-]
    intercept_ols: float = math.nan  # D, OLS [min]
    slope_ols: float = math.nan      # D, OLS [-]
    knots_t: np.ndarray = field(default_factory=lambda: np.empty(0))   # E: t_s of the landmarks
    knots_d: np.ndarray = field(default_factory=lambda: np.empty(0))   # E: dRT of the landmarks
    lo: float = math.nan             # outermost landmarks (t_s) [min]
    hi: float = math.nan
    monotonic: bool = True

    def drift(self, t: np.ndarray) -> np.ndarray:
        """dRT_hat(t_s) [min]."""
        t = np.asarray(t, dtype=float)
        if self.name == "A" or not self.supported:
            return np.zeros_like(t)
        if self.name in ("B", "C"):
            return np.full_like(t, self.shift)
        if self.name == "D":
            return self.intercept + self.slope * t
        return np.interp(t, self.knots_t, self.knots_d)

    def correct(self, t: np.ndarray) -> np.ndarray:
        """t_corr = t_s - dRT_hat(t_s) [min]."""
        t = np.asarray(t, dtype=float)
        return t - self.drift(t)

    def extrapolated(self, t: np.ndarray) -> np.ndarray:
        """True where t_s lies outside the outermost landmarks (models D and E only)."""
        t = np.asarray(t, dtype=float)
        if self.name in ("D", "E") and self.supported:
            return (t < self.lo) | (t > self.hi)
        return np.zeros(t.shape, dtype=bool)


def fit_model(name: str, ts: np.ndarray, tr: np.ndarray, is_delta: float, rt_range: tuple[float, float],
              params: DiagnosticParams, check_support: bool = True) -> FittedModel:
    """Fit one model. With check_support=False only the mathematical minimum is required
    (used for leave-one-out refits of a model that is supported on the full set)."""
    ts, tr = np.asarray(ts, dtype=float), np.asarray(tr, dtype=float)
    d = ts - tr
    n = ts.size
    span_total = max(rt_range[1] - rt_range[0], 1e-9)
    lo, hi = (float(ts.min()), float(ts.max())) if n else (math.nan, math.nan)
    if name == "A":
        return FittedModel("A", True)
    if name == "B":
        if not math.isfinite(is_delta):
            return FittedModel("B", False, "vnitřní standard není potvrzen")
        return FittedModel("B", True, shift=float(is_delta))
    if name == "C":
        need = params.model_c_min_landmarks if check_support else 1
        if n < need:
            return FittedModel("C", False, f"{n} bodů < {need}")
        return FittedModel("C", True, shift=float(np.median(d)), mean_shift=float(np.mean(d)))
    if name == "D":
        need = params.model_d_min_landmarks if check_support else 2
        if n < need or np.unique(ts).size < 2:
            return FittedModel("D", False, f"{n} bodů < {need}")
        span_pct = 100.0 * (hi - lo) / span_total
        if check_support and span_pct < params.model_d_min_span_pct:
            return FittedModel("D", False, f"body pokrývají {span_pct:.0f} % rozsahu < {params.model_d_min_span_pct:g} %")
        # dRT = a + b t_s ; Theil-Sen = median of pairwise slopes (robust to a few wrong points).
        slope, intercept, _, _ = theilslopes(d, ts)
        slope_ols, intercept_ols = np.polyfit(ts, d, 1)
        model = FittedModel("D", True, intercept=float(intercept), slope=float(slope),
                            intercept_ols=float(intercept_ols), slope_ols=float(slope_ols), lo=lo, hi=hi)
        # f(t) = t - a - b t has derivative 1 - b: increasing only if b < 1.
        model.monotonic = bool(slope < 1.0)
        if not model.monotonic:
            model.supported, model.reason = False, f"nemonotónní převod (sklon {slope:.3f} ≥ 1)"
        return model
    if name == "E":
        need = params.model_e_min_landmarks if check_support else 2
        if n < need:
            return FittedModel("E", False, f"{n} bodů < {need}")
        order = np.argsort(ts, kind="stable")
        kt, kd, kr = ts[order], d[order], tr[order]
        gap_pct = 100.0 * float(np.max(np.diff(kt))) / span_total if n > 1 else 100.0
        if check_support and gap_pct > params.model_e_max_gap_pct:
            return FittedModel("E", False, f"mezera mezi body {gap_pct:.0f} % rozsahu > {params.model_e_max_gap_pct:g} %")
        model = FittedModel("E", True, knots_t=kt, knots_d=kd, lo=lo, hi=hi)
        # Between knots f is linear through (t_s_i, t_r_i): increasing only if both
        # sample and reference times strictly increase.
        model.monotonic = bool(np.all(np.diff(kt) > 0) and np.all(np.diff(kr) > 0))
        if not model.monotonic:
            model.supported, model.reason = False, "nemonotónní převod (body nejsou ve stejném pořadí)"
        return model
    raise ValueError(f"unknown model {name}")


def metrics(errors: np.ndarray, brackets: list[float]) -> dict[str, float]:
    """Error summary [min]: mean |e|, median |e|, RMSE = sqrt(mean(e^2)), max |e|, counts.

    Empty input -> NaN values and n = 0 (missing, not zero).
    """
    e = np.asarray(errors, dtype=float)
    e = e[np.isfinite(e)]
    out = {"n": int(e.size)}
    if e.size:
        out.update(mean_abs=float(np.mean(np.abs(e))), median_abs=float(np.median(np.abs(e))),
                   rmse=float(np.sqrt(np.mean(e ** 2))), max_abs=float(np.max(np.abs(e))))
    else:
        out.update(mean_abs=math.nan, median_abs=math.nan, rmse=math.nan, max_abs=math.nan)
    for b in brackets:
        out[f"within_{b:g}"] = int(np.sum(np.abs(e) <= b + 1e-12)) if e.size else 0
    return out


@dataclass
class Residual:
    """Leave-one-out prediction error of one landmark under one model."""

    model: str
    ref_rt: float
    sample_rt: float
    error: float          # f_without_i(t_s,i) - t_r,i [min]; NaN if no prediction
    extrapolated: bool
    common: bool = False  # in the common validation set


@dataclass
class RunModels:
    """All models of one run with their evaluation."""

    run: str
    n_landmarks: int
    span_pct: float
    max_gap_pct: float
    models: dict[str, FittedModel]
    residuals: list[Residual]
    common_points: int
    summary: list[dict]   # one row per model


def evaluate_run(run: str, ts: np.ndarray, tr: np.ndarray, is_mask: np.ndarray, is_delta: float,
                 rt_range: tuple[float, float], params: DiagnosticParams) -> RunModels:
    """Fit A-E on all landmarks and evaluate them on landmarks they did not use.

    * B is fitted on the IS only -> its error on any other landmark is already out-of-sample.
    * C, D, E: leave-one-out (refit without landmark i, predict it).
    * A landmark that is the IS itself is not a validation point (B would be trivially exact).
    * Common validation set = validation points for which EVERY supported model gives a
      non-extrapolated prediction; all models are compared on these same points, so a
      model cannot look better by skipping difficult (extrapolated) cases.
    * Model-specific results use every point the model can predict; coverage = share
      of all validation points it predicts without extrapolation.
    """
    ts, tr, is_mask = np.asarray(ts, float), np.asarray(tr, float), np.asarray(is_mask, bool)
    n = ts.size
    span_total = max(rt_range[1] - rt_range[0], 1e-9)
    span_pct = 100.0 * (ts.max() - ts.min()) / span_total if n > 1 else 0.0
    gap_pct = 100.0 * float(np.max(np.diff(np.sort(ts)))) / span_total if n > 1 else math.nan
    full = {m: fit_model(m, ts, tr, is_delta, rt_range, params) for m in MODELS}
    validation = [i for i in range(n) if not is_mask[i]]

    # ---- leave-one-out predictions ----
    preds: dict[str, dict[int, tuple[float, bool]]] = {m: {} for m in MODELS}
    for i in validation:
        rest = np.array([k for k in range(n) if k != i], dtype=int)
        for m in MODELS:
            if not full[m].supported:
                continue
            model = full[m] if m in ("A", "B") else fit_model(m, ts[rest], tr[rest], is_delta, rt_range, params,
                                                              check_support=False)
            if not model.supported:
                continue
            err = float(model.correct(ts[i:i + 1])[0] - tr[i])
            preds[m][i] = (err, bool(model.extrapolated(ts[i:i + 1])[0]))

    supported = [m for m in MODELS if full[m].supported]
    common = [i for i in validation
              if all(i in preds[m] and not preds[m][i][1] for m in supported)]
    residuals = []
    for m in MODELS:
        for i, (err, ext) in preds[m].items():
            residuals.append(Residual(m, float(tr[i]), float(ts[i]), err, ext, i in common))

    summary = []
    for m in MODELS:
        model = full[m]
        row = {"run": run, "model": m, "supported": model.supported, "reason": model.reason,
               "n_landmarks": n, "n_validation": len(validation)}
        if model.supported:
            own = model.correct(ts) - tr
            spec = [preds[m][i][0] for i in preds[m]]
            inside = [preds[m][i][0] for i in preds[m] if not preds[m][i][1]]
            row["n_extrapolated"] = len(spec) - len(inside)
            row["coverage_pct"] = 100.0 * len(inside) / len(validation) if validation else math.nan
            row["common"] = metrics([preds[m][i][0] for i in common], params.rt_error_brackets)
            row["specific"] = metrics(spec, params.rt_error_brackets)
            row["own_points"] = metrics(own, params.rt_error_brackets)
        summary.append(row)
    return RunModels(run, n, span_pct, gap_pct, full, residuals, len(common), summary)
