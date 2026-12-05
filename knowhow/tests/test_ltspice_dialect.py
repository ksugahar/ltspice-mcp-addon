from __future__ import annotations

import json
import math

import numpy as np
import pytest

from ltspice_knowhow.filter_gates import sallen_key_filter_family_gate
from ltspice_knowhow.ltspice_dialect import (
    ac_impedance_drill_plan,
    ac_lowpass_metrics,
    ac_shape_drill_plan,
    check_ac_lowpass_metrics,
    check_behavioral_time_ramp,
    check_current_source_capacitor_metrics,
    check_initial_condition_rows,
    check_save_limited_pulse_rc,
    check_step_sweep_metrics,
    check_subckt_param_rows,
    check_switch_model_pwm,
    compare_measure_and_raw,
    current_source_capacitor_metrics,
    dialect_drill_plans,
    explain_ltspice_dialect,
    explain_ltspice_dialect_json,
    initial_condition_row,
    measure_log_schema_check,
    raw_timing_metrics,
    review_ac_measure_log,
    review_hysteretic_inductor,
    review_sallen_key_family,
    review_step_measure_log,
    run_dialect_static_drill,
    step_sweep_metrics,
    time_reset_segments,
)


# ---------------------------------------------------------------- explain

def test_explain_detects_title_trap_and_missing_switch_model():
    result = explain_ltspice_dialect("S1 in out ctl 0 SWX\nV1 in 0 1\n.op\n.end")
    tags = {row["tag"] for row in result["detected_features"]}
    warnings = {row["tag"] for row in result["warnings"]}
    assert {"title_line_needed", "voltage_switch"} <= tags
    assert {"title_line_needed", "switch_model_missing"} <= warnings
    assert json.loads(explain_ltspice_dialect_json("* t\n.tran 1m\n.end"))["detected_features"]


def test_explain_adds_focus_and_conversion_notes():
    text = "* p\n.param R=1k\nR1 a 0 {R}\n.step param R list 1k 2k\n.end"
    result = explain_ltspice_dialect(text, focus="conversion")
    assert result["focus"] == "conversion"
    assert result["probe_plan"][-1] == "Apply the requested focus: conversion."
    assert any("expression" in note for note in result["conversion_notes"])


def test_static_drill_passes_all_cases():
    report = run_dialect_static_drill()
    assert report["ok"] is True
    assert report["static_passed"] == report["static_total"] == 10


def test_drill_plans_are_runnable_netlists_with_title_and_end():
    plans = dialect_drill_plans()
    assert set(plans) == {"measure_timing", "ac_shape", "ac_impedance", "step_sweep",
                          "initial_condition", "subckt_param", "smoke"}
    netlists = []
    for plan in plans.values():
        if "netlist" in plan:
            netlists.append(plan["netlist"])
        for run in plan.get("runs", []):
            netlists.append(run["netlist"])
    assert len(netlists) == 4 + 3 + 2 + 3
    for text in netlists:
        lines = text.splitlines()
        assert lines[0].startswith("*")
        assert lines[-1] == ".end"
        warnings = {row["tag"] for row in explain_ltspice_dialect(text)["warnings"]}
        assert "title_line_needed" not in warnings
        assert "switch_model_missing" not in warnings


def test_ac_impedance_plan_rejects_nonpositive_inputs():
    assert ac_impedance_drill_plan(current_a=0.0)["ok"] is False
    plan = ac_impedance_drill_plan(current_a=1.0, c_f=1e-6, frequency_hz=1000.0)
    assert math.isclose(plan["expected_magnitude"], 159.15494309189535, rel_tol=1e-12)


# ---------------------------------------------------------------- smoke checkers

def test_smoke_checkers_on_synthetic_traces():
    ok, _ = check_save_limited_pulse_rc(["time", "V(in)", "V(out)"])
    assert ok
    ok, checks = check_save_limited_pulse_rc(["time", "V(in)", "V(out)", "I(R1)"])
    assert not ok and checks["limited_trace_count"] is False

    t = np.linspace(0.0, 2e-3, 1001)
    ok, _ = check_behavioral_time_ramp({"time": t, "V(out)": np.minimum(t / 1e-3, 1.0)})
    assert ok
    ok, _ = check_behavioral_time_ramp({"time": t, "V(out)": 0.5 * np.ones_like(t)})
    assert not ok

    ctl = np.where((t % 0.8e-3) < 0.4e-3, 10.0, 0.0)
    out = np.where(ctl > 5.0, 1000.0 / 1001.0, 1e-3)
    ok, _ = check_switch_model_pwm({"time": t, "V(ctl)": ctl, "V(out)": out})
    assert ok


# ---------------------------------------------------------------- measure timing

def _pulse(t, v1, v2, td, tr, tf, ton, per):
    tau = np.where(t >= td, (t - td) % per, -1.0)
    y = np.full_like(t, v1)
    rise = (tau >= 0) & (tau < tr)
    high = (tau >= tr) & (tau < tr + ton)
    fall = (tau >= tr + ton) & (tau < tr + ton + tf)
    y[rise] = v1 + (v2 - v1) * tau[rise] / tr
    y[high] = v2
    y[fall] = v2 - (v2 - v1) * (tau[fall] - tr - ton) / tf
    return y


def test_raw_timing_metrics_match_measures():
    t = np.linspace(0.0, 5e-3, 50001)
    vin = _pulse(t, 0.0, 1.0, 0.2e-3, 1e-6, 1e-6, 0.8e-3, 2e-3)
    vout = 0.4 * np.ones_like(t)
    raw = raw_timing_metrics({"time": t, "V(in)": vin, "V(out)": vout})
    assert raw["present"] is True
    assert math.isclose(raw["t_rise1"], 0.2e-3 + 0.5e-6, abs_tol=1e-9)
    assert math.isclose(raw["period_from_rise"], 2e-3, abs_tol=1e-9)
    measures = {
        "vin_max": {"value": 1.0},
        "vout_tail": {"value": 0.4},
        "t_rise1": {"at": raw["t_rise1"]},
        "t_rise2": {"at": raw["t_rise2"]},
    }
    comparisons = compare_measure_and_raw(measures, raw)
    assert all(row["ok"] for row in comparisons.values())
    comparisons = compare_measure_and_raw({**measures, "vout_tail": {"value": 0.5}}, raw)
    assert comparisons["vout_tail_measure_vs_raw"]["ok"] is False


def test_raw_timing_metrics_reports_missing_trace():
    assert raw_timing_metrics({"time": [0, 1]})["present"] is False


def test_measure_log_schema_check_requires_expected_names():
    log = "\n".join([
        "vin_max: MAX(v(in))=1 FROM 0 TO 0.005",
        "vout_tail: AVG(v(out))=0.4 FROM 0.004 TO 0.005",
        "t_rise1: v(in)=0.5 AT 0.0002005",
        "t_rise2: v(in)=0.5 AT 0.0022005",
    ])
    result = measure_log_schema_check(log)
    assert result["schema"] == "ltspice-knowhow.measure-log.v1"
    assert result["ok"] is True, result
    partial = measure_log_schema_check(log.splitlines()[0])
    assert partial["ok"] is False
    assert partial["missing_measure_names"] == ["t_rise1", "t_rise2", "vout_tail"]


# ---------------------------------------------------------------- AC

def test_ac_lowpass_metrics_accept_ideal_rc():
    plan = ac_shape_drill_plan(r_ohm=1e3, c_f=100e-9)
    freq = np.logspace(1, 6, 301)
    h = 1.0 / (1.0 + 1j * 2.0 * np.pi * freq * 1e3 * 100e-9)
    metrics = ac_lowpass_metrics({"frequency": freq, "V(in)": np.ones_like(h), "V(out)": h},
                                 plan["fc_expected"])
    checks = check_ac_lowpass_metrics(metrics)
    assert all(row["ok"] for row in checks.values()), checks


def test_ac_lowpass_metrics_reject_wrong_cutoff():
    freq = np.logspace(1, 6, 301)
    h = 1.0 / (1.0 + 1j * freq / 3000.0)
    metrics = ac_lowpass_metrics({"frequency": freq, "V(in)": np.ones_like(h), "V(out)": h},
                                 1591.5494309189535)
    assert check_ac_lowpass_metrics(metrics)["cutoff_frequency"]["ok"] is False


def test_current_source_capacitor_metrics_and_gate():
    freq = np.logspace(0, 5, 501)
    vout = 1j * 1.0 / (2.0 * np.pi * freq * 1e-6)
    metrics = current_source_capacitor_metrics(
        {"frequency": freq, "V(out)": vout}, current_a=1.0, c_f=1e-6, frequency_hz=1000.0)
    assert all(row["ok"] for row in check_current_source_capacitor_metrics(metrics).values())
    flipped = current_source_capacitor_metrics(
        {"frequency": freq, "V(out)": -vout}, current_a=1.0, c_f=1e-6, frequency_hz=1000.0)
    assert check_current_source_capacitor_metrics(flipped)["analytic_phase"]["ok"] is False


def test_current_source_capacitor_gate_requires_magnitude_and_phase():
    good = {
        "present": True,
        "frequency_hz": 1000.0,
        "target_frequency_hz": 1000.0,
        "magnitude_relative_error": 1e-12,
        "phase_abs_error_deg": 0.0,
    }
    assert all(row["ok"] for row in check_current_source_capacitor_metrics(good).values())
    bad = {**good, "phase_abs_error_deg": 180.0}
    assert check_current_source_capacitor_metrics(bad)["analytic_phase"]["ok"] is False


def test_review_ac_measure_log_recovers_magnitude_and_rejects_phase_sign_loss():
    report = review_ac_measure_log("\n".join([
        "mag_vout: mag(V(out)) =(44.0364026328dB,0deg) at 1000",
        "phase_vout: ph(V(out)) =(39.0848501888dB,0deg) at 1000",
    ]))
    rows = {row["name"]: row for row in report["summary"]["measures"]}
    assert report["ok"] is False
    assert report["schema"] == "ltspice-knowhow.measure-log.v1"
    assert report["summary"]["unsafe_ac_measure_names"] == ["phase_vout"]
    assert math.isclose(rows["mag_vout"]["linear_value"], 159.1549430919, rel_tol=1e-10)


def test_review_step_measure_log_uses_public_schema():
    report = review_step_measure_log("")
    assert report["schema"] == "ltspice-knowhow.stepped-measure-log.v1"
    assert report["ok"] is False


# ---------------------------------------------------------------- step / IC / subckt

def _stepped_rc(r_values, c_f=100e-9, t_end=1e-3, n=501):
    times, outs = [], []
    for r in r_values:
        t = np.linspace(0.0, t_end, n)
        times.append(t)
        outs.append(1.0 - np.exp(-t / (r * c_f)))
    return np.concatenate(times), np.concatenate(outs)


def test_step_sweep_segments_and_checks():
    r_values = [1000.0, 2000.0, 5000.0]
    t, v = _stepped_rc(r_values)
    assert time_reset_segments(t) == [(0, 501), (501, 1002), (1002, 1503)]
    metrics = step_sweep_metrics({"time": t, "V(out)": v}, r_values, 100e-9, 1e-3)
    assert metrics["segment_count"] == 3
    checks = check_step_sweep_metrics(metrics, [{"step": i} for i in range(3)], expected_count=3)
    assert all(row["ok"] for row in checks.values()), checks
    checks = check_step_sweep_metrics(metrics, [{"step": 0}], expected_count=3)
    assert checks["log_step_count"]["ok"] is False


def test_initial_condition_rows():
    t = np.linspace(0.0, 1e-3, 501)
    charging = 1.0 - np.exp(-t / 1e-4)
    rows = [
        initial_condition_row("no_ic_op_start", {"time": t, "V(out)": np.ones_like(t)}),
        initial_condition_row("ic_zero_release", {"time": t, "V(out)": charging}),
        initial_condition_row("ic_zero_uic", {"time": t, "V(out)": charging},
                              log_text="Direct Newton iteration...\nSkipping operating point"),
    ]
    checks = check_initial_condition_rows(rows)
    assert all(row["ok"] for row in checks.values()), checks
    rows[2] = initial_condition_row("ic_zero_uic", {"time": t, "V(out)": charging})
    assert check_initial_condition_rows(rows)["uic_log_reports_op_skip"]["ok"] is False


def test_subckt_param_rows():
    expected = 1.0 - math.exp(-1e-3 / (2000.0 * 100e-9))
    rows = [
        {"id": "subckt_param", "end": expected, "raw_present": True, "log_errors": []},
        {"id": "flat_reference", "end": expected, "raw_present": True, "log_errors": []},
    ]
    assert all(row["ok"] for row in check_subckt_param_rows(rows).values())
    rows[0] = {**rows[0], "end": 1.0 - math.exp(-1e-3 / (1000.0 * 100e-9))}
    checks = check_subckt_param_rows(rows)
    assert checks["subckt_matches_flat_end"]["ok"] is False


# ---------------------------------------------------------------- source-native reviews

def _sallen_key_summary():
    rows = [
        {"id": "low_q", "R1_ohm": 10e3, "R2_ohm": 10e3,
         "C1_F": 10e-9, "C2_F": 10e-9, "dc_gain": 1.0,
         "peak_gain": 1.0, "minus3dB_frequency_Hz": 1024.718,
         "gain_at_100k": 1e-4, "ideal_complex_relative_l2_to_20k": 1e-4},
        {"id": "high_q", "R1_ohm": 10e3, "R2_ohm": 10e3,
         "C1_F": 40e-9, "C2_F": 10e-9, "dc_gain": 1.0,
         "peak_gain": 1.15, "minus3dB_frequency_Hz": 1019.0,
         "gain_at_100k": 1e-4, "ideal_complex_relative_l2_to_20k": 1e-4},
    ]
    computed = sallen_key_filter_family_gate(rows, max_minus3db_relative_error=1.0)["rows"]
    for source, item in zip(rows, computed):
        source["minus3dB_frequency_Hz"] = item["ideal_minus3dB_frequency_Hz"]
    return {"source_kind": "source_native_asc", "analysis": "AC Analysis",
            "raw_points": 832, "trace_names": ["V(out_a)", "V(out_b)", "V(out_c)"],
            "direct_newton_failed": True, "gmin_stepping_succeeded": True,
            "solver_completed": True, "solver_version": "26.0", "run_date_utc": "2026-07-11T00:00:00Z",
            "rows": rows}


def test_sallen_key_review_accepts_gmin_recovery_and_raw_family():
    result = review_sallen_key_family(json.dumps(_sallen_key_summary()))
    assert result["schema"] == "ltspice-knowhow.sallen-key-source-review.v1"
    assert result["status"] == "ok"
    assert all(result["checks"].values())
    assert review_sallen_key_family(_sallen_key_summary())["status"] == "ok"


def test_sallen_key_review_rejects_unrecovered_newton_failure():
    summary = _sallen_key_summary()
    summary["gmin_stepping_succeeded"] = False
    summary["solver_completed"] = False
    result = review_sallen_key_family(summary)
    assert result["status"] == "needs_attention"
    assert result["checks"]["gmin_fallback_succeeded"] is False
    assert result["checks"]["solver_completed"] is False


def test_review_reports_malformed_summary_as_error():
    assert review_sallen_key_family("[]")["status"] == "error"
    assert review_hysteretic_inductor("{}")["status"] == "error"


def _cycle(index, closure=0.0004):
    return {
        "cycle_index": index,
        "current_peak_a": 1.1999,
        "total_energy_j": 0.0073183,
        "copper_energy_j": 0.0071953,
        "hysteresis_energy_j": 0.0001230,
        "flux_loop_energy_j": 0.0001230,
        "flux_closure_relative": closure,
    }


def _hysteretic_summary():
    first, second, third = _cycle(1, 0.297), _cycle(2), _cycle(3, 0.0003)
    return {
        "source_kind": "source_native_asc",
        "model_type": "Chan_hysteretic_inductor",
        "analysis": "Transient Analysis",
        "solver_version": "LTspice 26.0.2 for Windows",
        "solver_completed": True,
        "batch_exit_code": 0,
        "gui_started": False,
        "raw_fresh": True,
        "log_fresh": True,
        "raw_points": 323,
        "trace_names": ["time", "V(n001)", "I(I1)", "I(L1)", "L1:flux"],
        "source_sha256": "a" * 64,
        "raw_sha256": "b" * 64,
        "log_sha256": "c" * 64,
        "parameters": {
            "Hc": 2.5, "Bs": 1.23, "Br": 0.62, "Lm": 0.165,
            "area_m2": 112.5e-6, "turns": 1, "rser_ohm": 0.1,
            "current_peak_a": 1.2, "frequency_hz": 10.0, "period_s": 0.1,
        },
        "expected_copper_energy_j": 0.0072,
        "cycle_rows": [first, second, third],
        "steady_cycle_rows": [second, third],
        "voltage_thd_2_to_9": 0.0435,
    }


def test_hysteretic_review_accepts_settled_energy_cycles():
    result = review_hysteretic_inductor(json.dumps(_hysteretic_summary()))
    assert result["schema"] == "ltspice-knowhow.hysteretic-inductor-source-review.v1"
    assert result["status"] == "ok", result
    assert result["public_gate"]["status"] == "ok"


def test_hysteretic_review_rejects_missing_flux_and_wrong_first_cycle_selection():
    summary = _hysteretic_summary()
    summary["trace_names"].remove("L1:flux")
    summary["steady_cycle_rows"] = summary["cycle_rows"][:2]
    result = review_hysteretic_inductor(summary)
    assert result["status"] == "needs_attention"
    assert result["checks"]["raw_has_time_voltage_current_and_flux"] is False
    assert result["checks"]["initial_magnetization_cycle_distinguished"] is False


@pytest.mark.parametrize("name", ["V(OUT)", "v( out )"])
def test_trace_lookup_is_case_and_space_insensitive(name):
    t = np.linspace(0.0, 2e-3, 101)
    ok, _ = check_behavioral_time_ramp({"time": t, name: np.minimum(t / 1e-3, 1.0)})
    assert ok
