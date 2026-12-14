"""Tests of the diagnostic tool on synthetic data with KNOWN drift and correspondence.

Tolerances: one scan (0.35 s = 0.00583 min) is the RT resolution of the synthetic
runs; apex times are refined between scans, so recovered shifts are expected well
within one scan. Model parameters within 5 % (noise of the synthetic baseline).
These tests check the arithmetic and the logic, not analytical validity.
"""

from __future__ import annotations

import json
import math

import numpy as np
import pytest
from openpyxl import load_workbook

from diag_synthetic import HEIGHT, SIGMA, distinct_compounds, drifted_run, reference_rts, run_set, save_cdf
from gcms_automat import __version__
from gcms_automat.analysis.align import PeakRef, align_peaks
from gcms_automat.analysis.params import AnalysisParams
from gcms_automat.diagnostics.drift_models import evaluate_run, fit_model
from gcms_automat.diagnostics.matching import (Decision, ManualRecord, find_reference_is, locate_is,
                                               manual_integration_pairs, match_landmarks, reference_eligibility)
from gcms_automat.diagnostics.order_sensitivity import AlignmentProbe, compare
from gcms_automat.diagnostics.params import DiagnosticParams
from gcms_automat.diagnostics.peaks import Detector, DPeak
from gcms_automat.diagnostics.pipeline import Inputs, RunInfo, analyse, pair_category, possible_coelution
from synthetic import Compound

SCAN_MIN = 0.35 / 60.0
P = DiagnosticParams()


def detect(runs):
    return Detector(runs, AnalysisParams())


def landmarks(det, run="s1", params=P, decisions=None):
    elig = reference_eligibility(det, det.runs["ref"].peaks, params)
    return match_landmarks(det, elig, run, params, decisions or {})


def models_for(det, run="s1", params=P, is_delta=math.nan):
    lr = landmarks(det, run, params)
    used = lr.used()
    ts = np.array([p.sample_rt for p in used])
    tr = np.array([p.ref.rt for p in used])
    rng = (min(tr), max(tr))
    return lr, evaluate_run(run, ts, tr, np.zeros(len(used), bool), is_delta, rng, params)


def row(rm, model):
    return next(r for r in rm.summary if r["model"] == model)


# ---------------------------------------------------------------- drift scenarios
def test_no_drift_all_landmarks_found_and_shift_zero():
    det = detect(run_set(lambda t: 0.0)[0])
    lr, rm = models_for(det)
    used = lr.used()
    assert len(used) == 14
    assert max(abs(p.delta_rt) for p in used) < SCAN_MIN
    assert abs(rm.models["C"].shift) < SCAN_MIN


def test_constant_drift_recovered_by_model_c():
    det = detect(run_set(lambda t: 0.12)[0])
    _, rm = models_for(det)
    assert rm.models["C"].shift == pytest.approx(0.12, abs=SCAN_MIN)
    assert abs(rm.models["D"].slope) < 1e-3
    assert row(rm, "C")["common"]["mean_abs"] < SCAN_MIN


def test_linear_drift_recovered_by_model_d():
    # True drift dRT = 0.02 + 0.01 t_r. On the SAMPLE time axis (t_s = 1.01 t_r + 0.02):
    # dRT = (0.01 / 1.01) t_s + 0.02 / 1.01  -> slope 0.009901, intercept 0.019802 min.
    det = detect(run_set(lambda t: 0.02 + 0.01 * t)[0])
    _, rm = models_for(det)
    d = rm.models["D"]
    assert d.slope == pytest.approx(0.01 / 1.01, rel=0.05)
    assert d.intercept == pytest.approx(0.02 / 1.01, rel=0.05)
    assert row(rm, "D")["common"]["mean_abs"] < row(rm, "C")["common"]["mean_abs"]


def test_nonlinear_drift_local_model_beats_linear_out_of_sample():
    bump = lambda t: 0.05 + 0.08 * math.exp(-((t - 10.0) / 2.0) ** 2)  # noqa: E731
    det = detect(run_set(bump, n_compounds=16)[0])
    _, rm = models_for(det)
    assert row(rm, "E")["supported"] and row(rm, "D")["supported"]
    assert row(rm, "E")["common"]["mean_abs"] < row(rm, "D")["common"]["mean_abs"]
    # Linear residuals carry the structure: largest near the bump.
    d_res = [r for r in rm.residuals if r.model == "D" and r.common]
    worst = max(d_res, key=lambda r: abs(r.error))
    assert 7.0 < worst.ref_rt < 13.0


def test_drift_above_01_min_found_and_splits_production_alignment():
    runs, _, _ = run_set(lambda t: 0.15)
    det = detect(runs)
    lr, rm = models_for(det)
    assert len(lr.used()) == 14
    probe = AlignmentProbe(det, [r.name for r in runs], 0.04, 0.70)
    base = probe.align(probe.names)
    assert len(base.groups) > 14        # the production tolerance (0.04 min) cannot bridge 0.15 min
    corr = {n: models_for(det, n)[1].models for n in ("s1", "s2", "s3")}
    fixed = probe.align(probe.names, rt=lambda k: corr[k[0]]["C"].correct(np.array([probe.peak[k].rt]))[0]
                        if k[0] in corr else probe.peak[k].rt)
    assert len(fixed.groups) == 14      # true number of compounds


# ---------------------------------------------------------------- internal standard
def _is_runs(sample_extra=None, present=True):
    comps = distinct_compounds(10)
    rts = reference_rts(10)
    ref = drifted_run("ref", comps, rts, lambda t: 0.0, seed=1)
    pres = [True] * 10
    pres[5] = present
    s1 = drifted_run("s1", comps, rts, lambda t: 0.1, present=pres, extra=sample_extra, seed=2)
    return detect([ref, s1]), comps, rts


def test_missing_internal_standard_reported_and_model_b_unavailable():
    det, _, rts = _is_runs(present=False)
    ref_is = find_reference_is(det.runs["ref"].peaks, rts[5], P)
    res = locate_is(det, ref_is, "s1", P, None)
    assert res.status == "missing" and res.pair is None
    assert not fit_model("B", np.array([1.0]), np.array([1.0]), math.nan, (0, 20), P).supported


def test_ambiguous_internal_standard_not_accepted():
    comps = distinct_compounds(10)
    rts = reference_rts(10)
    # A second peak with the IS spectrum 0.15 min from the true IS (both inside the window).
    det, _, _ = _is_runs(sample_extra=[(comps[5], rts[5] + 0.1 + 0.15, HEIGHT, SIGMA)])
    ref_is = find_reference_is(det.runs["ref"].peaks, rts[5], P)
    res = locate_is(det, ref_is, "s1", P, None)
    assert res.status == "ambiguous"
    assert len(res.candidates) >= 2


def test_internal_standard_accepted_with_correct_shift():
    det, _, rts = _is_runs()
    ref_is = find_reference_is(det.runs["ref"].peaks, rts[5] + 0.05, P)   # approximate RT is enough
    res = locate_is(det, ref_is, "s1", P, None)
    assert res.status == "accepted"
    assert res.pair.delta_rt == pytest.approx(0.1, abs=SCAN_MIN)


def test_manual_correction_of_internal_standard():
    det, _, rts = _is_runs(present=False)
    ref_is = find_reference_is(det.runs["ref"].peaks, rts[5], P)
    d = Decision("s1|IS", "correct", corrected_rt=rts[5] + 0.2)
    res = locate_is(det, ref_is, "s1", P, d)
    assert res.status == "corrected" and res.pair.delta_rt == pytest.approx(0.2, abs=SCAN_MIN)


# ---------------------------------------------------------------- landmarks
def test_missing_landmarks_are_not_forced():
    comps = distinct_compounds(12)
    rts = reference_rts(12)
    present = [i % 3 != 0 for i in range(12)]
    runs = [drifted_run("ref", comps, rts, lambda t: 0.0, seed=1),
            drifted_run("s1", comps, rts, lambda t: 0.05, present=present, seed=2)]
    lr = landmarks(detect(runs))
    used = lr.used()
    assert len(used) == sum(present)
    for p in used:                      # every accepted pair is the true compound (dRT = 0.05)
        assert p.delta_rt == pytest.approx(0.05, abs=SCAN_MIN)


def test_similar_decoy_nearer_in_rt_is_not_accepted():
    comps = distinct_compounds(10)
    rts = reference_rts(10)
    true = comps[4]
    decoy = Compound({m: v * (1.0 if i < 3 else 0.4) for i, (m, v) in enumerate(true.spectrum.items())})
    runs = [drifted_run("ref", comps, rts, lambda t: 0.0, seed=1),
            drifted_run("s1", comps, rts, lambda t: 0.10, extra=[(decoy, rts[4] + 0.01, HEIGHT, SIGMA)], seed=2)]
    det = detect(runs)
    lr = landmarks(det)
    pairs = [p for p in lr.pairs if abs(p.ref.rt - rts[4]) < 0.01]
    decoy_pairs = [p for p in pairs if abs(p.sample_rt - (rts[4] + 0.01)) < 0.01]
    assert decoy_pairs and all(p.status != "accepted" for p in decoy_pairs)
    true_pair = next(p for p in pairs if abs(p.sample_rt - (rts[4] + 0.10)) < 0.01)
    assert true_pair.status in ("accepted", "uncertain")


def test_large_concentration_difference_does_not_prevent_matching():
    comps = distinct_compounds(10)
    rts = reference_rts(10)
    heights = [HEIGHT * (30.0 if i % 2 else 1.0) for i in range(10)]
    runs = [drifted_run("ref", comps, rts, lambda t: 0.0, seed=1),
            drifted_run("s1", comps, rts, lambda t: 0.07, heights=heights, seed=2)]
    assert len(landmarks(detect(runs)).used()) == 10


def test_similar_spectra_in_reference_are_not_eligible():
    comps = distinct_compounds(8)
    rts = reference_rts(8)
    twin = Compound({m: v * (0.9 if i == 1 else 1.0) for i, (m, v) in enumerate(comps[3].spectrum.items())})
    runs = [drifted_run("ref", comps, rts, lambda t: 0.0, extra=[(twin, rts[3] + 0.2, HEIGHT, SIGMA)], seed=1),
            drifted_run("s1", comps, rts, lambda t: 0.05, seed=2)]
    det = detect(runs)
    elig = reference_eligibility(det, det.runs["ref"].peaks, P)
    near = [e for e in elig if abs(e.peak.rt - rts[3]) < 0.01 or abs(e.peak.rt - rts[3] - 0.2) < 0.01]
    assert len(near) == 2 and not any(e.eligible for e in near)


def test_coeluting_peak_flagged_and_rejection_is_not_a_non_match():
    comps = distinct_compounds(10)
    rts = reference_rts(10)
    other = comps[9]
    runs = [drifted_run("ref", comps, rts, lambda t: 0.0, seed=1),
            drifted_run("s1", comps, rts, lambda t: 0.05,
                        extra=[(other, rts[4] + 0.05 + 0.03, HEIGHT * 0.8, SIGMA)], seed=2)]
    det = detect(runs)
    s1 = det.runs["s1"].peaks
    co = min(s1, key=lambda p: abs(p.rt - (rts[4] + 0.06)))
    clean = min(s1, key=lambda p: abs(p.rt - (rts[1] + 0.05)))
    assert possible_coelution(co, P) is True
    assert possible_coelution(clean, P) is False
    lr = landmarks(det)
    for p in lr.pairs:
        if p.status == "failed":
            assert pair_category(p)[0] != "potvrzená neshoda (různé látky)"


# ---------------------------------------------------------------- refinement 4: gate before assignment
class _FakeDet:
    """Minimal detector: peaks with tag spectra and a fixed similarity table."""

    def __init__(self, ref, sample, table):
        from types import SimpleNamespace
        self.runs = {"ref": SimpleNamespace(peaks=ref), "s1": SimpleNamespace(peaks=sample)}
        self.table = table

    def sim(self, a, b):
        key = (int(a[0]), int(b[0]))
        return self.table.get(key, self.table.get(key[::-1], 0.0))


def _peak(run, idx, rt, tag):
    return DPeak(run, idx, 0, 0, 0, rt, rt - 0.02, rt + 0.02, 1e4, 100.0, 1e5, np.array([float(tag)]))


def test_failing_pair_cannot_take_a_peak_from_an_acceptable_pair():
    # r1 (tag 1) ~ s1 (tag 11): 0.95, r1 ~ s2 (tag 12): 0.92, r2 (tag 2) ~ s1: 0.89 (< 0.90, fails).
    # Without the gate, the total r1-s2 + r2-s1 = 1.81 would beat r1-s1 = 0.95 and steal s1.
    ref = [_peak("ref", 0, 5.00, 1), _peak("ref", 1, 5.10, 2)]
    smp = [_peak("s1", 0, 5.05, 11), _peak("s1", 1, 5.20, 12)]
    det = _FakeDet(ref, smp, {(1, 11): 0.95, (1, 12): 0.92, (2, 11): 0.89, (1, 1): 1, (2, 2): 1})
    params = DiagnosticParams(lm_min_margin=0.0)
    elig = reference_eligibility(det, ref, params)
    lr = match_landmarks(det, elig, "s1", params, {})
    used = lr.used()
    assert [(p.ref.rt, p.sample.rt) for p in used] == [(5.00, 5.05)]
    r2 = [p for p in lr.pairs if p.ref.rt == 5.10]
    assert r2 and all(p.status == "failed" for p in r2)      # r2 stays unmatched


def test_peaks_may_remain_unmatched():
    ref = [_peak("ref", 0, 5.00, 1)]
    smp = [_peak("s1", 0, 5.05, 11)]
    det = _FakeDet(ref, smp, {(1, 11): 0.5, (1, 1): 1})
    lr = match_landmarks(det, reference_eligibility(det, ref, P), "s1", P, {})
    assert lr.used() == []


# ---------------------------------------------------------------- refinement 2: statuses
def test_only_analyst_non_match_means_different_compounds():
    det = detect(run_set(lambda t: 0.05)[0])
    lr0 = landmarks(det)
    target = lr0.used()[3]
    d = {target.key: Decision(target.key, "non_match", proposed_rt=target.sample_rt)}
    lr = landmarks(det, decisions=d)
    p = next(p for p in lr.pairs if p.key == target.key)
    assert p.status == "non_match" and pair_category(p) == ("potvrzená neshoda (různé látky)", True)
    d = {target.key: Decision(target.key, "reject", proposed_rt=target.sample_rt)}
    p = next(p for p in landmarks(det, decisions=d).pairs if p.key == target.key)
    assert p.status == "rejected" and pair_category(p)[0] != "potvrzená neshoda (různé látky)"


# ---------------------------------------------------------------- refinement 3: common validation set
def test_models_compared_on_common_points():
    det = detect(run_set(lambda t: 0.02 + 0.01 * t)[0])
    _, rm = models_for(det)
    supported = [r for r in rm.summary if r["supported"]]
    ns = {r["common"]["n"] for r in supported}
    assert len(ns) == 1                       # the same points for every model
    assert ns.pop() == rm.n_landmarks - 2     # end points: D/E extrapolate -> excluded for all
    for r in supported:
        assert r["specific"]["n"] >= r["common"]["n"]
    assert row(rm, "E")["coverage_pct"] < 100.0 and row(rm, "C")["coverage_pct"] == 100.0


# ---------------------------------------------------------------- order sensitivity
def _chain_runs(order_of_heights):
    comp = distinct_compounds(1)[0]
    runs = []
    for i, (rt, h) in enumerate(zip((5.00, 5.035, 5.055), order_of_heights)):
        runs.append(drifted_run(f"r{i}", [comp], [rt], lambda t: 0.0, heights=[h], seed=i, minutes=10))
    return runs


def test_file_order_does_not_change_grouping_but_peak_heights_do():
    # align_peaks processes peaks by height. Highest first at 5.000: 5.035 joins (0.035),
    # the mean moves to 5.0175 and 5.055 joins too (0.0375) -> one group spanning 0.055 min.
    # Highest first at 5.055: 5.035 joins, mean 5.045, 5.000 is 0.045 away -> two groups.
    runs = _chain_runs((3 * HEIGHT, 2 * HEIGHT, HEIGHT))
    det = detect(runs)
    probe = AlignmentProbe(det, [r.name for r in runs], 0.04, 0.70)
    base = probe.align(probe.names)
    assert len(base.groups) == 1
    assert compare(base, probe.align(list(reversed(probe.names))), "rev", "x").ari == 1.0
    heights = {("r0", 0): HEIGHT, ("r1", 0): 3 * HEIGHT, ("r2", 0): 9 * HEIGHT}
    other = probe.align(probe.names, height=lambda k: heights[k])
    cond = compare(base, other, "heights", "x")
    assert len(other.groups) == 2 and cond.n_changed == 3 and cond.ari < 1.0


def test_group_range_can_exceed_tolerance():
    runs = _chain_runs((3 * HEIGHT, 2 * HEIGHT, HEIGHT))
    det = detect(runs)
    refs = [PeakRef(i, 0, det.runs[n].peaks[0].rt, det.runs[n].peaks[0].height, det.runs[n].peaks[0].spectrum)
            for i, n in enumerate(det.runs)]
    clusters = align_peaks(refs, 3, 0.04, 0.70, det.sim)
    span = max(m.rt for m in clusters[0].members.values()) - min(m.rt for m in clusters[0].members.values())
    assert span > 0.04                         # 0.055 min under a 0.04 min tolerance (Section 3 of the design)


# ---------------------------------------------------------------- model support and monotonicity
def test_too_few_landmarks_models_not_supported():
    ts, tr = np.array([5.0, 10.0]), np.array([4.9, 9.9])
    for m in ("C", "D", "E"):
        model = fit_model(m, ts, tr, math.nan, (0, 20), P)
        assert not model.supported and model.reason


def test_non_monotonic_mapping_rejected_and_order_conflict_removed():
    ts = np.array([2.0, 4.0, 6.5, 6.0, 9.0, 12.0])     # landmarks 3 and 4 swapped in the sample
    tr = np.array([2.0, 4.0, 6.0, 6.5, 9.0, 12.0])
    e = fit_model("E", ts, tr, math.nan, (0, 14), P)
    assert not e.supported and "nemonotónní" in e.reason
    d = fit_model("D", np.array([1.0, 2.0, 3.0, 4.0]), np.array([1.0, 1.0, 1.0, 1.0]), math.nan, (0, 4),
                  DiagnosticParams(model_d_min_span_pct=0))
    assert not d.supported                               # slope 1 -> f constant -> not increasing
    # In real matching the swapped pair is caught by the order check:
    comps = distinct_compounds(8)
    rts = reference_rts(8)
    ref = drifted_run("ref", comps, rts, lambda t: 0.0, seed=1)
    swap = list(rts)
    swap[3], swap[4] = rts[4] - 0.05, rts[3] + 0.05      # not a smooth drift: order reversed
    peaks = [(c, rt, HEIGHT, SIGMA) for c, rt in zip(comps, swap)]
    from synthetic import make_run
    s1 = make_run("s1", peaks, minutes=20, seed=2)
    lr = landmarks(detect([ref, s1]), params=DiagnosticParams(lm_search_min=3.0))
    assert any(p.status == "order_conflict" for p in lr.pairs)
    used = lr.used()
    assert all(a.sample_rt < b.sample_rt for a, b in zip(used, used[1:]))


def test_extrapolation_flagged_beyond_outer_landmarks():
    ts = np.array([5.0, 7.0, 9.0, 11.0, 13.0])
    model = fit_model("E", ts, ts - 0.1, math.nan, (5, 13), P)
    assert model.extrapolated(np.array([4.0, 8.0, 14.0])).tolist() == [True, False, True]
    assert model.correct(np.array([4.0]))[0] == pytest.approx(3.9)    # constant beyond the ends


# ---------------------------------------------------------------- manual integration evidence (D2)
def test_manual_integration_used_only_with_reference_rt_and_reliable():
    det = detect(run_set(lambda t: 0.05)[0])
    ref_rt = det.runs["ref"].peaks[2].rt
    recs = [ManualRecord("A", "ref", ref_rt), ManualRecord("A", "s1", ref_rt + 0.05),
            ManualRecord("B", "s1", 9.0), ManualRecord("C", "ref", ref_rt), ManualRecord("C", "s2", ref_rt + 0.05, False)]
    pairs, notes = manual_integration_pairs(det, "ref", recs, P)
    assert [p.run for p in pairs] == ["s1"]
    assert any("„B“" in n for n in notes)
    assert pair_category(pairs[0]) == ("ruční integrace (nezávislá)", True)


# ---------------------------------------------------------------- whole workflow and outputs
@pytest.fixture(scope="module")
def workflow(tmp_path_factory):
    """Template -> filled workbook -> analysis -> decision -> second analysis."""
    import importlib.util
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    spec = importlib.util.spec_from_file_location("diagnostika", root / "app" / "diagnostika.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    base = tmp_path_factory.mktemp("diag")
    (base / "data").mkdir()
    runs, _, rts = run_set(lambda t: 0.03 + 0.008 * t, n_samples=3)
    for r in runs:
        save_cdf(r, base / "data" / f"{r.name}.CDF")
    assert entry.main(["--folder", str(base), "--out", str(base / "out"), "--no-open"]) == 0
    wb = load_workbook(base / "vstup.xlsx")
    wb["Soubory"]["C2"] = "x"
    wb["Vnitřní standard"]["B2"] = rts[6]
    ws = wb["Parametry"]
    for r in range(2, ws.max_row + 1):
        if ws.cell(row=r, column=1).value in ("n_permutations", "n_height_draws"):
            ws.cell(row=r, column=3, value=3)
    wb.save(base / "vstup.xlsx")
    assert entry.main(["--folder", str(base), "--out", str(base / "out"), "--no-open"]) == 0
    wb = load_workbook(base / "vstup.xlsx")
    ws = wb["Rozhodnutí"]
    ws.cell(row=6, column=12, value="zamítnout")
    decided_key = ws.cell(row=6, column=1).value
    wb.save(base / "vstup.xlsx")
    assert entry.main(["--folder", str(base), "--out", str(base / "out"), "--no-open"]) == 0
    outs = sorted((base / "out").iterdir())
    return base, outs[-1], decided_key


def test_outputs_carry_version_hashes_seeds_and_decisions(workflow):
    base, out, key = workflow
    record = json.loads((out / "reprodukovatelnost.json").read_text(encoding="utf-8"))
    assert record["version"] == __version__
    assert all(len(f["sha256"]) == 64 for f in record["files"])
    assert record["random_seed"] == P.random_seed and record["condition_seeds"]
    assert record["diagnostic_params"]["n_permutations"] == 3
    assert [d["key"] for d in record["decisions"]] == [key] and record["decisions"][0]["action"] == "zamítnout"
    assert record["decisions"][0]["date"]
    html = (out / "zprava.html").read_text(encoding="utf-8")
    assert "Naměřená pozorování" in html and "Interpretace" in html and __version__ in html


def test_workbook_keeps_precision_and_missing_is_not_zero(workflow):
    _, out, _ = workflow
    wb = load_workbook(out / "diagnostika_vysledky.xlsx")
    assert {"Souhrn", "Vstupy a parametry", "Vnitřní standard", "Orientační body", "Nejisté a zamítnuté",
            "Modely korekce", "Shoda spekter", "Citlivost na pořadí", "Skupiny zarovnání", "Varování a omezení",
            "Metody a citace"} <= set(wb.sheetnames)
    info = {r[0].value: r[1].value for r in wb["Vstupy a parametry"].iter_rows(max_col=2) if r[0].value}
    assert info["Verze"] == __version__
    ws = wb["Orientační body"]
    dts = [c.value for c in ws["D"][3:]]
    assert any(isinstance(v, float) and round(v, 3) != v for v in dts)       # full precision stored
    ws = wb["Modely korekce"]
    unsupported = [r for r in ws.iter_rows(min_row=4, values_only=True) if r[2] == "ne"]
    for r in unsupported:
        assert r[12] is None                                                  # missing metric = empty, not 0


def test_decisions_survive_rewrite_and_are_applied(workflow):
    base, out, key = workflow
    ws = load_workbook(base / "vstup.xlsx")["Rozhodnutí"]
    rows = {ws.cell(row=r, column=1).value: r for r in range(2, ws.max_row + 1)}
    r = rows[key]
    assert ws.cell(row=r, column=12).value == "zamítnout"
    assert ws.cell(row=r, column=15).value                                    # decision dated
    assert "zamítnut" in ws.cell(row=r, column=9).value
    suggestion = [ws2.value for ws2 in load_workbook(base / "vstup.xlsx")["Soubory"]["I"][1:]]
    assert "navrženo (pořadí 1)" in suggestion


def test_originals_are_not_modified(workflow):
    base, _, _ = workflow
    record = json.loads(sorted((base / "out").iterdir())[-1].joinpath("reprodukovatelnost.json").read_text("utf-8"))
    import hashlib
    for f in record["files"]:
        assert hashlib.sha256(open(f["path"], "rb").read()).hexdigest() == f["sha256"]


def test_production_alignment_unchanged_by_the_tool():
    """The tool calls align_peaks; it must give exactly what production gives."""
    from gcms_automat.analysis.table import Analysis
    runs, _, _ = run_set(lambda t: 0.01)
    det = detect(runs)
    probe = AlignmentProbe(det, [r.name for r in runs], 0.04, 0.70)
    ours = probe.align(probe.names)
    prod = Analysis(runs, [], AnalysisParams(fill_replicates=False))
    assert len([g for g in ours.groups]) == prod.stats["clusters"]
    assert prod.stats["peaks"] == sum(len(det.runs[n].peaks) for n in det.runs)


def test_reference_suggestion_prefers_highest_peaks():
    comps = distinct_compounds(6)
    rts = reference_rts(6)
    runs = [drifted_run("low", comps, rts, lambda t: 0.0, seed=1),
            drifted_run("high", comps, rts, lambda t: 0.0, heights=[3 * HEIGHT] * 6, seed=2)]
    inputs = Inputs([RunInfo("low", ""), RunInfo("high", "")], params=DiagnosticParams(n_permutations=0, n_height_draws=0))
    res = analyse(inputs, runs, progress=lambda m: None)
    assert res.reference == "high" and res.reference_source == "suggested"
    assert any("navržený" in w for w in res.warnings)


def test_parameter_input_validation():
    rejected = []
    p = DiagnosticParams.from_dict({"lm_min_similarity": "0,95", "is_search_min": "abc", "save_svg": "ano",
                                    "rt_error_brackets": "0,01 0,05", "lm_min_snr": -5}, rejected)
    assert p.lm_min_similarity == 0.95 and p.save_svg is True and p.rt_error_brackets == [0.01, 0.05]
    assert p.is_search_min == DiagnosticParams().is_search_min and p.lm_min_snr == DiagnosticParams().lm_min_snr
    assert len(rejected) == 2


# ---------------------------------------------------------------- regressions from the independent review
def test_competitor_failing_the_criteria_does_not_demote_a_pair():
    # Accepted 0.95; competitors 0.88 (fails similarity) and 0.94 with S/N 3 (fails S/N).
    ref = [_peak("ref", 0, 5.00, 1)]
    weak = _peak("s1", 2, 5.12, 13)
    weak.snr = 3.0
    smp = [_peak("s1", 0, 5.05, 11), _peak("s1", 1, 5.08, 12), weak]
    det = _FakeDet(ref, smp, {(1, 11): 0.95, (1, 12): 0.88, (1, 13): 0.94, (1, 1): 1})
    lr = match_landmarks(det, reference_eligibility(det, ref, P), "s1", P, {})
    assert [p.status for p in lr.pairs if p.sample.rt == 5.05] == ["accepted"]


def test_admissible_competitor_still_makes_a_pair_uncertain():
    ref = [_peak("ref", 0, 5.00, 1)]
    smp = [_peak("s1", 0, 5.05, 11), _peak("s1", 1, 5.08, 12)]
    det = _FakeDet(ref, smp, {(1, 11): 0.97, (1, 12): 0.93, (1, 1): 1})
    lr = match_landmarks(det, reference_eligibility(det, ref, P), "s1", P, {})
    assert [p.status for p in lr.pairs if p.sample.rt == 5.05] == ["uncertain"]


def _is_inputs(runs, rts, decisions=None, **kw):
    return Inputs([RunInfo(r.name, "", is_reference=(r.name == "ref")) for r in runs], is_rt=rts[6],
                  params=DiagnosticParams(n_permutations=0, n_height_draws=0, **kw), decisions=decisions or {})


def test_is_decision_also_removes_the_is_landmark_from_drift():
    runs, _, rts = run_set(lambda t: 0.05, n_samples=1)
    res = analyse(_is_inputs(runs, rts), runs, progress=lambda m: None)
    key = next(r for r in [res.is_results["s1"]]).pair.key
    d = Decision(key, "non_match", proposed_rt=res.is_results["s1"].pair.sample_rt)
    res = analyse(_is_inputs(runs, rts, {key: d}), runs, progress=lambda m: None)
    assert res.is_results["s1"].status == "non_match"
    assert all(abs(p.ref.rt - res.ref_is.rt) > 1e-9 for p in res.landmarks["s1"].used())


def test_stale_or_implausible_decisions_are_not_applied():
    runs, _, rts = run_set(lambda t: 0.05, n_samples=1)
    res = analyse(_is_inputs(runs, rts), runs, progress=lambda m: None)
    old_key = res.is_results["s1"].pair.key
    # 1. The IS was moved to another compound: the old confirmation no longer matches.
    moved = Inputs(res.inputs.runs, is_rt=rts[2], params=res.inputs.params,
                   decisions={old_key: Decision(old_key, "confirm", proposed_rt=rts[6] + 0.05)})
    res2 = analyse(moved, runs, progress=lambda m: None)
    assert res2.is_results["s1"].status == "accepted"            # automatic, not "manual"
    # 2. A typo (1.5 instead of ~14) and a missing RT are refused with a warning.
    target = res.landmarks["s1"].used()[8]
    bad = {target.key: Decision(target.key, "correct", corrected_rt=1.5)}
    lr = landmarks(detect(runs), decisions=bad)
    assert len(lr.used()) == len(res.landmarks["s1"].used()) and any("nepoužito" in w for w in lr.warnings)
    nan = {target.key: Decision(target.key, "confirm")}
    lr = landmarks(detect(runs), decisions=nan)
    assert len(lr.used()) == len(res.landmarks["s1"].used()) and any("chybí RT" in w for w in lr.warnings)


def test_manual_point_pushing_landmarks_out_of_order_is_warned():
    det = detect(run_set(lambda t: 0.05, n_samples=1)[0])
    wide = DiagnosticParams(lm_search_min=3.0)
    target = landmarks(det, params=wide).used()[6]
    # Inside the (wide) window, but 2.6 min later = after the next two landmarks (spacing 1.23 min).
    d = {target.key: Decision(target.key, "correct", corrected_rt=target.ref.rt + 2.6)}
    lr = landmarks(det, params=wide, decisions=d)
    assert sum(p.status == "order_conflict" for p in lr.pairs) == 2
    assert any("ruční body vyřadily 2" in w for w in lr.warnings)


def test_independent_validation_leaves_the_landmark_out():
    runs, _, rts = run_set(lambda t: 0.02 + 0.01 * t + 0.01 * math.sin(t), n_samples=1)
    det = detect(runs)
    k = det.runs["ref"].peaks[5]
    s = min(det.runs["s1"].peaks, key=lambda p: abs(p.rt - k.rt - 0.05))
    inp = Inputs([RunInfo("ref", "", is_reference=True), RunInfo("s1", "")],
                 params=DiagnosticParams(n_permutations=0, n_height_draws=0),
                 manual=[ManualRecord("X", "ref", k.rt), ManualRecord("X", "s1", s.rt)])
    res = analyse(inp, runs, progress=lambda m: None)
    e_rows = [r for r in res.external_validation if r["model"] == "E"]
    assert e_rows and e_rows[0]["landmark_left_out"] and abs(e_rows[0]["error"]) > 1e-6


def test_confirmed_proposal_is_not_independent_evidence():
    det = detect(run_set(lambda t: 0.05)[0])
    target = landmarks(det).used()[2]
    d = {target.key: Decision(target.key, "confirm", proposed_rt=target.sample_rt)}
    p = next(p for p in landmarks(det, decisions=d).used() if p.key == target.key)
    assert p.status == "manual" and pair_category(p)[1] is False
    d = {target.key: Decision(target.key, "correct", corrected_rt=target.sample_rt)}
    p = next(p for p in landmarks(det, decisions=d).used() if p.key == target.key)
    assert pair_category(p) == ("ručně zadaná shoda", True)


def test_confirmed_is_does_not_bypass_the_twin_rule_for_landmarks():
    comps = distinct_compounds(10)
    rts = reference_rts(10)
    twin = Compound({m: v * (0.9 if i == 1 else 1.0) for i, (m, v) in enumerate(comps[6].spectrum.items())})
    ref = drifted_run("ref", comps, rts, lambda t: 0.0, extra=[(twin, rts[6] + 0.2, HEIGHT, SIGMA)], seed=1)
    s1 = drifted_run("s1", comps, rts, lambda t: 0.05, extra=[(twin, rts[6] + 0.25, HEIGHT, SIGMA)], seed=2)
    runs = [ref, s1]
    inp = Inputs([RunInfo("ref", "", is_reference=True), RunInfo("s1", "")], is_rt=rts[6],
                 params=DiagnosticParams(n_permutations=0, n_height_draws=0))
    res = analyse(inp, runs, progress=lambda m: None)
    pair = res.is_results["s1"].pair
    d = Decision(pair.key, "confirm", proposed_rt=pair.sample_rt)
    inp.decisions = {pair.key: d}
    res = analyse(inp, runs, progress=lambda m: None)
    assert res.is_results["s1"].status == "manual"
    assert all(abs(p.ref.rt - res.ref_is.rt) > 1e-9 for p in res.landmarks["s1"].used())
    assert not any("navržená dvojice" in w for w in res.warnings)
