"""LTspice dialect explanation, drill plans and offline checkers.

LTspice has a handful of semantics that are easy to miss when a circuit is
otherwise correct: the title-line rule, trace selection with ``.save``,
transient startup and initial-condition handling, behavioral sources,
voltage-controlled switches, source waveform timing, stepped runs, and the
lossy encoding of scalar AC ``.measure`` results.

This module is deliberately offline.  It never launches LTspice.  It offers

* :func:`explain_ltspice_dialect` -- detect dialect features in netlist text
  and return traps, a probe plan, conversion notes and RAW expectations;
* :func:`run_dialect_static_drill` -- a self-check of that detector against
  small author-made netlists;
* ``*_drill_plan`` functions -- tiny netlists with the hypothesis to test and
  the lessons each drill teaches.  Run them with any LTspice runner;
* metric and check functions that judge the resulting ``.log`` text or RAW
  traces passed in by the caller as ``{trace_name: sequence}`` mappings;
* review gates for summaries of source-native runs.

NumPy is only needed by the RAW-trace metric functions and is imported lazily.
"""
from __future__ import annotations

import json
import math
import re
from typing import Any, Mapping, Sequence


Traces = Mapping[str, Sequence[Any]]


FEATURE_RULES: tuple[dict[str, str], ...] = (
    {
        "tag": "tran",
        "pattern": r"(?im)^\s*\.tran\b.*$",
        "meaning": "Transient analysis; read source timing and state initial conditions before predicting waveforms.",
        "watch": "Confirm max timestep is fine enough for switching edges and RC/L time constants.",
    },
    {
        "tag": "tran_startup",
        "pattern": r"(?im)^\s*\.tran\b.*\bstartup\b.*$",
        "meaning": "LTspice ramps independent supplies from zero during transient startup.",
        "watch": "Startup can change expected initial energy and may mask a pure initial-condition experiment.",
    },
    {
        "tag": "tran_uic",
        "pattern": r"(?im)^\s*\.tran\b.*\buic\b.*$",
        "meaning": "UIC skips the operating-point solution and starts from explicit initial conditions.",
        "watch": "Use only when the intended initial state is known; otherwise convergence or unrealistic startup can mislead.",
    },
    {
        "tag": "ac",
        "pattern": r"(?im)^\s*\.ac\b.*$",
        "meaning": "Small-signal AC analysis; the .raw traces are complex frequency-domain values.",
        "watch": "Judge gain and phase versus frequency, not transient time-domain shape.",
    },
    {
        "tag": "save",
        "pattern": r"(?im)^\s*\.save\b.*$",
        "meaning": ".save limits which traces are written to the .raw file.",
        "watch": "A correct simulation can look unobservable if the needed node or branch current was not saved.",
    },
    {
        "tag": "ic",
        "pattern": r"(?im)^\s*\.ic\b.*$",
        "meaning": ".ic requests node initial conditions for transient analysis.",
        "watch": "Check whether the run also uses UIC/startup; each changes how initial states are interpreted.",
    },
    {
        "tag": "include",
        "pattern": r"(?im)^\s*\.(?:include|inc|lib)\b.*$",
        "meaning": "External model/library inclusion; batch runs need the referenced file path to be resolvable.",
        "watch": "Public or portable examples should avoid hidden local library dependencies unless explicitly bundled.",
    },
    {
        "tag": "subckt_definition",
        "pattern": r"(?im)^\s*\.subckt\b.*$",
        "meaning": "Subcircuit definition; pin order and parameter defaults define the local interface.",
        "watch": "When converting, preserve pin order, .ends pairing, and any PARAMS defaults.",
    },
    {
        "tag": "subckt_end",
        "pattern": r"(?im)^\s*\.ends\b.*$",
        "meaning": "Subcircuit terminator; it closes the local scope for element names and parameters.",
        "watch": "Mismatched .subckt/.ends blocks can make later elements part of the wrong scope.",
    },
    {
        "tag": "subckt_instance",
        "pattern": r"(?im)^\s*X\S+\s+.*$",
        "meaning": "X elements instantiate a named subcircuit with positional pins and optional parameter overrides.",
        "watch": "The last bare token before key=value parameters is usually the subcircuit name; pins before it are positional.",
    },
    {
        "tag": "params_clause",
        "pattern": r"(?i)\bPARAMS\s*:",
        "meaning": "LTspice-style subcircuit parameter defaults or overrides are present.",
        "watch": "Brace expressions such as {RVAL} must survive conversion as expressions, not literal text values.",
    },
    {
        "tag": "param",
        "pattern": r"(?im)^\s*\.param\b.*$",
        "meaning": "Parameter definitions feed expressions in values, sources, and models.",
        "watch": "When converting or mutating circuits, keep braces/expressions intact instead of flattening text blindly.",
    },
    {
        "tag": "step",
        "pattern": r"(?im)^\s*\.step\b.*$",
        "meaning": ".step runs a family of simulations over a parameter, model, or source value.",
        "watch": "Raw data may contain stepped plots; comparisons must select or summarize each step intentionally.",
    },
    {
        "tag": "measure",
        "pattern": r"(?im)^\s*\.(?:meas|measure)\b.*$",
        "meaning": ".measure extracts scalar timing, amplitude, or integral metrics from a run.",
        "watch": "The result is in the log, not a waveform trace; parse both .log and .raw when judging success.",
    },
    {
        "tag": "behavioral_source",
        "pattern": r"(?im)^\s*B\S+\s+\S+\s+\S+\s+.*\bV\s*=",
        "meaning": "B sources compute voltage or current from an expression during simulation.",
        "watch": "Expressions with time, if, table, min, max, or discontinuities need waveform checks and often gentle timesteps.",
    },
    {
        "tag": "time_expression",
        "pattern": r"(?i)\btime\b",
        "meaning": "The expression depends explicitly on transient time.",
        "watch": "Do not interpret a time-dependent behavioral source from only an operating-point view.",
    },
    {
        "tag": "if_expression",
        "pattern": r"(?i)\bif\s*\(",
        "meaning": "A conditional expression creates piecewise behavior.",
        "watch": "Check thresholds, hysteresis, and edge transitions in the waveform, not only final values.",
    },
    {
        "tag": "pulse_source",
        "pattern": r"(?i)\bPULSE\s*\(",
        "meaning": "PULSE arguments are low, high, delay, rise, fall, on-time, and period.",
        "watch": "Duty and phase predictions should be checked from edge timing in the .raw file.",
    },
    {
        "tag": "pwl_source",
        "pattern": r"(?i)\bPWL\s*\(",
        "meaning": "PWL sources are explicit time/value breakpoints.",
        "watch": "Ensure breakpoints survive conversion and that interpolation matches the expected slopes.",
    },
    {
        "tag": "voltage_switch",
        "pattern": r"(?im)^\s*S\S+\s+\S+\s+\S+\s+\S+\s+\S+\s+\S+",
        "meaning": "S elements are voltage-controlled switches using a named switch model.",
        "watch": "The output depends on Ron/Roff/Vt/Vh and the controlling node polarity.",
    },
    {
        "tag": "switch_model",
        "pattern": r"(?im)^\s*\.model\s+\S+\s+SW\s*\(",
        "meaning": "An LTspice switch model defines Ron, Roff, threshold, and hysteresis.",
        "watch": "Missing or unrealistic switch models often create convergence or false ideal-switch behavior.",
    },
    {
        "tag": "ground_node",
        "pattern": r"(?im)(?:^|\s)0(?:\s|$)",
        "meaning": "Node 0 is global ground in SPICE/LTspice.",
        "watch": "Floating subcircuits or accidental non-zero ground labels change the operating point.",
    },
)


MEASURE_LOG_SCHEMA = "ltspice-knowhow.measure-log.v1"
STEPPED_MEASURE_LOG_SCHEMA = "ltspice-knowhow.stepped-measure-log.v1"
SALLEN_KEY_REVIEW_SCHEMA = "ltspice-knowhow.sallen-key-source-review.v1"
HYSTERETIC_INDUCTOR_REVIEW_SCHEMA = "ltspice-knowhow.hysteretic-inductor-source-review.v1"


# ----------------------------------------------------------------------
# Dialect explanation and static drill
# ----------------------------------------------------------------------

def explain_ltspice_dialect(text: str, focus: str = "") -> dict[str, Any]:
    """Explain LTspice-specific semantics in a netlist or directive snippet.

    Args:
        text: LTspice/SPICE netlist text, directive block, or source line.
        focus: Optional lens such as ``startup``, ``waveform``, ``conversion``,
            ``measurement``, or ``convergence``.

    Returns:
        Detected dialect features, common traps, and a concrete probe plan for
        checking the interpretation against LTspice output.
    """
    normalized = _normalize_text(text)
    features = _detect_features(normalized)
    warnings = _dialect_warnings(normalized, features)
    tags = {item["tag"] for item in features}
    return {
        "focus": (focus or "").strip(),
        "detected_features": features,
        "warnings": warnings,
        "probe_plan": _probe_plan(tags, focus),
        "conversion_notes": _conversion_notes(tags),
        "raw_expectations": _raw_expectations(tags),
    }


def explain_ltspice_dialect_json(text: str, focus: str = "") -> str:
    """JSON string form of :func:`explain_ltspice_dialect` for tool adapters."""
    return json.dumps(explain_ltspice_dialect(text, focus=focus), ensure_ascii=False, indent=2)


def dialect_static_cases() -> list[dict[str, Any]]:
    """Small netlists with the dialect tags and warnings each must trigger."""
    return [
        {
            "id": "title_line_component_trap",
            "text": "V1 in 0 DC 1\nR1 in out 1k\nC1 out 0 1u\n.tran 0 1m\n.end",
            "expected_tags": ["title_line_needed", "tran", "ground_node"],
            "expected_warnings": ["title_line_needed"],
            "lesson": "A component on line 1 is a title, so the runner should add a leading comment.",
        },
        {
            "id": "save_probe_scope",
            "text": "* save scope\nV1 in 0 PULSE(0 1 0 1u 1u 1m 2m)\nR1 in out 1k\nC1 out 0 100n\n.tran 0 4m 0 2u startup\n.save V(in) V(out)\n.end",
            "expected_tags": ["pulse_source", "tran", "tran_startup", "save"],
            "expected_warnings": ["save_probe_coverage"],
            "lesson": ".save is a deliberate observability contract for waveform checks.",
        },
        {
            "id": "ic_startup_interaction",
            "text": "* ic startup\nV1 in 0 DC 5\nR1 in out 10k\nC1 out 0 1u\n.ic V(out)=3\n.tran 0 5m 0 10u startup\n.end",
            "expected_tags": ["ic", "tran", "tran_startup"],
            "expected_warnings": ["ic_startup_interaction"],
            "lesson": "Startup and explicit ICs must be verified from t=0 waveform data.",
        },
        {
            "id": "behavioral_softstart_time",
            "text": "* bsource softstart\nBSS gate 0 V=min(time/1m,1)\nR1 gate 0 1k\n.tran 0 2m 0 2u\n.save V(gate)\n.end",
            "expected_tags": ["behavioral_source", "time_expression", "tran", "save"],
            "expected_warnings": ["save_probe_coverage"],
            "lesson": "A B-source time ramp should be judged by waveform shape, not just expression text.",
        },
        {
            "id": "switch_model_pair",
            "text": "* switch pair\nVctrl ctl 0 PULSE(0 10 0 1u 1u 0.4m 0.8m)\nV1 in 0 DC 1\nS1 in out ctl 0 SW_MAIN\nRLOAD out 0 1k\n.model SW_MAIN SW(Ron=1 Roff=1Meg Vt=5 Vh=0.5)\n.tran 0 2m 0 2u startup\n.save V(ctl) V(out)\n.end",
            "expected_tags": ["voltage_switch", "switch_model", "pulse_source", "tran_startup", "save"],
            "expected_warnings": ["save_probe_coverage"],
            "lesson": "S elements and .model SW(...) must be carried as one semantic unit.",
        },
        {
            "id": "switch_without_model",
            "text": "* missing switch model\nVctrl ctl 0 DC 10\nV1 in 0 DC 1\nS1 in out ctl 0 SW_MAIN\nRLOAD out 0 1k\n.op\n.end",
            "expected_tags": ["voltage_switch"],
            "expected_warnings": ["switch_model_missing"],
            "lesson": "A missing switch model is a dialect-level failure before circuit reasoning.",
        },
        {
            "id": "measure_log_contract",
            "text": "* measure contract\nV1 in 0 PULSE(0 1 0 1u 1u 1m 2m)\nR1 in out 1k\nC1 out 0 100n\n.tran 0 4m 0 2u\n.meas tran vout_tail AVG V(out) FROM 3m TO 4m\n.end",
            "expected_tags": ["measure", "pulse_source", "tran"],
            "expected_warnings": [],
            "lesson": ".measure values must be read from the log and cross-checked with raw data.",
        },
        {
            "id": "ac_complex_raw",
            "text": "* ac complex raw\nVin in 0 AC 1\nR1 in out 1k\nC1 out 0 100n\n.ac dec 20 10 1Meg\n.save V(in) V(out)\n.end",
            "expected_tags": ["ac", "save"],
            "expected_warnings": ["save_probe_coverage"],
            "lesson": "AC analysis produces complex frequency-domain raw traces.",
        },
        {
            "id": "subckt_param_scope",
            "text": "* subckt param scope\nX1 in out RCELL RVAL=2k\n.subckt RCELL a b PARAMS: RVAL=1k\nR1 a b {RVAL}\n.ends RCELL\n.end",
            "expected_tags": ["subckt_instance", "subckt_definition", "subckt_end", "params_clause"],
            "expected_warnings": [],
            "lesson": "Subcircuit pin order, scope, and PARAMS defaults must survive conversion.",
        },
        {
            "id": "param_step_expression",
            "text": "* param step\n.param RVAL=1k\nV1 in 0 AC 1\nR1 in out {RVAL}\nC1 out 0 100n\n.ac dec 10 10 1Meg\n.step param RVAL list 1k 2k 5k\n.end",
            "expected_tags": ["param", "step"],
            "expected_warnings": [],
            "lesson": "Param and step directives require expression-preserving conversion.",
        },
    ]


def run_dialect_static_drill(max_cases: int = 10) -> dict[str, Any]:
    """Check the dialect detector against :func:`dialect_static_cases`.

    Purely offline; nothing is simulated and nothing is written to disk.
    """
    max_cases = max(1, int(max_cases))
    rows: list[dict[str, Any]] = []
    for case in dialect_static_cases()[:max_cases]:
        analysis = explain_ltspice_dialect(case["text"], focus=case.get("focus", ""))
        tags = {item["tag"] for item in analysis["detected_features"]}
        warnings = {item["tag"] for item in analysis["warnings"]}
        expected_tags = set(case.get("expected_tags", []))
        expected_warnings = set(case.get("expected_warnings", []))
        missing_tags = sorted(expected_tags - tags)
        missing_warnings = sorted(expected_warnings - warnings)
        rows.append({
            "id": case["id"],
            "ok": not missing_tags and not missing_warnings,
            "expected_tags": sorted(expected_tags),
            "detected_tags": sorted(tags),
            "expected_warnings": sorted(expected_warnings),
            "detected_warnings": sorted(warnings),
            "missing_tags": missing_tags,
            "missing_warnings": missing_warnings,
            "lesson": case["lesson"],
        })
    return {
        "ok": all(row["ok"] for row in rows),
        "static_passed": sum(1 for row in rows if row["ok"]),
        "static_total": len(rows),
        "rows": rows,
        "distilled_lessons": _distilled_lessons(rows),
    }


# ----------------------------------------------------------------------
# Executable smoke-case plans and their RAW checkers
# ----------------------------------------------------------------------

def dialect_smoke_cases() -> list[dict[str, Any]]:
    """Three tiny runnable netlists that back the dialect lessons with RAW data.

    Each entry names the checker in this module that judges its RAW traces.
    """
    return [
        {
            "id": "save_limited_pulse_rc",
            "hypothesis": ".save V(in) V(out) should produce only time, V(in), and V(out) traces for a pulse-driven RC.",
            "netlist": "\n".join([
                "* dialect smoke save limited pulse rc",
                "V1 in 0 PULSE(0 1 0 1u 1u 1m 2m)",
                "R1 in out 1k",
                "C1 out 0 100n",
                ".tran 0 4m 0 2u startup",
                ".save V(in) V(out)",
                ".end",
            ]),
            "checker": "check_save_limited_pulse_rc",
        },
        {
            "id": "behavioral_time_ramp",
            "hypothesis": "A B-source using time should ramp from 0 V to about 1 V and then clip.",
            "netlist": "\n".join([
                "* dialect smoke behavioral time ramp",
                "B1 out 0 V=min(time/1m,1)",
                "RLOAD out 0 1k",
                ".tran 0 2m 0 2u",
                ".save V(out)",
                ".end",
            ]),
            "checker": "check_behavioral_time_ramp",
        },
        {
            "id": "switch_model_pwm",
            "hypothesis": "A voltage-controlled switch with a PULSE control should toggle V(out) between low and high states.",
            "netlist": "\n".join([
                "* dialect smoke switch model pwm",
                "VCTRL ctl 0 PULSE(0 10 0 1u 1u 0.4m 0.8m)",
                "V1 in 0 DC 1",
                "S1 in out ctl 0 SW_MAIN",
                "RLOAD out 0 1k",
                ".model SW_MAIN SW(Ron=1 Roff=1Meg Vt=5 Vh=0.5)",
                ".tran 0 2m 0 2u startup",
                ".save V(ctl) V(out)",
                ".end",
            ]),
            "checker": "check_switch_model_pwm",
        },
    ]


def trace_stats(values: Sequence[Any]) -> dict[str, Any]:
    """Compact statistics of a real trace (start, end, extrema, tail mean)."""
    import numpy as np

    y = np.asarray(values, dtype=float)
    y = y[np.isfinite(y)]
    if y.size == 0:
        return {"points": 0}
    tail = y[int(math.floor(0.8 * y.size)):]
    return {
        "points": int(y.size),
        "start": float(y[0]),
        "end": float(y[-1]),
        "min": float(np.min(y)),
        "max": float(np.max(y)),
        "tail20_mean": float(np.mean(tail)) if tail.size else None,
        "pp_p05_p95": float(np.percentile(y, 95) - np.percentile(y, 5)),
    }


def check_save_limited_pulse_rc(trace_names: Sequence[str]) -> tuple[bool, dict[str, Any]]:
    """A ``.save V(in) V(out)`` transient RAW must hold exactly time, V(in), V(out)."""
    names = [_norm_name(name) for name in trace_names]
    expected = {_norm_name("time"), _norm_name("V(in)"), _norm_name("V(out)")}
    checks = {
        "expected_variables": sorted(expected),
        "observed_variables": names,
        "trace_count": len(names),
        "has_expected": sorted(expected - set(names)) == [],
        "limited_trace_count": len(names) == 3,
    }
    return checks["has_expected"] and checks["limited_trace_count"], checks


def check_behavioral_time_ramp(traces: Traces) -> tuple[bool, dict[str, Any]]:
    """``B1 out 0 V=min(time/1m,1)`` should start near 0 V and clip near 1 V."""
    out = _trace_by_name(traces, "V(out)")
    stat = trace_stats(out) if out is not None else {}
    checks = {key: stat.get(key) for key in ("start", "end", "tail20_mean", "max", "points")}
    ok = (
        out is not None
        and _within(stat.get("start"), -0.05, 0.05)
        and _within(stat.get("tail20_mean"), 0.95, 1.05)
        and _within(stat.get("max"), 0.95, 1.05)
    )
    return ok, checks


def check_switch_model_pwm(traces: Traces) -> tuple[bool, dict[str, Any]]:
    """A PULSE-controlled S element should toggle V(out) between two levels."""
    out = _trace_by_name(traces, "V(out)")
    ctl = _trace_by_name(traces, "V(ctl)")
    stat = trace_stats(out) if out is not None else {}
    ctrl = trace_stats(ctl) if ctl is not None else {}
    pp = stat.get("pp_p05_p95")
    checks = {
        "vout_min": stat.get("min"),
        "vout_max": stat.get("max"),
        "vout_pp_p05_p95": pp,
        "ctrl_min": ctrl.get("min"),
        "ctrl_max": ctrl.get("max"),
        "points": stat.get("points"),
    }
    ok = (
        out is not None
        and isinstance(pp, (int, float)) and pp > 0.6
        and _within(ctrl.get("max"), 9.0, 10.5)
    )
    return ok, checks


# ----------------------------------------------------------------------
# .measure timing drill
# ----------------------------------------------------------------------

MEASURE_TIMING_EXPECTED_NAMES = ("vin_max", "vout_tail", "t_rise1", "t_rise2")


def measure_timing_drill_plan() -> dict[str, Any]:
    """Pulse-driven RC with scalar .measure directives to cross-check against RAW."""
    netlist = "\n".join([
        "* ltspice measure timing drill",
        "V1 in 0 PULSE(0 1 0.2m 1u 1u 0.8m 2m)",
        "R1 in out 1k",
        "C1 out 0 100n",
        ".tran 0 5m 0 1u",
        ".save V(in) V(out)",
        ".meas tran vin_max MAX V(in) FROM 0 TO 5m",
        ".meas tran vout_tail AVG V(out) FROM 4m TO 5m",
        ".meas tran t_rise1 WHEN V(in)=0.5 RISE=1",
        ".meas tran t_rise2 WHEN V(in)=0.5 RISE=2",
        ".end",
    ])
    return {
        "id": "measure_timing",
        "netlist": netlist,
        "hypothesis": ".measure log values should agree with raw-derived amplitude and edge timing.",
        "expected_measure_names": list(MEASURE_TIMING_EXPECTED_NAMES),
        "checkers": ["raw_timing_metrics", "compare_measure_and_raw", "measure_log_schema_check"],
        "lessons": [
            ".measure scalar results live in the .log and should be parsed separately from .raw traces.",
            "WHEN measurements report the event time after AT; the equality value is the threshold, not the result.",
            "PULSE edge timing should be checked from threshold crossings in the raw waveform.",
            f"Use the shared {MEASURE_LOG_SCHEMA} schema as the public artifact contract for .measure results.",
        ],
    }


def raw_timing_metrics(traces: Traces) -> dict[str, Any]:
    """Re-measure the timing drill quantities from transient RAW traces."""
    time = _trace_by_name(traces, "time")
    vin = _trace_by_name(traces, "V(in)")
    vout = _trace_by_name(traces, "V(out)")
    if time is None or vin is None or vout is None:
        return {
            "present": False,
            "error": "required traces time, V(in), or V(out) are missing",
            "trace_names": list(traces),
        }
    t, vin_c = _clean_time_trace(time, vin)
    _t2, vout_c = _clean_time_trace(time, vout)
    rising = _rising_crossings(t, vin_c, 0.5)
    falling = _falling_crossings(t, vin_c, 0.5)
    t_rise1 = rising[0] if len(rising) >= 1 else None
    t_rise2 = rising[1] if len(rising) >= 2 else None
    period = (t_rise2 - t_rise1) if t_rise1 is not None and t_rise2 is not None else None
    return {
        "present": True,
        "points": int(len(t)),
        "trace_names": list(traces),
        "vin_max_0_5ms": _window_max(t, vin_c, 0.0, 5e-3),
        "vout_avg_4_5ms": _time_average(t, vout_c, 4e-3, 5e-3),
        "rising_crossings_0p5": rising[:4],
        "falling_crossings_0p5": falling[:4],
        "t_rise1": t_rise1,
        "t_rise2": t_rise2,
        "period_from_rise": period,
        "expected_t_rise1": 0.2e-3 + 0.5e-6,
        "expected_period": 2e-3,
        "duty_fraction_above_0p5": _state_time_fraction(t, vin_c >= 0.5),
    }


def compare_measure_and_raw(
    measures: Mapping[str, Mapping[str, Any]],
    raw: Mapping[str, Any],
) -> dict[str, dict[str, Any]]:
    """Compare parsed .measure rows (by name) with :func:`raw_timing_metrics`."""

    def compare_measure(name: str, raw_key: str, tolerance: float, value_field: str = "value") -> dict[str, Any]:
        m_value = (measures.get(name) or {}).get(value_field)
        r_value = raw.get(raw_key)
        error = (
            abs(float(m_value) - float(r_value))
            if isinstance(m_value, (int, float)) and isinstance(r_value, (int, float))
            else None
        )
        return {"measure": m_value, "raw": r_value, "abs_error": error,
                "tolerance": tolerance, "ok": error is not None and error <= tolerance}

    comparisons = {
        "vin_max_measure_vs_raw": compare_measure("vin_max", "vin_max_0_5ms", 1e-4),
        "vout_tail_measure_vs_raw": compare_measure("vout_tail", "vout_avg_4_5ms", 2e-3),
        "t_rise1_measure_vs_raw": compare_measure("t_rise1", "t_rise1", 2e-6, value_field="at"),
        "t_rise2_measure_vs_raw": compare_measure("t_rise2", "t_rise2", 2e-6, value_field="at"),
    }
    for key, raw_key, expected, tol in [
        ("t_rise1_expected_vs_raw", "t_rise1", raw.get("expected_t_rise1"), 3e-6),
        ("period_expected_vs_raw", "period_from_rise", raw.get("expected_period"), 5e-6),
    ]:
        value = raw.get(raw_key)
        error = (
            abs(float(value) - float(expected))
            if isinstance(value, (int, float)) and isinstance(expected, (int, float))
            else None
        )
        comparisons[key] = {"expected": expected, "raw": value, "abs_error": error,
                            "tolerance": tol, "ok": error is not None and error <= tol}
    return comparisons


def measure_log_schema_check(
    log_text: str,
    expected_names: Sequence[str] = MEASURE_TIMING_EXPECTED_NAMES,
) -> dict[str, Any]:
    """Run the public measure-log parser and require the expected measure names."""
    from ltspice_knowhow.measure import summarize_measure_log

    summary = summarize_measure_log(log_text or "")
    expected = {str(name) for name in expected_names}
    found = {
        str(item.get("name"))
        for item in summary.get("measures", [])
        if isinstance(item, dict) and item.get("name")
    }
    missing = sorted(expected - found)
    return {
        "ok": bool(summary.get("ok")) and not missing,
        "schema": summary.get("schema", MEASURE_LOG_SCHEMA),
        "measure_count": summary.get("measure_count", 0),
        "step_count": summary.get("step_count", 0),
        "expected_measure_names": sorted(expected),
        "missing_measure_names": missing,
        "summary": summary,
    }


# ----------------------------------------------------------------------
# AC drills
# ----------------------------------------------------------------------

def ac_shape_drill_plan(r_ohm: float = 1000.0, c_f: float = 100e-9) -> dict[str, Any]:
    """First-order RC low-pass AC drill and its expected cutoff frequency."""
    r_ohm = max(1e-6, float(r_ohm))
    c_f = max(1e-15, float(c_f))
    fc_expected = 1.0 / (2.0 * math.pi * r_ohm * c_f)
    netlist = "\n".join([
        "* ltspice ac rc lowpass shape drill",
        "Vin in 0 AC 1",
        f"R1 in out {r_ohm:.12g}",
        f"C1 out 0 {c_f:.12g}",
        ".ac dec 60 10 1Meg",
        ".save V(in) V(out)",
        ".end",
    ])
    return {
        "id": "ac_shape",
        "netlist": netlist,
        "r_ohm": r_ohm,
        "c_f": c_f,
        "fc_expected": fc_expected,
        "hypothesis": "RC low-pass AC raw should show -3dB cutoff, -45deg phase, and -20dB/dec high-frequency slope.",
        "checkers": ["ac_lowpass_metrics", "check_ac_lowpass_metrics"],
        "lessons": [
            "AC analysis .raw files are complex; compare transfer-function magnitude and phase, not real values alone.",
            "For a first-order RC low-pass, cutoff should be near 1/(2*pi*R*C), phase near -45 degrees, and high-frequency slope near -20 dB/dec.",
            ".save controls which complex traces are available for transfer-function reconstruction.",
        ],
    }


def ac_lowpass_metrics(traces: Traces, fc_expected: float) -> dict[str, Any]:
    """Transfer-function metrics of V(out)/V(in) from complex AC RAW traces."""
    import numpy as np

    freq_trace = _trace_by_name(traces, "frequency")
    vin_trace = _trace_by_name(traces, "V(in)")
    vout_trace = _trace_by_name(traces, "V(out)")
    if freq_trace is None or vin_trace is None or vout_trace is None:
        return {
            "present": False,
            "error": "required AC traces frequency, V(in), or V(out) are missing",
            "trace_names": list(traces),
        }
    freq = np.asarray(freq_trace).real.astype(float)
    vin = np.asarray(vin_trace, dtype=complex)
    vout = np.asarray(vout_trace, dtype=complex)
    mask = np.isfinite(freq) & (freq > 0.0) & np.isfinite(np.abs(vin)) & (np.abs(vin) > 1e-18)
    freq, vin, vout = freq[mask], vin[mask], vout[mask]
    order = np.argsort(freq)
    freq = freq[order]
    h = (vout / vin)[order]
    db = 20.0 * np.log10(np.maximum(np.abs(h), 1e-300))
    phase_deg = np.unwrap(np.angle(h)) * 180.0 / np.pi
    fc_measured = _estimate_cutoff_from_db(freq, db, -3.010299956639812)
    high_mask = freq >= fc_expected * 10.0
    high_slope = None
    if int(np.count_nonzero(high_mask)) >= 4:
        high_slope = float(np.polyfit(np.log10(freq[high_mask]), db[high_mask], 1)[0])
    low_mask = freq <= fc_expected / 10.0
    low_gain_db = float(np.nanmedian(db[low_mask])) if int(np.count_nonzero(low_mask)) else None
    return {
        "present": True,
        "points": int(freq.size),
        "trace_names": list(traces),
        "f_min": float(freq[0]) if freq.size else None,
        "f_max": float(freq[-1]) if freq.size else None,
        "fc_expected": float(fc_expected),
        "fc_measured": fc_measured,
        "fc_relative_error": (
            abs(fc_measured - fc_expected) / fc_expected if isinstance(fc_measured, (int, float)) else None
        ),
        "mag_db_at_expected_fc": _interp_logx(freq, db, fc_expected),
        "phase_deg_at_expected_fc": _interp_logx(freq, phase_deg, fc_expected),
        "low_gain_db": low_gain_db,
        "high_slope_db_per_dec": high_slope,
        "mag_db_at_max_f": float(db[-1]) if freq.size else None,
        "phase_deg_at_max_f": float(phase_deg[-1]) if freq.size else None,
    }


def check_ac_lowpass_metrics(metrics: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Gate :func:`ac_lowpass_metrics` against the first-order RC expectation."""

    def check_abs(value: Any, target: float, tolerance: float) -> dict[str, Any]:
        error = abs(float(value) - target) if isinstance(value, (int, float)) else None
        return {"value": value, "target": target, "abs_error": error,
                "tolerance": tolerance, "ok": error is not None and error <= tolerance}

    rel = metrics.get("fc_relative_error")
    return {
        "raw_present": {"value": bool(metrics.get("present")), "ok": bool(metrics.get("present"))},
        "cutoff_frequency": {
            "value": metrics.get("fc_measured"),
            "expected": metrics.get("fc_expected"),
            "relative_error": rel,
            "tolerance": 0.03,
            "ok": isinstance(rel, (int, float)) and rel <= 0.03,
        },
        "gain_at_cutoff": check_abs(metrics.get("mag_db_at_expected_fc"), -3.010299956639812, 0.25),
        "phase_at_cutoff": check_abs(metrics.get("phase_deg_at_expected_fc"), -45.0, 4.0),
        "low_frequency_gain": check_abs(metrics.get("low_gain_db"), 0.0, 0.1),
        "high_frequency_slope": check_abs(metrics.get("high_slope_db_per_dec"), -20.0, 2.0),
    }


def ac_impedance_drill_plan(
    current_a: float = 1.0,
    c_f: float = 1e-6,
    frequency_hz: float = 1000.0,
) -> dict[str, Any]:
    """Current-driven capacitor impedance drill.

    The source points from the driven node to ground, so KCL gives
    ``V(out)=+j*I/(omega*C)``.  The plan deliberately emits both ``mag`` and
    ``ph`` measures: magnitude is recoverable from LTspice's dB wrapper, while
    scalar ``ph`` loses its sign and must be rejected by the public log gate.
    """
    current_a = abs(float(current_a))
    c_f = abs(float(c_f))
    frequency_hz = abs(float(frequency_hz))
    if current_a <= 0.0 or c_f <= 0.0 or frequency_hz <= 0.0:
        return {"ok": False, "error": "current_a, c_f, and frequency_hz must be positive"}
    netlist = "\n".join([
        "* source-native current-driven capacitor impedance drill",
        f"I1 n1 0 AC {current_a:.12g}",
        "R1 n1 out 1k",
        f"C1 out 0 {c_f:.12g}",
        f".ac dec 100 {frequency_hz / 1000.0:.12g} {frequency_hz * 100.0:.12g}",
        ".save V(out) I(C1) I(I1)",
        f".meas ac mag_vout FIND mag(V(out)) AT={frequency_hz:.12g}",
        f".meas ac phase_vout FIND ph(V(out)) AT={frequency_hz:.12g}",
        ".end",
    ])
    return {
        "ok": True,
        "id": "ac_impedance",
        "netlist": netlist,
        "current_a": current_a,
        "c_f": c_f,
        "frequency_hz": frequency_hz,
        "expected_magnitude": current_a / (2.0 * math.pi * frequency_hz * c_f),
        "expected_phase_deg": 90.0,
        "expected_unsafe_ac_measure_names": ["phase_vout"],
        "hypothesis": "Complex RAW voltage should match +j*I/(omega*C), and scalar ph() log evidence should be rejected.",
        "checkers": [
            "current_source_capacitor_metrics",
            "check_current_source_capacitor_metrics",
            "review_ac_measure_log",
        ],
        "lessons": [
            "Current-source orientation is part of the impedance phase convention.",
            "For I1 from the driven node to ground, V(out)=+j*I/(omega*C).",
            "LTspice scalar AC ph()/phase() .measure output loses sign in dB wrapping; phase evidence must come from complex RAW.",
            "A source-native run is accepted only when RAW magnitude and phase both match the analytic impedance.",
        ],
    }


def current_source_capacitor_metrics(
    traces: Traces,
    *,
    current_a: float,
    c_f: float,
    frequency_hz: float,
) -> dict[str, Any]:
    """Compare complex V(out) at ``frequency_hz`` with ``+j*I/(omega*C)``."""
    import numpy as np

    freq_trace = _trace_by_name(traces, "frequency")
    vout_trace = _trace_by_name(traces, "V(out)")
    if freq_trace is None or vout_trace is None:
        return {
            "present": False,
            "error": "required AC traces frequency or V(out) are missing",
            "trace_names": list(traces),
        }
    freq = np.asarray(freq_trace).real.astype(float)
    vout = np.asarray(vout_trace, dtype=complex)
    index = int(np.argmin(np.abs(freq - frequency_hz)))
    observed = complex(vout[index])
    expected_magnitude = current_a / (2.0 * math.pi * frequency_hz * c_f)
    observed_magnitude = abs(observed)
    observed_phase_deg = float(np.angle(observed, deg=True))
    return {
        "present": True,
        "trace_names": list(traces),
        "points": int(freq.size),
        "frequency_hz": float(freq[index]),
        "target_frequency_hz": frequency_hz,
        "vout_real": float(observed.real),
        "vout_imag": float(observed.imag),
        "magnitude": observed_magnitude,
        "expected_magnitude": expected_magnitude,
        "magnitude_relative_error": abs(observed_magnitude - expected_magnitude) / expected_magnitude,
        "phase_deg": observed_phase_deg,
        "expected_phase_deg": 90.0,
        "phase_abs_error_deg": abs(observed_phase_deg - 90.0),
        "source_orientation": "I1 driven_node_to_ground",
    }


def check_current_source_capacitor_metrics(metrics: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Require the RAW sample, magnitude and phase to match the analytic impedance."""
    magnitude_error = metrics.get("magnitude_relative_error")
    phase_error = metrics.get("phase_abs_error_deg")
    frequency = metrics.get("frequency_hz")
    target = metrics.get("target_frequency_hz")
    frequency_error = (
        abs(float(frequency) - float(target)) / float(target)
        if isinstance(frequency, (int, float)) and isinstance(target, (int, float)) and target
        else None
    )
    return {
        "raw_present": {"value": bool(metrics.get("present")), "ok": bool(metrics.get("present"))},
        "frequency_sample": {"relative_error": frequency_error, "tolerance": 1e-9,
                             "ok": frequency_error is not None and frequency_error <= 1e-9},
        "analytic_magnitude": {"relative_error": magnitude_error, "tolerance": 1e-9,
                               "ok": isinstance(magnitude_error, (int, float)) and magnitude_error <= 1e-9},
        "analytic_phase": {"abs_error_deg": phase_error, "tolerance_deg": 1e-9,
                           "ok": isinstance(phase_error, (int, float)) and phase_error <= 1e-9},
    }


# ----------------------------------------------------------------------
# .step sweep drill
# ----------------------------------------------------------------------

def step_sweep_drill_plan() -> dict[str, Any]:
    """Stepped RC transient whose RAW must be split at time resets."""
    r_values = [1000.0, 2000.0, 5000.0]
    c_f = 100e-9
    t_end = 1e-3
    netlist = "\n".join([
        "* ltspice step sweep rc drill",
        ".param RVAL=1k",
        "V1 in 0 PULSE(0 1 0 1u 1u 10m 20m)",
        "R1 in out {RVAL}",
        f"C1 out 0 {c_f:.12g}",
        f".tran 0 {t_end:.12g} 0 2u",
        ".step param RVAL list 1k 2k 5k",
        ".save V(out)",
        ".end",
    ])
    return {
        "id": "step_sweep",
        "netlist": netlist,
        "r_values": r_values,
        "c_f": c_f,
        "t_end": t_end,
        "hypothesis": ".step transient raw data should be split at time resets and each RC endpoint should match its stepped R value.",
        "checkers": ["step_sweep_metrics", "check_step_sweep_metrics"],
        "lessons": [
            ".step transient raw files can contain repeated time axes; split at non-increasing time before judging waveform shape.",
            "The .log records concrete stepped parameter values, which should be paired with raw segments.",
            "For stepped RC charging, larger R should produce a slower endpoint at the same transient stop time.",
        ],
    }


def step_sweep_metrics(
    traces: Traces,
    r_values: Sequence[float],
    c_f: float,
    t_end: float,
) -> dict[str, Any]:
    """Split stepped transient RAW at time resets and score each RC endpoint."""
    import numpy as np

    time_trace = _trace_by_name(traces, "time")
    out_trace = _trace_by_name(traces, "V(out)")
    if time_trace is None or out_trace is None:
        return {
            "present": False,
            "error": "required traces time or V(out) are missing",
            "trace_names": list(traces),
        }
    time = np.asarray(time_trace, dtype=float)
    out = np.asarray(out_trace, dtype=float)
    mask = np.isfinite(time) & np.isfinite(out)
    time, out = time[mask], out[mask]
    segments = []
    for index, (start, end) in enumerate(time_reset_segments(time)):
        t_seg = time[start:end]
        y_seg = out[start:end]
        if t_seg.size <= 0:
            continue
        r_value = float(r_values[index]) if index < len(r_values) else None
        expected = 1.0 - math.exp(-float(t_end) / (r_value * c_f)) if r_value else None
        end_value = float(y_seg[-1])
        segments.append({
            "index": index,
            "points": int(t_seg.size),
            "time_start": float(t_seg[0]),
            "time_end": float(t_seg[-1]),
            "r_ohm": r_value,
            "tau_s": float(r_value * c_f) if r_value else None,
            "vout_start": float(y_seg[0]),
            "vout_end": end_value,
            "vout_max": float(np.nanmax(y_seg)),
            "expected_end_ideal_step": expected,
            "end_abs_error": abs(end_value - expected) if expected is not None else None,
        })
    return {
        "present": True,
        "trace_names": list(traces),
        "points": int(time.size),
        "segment_count": len(segments),
        "segments": segments,
    }


def check_step_sweep_metrics(
    metrics: Mapping[str, Any],
    log_steps: Sequence[Any],
    expected_count: int,
) -> dict[str, dict[str, Any]]:
    """Gate segment count, log step count, monotonic endpoints and RC accuracy."""
    segments = metrics.get("segments") if isinstance(metrics.get("segments"), list) else []
    ends = [item.get("vout_end") for item in segments if isinstance(item.get("vout_end"), (int, float))]
    errors = [item.get("end_abs_error") for item in segments if isinstance(item.get("end_abs_error"), (int, float))]
    monotonic = all(float(ends[i]) > float(ends[i + 1]) for i in range(len(ends) - 1)) if len(ends) >= 2 else False
    max_error = max(errors) if errors else None
    return {
        "raw_present": {"value": bool(metrics.get("present")), "ok": bool(metrics.get("present"))},
        "segment_count": {"value": len(segments), "expected": expected_count, "ok": len(segments) == expected_count},
        "log_step_count": {"value": len(log_steps), "expected": expected_count, "ok": len(log_steps) == expected_count},
        "endpoints_monotonic_with_r": {"values": ends, "ok": monotonic},
        "endpoint_expected_error": {
            "max_abs_error": max_error,
            "tolerance": 0.03,
            "ok": isinstance(max_error, (int, float)) and max_error <= 0.03,
        },
    }


def time_reset_segments(time: Sequence[Any]) -> list[tuple[int, int]]:
    """Index ranges of a stepped time axis, split where time stops increasing."""
    import numpy as np

    t = np.asarray(time, dtype=float)
    if t.size <= 0:
        return []
    resets = list(np.where(np.diff(t) <= 0.0)[0] + 1)
    bounds = [0] + [int(item) for item in resets] + [int(t.size)]
    return [(bounds[i], bounds[i + 1]) for i in range(len(bounds) - 1) if bounds[i + 1] > bounds[i]]


# ----------------------------------------------------------------------
# Initial-condition and subcircuit-parameter drills
# ----------------------------------------------------------------------

def initial_condition_drill_plan() -> dict[str, Any]:
    """Three RC transients: no IC, ``.ic`` release, and ``.ic`` with UIC."""
    cases = [
        ("no_ic_op_start", "", ".tran 0 1m 0 2u"),
        ("ic_zero_release", ".ic V(out)=0", ".tran 0 1m 0 2u"),
        ("ic_zero_uic", ".ic V(out)=0", ".tran 0 1m 0 2u uic"),
    ]
    runs = []
    for case_id, ic_line, tran_line in cases:
        lines = [
            f"* ltspice initial condition drill {case_id}",
            "V1 in 0 DC 1",
            "R1 in out 1k",
            "C1 out 0 100n",
        ]
        if ic_line:
            lines.append(ic_line)
        lines += [tran_line, ".save V(out)", ".end"]
        runs.append({"id": case_id, "netlist": "\n".join(lines)})
    return {
        "id": "initial_condition",
        "runs": runs,
        "hypothesis": "Compare no-IC operating-point start, .ic transient release, and UIC OP-skip behavior.",
        "row_fields": ["id", "start", "end", "tail20_mean", "op_skipped", "raw_present"],
        "checkers": ["initial_condition_row", "check_initial_condition_rows"],
        "lessons": [
            "Without explicit .ic, a DC-fed RC capacitor starts from the operating-point value.",
            ".ic V(node)=... can force the transient initial node value, so waveform-shape checks must inspect t=0.",
            "UIC is visible in the log as an operating-point skip; parse the log when distinguishing OP-driven and IC-driven starts.",
        ],
    }


def initial_condition_row(case_id: str, traces: Traces | None, log_text: str = "") -> dict[str, Any]:
    """Build one row for :func:`check_initial_condition_rows` from RAW and log."""
    out = _trace_by_name(traces or {}, "V(out)")
    stat = trace_stats(out) if out is not None else {}
    return {
        "id": case_id,
        "start": stat.get("start"),
        "end": stat.get("end"),
        "tail20_mean": stat.get("tail20_mean"),
        "op_skipped": "skipping operating point" in (log_text or "").lower(),
        "raw_present": out is not None,
    }


def check_initial_condition_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Gate the three initial-condition runs against the expected start states."""
    by_id = {row.get("id"): row for row in rows}
    no_ic = by_id.get("no_ic_op_start", {})
    ic = by_id.get("ic_zero_release", {})
    uic = by_id.get("ic_zero_uic", {})
    return {
        "all_raw_present": {
            "value": [row.get("raw_present") for row in rows],
            "ok": bool(rows) and all(bool(row.get("raw_present")) for row in rows),
        },
        "no_ic_starts_at_operating_point": {"start": no_ic.get("start"), "ok": _within(no_ic.get("start"), 0.99, 1.01)},
        "ic_starts_at_requested_zero": {"start": ic.get("start"), "ok": _within(ic.get("start"), -0.01, 0.01)},
        "uic_starts_at_requested_zero": {"start": uic.get("start"), "ok": _within(uic.get("start"), -0.01, 0.01)},
        "ic_cases_settle_to_dc_source": {
            "ends": [ic.get("end"), uic.get("end")],
            "ok": _within(ic.get("end"), 0.98, 1.01) and _within(uic.get("end"), 0.98, 1.01),
        },
        "uic_log_reports_op_skip": {"value": uic.get("op_skipped"), "ok": bool(uic.get("op_skipped"))},
    }


def subckt_param_drill_plan() -> dict[str, Any]:
    """Subcircuit with PARAMS override versus the equivalent flat RC."""
    subckt_netlist = "\n".join([
        "* ltspice subckt param drill",
        "Vin in 0 PULSE(0 1 0 1u 1u 10m 20m)",
        "X1 in out RCELL RVAL=2k CVAL=100n",
        ".subckt RCELL a b PARAMS: RVAL=1k CVAL=100n",
        "R1 a b {RVAL}",
        "C1 b 0 {CVAL}",
        ".ends RCELL",
        ".tran 0 1m 0 2u",
        ".save V(out)",
        ".end",
    ])
    flat_netlist = "\n".join([
        "* ltspice flat rc reference for subckt param drill",
        "Vin in 0 PULSE(0 1 0 1u 1u 10m 20m)",
        "R1 in out 2k",
        "C1 out 0 100n",
        ".tran 0 1m 0 2u",
        ".save V(out)",
        ".end",
    ])
    return {
        "id": "subckt_param",
        "runs": [
            {"id": "subckt_param", "netlist": subckt_netlist},
            {"id": "flat_reference", "netlist": flat_netlist},
        ],
        "hypothesis": "Subcircuit parameter overrides should match the equivalent flat RC circuit.",
        "row_fields": ["id", "start", "end", "tail20_mean", "raw_present", "log_errors"],
        "checkers": ["check_subckt_param_rows"],
        "lessons": [
            "LTspice X instances pass positional pins first, then optional key=value parameter overrides.",
            "PARAMS defaults inside .subckt are local defaults; instance overrides should preserve engineering suffixes.",
            "Subcircuit conversion should be regression-checked against an equivalent flat netlist when possible.",
        ],
    }


def check_subckt_param_rows(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Require the subcircuit endpoint to match the flat reference and RC theory."""
    by_id = {row.get("id"): row for row in rows}
    sub_end = by_id.get("subckt_param", {}).get("end")
    flat_end = by_id.get("flat_reference", {}).get("end")
    end_diff = (
        abs(float(sub_end) - float(flat_end))
        if isinstance(sub_end, (int, float)) and isinstance(flat_end, (int, float))
        else None
    )
    expected_end = 1.0 - math.exp(-1e-3 / (2000.0 * 100e-9))
    expected_error = abs(float(sub_end) - expected_end) if isinstance(sub_end, (int, float)) else None
    return {
        "all_raw_present": {
            "value": [row.get("raw_present") for row in rows],
            "ok": bool(rows) and all(bool(row.get("raw_present")) for row in rows),
        },
        "no_log_errors": {
            "value": [row.get("log_errors") for row in rows],
            "ok": all(not row.get("log_errors") for row in rows),
        },
        "subckt_matches_flat_end": {
            "subckt_end": sub_end, "flat_end": flat_end, "abs_error": end_diff, "tolerance": 1e-6,
            "ok": isinstance(end_diff, (int, float)) and end_diff <= 1e-6,
        },
        "subckt_matches_expected_rc_end": {
            "subckt_end": sub_end, "expected": expected_end, "abs_error": expected_error, "tolerance": 0.001,
            "ok": isinstance(expected_error, (int, float)) and expected_error <= 0.001,
        },
    }


def dialect_drill_plans() -> dict[str, dict[str, Any]]:
    """All runnable drill plans keyed by id, for a caller-supplied runner."""
    return {
        "measure_timing": measure_timing_drill_plan(),
        "ac_shape": ac_shape_drill_plan(),
        "ac_impedance": ac_impedance_drill_plan(),
        "step_sweep": step_sweep_drill_plan(),
        "initial_condition": initial_condition_drill_plan(),
        "subckt_param": subckt_param_drill_plan(),
        "smoke": {"id": "smoke", "runs": dialect_smoke_cases()},
    }


# ----------------------------------------------------------------------
# Review gates for log text and source-native run summaries
# ----------------------------------------------------------------------

def review_step_measure_log(log_text: str) -> dict[str, Any]:
    """Review stepped LTspice measure tables through the public-safe schema."""
    from ltspice_knowhow.measure import summarize_stepped_measure_log

    summary = summarize_stepped_measure_log(log_text or "")
    return {
        "ok": bool(summary.get("ok")),
        "schema": summary.get("schema", STEPPED_MEASURE_LOG_SCHEMA),
        "summary": summary,
        "learning_rules": [
            "Pair each Measurement row with the concrete .step assignment by one-based step index.",
            "Reject incomplete tables before fitting trends or selecting an optimum.",
            "Keep dB magnitude and phase as separate numeric observables.",
        ],
    }


def review_ac_measure_log(log_text: str) -> dict[str, Any]:
    """Gate scalar AC measures before they are used as physical evidence."""
    from ltspice_knowhow.measure import summarize_measure_log

    summary = summarize_measure_log(log_text or "")
    return {
        "ok": bool(summary.get("ok")),
        "schema": summary.get("schema", MEASURE_LOG_SCHEMA),
        "summary": summary,
        "learning_rules": [
            "Recover linear magnitude from a mag()/abs() dB wrapper only when the expression identifies that scalar.",
            "Reject ph()/phase() scalar AC measures because dB wrapping removes the sign.",
            "Use the complex RAW trace for signed phase and impedance validation.",
        ],
    }


def review_sallen_key_family(summary: Mapping[str, Any] | str) -> dict[str, Any]:
    """Review a source-native active-filter AC RAW summary and convergence log.

    ``summary`` is a mapping (or its JSON text) with ``source_kind``,
    ``analysis``, ``raw_points``, ``trace_names``, convergence flags,
    ``solver_version``, ``run_date_utc`` and the filter ``rows`` accepted by
    :func:`ltspice_knowhow.filter_gates.sallen_key_filter_family_gate`.
    """
    try:
        data = _as_summary(summary)
        from ltspice_knowhow.filter_gates import sallen_key_filter_family_gate

        public_gate = sallen_key_filter_family_gate(data.get("rows") or [])
        trace_names = set(data.get("trace_names") or [])
        checks = {
            "source_native_asc": data.get("source_kind") == "source_native_asc",
            "ac_analysis": data.get("analysis") == "AC Analysis",
            "raw_points_present": isinstance(data.get("raw_points"), int) and data["raw_points"] >= 100,
            "three_named_outputs": {"V(out_a)", "V(out_b)", "V(out_c)"}.issubset(trace_names),
            "direct_newton_failure_recorded": data.get("direct_newton_failed") is True,
            "gmin_fallback_succeeded": data.get("gmin_stepping_succeeded") is True,
            "solver_completed": data.get("solver_completed") is True,
            "public_filter_gate_passed": public_gate.get("status") == "ok",
            "solver_version_recorded": bool(str(data.get("solver_version") or "").strip()),
            "run_date_recorded": bool(str(data.get("run_date_utc") or "").strip()),
        }
        return {
            "schema": SALLEN_KEY_REVIEW_SCHEMA,
            "ok": all(checks.values()),
            "status": "ok" if all(checks.values()) else "needs_attention",
            "checks": checks,
            "issues": [name for name, ok in checks.items() if not ok],
            "public_gate": public_gate,
            "lesson": "A failed direct Newton attempt is not a failed run when the logged Gmin fallback converges and fresh RAW evidence passes.",
        }
    except Exception as exc:
        return {"schema": SALLEN_KEY_REVIEW_SCHEMA, "status": "error", "ok": False,
                "error": f"{type(exc).__name__}: {exc}"}


def review_hysteretic_inductor(summary: Mapping[str, Any] | str) -> dict[str, Any]:
    """Review a source-native nonlinear (Chan) inductor RAW/log summary.

    The summary carries run flags, trace names, SHA-256 digests, the model
    parameters, all cycle rows and the steady cycle rows accepted by
    :func:`ltspice_knowhow.hysteresis_gate.hysteretic_inductor_cycle_gate`.
    """
    try:
        data = _as_summary(summary)
        from ltspice_knowhow.hysteresis_gate import hysteretic_inductor_cycle_gate

        parameters = data.get("parameters") or {}
        steady_rows = data.get("steady_cycle_rows") or []
        all_cycles = data.get("cycle_rows") or []
        public_gate = hysteretic_inductor_cycle_gate(
            steady_rows,
            expected_current_peak_a=float(parameters.get("current_peak_a")),
            expected_copper_energy_j=float(data.get("expected_copper_energy_j")),
            voltage_thd=float(data.get("voltage_thd_2_to_9")),
        )
        traces = set(data.get("trace_names") or [])
        digests = [str(data.get(key) or "") for key in ("source_sha256", "raw_sha256", "log_sha256")]
        checks = {
            "source_native_asc": data.get("source_kind") == "source_native_asc",
            "chan_hysteretic_model": data.get("model_type") == "Chan_hysteretic_inductor",
            "transient_analysis": data.get("analysis") == "Transient Analysis",
            "batch_completed_without_gui": (
                data.get("batch_exit_code") == 0
                and data.get("gui_started") is False
                and data.get("solver_completed") is True
            ),
            "raw_and_log_fresh": data.get("raw_fresh") is True and data.get("log_fresh") is True,
            "raw_has_time_voltage_current_and_flux": {"time", "V(n001)", "I(L1)", "L1:flux"}.issubset(traces),
            "raw_points_sufficient": isinstance(data.get("raw_points"), int) and data["raw_points"] >= 300,
            "source_raw_log_digests_recorded": all(
                len(value) == 64 and all(ch in "0123456789abcdef" for ch in value.lower())
                for value in digests
            ),
            "physical_chan_parameters_recorded": (
                float(parameters.get("Hc", 0)) > 0
                and float(parameters.get("Bs", 0)) >= float(parameters.get("Br", 0)) > 0
                and float(parameters.get("Lm", 0)) > 0
                and float(parameters.get("area_m2", 0)) > 0
                and int(parameters.get("turns", 0)) >= 1
                and float(parameters.get("rser_ohm", 0)) > 0
            ),
            "period_matches_frequency": abs(
                float(parameters.get("period_s", 0)) * float(parameters.get("frequency_hz", 0)) - 1.0
            ) <= 1.0e-12,
            "initial_magnetization_cycle_distinguished": (
                len(all_cycles) >= 3
                and float(all_cycles[0].get("flux_closure_relative", 0)) > 0.1
                and [int(row.get("cycle_index", 0)) for row in steady_rows] == [2, 3]
            ),
            "public_cycle_energy_gate_passed": public_gate.get("status") == "ok",
            "solver_version_recorded": bool(str(data.get("solver_version") or "").strip()),
        }
        return {
            "schema": HYSTERETIC_INDUCTOR_REVIEW_SCHEMA,
            "ok": all(checks.values()),
            "status": "ok" if all(checks.values()) else "needs_attention",
            "checks": checks,
            "issues": [name for name, ok in checks.items() if not ok],
            "public_gate": public_gate,
            "lesson": (
                "Do not demand flux closure from the initially demagnetized first cycle. "
                "Gate settled cycles by terminal-minus-copper energy, flux-loop area, "
                "closure, repeatability, and nonlinear voltage harmonics."
            ),
        }
    except Exception as exc:
        return {"schema": HYSTERETIC_INDUCTOR_REVIEW_SCHEMA, "status": "error", "ok": False,
                "error": f"{type(exc).__name__}: {exc}"}


# ----------------------------------------------------------------------
# Internal helpers
# ----------------------------------------------------------------------

def _as_summary(summary: Mapping[str, Any] | str) -> dict[str, Any]:
    data = json.loads(summary) if isinstance(summary, str) else summary
    if not isinstance(data, Mapping):
        raise ValueError("summary must be an object")
    return dict(data)


def _normalize_text(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def _detect_features(text: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    first = _first_nonempty_line(text)
    if first and not first.lstrip().startswith("*"):
        found.append({
            "tag": "title_line_needed",
            "evidence": first[:160],
            "meaning": "The first physical line of a SPICE netlist is the title and is not simulated as a component.",
            "watch": "Insert a comment/title line before the first source, part, or directive.",
        })
    for rule in FEATURE_RULES:
        match = re.search(rule["pattern"], text)
        if match:
            found.append({
                "tag": rule["tag"],
                "evidence": _short_line(match.group(0)),
                "meaning": rule["meaning"],
                "watch": rule["watch"],
            })
    return found


def _dialect_warnings(text: str, features: list[dict[str, Any]]) -> list[dict[str, str]]:
    tags = {item["tag"] for item in features}
    warnings: list[dict[str, str]] = []
    if "title_line_needed" in tags:
        warnings.append({"tag": "title_line_needed",
                         "warning": "Line 1 will be treated as a title. Add a leading '*' title/comment line before running."})
    if "save" in tags:
        warnings.append({"tag": "save_probe_coverage",
                         "warning": ".save narrows .raw traces; explicitly save every node/current needed for waveform-shape checks."})
    if "ic" in tags and "tran_startup" in tags:
        warnings.append({"tag": "ic_startup_interaction",
                         "warning": ".ic and .tran startup can pull in different directions. Verify the actual t=0 state in .raw."})
    if "time_expression" in tags and "tran" not in tags:
        warnings.append({"tag": "time_without_tran",
                         "warning": "A time-dependent expression needs transient context; .op alone cannot prove its behavior."})
    if "voltage_switch" in tags and "switch_model" not in tags:
        warnings.append({"tag": "switch_model_missing",
                         "warning": "S elements require a matching .model ... SW(...). Missing models fail or behave unlike the intent."})
    if "pulse_source" in tags and "tran" not in tags:
        warnings.append({"tag": "pulse_without_tran",
                         "warning": "PULSE timing is only meaningful in transient simulation."})
    if ".end" not in text.lower() and "\n" in text:
        warnings.append({"tag": "missing_end",
                         "warning": "A complete netlist should end with .end for portable batch execution."})
    return warnings


def _probe_plan(tags: set[str], focus: str) -> list[str]:
    plan = ["Run LTspice and inspect both .raw variables and .log messages."]
    if "save" in tags:
        plan.append("Check that .raw contains every trace named by the operation-reading probe plan.")
    if "tran_startup" in tags or "ic" in tags:
        plan.append("Compare start, early transient, and tail statistics to distinguish startup ramp from stored-energy IC behavior.")
    if "behavioral_source" in tags or "time_expression" in tags:
        plan.append("Sample the behavioral-source output over time and check monotonicity, clipping, or threshold crossings.")
    if "pulse_source" in tags or "voltage_switch" in tags:
        plan.append("Measure edge timing, duty, and output high/low levels from the waveform, not only from text parameters.")
    if "measure" in tags:
        plan.append("Parse the .log for .measure values and compare them with raw-derived metrics.")
    if "step" in tags:
        plan.append("Split stepped .raw data at time or frequency resets, then judge each step separately.")
    if "subckt_definition" in tags or "subckt_instance" in tags:
        plan.append("Check subcircuit pin order and parameter overrides against a small flat-equivalent reference when possible.")
    if focus:
        plan.append(f"Apply the requested focus: {focus}.")
    return plan


def _conversion_notes(tags: set[str]) -> list[str]:
    notes: list[str] = []
    if "param" in tags or "step" in tags:
        notes.append("Preserve expression strings and parameter names during CIR/ASC/schemdraw conversion.")
    if "behavioral_source" in tags:
        notes.append("Do not coerce B-source expressions into simple DC sources; keep the expression and its node polarity.")
    if "subckt_definition" in tags or "subckt_instance" in tags:
        notes.append("Preserve .subckt/.ends scope, X-instance pin order, and PARAMS/default override expressions.")
    if "voltage_switch" in tags:
        notes.append("Carry the S element and .model pair together; either one alone is incomplete.")
    if "pwl_source" in tags or "pulse_source" in tags:
        notes.append("Keep source waveform arguments ordered and unit-suffixed; order changes alter circuit timing.")
    return notes


def _raw_expectations(tags: set[str]) -> list[str]:
    expectations: list[str] = []
    if "save" in tags:
        expectations.append(".raw trace count should match the saved observable set plus time/frequency.")
    if "behavioral_source" in tags and "time_expression" in tags:
        expectations.append("A time-ramp B source should show a time-correlated waveform, often monotonic until clipped.")
    if "pulse_source" in tags:
        expectations.append("PULSE-driven nodes should show low/high plateaus and transitions at delay plus period multiples.")
    if "voltage_switch" in tags:
        expectations.append("Switch output should follow the control threshold with Ron/Roff-limited levels.")
    if "step" in tags:
        expectations.append("Stepped runs may contain repeated axes in one .raw file; segment before computing settling or gain.")
    if not expectations:
        expectations.append("Confirm a .raw file is present and contains the predicted output node or branch current.")
    return expectations


def _estimate_cutoff_from_db(freq: Any, db: Any, target_db: float) -> float | None:
    import numpy as np

    f = np.asarray(freq, dtype=float)
    y = np.asarray(db, dtype=float)
    if f.size < 2:
        return None
    for i in range(1, f.size):
        y0 = float(y[i - 1])
        y1 = float(y[i])
        if (y0 >= target_db >= y1) or (y0 <= target_db <= y1):
            if y1 == y0:
                return float(f[i])
            x0 = float(np.log10(f[i - 1]))
            x1 = float(np.log10(f[i]))
            frac = (target_db - y0) / (y1 - y0)
            return float(10.0 ** (x0 + frac * (x1 - x0)))
    return float(f[int(np.nanargmin(np.abs(y - target_db)))])


def _interp_logx(x: Any, y: Any, target_x: float) -> float | None:
    import numpy as np

    xs = np.asarray(x, dtype=float)
    ys = np.asarray(y, dtype=float)
    if xs.size < 2 or target_x < float(xs[0]) or target_x > float(xs[-1]):
        return None
    return float(np.interp(np.log10(target_x), np.log10(xs), ys))


def _trace_by_name(traces: Traces, name: str) -> Any:
    target = _norm_name(name)
    for key, value in traces.items():
        if _norm_name(key) == target:
            return value
    return None


def _clean_time_trace(time: Any, values: Any) -> tuple[Any, Any]:
    import numpy as np

    t = np.asarray(time, dtype=float)
    y = np.asarray(values, dtype=float)
    mask = np.isfinite(t) & np.isfinite(y)
    t, y = t[mask], y[mask]
    if t.size > 1:
        keep = np.concatenate(([True], np.diff(t) > 0.0))
        t, y = t[keep], y[keep]
    return t, y


def _window_grid(time: Any, values: Any, start: float, end: float) -> tuple[Any, Any]:
    import numpy as np

    if end <= start or len(time) < 2:
        return None, None
    t = np.asarray(time, dtype=float)
    y = np.asarray(values, dtype=float)
    if start < float(t[0]) or end > float(t[-1]):
        return None, None
    inside = (t > start) & (t < end)
    grid = np.concatenate(([start], t[inside], [end]))
    return grid, np.interp(grid, t, y)


def _time_average(time: Any, values: Any, start: float, end: float) -> float | None:
    grid, y = _window_grid(time, values, start, end)
    if grid is None or y is None or grid.size < 2:
        return None
    area = float(((y[1:] + y[:-1]) * 0.5 * (grid[1:] - grid[:-1])).sum())
    return area / float(end - start)


def _window_max(time: Any, values: Any, start: float, end: float) -> float | None:
    grid, y = _window_grid(time, values, start, end)
    if grid is None or y is None or grid.size <= 0:
        return None
    return float(y.max())


def _rising_crossings(time: Any, values: Any, threshold: float) -> list[float]:
    crossings: list[float] = []
    for i in range(1, len(time)):
        y0, y1 = float(values[i - 1]), float(values[i])
        if y0 < threshold <= y1 and y1 != y0:
            t0, t1 = float(time[i - 1]), float(time[i])
            crossings.append(t0 + (threshold - y0) * (t1 - t0) / (y1 - y0))
    return crossings


def _falling_crossings(time: Any, values: Any, threshold: float) -> list[float]:
    crossings: list[float] = []
    for i in range(1, len(time)):
        y0, y1 = float(values[i - 1]), float(values[i])
        if y0 > threshold >= y1 and y1 != y0:
            t0, t1 = float(time[i - 1]), float(time[i])
            crossings.append(t0 + (threshold - y0) * (t1 - t0) / (y1 - y0))
    return crossings


def _state_time_fraction(time: Any, state: Any) -> float | None:
    import numpy as np

    t = np.asarray(time, dtype=float)
    s = np.asarray(state, dtype=bool)
    if t.size < 2 or s.size != t.size:
        return None
    dt = np.diff(t)
    if not np.all(np.isfinite(dt)) or float(t[-1]) <= float(t[0]):
        return None
    return float(np.sum(dt[s[:-1]])) / float(t[-1] - t[0])


def _within(value: Any, low: float, high: float) -> bool:
    return isinstance(value, (int, float)) and low <= float(value) <= high


def _norm_name(name: str) -> str:
    return re.sub(r"\s+", "", str(name)).casefold()


def _first_nonempty_line(text: str) -> str:
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return ""


def _short_line(text: str) -> str:
    return " ".join(str(text).split())[:180]


def _distilled_lessons(rows: list[dict[str, Any]]) -> list[str]:
    lessons = [
        "Always protect LTspice netlists with an explicit title/comment line before the first component.",
        "Treat .save as the waveform observability contract for operation-reading verification.",
        "For startup, IC, B-source, switch, and PULSE behavior, check waveform shape, phase, and timing against the textual intent.",
    ]
    if any(not row.get("ok") for row in rows):
        lessons.append("Some dialect cases failed; inspect missing tags before relying on this lesson.")
    return lessons
