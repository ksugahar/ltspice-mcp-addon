"""Waveform-shape checks for circuit operation reading.

Each checker compares a static operation reading (from
:func:`ltspice_knowhow.operation_reading.circuit_explain_operation`) with sampled
waveforms: inversion or in-phase correlation, closed-loop and follower gain,
exponential settling, AC rolloff, rectifier and clamp levels, comparator
switching, inductor current ramps, switching-converter current paths and
power balance, and more.  Waveforms come from caller-supplied JSON arrays or
from an LTspice binary ``.raw`` file read here.  Nothing in this module
launches a simulator.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ._waveform_drill_cases import _raw_waveform_shape_drill_cases, _waveform_shape_drill_cases
from .measure import summarize_measure_log
from .operation_reading import (
    Component,
    _ground_side,
    _is_ground,
    _other_node,
    _parse_numeric_value,
    _parse_pulse_params,
    _resistor_between,
    _resistor_to_ground,
    _switch_model_params,
    _two_terminal,
    circuit_explain_operation,
)


def _parse_raw_header(data: bytes) -> tuple[dict[str, str], list[dict[str, str]], str, bytes]:
    """Split an LTspice RAW file into header properties, variables and payload."""
    marker = "Binary:\n".encode("utf-16-le")
    idx = data.find(marker)
    encoding = "utf-16-le"
    if idx < 0:
        marker = b"Binary:\n"
        idx = data.find(marker)
        encoding = "latin-1"
    if idx >= 0:
        header_bytes = data[: idx + len(marker)]
        binary = data[idx + len(marker):]
    else:
        header_bytes = data[: min(len(data), 65536)]
        binary = b""
    header = header_bytes.decode(encoding, errors="replace")
    props: dict[str, str] = {}
    variables: list[dict[str, str]] = []
    in_vars = False
    for raw_line in header.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line == "Variables:":
            in_vars = True
            continue
        if line in {"Binary:", "Values:"}:
            break
        if in_vars:
            parts = re.split(r"\s+", line)
            if len(parts) >= 3 and parts[0].isdigit():
                variables.append({"index": int(parts[0]), "name": parts[1], "type": " ".join(parts[2:])})
            continue
        if ":" in line:
            key, value = line.split(":", 1)
            props[key.strip()] = value.strip()
    return props, variables, encoding, binary


def _load_waveform_data(raw_file: str = "", waveform_json: str = "") -> dict[str, Any]:
    if waveform_json.strip():
        try:
            data = json.loads(waveform_json)
            return _waveform_from_json(data)
        except Exception as exc:
            return {"ok": False, "error": f"waveform_json parse error: {type(exc).__name__}: {exc}"}
    if raw_file.strip():
        return _waveform_from_raw(Path(raw_file))
    return {"ok": False, "error": "provide raw_file or waveform_json"}


def _wrapped_period_fraction(delta: float, period: float) -> float:
    """Return ``|delta|`` as a fraction of ``period``, wrapped into [0, 0.5]."""
    frac = (abs(delta) / max(period, 1e-24)) % 1.0
    return min(frac, 1.0 - frac)


def _waveform_from_json(data: Any) -> dict[str, Any]:
    try:
        import numpy as np
    except Exception as exc:
        return {"ok": False, "error": f"numpy unavailable: {exc}"}
    if not isinstance(data, dict):
        return {"ok": False, "error": "waveform_json must be an object"}
    x_values = data.get("time", data.get("frequency", data.get("x", [])))
    traces_obj = data.get("traces", {})
    if not isinstance(traces_obj, dict) or not traces_obj:
        return {"ok": False, "error": "waveform_json needs traces object"}
    traces: dict[str, Any] = {}
    for name, values in traces_obj.items():
        arr = np.asarray(values, dtype=float)
        if arr.size:
            traces[str(name)] = arr
    if not traces:
        return {"ok": False, "error": "no usable traces"}
    n = min(len(arr) for arr in traces.values())
    if n <= 1:
        return {"ok": False, "error": "waveforms need at least two points"}
    traces = {name: arr[:n] for name, arr in traces.items()}
    if x_values:
        x = np.asarray(x_values, dtype=float)[:n]
    else:
        x = np.arange(n, dtype=float)
    axis = "frequency" if "frequency" in data else str(data.get("x_name", "time"))
    return {"ok": True, "source": "waveform_json", "x": x, "x_name": axis, "traces": traces}


# Flags this reader understands. ``fastaccess`` (column-major payload) and
# anything unknown are rejected rather than misread.
_RAW_SUPPORTED_FLAGS = frozenset({"real", "complex", "forward", "log", "double", "stepped"})


def _waveform_from_raw(raw_path: Path) -> dict[str, Any]:
    if not raw_path.exists():
        return {"ok": False, "error": f"raw_file not found: {raw_path}"}
    try:
        import numpy as np
    except Exception as exc:
        return {"ok": False, "error": f"raw dependencies unavailable: {type(exc).__name__}: {exc}"}
    try:
        data = raw_path.read_bytes()
        props, variables, _encoding, binary = _parse_raw_header(data)
        if not binary or not variables:
            return {"ok": False, "error": "raw file has no binary variables"}
        nvars = len(variables)
        declared_vars = props.get("No. Variables", "")
        if declared_vars and int(declared_vars) != nvars:
            return {"ok": False, "error": f"raw header declares {declared_vars} variables but lists {nvars}"}
        points_text = props.get("No. Points", "")
        if not points_text:
            return {"ok": False, "error": "raw header has no 'No. Points'"}
        points = int(points_text)
        flags = props.get("Flags", "").lower()
        flag_set = set(flags.split())
        unsupported = flag_set - _RAW_SUPPORTED_FLAGS
        if unsupported:
            return {"ok": False, "error": f"unsupported raw flags: {', '.join(sorted(unsupported))}"}
        if "complex" in flag_set:
            dtype = np.dtype([(f"v{i}", "<c16") for i in range(nvars)])
        elif "double" in flag_set:
            dtype = np.dtype([(f"v{i}", "<f8") for i in range(nvars)])
        else:
            dtype = np.dtype([("v0", "<f8")] + [(f"v{i}", "<f4") for i in range(1, nvars)])
        expected_bytes = points * dtype.itemsize
        if len(binary) != expected_bytes:
            return {
                "ok": False,
                "error": (
                    f"raw payload is {len(binary)} bytes but the header declares {points} points "
                    f"x {dtype.itemsize} bytes = {expected_bytes} bytes"
                ),
            }
        count = points
        if count <= 1:
            return {"ok": False, "error": "raw file has too few points"}
        arr = np.frombuffer(binary[: count * dtype.itemsize], dtype=dtype, count=count)
        x = arr["v0"]
        x_name = variables[0].get("type") or variables[0].get("name") or "x"
        traces: dict[str, Any] = {}
        if np.iscomplexobj(x):
            x_candidate = np.asarray(x.real, dtype=float)
            finite_candidate = np.isfinite(x_candidate)
            increasing_candidate = np.concatenate(([True], np.diff(x_candidate) > 0.0))
            if int(np.count_nonzero(finite_candidate & increasing_candidate)) > 1:
                x_real = x_candidate
            else:
                x_real = np.arange(count, dtype=float)
        else:
            x_real = np.asarray(x, dtype=float)
        finite = np.isfinite(x_real)
        increasing = np.concatenate(([True], np.diff(x_real) > 0.0))
        mask = finite & increasing
        if int(np.count_nonzero(mask)) <= 1:
            mask = np.ones(count, dtype=bool)
            x_real = np.arange(count, dtype=float)
        x_unique = x_real[mask]
        n_uniform = min(4096, len(x_unique))
        x_start = float(x_unique[0])
        x_stop = float(x_unique[-1])
        is_frequency_axis = (
            "freq" in str(x_name).lower()
            or ("complex" in flags and x_start > 0.0 and x_stop / max(x_start, 1e-30) > 10.0)
        )
        if is_frequency_axis and x_start > 0.0 and x_stop > x_start:
            x_grid = np.logspace(math.log10(x_start), math.log10(x_stop), n_uniform)
        else:
            x_grid = np.linspace(x_start, x_stop, n_uniform)
        for i, variable in enumerate(variables[1:], start=1):
            values = arr[f"v{i}"]
            values = values[mask]
            if np.iscomplexobj(values):
                real = np.interp(x_grid, x_unique, values.real)
                imag = np.interp(x_grid, x_unique, values.imag)
                traces[variable["name"]] = real + 1j * imag
            else:
                traces[variable["name"]] = np.interp(x_grid, x_unique, values.astype(float))
        return {
            "ok": True,
            "source": str(raw_path),
            "x": x_grid,
            "x_name": x_name,
            "traces": traces,
            "flags": flags,
        }
    except Exception as exc:
        return {"ok": False, "error": f"raw parse error: {type(exc).__name__}: {exc}"}


def _run_shape_checks(explanation: dict[str, Any], waveform: dict[str, Any]) -> list[dict[str, Any]]:
    topology = str(explanation.get("recognized_topology", ""))
    checks: list[dict[str, Any]] = []
    if topology in {"inverting_amp", "bjt_common_emitter", "bjt_common_emitter_diode_load", "bjt_cascode_common_emitter", "mosfet_common_source", "mosfet_common_source_diode_load", "mosfet_cascode_common_source", "jfet_common_source", "pmos_common_source", "pnp_common_emitter"}:
        checks.append(_phase_check(explanation, waveform, expected="inverted"))
    elif topology in {"non_inverting_amp", "bjt_common_base", "bjt_emitter_follower", "bjt_darlington_emitter_follower", "bjt_sziklai_emitter_follower", "pnp_emitter_follower", "bjt_complementary_emitter_follower", "mos_complementary_source_follower", "mosfet_common_gate", "jfet_common_gate", "pmos_source_follower", "mosfet_source_follower", "jfet_source_follower", "rc_lowpass_non_inverting_amp"}:
        checks.append(_phase_check(explanation, waveform, expected="in_phase"))
    if topology in {"inverting_amp", "non_inverting_amp"}:
        checks.append(_closed_loop_gain_check(explanation, waveform))
    if topology == "rc_lowpass_non_inverting_amp":
        checks.append(_rc_lowpass_non_inverting_amp_shape_check(explanation, waveform))
    if topology in {"bjt_emitter_follower", "bjt_darlington_emitter_follower", "bjt_sziklai_emitter_follower", "pnp_emitter_follower", "bjt_complementary_emitter_follower", "mos_complementary_source_follower", "pmos_source_follower", "mosfet_source_follower", "jfet_source_follower"}:
        checks.append(_follower_gain_check(explanation, waveform))
    if topology == "bjt_darlington_emitter_follower":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_bjt_darlington_emitter_follower_shape_check(explanation, waveform))
    if topology == "bjt_sziklai_emitter_follower":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_bjt_sziklai_emitter_follower_shape_check(explanation, waveform))
    if topology == "bjt_emitter_follower":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_bjt_emitter_follower_shape_check(explanation, waveform))
    if topology == "pnp_emitter_follower":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_pnp_emitter_follower_shape_check(explanation, waveform))
    if topology == "bjt_complementary_emitter_follower":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_bjt_complementary_emitter_follower_shape_check(explanation, waveform))
    if topology == "mos_complementary_source_follower":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_mos_complementary_source_follower_shape_check(explanation, waveform))
    if topology == "pmos_source_follower":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_pmos_source_follower_shape_check(explanation, waveform))
    if topology == "mosfet_source_follower":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_mosfet_source_follower_shape_check(explanation, waveform))
    if topology == "jfet_source_follower":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_jfet_source_follower_shape_check(explanation, waveform))
    if topology == "bjt_common_base":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_bjt_common_base_shape_check(explanation, waveform))
    if topology == "mosfet_common_gate":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_mosfet_common_gate_shape_check(explanation, waveform))
    if topology == "jfet_common_gate":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_jfet_common_gate_shape_check(explanation, waveform))
    if topology == "jfet_current_sink":
        checks.append(_jfet_current_sink_shape_check(explanation, waveform))
    if topology == "mosfet_common_source_diode_load":
        checks.append(_mosfet_common_source_diode_load_shape_check(explanation, waveform))
    if topology == "pmos_common_source":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_pmos_common_source_shape_check(explanation, waveform))
    if topology == "pnp_common_emitter":
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        checks.append(_pnp_common_emitter_shape_check(explanation, waveform))
    if topology == "bjt_common_emitter_diode_load":
        checks.append(_bjt_common_emitter_diode_load_shape_check(explanation, waveform))
    if topology in {"bjt_common_emitter", "bjt_cascode_common_emitter", "mosfet_common_source", "mosfet_cascode_common_source", "jfet_common_source"}:
        current_check = _controlled_current_causality_check(explanation, waveform)
        if current_check is not None:
            checks.append(current_check)
        headroom_check = _transistor_output_headroom_check(explanation, waveform)
        if headroom_check is not None:
            checks.append(headroom_check)
        if topology == "bjt_cascode_common_emitter":
            checks.append(_bjt_cascode_common_emitter_shape_check(explanation, waveform))
        if topology == "bjt_common_emitter":
            emitter_degeneration_check = _bjt_emitter_degenerated_common_emitter_shape_check(explanation, waveform)
            if emitter_degeneration_check is not None:
                checks.append(emitter_degeneration_check)
        if topology == "mosfet_cascode_common_source":
            checks.append(_cascode_common_source_shape_check(explanation, waveform))
        if topology == "jfet_common_source":
            checks.append(_jfet_common_source_shape_check(explanation, waveform))
        if topology == "mosfet_common_source":
            source_degeneration_check = _mosfet_source_degenerated_common_source_shape_check(explanation, waveform)
            if source_degeneration_check is not None:
                checks.append(source_degeneration_check)
        gain_lift_check = _bypass_gain_lift_check(explanation, waveform)
        if gain_lift_check is not None:
            checks.append(gain_lift_check)
        miller_check = _miller_rolloff_check(explanation, waveform)
        if miller_check is not None:
            checks.append(miller_check)
    if topology == "current_mirror":
        checks.append(_current_mirror_match_check(explanation, waveform))
    if topology in {"bjt_differential_pair", "mos_differential_pair"}:
        checks.append(_differential_pair_shape_check(explanation, waveform))
    if topology == "schmitt_trigger":
        checks.append(_schmitt_hysteresis_check(explanation, waveform))
    if topology in {"opamp_comparator", "behavioral_comparator", "behavioral_smooth_comparator"}:
        checks.append(_comparator_switching_check(explanation, waveform))
    if topology == "behavioral_smooth_comparator":
        checks.append(_smooth_comparator_transition_check(explanation, waveform))

    if topology == "pwl_ramp_rc_lowpass":
        checks.append(_pwl_ramp_rc_lowpass_shape_check(explanation, waveform))
    elif topology == "pwl_ramp_rc_highpass":
        checks.append(_pwl_ramp_rc_highpass_shape_check(explanation, waveform))
    elif topology == "sine_rc_lowpass_phase_lag":
        checks.append(_sine_rc_lowpass_phase_lag_shape_check(explanation, waveform))
    elif topology == "pwm_rc_lowpass_smoother":
        checks.append(_pwm_rc_lowpass_smoother_shape_check(explanation, waveform))
    elif topology == "pulse_rc_lowpass_edge_slew":
        checks.append(_pulse_rc_lowpass_edge_slew_shape_check(explanation, waveform))
    elif topology == "pulse_rc_highpass_ac_coupler":
        checks.append(_pulse_rc_highpass_ac_coupler_shape_check(explanation, waveform))
    elif topology == "pulse_rc_highpass_edge_detector":
        checks.append(_pulse_rc_highpass_edge_detector_shape_check(explanation, waveform))
    elif topology == "sine_rc_highpass_phase_lead":
        checks.append(_sine_rc_highpass_phase_lead_shape_check(explanation, waveform))
    elif topology == "sine_rl_lowpass_phase_lag":
        checks.append(_sine_rl_lowpass_phase_lag_shape_check(explanation, waveform))
    elif topology == "sine_rl_highpass_phase_lead":
        checks.append(_sine_rl_highpass_phase_lead_shape_check(explanation, waveform))
    elif topology in {"rc_lowpass", "loaded_rc_lowpass", "rc_highpass"}:
        if _looks_like_frequency_axis(waveform):
            checks.append(_rolloff_or_rise_check(explanation, waveform, highpass=(topology == "rc_highpass")))
        else:
            checks.append(_settling_shape_check(explanation, waveform, highpass=(topology == "rc_highpass")))
    elif topology == "supply_decoupling_load_step":
        checks.append(_supply_decoupling_load_step_shape_check(explanation, waveform))
    elif topology == "diode_clamper_dc_restorer":
        checks.append(_diode_clamper_shape_check(explanation, waveform))
    elif topology == "sallen_key_lowpass":
        checks.append(_sallen_key_lowpass_shape_check(explanation, waveform))
    elif topology == "opamp_feedback_compensation":
        checks.append(_opamp_feedback_compensation_shape_check(explanation, waveform))
    elif topology == "opamp_inverting_active_lowpass":
        checks.append(_inverting_active_lowpass_shape_check(explanation, waveform))
    elif topology == "opamp_inverting_active_highpass":
        checks.append(_inverting_active_highpass_shape_check(explanation, waveform))
    elif topology == "opamp_inverting_summing_amp":
        checks.append(_inverting_summing_shape_check(explanation, waveform))
    elif topology == "opamp_difference_amp":
        checks.append(_difference_amp_shape_check(explanation, waveform))
    elif topology == "opamp_transimpedance_amp":
        checks.append(_transimpedance_shape_check(explanation, waveform))
    elif topology == "opamp_precision_rectifier":
        checks.append(_precision_rectifier_shape_check(explanation, waveform))
    elif topology == "opamp_inverting_integrator":
        checks.append(_opamp_inverting_integrator_shape_check(explanation, waveform))
    elif topology == "opamp_inverting_differentiator":
        checks.append(_opamp_inverting_differentiator_shape_check(explanation, waveform))
    elif topology in {"buck_converter", "boost_converter"}:
        checks.extend(_switching_power_shape_checks(explanation, waveform))
    elif topology == "coupled_inductor_transformer":
        checks.append(_coupled_inductor_transformer_shape_check(explanation, waveform))
    elif topology == "vccs_transconductance_amp":
        checks.append(_vccs_transconductance_amp_shape_check(explanation, waveform))
    elif topology == "vcvs_voltage_gain_cell":
        checks.append(_vcvs_voltage_gain_cell_shape_check(explanation, waveform))
    elif topology == "cccs_current_gain_cell":
        checks.append(_cccs_current_gain_cell_shape_check(explanation, waveform))
    elif topology == "ccvs_transresistance_cell":
        checks.append(_ccvs_transresistance_cell_shape_check(explanation, waveform))
    elif topology == "voltage_controlled_switch_load_gate":
        checks.append(_voltage_controlled_switch_load_gate_shape_check(explanation, waveform))
    elif topology == "switch_sample_and_hold":
        checks.append(_switch_sample_and_hold_shape_check(explanation, waveform))
    elif topology == "current_controlled_switch_load_gate":
        checks.append(_current_controlled_switch_load_gate_shape_check(explanation, waveform))
    elif topology == "current_source_capacitor_ramp":
        checks.append(_current_source_capacitor_ramp_shape_check(explanation, waveform))
    elif topology == "capacitive_charge_sharing":
        checks.append(_capacitive_charge_sharing_shape_check(explanation, waveform))
    elif topology == "parallel_rlc_damped_tank":
        checks.append(_parallel_rlc_damped_tank_shape_check(explanation, waveform))
    elif topology == "lc_tank_oscillation":
        checks.append(_lc_tank_oscillation_shape_check(explanation, waveform))
    elif topology == "parallel_rc_voltage_decay":
        checks.append(_parallel_rc_voltage_decay_shape_check(explanation, waveform))
    elif topology == "voltage_source_inductor_ramp":
        checks.append(_voltage_source_inductor_ramp_shape_check(explanation, waveform))
    elif topology == "series_rl_step_current":
        checks.append(_series_rl_step_current_shape_check(explanation, waveform))
    elif topology == "diode_clamped_inductor_freewheel":
        checks.append(_diode_clamped_inductor_freewheel_shape_check(explanation, waveform))
    elif topology == "zener_clamped_inductor_flyback":
        checks.append(_zener_clamped_inductor_flyback_shape_check(explanation, waveform))
    elif topology == "series_rc_snubber_inductor_absorb":
        checks.append(_series_rc_snubber_inductor_absorb_shape_check(explanation, waveform))
    elif topology == "parallel_rl_current_decay":
        checks.append(_parallel_rl_current_decay_shape_check(explanation, waveform))
    elif topology in {"diode_rectifier", "bridge_rectifier", "center_tapped_full_wave_rectifier"}:
        checks.append(_rectifier_shape_check(explanation, waveform))
    elif topology == "diode_capacitor_voltage_doubler":
        checks.append(_voltage_doubler_shape_check(explanation, waveform))
    elif topology == "diode_clipper_limiter":
        checks.append(_diode_clipper_shape_check(explanation, waveform))
    elif topology == "behavioral_limiter":
        checks.append(_behavioral_limiter_shape_check(explanation, waveform))
    elif topology in {"opamp_inverting_amp_output_limiter", "opamp_non_inverting_amp_output_limiter"}:
        checks.append(_opamp_output_limiter_shape_check(explanation, waveform))
    elif topology == "behavioral_one_sided_limiter":
        checks.append(_behavioral_one_sided_limiter_shape_check(explanation, waveform))
    elif topology == "zener_emitter_follower_regulator":
        checks.append(_zener_follower_regulation_check(explanation, waveform))
    elif topology == "zener_shunt_regulator":
        checks.append(_zener_regulation_check(explanation, waveform))
    elif topology == "series_lc_notch_filter":
        checks.append(_notch_shape_check(explanation, waveform))
    elif topology in {"rlc_bandpass", "rlc_resonant_lowpass"}:
        checks.append(_bandpass_shape_check(explanation, waveform))

    if not checks:
        checks.append({
            "name": "shape_check_available",
            "ok": False,
            "evidence": "unchecked",
            "reason": f"No topology-specific shape check for {topology}; the waveform was not checked.",
        })
    return checks


def _trace(waveform: dict[str, Any], name: str) -> Any:
    traces = waveform.get("traces", {})
    if name in traces:
        return traces[name]
    lower = name.lower()
    for key, value in traces.items():
        if key.lower() == lower:
            return value
    return None


def _trace_for_node(waveform: dict[str, Any], node: str) -> Any:
    return _trace(waveform, f"V({node})")


def _phase_check(explanation: dict[str, Any], waveform: dict[str, Any], expected: str) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": f"{expected}_phase", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return _ac_transfer_phase_check(x, y, inp, out, expected)
    corr = _correlation(x, y)
    if corr is None:
        return {"name": f"{expected}_phase", "ok": False, "reason": "correlation unavailable"}
    ok = corr < -0.5 if expected == "inverted" else corr > 0.5
    return {
        "name": f"{expected}_phase",
        "ok": ok,
        "correlation": corr,
        "expected": "negative correlation" if expected == "inverted" else "positive correlation",
    }


def _ac_transfer_phase_check(x: Any, y: Any, inp: str, out: str, expected: str) -> dict[str, Any]:
    try:
        import numpy as np
    except Exception as exc:
        return {"name": f"{expected}_phase", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.asarray(x)
    ya = np.asarray(y)
    n = min(xa.size, ya.size)
    if n < 8:
        return {"name": f"{expected}_phase", "ok": False, "reason": "too few AC points"}
    xa = xa[:n]
    ya = ya[:n]
    finite = np.isfinite(np.real(xa)) & np.isfinite(np.imag(xa)) & np.isfinite(np.real(ya)) & np.isfinite(np.imag(ya))
    finite &= np.abs(xa) > 1e-18
    if int(np.count_nonzero(finite)) < 8:
        return {"name": f"{expected}_phase", "ok": False, "reason": "too few finite AC transfer points"}
    ratio = ya[finite] / xa[finite]
    mag = np.abs(ratio)
    if mag.size < 8 or float(np.nanmax(mag)) <= 1e-18:
        return {"name": f"{expected}_phase", "ok": False, "reason": "AC transfer magnitude unavailable"}
    peak_index = int(np.nanargmax(mag))
    phase_deg = float(np.angle(ratio[peak_index], deg=True))
    if expected == "inverted":
        phase_error = abs(abs(phase_deg) - 180.0)
        ok = phase_error <= 70.0
        expected_text = "transfer phase near 180 deg"
    else:
        phase_error = abs(phase_deg)
        ok = phase_error <= 70.0
        expected_text = "transfer phase near 0 deg"
    return {
        "name": f"{expected}_phase",
        "ok": ok,
        "trace_ratio": f"V({out})/V({inp})",
        "phase_deg_at_peak_gain": phase_deg,
        "phase_error_deg": phase_error,
        "peak_gain_abs": float(mag[peak_index]),
        "expected": expected_text,
    }


def _closed_loop_gain_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "closed_loop_gain", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    expected = _expected_closed_loop_gain(explanation)
    if expected is None:
        return {"name": "closed_loop_gain", "ok": True, "detail": "no numeric closed-loop gain in reading"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "closed_loop_gain", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    n = min(xa.size, ya.size)
    if n < 8:
        return {"name": "closed_loop_gain", "ok": False, "reason": "too few points"}
    start = max(0, int(0.1 * n))
    xa = xa[start:n]
    ya = ya[start:n]
    finite = np.isfinite(xa) & np.isfinite(ya)
    xa = xa[finite]
    ya = ya[finite]
    if xa.size < 8:
        return {"name": "closed_loop_gain", "ok": False, "reason": "too few finite points"}
    xa = xa - float(np.nanmean(xa))
    ya = ya - float(np.nanmean(ya))
    denom = float(np.dot(xa, xa))
    if denom <= 1e-24:
        return {"name": "closed_loop_gain", "ok": False, "reason": f"V({inp}) has too little variation"}
    slope = float(np.dot(xa, ya) / denom)
    error = abs(slope - expected)
    tolerance = max(0.10, 0.15 * abs(expected))
    return {
        "name": "closed_loop_gain",
        "ok": error <= tolerance,
        "trace_ratio": f"V({out})/V({inp})",
        "estimated_gain": slope,
        "expected_gain": expected,
        "abs_error": error,
        "tolerance": tolerance,
    }


def _rc_lowpass_non_inverting_amp_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    if not _looks_like_frequency_axis(waveform):
        return {"name": "rc_lowpass_non_inverting_amp_cascade", "ok": False, "reason": "AC frequency-axis waveform required"}
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    filter_node = ""
    if isinstance(roles, dict):
        filter_node = next(
            (
                str(node) for node, role in roles.items()
                if "interstage filtered node" in str(role).lower()
            ),
            "",
        )
    x = _trace_for_node(waveform, inp)
    filt = _trace_for_node(waveform, filter_node) if filter_node else None
    y = _trace_for_node(waveform, out)
    if x is None or filt is None or y is None:
        return {
            "name": "rc_lowpass_non_inverting_amp_cascade",
            "ok": False,
            "reason": f"missing V({inp}), V({filter_node}), or V({out})",
        }
    fc = _expected_pwm_scalar(explanation, "filter_fc", "Hz")
    expected_gain = _expected_closed_loop_gain(explanation)
    if fc is None or expected_gain is None:
        return {"name": "rc_lowpass_non_inverting_amp_cascade", "ok": False, "reason": "missing filter_fc or closed_loop_gain equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "rc_lowpass_non_inverting_amp_cascade", "ok": False, "reason": f"numpy unavailable: {exc}"}
    freq = np.asarray(waveform.get("x", []), dtype=float)
    xa = np.asarray(x)
    fa = np.asarray(filt)
    ya = np.asarray(y)
    n = min(freq.size, xa.size, fa.size, ya.size)
    if n < 16:
        return {"name": "rc_lowpass_non_inverting_amp_cascade", "ok": False, "reason": "too few AC points"}
    freq = freq[:n]
    xa = xa[:n]
    fa = fa[:n]
    ya = ya[:n]
    finite = (
        np.isfinite(freq)
        & np.isfinite(np.real(xa)) & np.isfinite(np.imag(xa))
        & np.isfinite(np.real(fa)) & np.isfinite(np.imag(fa))
        & np.isfinite(np.real(ya)) & np.isfinite(np.imag(ya))
        & (np.abs(xa) > 1e-18)
        & (np.abs(fa) > 1e-18)
    )
    freq = freq[finite]
    filter_ratio = fa[finite] / xa[finite]
    stage_ratio = ya[finite] / fa[finite]
    if freq.size < 16:
        return {"name": "rc_lowpass_non_inverting_amp_cascade", "ok": False, "reason": "too few finite transfer points"}

    def band_median(mask: Any, values: Any) -> float | None:
        selected = np.abs(values[mask])
        selected = selected[np.isfinite(selected)]
        if selected.size < 3:
            return None
        return float(np.nanmedian(selected))

    low_mask = freq <= max(fc / 5.0, float(np.nanmin(freq)) * 1.01)
    high_mask = freq >= min(fc * 20.0, float(np.nanmax(freq)) / 1.01)
    low_filter_gain = band_median(low_mask, filter_ratio)
    high_filter_gain = band_median(high_mask, filter_ratio)
    low_stage_gain = band_median(low_mask, stage_ratio)
    high_stage_gain = band_median(high_mask, stage_ratio)
    if None in {low_filter_gain, high_filter_gain, low_stage_gain, high_stage_gain}:
        return {"name": "rc_lowpass_non_inverting_amp_cascade", "ok": False, "reason": "insufficient low/high band samples"}
    pole_index = int(np.nanargmin(np.abs(freq - fc)))
    pole_filter_gain = float(abs(filter_ratio[pole_index]))
    pole_filter_phase = float(np.angle(filter_ratio[pole_index], deg=True))
    pole_frequency = float(freq[pole_index])
    stage_gain_all = np.abs(stage_ratio)
    stage_gain_median = float(np.nanmedian(stage_gain_all[np.isfinite(stage_gain_all)]))
    stage_gain_error = abs(stage_gain_median - expected_gain) / max(abs(expected_gain), 1e-18)
    stage_phase = float(np.angle(np.nanmean(stage_ratio[np.isfinite(np.abs(stage_ratio))]), deg=True))
    stage_phase_error = abs(stage_phase)
    low_filter_error = abs(low_filter_gain - 1.0)
    pole_gain_error = abs(pole_filter_gain - (1.0 / math.sqrt(2.0)))
    high_filter_ok = high_filter_gain <= 0.18
    ok = (
        low_filter_error <= 0.08
        and pole_gain_error <= 0.12
        and high_filter_ok
        and stage_gain_error <= 0.06
        and stage_phase_error <= 10.0
    )
    return {
        "name": "rc_lowpass_non_inverting_amp_cascade",
        "ok": ok,
        "input_trace": f"V({inp})",
        "filter_trace": f"V({filter_node})",
        "output_trace": f"V({out})",
        "expected_filter_fc_hz": fc,
        "measured_pole_sample_hz": pole_frequency,
        "low_band_filter_gain_abs": low_filter_gain,
        "pole_filter_gain_abs": pole_filter_gain,
        "pole_filter_phase_deg": pole_filter_phase,
        "high_band_filter_gain_abs": high_filter_gain,
        "expected_stage_gain": expected_gain,
        "measured_stage_gain_median": stage_gain_median,
        "stage_gain_relative_error": stage_gain_error,
        "low_band_stage_gain_abs": low_stage_gain,
        "high_band_stage_gain_abs": high_stage_gain,
        "stage_phase_deg": stage_phase,
        "stage_phase_error_deg": stage_phase_error,
        "expected": "hierarchical RC-low-pass plus non-inverting amplifier should preserve a local low-pass filter node and a separate flat in-phase gain stage",
    }


def _sallen_key_lowpass_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    if not _looks_like_frequency_axis(waveform):
        return {"name": "sallen_key_lowpass_second_order_shape", "ok": False, "reason": "AC frequency-axis waveform required"}
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    mid_node = ""
    sense_node = ""
    if isinstance(roles, dict):
        mid_node = next(
            (
                str(node) for node, role in roles.items()
                if "intermediate rc node" in str(role).lower()
                and str(role).lower().startswith("intermediate")
            ),
            "",
        )
        sense_node = next(
            (
                str(node) for node, role in roles.items()
                if (
                    "second filter node" in str(role).lower()
                    or "op-amp non-inverting input" in str(role).lower()
                )
                and not str(role).lower().startswith("unity-gain")
            ),
            "",
        )
    x = _trace_for_node(waveform, inp)
    mid = _trace_for_node(waveform, mid_node) if mid_node else None
    sense = _trace_for_node(waveform, sense_node) if sense_node else None
    y = _trace_for_node(waveform, out)
    if x is None or mid is None or sense is None or y is None:
        return {
            "name": "sallen_key_lowpass_second_order_shape",
            "ok": False,
            "reason": f"missing V({inp}), V({mid_node}), V({sense_node}), or V({out})",
        }
    f0 = _expected_pwm_scalar(explanation, "detected_f0", "Hz")
    if f0 is None or f0 <= 0.0:
        return {"name": "sallen_key_lowpass_second_order_shape", "ok": False, "reason": "missing detected_f0 equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "sallen_key_lowpass_second_order_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    freq = np.asarray(waveform.get("x", []), dtype=float)
    xa = np.asarray(x)
    ma = np.asarray(mid)
    sa = np.asarray(sense)
    ya = np.asarray(y)
    n = min(freq.size, xa.size, ma.size, sa.size, ya.size)
    if n < 16:
        return {"name": "sallen_key_lowpass_second_order_shape", "ok": False, "reason": "too few AC points"}
    freq = freq[:n]
    xa = xa[:n]
    ma = ma[:n]
    sa = sa[:n]
    ya = ya[:n]
    finite = (
        np.isfinite(freq)
        & (freq > 0.0)
        & np.isfinite(np.real(xa))
        & np.isfinite(np.imag(xa))
        & np.isfinite(np.real(ma))
        & np.isfinite(np.imag(ma))
        & np.isfinite(np.real(sa))
        & np.isfinite(np.imag(sa))
        & np.isfinite(np.real(ya))
        & np.isfinite(np.imag(ya))
        & (np.abs(xa) > 1e-18)
        & (np.abs(sa) > 1e-18)
    )
    if int(np.count_nonzero(finite)) < 16:
        return {"name": "sallen_key_lowpass_second_order_shape", "ok": False, "reason": "too few finite AC transfer points"}
    freq = freq[finite]
    xa = xa[finite]
    ma = ma[finite]
    sa = sa[finite]
    ya = ya[finite]
    ratio = ya / xa
    mid_ratio = ma / xa
    sense_ratio = sa / xa
    buffer_ratio = ya / sa
    mag = np.abs(ratio)
    phase = np.angle(ratio, deg=True)
    k = max(3, int(0.12 * mag.size))
    low_mag = float(np.nanmedian(mag[:k]))
    high_mag = float(np.nanmedian(mag[-k:]))
    high_to_low = high_mag / max(low_mag, 1e-18)
    low_phase = float(np.angle(np.nanmean(ratio[:k]), deg=True))
    f0_index = int(np.nanargmin(np.abs(np.log(freq / f0))))
    f0_sample = float(freq[f0_index])
    f0_gain = float(mag[f0_index])
    f0_gain_to_low = f0_gain / max(low_mag, 1e-18)
    f0_phase = float(phase[f0_index])
    f0_phase_error = abs(((f0_phase + 90.0 + 180.0) % 360.0) - 180.0)
    high_phase = float(np.angle(np.nanmean(ratio[-k:]), deg=True))
    high_phase_error = abs(abs(high_phase) - 180.0)
    slope_mask = freq >= max(f0 * 10.0, float(np.nanmin(freq)) * 1.01)
    if int(np.count_nonzero(slope_mask)) < 8:
        slope_mask = np.zeros_like(freq, dtype=bool)
        slope_mask[-max(8, k):] = True
    slope_db_per_dec = None
    slope_ok = False
    if int(np.count_nonzero(slope_mask)) >= 8:
        slope_freq = freq[slope_mask]
        slope_mag = mag[slope_mask]
        finite_slope = np.isfinite(slope_freq) & np.isfinite(slope_mag) & (slope_mag > 1e-30)
        if int(np.count_nonzero(finite_slope)) >= 8:
            coeff = np.polyfit(np.log10(slope_freq[finite_slope]), 20.0 * np.log10(slope_mag[finite_slope]), 1)
            slope_db_per_dec = float(coeff[0])
            slope_ok = -55.0 <= slope_db_per_dec <= -30.0
    buffer_mag = np.abs(buffer_ratio)
    buffer_phase = np.angle(buffer_ratio, deg=True)
    buffer_gain_median = float(np.nanmedian(buffer_mag[np.isfinite(buffer_mag)]))
    buffer_gain_error = abs(buffer_gain_median - 1.0)
    buffer_phase_error = float(np.nanmedian(np.abs(((buffer_phase + 180.0) % 360.0) - 180.0)))
    mid_f0_gain = float(abs(mid_ratio[f0_index]))
    sense_f0_gain = float(abs(sense_ratio[f0_index]))
    ok = (
        abs(low_mag - 1.0) <= 0.08
        and abs(low_phase) <= 15.0
        and 0.25 <= f0_gain_to_low <= 1.2
        and f0_phase_error <= 35.0
        and high_to_low <= 0.005
        and high_phase_error <= 35.0
        and slope_ok
        and buffer_gain_error <= 0.03
        and buffer_phase_error <= 5.0
        and mid_f0_gain >= sense_f0_gain * 1.05
    )
    return {
        "name": "sallen_key_lowpass_second_order_shape",
        "ok": ok,
        "trace_ratio": f"V({out})/V({inp})",
        "intermediate_trace": f"V({mid_node})/V({inp})",
        "sense_trace": f"V({sense_node})/V({inp})",
        "buffer_trace": f"V({out})/V({sense_node})",
        "expected_f0_hz": f0,
        "nearest_f0_sample_hz": f0_sample,
        "low_band_gain_abs": low_mag,
        "low_band_phase_deg": low_phase,
        "gain_at_f0_abs": f0_gain,
        "gain_at_f0_to_low_gain_ratio": f0_gain_to_low,
        "phase_at_f0_deg": f0_phase,
        "phase_error_from_minus_90_at_f0_deg": f0_phase_error,
        "high_band_gain_abs": high_mag,
        "high_to_low_ratio": high_to_low,
        "high_band_phase_deg": high_phase,
        "phase_error_from_inversion_high_band_deg": high_phase_error,
        "high_band_slope_db_per_dec": slope_db_per_dec,
        "buffer_gain_median_abs": buffer_gain_median,
        "buffer_gain_error_from_unity": buffer_gain_error,
        "buffer_phase_error_deg": buffer_phase_error,
        "intermediate_gain_at_f0_abs": mid_f0_gain,
        "sense_gain_at_f0_abs": sense_f0_gain,
        "expected": "unity-gain Sallen-Key low-pass should show a second-order pole pair and buffered follower output",
    }


def _inverting_summing_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    if y is None:
        return {"name": "inverting_summing_weighted_sum", "ok": False, "reason": f"missing V({out})"}
    components = [
        Component(
            name=str(item.get("name", "")),
            prefix=str(item.get("prefix", "")),
            kind=str(item.get("kind", "")),
            nodes=tuple(str(node) for node in item.get("nodes", [])),
            value=str(item.get("value", "")),
        )
        for item in explanation.get("components", [])
        if isinstance(item, dict)
    ]
    terms: list[tuple[str, str, float]] = []
    sum_node = ""
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        amp_out = amp.nodes[0]
        minus = amp.nodes[3]
        if amp_out != out:
            continue
        rf = _resistor_between(components, out, minus)
        if rf is None:
            continue
        sum_node = minus
        rf_v = _parse_numeric_value(rf.value)
        if not rf_v:
            continue
        for resistor in _two_terminal(components, "resistor"):
            if resistor.name == rf.name or minus not in resistor.nodes[:2] or _ground_side(resistor):
                continue
            node = _other_node(resistor, minus)
            r_v = _parse_numeric_value(resistor.value)
            if node and r_v:
                terms.append((node, resistor.name, rf_v / r_v))
        break
    if len(terms) < 2:
        return {"name": "inverting_summing_weighted_sum", "ok": False, "reason": "could not recover at least two summing input terms"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "inverting_summing_weighted_sum", "ok": False, "reason": f"numpy unavailable: {exc}"}
    out_arr = np.real(np.asarray(y)).astype(float)
    input_arrays: list[Any] = []
    missing: list[str] = []
    for node, _resistor_name, _weight in terms:
        trace = _trace_for_node(waveform, node)
        if trace is None:
            missing.append(f"V({node})")
        else:
            input_arrays.append(np.real(np.asarray(trace)).astype(float))
    if missing:
        return {"name": "inverting_summing_weighted_sum", "ok": False, "reason": "missing input trace(s): " + ", ".join(missing)}
    n = min([out_arr.size] + [arr.size for arr in input_arrays])
    if n < 16:
        return {"name": "inverting_summing_weighted_sum", "ok": False, "reason": "too few waveform points"}
    out_arr = out_arr[:n]
    expected = np.zeros(n, dtype=float)
    for arr, (_node, _resistor_name, weight) in zip(input_arrays, terms):
        expected -= weight * arr[:n]
    finite = np.isfinite(out_arr) & np.isfinite(expected)
    out_arr = out_arr[finite]
    expected = expected[finite]
    if out_arr.size < 16:
        return {"name": "inverting_summing_weighted_sum", "ok": False, "reason": "too few finite waveform points"}
    start = max(0, int(0.10 * out_arr.size))
    out_tail = out_arr[start:]
    expected_tail = expected[start:]
    err = out_tail - expected_tail
    expected_rms = float(np.sqrt(np.nanmean(expected_tail * expected_tail)))
    err_rms = float(np.sqrt(np.nanmean(err * err)))
    out_rms = float(np.sqrt(np.nanmean(out_tail * out_tail)))
    corr = _correlation(expected_tail, out_tail)
    if corr is None:
        return {"name": "inverting_summing_weighted_sum", "ok": False, "reason": "correlation unavailable"}
    rel_err = err_rms / max(expected_rms, 1e-24)
    summing = _trace_for_node(waveform, sum_node) if sum_node else None
    virtual_ground_abs_max = None
    virtual_ground_to_expected_ratio = None
    virtual_ground_ok = True
    if summing is not None:
        sa = np.real(np.asarray(summing)).astype(float)[:n][finite]
        if sa.size >= 16:
            summing_tail = sa[start:]
            virtual_ground_abs_max = float(np.nanmax(np.abs(summing_tail)))
            expected_peak = float(np.nanmax(np.abs(expected_tail)))
            virtual_ground_to_expected_ratio = virtual_ground_abs_max / max(expected_peak, 1e-24)
            virtual_ground_ok = virtual_ground_to_expected_ratio <= 1e-3
    ok = corr > 0.98 and rel_err < 0.08 and expected_rms > 1e-6 and virtual_ground_ok
    return {
        "name": "inverting_summing_weighted_sum",
        "ok": ok,
        "output_trace": f"V({out})",
        "summing_trace": f"V({sum_node})" if summing is not None else "",
        "input_terms": [
            {"node": node, "resistor": resistor_name, "weight": weight}
            for node, resistor_name, weight in terms
        ],
        "expected_weighted_sum_rms": expected_rms,
        "output_rms": out_rms,
        "error_rms": err_rms,
        "relative_rms_error": rel_err,
        "expected_output_correlation": corr,
        "virtual_ground_abs_max_v": virtual_ground_abs_max,
        "virtual_ground_to_expected_output_ratio": virtual_ground_to_expected_ratio,
        "expected": "output should equal -sum(Vi*Rf/Ri) for all saved summing inputs",
    }


def _difference_amp_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    if y is None:
        return {"name": "difference_amp_subtraction", "ok": False, "reason": f"missing V({out})"}
    components = [
        Component(
            name=str(item.get("name", "")),
            prefix=str(item.get("prefix", "")),
            kind=str(item.get("kind", "")),
            nodes=tuple(str(node) for node in item.get("nodes", [])),
            value=str(item.get("value", "")),
        )
        for item in explanation.get("components", [])
        if isinstance(item, dict)
    ]
    recovered: tuple[str, str, float, float] | None = None
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4 or amp.nodes[0] != out:
            continue
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        rf = _resistor_between(components, out, minus)
        plus_return = _resistor_to_ground(components, plus)
        if rf is None or plus_return is None:
            continue
        rin_m = next(
            (
                resistor for resistor in _two_terminal(components, "resistor")
                if resistor.name != rf.name and minus in resistor.nodes[:2] and not _ground_side(resistor)
            ),
            None,
        )
        rin_p = next(
            (
                resistor for resistor in _two_terminal(components, "resistor")
                if plus in resistor.nodes[:2] and not _ground_side(resistor)
            ),
            None,
        )
        if rin_m is None or rin_p is None:
            continue
        vm = _other_node(rin_m, minus)
        vp = _other_node(rin_p, plus)
        rf_v = _parse_numeric_value(rf.value)
        rin_m_v = _parse_numeric_value(rin_m.value)
        rret_v = _parse_numeric_value(plus_return.value)
        rin_p_v = _parse_numeric_value(rin_p.value)
        if vm and vp and rf_v and rin_m_v and rret_v and rin_p_v:
            recovered = (vp, vm, rf_v / rin_m_v, rret_v / rin_p_v)
            break
    if recovered is None:
        return {"name": "difference_amp_subtraction", "ok": False, "reason": "could not recover matched difference-amplifier resistor network"}
    vp, vm, gain_m, gain_p = recovered
    xp = _trace_for_node(waveform, vp)
    xm = _trace_for_node(waveform, vm)
    if xp is None or xm is None:
        missing = []
        if xp is None:
            missing.append(f"V({vp})")
        if xm is None:
            missing.append(f"V({vm})")
        return {"name": "difference_amp_subtraction", "ok": False, "reason": "missing input trace(s): " + ", ".join(missing)}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "difference_amp_subtraction", "ok": False, "reason": f"numpy unavailable: {exc}"}
    out_arr = np.real(np.asarray(y)).astype(float)
    vp_arr = np.real(np.asarray(xp)).astype(float)
    vm_arr = np.real(np.asarray(xm)).astype(float)
    n = min(out_arr.size, vp_arr.size, vm_arr.size)
    if n < 16:
        return {"name": "difference_amp_subtraction", "ok": False, "reason": "too few waveform points"}
    out_arr = out_arr[:n]
    vp_base = vp_arr[:n]
    vm_base = vm_arr[:n]
    expected = gain_m * (vp_base - vm_base)
    finite = np.isfinite(out_arr) & np.isfinite(expected) & np.isfinite(vp_base) & np.isfinite(vm_base)
    out_arr = out_arr[finite]
    vp_arr = vp_base[finite]
    vm_arr = vm_base[finite]
    expected = expected[finite]
    if out_arr.size < 16:
        return {"name": "difference_amp_subtraction", "ok": False, "reason": "too few finite waveform points"}
    start = max(0, int(0.10 * out_arr.size))
    out_tail = out_arr[start:]
    vp_tail = vp_arr[start:]
    vm_tail = vm_arr[start:]
    expected_tail = expected[start:]
    err = out_tail - expected_tail
    expected_rms = float(np.sqrt(np.nanmean(expected_tail * expected_tail)))
    err_rms = float(np.sqrt(np.nanmean(err * err)))
    out_rms = float(np.sqrt(np.nanmean(out_tail * out_tail)))
    gain_mismatch = abs(gain_m - gain_p) / max(abs(gain_m), abs(gain_p), 1e-24)
    common_mode_tail = 0.5 * (vp_tail + vm_tail)
    common_mode_rms = float(np.sqrt(np.nanmean(common_mode_tail * common_mode_tail)))
    input_difference_rms = float(np.sqrt(np.nanmean((vp_tail - vm_tail) * (vp_tail - vm_tail))))
    common_mode_rejection_ratio = out_rms / max(common_mode_rms, 1e-24)
    common_mode_drive = expected_rms <= max(1e-8, 0.02 * common_mode_rms)
    if common_mode_drive:
        corr = None
        rel_err = err_rms / max(common_mode_rms, 1e-24)
        ok = gain_mismatch < 0.05 and common_mode_rms > 1e-6 and common_mode_rejection_ratio < 1e-3
    else:
        corr = _correlation(expected_tail, out_tail)
        if corr is None:
            return {"name": "difference_amp_subtraction", "ok": False, "reason": "correlation unavailable"}
        rel_err = err_rms / max(expected_rms, 1e-24)
        ok = corr > 0.98 and rel_err < 0.08 and gain_mismatch < 0.05 and expected_rms > 1e-6
    return {
        "name": "difference_amp_subtraction",
        "ok": ok,
        "output_trace": f"V({out})",
        "positive_input_trace": f"V({vp})",
        "negative_input_trace": f"V({vm})",
        "drive_classification": "common_mode" if common_mode_drive else "differential",
        "minus_side_gain": gain_m,
        "plus_side_ratio": gain_p,
        "gain_ratio_mismatch": gain_mismatch,
        "expected_difference_rms": expected_rms,
        "input_difference_rms": input_difference_rms,
        "input_common_mode_rms": common_mode_rms,
        "output_rms": out_rms,
        "error_rms": err_rms,
        "relative_rms_error": rel_err,
        "expected_output_correlation": corr,
        "output_to_common_mode_rms_ratio": common_mode_rejection_ratio,
        "expected": "output should equal matched gain times V(positive input)-V(negative input)",
    }


def _transimpedance_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    if y is None:
        return {"name": "transimpedance_current_to_voltage", "ok": False, "reason": f"missing V({out})"}
    components = [
        Component(
            name=str(item.get("name", "")),
            prefix=str(item.get("prefix", "")),
            kind=str(item.get("kind", "")),
            nodes=tuple(str(node) for node in item.get("nodes", [])),
            value=str(item.get("value", "")),
        )
        for item in explanation.get("components", [])
        if isinstance(item, dict)
    ]
    recovered: tuple[str, float, float, str] | None = None
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4 or amp.nodes[0] != out:
            continue
        minus = amp.nodes[3]
        rf = _resistor_between(components, out, minus)
        if rf is None:
            continue
        rf_v = _parse_numeric_value(rf.value)
        if not rf_v:
            continue
        for source in _two_terminal(components, "current_source"):
            if minus not in source.nodes[:2]:
                continue
            other = _other_node(source, minus)
            if other is None or not _is_ground(other):
                continue
            sign = -1.0 if _is_ground(source.nodes[0]) else 1.0
            recovered = (source.name, rf_v, sign, minus)
            break
        if recovered is not None:
            break
    if recovered is None:
        return {"name": "transimpedance_current_to_voltage", "ok": False, "reason": "could not recover current source and feedback resistor"}
    source_name, rf_v, sign, sum_node = recovered
    trace_name, current = _first_available_trace(waveform, [f"I({source_name})"])
    if current is None:
        return {"name": "transimpedance_current_to_voltage", "ok": False, "reason": f"missing I({source_name})"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "transimpedance_current_to_voltage", "ok": False, "reason": f"numpy unavailable: {exc}"}
    out_arr = np.real(np.asarray(y)).astype(float)
    i_arr = np.real(np.asarray(current)).astype(float)
    n = min(out_arr.size, i_arr.size)
    if n < 16:
        return {"name": "transimpedance_current_to_voltage", "ok": False, "reason": "too few waveform points"}
    out_arr = out_arr[:n]
    expected = sign * rf_v * i_arr[:n]
    finite = np.isfinite(out_arr) & np.isfinite(expected)
    out_arr = out_arr[finite]
    expected = expected[finite]
    if out_arr.size < 16:
        return {"name": "transimpedance_current_to_voltage", "ok": False, "reason": "too few finite waveform points"}
    start = max(0, int(0.10 * out_arr.size))
    out_tail = out_arr[start:]
    expected_tail = expected[start:]
    err = out_tail - expected_tail
    expected_rms = float(np.sqrt(np.nanmean(expected_tail * expected_tail)))
    out_rms = float(np.sqrt(np.nanmean(out_tail * out_tail)))
    err_rms = float(np.sqrt(np.nanmean(err * err)))
    corr = _correlation(expected_tail, out_tail)
    if corr is None:
        return {"name": "transimpedance_current_to_voltage", "ok": False, "reason": "correlation unavailable"}
    rel_err = err_rms / max(expected_rms, 1e-24)
    summing = _trace_for_node(waveform, sum_node)
    virtual_ground_abs_max = None
    virtual_ground_to_expected_ratio = None
    virtual_ground_ok = True
    if summing is not None:
        sa = np.real(np.asarray(summing)).astype(float)[:n][finite]
        if sa.size >= 16:
            summing_tail = sa[start:]
            virtual_ground_abs_max = float(np.nanmax(np.abs(summing_tail)))
            expected_peak = float(np.nanmax(np.abs(expected_tail)))
            virtual_ground_to_expected_ratio = virtual_ground_abs_max / max(expected_peak, 1e-24)
            virtual_ground_ok = virtual_ground_to_expected_ratio <= 1e-3
    ok = corr > 0.98 and rel_err < 0.08 and expected_rms > 1e-6 and virtual_ground_ok
    return {
        "name": "transimpedance_current_to_voltage",
        "ok": ok,
        "output_trace": f"V({out})",
        "current_trace": trace_name,
        "summing_trace": f"V({sum_node})" if summing is not None else "",
        "feedback_resistance_ohm": rf_v,
        "current_to_output_sign": sign,
        "expected_output_rms": expected_rms,
        "output_rms": out_rms,
        "error_rms": err_rms,
        "relative_rms_error": rel_err,
        "expected_output_correlation": corr,
        "virtual_ground_abs_max_v": virtual_ground_abs_max,
        "virtual_ground_to_expected_output_ratio": virtual_ground_to_expected_ratio,
        "expected": "output should equal signed input current times feedback resistance",
    }


def _precision_rectifier_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "precision_rectifier_shape", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    roles = explanation.get("component_roles", {})
    drive_node = ""
    diode_name = ""
    if isinstance(roles, dict):
        for name, role in roles.items():
            role_text = str(role).lower()
            if "internal op-amp drive node" in role_text:
                drive_node = str(name)
            elif "unidirectional feedback/output path" in role_text:
                diode_name = str(name)
    drive = _trace_for_node(waveform, drive_node) if drive_node else None
    diode_trace_name, diode_current = _first_available_trace(
        waveform,
        [f"I({diode_name})"] if diode_name else [],
    )
    if drive is None or diode_current is None:
        return {
            "name": "precision_rectifier_shape",
            "ok": False,
            "reason": f"missing V({drive_node or 'drive'}) or I({diode_name or 'diode'})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "precision_rectifier_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    da = np.real(np.asarray(drive)).astype(float)
    diode_i = np.abs(np.real(np.asarray(diode_current)).astype(float))
    n = min(xa.size, ya.size, da.size, diode_i.size)
    if n < 16:
        return {"name": "precision_rectifier_shape", "ok": False, "reason": "too few waveform points"}
    xa = xa[:n]
    ya = ya[:n]
    da = da[:n]
    diode_i = diode_i[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(da) & np.isfinite(diode_i)
    xa = xa[finite]
    ya = ya[finite]
    da = da[finite]
    diode_i = diode_i[finite]
    if xa.size < 16:
        return {"name": "precision_rectifier_shape", "ok": False, "reason": "too few finite waveform points"}
    start = max(0, int(0.10 * xa.size))
    xa = xa[start:]
    ya = ya[start:]
    da = da[start:]
    diode_i = diode_i[start:]
    input_peak = float(np.nanmax(np.abs(xa)))
    positive = xa > max(0.15 * input_peak, 1e-6)
    negative = xa < -max(0.15 * input_peak, 1e-6)
    if int(np.count_nonzero(positive)) < 4 or int(np.count_nonzero(negative)) < 4:
        return {"name": "precision_rectifier_shape", "ok": False, "reason": "not enough positive/negative input samples"}
    pos_err = ya[positive] - xa[positive]
    neg_level = ya[negative]
    positive_rms_error = float(np.sqrt(np.nanmean(pos_err * pos_err)))
    negative_abs_mean = float(np.nanmean(np.abs(neg_level)))
    out_min = float(np.nanmin(ya))
    out_max = float(np.nanmax(ya))
    positive_gain = float(np.nanmean(ya[positive]) / max(float(np.nanmean(xa[positive])), 1e-24))
    drive_minus_output = da - ya
    positive_drive_drop = drive_minus_output[positive]
    positive_diode_current = diode_i[positive]
    negative_diode_current = diode_i[negative]
    positive_drive_drop_median = float(np.nanmedian(positive_drive_drop))
    positive_drive_drop_pp = float(np.nanmax(positive_drive_drop) - np.nanmin(positive_drive_drop))
    positive_diode_current_median = float(np.nanmedian(positive_diode_current))
    negative_diode_current_median = float(np.nanmedian(negative_diode_current))
    diode_current_on_off_ratio = positive_diode_current_median / max(negative_diode_current_median, 1e-24)
    diode_current_output_correlation = _correlation(ya[positive], positive_diode_current)
    diode_current_drop_correlation = _correlation(positive_drive_drop, positive_diode_current)
    feedback_diode_ok = (
        0.25 <= positive_drive_drop_median <= 0.90
        and positive_drive_drop_pp >= 1e-4
        and positive_diode_current_median > 1e-7
        and diode_current_on_off_ratio >= 10.0
        and diode_current_output_correlation is not None
        and diode_current_output_correlation >= 0.70
    )
    ok = (
        input_peak > 0.02
        and positive_rms_error / max(input_peak, 1e-24) < 0.08
        and negative_abs_mean / max(input_peak, 1e-24) < 0.12
        and out_min > -0.05 * max(input_peak, 1e-24)
        and 0.85 <= positive_gain <= 1.15
        and feedback_diode_ok
    )
    return {
        "name": "precision_rectifier_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "drive_trace": f"V({drive_node})",
        "diode_current_magnitude_trace": diode_trace_name,
        "input_abs_peak": input_peak,
        "positive_half_rms_error": positive_rms_error,
        "positive_half_error_to_input_peak": positive_rms_error / max(input_peak, 1e-24),
        "negative_half_abs_mean": negative_abs_mean,
        "negative_half_abs_mean_to_input_peak": negative_abs_mean / max(input_peak, 1e-24),
        "output_min": out_min,
        "output_max": out_max,
        "positive_half_gain_estimate": positive_gain,
        "positive_drive_minus_output_median_v": positive_drive_drop_median,
        "positive_drive_minus_output_peak_to_peak_v": positive_drive_drop_pp,
        "positive_diode_current_median_abs_a": positive_diode_current_median,
        "negative_diode_current_median_abs_a": negative_diode_current_median,
        "diode_current_on_off_ratio": diode_current_on_off_ratio,
        "positive_diode_current_output_correlation": diode_current_output_correlation,
        "positive_diode_current_drive_drop_correlation": diode_current_drop_correlation,
        "feedback_diode_conduction_ok": feedback_diode_ok,
        "expected": "output should track the positive input half-cycle while the op-amp drive supplies the diode drop and diode current only during the conducting half-cycle",
    }


def _controlled_current_causality_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any] | None:
    if _looks_like_frequency_axis(waveform):
        return None
    topology = str(explanation.get("recognized_topology", ""))
    inp = str(explanation.get("input_node", "") or "")
    if not inp:
        return None
    x = _trace_for_node(waveform, inp)
    if x is None:
        return None
    bjt_topologies = {"bjt_common_emitter", "bjt_cascode_common_emitter"}
    device = ""
    if topology == "bjt_cascode_common_emitter":
        for item in explanation.get("components", []):
            nodes = item.get("nodes", [])
            if item.get("kind") == "bjt" and isinstance(nodes, list) and len(nodes) >= 2 and str(nodes[1]) == inp:
                device = str(item.get("name", ""))
                break
    if not device:
        device = _first_component_of_kind(
            explanation,
            {"bjt"} if topology in bjt_topologies else {"mosfet", "jfet"},
        )
    if not device:
        return None
    prefix = "Ic" if topology in bjt_topologies else "Id"
    trace_name, current = _first_available_trace(
        waveform,
        [f"{prefix}({device})", f"I({device})"],
    )
    if current is None:
        return None
    corr = _correlation(x, current)
    if corr is None:
        return {
            "name": "controlled_current_causality",
            "ok": False,
            "reason": f"correlation unavailable for V({inp}) and {trace_name}",
        }
    return {
        "name": "controlled_current_causality",
        "ok": corr > 0.5,
        "input_trace": f"V({inp})",
        "current_trace": trace_name,
        "correlation": corr,
        "expected": "device current increases with input/control voltage",
    }


def _mosfet_source_degenerated_common_source_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any] | None:
    if _looks_like_frequency_axis(waveform):
        return None
    if _reading_has_bypass_capacitor(explanation):
        return None
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "mosfet"
            and "pmos" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return None
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return None
    drain = str(nodes[0])
    gate = str(nodes[1])
    source = str(nodes[2])
    if _is_ground(source):
        return None
    has_source_resistor = any(
        item.get("kind") == "resistor"
        and isinstance(item.get("nodes"), list)
        and len(item.get("nodes", [])) >= 2
        and source in [str(node) for node in item.get("nodes", [])[:2]]
        and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
        for item in explanation.get("components", [])
    )
    if not has_source_resistor:
        return None
    input_node = str(explanation.get("input_node", "") or gate)
    output_node = str(explanation.get("primary_output_node", "") or drain)
    gate_trace = _trace_for_node(waveform, input_node)
    source_trace = _trace_for_node(waveform, source)
    output_trace = _trace_for_node(waveform, output_node)
    current_name, current_trace = _first_available_trace(waveform, [f"Id({device.get('name')})", f"I({device.get('name')})"])
    if gate_trace is None or source_trace is None or output_trace is None or current_trace is None:
        return {
            "name": "mosfet_source_degenerated_common_source_shape",
            "ok": False,
            "reason": f"missing V({input_node}), V({source}), V({output_node}), or Id({device.get('name')})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "mosfet_source_degenerated_common_source_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    ga = np.real(np.asarray(gate_trace)).astype(float)
    sa = np.real(np.asarray(source_trace)).astype(float)
    oa = np.real(np.asarray(output_trace)).astype(float)
    ia = np.real(np.asarray(current_trace)).astype(float)
    n = min(ga.size, sa.size, oa.size, ia.size)
    if n < 16:
        return {"name": "mosfet_source_degenerated_common_source_shape", "ok": False, "reason": "too few waveform samples"}
    ga = ga[:n]
    sa = sa[:n]
    oa = oa[:n]
    ia = ia[:n]
    finite = np.isfinite(ga) & np.isfinite(sa) & np.isfinite(oa) & np.isfinite(ia)
    ga = ga[finite]
    sa = sa[finite]
    oa = oa[finite]
    ia = ia[finite]
    if ga.size < 16:
        return {"name": "mosfet_source_degenerated_common_source_shape", "ok": False, "reason": "too few finite waveform samples"}
    vgsa = ga - sa
    gate_pp = float(np.nanmax(ga) - np.nanmin(ga))
    source_pp = float(np.nanmax(sa) - np.nanmin(sa))
    vgs_pp = float(np.nanmax(vgsa) - np.nanmin(vgsa))
    output_pp = float(np.nanmax(oa) - np.nanmin(oa))
    current_pp = float(np.nanmax(ia) - np.nanmin(ia))
    if gate_pp <= 1e-12:
        return {"name": "mosfet_source_degenerated_common_source_shape", "ok": False, "reason": "gate trace has too little variation"}
    gate_ac = ga - float(np.nanmean(ga))
    source_ac = sa - float(np.nanmean(sa))
    vgs_ac = vgsa - float(np.nanmean(vgsa))
    output_ac = oa - float(np.nanmean(oa))
    denom = float(np.dot(gate_ac, gate_ac))
    source_gain = float(np.dot(gate_ac, source_ac) / denom) if denom > 1e-24 else float("nan")
    vgs_gain = float(np.dot(gate_ac, vgs_ac) / denom) if denom > 1e-24 else float("nan")
    output_gain = float(np.dot(gate_ac, output_ac) / denom) if denom > 1e-24 else float("nan")
    source_to_gate_ratio = source_pp / max(gate_pp, 1e-24)
    vgs_to_gate_ratio = vgs_pp / max(gate_pp, 1e-24)
    output_gain_abs = abs(output_gain)
    source_corr = _correlation(ga, sa)
    vgs_current_corr = _correlation(vgsa, ia)
    output_corr = _correlation(ga, oa)
    source_bias_v = float(np.nanmedian(sa))
    vgs_bias_v = float(np.nanmedian(vgsa))
    source_feedback_ok = (
        source_corr is not None
        and source_corr >= 0.60
        and 0.05 <= source_to_gate_ratio <= 0.95
    )
    vgs_reduction_ok = 0.05 <= vgs_to_gate_ratio <= 0.90 and vgs_gain > 0.0
    current_causality_ok = vgs_current_corr is not None and vgs_current_corr >= 0.60
    output_inversion_ok = output_corr is not None and output_corr <= -0.60 and output_gain < -0.20
    bias_ok = source_bias_v > 0.02 and vgs_bias_v > 0.05
    gain_ok = output_gain_abs >= 0.30 and output_pp > 0.02 * gate_pp
    ok = (
        source_feedback_ok
        and vgs_reduction_ok
        and current_causality_ok
        and output_inversion_ok
        and bias_ok
        and gain_ok
    )
    return {
        "name": "mosfet_source_degenerated_common_source_shape",
        "ok": ok,
        "gate_trace": f"V({input_node})",
        "source_trace": f"V({source})",
        "output_trace": f"V({output_node})",
        "drain_current_trace": current_name,
        "gate_peak_to_peak_v": gate_pp,
        "source_peak_to_peak_v": source_pp,
        "vgs_peak_to_peak_v": vgs_pp,
        "output_peak_to_peak_v": output_pp,
        "drain_current_peak_to_peak_a": current_pp,
        "source_to_gate_swing_ratio": source_to_gate_ratio,
        "vgs_to_gate_swing_ratio": vgs_to_gate_ratio,
        "source_gain_v_per_v": source_gain,
        "vgs_gain_v_per_v": vgs_gain,
        "output_gain_v_per_v": output_gain,
        "source_gate_correlation": source_corr,
        "vgs_current_correlation": vgs_current_corr,
        "output_gate_correlation": output_corr,
        "source_bias_median_v": source_bias_v,
        "vgs_bias_median_v": vgs_bias_v,
        "source_feedback_ok": source_feedback_ok,
        "vgs_reduction_ok": vgs_reduction_ok,
        "current_causality_ok": current_causality_ok,
        "output_inversion_ok": output_inversion_ok,
        "bias_ok": bias_ok,
        "gain_ok": gain_ok,
        "expected": "unbypassed source degeneration should make the source follow the gate, reduce Vgs swing, and keep drain current controlled by Vgs while the drain output remains inverted",
    }


def _bjt_emitter_degenerated_common_emitter_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any] | None:
    if _looks_like_frequency_axis(waveform):
        return None
    if _reading_has_bypass_capacitor(explanation):
        return None
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "bjt"
            and "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return None
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return None
    collector = str(nodes[0])
    base = str(nodes[1])
    emitter = str(nodes[2])
    if _is_ground(emitter):
        return None
    has_emitter_resistor = any(
        item.get("kind") == "resistor"
        and isinstance(item.get("nodes"), list)
        and len(item.get("nodes", [])) >= 2
        and emitter in [str(node) for node in item.get("nodes", [])[:2]]
        and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
        for item in explanation.get("components", [])
    )
    if not has_emitter_resistor:
        return None
    input_node = str(explanation.get("input_node", "") or base)
    output_node = str(explanation.get("primary_output_node", "") or collector)
    base_trace = _trace_for_node(waveform, input_node)
    emitter_trace = _trace_for_node(waveform, emitter)
    output_trace = _trace_for_node(waveform, output_node)
    current_name, current_trace = _first_available_trace(waveform, [f"Ic({device.get('name')})", f"I({device.get('name')})"])
    if base_trace is None or emitter_trace is None or output_trace is None or current_trace is None:
        return {
            "name": "bjt_emitter_degenerated_common_emitter_shape",
            "ok": False,
            "reason": f"missing V({input_node}), V({emitter}), V({output_node}), or Ic({device.get('name')})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "bjt_emitter_degenerated_common_emitter_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    ba = np.real(np.asarray(base_trace)).astype(float)
    ea = np.real(np.asarray(emitter_trace)).astype(float)
    oa = np.real(np.asarray(output_trace)).astype(float)
    ia = np.real(np.asarray(current_trace)).astype(float)
    n = min(ba.size, ea.size, oa.size, ia.size)
    if n < 16:
        return {"name": "bjt_emitter_degenerated_common_emitter_shape", "ok": False, "reason": "too few waveform samples"}
    ba = ba[:n]
    ea = ea[:n]
    oa = oa[:n]
    ia = ia[:n]
    finite = np.isfinite(ba) & np.isfinite(ea) & np.isfinite(oa) & np.isfinite(ia)
    ba = ba[finite]
    ea = ea[finite]
    oa = oa[finite]
    ia = ia[finite]
    if ba.size < 16:
        return {"name": "bjt_emitter_degenerated_common_emitter_shape", "ok": False, "reason": "too few finite waveform samples"}
    vbea = ba - ea
    base_pp = float(np.nanmax(ba) - np.nanmin(ba))
    emitter_pp = float(np.nanmax(ea) - np.nanmin(ea))
    vbe_pp = float(np.nanmax(vbea) - np.nanmin(vbea))
    output_pp = float(np.nanmax(oa) - np.nanmin(oa))
    current_pp = float(np.nanmax(ia) - np.nanmin(ia))
    if base_pp <= 1e-12:
        return {"name": "bjt_emitter_degenerated_common_emitter_shape", "ok": False, "reason": "base trace has too little variation"}
    base_ac = ba - float(np.nanmean(ba))
    emitter_ac = ea - float(np.nanmean(ea))
    vbe_ac = vbea - float(np.nanmean(vbea))
    output_ac = oa - float(np.nanmean(oa))
    denom = float(np.dot(base_ac, base_ac))
    emitter_gain = float(np.dot(base_ac, emitter_ac) / denom) if denom > 1e-24 else float("nan")
    vbe_gain = float(np.dot(base_ac, vbe_ac) / denom) if denom > 1e-24 else float("nan")
    output_gain = float(np.dot(base_ac, output_ac) / denom) if denom > 1e-24 else float("nan")
    emitter_to_base_ratio = emitter_pp / max(base_pp, 1e-24)
    vbe_to_base_ratio = vbe_pp / max(base_pp, 1e-24)
    output_gain_abs = abs(output_gain)
    emitter_corr = _correlation(ba, ea)
    vbe_current_corr = _correlation(vbea, ia)
    output_corr = _correlation(ba, oa)
    emitter_bias_v = float(np.nanmedian(ea))
    vbe_bias_v = float(np.nanmedian(vbea))
    emitter_feedback_ok = (
        emitter_corr is not None
        and emitter_corr >= 0.60
        and 0.05 <= emitter_to_base_ratio <= 0.98
    )
    vbe_reduction_ok = 0.02 <= vbe_to_base_ratio <= 0.90 and vbe_gain > 0.0
    current_causality_ok = vbe_current_corr is not None and vbe_current_corr >= 0.60
    output_inversion_ok = output_corr is not None and output_corr <= -0.60 and output_gain < -0.20
    bias_ok = emitter_bias_v > 0.01 and 0.45 <= vbe_bias_v <= 0.85
    gain_ok = output_gain_abs >= 0.30 and output_pp > 0.02 * base_pp
    ok = (
        emitter_feedback_ok
        and vbe_reduction_ok
        and current_causality_ok
        and output_inversion_ok
        and bias_ok
        and gain_ok
    )
    return {
        "name": "bjt_emitter_degenerated_common_emitter_shape",
        "ok": ok,
        "base_trace": f"V({input_node})",
        "emitter_trace": f"V({emitter})",
        "output_trace": f"V({output_node})",
        "collector_current_trace": current_name,
        "base_peak_to_peak_v": base_pp,
        "emitter_peak_to_peak_v": emitter_pp,
        "vbe_peak_to_peak_v": vbe_pp,
        "output_peak_to_peak_v": output_pp,
        "collector_current_peak_to_peak_a": current_pp,
        "emitter_to_base_swing_ratio": emitter_to_base_ratio,
        "vbe_to_base_swing_ratio": vbe_to_base_ratio,
        "emitter_gain_v_per_v": emitter_gain,
        "vbe_gain_v_per_v": vbe_gain,
        "output_gain_v_per_v": output_gain,
        "emitter_base_correlation": emitter_corr,
        "vbe_current_correlation": vbe_current_corr,
        "output_base_correlation": output_corr,
        "emitter_bias_median_v": emitter_bias_v,
        "vbe_bias_median_v": vbe_bias_v,
        "emitter_feedback_ok": emitter_feedback_ok,
        "vbe_reduction_ok": vbe_reduction_ok,
        "current_causality_ok": current_causality_ok,
        "output_inversion_ok": output_inversion_ok,
        "bias_ok": bias_ok,
        "gain_ok": gain_ok,
        "expected": "unbypassed emitter degeneration should make the emitter follow the base, reduce Vbe swing, and keep collector current controlled by residual Vbe while the collector output remains inverted",
    }


def _bjt_common_base_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "bjt_common_base_shape", "ok": False, "reason": "BJT device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "bjt_common_base_shape", "ok": False, "reason": "BJT nodes unavailable"}
    collector = str(nodes[0])
    base = str(nodes[1])
    emitter = str(nodes[2])
    input_node = str(explanation.get("input_node", "") or emitter)
    output_node = str(explanation.get("primary_output_node", "") or collector)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    b = _trace_for_node(waveform, base)
    if x is None or y is None:
        return {
            "name": "bjt_common_base_shape",
            "ok": False,
            "reason": f"missing V({input_node}) or V({output_node})",
        }
    trace_name, current = _first_available_trace(waveform, [f"Ic({device.get('name')})", f"I({device.get('name')})"])
    if current is None:
        return {
            "name": "bjt_common_base_shape",
            "ok": False,
            "reason": f"missing Ic({device.get('name')})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "bjt_common_base_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ia = np.real(np.asarray(current)).astype(float)
    n = min(xa.size, ya.size, ia.size)
    if n < 16:
        return {"name": "bjt_common_base_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    ia = ia[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ia)
    xa = xa[finite]
    ya = ya[finite]
    ia = ia[finite]
    if xa.size < 16:
        return {"name": "bjt_common_base_shape", "ok": False, "reason": "too few finite waveform samples"}
    input_pp = float(np.nanmax(xa) - np.nanmin(xa))
    output_pp = float(np.nanmax(ya) - np.nanmin(ya))
    gain = output_pp / max(input_pp, 1e-24)
    output_corr = _correlation(xa, ya)
    current_corr = _correlation(xa, ia)
    base_detail: dict[str, Any] = {}
    base_quiet_ok = True
    vbe_detail: dict[str, Any] = {}
    vbe_ok = True
    if b is not None:
        ba = np.real(np.asarray(b)).astype(float)
        nb = min(ba.size, n)
        ba = ba[:nb]
        ba = ba[np.isfinite(ba)]
        if ba.size >= 16:
            base_pp = float(np.nanmax(ba) - np.nanmin(ba))
            base_to_input = base_pp / max(input_pp, 1e-24)
            base_quiet_ok = base_to_input <= 0.10
            nv = min(ba.size, xa.size, ia.size)
            vbea = ba[:nv] - xa[:nv]
            ia_v = ia[:nv]
            finite_v = np.isfinite(vbea) & np.isfinite(ia_v)
            vbea = vbea[finite_v]
            ia_v = ia_v[finite_v]
            if vbea.size >= 16:
                vbe_median = float(np.nanmedian(vbea))
                vbe_pp = float(np.nanmax(vbea) - np.nanmin(vbea))
                vbe_input_corr = _correlation(xa[:nv][finite_v], vbea)
                vbe_current_corr = _correlation(vbea, ia_v)
                vbe_ok = (
                    0.45 <= vbe_median <= 0.85
                    and vbe_input_corr is not None
                    and vbe_input_corr <= -0.60
                    and vbe_current_corr is not None
                    and vbe_current_corr >= 0.50
                )
                vbe_detail = {
                    "vbe_median_v": vbe_median,
                    "vbe_peak_to_peak_v": vbe_pp,
                    "vbe_input_correlation": vbe_input_corr,
                    "vbe_current_correlation": vbe_current_corr,
                    "vbe_bias_and_causality_ok": vbe_ok,
                }
            base_detail = {
                "base_trace": f"V({base})",
                "base_peak_to_peak_v": base_pp,
                "base_to_input_swing_ratio": base_to_input,
                "base_ac_quiet_ok": base_quiet_ok,
            }
    phase_ok = output_corr is not None and output_corr >= 0.60
    gain_ok = gain >= 10.0
    current_ok = current_corr is not None and current_corr <= -0.50
    ok = phase_ok and gain_ok and current_ok and base_quiet_ok and vbe_ok
    return {
        "name": "bjt_common_base_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "collector_current_trace": trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "output_to_input_gain_v_per_v": gain,
        "output_input_correlation": output_corr,
        "collector_current_input_correlation": current_corr,
        "non_inverting_output_ok": phase_ok,
        "gain_ok": gain_ok,
        "collector_current_anticorrelation_ok": current_ok,
        "expected": "common-base output should be in phase with emitter input, while Vbe and collector current decrease as emitter voltage rises and the base stays AC-quiet",
        **base_detail,
        **vbe_detail,
    }


def _mosfet_common_gate_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") in {"mosfet", "jfet"} and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "mosfet_common_gate_shape", "ok": False, "reason": "MOSFET/JFET device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "mosfet_common_gate_shape", "ok": False, "reason": "MOSFET/JFET nodes unavailable"}
    drain = str(nodes[0])
    gate = str(nodes[1])
    source = str(nodes[2])
    input_node = str(explanation.get("input_node", "") or source)
    output_node = str(explanation.get("primary_output_node", "") or drain)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    g = _trace_for_node(waveform, gate)
    if x is None or y is None:
        return {
            "name": "mosfet_common_gate_shape",
            "ok": False,
            "reason": f"missing V({input_node}) or V({output_node})",
        }
    trace_name, current = _first_available_trace(waveform, [f"Id({device.get('name')})", f"I({device.get('name')})"])
    if current is None:
        return {
            "name": "mosfet_common_gate_shape",
            "ok": False,
            "reason": f"missing Id({device.get('name')})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "mosfet_common_gate_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ia = np.real(np.asarray(current)).astype(float)
    n = min(xa.size, ya.size, ia.size)
    if n < 16:
        return {"name": "mosfet_common_gate_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    ia = ia[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ia)
    xa = xa[finite]
    ya = ya[finite]
    ia = ia[finite]
    if xa.size < 16:
        return {"name": "mosfet_common_gate_shape", "ok": False, "reason": "too few finite waveform samples"}
    input_pp = float(np.nanmax(xa) - np.nanmin(xa))
    output_pp = float(np.nanmax(ya) - np.nanmin(ya))
    gain = output_pp / max(input_pp, 1e-24)
    output_corr = _correlation(xa, ya)
    current_corr = _correlation(xa, ia)
    gate_detail: dict[str, Any] = {}
    gate_quiet_ok = True
    vgs_detail: dict[str, Any] = {}
    vgs_ok = True
    if g is not None:
        ga = np.real(np.asarray(g)).astype(float)
        ng = min(ga.size, n)
        ga = ga[:ng]
        ga = ga[np.isfinite(ga)]
        if ga.size >= 16:
            gate_pp = float(np.nanmax(ga) - np.nanmin(ga))
            gate_to_input = gate_pp / max(input_pp, 1e-24)
            gate_quiet_ok = gate_to_input <= 0.10
            nv = min(ga.size, xa.size, ia.size)
            vgsa = ga[:nv] - xa[:nv]
            ia_v = ia[:nv]
            finite_v = np.isfinite(vgsa) & np.isfinite(ia_v)
            vgsa = vgsa[finite_v]
            ia_v = ia_v[finite_v]
            if vgsa.size >= 16:
                vgs_median = float(np.nanmedian(vgsa))
                vgs_pp = float(np.nanmax(vgsa) - np.nanmin(vgsa))
                vgs_input_corr = _correlation(xa[:nv][finite_v], vgsa)
                vgs_current_corr = _correlation(vgsa, ia_v)
                vgs_ok = (
                    0.05 <= vgs_median <= 6.0
                    and vgs_input_corr is not None
                    and vgs_input_corr <= -0.60
                    and vgs_current_corr is not None
                    and vgs_current_corr >= 0.50
                )
                vgs_detail = {
                    "vgs_median_v": vgs_median,
                    "vgs_peak_to_peak_v": vgs_pp,
                    "vgs_input_correlation": vgs_input_corr,
                    "vgs_current_correlation": vgs_current_corr,
                    "vgs_bias_and_causality_ok": vgs_ok,
                }
            gate_detail = {
                "gate_trace": f"V({gate})",
                "gate_peak_to_peak_v": gate_pp,
                "gate_to_input_swing_ratio": gate_to_input,
                "gate_ac_quiet_ok": gate_quiet_ok,
            }
    phase_ok = output_corr is not None and output_corr >= 0.60
    gain_ok = gain >= 5.0
    current_ok = current_corr is not None and current_corr <= -0.50
    ok = phase_ok and gain_ok and current_ok and gate_quiet_ok and vgs_ok
    return {
        "name": "mosfet_common_gate_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "drain_current_trace": trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "output_to_input_gain_v_per_v": gain,
        "output_input_correlation": output_corr,
        "drain_current_input_correlation": current_corr,
        "non_inverting_output_ok": phase_ok,
        "gain_ok": gain_ok,
        "drain_current_anticorrelation_ok": current_ok,
        "expected": "common-gate output should be in phase with source input, while Vgs and drain current decrease as source voltage rises and the gate stays AC-quiet",
        **gate_detail,
        **vgs_detail,
    }


def _jfet_common_gate_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "jfet" and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "jfet_common_gate_shape", "ok": False, "reason": "JFET device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "jfet_common_gate_shape", "ok": False, "reason": "JFET nodes unavailable"}
    drain = str(nodes[0])
    gate = str(nodes[1])
    source = str(nodes[2])
    input_node = str(explanation.get("input_node", "") or source)
    output_node = str(explanation.get("primary_output_node", "") or drain)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    g = _trace_for_node(waveform, gate)
    if x is None or y is None or g is None:
        return {
            "name": "jfet_common_gate_shape",
            "ok": False,
            "reason": f"missing V({input_node}), V({output_node}), or V({gate})",
        }
    drain_trace_name, drain_current = _first_available_trace(waveform, [f"Id({device.get('name')})", f"I({device.get('name')})"])
    if drain_current is None:
        return {
            "name": "jfet_common_gate_shape",
            "ok": False,
            "reason": f"missing Id({device.get('name')})",
        }
    gate_trace_name, gate_current = _first_available_trace(waveform, [f"Ig({device.get('name')})"])
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "jfet_common_gate_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ga = np.real(np.asarray(g)).astype(float)
    idrain = np.abs(np.real(np.asarray(drain_current)).astype(float))
    if gate_current is not None:
        igate = np.abs(np.real(np.asarray(gate_current)).astype(float))
        n = min(xa.size, ya.size, ga.size, idrain.size, igate.size)
    else:
        igate = None
        n = min(xa.size, ya.size, ga.size, idrain.size)
    if n < 32:
        return {"name": "jfet_common_gate_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    ga = ga[:n]
    idrain = idrain[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ga) & np.isfinite(idrain)
    if igate is not None:
        igate = igate[:n]
        finite = finite & np.isfinite(igate)
    xa = xa[finite]
    ya = ya[finite]
    ga = ga[finite]
    idrain = idrain[finite]
    if igate is not None:
        igate = igate[finite]
    if xa.size < 32:
        return {"name": "jfet_common_gate_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    yw = ya[start:]
    gw = ga[start:]
    idw = idrain[start:]
    igw = igate[start:] if igate is not None else None
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    gate_pp = float(np.nanmax(gw) - np.nanmin(gw))
    gain = output_pp / max(input_pp, 1e-24)
    output_corr = _correlation(xw, yw)
    current_corr = _correlation(xw, idw)
    gate_to_input = gate_pp / max(input_pp, 1e-24)
    vgsa = gw - xw
    vgs_median = float(np.nanmedian(vgsa))
    vgs_pp = float(np.nanmax(vgsa) - np.nanmin(vgsa))
    vgs_input_corr = _correlation(xw, vgsa)
    vgs_current_corr = _correlation(vgsa, idw)
    drain_current_avg = float(np.nanmedian(idw))
    gate_current_avg = float(np.nanmedian(igw)) if igw is not None else None
    gate_to_drain_current_ratio = (
        gate_current_avg / max(drain_current_avg, 1e-24)
        if gate_current_avg is not None else None
    )
    phase_ok = output_corr is not None and output_corr >= 0.60
    gain_ok = gain >= 0.35
    current_ok = current_corr is not None and current_corr <= -0.45
    gate_quiet_ok = gate_to_input <= 0.10
    negative_vgs_ok = -4.0 <= vgs_median <= -0.10
    vgs_causality_ok = (
        vgs_input_corr is not None
        and vgs_input_corr <= -0.60
        and vgs_current_corr is not None
        and vgs_current_corr >= 0.50
    )
    current_bias_ok = drain_current_avg > 1e-6
    gate_current_ok = gate_to_drain_current_ratio is None or gate_to_drain_current_ratio <= 1e-3
    ok = (
        phase_ok
        and gain_ok
        and current_ok
        and gate_quiet_ok
        and negative_vgs_ok
        and vgs_causality_ok
        and current_bias_ok
        and gate_current_ok
    )
    return {
        "name": "jfet_common_gate_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "gate_trace": f"V({gate})",
        "output_trace": f"V({output_node})",
        "drain_current_magnitude_trace": drain_trace_name,
        "gate_current_magnitude_trace": gate_trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "gate_peak_to_peak_v": gate_pp,
        "output_to_input_gain_v_per_v": gain,
        "output_input_correlation": output_corr,
        "drain_current_input_correlation": current_corr,
        "gate_to_input_swing_ratio": gate_to_input,
        "median_vgs_v": vgs_median,
        "vgs_peak_to_peak_v": vgs_pp,
        "vgs_input_correlation": vgs_input_corr,
        "vgs_current_correlation": vgs_current_corr,
        "drain_current_median_a": drain_current_avg,
        "gate_current_median_a": gate_current_avg,
        "gate_to_drain_current_ratio": gate_to_drain_current_ratio,
        "non_inverting_output_ok": phase_ok,
        "gain_ok": gain_ok,
        "drain_current_anticorrelation_ok": current_ok,
        "gate_ac_quiet_ok": gate_quiet_ok,
        "negative_vgs_ok": negative_vgs_ok,
        "vgs_causality_ok": vgs_causality_ok,
        "drain_current_bias_ok": current_bias_ok,
        "gate_current_small_ok": gate_current_ok,
        "expected": "JFET common-gate output should be in phase with source input, Vgs and drain current should decrease as source voltage rises, gate should stay quiet, and Vgs should remain negative",
    }


def _jfet_current_sink_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "jfet" and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "jfet_current_sink_shape", "ok": False, "reason": "JFET device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "jfet_current_sink_shape", "ok": False, "reason": "JFET nodes unavailable"}
    drain = str(nodes[0])
    gate = str(nodes[1])
    source = str(nodes[2])
    drain_voltage = _trace_for_node(waveform, drain)
    gate_voltage = _trace_for_node(waveform, gate)
    source_voltage = _trace_for_node(waveform, source)
    if drain_voltage is None or gate_voltage is None or source_voltage is None:
        return {
            "name": "jfet_current_sink_shape",
            "ok": False,
            "reason": f"missing V({drain}), V({gate}), or V({source})",
        }
    drain_trace_name, drain_current = _first_available_trace(waveform, [f"Id({device.get('name')})", f"I({device.get('name')})"])
    if drain_current is None:
        return {
            "name": "jfet_current_sink_shape",
            "ok": False,
            "reason": f"missing Id({device.get('name')})",
        }
    gate_trace_name, gate_current = _first_available_trace(waveform, [f"Ig({device.get('name')})"])
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "jfet_current_sink_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    da = np.real(np.asarray(drain_voltage)).astype(float)
    ga = np.real(np.asarray(gate_voltage)).astype(float)
    sa = np.real(np.asarray(source_voltage)).astype(float)
    idrain = np.abs(np.real(np.asarray(drain_current)).astype(float))
    if gate_current is not None:
        igate = np.abs(np.real(np.asarray(gate_current)).astype(float))
        n = min(da.size, ga.size, sa.size, idrain.size, igate.size)
    else:
        igate = None
        n = min(da.size, ga.size, sa.size, idrain.size)
    if n < 32:
        return {"name": "jfet_current_sink_shape", "ok": False, "reason": "too few waveform samples"}
    da = da[:n]
    ga = ga[:n]
    sa = sa[:n]
    idrain = idrain[:n]
    finite = np.isfinite(da) & np.isfinite(ga) & np.isfinite(sa) & np.isfinite(idrain)
    if igate is not None:
        igate = igate[:n]
        finite = finite & np.isfinite(igate)
    da = da[finite]
    ga = ga[finite]
    sa = sa[finite]
    idrain = idrain[finite]
    if igate is not None:
        igate = igate[finite]
    if da.size < 32:
        return {"name": "jfet_current_sink_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * da.size))
    dw = da[start:]
    gw = ga[start:]
    sw = sa[start:]
    idw = idrain[start:]
    igw = igate[start:] if igate is not None else None
    drain_span = float(np.nanmax(dw) - np.nanmin(dw))
    gate_span = float(np.nanmax(gw) - np.nanmin(gw))
    source_span = float(np.nanmax(sw) - np.nanmin(sw))
    current_span = float(np.nanmax(idw) - np.nanmin(idw))
    current_median = float(np.nanmedian(idw))
    current_flatness_ratio = current_span / max(current_median, 1e-24)
    gate_to_drain_swing_ratio = gate_span / max(drain_span, 1e-24)
    source_to_drain_swing_ratio = source_span / max(drain_span, 1e-24)
    vgs_median = float(np.nanmedian(gw - sw))
    vds_min = float(np.nanmin(dw - sw))
    gate_current_avg = float(np.nanmedian(igw)) if igw is not None else None
    gate_to_drain_current_ratio = (
        gate_current_avg / max(current_median, 1e-24)
        if gate_current_avg is not None else None
    )
    drain_sweep_ok = drain_span >= 2.0
    current_flat_ok = current_median > 1e-6 and current_flatness_ratio <= 0.12
    negative_vgs_ok = -4.0 <= vgs_median <= -0.10
    source_stiff_ok = source_to_drain_swing_ratio <= 0.08
    gate_quiet_ok = gate_to_drain_swing_ratio <= 0.02
    compliance_ok = vds_min >= 0.30
    gate_current_ok = gate_to_drain_current_ratio is None or gate_to_drain_current_ratio <= 1e-3
    ok = (
        drain_sweep_ok
        and current_flat_ok
        and negative_vgs_ok
        and source_stiff_ok
        and gate_quiet_ok
        and compliance_ok
        and gate_current_ok
    )
    return {
        "name": "jfet_current_sink_shape",
        "ok": ok,
        "drain_trace": f"V({drain})",
        "gate_trace": f"V({gate})",
        "source_trace": f"V({source})",
        "drain_current_magnitude_trace": drain_trace_name,
        "gate_current_magnitude_trace": gate_trace_name,
        "drain_voltage_span_v": drain_span,
        "gate_voltage_span_v": gate_span,
        "source_voltage_span_v": source_span,
        "drain_current_median_a": current_median,
        "drain_current_span_a": current_span,
        "drain_current_flatness_ratio": current_flatness_ratio,
        "gate_to_drain_swing_ratio": gate_to_drain_swing_ratio,
        "source_to_drain_swing_ratio": source_to_drain_swing_ratio,
        "median_vgs_v": vgs_median,
        "minimum_vds_v": vds_min,
        "gate_current_median_a": gate_current_avg,
        "gate_to_drain_current_ratio": gate_to_drain_current_ratio,
        "drain_compliance_sweep_ok": drain_sweep_ok,
        "current_flatness_ok": current_flat_ok,
        "negative_vgs_self_bias_ok": negative_vgs_ok,
        "source_self_bias_stiff_ok": source_stiff_ok,
        "gate_quiet_ok": gate_quiet_ok,
        "compliance_headroom_ok": compliance_ok,
        "gate_current_small_ok": gate_current_ok,
        "expected": "self-biased JFET current sink should keep drain current nearly flat across drain-voltage compliance while Vgs stays negative and gate current remains small",
    }


def _mosfet_common_source_diode_load_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    devices = [
        item for item in explanation.get("components", [])
        if item.get("kind") == "mosfet" and len(item.get("nodes", [])) >= 3
    ]
    output_node = str(explanation.get("primary_output_node", "") or "out")
    nmos = next(
        (
            item for item in devices
            if "pmos" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and str(item.get("nodes", ["", "", ""])[0]) == output_node
        ),
        None,
    )
    pmos_load = next(
        (
            item for item in devices
            if "pmos" in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and str(item.get("nodes", ["", "", ""])[0]) == output_node
            and str(item.get("nodes", ["", "", ""])[1]) == output_node
        ),
        None,
    )
    if nmos is None or pmos_load is None:
        return {"name": "mosfet_common_source_diode_load_shape", "ok": False, "reason": "NMOS input device or diode-connected PMOS load not found"}
    n_nodes = nmos.get("nodes", [])
    p_nodes = pmos_load.get("nodes", [])
    if not isinstance(n_nodes, list) or len(n_nodes) < 3 or not isinstance(p_nodes, list) or len(p_nodes) < 3:
        return {"name": "mosfet_common_source_diode_load_shape", "ok": False, "reason": "MOSFET nodes unavailable"}
    gate = str(n_nodes[1])
    load_source = str(p_nodes[2])
    input_node = str(explanation.get("input_node", "") or gate)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    vdd = _trace_for_node(waveform, load_source)
    if x is None or y is None or vdd is None:
        return {
            "name": "mosfet_common_source_diode_load_shape",
            "ok": False,
            "reason": f"missing V({input_node}), V({output_node}), or V({load_source})",
        }
    n_trace_name, n_current = _first_available_trace(waveform, [f"Id({nmos.get('name')})", f"I({nmos.get('name')})"])
    p_trace_name, p_current = _first_available_trace(waveform, [f"Id({pmos_load.get('name')})", f"I({pmos_load.get('name')})"])
    if n_current is None or p_current is None:
        return {
            "name": "mosfet_common_source_diode_load_shape",
            "ok": False,
            "reason": f"missing Id({nmos.get('name')}) or Id({pmos_load.get('name')})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "mosfet_common_source_diode_load_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    va = np.real(np.asarray(vdd)).astype(float)
    ni = np.abs(np.real(np.asarray(n_current)).astype(float))
    pi = np.abs(np.real(np.asarray(p_current)).astype(float))
    n = min(xa.size, ya.size, va.size, ni.size, pi.size)
    if n < 32:
        return {"name": "mosfet_common_source_diode_load_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    va = va[:n]
    ni = ni[:n]
    pi = pi[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(va) & np.isfinite(ni) & np.isfinite(pi)
    xa = xa[finite]
    ya = ya[finite]
    va = va[finite]
    ni = ni[finite]
    pi = pi[finite]
    if xa.size < 32:
        return {"name": "mosfet_common_source_diode_load_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    yw = ya[start:]
    vw = va[start:]
    niw = ni[start:]
    piw = pi[start:]
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    gain = _linear_slope(xw, yw)
    output_corr = _correlation(xw, yw)
    n_current_corr = _correlation(xw, niw)
    n_current_median = float(np.nanmedian(niw))
    p_current_median = float(np.nanmedian(piw))
    current_ratio = p_current_median / max(n_current_median, 1e-24)
    current_match_error = float(np.nanmedian(np.abs(piw - niw))) / max(n_current_median, 1e-24)
    vsg_median = float(np.nanmedian(vw - yw))
    output_median = float(np.nanmedian(yw))
    supply_median = float(np.nanmedian(vw))
    inverted_ok = output_corr is not None and output_corr <= -0.70 and gain is not None and gain < -0.20
    gain_ok = gain is not None and abs(gain) >= 0.40
    input_current_ok = n_current_corr is not None and n_current_corr >= 0.60
    stack_current_ok = 0.90 <= current_ratio <= 1.10 and current_match_error <= 0.05
    diode_load_biased_ok = 0.80 <= vsg_median <= 2.50
    headroom_ok = 0.20 <= output_median <= supply_median - 0.40
    ok = inverted_ok and gain_ok and input_current_ok and stack_current_ok and diode_load_biased_ok and headroom_ok
    return {
        "name": "mosfet_common_source_diode_load_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "supply_trace": f"V({load_source})",
        "nmos_current_magnitude_trace": n_trace_name,
        "pmos_load_current_magnitude_trace": p_trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "estimated_gain": gain,
        "output_input_correlation": output_corr,
        "nmos_current_input_correlation": n_current_corr,
        "nmos_current_median_a": n_current_median,
        "pmos_load_current_median_a": p_current_median,
        "pmos_to_nmos_current_ratio": current_ratio,
        "stack_current_match_error_ratio": current_match_error,
        "diode_load_vsg_median_v": vsg_median,
        "output_median_v": output_median,
        "supply_median_v": supply_median,
        "inversion_ok": inverted_ok,
        "gain_ok": gain_ok,
        "nmos_current_causality_ok": input_current_ok,
        "stack_current_continuity_ok": stack_current_ok,
        "diode_load_biased_ok": diode_load_biased_ok,
        "output_headroom_ok": headroom_ok,
        "expected": "common-source with diode-connected PMOS load should invert at the output while stacked NMOS/PMOS current magnitudes match and the PMOS load remains diode-biased",
    }


def _pmos_common_source_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "mosfet"
            and "pmos" in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "pmos_common_source_shape", "ok": False, "reason": "PMOS device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "pmos_common_source_shape", "ok": False, "reason": "PMOS nodes unavailable"}
    drain = str(nodes[0])
    gate = str(nodes[1])
    source = str(nodes[2])
    input_node = str(explanation.get("input_node", "") or gate)
    output_node = str(explanation.get("primary_output_node", "") or drain)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    source_trace = _trace_for_node(waveform, source)
    if x is None or y is None:
        return {
            "name": "pmos_common_source_shape",
            "ok": False,
            "reason": f"missing V({input_node}) or V({output_node})",
        }
    trace_name, current = _first_available_trace(waveform, [f"Id({device.get('name')})", f"I({device.get('name')})"])
    if current is None:
        return {
            "name": "pmos_common_source_shape",
            "ok": False,
            "reason": f"missing Id({device.get('name')})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "pmos_common_source_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ia = np.abs(np.real(np.asarray(current)).astype(float))
    n = min(xa.size, ya.size, ia.size)
    if n < 16:
        return {"name": "pmos_common_source_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    ia = ia[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ia)
    xa = xa[finite]
    ya = ya[finite]
    ia = ia[finite]
    if xa.size < 16:
        return {"name": "pmos_common_source_shape", "ok": False, "reason": "too few finite waveform samples"}
    input_pp = float(np.nanmax(xa) - np.nanmin(xa))
    output_pp = float(np.nanmax(ya) - np.nanmin(ya))
    gain = output_pp / max(input_pp, 1e-24)
    output_corr = _correlation(xa, ya)
    current_corr = _correlation(xa, ia)
    source_detail: dict[str, Any] = {}
    source_headroom_ok = True
    vsg_ok = True
    if source_trace is not None:
        sa = np.real(np.asarray(source_trace)).astype(float)
        ns = min(sa.size, n)
        sa_raw = sa[:ns]
        xa_s = np.real(np.asarray(x)).astype(float)[:ns]
        ya_s = np.real(np.asarray(y)).astype(float)[:ns]
        ia_s = np.abs(np.real(np.asarray(current)).astype(float))[:ns]
        finite_s = np.isfinite(sa_raw) & np.isfinite(ya_s)
        sa_headroom = sa_raw[finite_s]
        ya_headroom = ya_s[finite_s]
        if sa_headroom.size >= 16:
            start = max(0, int(0.1 * sa_headroom.size))
            source_level = float(np.nanmedian(sa_headroom[start:]))
            output_max = float(np.nanmax(ya_headroom[start:]))
            source_to_output_min = source_level - output_max
            source_headroom_ok = source_to_output_min >= 0.5
            source_detail = {
                "source_trace": f"V({source})",
                "source_level_v": source_level,
                "output_max_v": output_max,
                "source_to_output_min_margin_v": source_to_output_min,
                "source_headroom_ok": source_headroom_ok,
            }
        finite_v = np.isfinite(sa_raw) & np.isfinite(xa_s) & np.isfinite(ia_s)
        sa_v = sa_raw[finite_v]
        xa_v = xa_s[finite_v]
        ia_v = ia_s[finite_v]
        if sa_v.size >= 16:
            vsg = sa_v - xa_v
            vsg_median = float(np.nanmedian(vsg))
            vsg_pp = float(np.nanmax(vsg) - np.nanmin(vsg))
            vsg_input_corr = _correlation(xa_v, vsg)
            vsg_current_corr = _correlation(vsg, ia_v)
            vsg_ok = (
                0.05 <= vsg_median <= 6.0
                and vsg_input_corr is not None
                and vsg_input_corr <= -0.60
                and vsg_current_corr is not None
                and vsg_current_corr >= 0.50
            )
            source_detail.update({
                "vsg_median_v": vsg_median,
                "vsg_peak_to_peak_v": vsg_pp,
                "vsg_input_correlation": vsg_input_corr,
                "vsg_current_correlation": vsg_current_corr,
                "vsg_bias_and_causality_ok": vsg_ok,
            })
    inversion_ok = output_corr is not None and output_corr <= -0.60
    gain_ok = gain >= 5.0
    current_ok = current_corr is not None and current_corr <= -0.50
    ok = inversion_ok and gain_ok and current_ok and source_headroom_ok and vsg_ok
    return {
        "name": "pmos_common_source_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "drain_current_magnitude_trace": trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "output_to_input_gain_v_per_v": gain,
        "output_input_correlation": output_corr,
        "abs_drain_current_input_correlation": current_corr,
        "inversion_ok": inversion_ok,
        "gain_ok": gain_ok,
        "abs_current_anticorrelation_ok": current_ok,
        "expected": "high-side PMOS common-source output should invert relative to the gate while Vsg and abs(Id) decrease as gate voltage rises toward the source rail",
        **source_detail,
    }


def _pmos_source_follower_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "mosfet"
            and "pmos" in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "pmos_source_follower_shape", "ok": False, "reason": "PMOS device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "pmos_source_follower_shape", "ok": False, "reason": "PMOS nodes unavailable"}
    gate = str(nodes[1])
    source = str(nodes[2])
    input_node = str(explanation.get("input_node", "") or gate)
    output_node = str(explanation.get("primary_output_node", "") or source)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    if x is None or y is None:
        return {
            "name": "pmos_source_follower_shape",
            "ok": False,
            "reason": f"missing V({input_node}) or V({output_node})",
        }
    trace_name, current = _first_available_trace(waveform, [f"Id({device.get('name')})", f"I({device.get('name')})"])
    if current is None:
        return {
            "name": "pmos_source_follower_shape",
            "ok": False,
            "reason": f"missing Id({device.get('name')})",
        }
    supply_node = ""
    for component in explanation.get("components", []):
        if component.get("kind") != "voltage_source":
            continue
        source_nodes = component.get("nodes", [])
        if not isinstance(source_nodes, list) or len(source_nodes) < 2:
            continue
        if _is_ground(str(source_nodes[1])):
            supply_node = str(source_nodes[0])
            break
        if _is_ground(str(source_nodes[0])):
            supply_node = str(source_nodes[1])
            break
    supply_trace = _trace_for_node(waveform, supply_node) if supply_node else None
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "pmos_source_follower_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ia = np.abs(np.real(np.asarray(current)).astype(float))
    n = min(xa.size, ya.size, ia.size)
    if n < 16:
        return {"name": "pmos_source_follower_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    ia = ia[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ia)
    xa = xa[finite]
    ya = ya[finite]
    ia = ia[finite]
    if xa.size < 16:
        return {"name": "pmos_source_follower_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    yw = ya[start:]
    iw = ia[start:]
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    gain = _linear_slope(xw, yw)
    output_corr = _correlation(xw, yw)
    current_corr = _correlation(xw, iw)
    vsg = yw - xw
    vgs_abs_avg = float(np.nanmedian(vsg))
    vsg_pp = float(np.nanmax(vsg) - np.nanmin(vsg))
    vsg_input_corr = _correlation(xw, vsg)
    vsg_current_corr = _correlation(vsg, iw)
    in_phase_ok = output_corr is not None and output_corr >= 0.60
    gain_ok = gain is not None and 0.2 <= gain <= 1.20
    vgs_ok = (
        0.35 <= vgs_abs_avg <= 2.50
        and vsg_input_corr is not None
        and vsg_input_corr <= -0.40
        and vsg_current_corr is not None
        and vsg_current_corr >= 0.50
    )
    current_ok = current_corr is not None and current_corr <= -0.50
    supply_detail: dict[str, Any] = {}
    supply_headroom_ok = True
    if supply_trace is not None:
        sa = np.real(np.asarray(supply_trace)).astype(float)
        ns = min(sa.size, xa.size)
        sa = sa[:ns]
        ya_s = ya[:ns]
        finite_s = np.isfinite(sa) & np.isfinite(ya_s)
        sa = sa[finite_s]
        ya_s = ya_s[finite_s]
        if sa.size >= 16:
            start_s = max(0, int(0.1 * sa.size))
            supply_level = float(np.nanmedian(sa[start_s:]))
            output_max = float(np.nanmax(ya_s[start_s:]))
            supply_to_output_min = supply_level - output_max
            supply_headroom_ok = supply_to_output_min >= 0.20
            supply_detail = {
                "supply_trace": f"V({supply_node})",
                "supply_level_v": supply_level,
                "output_max_v": output_max,
                "supply_to_output_min_margin_v": supply_to_output_min,
                "supply_headroom_ok": supply_headroom_ok,
            }
    ok = in_phase_ok and gain_ok and vgs_ok and current_ok and supply_headroom_ok
    return {
        "name": "pmos_source_follower_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "drain_current_magnitude_trace": trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "estimated_follower_gain": gain,
        "output_input_correlation": output_corr,
        "output_minus_input_median_v": vgs_abs_avg,
        "vsg_peak_to_peak_v": vsg_pp,
        "vsg_input_correlation": vsg_input_corr,
        "vsg_current_correlation": vsg_current_corr,
        "abs_drain_current_input_correlation": current_corr,
        "in_phase_ok": in_phase_ok,
        "gain_below_unity_ok": gain_ok,
        "vsg_offset_and_causality_ok": vgs_ok,
        "abs_current_anticorrelation_ok": current_ok,
        "expected": "PMOS source follower output should track the gate upward by roughly Vsg while Vsg and abs(Id) decrease as the gate/output rise toward the pull-up rail",
        **supply_detail,
    }


def _mosfet_source_follower_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "mosfet"
            and "pmos" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "mosfet_source_follower_shape", "ok": False, "reason": "NMOS device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "mosfet_source_follower_shape", "ok": False, "reason": "NMOS nodes unavailable"}
    drain = str(nodes[0])
    gate = str(nodes[1])
    source = str(nodes[2])
    input_node = str(explanation.get("input_node", "") or gate)
    output_node = str(explanation.get("primary_output_node", "") or source)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    if x is None or y is None:
        return {
            "name": "mosfet_source_follower_shape",
            "ok": False,
            "reason": f"missing V({input_node}) or V({output_node})",
        }
    trace_name, current = _first_available_trace(waveform, [f"Id({device.get('name')})", f"I({device.get('name')})"])
    if current is None:
        return {
            "name": "mosfet_source_follower_shape",
            "ok": False,
            "reason": f"missing Id({device.get('name')})",
        }
    supply_trace = _trace_for_node(waveform, drain)
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "mosfet_source_follower_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ia = np.abs(np.real(np.asarray(current)).astype(float))
    n = min(xa.size, ya.size, ia.size)
    if n < 16:
        return {"name": "mosfet_source_follower_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    ia = ia[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ia)
    xa = xa[finite]
    ya = ya[finite]
    ia = ia[finite]
    if xa.size < 16:
        return {"name": "mosfet_source_follower_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    yw = ya[start:]
    iw = ia[start:]
    vgs = xw - yw
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    vgs_pp = float(np.nanmax(vgs) - np.nanmin(vgs))
    current_pp = float(np.nanmax(iw) - np.nanmin(iw))
    gain = _linear_slope(xw, yw)
    output_corr = _correlation(xw, yw)
    current_corr = _correlation(xw, iw)
    vgs_current_corr = _correlation(vgs, iw)
    vgs_avg = float(np.nanmedian(vgs))
    output_avg = float(np.nanmedian(yw))
    in_phase_ok = output_corr is not None and output_corr >= 0.60
    gain_ok = gain is not None and 0.2 <= gain <= 1.15
    vgs_ok = 0.35 <= vgs_avg <= 4.0 and vgs_pp <= max(0.6 * input_pp, 1e-9)
    current_ok = current_corr is not None and current_corr >= 0.50
    vgs_current_ok = vgs_current_corr is not None and vgs_current_corr >= 0.50
    output_bias_ok = output_avg > 0.05
    supply_detail: dict[str, Any] = {}
    supply_headroom_ok = True
    if supply_trace is not None:
        sa = np.real(np.asarray(supply_trace)).astype(float)
        ns = min(sa.size, n)
        sa = sa[:ns]
        ya_s = np.real(np.asarray(y)).astype(float)[:ns]
        finite_s = np.isfinite(sa) & np.isfinite(ya_s)
        sa = sa[finite_s]
        ya_s = ya_s[finite_s]
        if sa.size >= 16:
            start_s = max(0, int(0.1 * sa.size))
            supply_level = float(np.nanmedian(sa[start_s:]))
            output_max = float(np.nanmax(ya_s[start_s:]))
            supply_to_output_min = supply_level - output_max
            supply_headroom_ok = supply_to_output_min >= 0.20
            supply_detail = {
                "supply_trace": f"V({drain})",
                "supply_level_v": supply_level,
                "output_max_v": output_max,
                "supply_to_output_min_margin_v": supply_to_output_min,
                "supply_headroom_ok": supply_headroom_ok,
            }
    ok = (
        in_phase_ok
        and gain_ok
        and vgs_ok
        and current_ok
        and vgs_current_ok
        and output_bias_ok
        and supply_headroom_ok
    )
    return {
        "name": "mosfet_source_follower_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "drain_current_magnitude_trace": trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "vgs_peak_to_peak_v": vgs_pp,
        "drain_current_peak_to_peak_a": current_pp,
        "estimated_follower_gain": gain,
        "output_input_correlation": output_corr,
        "gate_minus_output_median_v": vgs_avg,
        "output_median_v": output_avg,
        "abs_drain_current_input_correlation": current_corr,
        "vgs_current_correlation": vgs_current_corr,
        "in_phase_ok": in_phase_ok,
        "gain_below_unity_ok": gain_ok,
        "vgs_offset_ok": vgs_ok,
        "abs_current_correlation_ok": current_ok,
        "vgs_current_correlation_ok": vgs_current_ok,
        "output_bias_ok": output_bias_ok,
        "expected": "NMOS source follower output should track the gate below it by a positive Vgs offset while drain-current magnitude increases with gate and residual Vgs",
        **supply_detail,
    }


def _bjt_complementary_emitter_follower_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    output_node = str(explanation.get("primary_output_node", "out") or "out")
    devices = [
        item for item in explanation.get("components", [])
        if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3
    ]
    upper = next(
        (
            item for item in devices
            if "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and str(item.get("nodes", ["", "", ""])[2]) == output_node
        ),
        None,
    )
    lower = next(
        (
            item for item in devices
            if "pnp" in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and str(item.get("nodes", ["", "", ""])[2]) == output_node
        ),
        None,
    )
    if upper is None or lower is None:
        return {"name": "bjt_complementary_emitter_follower_shape", "ok": False, "reason": "complementary BJT pair not found"}
    input_node = str(explanation.get("input_node", "") or "in")
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    if x is None or y is None:
        return {
            "name": "bjt_complementary_emitter_follower_shape",
            "ok": False,
            "reason": f"missing V({input_node}) or V({output_node})",
        }
    upper_trace_name, upper_current = _first_available_trace(waveform, [f"Ic({upper.get('name')})", f"I({upper.get('name')})"])
    lower_trace_name, lower_current = _first_available_trace(waveform, [f"Ic({lower.get('name')})", f"I({lower.get('name')})"])
    if upper_current is None or lower_current is None:
        return {
            "name": "bjt_complementary_emitter_follower_shape",
            "ok": False,
            "reason": f"missing Ic({upper.get('name')}) or Ic({lower.get('name')})",
        }
    upper_base = str(upper.get("nodes", ["", "", ""])[1])
    lower_base = str(lower.get("nodes", ["", "", ""])[1])
    upper_base_trace = _trace_for_node(waveform, upper_base)
    lower_base_trace = _trace_for_node(waveform, lower_base)
    if upper_base_trace is None or lower_base_trace is None:
        return {
            "name": "bjt_complementary_emitter_follower_shape",
            "ok": False,
            "reason": f"missing V({upper_base}) or V({lower_base})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "bjt_complementary_emitter_follower_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ub = np.real(np.asarray(upper_base_trace)).astype(float)
    lb = np.real(np.asarray(lower_base_trace)).astype(float)
    iu = np.abs(np.real(np.asarray(upper_current)).astype(float))
    il = np.abs(np.real(np.asarray(lower_current)).astype(float))
    n = min(xa.size, ya.size, ub.size, lb.size, iu.size, il.size)
    if n < 32:
        return {"name": "bjt_complementary_emitter_follower_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    ub = ub[:n]
    lb = lb[:n]
    iu = iu[:n]
    il = il[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ub) & np.isfinite(lb) & np.isfinite(iu) & np.isfinite(il)
    xa = xa[finite]
    ya = ya[finite]
    ub = ub[finite]
    lb = lb[finite]
    iu = iu[finite]
    il = il[finite]
    if xa.size < 32:
        return {"name": "bjt_complementary_emitter_follower_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    yw = ya[start:]
    upper_vbe = ub[start:] - yw
    lower_veb = yw - lb[start:]
    iuw = iu[start:]
    ilw = il[start:]
    gain = _linear_slope(xw, yw)
    output_corr = _correlation(xw, yw)
    upper_corr = _correlation(xw, iuw)
    lower_corr = _correlation(xw, ilw)
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    track_error_avg = float(np.nanmean(np.abs(yw - xw)))
    centered = xw - float(np.nanmedian(xw))
    swing = max(float(np.nanmax(centered) - np.nanmin(centered)), 1e-24)
    high = centered > 0.20 * swing
    low = centered < -0.20 * swing
    upper_high = float(np.nanmedian(iuw[high])) if np.any(high) else 0.0
    upper_low = float(np.nanmedian(iuw[low])) if np.any(low) else 0.0
    lower_high = float(np.nanmedian(ilw[high])) if np.any(high) else 0.0
    lower_low = float(np.nanmedian(ilw[low])) if np.any(low) else 0.0
    upper_vbe_median = float(np.nanmedian(upper_vbe))
    lower_veb_median = float(np.nanmedian(lower_veb))
    upper_vbe_pp = float(np.nanmax(upper_vbe) - np.nanmin(upper_vbe))
    lower_veb_pp = float(np.nanmax(lower_veb) - np.nanmin(lower_veb))
    upper_vbe_high = float(np.nanmedian(upper_vbe[high])) if np.any(high) else 0.0
    upper_vbe_low = float(np.nanmedian(upper_vbe[low])) if np.any(low) else 0.0
    lower_veb_high = float(np.nanmedian(lower_veb[high])) if np.any(high) else 0.0
    lower_veb_low = float(np.nanmedian(lower_veb[low])) if np.any(low) else 0.0
    upper_vbe_current_corr = _correlation(upper_vbe, iuw)
    lower_veb_current_corr = _correlation(lower_veb, ilw)
    upper_steering_ratio = upper_high / max(upper_low, 1e-24)
    lower_steering_ratio = lower_low / max(lower_high, 1e-24)
    in_phase_ok = output_corr is not None and output_corr >= 0.80
    gain_ok = gain is not None and 0.60 <= gain <= 1.15
    tracking_ok = track_error_avg <= max(0.08 * input_pp, 0.05)
    upper_ok = upper_corr is not None and upper_corr >= 0.35 and upper_steering_ratio >= 1.15
    lower_ok = lower_corr is not None and lower_corr <= -0.35 and lower_steering_ratio >= 1.15
    upper_control_ok = (
        0.45 <= upper_vbe_median <= 0.90
        and upper_vbe_pp > 1e-4
        and upper_vbe_high > upper_vbe_low
        and upper_vbe_current_corr is not None
        and upper_vbe_current_corr >= 0.60
    )
    lower_control_ok = (
        0.45 <= lower_veb_median <= 0.90
        and lower_veb_pp > 1e-4
        and lower_veb_low > lower_veb_high
        and lower_veb_current_corr is not None
        and lower_veb_current_corr >= 0.60
    )
    ok = in_phase_ok and gain_ok and tracking_ok and upper_ok and lower_ok and upper_control_ok and lower_control_ok
    return {
        "name": "bjt_complementary_emitter_follower_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "upper_base_trace": f"V({upper_base})",
        "lower_base_trace": f"V({lower_base})",
        "upper_current_magnitude_trace": upper_trace_name,
        "lower_current_magnitude_trace": lower_trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "estimated_follower_gain": gain,
        "output_input_correlation": output_corr,
        "average_tracking_error_v": track_error_avg,
        "upper_abs_current_input_correlation": upper_corr,
        "lower_abs_current_input_correlation": lower_corr,
        "upper_vbe_median_v": upper_vbe_median,
        "lower_veb_median_v": lower_veb_median,
        "upper_vbe_peak_to_peak_v": upper_vbe_pp,
        "lower_veb_peak_to_peak_v": lower_veb_pp,
        "upper_vbe_high_half_median_v": upper_vbe_high,
        "upper_vbe_low_half_median_v": upper_vbe_low,
        "lower_veb_high_half_median_v": lower_veb_high,
        "lower_veb_low_half_median_v": lower_veb_low,
        "upper_vbe_current_correlation": upper_vbe_current_corr,
        "lower_veb_current_correlation": lower_veb_current_corr,
        "upper_current_high_half_median_a": upper_high,
        "upper_current_low_half_median_a": upper_low,
        "lower_current_high_half_median_a": lower_high,
        "lower_current_low_half_median_a": lower_low,
        "upper_steering_ratio": upper_steering_ratio,
        "lower_steering_ratio": lower_steering_ratio,
        "in_phase_ok": in_phase_ok,
        "gain_near_unity_ok": gain_ok,
        "tracking_error_ok": tracking_ok,
        "upper_sources_high_half_ok": upper_ok,
        "lower_sinks_low_half_ok": lower_ok,
        "upper_vbe_control_ok": upper_control_ok,
        "lower_veb_control_ok": lower_control_ok,
        "expected": "complementary emitter follower should track the drive while upper NPN Vbe/current rises on high-output half-cycles and lower PNP Veb/current rises on low-output half-cycles",
    }


def _bjt_emitter_follower_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "bjt"
            and "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "bjt_emitter_follower_shape", "ok": False, "reason": "NPN device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "bjt_emitter_follower_shape", "ok": False, "reason": "BJT nodes unavailable"}
    collector = str(nodes[0])
    base = str(nodes[1])
    emitter = str(nodes[2])
    input_node = str(explanation.get("input_node", "") or base)
    output_node = str(explanation.get("primary_output_node", "") or emitter)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    if x is None or y is None:
        return {
            "name": "bjt_emitter_follower_shape",
            "ok": False,
            "reason": f"missing V({input_node}) or V({output_node})",
        }
    trace_name, current = _first_available_trace(waveform, [f"Ic({device.get('name')})", f"I({device.get('name')})"])
    if current is None:
        return {
            "name": "bjt_emitter_follower_shape",
            "ok": False,
            "reason": f"missing Ic({device.get('name')})",
        }
    supply_trace = _trace_for_node(waveform, collector)
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "bjt_emitter_follower_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ia = np.abs(np.real(np.asarray(current)).astype(float))
    n = min(xa.size, ya.size, ia.size)
    if n < 16:
        return {"name": "bjt_emitter_follower_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    ia = ia[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ia)
    xa = xa[finite]
    ya = ya[finite]
    ia = ia[finite]
    if xa.size < 16:
        return {"name": "bjt_emitter_follower_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    yw = ya[start:]
    iw = ia[start:]
    vbe = xw - yw
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    vbe_pp = float(np.nanmax(vbe) - np.nanmin(vbe))
    current_pp = float(np.nanmax(iw) - np.nanmin(iw))
    gain = _linear_slope(xw, yw)
    output_corr = _correlation(xw, yw)
    current_corr = _correlation(xw, iw)
    vbe_current_corr = _correlation(vbe, iw)
    vbe_avg = float(np.nanmedian(vbe))
    output_avg = float(np.nanmedian(yw))
    current_avg = float(np.nanmedian(iw))
    in_phase_ok = output_corr is not None and output_corr >= 0.60
    gain_ok = gain is not None and 0.20 <= gain <= 1.10
    vbe_ok = 0.45 <= vbe_avg <= 0.90 and vbe_pp <= max(0.12 * input_pp, 1e-9)
    current_ok = current_corr is not None and current_corr >= 0.50
    vbe_current_ok = vbe_current_corr is not None and vbe_current_corr >= 0.50
    output_bias_ok = output_avg > 0.05 and current_avg > 1e-6
    supply_detail: dict[str, Any] = {}
    supply_headroom_ok = True
    if supply_trace is not None:
        sa = np.real(np.asarray(supply_trace)).astype(float)
        ns = min(sa.size, n)
        sa = sa[:ns]
        ya_s = np.real(np.asarray(y)).astype(float)[:ns]
        finite_s = np.isfinite(sa) & np.isfinite(ya_s)
        sa = sa[finite_s]
        ya_s = ya_s[finite_s]
        if sa.size >= 16:
            start_s = max(0, int(0.1 * sa.size))
            supply_level = float(np.nanmedian(sa[start_s:]))
            output_max = float(np.nanmax(ya_s[start_s:]))
            supply_to_output_min = supply_level - output_max
            supply_headroom_ok = supply_to_output_min >= 0.20
            supply_detail = {
                "supply_trace": f"V({collector})",
                "supply_level_v": supply_level,
                "output_max_v": output_max,
                "supply_to_output_min_margin_v": supply_to_output_min,
                "supply_headroom_ok": supply_headroom_ok,
            }
    ok = (
        in_phase_ok
        and gain_ok
        and vbe_ok
        and current_ok
        and vbe_current_ok
        and output_bias_ok
        and supply_headroom_ok
    )
    return {
        "name": "bjt_emitter_follower_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "collector_current_magnitude_trace": trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "vbe_peak_to_peak_v": vbe_pp,
        "collector_current_peak_to_peak_a": current_pp,
        "collector_current_median_a": current_avg,
        "estimated_follower_gain": gain,
        "output_input_correlation": output_corr,
        "input_minus_output_median_v": vbe_avg,
        "output_median_v": output_avg,
        "abs_collector_current_input_correlation": current_corr,
        "vbe_current_correlation": vbe_current_corr,
        "in_phase_ok": in_phase_ok,
        "gain_below_unity_ok": gain_ok,
        "vbe_offset_ok": vbe_ok,
        "abs_current_correlation_ok": current_ok,
        "vbe_current_correlation_ok": vbe_current_ok,
        "output_bias_ok": output_bias_ok,
        "expected": "NPN emitter follower output should track the base below it by about one Vbe while collector-current magnitude increases with base and residual Vbe",
        **supply_detail,
    }


def _bjt_darlington_emitter_follower_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    bjts = [
        item for item in explanation.get("components", [])
        if item.get("kind") == "bjt"
        and "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
        and len(item.get("nodes", [])) >= 3
    ]
    driver: dict[str, Any] | None = None
    output_device: dict[str, Any] | None = None
    for candidate_driver in bjts:
        driver_nodes = candidate_driver.get("nodes", [])
        if not isinstance(driver_nodes, list) or len(driver_nodes) < 3:
            continue
        for candidate_output in bjts:
            if candidate_output is candidate_driver:
                continue
            out_nodes = candidate_output.get("nodes", [])
            if isinstance(out_nodes, list) and len(out_nodes) >= 3 and str(out_nodes[1]) == str(driver_nodes[2]):
                driver = candidate_driver
                output_device = candidate_output
                break
        if driver is not None and output_device is not None:
            break
    if driver is None or output_device is None:
        return {"name": "bjt_darlington_emitter_follower_shape", "ok": False, "reason": "Darlington BJT pair not found"}
    driver_nodes = driver.get("nodes", [])
    output_nodes = output_device.get("nodes", [])
    input_node = str(explanation.get("input_node", "") or driver_nodes[1])
    mid_node = str(driver_nodes[2])
    output_node = str(explanation.get("primary_output_node", "") or output_nodes[2])
    x = _trace_for_node(waveform, input_node)
    mid = _trace_for_node(waveform, mid_node)
    y = _trace_for_node(waveform, output_node)
    if x is None or mid is None or y is None:
        return {
            "name": "bjt_darlington_emitter_follower_shape",
            "ok": False,
            "reason": f"missing V({input_node}), V({mid_node}), or V({output_node})",
        }
    driver_trace_name, driver_current = _first_available_trace(waveform, [f"Ic({driver.get('name')})", f"I({driver.get('name')})"])
    output_trace_name, output_current = _first_available_trace(waveform, [f"Ic({output_device.get('name')})", f"I({output_device.get('name')})"])
    if driver_current is None or output_current is None:
        return {
            "name": "bjt_darlington_emitter_follower_shape",
            "ok": False,
            "reason": f"missing Ic({driver.get('name')}) or Ic({output_device.get('name')})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "bjt_darlington_emitter_follower_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ma = np.real(np.asarray(mid)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    idrv = np.abs(np.real(np.asarray(driver_current)).astype(float))
    iout = np.abs(np.real(np.asarray(output_current)).astype(float))
    n = min(xa.size, ma.size, ya.size, idrv.size, iout.size)
    if n < 32:
        return {"name": "bjt_darlington_emitter_follower_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ma = ma[:n]
    ya = ya[:n]
    idrv = idrv[:n]
    iout = iout[:n]
    finite = np.isfinite(xa) & np.isfinite(ma) & np.isfinite(ya) & np.isfinite(idrv) & np.isfinite(iout)
    xa = xa[finite]
    ma = ma[finite]
    ya = ya[finite]
    idrv = idrv[finite]
    iout = iout[finite]
    if xa.size < 32:
        return {"name": "bjt_darlington_emitter_follower_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    mw = ma[start:]
    yw = ya[start:]
    idw = idrv[start:]
    iow = iout[start:]
    gain = _linear_slope(xw, yw)
    output_corr = _correlation(xw, yw)
    mid_corr = _correlation(xw, mw)
    first_vbe = xw - mw
    second_vbe = mw - yw
    total_vbe = xw - yw
    input_mid_drop = float(np.nanmedian(first_vbe))
    mid_output_drop = float(np.nanmedian(second_vbe))
    total_drop = float(np.nanmedian(total_vbe))
    first_vbe_pp = float(np.nanmax(first_vbe) - np.nanmin(first_vbe))
    second_vbe_pp = float(np.nanmax(second_vbe) - np.nanmin(second_vbe))
    total_vbe_pp = float(np.nanmax(total_vbe) - np.nanmin(total_vbe))
    first_vbe_driver_current_corr = _correlation(first_vbe, idw)
    second_vbe_output_current_corr = _correlation(second_vbe, iow)
    total_vbe_output_current_corr = _correlation(total_vbe, iow)
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    driver_current_avg = float(np.nanmedian(idw))
    output_current_avg = float(np.nanmedian(iow))
    current_ratio = output_current_avg / max(driver_current_avg, 1e-24)
    in_phase_ok = output_corr is not None and output_corr >= 0.80 and mid_corr is not None and mid_corr >= 0.80
    gain_ok = gain is not None and 0.50 <= gain <= 1.15
    first_vbe_ok = 0.35 <= input_mid_drop <= 1.05
    second_vbe_ok = 0.35 <= mid_output_drop <= 1.05
    total_drop_ok = 0.85 <= total_drop <= 2.10
    current_ratio_ok = current_ratio >= 8.0
    vbe_causality_ok = (
        first_vbe_driver_current_corr is not None
        and first_vbe_driver_current_corr >= 0.50
        and second_vbe_output_current_corr is not None
        and second_vbe_output_current_corr >= 0.50
        and total_vbe_output_current_corr is not None
        and total_vbe_output_current_corr >= 0.50
    )
    ok = (
        in_phase_ok
        and gain_ok
        and first_vbe_ok
        and second_vbe_ok
        and total_drop_ok
        and current_ratio_ok
        and vbe_causality_ok
    )
    return {
        "name": "bjt_darlington_emitter_follower_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "intermediate_trace": f"V({mid_node})",
        "output_trace": f"V({output_node})",
        "driver_current_magnitude_trace": driver_trace_name,
        "output_current_magnitude_trace": output_trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "estimated_follower_gain": gain,
        "output_input_correlation": output_corr,
        "intermediate_input_correlation": mid_corr,
        "input_to_intermediate_median_drop_v": input_mid_drop,
        "intermediate_to_output_median_drop_v": mid_output_drop,
        "input_to_output_median_drop_v": total_drop,
        "first_vbe_peak_to_peak_v": first_vbe_pp,
        "second_vbe_peak_to_peak_v": second_vbe_pp,
        "total_vbe_peak_to_peak_v": total_vbe_pp,
        "first_vbe_driver_current_correlation": first_vbe_driver_current_corr,
        "second_vbe_output_current_correlation": second_vbe_output_current_corr,
        "total_vbe_output_current_correlation": total_vbe_output_current_corr,
        "driver_current_median_a": driver_current_avg,
        "output_current_median_a": output_current_avg,
        "output_to_driver_current_ratio": current_ratio,
        "in_phase_ok": in_phase_ok,
        "gain_near_unity_ok": gain_ok,
        "first_vbe_drop_ok": first_vbe_ok,
        "second_vbe_drop_ok": second_vbe_ok,
        "two_vbe_drop_ok": total_drop_ok,
        "compound_current_gain_ok": current_ratio_ok,
        "vbe_causality_ok": vbe_causality_ok,
        "expected": "Darlington emitter follower should track in phase with two Vbe drops; residual Vbe swings should correlate with driver/output currents and output-device current should be much larger than driver current",
    }


def _bjt_sziklai_emitter_follower_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    bjt_devices = [
        item for item in explanation.get("components", [])
        if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3
    ]
    npns = [
        item for item in bjt_devices
        if "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
    ]
    pnps = [
        item for item in bjt_devices
        if "pnp" in f"{item.get('value', '')} {item.get('line', '')}".lower()
    ]
    driver: dict[str, Any] | None = None
    pass_device: dict[str, Any] | None = None
    for candidate_driver in npns:
        driver_nodes = candidate_driver.get("nodes", [])
        if not isinstance(driver_nodes, list) or len(driver_nodes) < 3:
            continue
        for candidate_pass in pnps:
            pass_nodes = candidate_pass.get("nodes", [])
            if (
                isinstance(pass_nodes, list)
                and len(pass_nodes) >= 3
                and str(pass_nodes[1]) == str(driver_nodes[0])
                and str(pass_nodes[0]) == str(driver_nodes[2])
            ):
                driver = candidate_driver
                pass_device = candidate_pass
                break
        if driver is not None and pass_device is not None:
            break
    if driver is None or pass_device is None:
        return {"name": "bjt_sziklai_emitter_follower_shape", "ok": False, "reason": "Sziklai BJT pair not found"}
    driver_nodes = driver.get("nodes", [])
    pass_nodes = pass_device.get("nodes", [])
    input_node = str(explanation.get("input_node", "") or driver_nodes[1])
    control_node = str(driver_nodes[0])
    pass_emitter_node = str(pass_nodes[2])
    output_node = str(explanation.get("primary_output_node", "") or pass_nodes[0])
    x = _trace_for_node(waveform, input_node)
    control = _trace_for_node(waveform, control_node)
    pass_emitter = _trace_for_node(waveform, pass_emitter_node)
    y = _trace_for_node(waveform, output_node)
    if x is None or control is None or pass_emitter is None or y is None:
        return {
            "name": "bjt_sziklai_emitter_follower_shape",
            "ok": False,
            "reason": f"missing V({input_node}), V({control_node}), V({pass_emitter_node}), or V({output_node})",
        }
    driver_trace_name, driver_current = _first_available_trace(waveform, [f"Ic({driver.get('name')})", f"I({driver.get('name')})"])
    pass_trace_name, pass_current = _first_available_trace(waveform, [f"Ic({pass_device.get('name')})", f"I({pass_device.get('name')})"])
    if driver_current is None or pass_current is None:
        return {
            "name": "bjt_sziklai_emitter_follower_shape",
            "ok": False,
            "reason": f"missing Ic({driver.get('name')}) or Ic({pass_device.get('name')})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "bjt_sziklai_emitter_follower_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ca = np.real(np.asarray(control)).astype(float)
    ea = np.real(np.asarray(pass_emitter)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    idrv = np.abs(np.real(np.asarray(driver_current)).astype(float))
    ipass = np.abs(np.real(np.asarray(pass_current)).astype(float))
    n = min(xa.size, ca.size, ea.size, ya.size, idrv.size, ipass.size)
    if n < 32:
        return {"name": "bjt_sziklai_emitter_follower_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ca = ca[:n]
    ea = ea[:n]
    ya = ya[:n]
    idrv = idrv[:n]
    ipass = ipass[:n]
    finite = np.isfinite(xa) & np.isfinite(ca) & np.isfinite(ea) & np.isfinite(ya) & np.isfinite(idrv) & np.isfinite(ipass)
    xa = xa[finite]
    ca = ca[finite]
    ea = ea[finite]
    ya = ya[finite]
    idrv = idrv[finite]
    ipass = ipass[finite]
    if xa.size < 32:
        return {"name": "bjt_sziklai_emitter_follower_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    cw = ca[start:]
    ew = ea[start:]
    yw = ya[start:]
    idw = idrv[start:]
    ipw = ipass[start:]
    gain = _linear_slope(xw, yw)
    output_corr = _correlation(xw, yw)
    driver_vbe = xw - yw
    pass_veb = ew - cw
    input_output_drop = float(np.nanmedian(driver_vbe))
    driver_vbe_pp = float(np.nanmax(driver_vbe) - np.nanmin(driver_vbe))
    pass_veb_median = float(np.nanmedian(pass_veb))
    pass_veb_pp = float(np.nanmax(pass_veb) - np.nanmin(pass_veb))
    driver_vbe_driver_current_corr = _correlation(driver_vbe, idw)
    pass_veb_control_corr = _correlation(cw, pass_veb)
    pass_veb_pass_current_corr = _correlation(pass_veb, ipw)
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    control_pp = float(np.nanmax(cw) - np.nanmin(cw))
    control_to_output_pp_ratio = control_pp / max(output_pp, 1e-24)
    driver_current_avg = float(np.nanmedian(idw))
    pass_current_avg = float(np.nanmedian(ipw))
    current_ratio = pass_current_avg / max(driver_current_avg, 1e-24)
    in_phase_ok = output_corr is not None and output_corr >= 0.80
    gain_ok = gain is not None and 0.60 <= gain <= 1.15
    one_vbe_ok = 0.35 <= input_output_drop <= 1.05
    control_quiet_ok = control_to_output_pp_ratio <= 0.25
    current_ratio_ok = current_ratio >= 8.0
    control_causality_ok = (
        driver_vbe_driver_current_corr is not None
        and driver_vbe_driver_current_corr >= 0.50
        and 0.35 <= pass_veb_median <= 1.20
        and pass_veb_control_corr is not None
        and pass_veb_control_corr <= -0.60
        and pass_veb_pass_current_corr is not None
        and pass_veb_pass_current_corr >= 0.50
    )
    ok = in_phase_ok and gain_ok and one_vbe_ok and control_quiet_ok and current_ratio_ok and control_causality_ok
    return {
        "name": "bjt_sziklai_emitter_follower_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "control_trace": f"V({control_node})",
        "pass_emitter_trace": f"V({pass_emitter_node})",
        "output_trace": f"V({output_node})",
        "driver_current_magnitude_trace": driver_trace_name,
        "pass_current_magnitude_trace": pass_trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "control_peak_to_peak_v": control_pp,
        "control_to_output_pp_ratio": control_to_output_pp_ratio,
        "estimated_follower_gain": gain,
        "output_input_correlation": output_corr,
        "input_to_output_median_drop_v": input_output_drop,
        "driver_vbe_peak_to_peak_v": driver_vbe_pp,
        "pass_veb_median_v": pass_veb_median,
        "pass_veb_peak_to_peak_v": pass_veb_pp,
        "driver_vbe_driver_current_correlation": driver_vbe_driver_current_corr,
        "pass_veb_control_correlation": pass_veb_control_corr,
        "pass_veb_pass_current_correlation": pass_veb_pass_current_corr,
        "driver_current_median_a": driver_current_avg,
        "pass_current_median_a": pass_current_avg,
        "pass_to_driver_current_ratio": current_ratio,
        "in_phase_ok": in_phase_ok,
        "gain_near_unity_ok": gain_ok,
        "one_vbe_drop_ok": one_vbe_ok,
        "control_node_small_signal_ok": control_quiet_ok,
        "compound_current_gain_ok": current_ratio_ok,
        "control_voltage_causality_ok": control_causality_ok,
        "expected": "Sziklai emitter follower should track in phase with one driver Vbe drop; the small internal control-node swing should set PNP pass Veb/current while pass-device current is much larger than driver current",
    }


def _jfet_source_follower_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "jfet" and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "jfet_source_follower_shape", "ok": False, "reason": "JFET device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "jfet_source_follower_shape", "ok": False, "reason": "JFET nodes unavailable"}
    gate = str(nodes[1])
    source = str(nodes[2])
    input_node = str(explanation.get("input_node", "") or gate)
    output_node = str(explanation.get("primary_output_node", "") or source)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    if x is None or y is None:
        return {
            "name": "jfet_source_follower_shape",
            "ok": False,
            "reason": f"missing V({input_node}) or V({output_node})",
        }
    drain_trace_name, drain_current = _first_available_trace(waveform, [f"Id({device.get('name')})", f"I({device.get('name')})"])
    if drain_current is None:
        return {
            "name": "jfet_source_follower_shape",
            "ok": False,
            "reason": f"missing Id({device.get('name')})",
        }
    gate_trace_name, gate_current = _first_available_trace(waveform, [f"Ig({device.get('name')})"])
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "jfet_source_follower_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    idrain = np.abs(np.real(np.asarray(drain_current)).astype(float))
    if gate_current is not None:
        igate = np.abs(np.real(np.asarray(gate_current)).astype(float))
        n = min(xa.size, ya.size, idrain.size, igate.size)
    else:
        igate = None
        n = min(xa.size, ya.size, idrain.size)
    if n < 32:
        return {"name": "jfet_source_follower_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    idrain = idrain[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(idrain)
    if igate is not None:
        igate = igate[:n]
        finite = finite & np.isfinite(igate)
    xa = xa[finite]
    ya = ya[finite]
    idrain = idrain[finite]
    if igate is not None:
        igate = igate[finite]
    if xa.size < 32:
        return {"name": "jfet_source_follower_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    yw = ya[start:]
    idw = idrain[start:]
    igw = igate[start:] if igate is not None else None
    gain = _linear_slope(xw, yw)
    corr = _correlation(xw, yw)
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    vgs_median = float(np.nanmedian(xw - yw))
    source_avg = float(np.nanmedian(yw))
    drain_current_avg = float(np.nanmedian(idw))
    gate_current_avg = float(np.nanmedian(igw)) if igw is not None else None
    gate_to_drain_current_ratio = (
        gate_current_avg / max(drain_current_avg, 1e-24)
        if gate_current_avg is not None else None
    )
    in_phase_ok = corr is not None and corr >= 0.80
    gain_ok = gain is not None and 0.45 <= gain <= 1.10
    negative_vgs_ok = -4.0 <= vgs_median <= -0.10
    self_bias_ok = source_avg > 0.10 and drain_current_avg > 1e-6
    gate_current_ok = gate_to_drain_current_ratio is None or gate_to_drain_current_ratio <= 1e-3
    ok = in_phase_ok and gain_ok and negative_vgs_ok and self_bias_ok and gate_current_ok
    return {
        "name": "jfet_source_follower_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "drain_current_magnitude_trace": drain_trace_name,
        "gate_current_magnitude_trace": gate_trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "estimated_follower_gain": gain,
        "output_input_correlation": corr,
        "median_vgs_v": vgs_median,
        "source_median_v": source_avg,
        "drain_current_median_a": drain_current_avg,
        "gate_current_median_a": gate_current_avg,
        "gate_to_drain_current_ratio": gate_to_drain_current_ratio,
        "in_phase_ok": in_phase_ok,
        "gain_below_unity_ok": gain_ok,
        "negative_vgs_self_bias_ok": negative_vgs_ok,
        "source_self_bias_current_ok": self_bias_ok,
        "gate_current_small_ok": gate_current_ok,
        "expected": "JFET source follower should track in phase with negative self-biased Vgs, finite drain/source current, and near-zero gate current if saved",
    }


def _jfet_common_source_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    if _looks_like_frequency_axis(waveform):
        return {"name": "jfet_common_source_shape", "ok": True, "reason": "AC frequency-domain case uses bypass/gain checks"}
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "jfet" and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "jfet_common_source_shape", "ok": False, "reason": "JFET device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "jfet_common_source_shape", "ok": False, "reason": "JFET nodes unavailable"}
    drain = str(nodes[0])
    gate = str(nodes[1])
    source = str(nodes[2])
    input_node = str(explanation.get("input_node", "") or gate)
    output_node = str(explanation.get("primary_output_node", "") or drain)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    src = _trace_for_node(waveform, source)
    if x is None or y is None or src is None:
        return {
            "name": "jfet_common_source_shape",
            "ok": False,
            "reason": f"missing V({input_node}), V({output_node}), or V({source})",
        }
    drain_trace_name, drain_current = _first_available_trace(waveform, [f"Id({device.get('name')})", f"I({device.get('name')})"])
    if drain_current is None:
        return {
            "name": "jfet_common_source_shape",
            "ok": False,
            "reason": f"missing Id({device.get('name')})",
        }
    gate_trace_name, gate_current = _first_available_trace(waveform, [f"Ig({device.get('name')})"])
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "jfet_common_source_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    sa = np.real(np.asarray(src)).astype(float)
    idrain = np.abs(np.real(np.asarray(drain_current)).astype(float))
    if gate_current is not None:
        igate = np.abs(np.real(np.asarray(gate_current)).astype(float))
        n = min(xa.size, ya.size, sa.size, idrain.size, igate.size)
    else:
        igate = None
        n = min(xa.size, ya.size, sa.size, idrain.size)
    if n < 32:
        return {"name": "jfet_common_source_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    sa = sa[:n]
    idrain = idrain[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(sa) & np.isfinite(idrain)
    if igate is not None:
        igate = igate[:n]
        finite = finite & np.isfinite(igate)
    xa = xa[finite]
    ya = ya[finite]
    sa = sa[finite]
    idrain = idrain[finite]
    if igate is not None:
        igate = igate[finite]
    if xa.size < 32:
        return {"name": "jfet_common_source_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    yw = ya[start:]
    sw = sa[start:]
    idw = idrain[start:]
    igw = igate[start:] if igate is not None else None
    gain = _linear_slope(xw, yw)
    output_corr = _correlation(xw, yw)
    current_corr = _correlation(xw, idw)
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    vgs_median = float(np.nanmedian(xw - sw))
    source_avg = float(np.nanmedian(sw))
    drain_output_avg = float(np.nanmedian(yw))
    drain_current_avg = float(np.nanmedian(idw))
    gate_current_avg = float(np.nanmedian(igw)) if igw is not None else None
    gate_to_drain_current_ratio = (
        gate_current_avg / max(drain_current_avg, 1e-24)
        if gate_current_avg is not None else None
    )
    inverted_ok = output_corr is not None and output_corr <= -0.55 and gain is not None and gain < -0.05
    current_ok = current_corr is not None and current_corr >= 0.45
    negative_vgs_ok = -4.0 <= vgs_median <= -0.10
    self_bias_ok = source_avg > 0.10 and drain_current_avg > 1e-6
    gate_current_ok = gate_to_drain_current_ratio is None or gate_to_drain_current_ratio <= 1e-3
    headroom_like_ok = drain_output_avg > 0.25
    ok = inverted_ok and current_ok and negative_vgs_ok and self_bias_ok and gate_current_ok and headroom_like_ok
    return {
        "name": "jfet_common_source_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "source_trace": f"V({source})",
        "output_trace": f"V({output_node})",
        "drain_current_magnitude_trace": drain_trace_name,
        "gate_current_magnitude_trace": gate_trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "estimated_gain": gain,
        "output_input_correlation": output_corr,
        "drain_current_input_correlation": current_corr,
        "median_vgs_v": vgs_median,
        "source_median_v": source_avg,
        "drain_output_median_v": drain_output_avg,
        "drain_current_median_a": drain_current_avg,
        "gate_current_median_a": gate_current_avg,
        "gate_to_drain_current_ratio": gate_to_drain_current_ratio,
        "inversion_ok": inverted_ok,
        "current_causality_ok": current_ok,
        "negative_vgs_self_bias_ok": negative_vgs_ok,
        "source_self_bias_current_ok": self_bias_ok,
        "gate_current_small_ok": gate_current_ok,
        "drain_output_headroom_like_ok": headroom_like_ok,
        "expected": "JFET common-source should invert at the drain while self-bias keeps Vgs negative, drain current follows gate drive, and gate current remains near zero if saved",
    }


def _bjt_common_emitter_diode_load_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    devices = [
        item for item in explanation.get("components", [])
        if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3
    ]
    output_node = str(explanation.get("primary_output_node", "") or "out")
    npn = next(
        (
            item for item in devices
            if "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and str(item.get("nodes", ["", "", ""])[0]) == output_node
        ),
        None,
    )
    pnp_load = next(
        (
            item for item in devices
            if "pnp" in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and str(item.get("nodes", ["", "", ""])[0]) == output_node
            and str(item.get("nodes", ["", "", ""])[1]) == output_node
        ),
        None,
    )
    if npn is None or pnp_load is None:
        return {"name": "bjt_common_emitter_diode_load_shape", "ok": False, "reason": "NPN input device or diode-connected PNP load not found"}
    n_nodes = npn.get("nodes", [])
    p_nodes = pnp_load.get("nodes", [])
    if not isinstance(n_nodes, list) or len(n_nodes) < 3 or not isinstance(p_nodes, list) or len(p_nodes) < 3:
        return {"name": "bjt_common_emitter_diode_load_shape", "ok": False, "reason": "BJT nodes unavailable"}
    base = str(n_nodes[1])
    load_emitter = str(p_nodes[2])
    input_node = str(explanation.get("input_node", "") or base)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    vcc = _trace_for_node(waveform, load_emitter)
    if x is None or y is None or vcc is None:
        return {
            "name": "bjt_common_emitter_diode_load_shape",
            "ok": False,
            "reason": f"missing V({input_node}), V({output_node}), or V({load_emitter})",
        }
    n_trace_name, n_current = _first_available_trace(waveform, [f"Ic({npn.get('name')})", f"I({npn.get('name')})"])
    p_trace_name, p_current = _first_available_trace(waveform, [f"Ic({pnp_load.get('name')})", f"I({pnp_load.get('name')})"])
    if n_current is None or p_current is None:
        return {
            "name": "bjt_common_emitter_diode_load_shape",
            "ok": False,
            "reason": f"missing Ic({npn.get('name')}) or Ic({pnp_load.get('name')})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "bjt_common_emitter_diode_load_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    va = np.real(np.asarray(vcc)).astype(float)
    ni = np.abs(np.real(np.asarray(n_current)).astype(float))
    pi = np.abs(np.real(np.asarray(p_current)).astype(float))
    n = min(xa.size, ya.size, va.size, ni.size, pi.size)
    if n < 32:
        return {"name": "bjt_common_emitter_diode_load_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    va = va[:n]
    ni = ni[:n]
    pi = pi[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(va) & np.isfinite(ni) & np.isfinite(pi)
    xa = xa[finite]
    ya = ya[finite]
    va = va[finite]
    ni = ni[finite]
    pi = pi[finite]
    if xa.size < 32:
        return {"name": "bjt_common_emitter_diode_load_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    yw = ya[start:]
    vw = va[start:]
    niw = ni[start:]
    piw = pi[start:]
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    gain = _linear_slope(xw, yw)
    output_corr = _correlation(xw, yw)
    n_current_corr = _correlation(xw, niw)
    n_current_median = float(np.nanmedian(niw))
    p_current_median = float(np.nanmedian(piw))
    current_ratio = p_current_median / max(n_current_median, 1e-24)
    current_match_error = float(np.nanmedian(np.abs(piw - niw))) / max(n_current_median, 1e-24)
    veb_median = float(np.nanmedian(vw - yw))
    output_median = float(np.nanmedian(yw))
    supply_median = float(np.nanmedian(vw))
    inverted_ok = output_corr is not None and output_corr <= -0.70 and gain is not None and gain < -0.20
    gain_ok = gain is not None and abs(gain) >= 0.40
    input_current_ok = n_current_corr is not None and n_current_corr >= 0.60
    stack_current_ok = 0.85 <= current_ratio <= 1.10 and current_match_error <= 0.08
    diode_load_biased_ok = 0.45 <= veb_median <= 0.95
    headroom_ok = 0.20 <= output_median <= supply_median - 0.30
    ok = inverted_ok and gain_ok and input_current_ok and stack_current_ok and diode_load_biased_ok and headroom_ok
    return {
        "name": "bjt_common_emitter_diode_load_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "supply_trace": f"V({load_emitter})",
        "npn_current_magnitude_trace": n_trace_name,
        "pnp_load_current_magnitude_trace": p_trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "estimated_gain": gain,
        "output_input_correlation": output_corr,
        "npn_current_input_correlation": n_current_corr,
        "npn_current_median_a": n_current_median,
        "pnp_load_current_median_a": p_current_median,
        "pnp_to_npn_current_ratio": current_ratio,
        "stack_current_match_error_ratio": current_match_error,
        "diode_load_veb_median_v": veb_median,
        "output_median_v": output_median,
        "supply_median_v": supply_median,
        "inversion_ok": inverted_ok,
        "gain_ok": gain_ok,
        "npn_current_causality_ok": input_current_ok,
        "stack_current_continuity_ok": stack_current_ok,
        "diode_load_biased_ok": diode_load_biased_ok,
        "output_headroom_ok": headroom_ok,
        "expected": "common-emitter with diode-connected PNP load should invert at the output while stacked NPN/PNP current magnitudes nearly match and the PNP load remains diode-biased",
    }


def _mos_complementary_source_follower_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    output_node = str(explanation.get("primary_output_node", "out") or "out")
    devices = [
        item for item in explanation.get("components", [])
        if item.get("kind") in {"mosfet", "jfet"} and len(item.get("nodes", [])) >= 3
    ]
    upper = next(
        (
            item for item in devices
            if "pmos" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and str(item.get("nodes", ["", "", ""])[2]) == output_node
        ),
        None,
    )
    lower = next(
        (
            item for item in devices
            if "pmos" in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and str(item.get("nodes", ["", "", ""])[2]) == output_node
        ),
        None,
    )
    if upper is None or lower is None:
        return {"name": "mos_complementary_source_follower_shape", "ok": False, "reason": "complementary MOS pair not found"}
    input_node = str(explanation.get("input_node", "") or "in")
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    if x is None or y is None:
        return {
            "name": "mos_complementary_source_follower_shape",
            "ok": False,
            "reason": f"missing V({input_node}) or V({output_node})",
        }
    upper_trace_name, upper_current = _first_available_trace(waveform, [f"Id({upper.get('name')})", f"I({upper.get('name')})"])
    lower_trace_name, lower_current = _first_available_trace(waveform, [f"Id({lower.get('name')})", f"I({lower.get('name')})"])
    if upper_current is None or lower_current is None:
        return {
            "name": "mos_complementary_source_follower_shape",
            "ok": False,
            "reason": f"missing Id({upper.get('name')}) or Id({lower.get('name')})",
        }
    upper_gate = str(upper.get("nodes", ["", "", ""])[1])
    lower_gate = str(lower.get("nodes", ["", "", ""])[1])
    upper_gate_trace = _trace_for_node(waveform, upper_gate)
    lower_gate_trace = _trace_for_node(waveform, lower_gate)
    if upper_gate_trace is None or lower_gate_trace is None:
        return {
            "name": "mos_complementary_source_follower_shape",
            "ok": False,
            "reason": f"missing V({upper_gate}) or V({lower_gate})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "mos_complementary_source_follower_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ug = np.real(np.asarray(upper_gate_trace)).astype(float)
    lg = np.real(np.asarray(lower_gate_trace)).astype(float)
    iu = np.abs(np.real(np.asarray(upper_current)).astype(float))
    il = np.abs(np.real(np.asarray(lower_current)).astype(float))
    n = min(xa.size, ya.size, ug.size, lg.size, iu.size, il.size)
    if n < 32:
        return {"name": "mos_complementary_source_follower_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    ug = ug[:n]
    lg = lg[:n]
    iu = iu[:n]
    il = il[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ug) & np.isfinite(lg) & np.isfinite(iu) & np.isfinite(il)
    xa = xa[finite]
    ya = ya[finite]
    ug = ug[finite]
    lg = lg[finite]
    iu = iu[finite]
    il = il[finite]
    if xa.size < 32:
        return {"name": "mos_complementary_source_follower_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    yw = ya[start:]
    upper_vgs = ug[start:] - yw
    lower_vsg = yw - lg[start:]
    iuw = iu[start:]
    ilw = il[start:]
    gain = _linear_slope(xw, yw)
    output_corr = _correlation(xw, yw)
    upper_corr = _correlation(xw, iuw)
    lower_corr = _correlation(xw, ilw)
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    track_error_avg = float(np.nanmean(np.abs(yw - xw)))
    centered = xw - float(np.nanmedian(xw))
    swing = max(float(np.nanmax(centered) - np.nanmin(centered)), 1e-24)
    high = centered > 0.20 * swing
    low = centered < -0.20 * swing
    upper_high = float(np.nanmedian(iuw[high])) if np.any(high) else 0.0
    upper_low = float(np.nanmedian(iuw[low])) if np.any(low) else 0.0
    lower_high = float(np.nanmedian(ilw[high])) if np.any(high) else 0.0
    lower_low = float(np.nanmedian(ilw[low])) if np.any(low) else 0.0
    upper_vgs_median = float(np.nanmedian(upper_vgs))
    lower_vsg_median = float(np.nanmedian(lower_vsg))
    upper_vgs_pp = float(np.nanmax(upper_vgs) - np.nanmin(upper_vgs))
    lower_vsg_pp = float(np.nanmax(lower_vsg) - np.nanmin(lower_vsg))
    upper_vgs_high = float(np.nanmedian(upper_vgs[high])) if np.any(high) else 0.0
    upper_vgs_low = float(np.nanmedian(upper_vgs[low])) if np.any(low) else 0.0
    lower_vsg_high = float(np.nanmedian(lower_vsg[high])) if np.any(high) else 0.0
    lower_vsg_low = float(np.nanmedian(lower_vsg[low])) if np.any(low) else 0.0
    upper_vgs_current_corr = _correlation(upper_vgs, iuw)
    lower_vsg_current_corr = _correlation(lower_vsg, ilw)
    upper_steering_ratio = upper_high / max(upper_low, 1e-24)
    lower_steering_ratio = lower_low / max(lower_high, 1e-24)
    in_phase_ok = output_corr is not None and output_corr >= 0.80
    gain_ok = gain is not None and 0.55 <= gain <= 1.15
    tracking_ok = track_error_avg <= max(0.18 * input_pp, 0.08)
    upper_ok = upper_corr is not None and upper_corr >= 0.35 and upper_steering_ratio >= 1.10
    lower_ok = lower_corr is not None and lower_corr <= -0.35 and lower_steering_ratio >= 1.10
    upper_control_ok = (
        0.80 <= upper_vgs_median <= 3.50
        and upper_vgs_pp > 1e-3
        and upper_vgs_high > upper_vgs_low
        and upper_vgs_current_corr is not None
        and upper_vgs_current_corr >= 0.60
    )
    lower_control_ok = (
        0.80 <= lower_vsg_median <= 3.50
        and lower_vsg_pp > 1e-3
        and lower_vsg_low > lower_vsg_high
        and lower_vsg_current_corr is not None
        and lower_vsg_current_corr >= 0.60
    )
    ok = in_phase_ok and gain_ok and tracking_ok and upper_ok and lower_ok and upper_control_ok and lower_control_ok
    return {
        "name": "mos_complementary_source_follower_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "upper_gate_trace": f"V({upper_gate})",
        "lower_gate_trace": f"V({lower_gate})",
        "upper_current_magnitude_trace": upper_trace_name,
        "lower_current_magnitude_trace": lower_trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "estimated_follower_gain": gain,
        "output_input_correlation": output_corr,
        "average_tracking_error_v": track_error_avg,
        "upper_abs_current_input_correlation": upper_corr,
        "lower_abs_current_input_correlation": lower_corr,
        "upper_vgs_median_v": upper_vgs_median,
        "lower_vsg_median_v": lower_vsg_median,
        "upper_vgs_peak_to_peak_v": upper_vgs_pp,
        "lower_vsg_peak_to_peak_v": lower_vsg_pp,
        "upper_vgs_high_half_median_v": upper_vgs_high,
        "upper_vgs_low_half_median_v": upper_vgs_low,
        "lower_vsg_high_half_median_v": lower_vsg_high,
        "lower_vsg_low_half_median_v": lower_vsg_low,
        "upper_vgs_current_correlation": upper_vgs_current_corr,
        "lower_vsg_current_correlation": lower_vsg_current_corr,
        "upper_current_high_half_median_a": upper_high,
        "upper_current_low_half_median_a": upper_low,
        "lower_current_high_half_median_a": lower_high,
        "lower_current_low_half_median_a": lower_low,
        "upper_steering_ratio": upper_steering_ratio,
        "lower_steering_ratio": lower_steering_ratio,
        "in_phase_ok": in_phase_ok,
        "gain_near_unity_ok": gain_ok,
        "tracking_error_ok": tracking_ok,
        "upper_sources_high_half_ok": upper_ok,
        "lower_sinks_low_half_ok": lower_ok,
        "upper_vgs_control_ok": upper_control_ok,
        "lower_vsg_control_ok": lower_control_ok,
        "expected": "complementary MOS source follower should track the drive while upper NMOS Vgs/current rises on high-output half-cycles and lower PMOS Vsg/current rises on low-output half-cycles",
    }


def _pnp_common_emitter_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "bjt"
            and "pnp" in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "pnp_common_emitter_shape", "ok": False, "reason": "PNP device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "pnp_common_emitter_shape", "ok": False, "reason": "PNP nodes unavailable"}
    collector = str(nodes[0])
    base = str(nodes[1])
    emitter = str(nodes[2])
    input_node = str(explanation.get("input_node", "") or base)
    output_node = str(explanation.get("primary_output_node", "") or collector)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    emitter_trace = _trace_for_node(waveform, emitter)
    if x is None or y is None:
        return {
            "name": "pnp_common_emitter_shape",
            "ok": False,
            "reason": f"missing V({input_node}) or V({output_node})",
        }
    trace_name, current = _first_available_trace(waveform, [f"Ic({device.get('name')})", f"I({device.get('name')})"])
    if current is None:
        return {
            "name": "pnp_common_emitter_shape",
            "ok": False,
            "reason": f"missing Ic({device.get('name')})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "pnp_common_emitter_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ia = np.abs(np.real(np.asarray(current)).astype(float))
    n = min(xa.size, ya.size, ia.size)
    if n < 16:
        return {"name": "pnp_common_emitter_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    ia = ia[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ia)
    xa = xa[finite]
    ya = ya[finite]
    ia = ia[finite]
    if xa.size < 16:
        return {"name": "pnp_common_emitter_shape", "ok": False, "reason": "too few finite waveform samples"}
    input_pp = float(np.nanmax(xa) - np.nanmin(xa))
    output_pp = float(np.nanmax(ya) - np.nanmin(ya))
    gain = output_pp / max(input_pp, 1e-24)
    output_corr = _correlation(xa, ya)
    current_corr = _correlation(xa, ia)
    emitter_detail: dict[str, Any] = {}
    emitter_headroom_ok = True
    veb_ok = True
    if emitter_trace is not None:
        ea = np.real(np.asarray(emitter_trace)).astype(float)
        ne = min(ea.size, n)
        ea_raw = ea[:ne]
        xa_e = np.real(np.asarray(x)).astype(float)[:ne]
        ya_e = np.real(np.asarray(y)).astype(float)[:ne]
        ia_e = np.abs(np.real(np.asarray(current)).astype(float))[:ne]
        finite_e = np.isfinite(ea_raw) & np.isfinite(ya_e)
        ea_headroom = ea_raw[finite_e]
        ya_headroom = ya_e[finite_e]
        if ea_headroom.size >= 16:
            start = max(0, int(0.1 * ea_headroom.size))
            emitter_level = float(np.nanmedian(ea_headroom[start:]))
            output_max = float(np.nanmax(ya_headroom[start:]))
            emitter_to_output_min = emitter_level - output_max
            emitter_headroom_ok = emitter_to_output_min >= 0.5
            emitter_detail = {
                "emitter_trace": f"V({emitter})",
                "emitter_level_v": emitter_level,
                "output_max_v": output_max,
                "emitter_to_output_min_margin_v": emitter_to_output_min,
                "emitter_headroom_ok": emitter_headroom_ok,
            }
        finite_v = np.isfinite(ea_raw) & np.isfinite(xa_e) & np.isfinite(ia_e)
        ea_v = ea_raw[finite_v]
        xa_v = xa_e[finite_v]
        ia_v = ia_e[finite_v]
        if ea_v.size >= 16:
            veb = ea_v - xa_v
            veb_median = float(np.nanmedian(veb))
            veb_pp = float(np.nanmax(veb) - np.nanmin(veb))
            veb_input_corr = _correlation(xa_v, veb)
            veb_current_corr = _correlation(veb, ia_v)
            veb_ok = (
                0.45 <= veb_median <= 0.95
                and veb_input_corr is not None
                and veb_input_corr <= -0.60
                and veb_current_corr is not None
                and veb_current_corr >= 0.50
            )
            emitter_detail.update({
                "veb_median_v": veb_median,
                "veb_peak_to_peak_v": veb_pp,
                "veb_input_correlation": veb_input_corr,
                "veb_current_correlation": veb_current_corr,
                "veb_bias_and_causality_ok": veb_ok,
            })
    inversion_ok = output_corr is not None and output_corr <= -0.60
    gain_ok = gain >= 5.0
    current_ok = current_corr is not None and current_corr <= -0.50
    ok = inversion_ok and gain_ok and current_ok and emitter_headroom_ok and veb_ok
    return {
        "name": "pnp_common_emitter_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "collector_current_magnitude_trace": trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "output_to_input_gain_v_per_v": gain,
        "output_input_correlation": output_corr,
        "abs_collector_current_input_correlation": current_corr,
        "inversion_ok": inversion_ok,
        "gain_ok": gain_ok,
        "abs_current_anticorrelation_ok": current_ok,
        "expected": "high-side PNP common-emitter output should invert relative to the base while Veb and abs(Ic) decrease as base voltage rises toward the emitter rail",
        **emitter_detail,
    }


def _pnp_emitter_follower_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    device = next(
        (
            item for item in explanation.get("components", [])
            if item.get("kind") == "bjt"
            and "pnp" in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and len(item.get("nodes", [])) >= 3
        ),
        None,
    )
    if device is None:
        return {"name": "pnp_emitter_follower_shape", "ok": False, "reason": "PNP device not found"}
    nodes = device.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 3:
        return {"name": "pnp_emitter_follower_shape", "ok": False, "reason": "PNP nodes unavailable"}
    base = str(nodes[1])
    emitter = str(nodes[2])
    input_node = str(explanation.get("input_node", "") or base)
    output_node = str(explanation.get("primary_output_node", "") or emitter)
    x = _trace_for_node(waveform, input_node)
    y = _trace_for_node(waveform, output_node)
    if x is None or y is None:
        return {
            "name": "pnp_emitter_follower_shape",
            "ok": False,
            "reason": f"missing V({input_node}) or V({output_node})",
        }
    trace_name, current = _first_available_trace(waveform, [f"Ic({device.get('name')})", f"I({device.get('name')})"])
    if current is None:
        return {
            "name": "pnp_emitter_follower_shape",
            "ok": False,
            "reason": f"missing Ic({device.get('name')})",
        }
    supply_node = ""
    for component in explanation.get("components", []):
        if component.get("kind") != "voltage_source":
            continue
        source_nodes = component.get("nodes", [])
        if not isinstance(source_nodes, list) or len(source_nodes) < 2:
            continue
        if _is_ground(str(source_nodes[1])):
            supply_node = str(source_nodes[0])
            break
        if _is_ground(str(source_nodes[0])):
            supply_node = str(source_nodes[1])
            break
    supply_trace = _trace_for_node(waveform, supply_node) if supply_node else None
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "pnp_emitter_follower_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ia = np.abs(np.real(np.asarray(current)).astype(float))
    n = min(xa.size, ya.size, ia.size)
    if n < 16:
        return {"name": "pnp_emitter_follower_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ya = ya[:n]
    ia = ia[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ia)
    xa = xa[finite]
    ya = ya[finite]
    ia = ia[finite]
    if xa.size < 16:
        return {"name": "pnp_emitter_follower_shape", "ok": False, "reason": "too few finite waveform samples"}
    start = max(0, int(0.1 * xa.size))
    xw = xa[start:]
    yw = ya[start:]
    iw = ia[start:]
    input_pp = float(np.nanmax(xw) - np.nanmin(xw))
    output_pp = float(np.nanmax(yw) - np.nanmin(yw))
    gain = _linear_slope(xw, yw)
    output_corr = _correlation(xw, yw)
    current_corr = _correlation(xw, iw)
    veb = yw - xw
    veb_avg = float(np.nanmedian(veb))
    veb_pp = float(np.nanmax(veb) - np.nanmin(veb))
    veb_input_corr = _correlation(xw, veb)
    veb_current_corr = _correlation(veb, iw)
    in_phase_ok = output_corr is not None and output_corr >= 0.60
    gain_ok = gain is not None and 0.2 <= gain <= 1.20
    veb_ok = (
        0.35 <= veb_avg <= 1.10
        and veb_input_corr is not None
        and veb_input_corr <= -0.40
        and veb_current_corr is not None
        and veb_current_corr >= 0.50
    )
    current_ok = current_corr is not None and current_corr <= -0.50
    supply_detail: dict[str, Any] = {}
    supply_headroom_ok = True
    if supply_trace is not None:
        sa = np.real(np.asarray(supply_trace)).astype(float)
        ns = min(sa.size, xa.size)
        sa = sa[:ns]
        ya_s = ya[:ns]
        finite_s = np.isfinite(sa) & np.isfinite(ya_s)
        sa = sa[finite_s]
        ya_s = ya_s[finite_s]
        if sa.size >= 16:
            start_s = max(0, int(0.1 * sa.size))
            supply_level = float(np.nanmedian(sa[start_s:]))
            output_max = float(np.nanmax(ya_s[start_s:]))
            supply_to_output_min = supply_level - output_max
            supply_headroom_ok = supply_to_output_min >= 0.20
            supply_detail = {
                "supply_trace": f"V({supply_node})",
                "supply_level_v": supply_level,
                "output_max_v": output_max,
                "supply_to_output_min_margin_v": supply_to_output_min,
                "supply_headroom_ok": supply_headroom_ok,
            }
    ok = in_phase_ok and gain_ok and veb_ok and current_ok and supply_headroom_ok
    return {
        "name": "pnp_emitter_follower_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "output_trace": f"V({output_node})",
        "collector_current_magnitude_trace": trace_name,
        "input_peak_to_peak_v": input_pp,
        "output_peak_to_peak_v": output_pp,
        "estimated_follower_gain": gain,
        "output_input_correlation": output_corr,
        "output_minus_input_median_v": veb_avg,
        "veb_peak_to_peak_v": veb_pp,
        "veb_input_correlation": veb_input_corr,
        "veb_current_correlation": veb_current_corr,
        "abs_collector_current_input_correlation": current_corr,
        "in_phase_ok": in_phase_ok,
        "gain_below_unity_ok": gain_ok,
        "veb_offset_and_causality_ok": veb_ok,
        "abs_current_anticorrelation_ok": current_ok,
        "expected": "PNP emitter follower output should track the base upward by roughly Veb while residual Veb and abs(Ic) decrease as the base/output rise toward the pull-up rail",
        **supply_detail,
    }


def _cascode_common_source_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    devices = [
        item for item in explanation.get("components", [])
        if item.get("kind") in {"mosfet", "jfet"} and len(item.get("nodes", [])) >= 3
    ]
    lower: dict[str, Any] | None = None
    upper: dict[str, Any] | None = None
    for candidate_lower in devices:
        lower_nodes = candidate_lower.get("nodes", [])
        if not isinstance(lower_nodes, list) or len(lower_nodes) < 3:
            continue
        lower_drain = str(lower_nodes[0])
        for candidate_upper in devices:
            if candidate_upper is candidate_lower:
                continue
            upper_nodes = candidate_upper.get("nodes", [])
            if not isinstance(upper_nodes, list) or len(upper_nodes) < 3:
                continue
            if str(upper_nodes[2]) == lower_drain:
                lower = candidate_lower
                upper = candidate_upper
                break
        if lower is not None and upper is not None:
            break
    if lower is None or upper is None:
        return {"name": "cascode_common_source_shape", "ok": False, "reason": "stacked lower/cascode MOS devices not found"}
    lower_nodes = lower.get("nodes", [])
    upper_nodes = upper.get("nodes", [])
    input_node = str(lower_nodes[1])
    mid_node = str(lower_nodes[0])
    output_node = str(upper_nodes[0])
    x = _trace_for_node(waveform, input_node)
    mid = _trace_for_node(waveform, mid_node)
    out = _trace_for_node(waveform, output_node)
    if x is None or mid is None or out is None:
        return {
            "name": "cascode_common_source_shape",
            "ok": False,
            "reason": f"missing V({input_node}), V({mid_node}), or V({output_node})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "cascode_common_source_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ma = np.real(np.asarray(mid)).astype(float)
    ya = np.real(np.asarray(out)).astype(float)
    n = min(xa.size, ma.size, ya.size)
    if n < 16:
        return {"name": "cascode_common_source_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ma = ma[:n]
    ya = ya[:n]
    finite = np.isfinite(xa) & np.isfinite(ma) & np.isfinite(ya)
    xa = xa[finite]
    ma = ma[finite]
    ya = ya[finite]
    if xa.size < 16:
        return {"name": "cascode_common_source_shape", "ok": False, "reason": "too few finite waveform samples"}
    input_pp = float(np.nanmax(xa) - np.nanmin(xa))
    mid_pp = float(np.nanmax(ma) - np.nanmin(ma))
    output_pp = float(np.nanmax(ya) - np.nanmin(ya))
    gain = output_pp / max(input_pp, 1e-24)
    mid_to_output = mid_pp / max(output_pp, 1e-24)
    output_corr = _correlation(xa, ya)
    current_detail: dict[str, Any] = {}
    current_ok = True
    lower_name = str(lower.get("name", ""))
    upper_name = str(upper.get("name", ""))
    lower_trace, lower_current = _first_available_trace(waveform, [f"Id({lower_name})", f"I({lower_name})"])
    upper_trace, upper_current = _first_available_trace(waveform, [f"Id({upper_name})", f"I({upper_name})"])
    if lower_current is not None and upper_current is not None:
        li = np.abs(np.real(np.asarray(lower_current)).astype(float))
        ui = np.abs(np.real(np.asarray(upper_current)).astype(float))
        ni = min(li.size, ui.size)
        li = li[:ni]
        ui = ui[:ni]
        finite_i = np.isfinite(li) & np.isfinite(ui)
        li = li[finite_i]
        ui = ui[finite_i]
        if li.size >= 8:
            start = max(0, int(0.2 * li.size))
            lower_level = float(np.nanmedian(li[start:]))
            upper_level = float(np.nanmedian(ui[start:]))
            current_ratio = upper_level / max(lower_level, 1e-24)
            current_ok = 0.90 <= current_ratio <= 1.10
            current_detail = {
                "lower_current_trace": lower_trace,
                "cascode_current_trace": upper_trace,
                "lower_current_median_abs": lower_level,
                "cascode_current_median_abs": upper_level,
                "cascode_to_lower_current_ratio": current_ratio,
                "stack_current_match_ok": current_ok,
            }
    inversion_ok = output_corr is not None and output_corr <= -0.60
    gain_ok = gain >= 5.0
    shield_ok = mid_to_output <= 0.25
    ok = inversion_ok and gain_ok and shield_ok and current_ok
    return {
        "name": "cascode_common_source_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "mid_trace": f"V({mid_node})",
        "output_trace": f"V({output_node})",
        "input_peak_to_peak_v": input_pp,
        "mid_peak_to_peak_v": mid_pp,
        "output_peak_to_peak_v": output_pp,
        "output_to_input_gain_v_per_v": gain,
        "mid_to_output_swing_ratio": mid_to_output,
        "output_input_correlation": output_corr,
        "inversion_ok": inversion_ok,
        "gain_ok": gain_ok,
        "cascode_shield_ok": shield_ok,
        "expected": "cascode common-source output should invert and amplify while the intermediate lower-drain node swings much less than the output and stack currents match",
        **current_detail,
    }


def _bjt_cascode_common_emitter_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    devices = [
        item for item in explanation.get("components", [])
        if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3
    ]
    lower: dict[str, Any] | None = None
    upper: dict[str, Any] | None = None
    for candidate_lower in devices:
        lower_nodes = candidate_lower.get("nodes", [])
        if not isinstance(lower_nodes, list) or len(lower_nodes) < 3:
            continue
        lower_collector = str(lower_nodes[0])
        for candidate_upper in devices:
            if candidate_upper is candidate_lower:
                continue
            upper_nodes = candidate_upper.get("nodes", [])
            if not isinstance(upper_nodes, list) or len(upper_nodes) < 3:
                continue
            if str(upper_nodes[2]) == lower_collector:
                lower = candidate_lower
                upper = candidate_upper
                break
        if lower is not None and upper is not None:
            break
    if lower is None or upper is None:
        return {"name": "bjt_cascode_common_emitter_shape", "ok": False, "reason": "stacked lower/cascode BJT devices not found"}
    lower_nodes = lower.get("nodes", [])
    upper_nodes = upper.get("nodes", [])
    input_node = str(lower_nodes[1])
    mid_node = str(lower_nodes[0])
    output_node = str(upper_nodes[0])
    x = _trace_for_node(waveform, input_node)
    mid = _trace_for_node(waveform, mid_node)
    out = _trace_for_node(waveform, output_node)
    if x is None or mid is None or out is None:
        return {
            "name": "bjt_cascode_common_emitter_shape",
            "ok": False,
            "reason": f"missing V({input_node}), V({mid_node}), or V({output_node})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "bjt_cascode_common_emitter_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ma = np.real(np.asarray(mid)).astype(float)
    ya = np.real(np.asarray(out)).astype(float)
    n = min(xa.size, ma.size, ya.size)
    if n < 16:
        return {"name": "bjt_cascode_common_emitter_shape", "ok": False, "reason": "too few waveform samples"}
    xa = xa[:n]
    ma = ma[:n]
    ya = ya[:n]
    finite = np.isfinite(xa) & np.isfinite(ma) & np.isfinite(ya)
    xa = xa[finite]
    ma = ma[finite]
    ya = ya[finite]
    if xa.size < 16:
        return {"name": "bjt_cascode_common_emitter_shape", "ok": False, "reason": "too few finite waveform samples"}
    input_pp = float(np.nanmax(xa) - np.nanmin(xa))
    mid_pp = float(np.nanmax(ma) - np.nanmin(ma))
    output_pp = float(np.nanmax(ya) - np.nanmin(ya))
    gain = output_pp / max(input_pp, 1e-24)
    mid_to_output = mid_pp / max(output_pp, 1e-24)
    output_corr = _correlation(xa, ya)
    current_detail: dict[str, Any] = {}
    current_ok = True
    lower_name = str(lower.get("name", ""))
    upper_name = str(upper.get("name", ""))
    lower_trace, lower_current = _first_available_trace(waveform, [f"Ic({lower_name})", f"I({lower_name})"])
    upper_trace, upper_current = _first_available_trace(waveform, [f"Ic({upper_name})", f"I({upper_name})"])
    if lower_current is not None and upper_current is not None:
        li = np.abs(np.real(np.asarray(lower_current)).astype(float))
        ui = np.abs(np.real(np.asarray(upper_current)).astype(float))
        ni = min(li.size, ui.size)
        li = li[:ni]
        ui = ui[:ni]
        finite_i = np.isfinite(li) & np.isfinite(ui)
        li = li[finite_i]
        ui = ui[finite_i]
        if li.size >= 8:
            start = max(0, int(0.2 * li.size))
            lower_level = float(np.nanmedian(li[start:]))
            upper_level = float(np.nanmedian(ui[start:]))
            current_ratio = upper_level / max(lower_level, 1e-24)
            current_ok = 0.90 <= current_ratio <= 1.10
            current_detail = {
                "lower_current_trace": lower_trace,
                "cascode_current_trace": upper_trace,
                "lower_current_median_abs": lower_level,
                "cascode_current_median_abs": upper_level,
                "cascode_to_lower_current_ratio": current_ratio,
                "stack_current_match_ok": current_ok,
            }
    inversion_ok = output_corr is not None and output_corr <= -0.60
    gain_ok = gain >= 5.0
    shield_ok = mid_to_output <= 0.25
    ok = inversion_ok and gain_ok and shield_ok and current_ok
    return {
        "name": "bjt_cascode_common_emitter_shape",
        "ok": ok,
        "input_trace": f"V({input_node})",
        "mid_trace": f"V({mid_node})",
        "output_trace": f"V({output_node})",
        "input_peak_to_peak_v": input_pp,
        "mid_peak_to_peak_v": mid_pp,
        "output_peak_to_peak_v": output_pp,
        "output_to_input_gain_v_per_v": gain,
        "mid_to_output_swing_ratio": mid_to_output,
        "output_input_correlation": output_corr,
        "inversion_ok": inversion_ok,
        "gain_ok": gain_ok,
        "cascode_shield_ok": shield_ok,
        "expected": "BJT cascode common-emitter output should invert and amplify while the intermediate lower-collector node swings much less than the output and stack collector currents nearly match",
        **current_detail,
    }


def _current_mirror_match_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    devices = [
        item for item in explanation.get("components", [])
        if item.get("kind") in {"bjt", "mosfet"}
    ]
    if len(devices) < 2:
        return {"name": "current_mirror_match", "ok": False, "reason": "expected at least two mirror devices"}
    prefix = "Ic" if devices[0].get("kind") == "bjt" else "Id"
    ref_name = str(devices[0].get("name", ""))
    out_name = str(devices[1].get("name", ""))
    ref_trace, ref_current = _first_available_trace(
        waveform,
        [f"{prefix}({ref_name})", f"I({ref_name})"],
    )
    out_trace, out_current = _first_available_trace(
        waveform,
        [f"{prefix}({out_name})", f"I({out_name})"],
    )
    if ref_current is None or out_current is None:
        missing = []
        if ref_current is None:
            missing.append(f"{prefix}({ref_name})")
        if out_current is None:
            missing.append(f"{prefix}({out_name})")
        return {
            "name": "current_mirror_match",
            "ok": False,
            "reason": "missing mirror current trace(s): " + ", ".join(missing),
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "current_mirror_match", "ok": False, "reason": f"numpy unavailable: {exc}"}
    ref = np.abs(np.real(np.asarray(ref_current)).astype(float))
    out = np.abs(np.real(np.asarray(out_current)).astype(float))
    n = min(ref.size, out.size)
    if n < 4:
        return {"name": "current_mirror_match", "ok": False, "reason": "too few current samples"}
    start = max(0, int(0.6 * n))
    ref_tail = ref[start:n]
    out_tail = out[start:n]
    finite = np.isfinite(ref_tail) & np.isfinite(out_tail)
    ref_tail = ref_tail[finite]
    out_tail = out_tail[finite]
    if ref_tail.size < 4:
        return {"name": "current_mirror_match", "ok": False, "reason": "too few finite current samples"}
    ref_level = float(np.nanmedian(ref_tail))
    out_level = float(np.nanmedian(out_tail))
    ratio = out_level / max(ref_level, 1e-24)
    error = abs(ratio - 1.0)
    tolerance = 0.25
    compliance: dict[str, Any] = {}
    compliance_ok = True
    device_kind = str(devices[0].get("kind", ""))
    if device_kind == "bjt":
        control_node = str(explanation.get("input_node", "") or "")
        output_node = str(explanation.get("primary_output_node", "") or "")
        control_trace = _trace_for_node(waveform, control_node) if control_node else None
        output_voltage_trace = _trace_for_node(waveform, output_node) if output_node else None
        if control_trace is not None and output_voltage_trace is not None:
            control = np.real(np.asarray(control_trace)).astype(float)
            output_voltage = np.real(np.asarray(output_voltage_trace)).astype(float)
            nv = min(control.size, output_voltage.size)
            if nv >= 4:
                v_start = max(0, int(0.6 * nv))
                control_tail = control[v_start:nv]
                output_voltage_tail = output_voltage[v_start:nv]
                finite_v = np.isfinite(control_tail) & np.isfinite(output_voltage_tail)
                control_tail = control_tail[finite_v]
                output_voltage_tail = output_voltage_tail[finite_v]
                if control_tail.size >= 4:
                    control_level = float(np.nanmedian(control_tail))
                    output_voltage_median = float(np.nanmedian(output_voltage_tail))
                    output_voltage_min = float(np.nanmin(output_voltage_tail))
                    output_voltage_max = float(np.nanmax(output_voltage_tail))
                    emitter_node = ""
                    nodes = devices[0].get("nodes", [])
                    if isinstance(nodes, list) and len(nodes) >= 3:
                        emitter_node = str(nodes[2])
                    if _is_ground(emitter_node):
                        compliance_margin = output_voltage_min - control_level
                        relation = "output collector should stay above shared base/reference node"
                    else:
                        compliance_margin = control_level - output_voltage_max
                        relation = "output collector should stay below shared base/reference node"
                    compliance_ok = compliance_margin > 0.05
                    compliance = {
                        "control_trace": f"V({control_node})",
                        "output_voltage_trace": f"V({output_node})",
                        "shared_emitter_node": emitter_node,
                        "control_voltage_tail_median": control_level,
                        "output_voltage_tail_median": output_voltage_median,
                        "output_voltage_tail_min": output_voltage_min,
                        "output_voltage_tail_max": output_voltage_max,
                        "compliance_margin_v": compliance_margin,
                        "expected_relation": relation,
                        "ok": compliance_ok,
                    }
    elif device_kind == "mosfet":
        control_node = str(explanation.get("input_node", "") or "")
        output_node = str(explanation.get("primary_output_node", "") or "")
        control_trace = _trace_for_node(waveform, control_node) if control_node else None
        output_voltage_trace = _trace_for_node(waveform, output_node) if output_node else None
        source_node = ""
        nodes = devices[0].get("nodes", [])
        if isinstance(nodes, list) and len(nodes) >= 3:
            source_node = str(nodes[2])
        source_trace = None if _is_ground(source_node) else _trace_for_node(waveform, source_node)
        if control_trace is not None and output_voltage_trace is not None and (_is_ground(source_node) or source_trace is not None):
            control = np.real(np.asarray(control_trace)).astype(float)
            output_voltage = np.real(np.asarray(output_voltage_trace)).astype(float)
            if _is_ground(source_node):
                source_voltage = np.zeros_like(output_voltage)
            else:
                source_voltage = np.real(np.asarray(source_trace)).astype(float)
            nv = min(control.size, output_voltage.size, source_voltage.size)
            if nv >= 4:
                v_start = max(0, int(0.6 * nv))
                control_tail = control[v_start:nv]
                output_voltage_tail = output_voltage[v_start:nv]
                source_tail = source_voltage[v_start:nv]
                finite_v = np.isfinite(control_tail) & np.isfinite(output_voltage_tail) & np.isfinite(source_tail)
                control_tail = control_tail[finite_v]
                output_voltage_tail = output_voltage_tail[finite_v]
                source_tail = source_tail[finite_v]
                if control_tail.size >= 4:
                    vgs_abs = np.abs(control_tail - source_tail)
                    vds_abs = np.abs(output_voltage_tail - source_tail)
                    vgs_abs_median = float(np.nanmedian(vgs_abs))
                    vds_abs_median = float(np.nanmedian(vds_abs))
                    vds_abs_min = float(np.nanmin(vds_abs))
                    compliance_floor = max(0.10, 0.35 * vgs_abs_median)
                    compliance_margin = vds_abs_min - compliance_floor
                    compliance_ok = compliance_margin > 0.0
                    compliance = {
                        "control_trace": f"V({control_node})",
                        "output_voltage_trace": f"V({output_node})",
                        "shared_source_node": source_node,
                        "source_trace": "0" if _is_ground(source_node) else f"V({source_node})",
                        "vgs_abs_tail_median": vgs_abs_median,
                        "vds_abs_tail_median": vds_abs_median,
                        "vds_abs_tail_min": vds_abs_min,
                        "compliance_floor_v": compliance_floor,
                        "compliance_margin_v": compliance_margin,
                        "expected_relation": "output drain-source voltage should not collapse relative to gate-source bias",
                        "ok": compliance_ok,
                    }
    ok = error <= tolerance and compliance_ok
    return {
        "name": "current_mirror_match",
        "ok": ok,
        "reference_current_trace": ref_trace,
        "output_current_trace": out_trace,
        "reference_current_abs_median": ref_level,
        "output_current_abs_median": out_level,
        "output_to_reference_ratio": ratio,
        "tolerance": tolerance,
        "compliance": compliance,
        "current_match_ok": error <= tolerance,
        "compliance_ok": compliance_ok,
        "expected": "matched current mirror should copy reference current within topology-level tolerance only while the output device has compliance voltage",
    }


def _schmitt_hysteresis_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "schmitt_hysteresis", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "schmitt_hysteresis", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    n = min(xa.size, ya.size)
    if n < 16:
        return {"name": "schmitt_hysteresis", "ok": False, "reason": "too few waveform points"}
    xa = xa[:n]
    ya = ya[:n]
    finite = np.isfinite(xa) & np.isfinite(ya)
    xa = xa[finite]
    ya = ya[finite]
    if xa.size < 16:
        return {"name": "schmitt_hysteresis", "ok": False, "reason": "too few finite waveform points"}
    y_min = float(np.nanmin(ya))
    y_max = float(np.nanmax(ya))
    output_pp = y_max - y_min
    if output_pp <= 1e-9:
        return {"name": "schmitt_hysteresis", "ok": False, "reason": "output does not switch"}
    state = ya > (0.5 * (y_max + y_min))
    transition_indices = np.flatnonzero(state[1:] != state[:-1]) + 1
    rising_input_switches: list[float] = []
    falling_input_switches: list[float] = []
    output_falls_on_rising = 0
    output_rises_on_falling = 0
    for index in transition_indices:
        lo = max(0, index - 2)
        hi = min(xa.size - 1, index + 2)
        input_slope = float(xa[hi] - xa[lo])
        output_step = float(ya[index] - ya[index - 1])
        vin_at_switch = float(xa[index])
        if input_slope > 0:
            rising_input_switches.append(vin_at_switch)
            if output_step < 0:
                output_falls_on_rising += 1
        elif input_slope < 0:
            falling_input_switches.append(vin_at_switch)
            if output_step > 0:
                output_rises_on_falling += 1
    if not rising_input_switches or not falling_input_switches:
        return {
            "name": "schmitt_hysteresis",
            "ok": False,
            "reason": "need both rising-input and falling-input transitions",
            "transition_count": int(transition_indices.size),
            "output_peak_to_peak": output_pp,
        }
    upper = float(np.nanmedian(rising_input_switches))
    lower = float(np.nanmedian(falling_input_switches))
    width = abs(upper - lower)
    input_span = float(np.nanmax(xa) - np.nanmin(xa))
    min_width = max(0.05, 0.03 * input_span)
    direction_ok = output_falls_on_rising > 0 and output_rises_on_falling > 0
    threshold_order_ok = upper > lower
    memory_band_low = min(upper, lower) + 0.20 * width
    memory_band_high = max(upper, lower) - 0.20 * width
    memory_band_count = 0
    memory_high_count = 0
    memory_low_count = 0
    memory_high_fraction = None
    memory_low_fraction = None
    memory_ok = False
    if memory_band_high > memory_band_low:
        memory_mask = (xa >= memory_band_low) & (xa <= memory_band_high)
        memory_band_count = int(np.count_nonzero(memory_mask))
        if memory_band_count >= 8:
            memory_states = state[memory_mask]
            memory_high_count = int(np.count_nonzero(memory_states))
            memory_low_count = int(memory_band_count - memory_high_count)
            memory_high_fraction = float(memory_high_count / memory_band_count)
            memory_low_fraction = float(memory_low_count / memory_band_count)
            memory_ok = memory_high_fraction >= 0.10 and memory_low_fraction >= 0.10
    ok = output_pp > 1.0 and width >= min_width and direction_ok and threshold_order_ok and memory_ok
    return {
        "name": "schmitt_hysteresis",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "output_peak_to_peak": output_pp,
        "rising_input_threshold": upper,
        "falling_input_threshold": lower,
        "hysteresis_width": width,
        "minimum_width": min_width,
        "rising_threshold_above_falling_threshold": threshold_order_ok,
        "memory_band_low": memory_band_low,
        "memory_band_high": memory_band_high,
        "memory_band_sample_count": memory_band_count,
        "memory_band_output_high_count": memory_high_count,
        "memory_band_output_low_count": memory_low_count,
        "memory_band_output_high_fraction": memory_high_fraction,
        "memory_band_output_low_fraction": memory_low_fraction,
        "memory_band_has_both_output_states": memory_ok,
        "transition_count": int(transition_indices.size),
        "output_falls_on_rising_input_count": output_falls_on_rising,
        "output_rises_on_falling_input_count": output_rises_on_falling,
        "expected": "inverting Schmitt trigger should switch output at different rising/falling input thresholds",
    }


def _comparator_switching_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    reference_node = ""
    roles = explanation.get("component_roles", {})
    if isinstance(roles, dict):
        for node, role in roles.items():
            if "threshold/reference input" in str(role).lower() and not _is_ground(str(node)):
                reference_node = str(node)
                break
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "comparator_switching", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    ref = _trace_for_node(waveform, reference_node) if reference_node else None
    if reference_node and ref is None:
        return {
            "name": "comparator_switching",
            "ok": False,
            "reason": f"missing reference trace V({reference_node})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "comparator_switching", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ra = np.real(np.asarray(ref)).astype(float) if ref is not None else None
    n = min(xa.size, ya.size, ra.size if ra is not None else xa.size)
    if n < 16:
        return {"name": "comparator_switching", "ok": False, "reason": "too few waveform points"}
    xa = xa[:n]
    ya = ya[:n]
    if ra is not None:
        ra = ra[:n]
        finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ra)
    else:
        finite = np.isfinite(xa) & np.isfinite(ya)
    xa = xa[finite]
    ya = ya[finite]
    if ra is not None:
        ra = ra[finite]
    if xa.size < 16:
        return {"name": "comparator_switching", "ok": False, "reason": "too few finite waveform points"}
    decision = xa - ra if ra is not None else xa
    input_min = float(np.nanmin(xa))
    input_max = float(np.nanmax(xa))
    input_span = input_max - input_min
    decision_min = float(np.nanmin(decision))
    decision_max = float(np.nanmax(decision))
    decision_span = decision_max - decision_min
    reference_level = float(np.nanmedian(ra)) if ra is not None else 0.0
    output_lo = float(np.nanpercentile(ya, 5))
    output_hi = float(np.nanpercentile(ya, 95))
    output_pp = output_hi - output_lo
    if decision_span <= 1e-12:
        return {"name": "comparator_switching", "ok": False, "reason": "decision input does not cross threshold"}
    if output_pp <= 1e-9:
        return {"name": "comparator_switching", "ok": False, "reason": "output does not switch"}
    threshold = 0.0
    margin = max(0.03 * decision_span, 1e-6)
    above = decision > threshold + margin
    below = decision < threshold - margin
    if int(np.count_nonzero(above)) < 4 or int(np.count_nonzero(below)) < 4:
        return {
            "name": "comparator_switching",
            "ok": False,
            "reason": "not enough above/below-threshold samples",
            "input_span": input_span,
            "decision_span": decision_span,
            "reference_trace": f"V({reference_node})" if reference_node else "0",
        }
    midpoint = 0.5 * (output_hi + output_lo)
    equations_text = " ".join(str(item) for item in explanation.get("dominant_equations", [])).lower()
    inverting = "low when input exceeds reference" in equations_text
    above_fraction = float(np.mean(ya[above] < midpoint)) if inverting else float(np.mean(ya[above] > midpoint))
    below_fraction = float(np.mean(ya[below] > midpoint)) if inverting else float(np.mean(ya[below] < midpoint))
    state = ya > midpoint
    transition_indices = np.flatnonzero(state[1:] != state[:-1]) + 1
    rising_input_thresholds: list[float] = []
    falling_input_thresholds: list[float] = []
    rising_decision_thresholds: list[float] = []
    falling_decision_thresholds: list[float] = []
    for index in transition_indices:
        lo = max(0, index - 2)
        hi = min(xa.size - 1, index + 2)
        decision_slope = float(decision[hi] - decision[lo])
        if decision_slope > 0:
            rising_input_thresholds.append(float(xa[index]))
            rising_decision_thresholds.append(float(decision[index]))
        elif decision_slope < 0:
            falling_input_thresholds.append(float(xa[index]))
            falling_decision_thresholds.append(float(decision[index]))
    threshold_gap = None
    max_abs_decision_threshold = None
    if rising_decision_thresholds and falling_decision_thresholds:
        rising_threshold = float(np.nanmedian(rising_decision_thresholds))
        falling_threshold = float(np.nanmedian(falling_decision_thresholds))
        threshold_gap = abs(rising_threshold - falling_threshold)
        max_abs_decision_threshold = max(abs(rising_threshold), abs(falling_threshold))
    max_single_threshold_gap = max(0.12 * decision_span, margin)
    max_abs_single_threshold = max(0.08 * decision_span, margin)
    ok = (
        output_pp > 1.0
        and above_fraction >= 0.9
        and below_fraction >= 0.9
        and int(transition_indices.size) >= 2
        and (threshold_gap is None or threshold_gap <= max_single_threshold_gap)
        and (max_abs_decision_threshold is None or max_abs_decision_threshold <= max_abs_single_threshold)
    )
    return {
        "name": "comparator_switching",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "reference_trace": f"V({reference_node})" if reference_node else "0",
        "reference_level_median": reference_level,
        "input_span": input_span,
        "decision_span": decision_span,
        "decision_min": decision_min,
        "decision_max": decision_max,
        "output_low_level_p05": output_lo,
        "output_high_level_p95": output_hi,
        "output_peak_to_peak": output_pp,
        "decision_threshold": threshold,
        "above_threshold_expected_fraction": above_fraction,
        "below_threshold_expected_fraction": below_fraction,
        "transition_count": int(transition_indices.size),
        "rising_input_threshold_median": float(np.nanmedian(rising_input_thresholds)) if rising_input_thresholds else None,
        "falling_input_threshold_median": float(np.nanmedian(falling_input_thresholds)) if falling_input_thresholds else None,
        "rising_decision_threshold_median": float(np.nanmedian(rising_decision_thresholds)) if rising_decision_thresholds else None,
        "falling_decision_threshold_median": float(np.nanmedian(falling_decision_thresholds)) if falling_decision_thresholds else None,
        "threshold_gap": threshold_gap,
        "max_single_threshold_gap": max_single_threshold_gap,
        "max_abs_decision_threshold": max_abs_decision_threshold,
        "max_abs_single_threshold": max_abs_single_threshold,
        "polarity": "inverting" if inverting else "non-inverting",
        "expected": "open-loop comparator should switch output state at a single reference crossing without hysteresis",
    }


def _smooth_comparator_transition_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    reference_node = ""
    roles = explanation.get("component_roles", {})
    if isinstance(roles, dict):
        for node, role in roles.items():
            if "threshold/reference input" in str(role).lower() and not _is_ground(str(node)):
                reference_node = str(node)
                break
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    ref = _trace_for_node(waveform, reference_node) if reference_node else None
    if x is None or y is None or (reference_node and ref is None):
        missing = f"V({inp})/V({out})"
        if reference_node:
            missing += f"/V({reference_node})"
        return {"name": "smooth_comparator_transition", "ok": False, "reason": f"missing {missing}"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "smooth_comparator_transition", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ra = np.real(np.asarray(ref)).astype(float) if ref is not None else None
    n = min(xa.size, ya.size, ra.size if ra is not None else xa.size)
    if n < 32:
        return {"name": "smooth_comparator_transition", "ok": False, "reason": "too few waveform points"}
    xa = xa[:n]
    ya = ya[:n]
    if ra is not None:
        ra = ra[:n]
        finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ra)
    else:
        finite = np.isfinite(xa) & np.isfinite(ya)
    xa = xa[finite]
    ya = ya[finite]
    if ra is not None:
        ra = ra[finite]
    if xa.size < 32:
        return {"name": "smooth_comparator_transition", "ok": False, "reason": "too few finite waveform points"}
    decision = xa - ra if ra is not None else xa
    band = _expected_smooth_transition_band(explanation)
    if band is None or band <= 0:
        band = max(0.03 * float(np.nanmax(decision) - np.nanmin(decision)), 1e-6)
    central = np.abs(decision) <= 2.5 * band
    if int(np.count_nonzero(central)) < 8:
        return {
            "name": "smooth_comparator_transition",
            "ok": False,
            "reason": "not enough samples in transition band",
            "transition_band": band,
        }
    central_decision = decision[central]
    central_output = ya[central]
    if central_decision.size < 8 or float(np.nanmax(central_decision) - np.nanmin(central_decision)) <= 1e-12:
        return {"name": "smooth_comparator_transition", "ok": False, "reason": "transition decision span too small"}
    equations_text = " ".join(str(item) for item in explanation.get("dominant_equations", [])).lower()
    inverting = "low when input exceeds reference" in equations_text
    corr_matrix = np.corrcoef(central_decision, central_output)
    corr = float(corr_matrix[0, 1]) if corr_matrix.shape == (2, 2) else float("nan")
    expected_corr = -corr if inverting else corr
    output_lo = float(np.nanpercentile(ya, 5))
    output_hi = float(np.nanpercentile(ya, 95))
    midpoint = 0.5 * (output_hi + output_lo)
    output_pp = output_hi - output_lo
    near_threshold = np.abs(decision) <= 0.25 * band
    midpoint_error = None
    if int(np.count_nonzero(near_threshold)) >= 3 and output_pp > 1e-12:
        midpoint_error = abs(float(np.nanmedian(ya[near_threshold])) - midpoint) / output_pp
    ordered = np.argsort(central_decision)
    ordered_output = central_output[ordered]
    diffs = np.diff(ordered_output)
    if inverting:
        monotonic_fraction = float(np.mean(diffs <= max(0.02 * output_pp, 1e-9))) if diffs.size else 0.0
    else:
        monotonic_fraction = float(np.mean(diffs >= -max(0.02 * output_pp, 1e-9))) if diffs.size else 0.0
    ok = (
        output_pp > 1.0
        and expected_corr >= 0.85
        and monotonic_fraction >= 0.85
        and (midpoint_error is None or midpoint_error <= 0.20)
    )
    return {
        "name": "smooth_comparator_transition",
        "ok": ok,
        "input_trace": f"V({inp})",
        "reference_trace": f"V({reference_node})" if reference_node else "0",
        "output_trace": f"V({out})",
        "transition_band": band,
        "central_sample_count": int(np.count_nonzero(central)),
        "central_correlation": corr,
        "expected_signed_correlation": expected_corr,
        "monotonic_fraction": monotonic_fraction,
        "midpoint_error_fraction": midpoint_error,
        "output_low_level_p05": output_lo,
        "output_high_level_p95": output_hi,
        "polarity": "inverting" if inverting else "non-inverting",
        "expected": "tanh-smoothed comparator should transition monotonically through the midpoint over a finite decision band",
    }


def _expected_smooth_transition_band(explanation: dict[str, Any]) -> float | None:
    for equation in explanation.get("dominant_equations", []):
        match = re.search(
            r"transition_band\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            str(equation),
        )
        if match:
            try:
                return float(match.group("value"))
            except ValueError:
                return None
    return None


def _zener_regulation_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    if not isinstance(roles, dict):
        roles = {}
    series_name = ""
    load_name = ""
    zener_name = ""
    for name, role in roles.items():
        text = str(role).lower()
        if not series_name and "series current-limiting resistor" in text:
            series_name = str(name)
        elif not load_name and "load consuming regulated current" in text:
            load_name = str(name)
        elif not zener_name and "zener shunt" in text:
            zener_name = str(name)
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "zener_regulation", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    z_current = _trace(waveform, f"I({zener_name})") if zener_name else None
    if zener_name and z_current is None:
        return {"name": "zener_regulation", "ok": False, "reason": f"missing I({zener_name})"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "zener_regulation", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    za = np.real(np.asarray(z_current)).astype(float) if z_current is not None else None
    n = min(xa.size, ya.size, za.size if za is not None else xa.size)
    if n < 16:
        return {"name": "zener_regulation", "ok": False, "reason": "too few waveform points"}
    xa = xa[:n]
    ya = ya[:n]
    if za is not None:
        za = za[:n]
    finite = np.isfinite(xa) & np.isfinite(ya)
    if za is not None:
        finite &= np.isfinite(za)
    xa = xa[finite]
    ya = ya[finite]
    if za is not None:
        za = za[finite]
    if xa.size < 16:
        return {"name": "zener_regulation", "ok": False, "reason": "too few finite waveform points"}
    tail_start = max(0, int(0.75 * xa.size))
    x_tail = xa[tail_start:]
    y_tail = ya[tail_start:]
    input_tail_span = float(np.nanmax(x_tail) - np.nanmin(x_tail))
    output_tail_span = float(np.nanmax(y_tail) - np.nanmin(y_tail))
    tail_mean = float(np.nanmean(y_tail))
    input_tail_mean = float(np.nanmean(x_tail))
    span_ratio = output_tail_span / max(input_tail_span, 1e-24)
    headroom_ok = input_tail_mean > tail_mean + 1.0
    voltage_ok = headroom_ok and span_ratio < 0.35 and tail_mean > 1.0
    component_by_name = {
        str(item.get("name", "")): item
        for item in explanation.get("components", [])
        if isinstance(item, dict)
    }

    def _component_resistance(name: str) -> float | None:
        item = component_by_name.get(name)
        if not item:
            return None
        value = item.get("numeric_value")
        if isinstance(value, (int, float)) and float(value) > 0.0:
            return float(value)
        parsed = _parse_numeric_value(str(item.get("value", "")))
        return float(parsed) if parsed and parsed > 0.0 else None

    series_resistance = _component_resistance(series_name)
    load_resistance = _component_resistance(load_name)
    current_balance: dict[str, Any] = {}
    current_balance_ok = True
    if za is not None and series_resistance and load_resistance:
        z_tail = za[tail_start:]
        series_current = (x_tail - y_tail) / series_resistance
        load_current = y_tail / load_resistance
        zener_current = np.abs(z_tail)
        balance_error = series_current - load_current - zener_current
        series_current_mean = float(np.nanmean(series_current))
        load_current_mean = float(np.nanmean(load_current))
        zener_current_mean = float(np.nanmean(zener_current))
        balance_error_abs_mean = float(np.nanmean(np.abs(balance_error)))
        balance_error_abs_peak = float(np.nanmax(np.abs(balance_error)))
        balance_error_ratio = balance_error_abs_mean / max(abs(series_current_mean), 1e-24)
        zener_fraction = zener_current_mean / max(abs(series_current_mean), 1e-24)
        current_balance_ok = (
            series_current_mean > load_current_mean > 0.0
            and zener_current_mean > max(1e-6, 0.02 * abs(series_current_mean))
            and balance_error_ratio < 0.03
        )
        current_balance = {
            "series_resistor": series_name,
            "load_resistor": load_name,
            "zener": zener_name,
            "series_resistance_ohm": series_resistance,
            "load_resistance_ohm": load_resistance,
            "series_current_tail_mean": series_current_mean,
            "load_current_tail_mean": load_current_mean,
            "zener_current_tail_mean": zener_current_mean,
            "zener_current_fraction_of_series": zener_fraction,
            "kcl_error_abs_mean": balance_error_abs_mean,
            "kcl_error_abs_peak": balance_error_abs_peak,
            "kcl_error_to_series_ratio": balance_error_ratio,
            "ok": current_balance_ok,
        }
    ok = voltage_ok and current_balance_ok
    return {
        "name": "zener_regulation",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "zener_current_trace": f"I({zener_name})" if zener_name else "",
        "input_tail_mean": input_tail_mean,
        "output_tail_mean": tail_mean,
        "input_tail_span": input_tail_span,
        "output_tail_span": output_tail_span,
        "output_to_input_tail_span_ratio": span_ratio,
        "current_balance": current_balance,
        "voltage_ok": voltage_ok,
        "current_balance_ok": current_balance_ok,
        "expected": "output should be clamped relative to input once the Zener is in breakdown, with series current splitting into load current plus reverse Zener shunt current",
    }


def _diode_clipper_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "diode_clipper_shape", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    roles = explanation.get("component_roles", {})
    positive_diode = ""
    negative_diode = ""
    if isinstance(roles, dict):
        for name, role in roles.items():
            role_text = str(role).lower()
            if "positive half-cycle clamp diode" in role_text:
                positive_diode = str(name)
            elif "negative half-cycle clamp diode" in role_text:
                negative_diode = str(name)
    positive_trace_name, positive_current = _first_available_trace(
        waveform,
        [f"I({positive_diode})"] if positive_diode else [],
    )
    negative_trace_name, negative_current = _first_available_trace(
        waveform,
        [f"I({negative_diode})"] if negative_diode else [],
    )
    if positive_current is None or negative_current is None:
        return {
            "name": "diode_clipper_shape",
            "ok": False,
            "reason": f"missing I({positive_diode or 'positive_clamp'}) or I({negative_diode or 'negative_clamp'})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "diode_clipper_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ip = np.abs(np.real(np.asarray(positive_current)).astype(float))
    ineg = np.abs(np.real(np.asarray(negative_current)).astype(float))
    n = min(xa.size, ya.size, ip.size, ineg.size)
    if n < 16:
        return {"name": "diode_clipper_shape", "ok": False, "reason": "too few waveform points"}
    xa = xa[:n]
    ya = ya[:n]
    ip = ip[:n]
    ineg = ineg[:n]
    finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ip) & np.isfinite(ineg)
    xa = xa[finite]
    ya = ya[finite]
    ip = ip[finite]
    ineg = ineg[finite]
    if xa.size < 16:
        return {"name": "diode_clipper_shape", "ok": False, "reason": "too few finite waveform points"}
    tail_start = max(0, int(0.20 * xa.size))
    x_tail = xa[tail_start:]
    y_tail = ya[tail_start:]
    ip_tail = ip[tail_start:]
    ineg_tail = ineg[tail_start:]
    input_pp = float(np.nanmax(x_tail) - np.nanmin(x_tail))
    output_pp = float(np.nanmax(y_tail) - np.nanmin(y_tail))
    output_abs_peak = float(np.nanmax(np.abs(y_tail)))
    ratio = output_pp / max(input_pp, 1e-24)
    corr = _correlation(x_tail, y_tail)
    if corr is None:
        return {"name": "diode_clipper_shape", "ok": False, "reason": "input/output correlation unavailable"}
    input_peak = max(float(np.nanmax(np.abs(x_tail))), 1e-24)
    positive_half = x_tail > max(0.20 * input_peak, 1e-9)
    negative_half = x_tail < -max(0.20 * input_peak, 1e-9)
    if int(np.count_nonzero(positive_half)) < 4 or int(np.count_nonzero(negative_half)) < 4:
        return {"name": "diode_clipper_shape", "ok": False, "reason": "not enough positive/negative input samples"}
    positive_on_mean = float(np.nanmean(ip_tail[positive_half]))
    positive_off_mean = float(np.nanmean(ip_tail[negative_half]))
    negative_on_mean = float(np.nanmean(ineg_tail[negative_half]))
    negative_off_mean = float(np.nanmean(ineg_tail[positive_half]))
    positive_on_peak = float(np.nanmax(ip_tail[positive_half]))
    negative_on_peak = float(np.nanmax(ineg_tail[negative_half]))
    positive_on_off_ratio = positive_on_mean / max(positive_off_mean, 1e-24)
    negative_on_off_ratio = negative_on_mean / max(negative_off_mean, 1e-24)
    positive_current_output_correlation = _correlation(np.maximum(y_tail, 0.0), ip_tail)
    negative_current_output_correlation = _correlation(np.maximum(-y_tail, 0.0), ineg_tail)
    clamp_current_ok = (
        positive_on_mean > 1e-4
        and negative_on_mean > 1e-4
        and positive_on_off_ratio >= 20.0
        and negative_on_off_ratio >= 20.0
        and positive_current_output_correlation is not None
        and positive_current_output_correlation >= 0.70
        and negative_current_output_correlation is not None
        and negative_current_output_correlation >= 0.70
    )
    ok = input_pp > 2.0 and 0.25 <= output_abs_peak <= 1.5 and ratio < 0.45 and corr > 0.3 and clamp_current_ok
    return {
        "name": "diode_clipper_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "positive_clamp_current_trace": positive_trace_name,
        "negative_clamp_current_trace": negative_trace_name,
        "input_pp": input_pp,
        "output_pp": output_pp,
        "output_abs_peak": output_abs_peak,
        "output_to_input_pp_ratio": ratio,
        "input_output_correlation": corr,
        "positive_clamp_current_mean_on_half_a": positive_on_mean,
        "positive_clamp_current_mean_off_half_a": positive_off_mean,
        "negative_clamp_current_mean_on_half_a": negative_on_mean,
        "negative_clamp_current_mean_off_half_a": negative_off_mean,
        "positive_clamp_current_peak_on_half_a": positive_on_peak,
        "negative_clamp_current_peak_on_half_a": negative_on_peak,
        "positive_clamp_current_on_off_ratio": positive_on_off_ratio,
        "negative_clamp_current_on_off_ratio": negative_on_off_ratio,
        "positive_clamp_current_output_correlation": positive_current_output_correlation,
        "negative_clamp_current_output_correlation": negative_current_output_correlation,
        "clamp_current_alternation_ok": clamp_current_ok,
        "expected": "large input drive should be clipped to diode-drop-sized peaks while opposite clamp diodes conduct on opposite half-cycles",
    }


def _behavioral_limiter_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "behavioral_limiter_shape", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    params = _expected_behavioral_limiter_params(explanation)
    if params is None:
        return {"name": "behavioral_limiter_shape", "ok": False, "reason": "missing limiter gain/rail equations"}
    gain, low, high = params
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "behavioral_limiter_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    n = min(xa.size, ya.size)
    if n < 16:
        return {"name": "behavioral_limiter_shape", "ok": False, "reason": "too few waveform points"}
    xa = xa[:n]
    ya = ya[:n]
    finite = np.isfinite(xa) & np.isfinite(ya)
    xa = xa[finite]
    ya = ya[finite]
    if xa.size < 16:
        return {"name": "behavioral_limiter_shape", "ok": False, "reason": "too few finite waveform points"}
    predicted_unclamped = gain * xa
    predicted = np.minimum(np.maximum(predicted_unclamped, low), high)
    span = max(high - low, 1e-24)
    rms_error = float(np.sqrt(np.nanmean((ya - predicted) ** 2)))
    normalized_rms_error = rms_error / span
    output_min = float(np.nanmin(ya))
    output_max = float(np.nanmax(ya))
    lower_tol = max(0.03 * span, 1e-6)
    upper_tol = max(0.03 * span, 1e-6)
    low_hit_fraction = float(np.mean(ya <= low + lower_tol))
    high_hit_fraction = float(np.mean(ya >= high - upper_tol))
    out_of_bounds_fraction = float(np.mean((ya < low - lower_tol) | (ya > high + upper_tol)))
    linear_mask = (predicted_unclamped > low + 0.1 * span) & (predicted_unclamped < high - 0.1 * span)
    linear_corr = None
    if int(np.count_nonzero(linear_mask)) >= 8:
        linear_corr = _correlation(predicted_unclamped[linear_mask], ya[linear_mask])
    ok = (
        normalized_rms_error <= 0.03
        and low_hit_fraction >= 0.02
        and high_hit_fraction >= 0.02
        and out_of_bounds_fraction <= 0.01
        and (linear_corr is None or linear_corr >= 0.98)
    )
    return {
        "name": "behavioral_limiter_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "input_gain": gain,
        "limit_low": low,
        "limit_high": high,
        "output_min": output_min,
        "output_max": output_max,
        "normalized_rms_error_vs_clamp_model": normalized_rms_error,
        "low_clamp_hit_fraction": low_hit_fraction,
        "high_clamp_hit_fraction": high_hit_fraction,
        "out_of_bounds_fraction": out_of_bounds_fraction,
        "linear_region_correlation": linear_corr,
        "expected": "behavioral limiter output should match clamp(gain*input, low, high), with dwell at both rails under overdrive",
    }


def _opamp_output_limiter_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    params = _expected_opamp_output_limiter_params(explanation)
    if params is None:
        return {"name": "opamp_output_limiter_headroom", "ok": False, "reason": "missing internal gain/clamp equations"}
    internal_node, expected_gain, low, high = params
    x = _trace_for_node(waveform, inp)
    raw = _trace_for_node(waveform, internal_node)
    y = _trace_for_node(waveform, out)
    if x is None or raw is None or y is None:
        return {
            "name": "opamp_output_limiter_headroom",
            "ok": False,
            "reason": f"missing V({inp}), V({internal_node}), or V({out})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "opamp_output_limiter_headroom", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ra = np.real(np.asarray(raw)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    n = min(xa.size, ra.size, ya.size)
    if n < 16:
        return {"name": "opamp_output_limiter_headroom", "ok": False, "reason": "too few waveform points"}
    start = max(0, int(0.10 * n))
    xa = xa[start:n]
    ra = ra[start:n]
    ya = ya[start:n]
    finite = np.isfinite(xa) & np.isfinite(ra) & np.isfinite(ya)
    xa = xa[finite]
    ra = ra[finite]
    ya = ya[finite]
    if xa.size < 16:
        return {"name": "opamp_output_limiter_headroom", "ok": False, "reason": "too few finite waveform points"}
    x_centered = xa - float(np.nanmean(xa))
    raw_centered = ra - float(np.nanmean(ra))
    y_centered = ya - float(np.nanmean(ya))
    denom = float(np.dot(x_centered, x_centered))
    if denom <= 1e-24:
        return {"name": "opamp_output_limiter_headroom", "ok": False, "reason": f"V({inp}) has too little variation"}
    internal_gain = float(np.dot(x_centered, raw_centered) / denom)
    external_gain = float(np.dot(x_centered, y_centered) / denom)
    internal_gain_error = abs(internal_gain - expected_gain)
    internal_gain_tolerance = max(0.10, 0.15 * abs(expected_gain))
    predicted_out = np.minimum(np.maximum(ra, low), high)
    span = max(high - low, 1e-24)
    clamp_rms_error = float(np.sqrt(np.nanmean((ya - predicted_out) ** 2)))
    normalized_clamp_rms_error = clamp_rms_error / span
    rail_tol = max(0.03 * span, 1e-6)
    low_hit_fraction = float(np.mean(ya <= low + rail_tol))
    high_hit_fraction = float(np.mean(ya >= high - rail_tol))
    out_of_bounds_fraction = float(np.mean((ya < low - rail_tol) | (ya > high + rail_tol)))
    gain_compression_ratio = abs(external_gain) / max(abs(internal_gain), 1e-24)
    ok = (
        internal_gain_error <= internal_gain_tolerance
        and normalized_clamp_rms_error <= 0.03
        and low_hit_fraction >= 0.02
        and high_hit_fraction >= 0.02
        and out_of_bounds_fraction <= 0.01
        and gain_compression_ratio <= 0.85
    )
    return {
        "name": "opamp_output_limiter_headroom",
        "ok": ok,
        "input_trace": f"V({inp})",
        "internal_trace": f"V({internal_node})",
        "output_trace": f"V({out})",
        "expected_internal_gain": expected_gain,
        "estimated_internal_gain": internal_gain,
        "estimated_external_gain": external_gain,
        "internal_gain_error": internal_gain_error,
        "internal_gain_tolerance": internal_gain_tolerance,
        "gain_compression_ratio": gain_compression_ratio,
        "limit_low": low,
        "limit_high": high,
        "normalized_rms_error_vs_clamp_internal": normalized_clamp_rms_error,
        "low_clamp_hit_fraction": low_hit_fraction,
        "high_clamp_hit_fraction": high_hit_fraction,
        "out_of_bounds_fraction": out_of_bounds_fraction,
        "expected": "internal op-amp node should satisfy linear gain while external output is the clamp-limited/headroom-compressed version",
    }


def _expected_opamp_output_limiter_params(explanation: dict[str, Any]) -> tuple[str, float, float, float] | None:
    equations = [str(item) for item in explanation.get("dominant_equations", [])]
    internal_node = ""
    gain = low = high = None
    for equation in equations:
        node_match = re.search(r"limited_internal_node\s*~=\s*(?P<node>[A-Za-z0-9_.$:-]+)", equation)
        gain_match = re.search(
            r"internal_closed_loop_gain\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            equation,
        )
        low_match = re.search(
            r"limit_low\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            equation,
        )
        high_match = re.search(
            r"limit_high\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            equation,
        )
        if node_match:
            internal_node = node_match.group("node")
        if gain_match:
            gain = float(gain_match.group("value"))
        if low_match:
            low = float(low_match.group("value"))
        if high_match:
            high = float(high_match.group("value"))
    if not internal_node or gain is None or low is None or high is None:
        return None
    return internal_node, gain, min(low, high), max(low, high)


def _behavioral_one_sided_limiter_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "behavioral_one_sided_limiter_shape", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    params = _expected_behavioral_one_sided_limiter_params(explanation)
    if params is None:
        return {"name": "behavioral_one_sided_limiter_shape", "ok": False, "reason": "missing one-sided limiter gain/rail equations"}
    gain, limit_kind, rail = params
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "behavioral_one_sided_limiter_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    n = min(xa.size, ya.size)
    if n < 16:
        return {"name": "behavioral_one_sided_limiter_shape", "ok": False, "reason": "too few waveform points"}
    xa = xa[:n]
    ya = ya[:n]
    finite = np.isfinite(xa) & np.isfinite(ya)
    xa = xa[finite]
    ya = ya[finite]
    if xa.size < 16:
        return {"name": "behavioral_one_sided_limiter_shape", "ok": False, "reason": "too few finite waveform points"}
    predicted_unclamped = gain * xa
    if limit_kind == "lower":
        predicted = np.maximum(predicted_unclamped, rail)
        clamped = predicted_unclamped <= rail
        unclamped_extreme = predicted_unclamped >= rail + 0.2 * max(float(np.nanmax(predicted_unclamped) - rail), 1e-12)
        out_of_bounds = ya < rail - max(0.03 * _span(ya), 1e-6)
    else:
        predicted = np.minimum(predicted_unclamped, rail)
        clamped = predicted_unclamped >= rail
        unclamped_extreme = predicted_unclamped <= rail - 0.2 * max(float(rail - np.nanmin(predicted_unclamped)), 1e-12)
        out_of_bounds = ya > rail + max(0.03 * _span(ya), 1e-6)
    output_span = max(_span(ya), 1e-24)
    rms_error = float(np.sqrt(np.nanmean((ya - predicted) ** 2)))
    normalized_rms_error = rms_error / output_span
    rail_tol = max(0.03 * output_span, 1e-6)
    if limit_kind == "lower":
        clamp_hit_fraction = float(np.mean(ya <= rail + rail_tol))
    else:
        clamp_hit_fraction = float(np.mean(ya >= rail - rail_tol))
    out_of_bounds_fraction = float(np.mean(out_of_bounds))
    linear_mask = ~clamped
    linear_corr = None
    if int(np.count_nonzero(linear_mask)) >= 8:
        linear_corr = _correlation(predicted_unclamped[linear_mask], ya[linear_mask])
    unconstrained_sample_count = int(np.count_nonzero(unclamped_extreme))
    ok = (
        normalized_rms_error <= 0.03
        and clamp_hit_fraction >= 0.02
        and out_of_bounds_fraction <= 0.01
        and unconstrained_sample_count >= 8
        and (linear_corr is None or linear_corr >= 0.98)
    )
    return {
        "name": "behavioral_one_sided_limiter_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "input_gain": gain,
        "limit_kind": limit_kind,
        "limit_rail": rail,
        "output_min": float(np.nanmin(ya)),
        "output_max": float(np.nanmax(ya)),
        "normalized_rms_error_vs_one_sided_model": normalized_rms_error,
        "clamp_hit_fraction": clamp_hit_fraction,
        "out_of_bounds_fraction": out_of_bounds_fraction,
        "linear_region_correlation": linear_corr,
        "unconstrained_extreme_sample_count": unconstrained_sample_count,
        "expected": "one-sided behavioral limiter should match max/min(gain*input, rail), with only one clamped side under overdrive",
    }


def _span(values: Any) -> float:
    try:
        import numpy as np
        arr = np.real(np.asarray(values)).astype(float)
        finite = arr[np.isfinite(arr)]
        if finite.size == 0:
            return 0.0
        return float(np.nanmax(finite) - np.nanmin(finite))
    except Exception:
        return 0.0


def _expected_behavioral_one_sided_limiter_params(explanation: dict[str, Any]) -> tuple[float, str, float] | None:
    equations = [str(item) for item in explanation.get("dominant_equations", [])]
    gain = rail = None
    limit_kind = None
    for equation in equations:
        gain_match = re.search(
            r"input_gain\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            equation,
        )
        kind_match = re.search(r"one_sided_limit_kind\s*~=\s*(?P<kind>lower|upper)", equation)
        rail_match = re.search(
            r"one_sided_limit_rail\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            equation,
        )
        if gain_match:
            gain = float(gain_match.group("value"))
        if kind_match:
            limit_kind = kind_match.group("kind")
        if rail_match:
            rail = float(rail_match.group("value"))
    if gain is None or rail is None or limit_kind not in {"lower", "upper"}:
        return None
    return gain, limit_kind, rail


def _expected_behavioral_limiter_params(explanation: dict[str, Any]) -> tuple[float, float, float] | None:
    equations = [str(item) for item in explanation.get("dominant_equations", [])]
    gain = low = high = None
    for equation in equations:
        gain_match = re.search(
            r"input_gain\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            equation,
        )
        low_match = re.search(
            r"limit_low\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            equation,
        )
        high_match = re.search(
            r"limit_high\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            equation,
        )
        if gain_match:
            gain = float(gain_match.group("value"))
        if low_match:
            low = float(low_match.group("value"))
        if high_match:
            high = float(high_match.group("value"))
    if gain is None or low is None or high is None:
        return None
    return gain, min(low, high), max(low, high)


def _voltage_doubler_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    if not isinstance(roles, dict):
        roles = {}
    pump_node = ""
    flying_cap = ""
    clamp_diode = ""
    transfer_diode = ""
    for name, role in roles.items():
        text = str(role).lower()
        if not pump_node and "pumped intermediate node" in text:
            pump_node = str(name)
        elif not flying_cap and "flying" in text and "capacitor" in text:
            flying_cap = str(name)
        elif not clamp_diode and "clamp diode" in text:
            clamp_diode = str(name)
        elif not transfer_diode and "transfer diode" in text:
            transfer_diode = str(name)
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "voltage_doubler_shape", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    pump_trace = _trace_for_node(waveform, pump_node) if pump_node else None
    if pump_node and pump_trace is None:
        return {"name": "voltage_doubler_shape", "ok": False, "reason": f"missing V({pump_node})"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "voltage_doubler_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    pa = np.real(np.asarray(pump_trace)).astype(float) if pump_trace is not None else None
    current_arrays: dict[str, Any] = {}
    missing_current_traces: dict[str, str] = {}
    for label, device in (("clamp", clamp_diode), ("transfer", transfer_diode)):
        current = _trace(waveform, f"I({device})") if device else None
        if current is None:
            if device:
                missing_current_traces[label] = f"I({device})"
            continue
        current_arrays[label] = np.real(np.asarray(current)).astype(float)
    t_axis = waveform.get("x")
    ta = None
    if t_axis is not None and "freq" not in str(waveform.get("x_name", "time")).lower():
        ta = np.real(np.asarray(t_axis)).astype(float)
    n = min(
        xa.size,
        ya.size,
        pa.size if pa is not None else xa.size,
        ta.size if ta is not None else xa.size,
        *(arr.size for arr in current_arrays.values()),
    )
    if n < 16:
        return {"name": "voltage_doubler_shape", "ok": False, "reason": "too few waveform points"}
    xa = xa[:n]
    ya = ya[:n]
    if pa is not None:
        pa = pa[:n]
    if ta is not None:
        ta = ta[:n]
    current_arrays = {label: arr[:n] for label, arr in current_arrays.items()}
    finite = np.isfinite(xa) & np.isfinite(ya)
    if pa is not None:
        finite &= np.isfinite(pa)
    if ta is not None:
        finite &= np.isfinite(ta)
    for arr in current_arrays.values():
        finite &= np.isfinite(arr)
    xa = xa[finite]
    ya = ya[finite]
    if pa is not None:
        pa = pa[finite]
    if ta is not None:
        ta = ta[finite]
    current_arrays = {label: arr[finite] for label, arr in current_arrays.items()}
    if xa.size < 16:
        return {"name": "voltage_doubler_shape", "ok": False, "reason": "too few finite waveform points"}
    tail_start = max(0, int(0.60 * xa.size))
    x_tail = xa[tail_start:]
    y_tail = ya[tail_start:]
    t_tail = ta[tail_start:] if ta is not None else None
    input_peak = float(np.nanmax(np.abs(x_tail)))
    output_mean = float(np.nanmean(y_tail))
    output_min = float(np.nanmin(y_tail))
    output_max = float(np.nanmax(y_tail))
    output_span = output_max - output_min
    output_to_input_peak = output_mean / max(input_peak, 1e-24)
    ripple_ratio = output_span / max(abs(output_mean), 1e-24)
    base_ok = input_peak > 0.5 and 1.25 <= output_to_input_peak <= 2.2 and ripple_ratio < 0.35
    pump_peak = None
    pump_min = None
    pump_to_input_peak_ratio = None
    pump_peak_minus_input_peak = None
    pump_peak_minus_output_mean = None
    flying_voltage_abs_mean = None
    flying_voltage_abs_p05 = None
    flying_voltage_abs_p95 = None
    flying_voltage_to_input_peak_ratio = None
    flying_voltage_flatness_ratio = None
    pump_ok = True
    flying_ok = True
    if pa is not None:
        p_tail = pa[tail_start:]
        pump_peak = float(np.nanmax(p_tail))
        pump_min = float(np.nanmin(p_tail))
        pump_to_input_peak_ratio = pump_peak / max(input_peak, 1e-24)
        pump_peak_minus_input_peak = pump_peak - input_peak
        pump_peak_minus_output_mean = pump_peak - output_mean
        pump_ok = (
            pump_peak_minus_input_peak > max(0.4, 0.20 * input_peak)
            and pump_peak > output_min
        )
        flying_abs = np.abs(p_tail - x_tail)
        flying_voltage_abs_mean = float(np.nanmean(flying_abs))
        flying_voltage_abs_p05 = float(np.nanpercentile(flying_abs, 5.0))
        flying_voltage_abs_p95 = float(np.nanpercentile(flying_abs, 95.0))
        flying_voltage_to_input_peak_ratio = flying_voltage_abs_mean / max(input_peak, 1e-24)
        flying_voltage_flatness_ratio = (
            (flying_voltage_abs_p95 - flying_voltage_abs_p05)
            / max(flying_voltage_abs_mean, 1e-24)
        )
        flying_ok = 0.45 <= flying_voltage_to_input_peak_ratio <= 1.20 and flying_voltage_flatness_ratio < 0.35

    diode_pulses: dict[str, Any] = {}
    diode_current_pulse_ok = True
    diode_pulse_sequence_ok = True
    sequence_metrics: dict[str, Any] = {}
    for label, device in (("clamp", clamp_diode), ("transfer", transfer_diode)):
        ia = current_arrays.get(label)
        if ia is None:
            if label in missing_current_traces:
                diode_pulses[label] = {
                    "device": device,
                    "trace": missing_current_traces[label],
                    "ok": False,
                    "reason": "missing required diode-current trace",
                }
                diode_current_pulse_ok = False
                diode_pulse_sequence_ok = False
            continue
        if ia.size < 16:
            continue
        i_tail = ia[tail_start:]
        i_abs = np.abs(i_tail)
        i_peak = float(np.nanmax(i_abs))
        peak_index = int(np.nanargmax(i_abs)) if i_abs.size else 0
        if i_peak <= 0.0:
            pulse_fraction = 1.0
            pulse_ok = False
        else:
            pulse_fraction = float(np.nanmean(i_abs > 0.10 * i_peak))
            pulse_ok = i_peak > 1e-6 and 0.0 < pulse_fraction < 0.35
        input_peak_distance_ratio = None
        pump_extreme_distance_ratio = None
        pump_value_at_peak = None
        input_value_at_peak = None
        output_value_at_peak = None
        pulse_time = None
        if i_tail.size and pa is not None:
            input_value_at_peak = float(x_tail[peak_index])
            pump_value_at_peak = float(p_tail[peak_index])
            output_value_at_peak = float(y_tail[peak_index])
            if label == "clamp":
                input_peak_distance_ratio = abs(input_value_at_peak + input_peak) / max(2.0 * input_peak, 1e-24)
                pump_extreme_distance_ratio = abs(pump_value_at_peak - pump_min) / max(pump_peak - pump_min, 1e-24)
            else:
                input_peak_distance_ratio = abs(input_value_at_peak - input_peak) / max(2.0 * input_peak, 1e-24)
                pump_extreme_distance_ratio = abs(pump_value_at_peak - pump_peak) / max(pump_peak - pump_min, 1e-24)
            if t_tail is not None and t_tail.size == i_tail.size:
                pulse_time = float(t_tail[peak_index])
        diode_pulses[label] = {
            "device": device,
            "trace": f"I({device})",
            "tail_abs_peak": i_peak,
            "tail_signed_current_at_abs_peak": float(i_tail[peak_index]) if i_tail.size else None,
            "tail_pulse_fraction_gt_10pct": pulse_fraction,
            "pulse_time_s": pulse_time,
            "input_value_at_pulse_peak": input_value_at_peak,
            "pump_value_at_pulse_peak": pump_value_at_peak,
            "output_value_at_pulse_peak": output_value_at_peak,
            "input_peak_distance_ratio": input_peak_distance_ratio,
            "pump_extreme_distance_ratio": pump_extreme_distance_ratio,
            "ok": pulse_ok,
        }
        diode_current_pulse_ok = diode_current_pulse_ok and pulse_ok

    clamp_pulse = diode_pulses.get("clamp", {})
    transfer_pulse = diode_pulses.get("transfer", {})
    clamp_time = clamp_pulse.get("pulse_time_s")
    transfer_time = transfer_pulse.get("pulse_time_s")
    input_period_estimate = None
    pulse_separation_s = None
    pulse_separation_period_fraction = None
    if t_tail is not None and t_tail.size == x_tail.size:
        centered = x_tail - float(np.nanmean(x_tail))
        crossings: list[float] = []
        for idx in range(1, centered.size):
            prev = float(centered[idx - 1])
            cur = float(centered[idx])
            if prev < 0.0 <= cur:
                t0 = float(t_tail[idx - 1])
                t1 = float(t_tail[idx])
                denom = cur - prev
                crossings.append(t0 if abs(denom) < 1e-30 else t0 + (0.0 - prev) * (t1 - t0) / denom)
        if len(crossings) >= 2:
            diffs = np.diff(np.asarray(crossings, dtype=float))
            diffs = diffs[np.isfinite(diffs) & (diffs > 0.0)]
            if diffs.size:
                input_period_estimate = float(np.nanmedian(diffs))
    if isinstance(clamp_time, (int, float)) and isinstance(transfer_time, (int, float)):
        pulse_separation_s = abs(float(clamp_time) - float(transfer_time))
        if input_period_estimate is not None:
            pulse_separation_period_fraction = pulse_separation_s / max(input_period_estimate, 1e-24)
    transfer_pump_over_output = None
    if isinstance(transfer_pulse.get("pump_value_at_pulse_peak"), (int, float)) and isinstance(transfer_pulse.get("output_value_at_pulse_peak"), (int, float)):
        transfer_pump_over_output = float(transfer_pulse["pump_value_at_pulse_peak"]) - float(transfer_pulse["output_value_at_pulse_peak"])
    diode_pulse_sequence_ok = diode_current_pulse_ok and bool(clamp_pulse) and bool(transfer_pulse)
    for pulse in (clamp_pulse, transfer_pulse):
        input_distance = pulse.get("input_peak_distance_ratio")
        pump_distance = pulse.get("pump_extreme_distance_ratio")
        if not isinstance(input_distance, (int, float)) or float(input_distance) > 0.08:
            diode_pulse_sequence_ok = False
        if not isinstance(pump_distance, (int, float)) or float(pump_distance) > 0.08:
            diode_pulse_sequence_ok = False
    if pulse_separation_period_fraction is not None and abs(pulse_separation_period_fraction - 0.5) > 0.15:
        diode_pulse_sequence_ok = False
    if transfer_pump_over_output is not None and transfer_pump_over_output < 0.15:
        diode_pulse_sequence_ok = False
    sequence_metrics = {
        "input_period_estimate_s": input_period_estimate,
        "clamp_pulse_time_s": clamp_time,
        "transfer_pulse_time_s": transfer_time,
        "pulse_separation_s": pulse_separation_s,
        "pulse_separation_period_fraction": pulse_separation_period_fraction,
        "transfer_pump_minus_output_at_pulse_peak": transfer_pump_over_output,
        "ok": diode_pulse_sequence_ok,
    }

    ok = base_ok and pump_ok and flying_ok and diode_current_pulse_ok and diode_pulse_sequence_ok
    result = {
        "name": "voltage_doubler_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "pump_trace": f"V({pump_node})" if pump_node else "",
        "flying_capacitor": flying_cap,
        "input_tail_abs_peak": input_peak,
        "output_tail_mean": output_mean,
        "output_tail_min": output_min,
        "output_tail_max": output_max,
        "output_tail_span": output_span,
        "output_to_input_peak_ratio": output_to_input_peak,
        "ripple_ratio": ripple_ratio,
        "pump_tail_min": pump_min,
        "pump_tail_max": pump_peak,
        "pump_to_input_peak_ratio": pump_to_input_peak_ratio,
        "pump_peak_minus_input_peak": pump_peak_minus_input_peak,
        "pump_peak_minus_output_mean": pump_peak_minus_output_mean,
        "flying_capacitor_abs_voltage_mean": flying_voltage_abs_mean,
        "flying_capacitor_abs_voltage_p05": flying_voltage_abs_p05,
        "flying_capacitor_abs_voltage_p95": flying_voltage_abs_p95,
        "flying_capacitor_voltage_to_input_peak_ratio": flying_voltage_to_input_peak_ratio,
        "flying_capacitor_flatness_ratio": flying_voltage_flatness_ratio,
        "diode_current_pulses": diode_pulses,
        "diode_pulse_sequence": sequence_metrics,
        "base_output_ok": base_ok,
        "pump_ok": pump_ok,
        "flying_capacitor_ok": flying_ok,
        "diode_current_pulse_ok": diode_current_pulse_ok,
        "diode_pulse_sequence_ok": diode_pulse_sequence_ok,
        "expected": "charge-pump doubler output should exceed the raw input peak while the pump node rises above it, the flying capacitor holds a peak-like voltage, and clamp/transfer diode currents appear as narrow pulses on opposite half-cycles",
    }
    return result


def _diode_clamper_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    if not isinstance(roles, dict):
        roles = {}
    coupling_cap = ""
    clamp_diode = ""
    for name, role in roles.items():
        text = str(role).lower()
        if not coupling_cap and "coupling" in text and "capacitor" in text:
            coupling_cap = str(name)
        elif not clamp_diode and "clamp diode" in text:
            clamp_diode = str(name)
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "diode_clamper_shape", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    cap_current = _trace(waveform, f"I({coupling_cap})") if coupling_cap else None
    diode_current = _trace(waveform, f"I({clamp_diode})") if clamp_diode else None
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "diode_clamper_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    ca = np.real(np.asarray(cap_current)).astype(float) if cap_current is not None else None
    da = np.real(np.asarray(diode_current)).astype(float) if diode_current is not None else None
    t_axis = waveform.get("x")
    ta = None
    if t_axis is not None and "freq" not in str(waveform.get("x_name", "time")).lower():
        ta = np.real(np.asarray(t_axis)).astype(float)
    n = min(
        xa.size,
        ya.size,
        ca.size if ca is not None else xa.size,
        da.size if da is not None else xa.size,
        ta.size if ta is not None else xa.size,
    )
    if n < 16:
        return {"name": "diode_clamper_shape", "ok": False, "reason": "too few waveform points"}
    xa = xa[:n]
    ya = ya[:n]
    if ca is not None:
        ca = ca[:n]
    if da is not None:
        da = da[:n]
    if ta is not None:
        ta = ta[:n]
    finite = np.isfinite(xa) & np.isfinite(ya)
    if ca is not None:
        finite &= np.isfinite(ca)
    if da is not None:
        finite &= np.isfinite(da)
    if ta is not None:
        finite &= np.isfinite(ta)
    xa = xa[finite]
    ya = ya[finite]
    if ca is not None:
        ca = ca[finite]
    if da is not None:
        da = da[finite]
    if ta is not None:
        ta = ta[finite]
    if xa.size < 16:
        return {"name": "diode_clamper_shape", "ok": False, "reason": "too few finite waveform points"}
    tail_start = max(0, int(0.50 * xa.size))
    x_tail = xa[tail_start:]
    y_tail = ya[tail_start:]
    t_tail = ta[tail_start:] if ta is not None else None
    input_min = float(np.nanmin(x_tail))
    input_max = float(np.nanmax(x_tail))
    output_min = float(np.nanmin(y_tail))
    output_max = float(np.nanmax(y_tail))
    input_mean = float(np.nanmean(x_tail))
    output_mean = float(np.nanmean(y_tail))
    input_pp = input_max - input_min
    output_pp = output_max - output_min
    pp_ratio = output_pp / max(input_pp, 1e-24)
    mean_shift = output_mean - input_mean
    if mean_shift >= 0.0:
        clamped_extreme = output_min
        clamped_ok = -1.2 <= output_min <= 0.2
        polarity = "positive_dc_restoration"
    else:
        clamped_extreme = output_max
        clamped_ok = -0.2 <= output_max <= 1.2
        polarity = "negative_dc_restoration"
    cap_voltage_mean = None
    cap_voltage_abs_mean = None
    cap_voltage_abs_p05 = None
    cap_voltage_abs_p95 = None
    cap_voltage_abs_span = None
    cap_voltage_to_input_peak_ratio = None
    cap_voltage_flatness_ratio = None
    cap_voltage_ok = True
    if coupling_cap:
        cap_voltage = x_tail - y_tail
        cap_voltage_abs = np.abs(cap_voltage)
        cap_voltage_mean = float(np.nanmean(cap_voltage))
        cap_voltage_abs_mean = float(np.nanmean(cap_voltage_abs))
        cap_voltage_abs_p05 = float(np.nanpercentile(cap_voltage_abs, 5.0))
        cap_voltage_abs_p95 = float(np.nanpercentile(cap_voltage_abs, 95.0))
        cap_voltage_abs_span = cap_voltage_abs_p95 - cap_voltage_abs_p05
        cap_voltage_to_input_peak_ratio = cap_voltage_abs_mean / max(0.5 * input_pp, 1e-24)
        cap_voltage_flatness_ratio = cap_voltage_abs_span / max(cap_voltage_abs_mean, 1e-24)
        cap_voltage_ok = (
            0.25 <= cap_voltage_to_input_peak_ratio <= 1.20
            and cap_voltage_flatness_ratio < 0.30
        )
    diode_pulse: dict[str, Any] = {}
    diode_pulse_ok = True
    diode_pulse_timing_ok = True
    if da is not None:
        d_tail = da[tail_start:]
        d_abs = np.abs(d_tail)
        d_peak = float(np.nanmax(d_abs))
        peak_index = int(np.nanargmax(d_abs)) if d_abs.size else 0
        if d_peak <= 0.0:
            d_pulse_fraction = 1.0
            diode_pulse_ok = False
        else:
            d_pulse_fraction = float(np.nanmean(d_abs > 0.10 * d_peak))
            diode_pulse_ok = d_peak > 1e-8 and 0.0 < d_pulse_fraction < 0.30
        if mean_shift >= 0.0:
            input_extreme_index = int(np.nanargmin(x_tail))
            output_extreme_index = int(np.nanargmin(y_tail))
            pulse_input_extreme_distance_ratio = abs(float(x_tail[peak_index]) - input_min) / max(input_pp, 1e-24)
            pulse_output_extreme_distance_ratio = abs(float(y_tail[peak_index]) - output_min) / max(output_pp, 1e-24)
        else:
            input_extreme_index = int(np.nanargmax(x_tail))
            output_extreme_index = int(np.nanargmax(y_tail))
            pulse_input_extreme_distance_ratio = abs(float(x_tail[peak_index]) - input_max) / max(input_pp, 1e-24)
            pulse_output_extreme_distance_ratio = abs(float(y_tail[peak_index]) - output_max) / max(output_pp, 1e-24)
        pulse_time = None
        input_extreme_time = None
        output_extreme_time = None
        pulse_to_input_extreme_time_delta = None
        pulse_to_output_extreme_time_delta = None
        period_estimate = None
        pulse_to_input_extreme_period_fraction = None
        pulse_to_output_extreme_period_fraction = None
        if t_tail is not None and t_tail.size == d_abs.size:
            pulse_time = float(t_tail[peak_index])
            input_extreme_time = float(t_tail[input_extreme_index])
            output_extreme_time = float(t_tail[output_extreme_index])
            pulse_to_input_extreme_time_delta = abs(pulse_time - input_extreme_time)
            pulse_to_output_extreme_time_delta = abs(pulse_time - output_extreme_time)
            centered = x_tail - float(np.nanmean(x_tail))
            crossings: list[float] = []
            for idx in range(1, centered.size):
                prev = float(centered[idx - 1])
                cur = float(centered[idx])
                if prev < 0.0 <= cur:
                    t0 = float(t_tail[idx - 1])
                    t1 = float(t_tail[idx])
                    denom = cur - prev
                    crossings.append(t0 if abs(denom) < 1e-30 else t0 + (0.0 - prev) * (t1 - t0) / denom)
            if len(crossings) >= 2:
                diffs = np.diff(np.asarray(crossings, dtype=float))
                diffs = diffs[np.isfinite(diffs) & (diffs > 0.0)]
                if diffs.size:
                    period_estimate = float(np.nanmedian(diffs))
                    # The global extremes can sit in different cycles; wrap
                    # each delta to the nearest same-phase point.
                    pulse_to_input_extreme_period_fraction = _wrapped_period_fraction(
                        pulse_to_input_extreme_time_delta, period_estimate)
                    pulse_to_output_extreme_period_fraction = _wrapped_period_fraction(
                        pulse_to_output_extreme_time_delta, period_estimate)
        diode_pulse_timing_ok = (
            pulse_input_extreme_distance_ratio < 0.08
            and pulse_output_extreme_distance_ratio < 0.08
            and (
                pulse_to_input_extreme_period_fraction is None
                or pulse_to_input_extreme_period_fraction < 0.12
            )
            and (
                pulse_to_output_extreme_period_fraction is None
                or pulse_to_output_extreme_period_fraction < 0.12
            )
        )
        diode_pulse = {
            "device": clamp_diode,
            "trace": f"I({clamp_diode})",
            "tail_abs_peak": d_peak,
            "tail_signed_current_at_abs_peak": float(d_tail[peak_index]) if d_tail.size else None,
            "tail_pulse_fraction_gt_10pct": d_pulse_fraction,
            "pulse_input_value": float(x_tail[peak_index]) if x_tail.size else None,
            "pulse_output_value": float(y_tail[peak_index]) if y_tail.size else None,
            "pulse_input_extreme_distance_ratio": pulse_input_extreme_distance_ratio,
            "pulse_output_extreme_distance_ratio": pulse_output_extreme_distance_ratio,
            "pulse_time_s": pulse_time,
            "input_extreme_time_s": input_extreme_time,
            "output_extreme_time_s": output_extreme_time,
            "pulse_to_input_extreme_time_delta_s": pulse_to_input_extreme_time_delta,
            "pulse_to_output_extreme_time_delta_s": pulse_to_output_extreme_time_delta,
            "input_period_estimate_s": period_estimate,
            "pulse_to_input_extreme_period_fraction": pulse_to_input_extreme_period_fraction,
            "pulse_to_output_extreme_period_fraction": pulse_to_output_extreme_period_fraction,
            "timing_ok": diode_pulse_timing_ok,
            "ok": diode_pulse_ok,
        }
    cap_current_check: dict[str, Any] = {}
    cap_current_ok = True
    if ca is not None:
        c_tail = ca[tail_start:]
        c_abs = np.abs(c_tail)
        c_abs_peak = float(np.nanmax(c_abs))
        c_mean = float(np.nanmean(c_tail))
        cap_current_ok = c_abs_peak > 1e-8 and abs(c_mean) < 0.20 * c_abs_peak
        cap_current_check = {
            "device": coupling_cap,
            "trace": f"I({coupling_cap})",
            "tail_abs_peak": c_abs_peak,
            "tail_mean": c_mean,
            "ok": cap_current_ok,
        }
    base_ok = input_pp > 1.0 and 0.55 <= pp_ratio <= 1.35 and abs(mean_shift) > 0.35 and clamped_ok
    ok = base_ok and cap_voltage_ok and diode_pulse_ok and diode_pulse_timing_ok and cap_current_ok
    return {
        "name": "diode_clamper_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "coupling_capacitor": coupling_cap,
        "clamp_diode": clamp_diode,
        "polarity": polarity,
        "input_min": input_min,
        "input_max": input_max,
        "output_min": output_min,
        "output_max": output_max,
        "input_mean": input_mean,
        "output_mean": output_mean,
        "mean_shift": mean_shift,
        "input_pp": input_pp,
        "output_pp": output_pp,
        "output_to_input_pp_ratio": pp_ratio,
        "clamped_extreme": clamped_extreme,
        "coupling_capacitor_voltage_mean": cap_voltage_mean,
        "coupling_capacitor_abs_voltage_mean": cap_voltage_abs_mean,
        "coupling_capacitor_abs_voltage_p05": cap_voltage_abs_p05,
        "coupling_capacitor_abs_voltage_p95": cap_voltage_abs_p95,
        "coupling_capacitor_voltage_to_input_peak_ratio": cap_voltage_to_input_peak_ratio,
        "coupling_capacitor_flatness_ratio": cap_voltage_flatness_ratio,
        "clamp_diode_current_pulse": diode_pulse,
        "coupling_capacitor_current_check": cap_current_check,
        "base_output_ok": base_ok,
        "coupling_capacitor_voltage_ok": cap_voltage_ok,
        "clamp_diode_current_pulse_ok": diode_pulse_ok,
        "clamp_diode_current_timing_ok": diode_pulse_timing_ok,
        "coupling_capacitor_current_ok": cap_current_ok,
        "expected": "clamper should shift output DC baseline while pinning one waveform extreme, holding a stored coupling-capacitor offset, and conducting the clamp diode only in short recharge pulses at the clamped waveform extreme",
    }


def _zener_follower_regulation_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    if not isinstance(roles, dict):
        roles = {}
    reference_feed_name = ""
    zener_name = ""
    pass_name = ""
    load_name = ""
    for name, role in roles.items():
        text = str(role).lower()
        if not reference_feed_name and "base-reference feed resistor" in text:
            reference_feed_name = str(name)
        elif not zener_name and "zener reference" in text:
            zener_name = str(name)
        elif not pass_name and "series pass emitter follower" in text:
            pass_name = str(name)
        elif not load_name and "regulated load current path" in text:
            load_name = str(name)
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "zener_follower_regulation", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    z_current = _trace(waveform, f"I({zener_name})") if zener_name else None
    pass_trace_name, pass_current = _first_available_trace(
        waveform,
        [f"Ic({pass_name})", f"I({pass_name})"] if pass_name else [],
    )
    if zener_name and z_current is None:
        return {"name": "zener_follower_regulation", "ok": False, "reason": f"missing I({zener_name})"}
    if pass_name and pass_current is None:
        return {"name": "zener_follower_regulation", "ok": False, "reason": f"missing Ic({pass_name})"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "zener_follower_regulation", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    za = np.real(np.asarray(z_current)).astype(float) if z_current is not None else None
    pa = np.real(np.asarray(pass_current)).astype(float) if pass_current is not None else None
    n = min(
        xa.size,
        ya.size,
        za.size if za is not None else xa.size,
        pa.size if pa is not None else xa.size,
    )
    if n < 16:
        return {"name": "zener_follower_regulation", "ok": False, "reason": "too few waveform points"}
    xa = xa[:n]
    ya = ya[:n]
    if za is not None:
        za = za[:n]
    if pa is not None:
        pa = pa[:n]
    base_name = ""
    for item in explanation.get("components", []):
        if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3:
            base_name = str(item.get("nodes", ["", "", ""])[1])
            break
    base = _trace_for_node(waveform, base_name) if base_name else None
    if base is not None:
        ba = np.real(np.asarray(base)).astype(float)[:n]
        finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ba)
    else:
        finite = np.isfinite(xa) & np.isfinite(ya)
        ba = None
    if za is not None:
        finite &= np.isfinite(za)
    if pa is not None:
        finite &= np.isfinite(pa)
    xa = xa[finite]
    ya = ya[finite]
    if ba is not None:
        ba = ba[finite]
    if za is not None:
        za = za[finite]
    if pa is not None:
        pa = pa[finite]
    if xa.size < 16:
        return {"name": "zener_follower_regulation", "ok": False, "reason": "too few finite waveform points"}
    tail_start = max(0, int(0.75 * xa.size))
    x_tail = xa[tail_start:]
    y_tail = ya[tail_start:]
    input_tail_span = float(np.nanmax(x_tail) - np.nanmin(x_tail))
    output_tail_span = float(np.nanmax(y_tail) - np.nanmin(y_tail))
    input_tail_mean = float(np.nanmean(x_tail))
    output_tail_mean = float(np.nanmean(y_tail))
    span_ratio = output_tail_span / max(input_tail_span, 1e-24)
    headroom_ok = input_tail_mean > output_tail_mean + 1.0
    follower_drop: float | None = None
    follower_drop_ok = True
    base_tail_mean: float | None = None
    if ba is not None and ba.size >= xa.size:
        b_tail = ba[tail_start:]
        base_tail_mean = float(np.nanmean(b_tail))
        follower_drop = base_tail_mean - output_tail_mean
        follower_drop_ok = 0.35 <= follower_drop <= 1.1
    voltage_ok = headroom_ok and span_ratio < 0.35 and output_tail_mean > 1.0 and follower_drop_ok
    component_by_name = {
        str(item.get("name", "")): item
        for item in explanation.get("components", [])
        if isinstance(item, dict)
    }

    def _component_resistance(name: str) -> float | None:
        item = component_by_name.get(name)
        if not item:
            return None
        value = item.get("numeric_value")
        if isinstance(value, (int, float)) and float(value) > 0.0:
            return float(value)
        parsed = _parse_numeric_value(str(item.get("value", "")))
        return float(parsed) if parsed and parsed > 0.0 else None

    reference_resistance = _component_resistance(reference_feed_name)
    load_resistance = _component_resistance(load_name)
    current_separation: dict[str, Any] = {}
    current_separation_ok = True
    if za is not None and pa is not None and reference_resistance and load_resistance and base_tail_mean is not None:
        b_tail = ba[tail_start:] if ba is not None else np.full_like(y_tail, base_tail_mean)
        z_tail = za[tail_start:]
        p_tail = pa[tail_start:]
        reference_current = (x_tail - b_tail) / reference_resistance
        load_current = y_tail / load_resistance
        zener_current = np.abs(z_tail)
        pass_current_abs = np.abs(p_tail)
        reference_current_mean = float(np.nanmean(reference_current))
        load_current_mean = float(np.nanmean(load_current))
        zener_current_mean = float(np.nanmean(zener_current))
        pass_current_mean = float(np.nanmean(pass_current_abs))
        base_current_estimate = reference_current - zener_current
        base_current_mean = float(np.nanmean(base_current_estimate))
        pass_to_load_ratio = pass_current_mean / max(load_current_mean, 1e-24)
        pass_to_zener_ratio = pass_current_mean / max(zener_current_mean, 1e-24)
        base_fraction_of_reference = base_current_mean / max(reference_current_mean, 1e-24)
        current_separation_ok = (
            reference_current_mean > zener_current_mean > 1e-5
            and load_current_mean > zener_current_mean
            and 0.70 <= pass_to_load_ratio <= 1.20
            and pass_to_zener_ratio > 2.0
            and -0.05 <= base_fraction_of_reference <= 0.25
        )
        current_separation = {
            "reference_feed_resistor": reference_feed_name,
            "load_resistor": load_name,
            "zener": zener_name,
            "pass_transistor": pass_name,
            "pass_current_trace": pass_trace_name,
            "reference_resistance_ohm": reference_resistance,
            "load_resistance_ohm": load_resistance,
            "reference_current_tail_mean": reference_current_mean,
            "load_current_tail_mean": load_current_mean,
            "zener_current_tail_mean": zener_current_mean,
            "pass_current_tail_mean": pass_current_mean,
            "estimated_base_current_tail_mean": base_current_mean,
            "pass_to_load_current_ratio": pass_to_load_ratio,
            "pass_to_zener_current_ratio": pass_to_zener_ratio,
            "estimated_base_fraction_of_reference": base_fraction_of_reference,
            "ok": current_separation_ok,
        }
    ok = voltage_ok and current_separation_ok
    report: dict[str, Any] = {
        "name": "zener_follower_regulation",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "input_tail_mean": input_tail_mean,
        "output_tail_mean": output_tail_mean,
        "input_tail_span": input_tail_span,
        "output_tail_span": output_tail_span,
        "output_to_input_tail_span_ratio": span_ratio,
        "current_separation": current_separation,
        "voltage_ok": voltage_ok,
        "current_separation_ok": current_separation_ok,
        "expected": "emitter output should clamp below the Zener/base reference while the pass transistor carries load current and the Zener branch carries only reference current",
    }
    if base_tail_mean is not None:
        report["base_trace"] = f"V({base_name})"
        report["base_tail_mean"] = base_tail_mean
    if follower_drop is not None:
        report["base_minus_output_tail_mean"] = follower_drop
    return report


def _differential_pair_shape_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any]:
    devices = [
        item for item in explanation.get("components", [])
        if item.get("kind") in {"bjt", "mosfet"} and len(item.get("nodes", [])) >= 3
    ]
    if len(devices) < 2:
        return {"name": "differential_pair_shape", "ok": False, "reason": "expected two BJT/MOS devices"}
    left = devices[0]
    right = devices[1]
    left_nodes = left.get("nodes", [])
    right_nodes = right.get("nodes", [])
    left_out = str(left_nodes[0])
    right_out = str(right_nodes[0])
    left_in = str(left_nodes[1])
    right_in = str(right_nodes[1])
    v_left = _trace_for_node(waveform, left_out)
    v_right = _trace_for_node(waveform, right_out)
    if v_left is None or v_right is None:
        return {
            "name": "differential_pair_shape",
            "ok": False,
            "reason": f"missing V({left_out}) or V({right_out})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "differential_pair_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    vl = np.real(np.asarray(v_left)).astype(float)
    vr = np.real(np.asarray(v_right)).astype(float)
    n_out = min(vl.size, vr.size)
    if n_out < 8:
        return {"name": "differential_pair_shape", "ok": False, "reason": "too few output samples"}
    vl = vl[:n_out]
    vr = vr[:n_out]
    finite_out = np.isfinite(vl) & np.isfinite(vr)
    vl = vl[finite_out]
    vr = vr[finite_out]
    if vl.size < 8:
        return {"name": "differential_pair_shape", "ok": False, "reason": "too few finite output samples"}
    corr = _correlation(vl, vr)
    output_diff = vl - vr
    output_cm = 0.5 * (vl + vr)
    output_diff_pp = float(np.nanmax(output_diff) - np.nanmin(output_diff))
    output_cm_pp = float(np.nanmax(output_cm) - np.nanmin(output_cm))
    input_detail: dict[str, Any] = {}
    common_mode_drive = False
    v_left_in = _trace_for_node(waveform, left_in)
    v_right_in = _trace_for_node(waveform, right_in)
    if v_left_in is not None and v_right_in is not None:
        li = np.real(np.asarray(v_left_in)).astype(float)
        ri = np.real(np.asarray(v_right_in)).astype(float)
        n_in = min(li.size, ri.size)
        if n_in >= 8:
            li = li[:n_in]
            ri = ri[:n_in]
            finite_in = np.isfinite(li) & np.isfinite(ri)
            li = li[finite_in]
            ri = ri[finite_in]
            if li.size >= 8:
                input_diff = li - ri
                input_cm = 0.5 * (li + ri)
                input_diff_pp = float(np.nanmax(input_diff) - np.nanmin(input_diff))
                input_cm_pp = float(np.nanmax(input_cm) - np.nanmin(input_cm))
                common_mode_drive = input_cm_pp > 1e-6 and input_diff_pp <= max(1e-6, 0.05 * input_cm_pp)
                input_detail = {
                    "left_input_trace": f"V({left_in})",
                    "right_input_trace": f"V({right_in})",
                    "input_differential_peak_to_peak_v": input_diff_pp,
                    "input_common_mode_peak_to_peak_v": input_cm_pp,
                    "drive_classification": "common_mode" if common_mode_drive else "differential",
                }
    current_detail: dict[str, Any] = {}
    current_ok = True
    current_balance_ok = True
    left_name = str(left.get("name", ""))
    right_name = str(right.get("name", ""))
    prefix = "Ic" if left.get("kind") == "bjt" else "Id"
    left_trace, i_left = _first_available_trace(waveform, [f"{prefix}({left_name})", f"I({left_name})"])
    right_trace, i_right = _first_available_trace(waveform, [f"{prefix}({right_name})", f"I({right_name})"])
    if i_left is not None and i_right is not None:
        try:
            left_i = np.abs(np.real(np.asarray(i_left)).astype(float))
            right_i = np.abs(np.real(np.asarray(i_right)).astype(float))
            n = min(left_i.size, right_i.size)
            left_i = left_i[:n]
            right_i = right_i[:n]
            finite_mask = np.isfinite(left_i) & np.isfinite(right_i)
            left_i = left_i[finite_mask]
            right_i = right_i[finite_mask]
            if left_i.size >= 8:
                tail_sum = left_i + right_i
                tail_mean = float(np.nanmean(tail_sum))
                tail_pp = float(np.nanmax(tail_sum) - np.nanmin(tail_sum))
                relative_tail_pp = tail_pp / max(abs(tail_mean), 1e-24)
                current_ok = relative_tail_pp <= 0.15
                current_diff = left_i - right_i
                current_diff_median_fraction = float(np.nanmedian(np.abs(current_diff)) / max(abs(tail_mean), 1e-24))
                current_diff_pp_fraction = float((np.nanmax(current_diff) - np.nanmin(current_diff)) / max(abs(tail_mean), 1e-24))
                current_balance_ok = current_diff_median_fraction <= 0.10 and current_diff_pp_fraction <= 0.10
                current_detail = {
                    "left_current_trace": left_trace,
                    "right_current_trace": right_trace,
                    "tail_current_mean": tail_mean,
                    "tail_current_peak_to_peak_fraction": relative_tail_pp,
                    "left_minus_right_current_median_abs_fraction": current_diff_median_fraction,
                    "left_minus_right_current_peak_to_peak_fraction": current_diff_pp_fraction,
                }
        except Exception as exc:
            current_ok = False
            current_balance_ok = False
            current_detail = {"current_check_error": f"{type(exc).__name__}: {exc}"}
    roles = explanation.get("component_roles", {})
    active_load_ref_name = ""
    active_load_out_name = ""
    if isinstance(roles, dict):
        for name, role in roles.items():
            role_text = str(role).lower()
            if "active-load" not in role_text:
                continue
            if "reference side" in role_text or "diode-connected" in role_text:
                active_load_ref_name = str(name)
            elif "output device" in role_text:
                active_load_out_name = str(name)
    if active_load_ref_name and active_load_out_name and not common_mode_drive:
        output_node = str(explanation.get("primary_output_node", "") or right_out)
        output_trace = _trace_for_node(waveform, output_node)
        if output_trace is None:
            return {
                "name": "differential_pair_active_load_single_ended",
                "ok": False,
                "reason": f"missing V({output_node})",
            }
        out_arr = np.real(np.asarray(output_trace)).astype(float)
        out_n = min(out_arr.size, vl.size)
        out_arr = out_arr[:out_n]
        finite_out2 = np.isfinite(out_arr)
        out_arr = out_arr[finite_out2]
        if out_arr.size < 8:
            return {
                "name": "differential_pair_active_load_single_ended",
                "ok": False,
                "reason": "too few finite single-ended output samples",
            }
        single_output_pp = float(np.nanmax(out_arr) - np.nanmin(out_arr))
        output_to_input_corr = None
        single_ended_gain_v_per_v = None
        input_diff_pp = float(input_detail.get("input_differential_peak_to_peak_v", 0.0) or 0.0)
        current_steering_detail: dict[str, Any] = {}
        current_steering_ok = False
        if v_left_in is not None and v_right_in is not None:
            li = np.real(np.asarray(v_left_in)).astype(float)
            ri = np.real(np.asarray(v_right_in)).astype(float)
            n_in_out = min(li.size, ri.size, out_arr.size)
            li = li[:n_in_out]
            ri = ri[:n_in_out]
            out_for_corr = out_arr[:n_in_out]
            finite_corr = np.isfinite(li) & np.isfinite(ri) & np.isfinite(out_for_corr)
            li = li[finite_corr]
            ri = ri[finite_corr]
            out_for_corr = out_for_corr[finite_corr]
            if li.size >= 8:
                input_diff_for_corr = li - ri
                output_to_input_corr = _correlation(input_diff_for_corr, out_for_corr)
                local_input_diff_pp = float(np.nanmax(input_diff_for_corr) - np.nanmin(input_diff_for_corr))
                if local_input_diff_pp > 1e-12:
                    input_diff_pp = local_input_diff_pp
                    single_ended_gain_v_per_v = single_output_pp / local_input_diff_pp
        if i_left is not None and i_right is not None and v_left_in is not None and v_right_in is not None:
            left_i = np.abs(np.real(np.asarray(i_left)).astype(float))
            right_i = np.abs(np.real(np.asarray(i_right)).astype(float))
            li = np.real(np.asarray(v_left_in)).astype(float)
            ri = np.real(np.asarray(v_right_in)).astype(float)
            n_steer = min(left_i.size, right_i.size, li.size, ri.size, out_arr.size)
            left_i = left_i[:n_steer]
            right_i = right_i[:n_steer]
            li = li[:n_steer]
            ri = ri[:n_steer]
            out_for_steer = out_arr[:n_steer]
            finite_steer = (
                np.isfinite(left_i)
                & np.isfinite(right_i)
                & np.isfinite(li)
                & np.isfinite(ri)
                & np.isfinite(out_for_steer)
            )
            left_i = left_i[finite_steer]
            right_i = right_i[finite_steer]
            li = li[finite_steer]
            ri = ri[finite_steer]
            out_for_steer = out_for_steer[finite_steer]
            if left_i.size >= 8:
                input_diff_for_steer = li - ri
                pair_current_diff = left_i - right_i
                pair_current_diff_pp = float(np.nanmax(pair_current_diff) - np.nanmin(pair_current_diff))
                tail_mean_for_steer = float(np.nanmean(left_i + right_i))
                pair_current_diff_pp_fraction = pair_current_diff_pp / max(abs(tail_mean_for_steer), 1e-24)
                input_to_pair_current_diff_corr = _correlation(input_diff_for_steer, pair_current_diff)
                output_to_pair_current_diff_corr = _correlation(pair_current_diff, out_for_steer)
                current_steering_ok = (
                    input_to_pair_current_diff_corr is not None
                    and input_to_pair_current_diff_corr >= 0.60
                    and output_to_pair_current_diff_corr is not None
                    and abs(output_to_pair_current_diff_corr) >= 0.60
                    and pair_current_diff_pp_fraction >= 0.003
                )
                current_steering_detail = {
                    "input_pair_current_difference_trace": f"{left_trace} - {right_trace}",
                    "input_pair_current_difference_peak_to_peak_a": pair_current_diff_pp,
                    "input_pair_current_difference_peak_to_peak_fraction": pair_current_diff_pp_fraction,
                    "input_differential_to_pair_current_difference_correlation": input_to_pair_current_diff_corr,
                    "single_ended_output_to_pair_current_difference_correlation": output_to_pair_current_diff_corr,
                    "input_pair_current_steering_ok": current_steering_ok,
                }
        active_prefix = "Ic" if left.get("kind") == "bjt" else "Id"
        ref_load_trace, ref_load_current = _first_available_trace(
            waveform,
            [f"{active_prefix}({active_load_ref_name})", f"I({active_load_ref_name})"],
        )
        out_load_trace, out_load_current = _first_available_trace(
            waveform,
            [f"{active_prefix}({active_load_out_name})", f"I({active_load_out_name})"],
        )
        active_load_detail: dict[str, Any] = {}
        mirror_ok = False
        if ref_load_current is not None and out_load_current is not None:
            ref_i = np.abs(np.real(np.asarray(ref_load_current)).astype(float))
            out_i = np.abs(np.real(np.asarray(out_load_current)).astype(float))
            ni = min(ref_i.size, out_i.size)
            ref_i = ref_i[:ni]
            out_i = out_i[:ni]
            finite_i = np.isfinite(ref_i) & np.isfinite(out_i)
            ref_i = ref_i[finite_i]
            out_i = out_i[finite_i]
            if ref_i.size >= 8:
                start_i = max(0, int(0.20 * ref_i.size))
                ref_level = float(np.nanmedian(ref_i[start_i:]))
                out_level = float(np.nanmedian(out_i[start_i:]))
                mirror_ratio = out_level / max(ref_level, 1e-24)
                mirror_ok = 0.75 <= mirror_ratio <= 1.35
                active_load_detail = {
                    "active_load_reference_current_trace": ref_load_trace,
                    "active_load_output_current_trace": out_load_trace,
                    "active_load_reference_current_median": ref_level,
                    "active_load_output_current_median": out_level,
                    "active_load_output_to_reference_current_ratio": mirror_ratio,
                    "active_load_current_mirror_ok": mirror_ok,
                }
        reference_node_swing_ratio = None
        if left_out != output_node:
            reference_pp = float(np.nanmax(vl) - np.nanmin(vl))
            reference_node_swing_ratio = single_output_pp / max(reference_pp, 1e-24)
        gain_ok = single_ended_gain_v_per_v is not None and single_ended_gain_v_per_v >= 50.0
        corr_ok = output_to_input_corr is not None and abs(output_to_input_corr) >= 0.60
        swing_ok = single_output_pp >= 0.50
        ok = current_ok and mirror_ok and current_steering_ok and gain_ok and corr_ok and swing_ok
        return {
            "name": "differential_pair_active_load_single_ended",
            "ok": ok,
            "single_ended_output_trace": f"V({output_node})",
            "left_reference_collector_trace": f"V({left_out})",
            "right_collector_trace": f"V({right_out})",
            "left_right_output_correlation": corr,
            "single_ended_output_peak_to_peak_v": single_output_pp,
            "input_differential_peak_to_peak_v": input_diff_pp,
            "single_ended_gain_v_per_v": single_ended_gain_v_per_v,
            "output_to_input_differential_correlation": output_to_input_corr,
            "output_to_reference_node_swing_ratio": reference_node_swing_ratio,
            "tail_current_constant_ok": current_ok,
            "input_pair_current_steering_ok": current_steering_ok,
            "gain_ok": gain_ok,
            "correlation_ok": corr_ok,
            "swing_ok": swing_ok,
            "expected": "current-mirror active load should copy the reference-side device current into the output side, so input differential voltage steers input-pair current difference that becomes a large single-ended output swing",
            **input_detail,
            **current_detail,
            **current_steering_detail,
            **active_load_detail,
        }
    if common_mode_drive:
        rejection_limit = max(0.02, 0.15 * float(input_detail.get("input_common_mode_peak_to_peak_v", 0.0)))
        rejection_ok = output_diff_pp <= rejection_limit
        ok = rejection_ok and current_ok and current_balance_ok
        return {
            "name": "differential_pair_common_mode_rejection",
            "ok": ok,
            "left_output_trace": f"V({left_out})",
            "right_output_trace": f"V({right_out})",
            "output_differential_peak_to_peak_v": output_diff_pp,
            "output_common_mode_peak_to_peak_v": output_cm_pp,
            "output_differential_limit_v": rejection_limit,
            "common_mode_rejection_ok": rejection_ok,
            "tail_current_constant_ok": current_ok,
            "left_right_current_balance_ok": current_balance_ok,
            "expected": "common-mode input should produce much smaller differential output than differential drive while tail current remains balanced",
            **input_detail,
            **current_detail,
        }
    ok = corr is not None and corr < -0.5 and current_ok
    return {
        "name": "differential_pair_shape",
        "ok": ok,
        "left_output_trace": f"V({left_out})",
        "right_output_trace": f"V({right_out})",
        "output_correlation": corr,
        "output_differential_peak_to_peak_v": output_diff_pp,
        "output_common_mode_peak_to_peak_v": output_cm_pp,
        "expected": "collector outputs should be anti-phase, with nearly constant summed collector current when current traces are available",
        **input_detail,
        **current_detail,
    }


def _bypass_gain_lift_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any] | None:
    if not _looks_like_frequency_axis(waveform):
        return None
    if not _reading_has_bypass_capacitor(explanation):
        return None
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    stage_input = inp
    roles = explanation.get("component_roles", {})
    if isinstance(roles, dict):
        for node, role in roles.items():
            role_text = str(role).lower()
            if (
                ("base bias node" in role_text or "input/bias node" in role_text)
                and _trace_for_node(waveform, str(node)) is not None
            ):
                stage_input = str(node)
                break
    x = _trace_for_node(waveform, inp)
    stage_x = _trace_for_node(waveform, stage_input)
    if stage_x is not None:
        x = stage_x
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "bypass_gain_lift", "ok": False, "reason": f"missing V({stage_input}) or V({out})"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "bypass_gain_lift", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.asarray(x)
    ya = np.asarray(y)
    n = min(xa.size, ya.size)
    if n < 16:
        return {"name": "bypass_gain_lift", "ok": False, "reason": "too few AC points"}
    xa = xa[:n]
    ya = ya[:n]
    finite = np.isfinite(np.real(xa)) & np.isfinite(np.imag(xa)) & np.isfinite(np.real(ya)) & np.isfinite(np.imag(ya))
    finite &= np.abs(xa) > 1e-18
    ratio = ya[finite] / xa[finite]
    gain = np.abs(ratio)
    gain = gain[np.isfinite(gain)]
    ratio = ratio[np.isfinite(np.abs(ratio))]
    if gain.size < 16:
        return {"name": "bypass_gain_lift", "ok": False, "reason": "too few finite transfer points"}
    k = max(3, int(0.18 * gain.size))
    low = float(np.nanmedian(gain[:k]))
    mid = float(gain[gain.size // 2])
    high = float(np.nanmedian(gain[-k:]))
    peak = float(np.nanmax(gain))
    high_to_low = high / max(low, 1e-18)
    peak_to_low = peak / max(low, 1e-18)
    low_phase = float(np.angle(np.nanmean(ratio[:k]), deg=True))
    mid_phase = float(np.angle(ratio[ratio.size // 2], deg=True))
    high_phase = float(np.angle(np.nanmean(ratio[-k:]), deg=True))
    high_inversion_error = min(abs(high_phase - 180.0), abs(high_phase + 180.0))
    phase_rotation_deg = abs(((high_phase - low_phase + 180.0) % 360.0) - 180.0)
    gain_lift_ok = high_to_low >= 1.8 or peak_to_low >= 2.5
    ok = gain_lift_ok and high_inversion_error <= 25.0
    return {
        "name": "bypass_gain_lift",
        "ok": ok,
        "trace_ratio": f"V({out})/V({stage_input})",
        "external_input_trace": f"V({inp})" if stage_input != inp else None,
        "low_band_gain_abs": low,
        "mid_band_gain_abs": mid,
        "high_band_gain_abs": high,
        "peak_gain_abs": peak,
        "high_to_low_gain_ratio": high_to_low,
        "peak_to_low_gain_ratio": peak_to_low,
        "low_band_phase_deg": low_phase,
        "mid_band_phase_deg": mid_phase,
        "high_band_phase_deg": high_phase,
        "high_band_inversion_error_deg": high_inversion_error,
        "low_to_high_phase_rotation_deg": phase_rotation_deg,
        "expected": "bypass capacitor reduces emitter/source feedback above its corner, increasing stage gain while the high-band stage remains inverting",
    }


def _transistor_output_headroom_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any] | None:
    if _looks_like_frequency_axis(waveform):
        return None
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    if y is None:
        return {"name": "transistor_output_headroom", "ok": False, "reason": f"missing V({out})"}
    components = explanation.get("components", [])
    rail_values = [0.0]
    for component in components:
        if component.get("kind") != "voltage_source":
            continue
        nodes = component.get("nodes", [])
        if not isinstance(nodes, list) or len(nodes) < 2:
            continue
        if not (_is_ground(str(nodes[0])) or _is_ground(str(nodes[1]))):
            continue
        value = _parse_numeric_value(str(component.get("value", "")))
        if value is None or not math.isfinite(value):
            continue
        rail_values.append(value if _is_ground(str(nodes[1])) else -value)
    if len(rail_values) < 2:
        return None
    low_rail = min(rail_values)
    high_rail = max(rail_values)
    span = high_rail - low_rail
    if span <= 1e-9:
        return None
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "transistor_output_headroom", "ok": False, "reason": f"numpy unavailable: {exc}"}
    ya = np.real(np.asarray(y)).astype(float)
    ya = ya[np.isfinite(ya)]
    if ya.size < 16:
        return {"name": "transistor_output_headroom", "ok": False, "reason": "too few finite waveform points"}
    start = max(0, int(0.10 * ya.size))
    ya = ya[start:]
    output_min = float(np.nanmin(ya))
    output_max = float(np.nanmax(ya))
    margin = max(0.03 * span, 0.15)
    lower_hit_fraction = float(np.mean(ya <= low_rail + margin))
    upper_hit_fraction = float(np.mean(ya >= high_rail - margin))
    rail_hit_fraction = max(lower_hit_fraction, upper_hit_fraction)
    robust_pp = float(np.nanpercentile(ya, 95.0) - np.nanpercentile(ya, 5.0))
    ok = rail_hit_fraction <= 0.02
    return {
        "name": "transistor_output_headroom",
        "ok": ok,
        "output_trace": f"V({out})",
        "low_rail_v": low_rail,
        "high_rail_v": high_rail,
        "rail_margin_v": margin,
        "output_min_v": output_min,
        "output_max_v": output_max,
        "lower_rail_hit_fraction": lower_hit_fraction,
        "upper_rail_hit_fraction": upper_hit_fraction,
        "rail_hit_fraction": rail_hit_fraction,
        "output_robust_pp_v": robust_pp,
        "expected": "small-signal transistor gain checks require output headroom; sustained rail contact means clipping/saturation, even if phase is broadly inverted",
    }


def _miller_rolloff_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
) -> dict[str, Any] | None:
    if not _looks_like_frequency_axis(waveform):
        return None
    if not _reading_has_miller_capacitor(explanation):
        return None
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "miller_rolloff", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "miller_rolloff", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.asarray(x)
    ya = np.asarray(y)
    n = min(xa.size, ya.size)
    if n < 16:
        return {"name": "miller_rolloff", "ok": False, "reason": "too few AC points"}
    xa = xa[:n]
    ya = ya[:n]
    finite = np.isfinite(np.real(xa)) & np.isfinite(np.imag(xa)) & np.isfinite(np.real(ya)) & np.isfinite(np.imag(ya))
    finite &= np.abs(xa) > 1e-18
    ratio = ya[finite] / xa[finite]
    gain = np.abs(ratio)
    gain = gain[np.isfinite(gain)]
    ratio = ratio[np.isfinite(np.abs(ratio))]
    if gain.size < 16:
        return {"name": "miller_rolloff", "ok": False, "reason": "too few finite transfer points"}
    k = max(3, int(0.18 * gain.size))
    low = float(np.nanmedian(gain[:k]))
    high = float(np.nanmedian(gain[-k:]))
    peak = float(np.nanmax(gain))
    high_to_low = high / max(low, 1e-18)
    low_phase = float(np.angle(np.nanmean(ratio[:k]), deg=True))
    mid_phase = float(np.angle(ratio[ratio.size // 2], deg=True))
    high_phase = float(np.angle(np.nanmean(ratio[-k:]), deg=True))
    low_inversion_error = min(abs(low_phase - 180.0), abs(low_phase + 180.0))
    high_feedthrough_phase_error = abs(high_phase)
    phase_rotation_deg = abs(((high_phase - low_phase + 180.0) % 360.0) - 180.0)
    ok = (
        high_to_low <= 0.5
        and peak >= low * 0.8
        and low_inversion_error <= 25.0
        and high_feedthrough_phase_error <= 35.0
        and phase_rotation_deg >= 90.0
    )
    return {
        "name": "miller_rolloff",
        "ok": ok,
        "trace_ratio": f"V({out})/V({inp})",
        "low_band_gain_abs": low,
        "high_band_gain_abs": high,
        "peak_gain_abs": peak,
        "high_to_low_gain_ratio": high_to_low,
        "low_band_phase_deg": low_phase,
        "mid_band_phase_deg": mid_phase,
        "high_band_phase_deg": high_phase,
        "low_band_inversion_error_deg": low_inversion_error,
        "high_band_feedthrough_phase_error_deg": high_feedthrough_phase_error,
        "low_to_high_phase_rotation_deg": phase_rotation_deg,
        "expected": "drain-gate capacitance creates high-frequency feedback, reducing common-source gain and rotating phase from inversion toward capacitive feedthrough",
    }


def _reading_has_bypass_capacitor(explanation: dict[str, Any]) -> bool:
    roles = explanation.get("component_roles", {})
    if not isinstance(roles, dict):
        return False
    return any("bypass capacitor" in str(role).lower() for role in roles.values())


def _reading_has_miller_capacitor(explanation: dict[str, Any]) -> bool:
    roles = explanation.get("component_roles", {})
    if not isinstance(roles, dict):
        return False
    return any("miller capacitance" in str(role).lower() for role in roles.values())


def _follower_gain_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "follower_gain_below_unity", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    slope = _linear_slope(x, y)
    if slope is None:
        return {"name": "follower_gain_below_unity", "ok": False, "reason": "gain slope unavailable"}
    return {
        "name": "follower_gain_below_unity",
        "ok": 0.0 < slope < 1.2,
        "trace_ratio": f"V({out})/V({inp})",
        "estimated_gain": slope,
        "expected": "positive follower gain below or near unity",
    }


def _linear_slope(x: Any, y: Any) -> float | None:
    try:
        import numpy as np
    except Exception:
        return None
    xa = np.real(np.asarray(x)).astype(float)
    ya = np.real(np.asarray(y)).astype(float)
    n = min(xa.size, ya.size)
    if n < 8:
        return None
    start = max(0, int(0.1 * n))
    xa = xa[start:n]
    ya = ya[start:n]
    finite = np.isfinite(xa) & np.isfinite(ya)
    xa = xa[finite]
    ya = ya[finite]
    if xa.size < 8:
        return None
    xa = xa - float(np.nanmean(xa))
    ya = ya - float(np.nanmean(ya))
    denom = float(np.dot(xa, xa))
    if denom <= 1e-24:
        return None
    return float(np.dot(xa, ya) / denom)


def _first_component_of_kind(explanation: dict[str, Any], kinds: set[str]) -> str:
    for item in explanation.get("components", []):
        if not isinstance(item, dict):
            continue
        if str(item.get("kind", "")) in kinds and item.get("name"):
            return str(item["name"])
    return ""


def _first_available_trace(waveform: dict[str, Any], candidates: list[str]) -> tuple[str, Any]:
    for name in candidates:
        values = _trace(waveform, name)
        if values is not None:
            return name, values
    return "", None


def _expected_closed_loop_gain(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"closed_loop_gain\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_low_frequency_gain(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"low_frequency_gain\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_high_frequency_gain(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"high_frequency_gain\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_pole_frequency(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"pole_frequency\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*Hz",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_ramp_slope(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"ramp_slope\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*V/s",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_pwl_ramp_slope(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"pwl_ramp_slope\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*V/s",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_pwl_ramp_lag(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"pwl_ramp_lag_voltage\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*V",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_pwl_ramp_highpass_level(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"pwl_ramp_highpass_level\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*V",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_pwm_scalar(explanation: dict[str, Any], name: str, unit: str = "") -> float | None:
    unit_pattern = rf"\s*{re.escape(unit)}" if unit else ""
    pattern = rf"{re.escape(name)}\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?){unit_pattern}"
    for item in explanation.get("dominant_equations", []):
        match = re.search(pattern, str(item))
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_rc_tau(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"rc_tau\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*s",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_loaded_tau(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"loaded_tau\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*s",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_dc_gain(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"dc_gain\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_initial_voltage(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"initial_voltage\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*V",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_current_ramp_slope(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"current_ramp_slope\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*A/s",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_rl_tau(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"rl_tau\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*s",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_final_current(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"final_current\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*A",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _expected_initial_current(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"initial_current\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*A",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _correlation(x: Any, y: Any) -> float | None:
    try:
        import numpy as np
    except Exception:
        return None
    xa = np.asarray(x)
    ya = np.asarray(y)
    n = min(xa.size, ya.size)
    if n < 3:
        return None
    xa = np.real(xa[:n]).astype(float)
    ya = np.real(ya[:n]).astype(float)
    start = max(0, int(0.1 * n))
    xa = xa[start:] - np.nanmean(xa[start:])
    ya = ya[start:] - np.nanmean(ya[start:])
    if np.nanstd(xa) <= 1e-15 or np.nanstd(ya) <= 1e-15:
        return None
    return float(np.corrcoef(xa, ya)[0, 1])


def _settling_shape_check(explanation: dict[str, Any], waveform: dict[str, Any], highpass: bool = False) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    if y is None:
        return {"name": "settling_shape", "ok": False, "reason": f"missing V({out})"}
    if highpass:
        if str(explanation.get("recognized_topology", "")) == "rc_highpass" and _expected_rc_tau(explanation) is not None:
            return _rc_highpass_step_return_check(explanation, waveform)
        return _highpass_return_check(y, out)
    if str(explanation.get("recognized_topology", "")) == "loaded_rc_lowpass" and _expected_loaded_tau(explanation) is not None:
        return _loaded_rc_lowpass_step_response_check(explanation, waveform)
    if str(explanation.get("recognized_topology", "")) == "rc_lowpass" and _expected_rc_tau(explanation) is not None:
        return _rc_lowpass_step_response_check(explanation, waveform)
    return _monotonic_settling_check(y, out)


def _pwl_ramp_rc_lowpass_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    vin = _trace_for_node(waveform, inp)
    vout = _trace_for_node(waveform, out)
    time_axis = waveform.get("x")
    if vin is None or vout is None or time_axis is None:
        return {"name": "pwl_ramp_rc_lowpass_tracking", "ok": False, "reason": f"missing time axis, V({inp}), or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "pwl_ramp_rc_lowpass_tracking", "ok": False, "reason": "transient time-axis waveform required"}
    expected_slope = _expected_pwl_ramp_slope(explanation)
    expected_lag = _expected_pwl_ramp_lag(explanation)
    tau = _expected_rc_tau(explanation)
    if expected_slope is None or expected_lag is None or tau is None or tau <= 0.0:
        return {"name": "pwl_ramp_rc_lowpass_tracking", "ok": False, "reason": "missing PWL slope, lag, or rc_tau equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "pwl_ramp_rc_lowpass_tracking", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(time_axis, dtype=float)
    in_v = np.real(np.asarray(vin)).astype(float)
    out_v = np.real(np.asarray(vout)).astype(float)
    n = min(time.size, in_v.size, out_v.size)
    if n < 32:
        return {"name": "pwl_ramp_rc_lowpass_tracking", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    in_v = in_v[:n]
    out_v = out_v[:n]
    finite = np.isfinite(time) & np.isfinite(in_v) & np.isfinite(out_v)
    time = time[finite]
    in_v = in_v[finite]
    out_v = out_v[finite]
    if time.size < 32:
        return {"name": "pwl_ramp_rc_lowpass_tracking", "ok": False, "reason": "too few finite points"}
    span = float(np.nanmax(in_v) - np.nanmin(in_v))
    if span <= 1e-12:
        return {"name": "pwl_ramp_rc_lowpass_tracking", "ok": False, "reason": "input PWL ramp span is too small"}
    if expected_slope >= 0.0:
        progress = (in_v - float(np.nanmin(in_v))) / span
    else:
        progress = (float(np.nanmax(in_v)) - in_v) / span
    moved = np.flatnonzero(progress > 0.02)
    ramp_start = float(time[moved[0]]) if moved.size else float(time[0])
    mask = (progress >= 0.35) & (progress <= 0.85) & (time >= ramp_start + 3.0 * tau)
    if int(np.count_nonzero(mask)) < 16:
        mask = (progress >= 0.4) & (progress <= 0.8)
    if int(np.count_nonzero(mask)) < 16:
        return {"name": "pwl_ramp_rc_lowpass_tracking", "ok": False, "reason": "could not isolate a steady PWL ramp window"}
    fit_t = time[mask]
    fit_in = in_v[mask]
    fit_out = out_v[mask]
    in_coeff = np.polyfit(fit_t, fit_in, 1)
    out_coeff = np.polyfit(fit_t, fit_out, 1)
    input_slope = float(in_coeff[0])
    output_slope = float(out_coeff[0])
    lag_values = fit_in - fit_out
    measured_lag = float(np.nanmedian(lag_values))
    slope_error = abs(output_slope - expected_slope) / max(abs(expected_slope), 1e-15)
    input_slope_error = abs(input_slope - expected_slope) / max(abs(expected_slope), 1e-15)
    lag_error = abs(measured_lag - expected_lag) / max(abs(expected_lag), 1e-15)
    diffs = np.diff(fit_out)
    direction = 1.0 if expected_slope >= 0.0 else -1.0
    active = np.abs(diffs) > max(abs(expected_slope) * float(np.nanmedian(np.diff(fit_t))) * 1e-3, 1e-12)
    monotonic_fraction = 1.0
    if int(np.count_nonzero(active)):
        monotonic_fraction = float(np.count_nonzero(direction * diffs[active] >= 0.0) / np.count_nonzero(active))
    ok = (
        input_slope_error <= 0.04
        and slope_error <= 0.08
        and lag_error <= 0.12
        and monotonic_fraction >= 0.98
    )
    return {
        "name": "pwl_ramp_rc_lowpass_tracking",
        "ok": ok,
        "trace_ratio": f"V({out}) tracking V({inp})",
        "expected_tau_s": tau,
        "expected_input_slope_v_per_s": expected_slope,
        "fitted_input_slope_v_per_s": input_slope,
        "fitted_output_slope_v_per_s": output_slope,
        "input_slope_relative_error": input_slope_error,
        "output_slope_relative_error": slope_error,
        "expected_lag_v": expected_lag,
        "measured_lag_v": measured_lag,
        "lag_relative_error": lag_error,
        "monotonic_fraction": monotonic_fraction,
        "fit_window_start_s": float(fit_t[0]),
        "fit_window_end_s": float(fit_t[-1]),
        "expected": "PWL-ramp RC low-pass should track the ramp with the same slope and a steady signed lag of slope*tau",
    }


def _pwl_ramp_rc_highpass_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    vin = _trace_for_node(waveform, inp)
    vout = _trace_for_node(waveform, out)
    time_axis = waveform.get("x")
    if vin is None or vout is None or time_axis is None:
        return {"name": "pwl_ramp_rc_highpass_plateau", "ok": False, "reason": f"missing time axis, V({inp}), or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "pwl_ramp_rc_highpass_plateau", "ok": False, "reason": "transient time-axis waveform required"}
    expected_slope = _expected_pwl_ramp_slope(explanation)
    expected_level = _expected_pwl_ramp_highpass_level(explanation)
    tau = _expected_rc_tau(explanation)
    if expected_slope is None or expected_level is None or tau is None or tau <= 0.0:
        return {"name": "pwl_ramp_rc_highpass_plateau", "ok": False, "reason": "missing PWL slope, high-pass level, or rc_tau equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "pwl_ramp_rc_highpass_plateau", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(time_axis, dtype=float)
    in_v = np.real(np.asarray(vin)).astype(float)
    out_v = np.real(np.asarray(vout)).astype(float)
    n = min(time.size, in_v.size, out_v.size)
    if n < 32:
        return {"name": "pwl_ramp_rc_highpass_plateau", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    in_v = in_v[:n]
    out_v = out_v[:n]
    finite = np.isfinite(time) & np.isfinite(in_v) & np.isfinite(out_v)
    time = time[finite]
    in_v = in_v[finite]
    out_v = out_v[finite]
    if time.size < 32:
        return {"name": "pwl_ramp_rc_highpass_plateau", "ok": False, "reason": "too few finite points"}
    span = float(np.nanmax(in_v) - np.nanmin(in_v))
    if span <= 1e-12:
        return {"name": "pwl_ramp_rc_highpass_plateau", "ok": False, "reason": "input PWL ramp span is too small"}
    if expected_slope >= 0.0:
        progress = (in_v - float(np.nanmin(in_v))) / span
    else:
        progress = (float(np.nanmax(in_v)) - in_v) / span
    moved = np.flatnonzero(progress > 0.02)
    ramp_start = float(time[moved[0]]) if moved.size else float(time[0])
    mask = (progress >= 0.35) & (progress <= 0.85) & (time >= ramp_start + 3.0 * tau)
    if int(np.count_nonzero(mask)) < 16:
        mask = (progress >= 0.4) & (progress <= 0.8)
    if int(np.count_nonzero(mask)) < 16:
        return {"name": "pwl_ramp_rc_highpass_plateau", "ok": False, "reason": "could not isolate a steady PWL ramp window"}
    fit_t = time[mask]
    fit_in = in_v[mask]
    fit_out = out_v[mask]
    in_coeff = np.polyfit(fit_t, fit_in, 1)
    out_coeff = np.polyfit(fit_t, fit_out, 1)
    input_slope = float(in_coeff[0])
    output_slope = float(out_coeff[0])
    measured_level = float(np.nanmedian(fit_out))
    input_slope_error = abs(input_slope - expected_slope) / max(abs(expected_slope), 1e-15)
    output_slope_ratio = abs(output_slope) / max(abs(expected_slope), 1e-15)
    level_error = abs(measured_level - expected_level) / max(abs(expected_level), 1e-15)
    level_spread = float(np.nanpercentile(fit_out, 95) - np.nanpercentile(fit_out, 5))
    normalized_spread = level_spread / max(abs(expected_level), 1e-15)
    tail_n = max(8, int(0.12 * out_v.size))
    tail_reference = float(np.nanmedian(out_v[-tail_n:]))
    tail_ratio = abs(tail_reference) / max(abs(expected_level), 1e-15)
    ok = (
        input_slope_error <= 0.04
        and output_slope_ratio <= 0.03
        and level_error <= 0.12
        and normalized_spread <= 0.12
        and tail_ratio <= 0.15
    )
    return {
        "name": "pwl_ramp_rc_highpass_plateau",
        "ok": ok,
        "trace": f"V({out})",
        "input_trace": f"V({inp})",
        "expected_tau_s": tau,
        "expected_input_slope_v_per_s": expected_slope,
        "fitted_input_slope_v_per_s": input_slope,
        "input_slope_relative_error": input_slope_error,
        "fitted_output_slope_v_per_s": output_slope,
        "output_slope_to_input_slope_ratio": output_slope_ratio,
        "expected_plateau_v": expected_level,
        "measured_plateau_v": measured_level,
        "plateau_relative_error": level_error,
        "normalized_plateau_spread": normalized_spread,
        "tail_reference_v": tail_reference,
        "tail_to_plateau_ratio": tail_ratio,
        "fit_window_start_s": float(fit_t[0]),
        "fit_window_end_s": float(fit_t[-1]),
        "expected": "PWL-ramp RC high-pass should make a near-constant plateau of slope*tau during the ramp and return to reference after the ramp",
    }


def _sine_rc_lowpass_phase_lag_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    vin = _trace_for_node(waveform, inp)
    vout = _trace_for_node(waveform, out)
    time_axis = waveform.get("x")
    if vin is None or vout is None or time_axis is None:
        return {"name": "sine_rc_lowpass_phase_lag", "ok": False, "reason": f"missing time axis, V({inp}), or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "sine_rc_lowpass_phase_lag", "ok": False, "reason": "transient time-axis waveform required"}
    frequency = _expected_pwm_scalar(explanation, "sine_frequency", "Hz")
    expected_gain = _expected_pwm_scalar(explanation, "sine_rc_gain")
    expected_phase = _expected_pwm_scalar(explanation, "sine_phase_lag_deg")
    expected_output_offset = _expected_pwm_scalar(explanation, "sine_output_dc_offset", "V")
    tau = _expected_rc_tau(explanation)
    if (
        frequency is None
        or frequency <= 0.0
        or expected_gain is None
        or expected_phase is None
        or expected_output_offset is None
        or tau is None
        or tau <= 0.0
    ):
        return {"name": "sine_rc_lowpass_phase_lag", "ok": False, "reason": "missing sine frequency, gain, phase, dc offset, or rc_tau equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "sine_rc_lowpass_phase_lag", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(time_axis, dtype=float)
    in_v = np.real(np.asarray(vin)).astype(float)
    out_v = np.real(np.asarray(vout)).astype(float)
    n = min(time.size, in_v.size, out_v.size)
    if n < 64:
        return {"name": "sine_rc_lowpass_phase_lag", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    in_v = in_v[:n]
    out_v = out_v[:n]
    finite = np.isfinite(time) & np.isfinite(in_v) & np.isfinite(out_v)
    time = time[finite]
    in_v = in_v[finite]
    out_v = out_v[finite]
    if time.size < 64:
        return {"name": "sine_rc_lowpass_phase_lag", "ok": False, "reason": "too few finite points"}
    period = 1.0 / frequency
    duration = float(time[-1] - time[0])
    steady_start = max(float(time[0] + 5.0 * tau), float(time[-1] - max(3.0 * period, 0.35 * duration)))
    mask = time >= steady_start
    if int(np.count_nonzero(mask)) < 64:
        mask = np.arange(time.size) >= int(0.5 * time.size)
    fit_t = time[mask]
    fit_in = in_v[mask]
    fit_out = out_v[mask]
    if fit_t.size < 64:
        return {"name": "sine_rc_lowpass_phase_lag", "ok": False, "reason": "too few steady-state samples"}
    omega = 2.0 * math.pi * frequency

    def fit_sinusoid(values: Any) -> tuple[float, float, float]:
        design = np.column_stack([
            np.sin(omega * fit_t),
            np.cos(omega * fit_t),
            np.ones_like(fit_t),
        ])
        coeff, *_ = np.linalg.lstsq(design, np.asarray(values, dtype=float), rcond=None)
        sin_coeff, cos_coeff, offset = [float(x) for x in coeff]
        amplitude = math.hypot(sin_coeff, cos_coeff)
        phase_deg = math.degrees(math.atan2(cos_coeff, sin_coeff))
        return amplitude, phase_deg, offset

    input_amp, input_phase, input_offset = fit_sinusoid(fit_in)
    output_amp, output_phase, output_offset = fit_sinusoid(fit_out)
    if input_amp <= 1e-15:
        return {"name": "sine_rc_lowpass_phase_lag", "ok": False, "reason": "input sine amplitude is too small"}
    measured_gain = output_amp / input_amp
    measured_phase = ((output_phase - input_phase + 180.0) % 360.0) - 180.0
    gain_relative_error = abs(measured_gain - expected_gain) / max(abs(expected_gain), 1e-15)
    phase_abs_error = abs(((measured_phase - expected_phase + 180.0) % 360.0) - 180.0)
    output_offset_abs_error = abs(output_offset - expected_output_offset)
    output_offset_limit = max(0.03 * input_amp, 0.02)
    ok = (
        gain_relative_error <= 0.08
        and phase_abs_error <= 8.0
        and measured_phase < 0.0
        and output_offset_abs_error <= output_offset_limit
    )
    return {
        "name": "sine_rc_lowpass_phase_lag",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "expected_tau_s": tau,
        "frequency_hz": frequency,
        "expected_gain": expected_gain,
        "measured_gain": measured_gain,
        "gain_relative_error": gain_relative_error,
        "expected_phase_deg": expected_phase,
        "measured_phase_deg": measured_phase,
        "phase_abs_error_deg": phase_abs_error,
        "expected_output_offset_v": expected_output_offset,
        "output_offset_abs_error_v": output_offset_abs_error,
        "output_offset_limit_v": output_offset_limit,
        "input_amplitude_v": input_amp,
        "output_amplitude_v": output_amp,
        "input_offset_v": input_offset,
        "output_offset_v": output_offset,
        "fit_window_start_s": float(fit_t[0]),
        "fit_window_end_s": float(fit_t[-1]),
        "expected": "SINE RC low-pass transient should show the same gain and phase lag as 1/(1+j*omega*R*C) after startup settles",
    }


def _sine_rc_highpass_phase_lead_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    vin = _trace_for_node(waveform, inp)
    vout = _trace_for_node(waveform, out)
    time_axis = waveform.get("x")
    if vin is None or vout is None or time_axis is None:
        return {"name": "sine_rc_highpass_phase_lead", "ok": False, "reason": f"missing time axis, V({inp}), or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "sine_rc_highpass_phase_lead", "ok": False, "reason": "transient time-axis waveform required"}
    frequency = _expected_pwm_scalar(explanation, "sine_frequency", "Hz")
    expected_gain = _expected_pwm_scalar(explanation, "sine_rc_highpass_gain")
    expected_phase = _expected_pwm_scalar(explanation, "sine_phase_lead_deg")
    expected_output_offset = _expected_pwm_scalar(explanation, "sine_output_dc_offset", "V")
    tau = _expected_rc_tau(explanation)
    if (
        frequency is None
        or frequency <= 0.0
        or expected_gain is None
        or expected_phase is None
        or expected_output_offset is None
        or tau is None
        or tau <= 0.0
    ):
        return {"name": "sine_rc_highpass_phase_lead", "ok": False, "reason": "missing sine frequency, high-pass gain, phase, dc offset, or rc_tau equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "sine_rc_highpass_phase_lead", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(time_axis, dtype=float)
    in_v = np.real(np.asarray(vin)).astype(float)
    out_v = np.real(np.asarray(vout)).astype(float)
    n = min(time.size, in_v.size, out_v.size)
    if n < 64:
        return {"name": "sine_rc_highpass_phase_lead", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    in_v = in_v[:n]
    out_v = out_v[:n]
    finite = np.isfinite(time) & np.isfinite(in_v) & np.isfinite(out_v)
    time = time[finite]
    in_v = in_v[finite]
    out_v = out_v[finite]
    if time.size < 64:
        return {"name": "sine_rc_highpass_phase_lead", "ok": False, "reason": "too few finite points"}
    period = 1.0 / frequency
    duration = float(time[-1] - time[0])
    steady_start = max(float(time[0] + 5.0 * tau), float(time[-1] - max(3.0 * period, 0.35 * duration)))
    mask = time >= steady_start
    if int(np.count_nonzero(mask)) < 64:
        mask = np.arange(time.size) >= int(0.5 * time.size)
    fit_t = time[mask]
    fit_in = in_v[mask]
    fit_out = out_v[mask]
    if fit_t.size < 64:
        return {"name": "sine_rc_highpass_phase_lead", "ok": False, "reason": "too few steady-state samples"}
    omega = 2.0 * math.pi * frequency

    def fit_sinusoid(values: Any) -> tuple[float, float, float]:
        design = np.column_stack([
            np.sin(omega * fit_t),
            np.cos(omega * fit_t),
            np.ones_like(fit_t),
        ])
        coeff, *_ = np.linalg.lstsq(design, np.asarray(values, dtype=float), rcond=None)
        sin_coeff, cos_coeff, offset = [float(x) for x in coeff]
        amplitude = math.hypot(sin_coeff, cos_coeff)
        phase_deg = math.degrees(math.atan2(cos_coeff, sin_coeff))
        return amplitude, phase_deg, offset

    input_amp, input_phase, input_offset = fit_sinusoid(fit_in)
    output_amp, output_phase, output_offset = fit_sinusoid(fit_out)
    if input_amp <= 1e-15:
        return {"name": "sine_rc_highpass_phase_lead", "ok": False, "reason": "input sine amplitude is too small"}
    measured_gain = output_amp / input_amp
    measured_phase = ((output_phase - input_phase + 180.0) % 360.0) - 180.0
    gain_relative_error = abs(measured_gain - expected_gain) / max(abs(expected_gain), 1e-15)
    phase_abs_error = abs(((measured_phase - expected_phase + 180.0) % 360.0) - 180.0)
    output_offset_abs_error = abs(output_offset - expected_output_offset)
    output_offset_limit = max(0.03 * input_amp, 0.02)
    ok = (
        gain_relative_error <= 0.08
        and phase_abs_error <= 8.0
        and measured_phase > 0.0
        and output_offset_abs_error <= output_offset_limit
    )
    return {
        "name": "sine_rc_highpass_phase_lead",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "expected_tau_s": tau,
        "frequency_hz": frequency,
        "expected_gain": expected_gain,
        "measured_gain": measured_gain,
        "gain_relative_error": gain_relative_error,
        "expected_phase_deg": expected_phase,
        "measured_phase_deg": measured_phase,
        "phase_abs_error_deg": phase_abs_error,
        "expected_output_offset_v": expected_output_offset,
        "output_offset_abs_error_v": output_offset_abs_error,
        "output_offset_limit_v": output_offset_limit,
        "input_amplitude_v": input_amp,
        "output_amplitude_v": output_amp,
        "input_offset_v": input_offset,
        "output_offset_v": output_offset,
        "fit_window_start_s": float(fit_t[0]),
        "fit_window_end_s": float(fit_t[-1]),
        "expected": "SINE RC high-pass transient should show the same gain and phase lead as j*omega*R*C/(1+j*omega*R*C) after startup settles",
    }


def _sine_rl_lowpass_phase_lag_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    vin = _trace_for_node(waveform, inp)
    vout = _trace_for_node(waveform, out)
    time_axis = waveform.get("x")
    if vin is None or vout is None or time_axis is None:
        return {"name": "sine_rl_lowpass_phase_lag", "ok": False, "reason": f"missing time axis, V({inp}), or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "sine_rl_lowpass_phase_lag", "ok": False, "reason": "transient time-axis waveform required"}
    frequency = _expected_pwm_scalar(explanation, "sine_frequency", "Hz")
    expected_gain = _expected_pwm_scalar(explanation, "sine_rl_lowpass_gain")
    expected_phase = _expected_pwm_scalar(explanation, "sine_phase_lag_deg")
    expected_output_offset = _expected_pwm_scalar(explanation, "sine_output_dc_offset", "V")
    tau = _expected_rl_tau(explanation)
    if (
        frequency is None
        or frequency <= 0.0
        or expected_gain is None
        or expected_phase is None
        or expected_output_offset is None
        or tau is None
        or tau <= 0.0
    ):
        return {"name": "sine_rl_lowpass_phase_lag", "ok": False, "reason": "missing sine frequency, RL gain, phase, dc offset, or rl_tau equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "sine_rl_lowpass_phase_lag", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(time_axis, dtype=float)
    in_v = np.real(np.asarray(vin)).astype(float)
    out_v = np.real(np.asarray(vout)).astype(float)
    n = min(time.size, in_v.size, out_v.size)
    if n < 64:
        return {"name": "sine_rl_lowpass_phase_lag", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    in_v = in_v[:n]
    out_v = out_v[:n]
    finite = np.isfinite(time) & np.isfinite(in_v) & np.isfinite(out_v)
    time = time[finite]
    in_v = in_v[finite]
    out_v = out_v[finite]
    if time.size < 64:
        return {"name": "sine_rl_lowpass_phase_lag", "ok": False, "reason": "too few finite points"}
    period = 1.0 / frequency
    duration = float(time[-1] - time[0])
    steady_start = max(float(time[0] + 5.0 * tau), float(time[-1] - max(3.0 * period, 0.35 * duration)))
    mask = time >= steady_start
    if int(np.count_nonzero(mask)) < 64:
        mask = np.arange(time.size) >= int(0.5 * time.size)
    fit_t = time[mask]
    fit_in = in_v[mask]
    fit_out = out_v[mask]
    if fit_t.size < 64:
        return {"name": "sine_rl_lowpass_phase_lag", "ok": False, "reason": "too few steady-state samples"}
    omega = 2.0 * math.pi * frequency

    def fit_sinusoid(values: Any) -> tuple[float, float, float]:
        design = np.column_stack([
            np.sin(omega * fit_t),
            np.cos(omega * fit_t),
            np.ones_like(fit_t),
        ])
        coeff, *_ = np.linalg.lstsq(design, np.asarray(values, dtype=float), rcond=None)
        sin_coeff, cos_coeff, offset = [float(x) for x in coeff]
        amplitude = math.hypot(sin_coeff, cos_coeff)
        phase_deg = math.degrees(math.atan2(cos_coeff, sin_coeff))
        return amplitude, phase_deg, offset

    input_amp, input_phase, input_offset = fit_sinusoid(fit_in)
    output_amp, output_phase, output_offset = fit_sinusoid(fit_out)
    if input_amp <= 1e-15:
        return {"name": "sine_rl_lowpass_phase_lag", "ok": False, "reason": "input sine amplitude is too small"}
    measured_gain = output_amp / input_amp
    measured_phase = ((output_phase - input_phase + 180.0) % 360.0) - 180.0
    gain_relative_error = abs(measured_gain - expected_gain) / max(abs(expected_gain), 1e-15)
    phase_abs_error = abs(((measured_phase - expected_phase + 180.0) % 360.0) - 180.0)
    output_offset_abs_error = abs(output_offset - expected_output_offset)
    output_offset_limit = max(0.03 * input_amp, 0.02)
    ok = (
        gain_relative_error <= 0.08
        and phase_abs_error <= 8.0
        and measured_phase < 0.0
        and output_offset_abs_error <= output_offset_limit
    )
    return {
        "name": "sine_rl_lowpass_phase_lag",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "expected_tau_s": tau,
        "frequency_hz": frequency,
        "expected_gain": expected_gain,
        "measured_gain": measured_gain,
        "gain_relative_error": gain_relative_error,
        "expected_phase_deg": expected_phase,
        "measured_phase_deg": measured_phase,
        "phase_abs_error_deg": phase_abs_error,
        "expected_output_offset_v": expected_output_offset,
        "output_offset_abs_error_v": output_offset_abs_error,
        "output_offset_limit_v": output_offset_limit,
        "input_amplitude_v": input_amp,
        "output_amplitude_v": output_amp,
        "input_offset_v": input_offset,
        "output_offset_v": output_offset,
        "fit_window_start_s": float(fit_t[0]),
        "fit_window_end_s": float(fit_t[-1]),
        "expected": "SINE RL low-pass transient should show the same gain and phase lag as R/(R+j*omega*L) after startup settles",
    }


def _sine_rl_highpass_phase_lead_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    vin = _trace_for_node(waveform, inp)
    vout = _trace_for_node(waveform, out)
    time_axis = waveform.get("x")
    if vin is None or vout is None or time_axis is None:
        return {"name": "sine_rl_highpass_phase_lead", "ok": False, "reason": f"missing time axis, V({inp}), or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "sine_rl_highpass_phase_lead", "ok": False, "reason": "transient time-axis waveform required"}
    frequency = _expected_pwm_scalar(explanation, "sine_frequency", "Hz")
    expected_gain = _expected_pwm_scalar(explanation, "sine_rl_highpass_gain")
    expected_phase = _expected_pwm_scalar(explanation, "sine_phase_lead_deg")
    expected_output_offset = _expected_pwm_scalar(explanation, "sine_output_dc_offset", "V")
    tau = _expected_rl_tau(explanation)
    if (
        frequency is None
        or frequency <= 0.0
        or expected_gain is None
        or expected_phase is None
        or expected_output_offset is None
        or tau is None
        or tau <= 0.0
    ):
        return {"name": "sine_rl_highpass_phase_lead", "ok": False, "reason": "missing sine frequency, RL high-pass gain, phase, dc offset, or rl_tau equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "sine_rl_highpass_phase_lead", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(time_axis, dtype=float)
    in_v = np.real(np.asarray(vin)).astype(float)
    out_v = np.real(np.asarray(vout)).astype(float)
    n = min(time.size, in_v.size, out_v.size)
    if n < 64:
        return {"name": "sine_rl_highpass_phase_lead", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    in_v = in_v[:n]
    out_v = out_v[:n]
    finite = np.isfinite(time) & np.isfinite(in_v) & np.isfinite(out_v)
    time = time[finite]
    in_v = in_v[finite]
    out_v = out_v[finite]
    if time.size < 64:
        return {"name": "sine_rl_highpass_phase_lead", "ok": False, "reason": "too few finite points"}
    period = 1.0 / frequency
    duration = float(time[-1] - time[0])
    steady_start = max(float(time[0] + 5.0 * tau), float(time[-1] - max(3.0 * period, 0.35 * duration)))
    mask = time >= steady_start
    if int(np.count_nonzero(mask)) < 64:
        mask = np.arange(time.size) >= int(0.5 * time.size)
    fit_t = time[mask]
    fit_in = in_v[mask]
    fit_out = out_v[mask]
    if fit_t.size < 64:
        return {"name": "sine_rl_highpass_phase_lead", "ok": False, "reason": "too few steady-state samples"}
    omega = 2.0 * math.pi * frequency

    def fit_sinusoid(values: Any) -> tuple[float, float, float]:
        design = np.column_stack([
            np.sin(omega * fit_t),
            np.cos(omega * fit_t),
            np.ones_like(fit_t),
        ])
        coeff, *_ = np.linalg.lstsq(design, np.asarray(values, dtype=float), rcond=None)
        sin_coeff, cos_coeff, offset = [float(x) for x in coeff]
        amplitude = math.hypot(sin_coeff, cos_coeff)
        phase_deg = math.degrees(math.atan2(cos_coeff, sin_coeff))
        return amplitude, phase_deg, offset

    input_amp, input_phase, input_offset = fit_sinusoid(fit_in)
    output_amp, output_phase, output_offset = fit_sinusoid(fit_out)
    if input_amp <= 1e-15:
        return {"name": "sine_rl_highpass_phase_lead", "ok": False, "reason": "input sine amplitude is too small"}
    measured_gain = output_amp / input_amp
    measured_phase = ((output_phase - input_phase + 180.0) % 360.0) - 180.0
    gain_relative_error = abs(measured_gain - expected_gain) / max(abs(expected_gain), 1e-15)
    phase_abs_error = abs(((measured_phase - expected_phase + 180.0) % 360.0) - 180.0)
    output_offset_abs_error = abs(output_offset - expected_output_offset)
    output_offset_limit = max(0.03 * input_amp, 0.02)
    ok = (
        gain_relative_error <= 0.08
        and phase_abs_error <= 8.0
        and measured_phase > 0.0
        and output_offset_abs_error <= output_offset_limit
    )
    return {
        "name": "sine_rl_highpass_phase_lead",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "expected_tau_s": tau,
        "frequency_hz": frequency,
        "expected_gain": expected_gain,
        "measured_gain": measured_gain,
        "gain_relative_error": gain_relative_error,
        "expected_phase_deg": expected_phase,
        "measured_phase_deg": measured_phase,
        "phase_abs_error_deg": phase_abs_error,
        "expected_output_offset_v": expected_output_offset,
        "output_offset_abs_error_v": output_offset_abs_error,
        "output_offset_limit_v": output_offset_limit,
        "input_amplitude_v": input_amp,
        "output_amplitude_v": output_amp,
        "input_offset_v": input_offset,
        "output_offset_v": output_offset,
        "fit_window_start_s": float(fit_t[0]),
        "fit_window_end_s": float(fit_t[-1]),
        "expected": "SINE RL high-pass transient should show the same gain and phase lead as j*omega*L/(R+j*omega*L) after startup settles",
    }


def _pwm_rc_lowpass_smoother_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    vin = _trace_for_node(waveform, inp)
    vout = _trace_for_node(waveform, out)
    time_axis = waveform.get("x")
    if vin is None or vout is None or time_axis is None:
        return {"name": "pwm_rc_lowpass_smoothing", "ok": False, "reason": f"missing time axis, V({inp}), or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "pwm_rc_lowpass_smoothing", "ok": False, "reason": "transient time-axis waveform required"}
    expected_average = _expected_pwm_scalar(explanation, "pwm_average_voltage", "V")
    expected_duty = _expected_pwm_scalar(explanation, "pwm_duty_fraction")
    period = _expected_pwm_scalar(explanation, "pwm_period", "s")
    tau = _expected_rc_tau(explanation)
    if expected_average is None or expected_duty is None or period is None or tau is None or tau <= 0.0:
        return {"name": "pwm_rc_lowpass_smoothing", "ok": False, "reason": "missing PWM average, duty, period, or rc_tau equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "pwm_rc_lowpass_smoothing", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(time_axis, dtype=float)
    in_v = np.real(np.asarray(vin)).astype(float)
    out_v = np.real(np.asarray(vout)).astype(float)
    n = min(time.size, in_v.size, out_v.size)
    if n < 64:
        return {"name": "pwm_rc_lowpass_smoothing", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    in_v = in_v[:n]
    out_v = out_v[:n]
    finite = np.isfinite(time) & np.isfinite(in_v) & np.isfinite(out_v)
    time = time[finite]
    in_v = in_v[finite]
    out_v = out_v[finite]
    if time.size < 64:
        return {"name": "pwm_rc_lowpass_smoothing", "ok": False, "reason": "too few finite points"}
    source_low = float(np.nanpercentile(in_v, 5))
    source_high = float(np.nanpercentile(in_v, 95))
    source_pp = source_high - source_low
    if source_pp <= 1e-12:
        return {"name": "pwm_rc_lowpass_smoothing", "ok": False, "reason": "input PULSE source swing is too small"}
    tail_start_time = max(float(time[0]), float(time[-1]) - max(10.0 * period, 0.2 * (float(time[-1]) - float(time[0]))))
    tail_mask = time >= tail_start_time
    if int(np.count_nonzero(tail_mask)) < 64:
        tail_mask = np.arange(time.size) >= int(0.75 * time.size)
    tail_in = in_v[tail_mask]
    tail_out = out_v[tail_mask]
    if tail_out.size < 64:
        return {"name": "pwm_rc_lowpass_smoothing", "ok": False, "reason": "too few tail points"}
    threshold = 0.5 * (source_low + source_high)
    measured_duty = float(np.nanmean(tail_in > threshold))
    tail_average = float(np.nanmean(tail_out))
    tail_median = float(np.nanmedian(tail_out))
    tail_ripple_pp = float(np.nanpercentile(tail_out, 95) - np.nanpercentile(tail_out, 5))
    average_error = abs(tail_average - expected_average) / max(source_pp, abs(expected_average), 1e-15)
    duty_error = abs(measured_duty - expected_duty)
    ripple_to_source = tail_ripple_pp / max(source_pp, 1e-15)
    tau_to_period = tau / period if period > 0.0 else None
    ripple_limit = min(0.12, max(0.02, 3.0 * period / max(tau, period)))
    ok = (
        average_error <= 0.04
        and duty_error <= 0.05
        and ripple_to_source <= ripple_limit
        and (tau_to_period is not None and tau_to_period >= 5.0)
    )
    return {
        "name": "pwm_rc_lowpass_smoothing",
        "ok": ok,
        "trace": f"V({out})",
        "input_trace": f"V({inp})",
        "expected_average_v": expected_average,
        "tail_average_v": tail_average,
        "tail_median_v": tail_median,
        "average_relative_error": average_error,
        "expected_duty_fraction": expected_duty,
        "measured_duty_fraction": measured_duty,
        "duty_abs_error": duty_error,
        "expected_period_s": period,
        "expected_tau_s": tau,
        "tau_to_period_ratio": tau_to_period,
        "tail_ripple_pp_v": tail_ripple_pp,
        "source_pp_v": source_pp,
        "ripple_to_source_ratio": ripple_to_source,
        "ripple_to_source_limit": ripple_limit,
        "tail_window_start_s": float(time[tail_mask][0]),
        "tail_window_end_s": float(time[tail_mask][-1]),
        "expected": "PWM RC low-pass should settle near the duty-weighted average while suppressing period-scale ripple",
    }


def _pulse_rc_lowpass_edge_slew_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    vin = _trace_for_node(waveform, inp)
    vout = _trace_for_node(waveform, out)
    time_axis = waveform.get("x")
    if vin is None or vout is None or time_axis is None:
        return {"name": "pulse_rc_lowpass_edge_slew", "ok": False, "reason": f"missing time axis, V({inp}), or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "pulse_rc_lowpass_edge_slew", "ok": False, "reason": "transient time-axis waveform required"}
    low_level = _expected_pwm_scalar(explanation, "pulse_lowpass_low_level", "V")
    high_level = _expected_pwm_scalar(explanation, "pulse_lowpass_high_level", "V")
    tau = _expected_rc_tau(explanation)
    if low_level is None or high_level is None or tau is None or tau <= 0.0:
        return {"name": "pulse_rc_lowpass_edge_slew", "ok": False, "reason": "missing low/high level or rc_tau equation"}
    level_span = abs(high_level - low_level)
    if level_span <= 1e-15:
        return {"name": "pulse_rc_lowpass_edge_slew", "ok": False, "reason": "PULSE high/low levels are indistinguishable"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "pulse_rc_lowpass_edge_slew", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(time_axis, dtype=float)
    in_v = np.real(np.asarray(vin)).astype(float)
    out_v = np.real(np.asarray(vout)).astype(float)
    n = min(time.size, in_v.size, out_v.size)
    if n < 64:
        return {"name": "pulse_rc_lowpass_edge_slew", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    in_v = in_v[:n]
    out_v = out_v[:n]
    finite = np.isfinite(time) & np.isfinite(in_v) & np.isfinite(out_v)
    time = time[finite]
    in_v = in_v[finite]
    out_v = out_v[finite]
    if time.size < 64:
        return {"name": "pulse_rc_lowpass_edge_slew", "ok": False, "reason": "too few finite points"}
    source_low = float(np.nanpercentile(in_v, 5))
    source_high = float(np.nanpercentile(in_v, 95))
    source_span = source_high - source_low
    if source_span <= 1e-12:
        return {"name": "pulse_rc_lowpass_edge_slew", "ok": False, "reason": "input PULSE source swing is too small"}
    threshold = 0.5 * (source_low + source_high)
    state = in_v > threshold
    transition_indices = np.flatnonzero(state[1:] != state[:-1]) + 1
    if transition_indices.size < 2:
        return {"name": "pulse_rc_lowpass_edge_slew", "ok": False, "reason": "could not find both PULSE first and return edges"}
    first_edge_index = int(transition_indices[0])
    return_edge_index = int(transition_indices[1])
    next_first_edge_index = int(transition_indices[2]) if transition_indices.size >= 3 else None

    def median_window(start_index: int, stop_index: int) -> float | None:
        start_index = max(0, min(start_index, out_v.size))
        stop_index = max(0, min(stop_index, out_v.size))
        if stop_index <= start_index:
            return None
        segment = out_v[start_index:stop_index]
        if segment.size == 0:
            return None
        return float(np.nanmedian(segment))

    first_tau_time = float(time[first_edge_index]) + tau
    return_tau_time = float(time[return_edge_index]) + tau
    if first_tau_time >= float(time[return_edge_index]) or return_tau_time >= float(time[-1]):
        return {"name": "pulse_rc_lowpass_edge_slew", "ok": False, "reason": "run does not contain one tau after both edges"}
    first_dwell = float(time[return_edge_index]) - float(time[first_edge_index])
    pre_first_start = int(np.searchsorted(time, max(float(time[0]), float(time[first_edge_index]) - min(2.0 * tau, 0.5 * first_dwell)), side="left"))
    pre_first_level = median_window(pre_first_start, first_edge_index)
    if pre_first_level is None:
        pre_first_level = float(out_v[max(0, first_edge_index - 1)])
    pulsed_start = int(np.searchsorted(time, float(time[first_edge_index]) + min(3.0 * tau, 0.65 * first_dwell), side="left"))
    pulsed_plateau = median_window(pulsed_start, return_edge_index)
    if pulsed_plateau is None:
        pulsed_plateau = float(out_v[max(first_edge_index, return_edge_index - 1)])
    return_stop = next_first_edge_index if next_first_edge_index is not None else out_v.size
    return_dwell = max(float(time[return_stop - 1]) - float(time[return_edge_index]), 0.0)
    returned_start = int(np.searchsorted(time, float(time[return_edge_index]) + min(3.0 * tau, 0.65 * return_dwell), side="left"))
    returned_plateau = median_window(returned_start, return_stop)
    if returned_plateau is None:
        returned_plateau = float(out_v[-1])

    first_one_tau_v = float(np.interp(first_tau_time, time, out_v))
    return_one_tau_v = float(np.interp(return_tau_time, time, out_v))
    expected_fraction = 1.0 - math.exp(-1.0)
    first_den = high_level - pre_first_level
    return_den = low_level - pulsed_plateau
    if abs(first_den) <= 1e-15 or abs(return_den) <= 1e-15:
        return {"name": "pulse_rc_lowpass_edge_slew", "ok": False, "reason": "ambiguous edge amplitude for one-tau fraction"}
    first_fraction = (first_one_tau_v - pre_first_level) / first_den
    return_fraction = (return_one_tau_v - pulsed_plateau) / return_den
    first_fraction_error = abs(first_fraction - expected_fraction)
    return_fraction_error = abs(return_fraction - expected_fraction)
    pulsed_plateau_error = abs(pulsed_plateau - high_level) / level_span
    returned_plateau_error = abs(returned_plateau - low_level) / level_span
    output_span = float(np.nanpercentile(out_v, 95) - np.nanpercentile(out_v, 5))

    def monotonic_fraction(start_index: int, stop_index: int, target: float) -> float:
        stop_index = max(start_index + 2, min(stop_index, out_v.size))
        segment = out_v[start_index:stop_index]
        if segment.size < 3:
            return 1.0
        direction = 1.0 if target >= float(segment[0]) else -1.0
        diffs = np.diff(segment)
        active = np.abs(diffs) > max(level_span * 1e-5, 1e-12)
        if int(np.count_nonzero(active)) == 0:
            return 1.0
        return float(np.count_nonzero(direction * diffs[active] >= 0.0) / np.count_nonzero(active))

    first_check_stop = int(np.searchsorted(time, min(first_tau_time + tau, float(time[return_edge_index])), side="right"))
    return_check_stop = int(np.searchsorted(time, min(return_tau_time + tau, float(time[return_stop - 1])), side="right"))
    first_monotonic_fraction = monotonic_fraction(first_edge_index, first_check_stop, high_level)
    return_monotonic_fraction = monotonic_fraction(return_edge_index, return_check_stop, low_level)
    ok = (
        first_fraction_error <= 0.18
        and return_fraction_error <= 0.18
        and pulsed_plateau_error <= 0.08
        and returned_plateau_error <= 0.08
        and output_span >= 0.75 * level_span
        and first_monotonic_fraction >= 0.95
        and return_monotonic_fraction >= 0.95
    )
    return {
        "name": "pulse_rc_lowpass_edge_slew",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "expected_tau_s": tau,
        "input_threshold_v": threshold,
        "first_edge_time_s": float(time[first_edge_index]),
        "return_edge_time_s": float(time[return_edge_index]),
        "expected_low_level_v": low_level,
        "expected_high_level_v": high_level,
        "pre_first_edge_level_v": pre_first_level,
        "first_edge_one_tau_v": first_one_tau_v,
        "first_edge_one_tau_fraction": first_fraction,
        "first_edge_one_tau_fraction_error": first_fraction_error,
        "pulsed_plateau_v": pulsed_plateau,
        "pulsed_plateau_relative_error": pulsed_plateau_error,
        "return_edge_one_tau_v": return_one_tau_v,
        "return_edge_one_tau_fraction": return_fraction,
        "return_edge_one_tau_fraction_error": return_fraction_error,
        "returned_plateau_v": returned_plateau,
        "returned_plateau_relative_error": returned_plateau_error,
        "first_edge_monotonic_fraction": first_monotonic_fraction,
        "return_edge_monotonic_fraction": return_monotonic_fraction,
        "output_span_v": output_span,
        "expected": "PULSE RC low-pass edge shaper should round each transition with about 63.2% movement after one tau and settle near both pulse levels",
    }


def _pulse_rc_highpass_ac_coupler_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    vin = _trace_for_node(waveform, inp)
    vout = _trace_for_node(waveform, out)
    time_axis = waveform.get("x")
    if vin is None or vout is None or time_axis is None:
        return {"name": "pulse_rc_highpass_ac_coupler", "ok": False, "reason": f"missing time axis, V({inp}), or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "pulse_rc_highpass_ac_coupler", "ok": False, "reason": "transient time-axis waveform required"}
    delta_v = _expected_pwm_scalar(explanation, "pulse_edge_delta_voltage", "V")
    expected_end = _expected_pwm_scalar(explanation, "pulse_highpass_end_level", "V")
    expected_return = _expected_pwm_scalar(explanation, "pulse_highpass_return_step_level", "V")
    on_time = _expected_pwm_scalar(explanation, "pulse_on_time", "s")
    tau = _expected_rc_tau(explanation)
    if delta_v is None or expected_end is None or expected_return is None or on_time is None or tau is None or tau <= 0.0:
        return {"name": "pulse_rc_highpass_ac_coupler", "ok": False, "reason": "missing PULSE high-pass coupling equations"}
    if abs(delta_v) <= 1e-15:
        return {"name": "pulse_rc_highpass_ac_coupler", "ok": False, "reason": "PULSE edge delta is too small"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "pulse_rc_highpass_ac_coupler", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(time_axis, dtype=float)
    in_v = np.real(np.asarray(vin)).astype(float)
    out_v = np.real(np.asarray(vout)).astype(float)
    n = min(time.size, in_v.size, out_v.size)
    if n < 64:
        return {"name": "pulse_rc_highpass_ac_coupler", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    in_v = in_v[:n]
    out_v = out_v[:n]
    finite = np.isfinite(time) & np.isfinite(in_v) & np.isfinite(out_v)
    time = time[finite]
    in_v = in_v[finite]
    out_v = out_v[finite]
    if time.size < 64:
        return {"name": "pulse_rc_highpass_ac_coupler", "ok": False, "reason": "too few finite points"}
    source_low = float(np.nanpercentile(in_v, 5))
    source_high = float(np.nanpercentile(in_v, 95))
    if source_high - source_low <= 1e-12:
        return {"name": "pulse_rc_highpass_ac_coupler", "ok": False, "reason": "input PULSE source swing is too small"}
    threshold = 0.5 * (source_low + source_high)
    state = in_v > threshold
    transition_indices = np.flatnonzero(state[1:] != state[:-1]) + 1
    if transition_indices.size < 2:
        return {"name": "pulse_rc_highpass_ac_coupler", "ok": False, "reason": "could not find both PULSE first and return edges"}
    first_edge_index = int(transition_indices[0])
    return_edge_index = int(transition_indices[1])
    if return_edge_index <= first_edge_index:
        return {"name": "pulse_rc_highpass_ac_coupler", "ok": False, "reason": "return edge does not follow first edge"}
    dt_values = np.diff(time)
    dt_values = dt_values[np.isfinite(dt_values) & (dt_values > 0.0)]
    dt = float(np.nanmedian(dt_values)) if dt_values.size else max(tau / 100.0, 1e-12)
    edge_window = max(8.0 * dt, min(0.15 * on_time, 0.02 * tau))

    def segment_between(start_time: float, stop_time: float) -> Any:
        start = int(np.searchsorted(time, start_time, side="left"))
        stop = int(np.searchsorted(time, stop_time, side="right"))
        start = max(0, min(start, out_v.size))
        stop = max(start + 1, min(stop, out_v.size))
        return out_v[start:stop]

    first_window = segment_between(float(time[first_edge_index]), float(time[first_edge_index]) + edge_window)
    return_window = segment_between(float(time[return_edge_index]), float(time[return_edge_index]) + edge_window)
    first_peak = float(np.nanmax(first_window) if delta_v >= 0.0 else np.nanmin(first_window))
    return_peak = float(np.nanmin(return_window) if delta_v >= 0.0 else np.nanmax(return_window))
    dwell_margin = max(8.0 * dt, min(0.2 * on_time, 0.02 * tau))
    dwell_start_time = max(float(time[first_edge_index]), float(time[return_edge_index]) - dwell_margin)
    dwell_end_segment = segment_between(dwell_start_time, float(time[return_edge_index]) - dt)
    dwell_end_level = float(np.nanmedian(dwell_end_segment))
    peak_error = abs(first_peak - delta_v) / max(abs(delta_v), 1e-15)
    dwell_end_error = abs(dwell_end_level - expected_end) / max(abs(delta_v), 1e-15)
    return_error = abs(return_peak - expected_return) / max(abs(delta_v), 1e-15)
    droop_fraction = abs(first_peak - dwell_end_level) / max(abs(delta_v), 1e-15)
    expected_droop_fraction = _expected_pwm_scalar(explanation, "pulse_highpass_droop_fraction")
    droop_fraction_error = (
        abs(droop_fraction - expected_droop_fraction)
        if expected_droop_fraction is not None
        else None
    )
    ok = (
        peak_error <= 0.12
        and dwell_end_error <= 0.12
        and return_error <= 0.12
        and first_peak * delta_v > 0.0
        and return_peak * delta_v < 0.0
        and (droop_fraction_error is None or droop_fraction_error <= 0.08)
    )
    return {
        "name": "pulse_rc_highpass_ac_coupler",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "expected_tau_s": tau,
        "expected_on_time_s": on_time,
        "input_threshold_v": threshold,
        "first_edge_time_s": float(time[first_edge_index]),
        "return_edge_time_s": float(time[return_edge_index]),
        "expected_delta_v": delta_v,
        "first_peak_v": first_peak,
        "first_peak_relative_error": peak_error,
        "expected_dwell_end_v": expected_end,
        "dwell_end_level_v": dwell_end_level,
        "dwell_end_relative_error": dwell_end_error,
        "expected_return_step_v": expected_return,
        "return_undershoot_v": return_peak,
        "return_undershoot_relative_error": return_error,
        "measured_droop_fraction": droop_fraction,
        "expected_droop_fraction": expected_droop_fraction,
        "droop_fraction_abs_error": droop_fraction_error,
        "edge_window_s": edge_window,
        "expected": "Long-tau PULSE RC high-pass should pass most of the pulse, droop by exp(-Ton/tau), and make a smaller opposite return undershoot",
    }


def _pulse_rc_highpass_edge_detector_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    vin = _trace_for_node(waveform, inp)
    vout = _trace_for_node(waveform, out)
    time_axis = waveform.get("x")
    if vin is None or vout is None or time_axis is None:
        return {"name": "pulse_rc_highpass_edge_detector", "ok": False, "reason": f"missing time axis, V({inp}), or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "pulse_rc_highpass_edge_detector", "ok": False, "reason": "transient time-axis waveform required"}
    delta_v = _expected_pwm_scalar(explanation, "pulse_edge_delta_voltage", "V")
    period = _expected_pwm_scalar(explanation, "pulse_period", "s")
    on_time = _expected_pwm_scalar(explanation, "pulse_on_time", "s")
    tau = _expected_rc_tau(explanation)
    if delta_v is None or abs(delta_v) <= 1e-15 or tau is None or tau <= 0.0:
        return {"name": "pulse_rc_highpass_edge_detector", "ok": False, "reason": "missing PULSE edge delta or rc_tau equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "pulse_rc_highpass_edge_detector", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(time_axis, dtype=float)
    in_v = np.real(np.asarray(vin)).astype(float)
    out_v = np.real(np.asarray(vout)).astype(float)
    n = min(time.size, in_v.size, out_v.size)
    if n < 64:
        return {"name": "pulse_rc_highpass_edge_detector", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    in_v = in_v[:n]
    out_v = out_v[:n]
    finite = np.isfinite(time) & np.isfinite(in_v) & np.isfinite(out_v)
    time = time[finite]
    in_v = in_v[finite]
    out_v = out_v[finite]
    if time.size < 64:
        return {"name": "pulse_rc_highpass_edge_detector", "ok": False, "reason": "too few finite points"}
    source_low = float(np.nanpercentile(in_v, 5))
    source_high = float(np.nanpercentile(in_v, 95))
    source_pp = source_high - source_low
    if source_pp <= 1e-12:
        return {"name": "pulse_rc_highpass_edge_detector", "ok": False, "reason": "input PULSE source swing is too small"}
    threshold = 0.5 * (source_low + source_high)
    state = in_v > threshold
    transition_indices = np.flatnonzero(state[1:] != state[:-1]) + 1
    if transition_indices.size < 2:
        return {"name": "pulse_rc_highpass_edge_detector", "ok": False, "reason": "could not find both PULSE first and return edges"}

    dt_values = np.diff(time)
    dt_values = dt_values[np.isfinite(dt_values) & (dt_values > 0.0)]
    dt = float(np.nanmedian(dt_values)) if dt_values.size else max(tau / 50.0, 1e-12)
    edge_window = min(3.0 * tau, 0.45 * on_time) if on_time and on_time > 0.0 else 3.0 * tau
    if period and period > 0.0:
        edge_window = min(edge_window, 0.25 * period)
    edge_window = max(edge_window, 6.0 * dt)

    def peak_after(edge_index: int, polarity: float) -> float:
        end_time = float(time[edge_index]) + edge_window
        end_index = int(np.searchsorted(time, end_time, side="right"))
        end_index = min(max(end_index, edge_index + 3), out_v.size)
        segment = out_v[edge_index:end_index]
        if segment.size == 0:
            return 0.0
        return float(np.nanmax(segment) if polarity >= 0.0 else np.nanmin(segment))

    first_edge_index = int(transition_indices[0])
    return_edge_index = int(transition_indices[1])
    next_first_edge_index = int(transition_indices[2]) if transition_indices.size >= 3 else None
    expected_first_polarity = 1.0 if delta_v >= 0.0 else -1.0
    first_peak = peak_after(first_edge_index, expected_first_polarity)
    return_peak = peak_after(return_edge_index, -expected_first_polarity)
    first_peak_ratio = abs(first_peak) / abs(delta_v)
    return_peak_ratio = abs(return_peak) / abs(delta_v)
    first_sign_ok = first_peak * delta_v > 0.0
    return_sign_ok = return_peak * delta_v < 0.0

    def return_ratio(start_index: int, stop_index: int | None) -> float | None:
        if stop_index is None:
            stop_index = out_v.size
        if stop_index <= start_index + 4:
            return None
        dwell = max(float(time[stop_index - 1]) - float(time[start_index]), 0.0)
        window_start_time = float(time[start_index]) + min(3.0 * tau, 0.7 * dwell)
        window_start = int(np.searchsorted(time, window_start_time, side="left"))
        window_start = min(max(window_start, start_index + 1), stop_index - 1)
        segment = out_v[window_start:stop_index]
        if segment.size < 4:
            segment = out_v[max(start_index + 1, stop_index - 8):stop_index]
        if segment.size == 0:
            return None
        return float(np.nanmedian(np.abs(segment)) / abs(delta_v))

    first_dwell_return_ratio = return_ratio(first_edge_index, return_edge_index)
    return_dwell_return_ratio = return_ratio(return_edge_index, next_first_edge_index)
    if return_dwell_return_ratio is None:
        return_dwell_return_ratio = return_ratio(return_edge_index, None)
    first_dwell_return_ok = first_dwell_return_ratio is not None and first_dwell_return_ratio <= 0.12
    return_dwell_return_ok = return_dwell_return_ratio is not None and return_dwell_return_ratio <= 0.12
    ok = (
        first_sign_ok
        and return_sign_ok
        and first_peak_ratio >= 0.45
        and return_peak_ratio >= 0.45
        and first_dwell_return_ok
        and return_dwell_return_ok
    )
    return {
        "name": "pulse_rc_highpass_edge_detector",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "expected_tau_s": tau,
        "expected_edge_delta_v": delta_v,
        "input_threshold_v": threshold,
        "first_edge_time_s": float(time[first_edge_index]),
        "return_edge_time_s": float(time[return_edge_index]),
        "first_edge_peak_v": first_peak,
        "return_edge_peak_v": return_peak,
        "first_edge_peak_to_delta_ratio": first_peak_ratio,
        "return_edge_peak_to_delta_ratio": return_peak_ratio,
        "first_edge_sign_ok": first_sign_ok,
        "return_edge_sign_ok": return_sign_ok,
        "first_dwell_return_to_delta_ratio": first_dwell_return_ratio,
        "return_dwell_return_to_delta_ratio": return_dwell_return_ratio,
        "rising_peak_v": first_peak,
        "falling_peak_v": return_peak,
        "rising_peak_to_delta_ratio": first_peak_ratio,
        "falling_peak_to_delta_ratio": return_peak_ratio,
        "rising_sign_ok": first_sign_ok,
        "falling_sign_ok": return_sign_ok,
        "high_dwell_return_to_delta_ratio": first_dwell_return_ratio,
        "low_dwell_return_to_delta_ratio": return_dwell_return_ratio,
        "edge_window_s": edge_window,
        "expected": "PULSE RC high-pass should make opposite-polarity edge lobes and return near zero before the next edge",
    }


def _rc_lowpass_step_response_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    x = waveform.get("x")
    if y is None or x is None:
        return {"name": "rc_lowpass_step_response", "ok": False, "reason": f"missing time axis or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "rc_lowpass_step_response", "ok": False, "reason": "transient time-axis waveform required"}
    tau = _expected_rc_tau(explanation)
    if tau is None or tau <= 0.0:
        return {"name": "rc_lowpass_step_response", "ok": False, "reason": "missing rc_tau equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "rc_lowpass_step_response", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    voltage = np.real(np.asarray(y)).astype(float)
    n = min(time.size, voltage.size)
    if n < 32:
        return {"name": "rc_lowpass_step_response", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    voltage = voltage[:n]
    finite = np.isfinite(time) & np.isfinite(voltage)
    time = time[finite]
    voltage = voltage[finite]
    if time.size < 32:
        return {"name": "rc_lowpass_step_response", "ok": False, "reason": "too few finite points"}
    initial = float(voltage[0])
    tail_start = max(0, int(0.8 * voltage.size))
    final = float(np.median(voltage[tail_start:]))
    delta = final - initial
    if abs(delta) <= 1e-12:
        return {"name": "rc_lowpass_step_response", "ok": False, "reason": "flat or ambiguous step response"}
    direction = 1.0 if delta >= 0.0 else -1.0
    diffs = np.diff(voltage)
    active = np.abs(diffs) > max(abs(delta) * 1e-5, 1e-12)
    monotonic_fraction = 1.0
    if int(np.count_nonzero(active)):
        monotonic_fraction = float(np.count_nonzero(direction * diffs[active] >= 0.0) / np.count_nonzero(active))
    if direction > 0.0:
        normalized_overshoot = max(0.0, float(np.nanmax(voltage)) - final) / max(abs(delta), 1e-15)
    else:
        normalized_overshoot = max(0.0, final - float(np.nanmin(voltage))) / max(abs(delta), 1e-15)
    target_time = float(time[0] + tau)
    if target_time > float(time[-1]):
        return {"name": "rc_lowpass_step_response", "ok": False, "reason": "run is shorter than one RC time constant"}
    one_tau_voltage = float(np.interp(target_time, time, voltage))
    one_tau_fraction = (one_tau_voltage - initial) / delta
    progress = (voltage - initial) / delta
    fit_mask = (progress > 0.05) & (progress < 0.95) & np.isfinite(progress)
    fitted_tau = None
    tau_relative_error = None
    if int(np.count_nonzero(fit_mask)) >= 8:
        fit_time = time[fit_mask] - float(time[0])
        fit_y = np.log(np.clip(1.0 - progress[fit_mask], 1e-12, 1.0))
        coeff = np.polyfit(fit_time, fit_y, 1)
        if coeff[0] < 0:
            fitted_tau = float(-1.0 / coeff[0])
            tau_relative_error = abs(fitted_tau - tau) / tau
    ok = (
        monotonic_fraction >= 0.97
        and normalized_overshoot <= 0.05
        and 0.55 <= one_tau_fraction <= 0.72
        and (tau_relative_error is None or tau_relative_error <= 0.08)
    )
    return {
        "name": "rc_lowpass_step_response",
        "ok": ok,
        "trace": f"V({out})",
        "expected_tau_s": tau,
        "fitted_tau_s": fitted_tau,
        "relative_tau_error": tau_relative_error,
        "initial_voltage_v": initial,
        "tail_final_voltage_v": final,
        "one_tau_voltage_v": one_tau_voltage,
        "one_tau_fraction": float(one_tau_fraction),
        "monotonic_fraction": monotonic_fraction,
        "normalized_overshoot": normalized_overshoot,
        "expected": "RC low-pass step should settle exponentially with tau=R*C and about 63.2% completion at one tau",
    }


def _loaded_rc_lowpass_step_response_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    inp = str(explanation.get("input_node", "in") or "in")
    y = _trace_for_node(waveform, out)
    x = waveform.get("x")
    vin = _trace_for_node(waveform, inp)
    if y is None or x is None:
        return {"name": "loaded_rc_lowpass_step_response", "ok": False, "reason": f"missing time axis or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "loaded_rc_lowpass_step_response", "ok": False, "reason": "transient time-axis waveform required"}
    tau = _expected_loaded_tau(explanation)
    dc_gain = _expected_dc_gain(explanation)
    if tau is None or tau <= 0.0 or dc_gain is None:
        return {"name": "loaded_rc_lowpass_step_response", "ok": False, "reason": "missing loaded_tau or dc_gain equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "loaded_rc_lowpass_step_response", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    voltage = np.real(np.asarray(y)).astype(float)
    n = min(time.size, voltage.size)
    input_voltage = None
    if vin is not None:
        vin_arr = np.real(np.asarray(vin)).astype(float)
        n = min(n, vin_arr.size)
        input_voltage = vin_arr[:n]
    if n < 32:
        return {"name": "loaded_rc_lowpass_step_response", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    voltage = voltage[:n]
    finite = np.isfinite(time) & np.isfinite(voltage)
    if input_voltage is not None:
        finite &= np.isfinite(input_voltage)
    time = time[finite]
    voltage = voltage[finite]
    if input_voltage is not None:
        input_voltage = input_voltage[finite]
    if time.size < 32:
        return {"name": "loaded_rc_lowpass_step_response", "ok": False, "reason": "too few finite points"}
    initial = float(voltage[0])
    tail_start = max(0, int(0.8 * voltage.size))
    final = float(np.median(voltage[tail_start:]))
    expected_final = None
    final_relative_error = None
    if input_voltage is not None and input_voltage.size == voltage.size:
        input_tail = float(np.median(input_voltage[tail_start:]))
        expected_final = input_tail * dc_gain
        final_relative_error = abs(final - expected_final) / max(abs(expected_final - initial), 1e-15)
    delta = final - initial
    if abs(delta) <= 1e-12:
        return {"name": "loaded_rc_lowpass_step_response", "ok": False, "reason": "flat or ambiguous step response"}
    direction = 1.0 if delta >= 0.0 else -1.0
    diffs = np.diff(voltage)
    active = np.abs(diffs) > max(abs(delta) * 1e-5, 1e-12)
    monotonic_fraction = 1.0
    if int(np.count_nonzero(active)):
        monotonic_fraction = float(np.count_nonzero(direction * diffs[active] >= 0.0) / np.count_nonzero(active))
    if direction > 0.0:
        normalized_overshoot = max(0.0, float(np.nanmax(voltage)) - final) / max(abs(delta), 1e-15)
    else:
        normalized_overshoot = max(0.0, final - float(np.nanmin(voltage))) / max(abs(delta), 1e-15)
    target_time = float(time[0] + tau)
    if target_time > float(time[-1]):
        return {"name": "loaded_rc_lowpass_step_response", "ok": False, "reason": "run is shorter than one loaded RC time constant"}
    one_tau_voltage = float(np.interp(target_time, time, voltage))
    one_tau_fraction = (one_tau_voltage - initial) / delta
    progress = (voltage - initial) / delta
    fit_mask = (progress > 0.05) & (progress < 0.95) & np.isfinite(progress)
    fitted_tau = None
    tau_relative_error = None
    if int(np.count_nonzero(fit_mask)) >= 8:
        fit_time = time[fit_mask] - float(time[0])
        fit_y = np.log(np.clip(1.0 - progress[fit_mask], 1e-12, 1.0))
        coeff = np.polyfit(fit_time, fit_y, 1)
        if coeff[0] < 0:
            fitted_tau = float(-1.0 / coeff[0])
            tau_relative_error = abs(fitted_tau - tau) / tau
    ok = (
        monotonic_fraction >= 0.97
        and normalized_overshoot <= 0.05
        and 0.55 <= one_tau_fraction <= 0.72
        and (final_relative_error is None or final_relative_error <= 0.05)
        and (tau_relative_error is None or tau_relative_error <= 0.10)
    )
    return {
        "name": "loaded_rc_lowpass_step_response",
        "ok": ok,
        "trace": f"V({out})",
        "input_trace": f"V({inp})" if input_voltage is not None else "",
        "expected_loaded_tau_s": tau,
        "fitted_tau_s": fitted_tau,
        "relative_tau_error": tau_relative_error,
        "expected_dc_gain": dc_gain,
        "expected_final_voltage_v": expected_final,
        "tail_final_voltage_v": final,
        "final_relative_error": final_relative_error,
        "one_tau_voltage_v": one_tau_voltage,
        "one_tau_fraction": float(one_tau_fraction),
        "monotonic_fraction": monotonic_fraction,
        "normalized_overshoot": normalized_overshoot,
        "expected": "loaded RC low-pass step should settle to the divider DC gain with tau=(Rseries||Rload)*C",
    }


def _monotonic_settling_check(y: Any, out: str) -> dict[str, Any]:
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "monotonic_settling", "ok": False, "reason": f"numpy unavailable: {exc}"}
    arr = np.real(np.asarray(y)).astype(float)
    arr = arr[np.isfinite(arr)]
    if arr.size < 5:
        return {"name": "monotonic_settling", "ok": False, "reason": "too few points"}
    span = float(np.nanmax(arr) - np.nanmin(arr))
    delta = float(arr[-1] - arr[0])
    if span <= 1e-12 or abs(delta) <= 1e-12:
        return {"name": "monotonic_settling", "ok": False, "reason": "flat or ambiguous settling waveform"}
    sign = 1.0 if delta >= 0 else -1.0
    diffs = np.diff(arr)
    tol = max(span * 1e-4, 1e-12)
    active = np.abs(diffs) > tol
    if int(np.count_nonzero(active)) == 0:
        fraction = 1.0
    else:
        fraction = float(np.count_nonzero(sign * diffs[active] >= 0.0) / np.count_nonzero(active))
    final = float(arr[-1])
    if sign > 0:
        overshoot = max(0.0, float(np.nanmax(arr)) - final) / span
    else:
        overshoot = max(0.0, final - float(np.nanmin(arr))) / span
    ok = fraction >= 0.9 and overshoot <= 0.15
    return {
        "name": "monotonic_settling",
        "ok": ok,
        "trace": f"V({out})",
        "same_direction_fraction": fraction,
        "normalized_overshoot": overshoot,
        "start": float(arr[0]),
        "end": final,
    }


def _highpass_return_check(y: Any, out: str) -> dict[str, Any]:
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "highpass_return", "ok": False, "reason": f"numpy unavailable: {exc}"}
    arr = np.real(np.asarray(y)).astype(float)
    arr = arr[np.isfinite(arr)]
    if arr.size < 5:
        return {"name": "highpass_return", "ok": False, "reason": "too few points"}
    start = float(arr[0])
    end = float(arr[-1])
    peak = float(np.nanmax(np.abs(arr - start)))
    residual = abs(end - start)
    ratio = residual / max(peak, 1e-12)
    return {
        "name": "highpass_return_to_reference",
        "ok": ratio <= 0.2,
        "trace": f"V({out})",
        "residual_to_peak_ratio": ratio,
        "start": start,
        "end": end,
    }


def _rc_highpass_step_return_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    x = waveform.get("x")
    if y is None or x is None:
        return {"name": "rc_highpass_step_return", "ok": False, "reason": f"missing time axis or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "rc_highpass_step_return", "ok": False, "reason": "transient time-axis waveform required"}
    tau = _expected_rc_tau(explanation)
    if tau is None or tau <= 0.0:
        return {"name": "rc_highpass_step_return", "ok": False, "reason": "missing rc_tau equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "rc_highpass_step_return", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    voltage = np.real(np.asarray(y)).astype(float)
    n = min(time.size, voltage.size)
    if n < 32:
        return {"name": "rc_highpass_step_return", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    voltage = voltage[:n]
    finite = np.isfinite(time) & np.isfinite(voltage)
    time = time[finite]
    voltage = voltage[finite]
    if time.size < 32:
        return {"name": "rc_highpass_step_return", "ok": False, "reason": "too few finite points"}
    base_n = max(3, min(24, int(0.08 * voltage.size)))
    baseline = float(np.median(voltage[-base_n:]))
    centered = voltage - baseline
    search_n = max(8, int(0.35 * centered.size))
    peak_index = int(np.argmax(np.abs(centered[:search_n])))
    peak = float(centered[peak_index])
    if abs(peak) <= 1e-12:
        return {"name": "rc_highpass_step_return", "ok": False, "reason": "no clear high-pass edge lobe"}
    time_decay = time[peak_index:] - float(time[peak_index])
    normalized = centered[peak_index:] / peak
    sign_crossings = np.flatnonzero(normalized < -0.05)
    lobe_end = int(sign_crossings[0]) if sign_crossings.size else normalized.size
    if lobe_end < 8:
        return {"name": "rc_highpass_step_return", "ok": False, "reason": "edge lobe too short before polarity reversal"}
    lobe_time = time_decay[:lobe_end]
    lobe_norm = normalized[:lobe_end]
    if tau > float(lobe_time[-1]):
        return {"name": "rc_highpass_step_return", "ok": False, "reason": "first high-pass lobe is shorter than one RC time constant"}
    one_tau_fraction = float(np.interp(tau, lobe_time, lobe_norm))
    abs_norm = np.abs(lobe_norm)
    diffs = np.diff(abs_norm)
    active = np.abs(diffs) > 1e-5
    monotonic_decay_fraction = 1.0
    if int(np.count_nonzero(active)):
        monotonic_decay_fraction = float(np.count_nonzero(diffs[active] <= 0.0) / np.count_nonzero(active))
    fit_mask = (lobe_norm > 0.05) & (lobe_norm < 0.95) & np.isfinite(lobe_norm)
    fitted_tau = None
    tau_relative_error = None
    if int(np.count_nonzero(fit_mask)) >= 8:
        fit_time = lobe_time[fit_mask]
        fit_y = np.log(np.clip(lobe_norm[fit_mask], 1e-12, 1.0))
        coeff = np.polyfit(fit_time, fit_y, 1)
        if coeff[0] < 0:
            fitted_tau = float(-1.0 / coeff[0])
            tau_relative_error = abs(fitted_tau - tau) / tau
    tail_residual_ratio = float(np.median(np.abs(centered[max(0, int(0.85 * centered.size)):]))) / max(abs(peak), 1e-12)
    ok = (
        0.30 <= one_tau_fraction <= 0.43
        and monotonic_decay_fraction >= 0.95
        and tail_residual_ratio <= 0.05
        and (tau_relative_error is None or tau_relative_error <= 0.12)
    )
    return {
        "name": "rc_highpass_step_return",
        "ok": ok,
        "trace": f"V({out})",
        "expected_tau_s": tau,
        "fitted_tau_s": fitted_tau,
        "relative_tau_error": tau_relative_error,
        "baseline_v": baseline,
        "edge_peak_v": peak,
        "one_tau_fraction": one_tau_fraction,
        "tail_residual_to_peak_ratio": tail_residual_ratio,
        "monotonic_decay_fraction": monotonic_decay_fraction,
        "lobe_start_s": float(time[peak_index]),
        "lobe_end_s": float(time[peak_index + lobe_end - 1]),
        "expected": "RC high-pass step response should create an edge lobe that decays toward the DC reference with tau=R*C",
    }


def _rolloff_or_rise_check(explanation: dict[str, Any], waveform: dict[str, Any], highpass: bool = False) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    if y is None:
        return {"name": "ac_shape", "ok": False, "reason": f"missing V({out})"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "ac_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    mag = np.abs(np.asarray(y))
    mag = mag[np.isfinite(mag)]
    if mag.size < 8:
        return {"name": "ac_shape", "ok": False, "reason": "too few AC points"}
    k = max(2, int(0.15 * mag.size))
    low = float(np.nanmedian(mag[:k]))
    high = float(np.nanmedian(mag[-k:]))
    ratio = high / max(low, 1e-18)
    ok = ratio >= 1.25 if highpass else ratio <= 0.8
    return {
        "name": "highpass_rise" if highpass else "lowpass_or_compensation_rolloff",
        "ok": ok,
        "trace": f"V({out})",
        "low_band_median": low,
        "high_band_median": high,
        "high_to_low_ratio": ratio,
    }


def _opamp_feedback_compensation_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    if not _looks_like_frequency_axis(waveform):
        return {"name": "opamp_feedback_compensation_loop_shape", "ok": False, "reason": "AC frequency-axis waveform required"}
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    sum_node = ""
    comp_cap = ""
    if isinstance(roles, dict):
        sum_node = next(
            (
                str(node) for node, role in roles.items()
                if "summing" in str(role).lower()
                and ("feedback node" in str(role).lower() or "inverting" in str(role).lower())
            ),
            "",
        )
        comp_cap = next(
            (
                str(name) for name, role in roles.items()
                if "feedback/compensation path" in str(role).lower()
            ),
            "",
        )
    sum_node = sum_node or "nfb"
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    feedback = _trace_for_node(waveform, sum_node)
    if x is None or y is None or feedback is None:
        return {
            "name": "opamp_feedback_compensation_loop_shape",
            "ok": False,
            "reason": f"missing V({inp}), V({out}), or V({sum_node})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "opamp_feedback_compensation_loop_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    freq = np.asarray(waveform.get("x", []), dtype=float)
    xa = np.asarray(x)
    ya = np.asarray(y)
    fa = np.asarray(feedback)
    n = min(freq.size, xa.size, ya.size, fa.size)
    if n < 16:
        return {"name": "opamp_feedback_compensation_loop_shape", "ok": False, "reason": "too few AC points"}
    freq = freq[:n]
    xa = xa[:n]
    ya = ya[:n]
    fa = fa[:n]
    finite = (
        np.isfinite(freq)
        & (freq > 0.0)
        & np.isfinite(np.real(xa))
        & np.isfinite(np.imag(xa))
        & np.isfinite(np.real(ya))
        & np.isfinite(np.imag(ya))
        & np.isfinite(np.real(fa))
        & np.isfinite(np.imag(fa))
        & (np.abs(xa) > 1e-18)
    )
    if int(np.count_nonzero(finite)) < 16:
        return {"name": "opamp_feedback_compensation_loop_shape", "ok": False, "reason": "too few finite AC transfer points"}
    freq = freq[finite]
    xa = xa[finite]
    ya = ya[finite]
    fa = fa[finite]
    gain = ya / xa
    gain_mag = np.abs(gain)
    tracking_error = np.abs((xa - fa) / xa)
    k = max(3, int(0.12 * gain_mag.size))
    low_gain = float(np.nanmedian(gain_mag[:k]))
    high_gain = float(np.nanmedian(gain_mag[-k:]))
    high_to_low = high_gain / max(low_gain, 1e-18)
    low_tracking_error = float(np.nanmedian(tracking_error[:k]))
    high_tracking_error = float(np.nanmedian(tracking_error[-k:]))
    expected_gain = _expected_low_frequency_gain(explanation)
    gain_error = None
    gain_ok = True
    if expected_gain is not None:
        expected_mag = abs(expected_gain)
        gain_error = abs(low_gain - expected_mag) / max(expected_mag, 1e-18)
        gain_ok = gain_error <= 0.25
    pole = _expected_pwm_scalar(explanation, "feedback_pole", "Hz")
    pole_ratio = None
    pole_sample = None
    pole_ok = True
    if pole is not None and pole > 0.0 and freq.size:
        pole_index = int(np.nanargmin(np.abs(np.log(freq / pole))))
        pole_sample = float(freq[pole_index])
        pole_ratio = float(gain_mag[pole_index] / max(low_gain, 1e-18))
        pole_ok = 0.45 <= pole_ratio <= 0.95
    cf_current_ratio = None
    cf_current_low = None
    cf_current_high = None
    cf_current_ok = True
    if comp_cap:
        cf_current = _trace(waveform, f"I({comp_cap})")
        if cf_current is not None:
            cfa = np.asarray(cf_current)[:n][finite]
            if cfa.size >= 16:
                cf_mag = np.abs(cfa)
                cf_current_low = float(np.nanmedian(cf_mag[:k]))
                cf_current_high = float(np.nanmedian(cf_mag[-k:]))
                cf_current_ratio = cf_current_high / max(cf_current_low, 1e-30)
                cf_current_ok = cf_current_high > max(25.0 * cf_current_low, 1e-10)
    tracking_ok = low_tracking_error <= 0.05 and high_tracking_error <= 0.05
    rolloff_ok = high_to_low <= 0.35
    ok = gain_ok and rolloff_ok and pole_ok and tracking_ok and cf_current_ok
    return {
        "name": "opamp_feedback_compensation_loop_shape",
        "ok": ok,
        "trace_ratio": f"V({out})/V({inp})",
        "feedback_trace": f"V({sum_node})/V({inp})",
        "compensation_current_trace": f"I({comp_cap})" if comp_cap else "",
        "low_band_gain_abs": low_gain,
        "expected_low_frequency_gain": expected_gain,
        "relative_low_gain_error": gain_error,
        "high_band_gain_abs": high_gain,
        "high_to_low_ratio": high_to_low,
        "expected_feedback_pole_hz": pole,
        "nearest_pole_sample_hz": pole_sample,
        "gain_at_pole_to_low_gain_ratio": pole_ratio,
        "low_band_summing_node_tracking_error": low_tracking_error,
        "high_band_summing_node_tracking_error": high_tracking_error,
        "compensation_current_low_abs": cf_current_low,
        "compensation_current_high_abs": cf_current_high,
        "compensation_current_high_to_low_ratio": cf_current_ratio,
        "expected": "closed-loop rolloff from the feedback capacitor while the summing node tracks the input error small",
    }


def _opamp_inverting_integrator_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    sum_node = ""
    feedback_cap = ""
    if isinstance(roles, dict):
        sum_node = next(
            (
                str(node) for node, role in roles.items()
                if "summing node" in str(role).lower()
                and (
                    str(role).lower().startswith("inverting")
                    or str(role).lower().startswith("virtual")
                    or " / virtual ground" in str(role).lower()
                )
            ),
            "",
        )
        feedback_cap = next(
            (
                str(name) for name, role in roles.items()
                if "feedback capacitor" in str(role).lower()
                and "integrating" in str(role).lower()
            ),
            "",
        )
    sum_node = sum_node or "nsum"
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    summing = _trace_for_node(waveform, sum_node)
    if x is None or y is None or summing is None:
        return {
            "name": "opamp_inverting_integrator_shape",
            "ok": False,
            "reason": f"missing V({inp}), V({out}), or V({sum_node})",
        }
    tau = _expected_pwm_scalar(explanation, "detected_integration_time_constant", "s")
    if tau is None or tau <= 0.0:
        return {"name": "opamp_inverting_integrator_shape", "ok": False, "reason": "missing detected_integration_time_constant equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "opamp_inverting_integrator_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    if not _looks_like_frequency_axis(waveform):
        return _opamp_inverting_integrator_transient_shape_check(
            waveform,
            inp=inp,
            out=out,
            sum_node=sum_node,
            feedback_cap=feedback_cap,
            tau=tau,
        )
    freq = np.asarray(waveform.get("x", []), dtype=float)
    xa = np.asarray(x)
    ya = np.asarray(y)
    sa = np.asarray(summing)
    n = min(freq.size, xa.size, ya.size, sa.size)
    if n < 16:
        return {"name": "opamp_inverting_integrator_shape", "ok": False, "reason": "too few AC points"}
    freq = freq[:n]
    xa = xa[:n]
    ya = ya[:n]
    sa = sa[:n]
    finite = (
        np.isfinite(freq)
        & (freq > 0.0)
        & np.isfinite(np.real(xa))
        & np.isfinite(np.imag(xa))
        & np.isfinite(np.real(ya))
        & np.isfinite(np.imag(ya))
        & np.isfinite(np.real(sa))
        & np.isfinite(np.imag(sa))
        & (np.abs(xa) > 1e-18)
    )
    if int(np.count_nonzero(finite)) < 16:
        return {"name": "opamp_inverting_integrator_shape", "ok": False, "reason": "too few finite AC transfer points"}
    freq = freq[finite]
    xa = xa[finite]
    ya = ya[finite]
    sa = sa[finite]
    ratio = ya / xa
    mag = np.abs(ratio)
    phase = np.angle(ratio, deg=True)
    k = max(3, int(0.12 * mag.size))
    low_mag = float(np.nanmedian(mag[:k]))
    high_mag = float(np.nanmedian(mag[-k:]))
    high_to_low = high_mag / max(low_mag, 1e-18)
    start = max(0, int(0.15 * mag.size))
    stop = min(mag.size, max(start + 1, int(0.85 * mag.size)))
    central_mag = mag[start:stop]
    central_freq = freq[start:stop]
    central_phase = phase[start:stop]
    gain_frequency_product = central_mag * central_freq
    measured_product = float(np.nanmedian(gain_frequency_product))
    expected_product = 1.0 / (2.0 * math.pi * tau)
    product_relative_error = abs(measured_product - expected_product) / max(expected_product, 1e-18)
    p10 = float(np.nanpercentile(gain_frequency_product, 10.0))
    p90 = float(np.nanpercentile(gain_frequency_product, 90.0))
    product_spread_ratio = (p90 - p10) / max(measured_product, 1e-18)
    phase_errors = np.abs(((central_phase - 90.0 + 180.0) % 360.0) - 180.0)
    phase_error = float(np.nanmedian(phase_errors))
    summing_ratio = np.abs(sa / xa)
    summing_ratio_central = summing_ratio[start:stop]
    max_summing_ratio = float(np.nanmax(summing_ratio_central))
    cf_current_low = None
    cf_current_mid = None
    cf_current_high = None
    cf_current_flatness = None
    cf_current_ok = True
    if feedback_cap:
        cf_current = _trace(waveform, f"I({feedback_cap})")
        if cf_current is not None:
            cfa = np.asarray(cf_current)[:n][finite]
            if cfa.size >= 16:
                cf_mag = np.abs(cfa)
                cf_current_low = float(np.nanmedian(cf_mag[:k]))
                cf_current_mid = float(np.nanmedian(cf_mag[start:stop]))
                cf_current_high = float(np.nanmedian(cf_mag[-k:]))
                current_p10 = float(np.nanpercentile(cf_mag[start:stop], 10.0))
                current_p90 = float(np.nanpercentile(cf_mag[start:stop], 90.0))
                cf_current_flatness = current_p90 / max(current_p10, 1e-30)
                cf_current_ok = cf_current_flatness <= 2.5
    ok = (
        high_to_low <= 0.01
        and product_relative_error <= 0.20
        and product_spread_ratio <= 0.25
        and phase_error <= 15.0
        and max_summing_ratio <= 1e-3
        and cf_current_ok
    )
    return {
        "name": "opamp_inverting_integrator_shape",
        "ok": ok,
        "trace_ratio": f"V({out})/V({inp})",
        "summing_trace": f"V({sum_node})/V({inp})",
        "feedback_current_trace": f"I({feedback_cap})" if feedback_cap else "",
        "low_band_gain_abs": low_mag,
        "high_band_gain_abs": high_mag,
        "high_to_low_ratio": high_to_low,
        "detected_integration_time_constant_s": tau,
        "expected_gain_frequency_product_hz": expected_product,
        "measured_gain_frequency_product_hz": measured_product,
        "gain_frequency_product_relative_error": product_relative_error,
        "gain_frequency_product_spread_ratio": product_spread_ratio,
        "median_phase_error_from_plus_90_deg": phase_error,
        "max_summing_node_to_input_ratio": max_summing_ratio,
        "feedback_cap_current_low_abs": cf_current_low,
        "feedback_cap_current_mid_abs": cf_current_mid,
        "feedback_cap_current_high_abs": cf_current_high,
        "feedback_cap_current_flatness_p90_to_p10": cf_current_flatness,
        "expected": "inverting integrator should have |Vout/Vin| proportional to 1/f, about +90 deg phase, and a virtual-ground summing node",
    }


def _opamp_inverting_integrator_transient_shape_check(
    waveform: dict[str, Any],
    *,
    inp: str,
    out: str,
    sum_node: str,
    feedback_cap: str,
    tau: float,
) -> dict[str, Any]:
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    summing = _trace_for_node(waveform, sum_node)
    if x is None or y is None or summing is None:
        return {
            "name": "opamp_inverting_integrator_transient_ramp_shape",
            "ok": False,
            "reason": f"missing time axis, V({inp}), V({out}), or V({sum_node})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "opamp_inverting_integrator_transient_ramp_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}

    time = np.asarray(waveform.get("x", []), dtype=float)
    vin = np.real(np.asarray(x)).astype(float)
    vout = np.real(np.asarray(y)).astype(float)
    vsum = np.real(np.asarray(summing)).astype(float)
    n = min(time.size, vin.size, vout.size, vsum.size)
    if n < 64:
        return {"name": "opamp_inverting_integrator_transient_ramp_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    vin = vin[:n]
    vout = vout[:n]
    vsum = vsum[:n]
    finite = np.isfinite(time) & np.isfinite(vin) & np.isfinite(vout) & np.isfinite(vsum)
    time = time[finite]
    vin = vin[finite]
    vout = vout[finite]
    vsum = vsum[finite]
    if time.size < 64:
        return {"name": "opamp_inverting_integrator_transient_ramp_shape", "ok": False, "reason": "too few finite transient points"}

    vin_low = float(np.nanpercentile(vin, 10.0))
    vin_high = float(np.nanpercentile(vin, 90.0))
    vin_swing = vin_high - vin_low
    if vin_swing <= 1e-6:
        return {"name": "opamp_inverting_integrator_transient_ramp_shape", "ok": False, "reason": "input does not switch enough for a transient integrator ramp check"}
    low_mask = vin <= vin_low + 0.20 * vin_swing
    high_mask = vin >= vin_high - 0.20 * vin_swing

    def best_segment(mask: Any) -> tuple[int, int] | None:
        indexes = np.flatnonzero(mask)
        if indexes.size < 8:
            return None
        splits = np.where(np.diff(indexes) > 1)[0] + 1
        segments = np.split(indexes, splits)
        segments = [segment for segment in segments if segment.size >= 8]
        if not segments:
            return None
        segment = max(segments, key=lambda item: item.size)
        lo = int(segment[0] + 0.20 * segment.size)
        hi = int(segment[0] + 0.80 * segment.size)
        if hi - lo < 8:
            lo = int(segment[0])
            hi = int(segment[-1]) + 1
        return lo, hi

    def fit_interval(mask: Any) -> dict[str, Any] | None:
        segment = best_segment(mask)
        if segment is None:
            return None
        lo, hi = segment
        fit_time = time[lo:hi]
        fit_out = vout[lo:hi]
        fit_in = vin[lo:hi]
        if fit_time.size < 8 or float(fit_time[-1] - fit_time[0]) <= 0.0:
            return None
        coeff = np.polyfit(fit_time, fit_out, 1)
        fitted = coeff[0] * fit_time + coeff[1]
        residual = fit_out - fitted
        ss_res = float(np.sum(residual ** 2))
        centered = fit_out - float(np.mean(fit_out))
        ss_tot = float(np.sum(centered ** 2))
        r_squared = 1.0 - ss_res / max(ss_tot, 1e-30)
        vin_avg = float(np.nanmedian(fit_in))
        expected_slope = -vin_avg / tau
        fitted_slope = float(coeff[0])
        rel_error = abs(fitted_slope - expected_slope) / max(abs(expected_slope), 1e-15)
        return {
            "fit_start_s": float(fit_time[0]),
            "fit_end_s": float(fit_time[-1]),
            "input_level_v": vin_avg,
            "fitted_slope_v_per_s": fitted_slope,
            "expected_slope_v_per_s": expected_slope,
            "relative_slope_error": rel_error,
            "r_squared": r_squared,
        }

    low_fit = fit_interval(low_mask)
    high_fit = fit_interval(high_mask)
    if low_fit is None or high_fit is None:
        return {"name": "opamp_inverting_integrator_transient_ramp_shape", "ok": False, "reason": "could not isolate both input polarity plateaus"}

    vout_pp = float(np.nanmax(vout) - np.nanmin(vout))
    virtual_ground_abs_max = float(np.nanmax(np.abs(vsum)))
    virtual_ground_to_input = virtual_ground_abs_max / max(abs(vin_low), abs(vin_high), 1e-15)
    slope_sign_flip = low_fit["fitted_slope_v_per_s"] * high_fit["fitted_slope_v_per_s"] < 0.0
    expected_signs_match = (
        low_fit["fitted_slope_v_per_s"] * low_fit["expected_slope_v_per_s"] > 0.0
        and high_fit["fitted_slope_v_per_s"] * high_fit["expected_slope_v_per_s"] > 0.0
    )
    cf_current_low = None
    cf_current_high = None
    cf_current_high_to_low_ratio = None
    cf_current_ok = True
    if feedback_cap:
        cf_current = _trace(waveform, f"I({feedback_cap})")
        if cf_current is not None:
            cfa = np.real(np.asarray(cf_current)).astype(float)[:n][finite]
            low_seg = best_segment(low_mask)
            high_seg = best_segment(high_mask)
            if low_seg is not None and high_seg is not None and cfa.size == time.size:
                low_cf = float(np.nanmedian(np.abs(cfa[low_seg[0]:low_seg[1]])))
                high_cf = float(np.nanmedian(np.abs(cfa[high_seg[0]:high_seg[1]])))
                cf_current_low = low_cf
                cf_current_high = high_cf
                cf_current_high_to_low_ratio = high_cf / max(low_cf, 1e-15)
                cf_current_ok = min(low_cf, high_cf) >= 1.0e-7 and 0.80 <= cf_current_high_to_low_ratio <= 1.25
    ok = (
        low_fit["relative_slope_error"] <= 0.08
        and high_fit["relative_slope_error"] <= 0.08
        and low_fit["r_squared"] >= 0.999
        and high_fit["r_squared"] >= 0.999
        and slope_sign_flip
        and expected_signs_match
        and vout_pp >= 0.6
        and virtual_ground_to_input <= 2.0e-3
        and cf_current_ok
    )
    return {
        "name": "opamp_inverting_integrator_transient_ramp_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "summing_trace": f"V({sum_node})",
        "feedback_current_trace": f"I({feedback_cap})" if feedback_cap else "",
        "detected_integration_time_constant_s": tau,
        "low_input_interval": low_fit,
        "high_input_interval": high_fit,
        "output_peak_to_peak_v": vout_pp,
        "virtual_ground_abs_max_v": virtual_ground_abs_max,
        "virtual_ground_to_input_ratio": virtual_ground_to_input,
        "slope_sign_flip": slope_sign_flip,
        "expected_slope_signs_match": expected_signs_match,
        "feedback_cap_current_low_abs_a": cf_current_low,
        "feedback_cap_current_high_abs_a": cf_current_high,
        "feedback_cap_current_high_to_low_abs_ratio": cf_current_high_to_low_ratio,
        "expected": "transient inverting integrator should convert each input plateau into an opposite-signed linear output ramp with slope -Vin/(Rin*Cf)",
    }


def _opamp_inverting_differentiator_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    sum_node = ""
    input_cap = ""
    feedback_res = ""
    if isinstance(roles, dict):
        sum_node = next(
            (
                str(node) for node, role in roles.items()
                if "summing node" in str(role).lower()
                and (
                    str(role).lower().startswith("inverting")
                    or str(role).lower().startswith("virtual")
                    or " / virtual ground" in str(role).lower()
                )
            ),
            "",
        )
        input_cap = next(
            (
                str(name) for name, role in roles.items()
                if "input capacitor" in str(role).lower()
                and "dvin/dt" in str(role).lower()
            ),
            "",
        )
        feedback_res = next(
            (
                str(name) for name, role in roles.items()
                if "feedback resistor" in str(role).lower()
                and "current into output voltage" in str(role).lower()
            ),
            "",
        )
    sum_node = sum_node or "nsum"
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    summing = _trace_for_node(waveform, sum_node)
    if x is None or y is None or summing is None:
        return {
            "name": "opamp_inverting_differentiator_shape",
            "ok": False,
            "reason": f"missing V({inp}), V({out}), or V({sum_node})",
        }
    tau = _expected_pwm_scalar(explanation, "detected_differentiation_time_constant", "s")
    if tau is None or tau <= 0.0:
        return {"name": "opamp_inverting_differentiator_shape", "ok": False, "reason": "missing detected_differentiation_time_constant equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "opamp_inverting_differentiator_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    if not _looks_like_frequency_axis(waveform):
        return _opamp_inverting_differentiator_transient_edge_check(
            explanation,
            waveform,
            inp=inp,
            out=out,
            sum_node=sum_node,
            input_cap=input_cap,
            feedback_res=feedback_res,
            tau=tau,
        )
    freq = np.asarray(waveform.get("x", []), dtype=float)
    xa = np.asarray(x)
    ya = np.asarray(y)
    sa = np.asarray(summing)
    n = min(freq.size, xa.size, ya.size, sa.size)
    if n < 16:
        return {"name": "opamp_inverting_differentiator_shape", "ok": False, "reason": "too few AC points"}
    freq = freq[:n]
    xa = xa[:n]
    ya = ya[:n]
    sa = sa[:n]
    finite = (
        np.isfinite(freq)
        & (freq > 0.0)
        & np.isfinite(np.real(xa))
        & np.isfinite(np.imag(xa))
        & np.isfinite(np.real(ya))
        & np.isfinite(np.imag(ya))
        & np.isfinite(np.real(sa))
        & np.isfinite(np.imag(sa))
        & (np.abs(xa) > 1e-18)
    )
    if int(np.count_nonzero(finite)) < 16:
        return {"name": "opamp_inverting_differentiator_shape", "ok": False, "reason": "too few finite AC transfer points"}
    freq = freq[finite]
    xa = xa[finite]
    ya = ya[finite]
    sa = sa[finite]
    ratio = ya / xa
    mag = np.abs(ratio)
    phase = np.angle(ratio, deg=True)
    k = max(3, int(0.12 * mag.size))
    low_mag = float(np.nanmedian(mag[:k]))
    high_mag = float(np.nanmedian(mag[-k:]))
    high_to_low = high_mag / max(low_mag, 1e-18)
    start = max(0, int(0.15 * mag.size))
    stop = min(mag.size, max(start + 1, int(0.85 * mag.size)))
    central_mag = mag[start:stop]
    central_freq = freq[start:stop]
    central_phase = phase[start:stop]
    gain_per_frequency = central_mag / central_freq
    measured_gain_per_frequency = float(np.nanmedian(gain_per_frequency))
    expected_gain_per_frequency = 2.0 * math.pi * tau
    gain_per_frequency_relative_error = abs(measured_gain_per_frequency - expected_gain_per_frequency) / max(expected_gain_per_frequency, 1e-18)
    p10 = float(np.nanpercentile(gain_per_frequency, 10.0))
    p90 = float(np.nanpercentile(gain_per_frequency, 90.0))
    gain_per_frequency_spread_ratio = (p90 - p10) / max(measured_gain_per_frequency, 1e-18)
    phase_errors = np.abs(((central_phase + 90.0 + 180.0) % 360.0) - 180.0)
    phase_error = float(np.nanmedian(phase_errors))
    summing_ratio = np.abs(sa / xa)
    summing_ratio_central = summing_ratio[start:stop]
    max_summing_ratio = float(np.nanmax(summing_ratio_central))
    components = explanation.get("components", [])
    feedback_resistance = None
    if feedback_res and isinstance(components, list):
        for component in components:
            if isinstance(component, dict) and str(component.get("name", "")) == feedback_res:
                feedback_resistance = _parse_numeric_value(str(component.get("value", "")))
                break
    cap_current_low = None
    cap_current_mid = None
    cap_current_high = None
    cap_current_high_to_low = None
    cap_current_per_frequency_spread = None
    transresistance_mid = None
    transresistance_relative_error = None
    cap_current_ok = True
    transresistance_ok = True
    if input_cap:
        cap_current = _trace(waveform, f"I({input_cap})")
        if cap_current is not None:
            ca = np.asarray(cap_current)[:n][finite]
            if ca.size >= 16:
                current_mag = np.abs(ca)
                cap_current_low = float(np.nanmedian(current_mag[:k]))
                cap_current_mid = float(np.nanmedian(current_mag[start:stop]))
                cap_current_high = float(np.nanmedian(current_mag[-k:]))
                cap_current_high_to_low = cap_current_high / max(cap_current_low, 1e-30)
                current_per_frequency = current_mag[start:stop] / central_freq
                current_p10 = float(np.nanpercentile(current_per_frequency, 10.0))
                current_p90 = float(np.nanpercentile(current_per_frequency, 90.0))
                cap_current_per_frequency_spread = (current_p90 - current_p10) / max(float(np.nanmedian(current_per_frequency)), 1e-30)
                cap_current_ok = cap_current_high_to_low >= 100.0 and cap_current_per_frequency_spread <= 0.25
                if feedback_resistance is not None and feedback_resistance > 0.0:
                    transresistance = np.abs(ya / np.where(np.abs(ca) > 1e-30, ca, np.nan))
                    transresistance_mid = float(np.nanmedian(transresistance[start:stop]))
                    transresistance_relative_error = abs(transresistance_mid - feedback_resistance) / feedback_resistance
                    transresistance_ok = transresistance_relative_error <= 0.05
    ok = (
        high_to_low >= 100.0
        and gain_per_frequency_relative_error <= 0.20
        and gain_per_frequency_spread_ratio <= 0.25
        and phase_error <= 15.0
        and max_summing_ratio <= 1e-3
        and cap_current_ok
        and transresistance_ok
    )
    return {
        "name": "opamp_inverting_differentiator_shape",
        "ok": ok,
        "trace_ratio": f"V({out})/V({inp})",
        "summing_trace": f"V({sum_node})/V({inp})",
        "input_current_trace": f"I({input_cap})" if input_cap else "",
        "low_band_gain_abs": low_mag,
        "high_band_gain_abs": high_mag,
        "high_to_low_ratio": high_to_low,
        "detected_differentiation_time_constant_s": tau,
        "expected_gain_per_frequency_s": expected_gain_per_frequency,
        "measured_gain_per_frequency_s": measured_gain_per_frequency,
        "gain_per_frequency_relative_error": gain_per_frequency_relative_error,
        "gain_per_frequency_spread_ratio": gain_per_frequency_spread_ratio,
        "median_phase_error_from_minus_90_deg": phase_error,
        "max_summing_node_to_input_ratio": max_summing_ratio,
        "input_cap_current_low_abs": cap_current_low,
        "input_cap_current_mid_abs": cap_current_mid,
        "input_cap_current_high_abs": cap_current_high,
        "input_cap_current_high_to_low_ratio": cap_current_high_to_low,
        "input_cap_current_per_frequency_spread_ratio": cap_current_per_frequency_spread,
        "expected_feedback_resistance_ohm": feedback_resistance,
        "measured_vout_to_input_cap_current_abs_ohm": transresistance_mid,
        "transresistance_relative_error": transresistance_relative_error,
        "expected": "inverting differentiator should have |Vout/Vin| proportional to f, about -90 deg phase, and a virtual-ground summing node",
    }


def _opamp_inverting_differentiator_transient_edge_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
    *,
    inp: str,
    out: str,
    sum_node: str,
    input_cap: str,
    feedback_res: str,
    tau: float,
) -> dict[str, Any]:
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    summing = _trace_for_node(waveform, sum_node)
    if x is None or y is None or summing is None:
        return {
            "name": "opamp_inverting_differentiator_transient_edge_shape",
            "ok": False,
            "reason": f"missing V({inp}), V({out}), or V({sum_node})",
        }
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "opamp_inverting_differentiator_transient_edge_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    t = np.asarray(waveform.get("x", []), dtype=float)
    xa = np.asarray(x, dtype=float)
    ya = np.asarray(y, dtype=float)
    sa = np.asarray(summing, dtype=float)
    n = min(t.size, xa.size, ya.size, sa.size)
    if n < 32:
        return {"name": "opamp_inverting_differentiator_transient_edge_shape", "ok": False, "reason": "too few transient points"}
    t = t[:n]
    xa = xa[:n]
    ya = ya[:n]
    sa = sa[:n]
    finite = np.isfinite(t) & np.isfinite(xa) & np.isfinite(ya) & np.isfinite(sa)
    t = t[finite]
    xa = xa[finite]
    ya = ya[finite]
    sa = sa[finite]
    if t.size < 32:
        return {"name": "opamp_inverting_differentiator_transient_edge_shape", "ok": False, "reason": "too few finite transient points"}
    order = np.argsort(t)
    t = t[order]
    xa = xa[order]
    ya = ya[order]
    sa = sa[order]
    keep = np.concatenate(([True], np.diff(t) > 0.0))
    t = t[keep]
    xa = xa[keep]
    ya = ya[keep]
    sa = sa[keep]
    if t.size < 32:
        return {"name": "opamp_inverting_differentiator_transient_edge_shape", "ok": False, "reason": "too few unique time points"}
    input_pp = float(np.nanmax(xa) - np.nanmin(xa))
    if input_pp <= 1e-6:
        return {"name": "opamp_inverting_differentiator_transient_edge_shape", "ok": False, "reason": "input does not swing enough for differentiator edge check"}
    dxdt = np.gradient(xa, t)
    finite_dx = dxdt[np.isfinite(dxdt)]
    if finite_dx.size < 16:
        return {"name": "opamp_inverting_differentiator_transient_edge_shape", "ok": False, "reason": "could not compute finite input slope"}
    max_abs_slope = float(np.nanmax(np.abs(finite_dx)))
    if max_abs_slope <= 1e-9:
        return {"name": "opamp_inverting_differentiator_transient_edge_shape", "ok": False, "reason": "input slope too small for differentiator edge check"}

    def _best_run(mask: Any) -> tuple[int, int] | None:
        indices = np.flatnonzero(mask)
        if indices.size < 4:
            return None
        splits = np.where(np.diff(indices) > 1)[0] + 1
        runs = np.split(indices, splits)
        runs = [run for run in runs if run.size >= 4]
        if not runs:
            return None
        run = max(runs, key=lambda values: (values.size, float(np.nanmedian(np.abs(dxdt[values])))))
        return int(run[0]), int(run[-1]) + 1

    edge_threshold = 0.35 * max_abs_slope
    rising_run = _best_run(dxdt > edge_threshold)
    falling_run = _best_run(dxdt < -edge_threshold)
    if rising_run is None or falling_run is None:
        return {"name": "opamp_inverting_differentiator_transient_edge_shape", "ok": False, "reason": "could not isolate both rising and falling input edges"}

    components = explanation.get("components", [])
    feedback_resistance = None
    if feedback_res and isinstance(components, list):
        for component in components:
            if isinstance(component, dict) and str(component.get("name", "")) == feedback_res:
                feedback_resistance = _parse_numeric_value(str(component.get("value", "")))
                break
    cin_current = _trace(waveform, f"I({input_cap})") if input_cap else None
    ca = None
    if cin_current is not None:
        try:
            ca_full = np.asarray(cin_current, dtype=float)
            if ca_full.size >= n:
                ca = ca_full[:n][finite][order][keep]
        except Exception:
            ca = None

    def _edge_metrics(run: tuple[int, int]) -> dict[str, Any]:
        start, stop = run
        width = max(stop - start, 1)
        inner_start = start + max(1, int(0.2 * width))
        inner_stop = stop - max(1, int(0.2 * width))
        if inner_stop <= inner_start:
            inner_start, inner_stop = start, stop
        sl = dxdt[inner_start:inner_stop]
        out_values = ya[inner_start:inner_stop]
        sum_values = sa[inner_start:inner_stop]
        slope = float(np.nanmedian(sl))
        output = float(np.nanmedian(out_values))
        expected_output = -tau * slope
        relative_output_error = abs(output - expected_output) / max(abs(expected_output), 1e-18)
        result: dict[str, Any] = {
            "start_s": float(t[start]),
            "end_s": float(t[max(start, stop - 1)]),
            "input_slope_v_per_s": slope,
            "median_output_v": output,
            "expected_output_v": expected_output,
            "relative_output_error": relative_output_error,
            "summing_abs_median_v": float(np.nanmedian(np.abs(sum_values))),
        }
        if ca is not None and ca.size == t.size:
            current_values = ca[inner_start:inner_stop]
            current = float(np.nanmedian(current_values))
            result["input_cap_current_a"] = current
            if feedback_resistance is not None and abs(current) > 1e-15:
                transresistance = -output / current
                result["vout_to_input_cap_current_transresistance_ohm"] = transresistance
                result["transresistance_relative_error"] = abs(transresistance - feedback_resistance) / feedback_resistance
        return result

    rising = _edge_metrics(rising_run)
    falling = _edge_metrics(falling_run)
    plateau_mask = np.abs(dxdt) < 0.08 * max_abs_slope
    if int(np.count_nonzero(plateau_mask)) >= 8:
        plateau_output_abs_p95 = float(np.nanpercentile(np.abs(ya[plateau_mask]), 95.0))
    else:
        plateau_output_abs_p95 = float("nan")
    min_edge_output = min(abs(float(rising["median_output_v"])), abs(float(falling["median_output_v"])))
    plateau_to_edge_ratio = plateau_output_abs_p95 / max(min_edge_output, 1e-18)
    max_edge_summing = max(float(rising["summing_abs_median_v"]), float(falling["summing_abs_median_v"]))
    summing_to_input_ratio = max_edge_summing / max(input_pp, 1e-18)
    signs_ok = (
        float(rising["input_slope_v_per_s"]) > 0.0
        and float(rising["median_output_v"]) < 0.0
        and float(falling["input_slope_v_per_s"]) < 0.0
        and float(falling["median_output_v"]) > 0.0
    )
    current_ok = True
    transresistance_ok = True
    if "input_cap_current_a" in rising and "input_cap_current_a" in falling:
        current_ok = float(rising["input_cap_current_a"]) > 0.0 and float(falling["input_cap_current_a"]) < 0.0
    if "transresistance_relative_error" in rising and "transresistance_relative_error" in falling:
        transresistance_ok = (
            float(rising["transresistance_relative_error"]) <= 0.08
            and float(falling["transresistance_relative_error"]) <= 0.08
        )
    ok = (
        float(rising["relative_output_error"]) <= 0.08
        and float(falling["relative_output_error"]) <= 0.08
        and signs_ok
        and min_edge_output >= 0.02
        and plateau_to_edge_ratio <= 0.12
        and summing_to_input_ratio <= 1e-3
        and current_ok
        and transresistance_ok
    )
    return {
        "name": "opamp_inverting_differentiator_transient_edge_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "summing_trace": f"V({sum_node})",
        "input_current_trace": f"I({input_cap})" if input_cap else "",
        "detected_differentiation_time_constant_s": tau,
        "expected_feedback_resistance_ohm": feedback_resistance,
        "rising_edge": rising,
        "falling_edge": falling,
        "input_peak_to_peak_v": input_pp,
        "plateau_output_abs_p95_v": plateau_output_abs_p95,
        "plateau_to_edge_output_ratio": plateau_to_edge_ratio,
        "virtual_ground_edge_abs_max_v": max_edge_summing,
        "virtual_ground_to_input_ratio": summing_to_input_ratio,
        "edge_polarity_ok": signs_ok,
        "input_cap_current_signs_ok": current_ok,
        "transresistance_ok": transresistance_ok,
        "expected": "transient inverting differentiator should produce opposite-polarity output pulses during input edges, with Vout ~= -Rf*Cin*dVin/dt and near-zero output on plateaus",
    }


def _inverting_active_lowpass_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "inverting_active_lowpass_shape", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    if not _looks_like_frequency_axis(waveform):
        return _inverting_active_lowpass_transient_step_check(explanation, waveform, inp=inp, out=out)
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "inverting_active_lowpass_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.asarray(x)
    ya = np.asarray(y)
    freq = np.asarray(waveform.get("x", []), dtype=float)
    n = min(xa.size, ya.size, freq.size)
    if n < 12:
        return {"name": "inverting_active_lowpass_shape", "ok": False, "reason": "too few AC points"}
    xa = xa[:n]
    ya = ya[:n]
    freq = freq[:n]
    finite = (
        np.isfinite(freq)
        & np.isfinite(np.real(xa))
        & np.isfinite(np.imag(xa))
        & np.isfinite(np.real(ya))
        & np.isfinite(np.imag(ya))
        & (np.abs(xa) > 1e-18)
    )
    if int(np.count_nonzero(finite)) < 12:
        return {"name": "inverting_active_lowpass_shape", "ok": False, "reason": "too few finite AC transfer points"}
    freq = freq[finite]
    ratio = ya[finite] / xa[finite]
    mag = np.abs(ratio)
    k = max(3, int(0.12 * mag.size))
    low_ratio = ratio[:k]
    low_mag = float(np.nanmedian(mag[:k]))
    high_mag = float(np.nanmedian(mag[-k:]))
    high_to_low = high_mag / max(low_mag, 1e-18)
    low_phase = float(np.angle(np.nanmean(low_ratio), deg=True))
    phase_error = abs(abs(low_phase) - 180.0)
    expected_gain = _expected_low_frequency_gain(explanation)
    expected_mag = abs(expected_gain) if expected_gain is not None else None
    gain_error = None
    gain_ok = True
    if expected_mag is not None:
        gain_error = abs(low_mag - expected_mag) / max(expected_mag, 1e-18)
        gain_ok = gain_error <= 0.25
    pole = _expected_pole_frequency(explanation)
    pole_ratio = None
    pole_ok = True
    pole_frequency_sample = None
    if pole is not None and pole > 0.0 and freq.size:
        positive = freq > 0.0
        if int(np.count_nonzero(positive)) >= 3:
            log_distance = np.abs(np.log(freq[positive] / pole))
            local_index = int(np.nanargmin(log_distance))
            original_indices = np.flatnonzero(positive)
            pole_index = int(original_indices[local_index])
            pole_frequency_sample = float(freq[pole_index])
            pole_ratio = float(mag[pole_index] / max(low_mag, 1e-18))
            pole_ok = 0.45 <= pole_ratio <= 0.9
    ok = gain_ok and phase_error <= 45.0 and high_to_low <= 0.2 and pole_ok
    return {
        "name": "inverting_active_lowpass_shape",
        "ok": ok,
        "trace_ratio": f"V({out})/V({inp})",
        "low_band_gain_abs": low_mag,
        "expected_low_frequency_gain": expected_gain,
        "relative_low_gain_error": gain_error,
        "low_band_phase_deg": low_phase,
        "phase_error_from_inversion_deg": phase_error,
        "high_band_gain_abs": high_mag,
        "high_to_low_ratio": high_to_low,
        "expected_pole_frequency_hz": pole,
        "nearest_pole_sample_hz": pole_frequency_sample,
        "gain_at_pole_to_low_gain_ratio": pole_ratio,
        "expected": "inverted low-frequency gain, about -3 dB near the feedback pole, and high-frequency low-pass rolloff",
    }


def _inverting_active_lowpass_transient_step_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
    *,
    inp: str,
    out: str,
) -> dict[str, Any]:
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    roles = explanation.get("component_roles", {})
    sum_node = ""
    feedback_cap = ""
    if isinstance(roles, dict):
        sum_node = next(
            (
                str(node) for node, role in roles.items()
                if str(role).lower().startswith("virtual-ground")
                or str(role).lower().startswith("virtual ground")
                or str(role).lower().startswith("inverting summing")
                or str(role).lower().startswith("summing node")
            ),
            "",
        )
        feedback_cap = next(
            (
                str(name) for name, role in roles.items()
                if "feedback capacitor" in str(role).lower()
            ),
            "",
        )
    sum_node = sum_node or "nfb"
    summing = _trace_for_node(waveform, sum_node)
    if x is None or y is None or summing is None:
        return {
            "name": "inverting_active_lowpass_transient_step_shape",
            "ok": False,
            "reason": f"missing V({inp}), V({out}), or V({sum_node})",
        }
    expected_gain = _expected_low_frequency_gain(explanation)
    pole = _expected_pole_frequency(explanation)
    if expected_gain is None:
        return {"name": "inverting_active_lowpass_transient_step_shape", "ok": False, "reason": "missing low-frequency gain"}
    if pole is None or pole <= 0.0:
        return {"name": "inverting_active_lowpass_transient_step_shape", "ok": False, "reason": "missing active low-pass pole frequency"}
    tau = 1.0 / (2.0 * math.pi * pole)
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "inverting_active_lowpass_transient_step_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    t = np.asarray(waveform.get("x", []), dtype=float)
    xa = np.asarray(x, dtype=float)
    ya = np.asarray(y, dtype=float)
    sa = np.asarray(summing, dtype=float)
    n = min(t.size, xa.size, ya.size, sa.size)
    if n < 40:
        return {"name": "inverting_active_lowpass_transient_step_shape", "ok": False, "reason": "too few transient points"}
    t = t[:n]
    xa = xa[:n]
    ya = ya[:n]
    sa = sa[:n]
    finite = np.isfinite(t) & np.isfinite(xa) & np.isfinite(ya) & np.isfinite(sa)
    t = t[finite]
    xa = xa[finite]
    ya = ya[finite]
    sa = sa[finite]
    if t.size < 40:
        return {"name": "inverting_active_lowpass_transient_step_shape", "ok": False, "reason": "too few finite transient points"}
    order = np.argsort(t)
    t = t[order]
    xa = xa[order]
    ya = ya[order]
    sa = sa[order]
    keep = np.concatenate(([True], np.diff(t) > 0.0))
    t = t[keep]
    xa = xa[keep]
    ya = ya[keep]
    sa = sa[keep]
    if t.size < 40:
        return {"name": "inverting_active_lowpass_transient_step_shape", "ok": False, "reason": "too few unique time points"}
    input_pp = float(np.nanmax(xa) - np.nanmin(xa))
    if input_pp <= 1e-6:
        return {"name": "inverting_active_lowpass_transient_step_shape", "ok": False, "reason": "input step is too small"}
    dx = np.diff(xa)
    if dx.size < 2:
        return {"name": "inverting_active_lowpass_transient_step_shape", "ok": False, "reason": "input step cannot be located"}
    edge_index = int(np.nanargmax(np.abs(dx)))
    x_low = float(np.nanmedian(xa[: max(edge_index, 1)]))
    tail_count = max(8, int(0.15 * xa.size))
    x_high = float(np.nanmedian(xa[-tail_count:]))
    step_delta = x_high - x_low
    if abs(step_delta) <= 0.2 * input_pp:
        return {"name": "inverting_active_lowpass_transient_step_shape", "ok": False, "reason": "input step does not persist to tail"}
    target_mid = x_low + 0.5 * step_delta
    crossings = np.flatnonzero((xa[:-1] - target_mid) * (xa[1:] - target_mid) <= 0.0)
    crossings = crossings[crossings >= max(0, edge_index - 2)]
    if crossings.size:
        i = int(crossings[0])
        denom = xa[i + 1] - xa[i]
        if abs(float(denom)) > 1e-18:
            frac = float((target_mid - xa[i]) / denom)
            step_time = float(t[i] + frac * (t[i + 1] - t[i]))
        else:
            step_time = float(t[i])
    else:
        step_time = float(t[min(edge_index + 1, t.size - 1)])
    baseline_mask = t < step_time - max(5.0e-6, 0.2 * tau)
    if int(np.count_nonzero(baseline_mask)) < 4:
        baseline_mask = np.arange(t.size) < max(4, edge_index)
    tail_mask = t > step_time + 4.5 * tau
    if int(np.count_nonzero(tail_mask)) < 4:
        tail_mask = np.arange(t.size) >= max(0, t.size - tail_count)
    y_initial = float(np.nanmedian(ya[baseline_mask]))
    y_final = float(np.nanmedian(ya[tail_mask]))
    expected_final = y_initial + expected_gain * step_delta
    final_relative_error = abs(y_final - expected_final) / max(abs(expected_final - y_initial), 1e-18)
    tau_time = step_time + tau
    two_tau_time = step_time + 2.0 * tau
    if tau_time > float(t[-1]) or two_tau_time > float(t[-1]):
        return {"name": "inverting_active_lowpass_transient_step_shape", "ok": False, "reason": "transient window too short for one/two-tau checks"}
    y_tau = float(np.interp(tau_time, t, ya))
    y_two_tau = float(np.interp(two_tau_time, t, ya))
    denominator = expected_final - y_initial
    tau_fraction = (y_tau - y_initial) / max(denominator, 1e-18) if denominator >= 0.0 else (y_tau - y_initial) / min(denominator, -1e-18)
    two_tau_fraction = (y_two_tau - y_initial) / max(denominator, 1e-18) if denominator >= 0.0 else (y_two_tau - y_initial) / min(denominator, -1e-18)
    settle_mask = (t >= step_time + max(2.0e-6, 0.02 * tau)) & (t <= min(float(t[-1]), step_time + 4.5 * tau))
    diffs = np.diff(ya[settle_mask])
    direction = 1.0 if denominator >= 0.0 else -1.0
    if diffs.size:
        monotonic_fraction = float(np.count_nonzero(direction * diffs >= -1e-8) / diffs.size)
    else:
        monotonic_fraction = 0.0
    segment_values = ya[settle_mask]
    if segment_values.size:
        if direction >= 0.0:
            overshoot = max(0.0, float(np.nanmax(segment_values) - expected_final))
        else:
            overshoot = max(0.0, float(expected_final - np.nanmin(segment_values)))
    else:
        overshoot = float("inf")
    overshoot_ratio = overshoot / max(abs(denominator), 1e-18)
    virtual_ground_abs_max = float(np.nanmax(np.abs(sa[settle_mask]))) if int(np.count_nonzero(settle_mask)) else float(np.nanmax(np.abs(sa)))
    virtual_ground_to_input = virtual_ground_abs_max / max(abs(step_delta), 1e-18)
    cap_current = _trace(waveform, f"I({feedback_cap})") if feedback_cap else None
    cap_current_peak = None
    if cap_current is not None:
        try:
            ca = np.asarray(cap_current, dtype=float)[:n][finite][order][keep]
            if ca.size == t.size and int(np.count_nonzero(settle_mask)):
                cap_current_peak = float(np.nanmax(np.abs(ca[settle_mask])))
        except Exception:
            cap_current_peak = None
    ok = (
        final_relative_error <= 0.03
        and 0.58 <= tau_fraction <= 0.68
        and 0.82 <= two_tau_fraction <= 0.90
        and monotonic_fraction >= 0.98
        and overshoot_ratio <= 0.03
        and virtual_ground_to_input <= 1e-3
    )
    return {
        "name": "inverting_active_lowpass_transient_step_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "summing_trace": f"V({sum_node})",
        "feedback_current_trace": f"I({feedback_cap})" if feedback_cap else "",
        "expected_low_frequency_gain": expected_gain,
        "expected_pole_frequency_hz": pole,
        "detected_time_constant_s": tau,
        "step_time_s": step_time,
        "input_step_v": step_delta,
        "initial_output_v": y_initial,
        "final_output_v": y_final,
        "expected_final_output_v": expected_final,
        "final_relative_error": final_relative_error,
        "one_tau_output_v": y_tau,
        "one_tau_fraction": tau_fraction,
        "two_tau_output_v": y_two_tau,
        "two_tau_fraction": two_tau_fraction,
        "monotonic_fraction": monotonic_fraction,
        "overshoot_ratio": overshoot_ratio,
        "virtual_ground_abs_max_v": virtual_ground_abs_max,
        "virtual_ground_to_input_ratio": virtual_ground_to_input,
        "feedback_cap_current_peak_abs_a": cap_current_peak,
        "expected": "inverting active low-pass step response should settle monotonically toward -Rf/Rin times the input step with first-order Rf*Cf timing",
    }


def _inverting_active_highpass_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    if x is None or y is None:
        return {"name": "inverting_active_highpass_shape", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    if not _looks_like_frequency_axis(waveform):
        return _inverting_active_highpass_transient_step_check(explanation, waveform, inp=inp, out=out)
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "inverting_active_highpass_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    xa = np.asarray(x)
    ya = np.asarray(y)
    freq = np.asarray(waveform.get("x", []), dtype=float)
    n = min(xa.size, ya.size, freq.size)
    if n < 12:
        return {"name": "inverting_active_highpass_shape", "ok": False, "reason": "too few AC points"}
    xa = xa[:n]
    ya = ya[:n]
    freq = freq[:n]
    finite = (
        np.isfinite(freq)
        & np.isfinite(np.real(xa))
        & np.isfinite(np.imag(xa))
        & np.isfinite(np.real(ya))
        & np.isfinite(np.imag(ya))
        & (np.abs(xa) > 1e-18)
    )
    if int(np.count_nonzero(finite)) < 12:
        return {"name": "inverting_active_highpass_shape", "ok": False, "reason": "too few finite AC transfer points"}
    freq = freq[finite]
    ratio = ya[finite] / xa[finite]
    mag = np.abs(ratio)
    k = max(3, int(0.12 * mag.size))
    low_mag = float(np.nanmedian(mag[:k]))
    high_ratio = ratio[-k:]
    high_mag = float(np.nanmedian(mag[-k:]))
    low_to_high = low_mag / max(high_mag, 1e-18)
    high_phase = float(np.angle(np.nanmean(high_ratio), deg=True))
    phase_error = abs(abs(high_phase) - 180.0)
    expected_gain = _expected_high_frequency_gain(explanation)
    expected_mag = abs(expected_gain) if expected_gain is not None else None
    gain_error = None
    gain_ok = True
    if expected_mag is not None:
        gain_error = abs(high_mag - expected_mag) / max(expected_mag, 1e-18)
        gain_ok = gain_error <= 0.25
    pole = _expected_pole_frequency(explanation)
    pole_ratio = None
    pole_ok = True
    pole_frequency_sample = None
    if pole is not None and pole > 0.0 and freq.size:
        positive = freq > 0.0
        if int(np.count_nonzero(positive)) >= 3:
            log_distance = np.abs(np.log(freq[positive] / pole))
            local_index = int(np.nanargmin(log_distance))
            original_indices = np.flatnonzero(positive)
            pole_index = int(original_indices[local_index])
            pole_frequency_sample = float(freq[pole_index])
            pole_ratio = float(mag[pole_index] / max(high_mag, 1e-18))
            pole_ok = 0.45 <= pole_ratio <= 0.9
    ok = gain_ok and phase_error <= 45.0 and low_to_high <= 0.2 and pole_ok
    return {
        "name": "inverting_active_highpass_shape",
        "ok": ok,
        "trace_ratio": f"V({out})/V({inp})",
        "low_band_gain_abs": low_mag,
        "high_band_gain_abs": high_mag,
        "expected_high_frequency_gain": expected_gain,
        "relative_high_gain_error": gain_error,
        "high_band_phase_deg": high_phase,
        "phase_error_from_inversion_deg": phase_error,
        "low_to_high_ratio": low_to_high,
        "expected_pole_frequency_hz": pole,
        "nearest_pole_sample_hz": pole_frequency_sample,
        "gain_at_pole_to_high_gain_ratio": pole_ratio,
        "expected": "low-frequency attenuation, inverted high-frequency gain, and about -3 dB near the input high-pass pole",
    }


def _inverting_active_highpass_transient_step_check(
    explanation: dict[str, Any],
    waveform: dict[str, Any],
    *,
    inp: str,
    out: str,
) -> dict[str, Any]:
    x = _trace_for_node(waveform, inp)
    y = _trace_for_node(waveform, out)
    roles = explanation.get("component_roles", {})
    sum_node = ""
    input_cap = ""
    if isinstance(roles, dict):
        sum_node = next(
            (
                str(node) for node, role in roles.items()
                if str(role).lower().startswith("virtual-ground")
                or str(role).lower().startswith("virtual ground")
                or str(role).lower().startswith("inverting summing")
                or str(role).lower().startswith("summing node")
            ),
            "",
        )
        input_cap = next(
            (
                str(name) for name, role in roles.items()
                if "series input capacitor" in str(role).lower()
            ),
            "",
        )
    sum_node = sum_node or "nfb"
    summing = _trace_for_node(waveform, sum_node)
    if x is None or y is None or summing is None:
        return {
            "name": "inverting_active_highpass_transient_step_shape",
            "ok": False,
            "reason": f"missing V({inp}), V({out}), or V({sum_node})",
        }
    expected_gain = _expected_high_frequency_gain(explanation)
    pole = _expected_pole_frequency(explanation)
    if expected_gain is None:
        return {"name": "inverting_active_highpass_transient_step_shape", "ok": False, "reason": "missing high-frequency gain"}
    if pole is None or pole <= 0.0:
        return {"name": "inverting_active_highpass_transient_step_shape", "ok": False, "reason": "missing active high-pass pole frequency"}
    tau = 1.0 / (2.0 * math.pi * pole)
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "inverting_active_highpass_transient_step_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    t = np.asarray(waveform.get("x", []), dtype=float)
    xa = np.asarray(x, dtype=float)
    ya = np.asarray(y, dtype=float)
    sa = np.asarray(summing, dtype=float)
    n = min(t.size, xa.size, ya.size, sa.size)
    if n < 40:
        return {"name": "inverting_active_highpass_transient_step_shape", "ok": False, "reason": "too few transient points"}
    t = t[:n]
    xa = xa[:n]
    ya = ya[:n]
    sa = sa[:n]
    finite = np.isfinite(t) & np.isfinite(xa) & np.isfinite(ya) & np.isfinite(sa)
    t = t[finite]
    xa = xa[finite]
    ya = ya[finite]
    sa = sa[finite]
    if t.size < 40:
        return {"name": "inverting_active_highpass_transient_step_shape", "ok": False, "reason": "too few finite transient points"}
    order = np.argsort(t)
    t = t[order]
    xa = xa[order]
    ya = ya[order]
    sa = sa[order]
    keep = np.concatenate(([True], np.diff(t) > 0.0))
    t = t[keep]
    xa = xa[keep]
    ya = ya[keep]
    sa = sa[keep]
    if t.size < 40:
        return {"name": "inverting_active_highpass_transient_step_shape", "ok": False, "reason": "too few unique time points"}
    input_pp = float(np.nanmax(xa) - np.nanmin(xa))
    if input_pp <= 1e-6:
        return {"name": "inverting_active_highpass_transient_step_shape", "ok": False, "reason": "input step is too small"}
    dx = np.diff(xa)
    edge_index = int(np.nanargmax(np.abs(dx)))
    x_before = float(np.nanmedian(xa[: max(edge_index, 1)]))
    tail_count = max(8, int(0.15 * xa.size))
    x_after = float(np.nanmedian(xa[-tail_count:]))
    step_delta = x_after - x_before
    if abs(step_delta) <= 0.2 * input_pp:
        return {"name": "inverting_active_highpass_transient_step_shape", "ok": False, "reason": "input step does not persist to tail"}
    target_mid = x_before + 0.5 * step_delta
    crossings = np.flatnonzero((xa[:-1] - target_mid) * (xa[1:] - target_mid) <= 0.0)
    crossings = crossings[crossings >= max(0, edge_index - 2)]
    if crossings.size:
        i = int(crossings[0])
        denom = xa[i + 1] - xa[i]
        if abs(float(denom)) > 1e-18:
            frac = float((target_mid - xa[i]) / denom)
            step_time = float(t[i] + frac * (t[i + 1] - t[i]))
        else:
            step_time = float(t[i])
    else:
        step_time = float(t[min(edge_index + 1, t.size - 1)])
    baseline_mask = t < step_time - max(5.0e-6, 0.05 * tau)
    if int(np.count_nonzero(baseline_mask)) < 4:
        baseline_mask = np.arange(t.size) < max(4, edge_index)
    baseline_output = float(np.nanmedian(ya[baseline_mask]))
    expected_initial_pulse = expected_gain * step_delta
    pulse_time = step_time + max(5.0e-6, 0.01 * tau)
    one_tau_time = step_time + tau
    two_tau_time = step_time + 2.0 * tau
    tail_time = step_time + 4.5 * tau
    if tail_time > float(t[-1]):
        return {"name": "inverting_active_highpass_transient_step_shape", "ok": False, "reason": "transient window too short for high-pass return checks"}
    y_pulse = float(np.interp(pulse_time, t, ya))
    y_one_tau = float(np.interp(one_tau_time, t, ya))
    y_two_tau = float(np.interp(two_tau_time, t, ya))
    tail_mask = t >= tail_time
    tail_abs = float(np.nanmedian(np.abs(ya[tail_mask] - baseline_output))) if int(np.count_nonzero(tail_mask)) else float("inf")
    expected_pulse_at_sample = baseline_output + expected_initial_pulse * math.exp(-(pulse_time - step_time) / tau)
    expected_one_tau = baseline_output + expected_initial_pulse * math.exp(-1.0)
    expected_two_tau = baseline_output + expected_initial_pulse * math.exp(-2.0)
    pulse_relative_error = abs(y_pulse - expected_pulse_at_sample) / max(abs(expected_initial_pulse), 1e-18)
    one_tau_ratio = (y_one_tau - baseline_output) / max(expected_initial_pulse, 1e-18) if expected_initial_pulse >= 0.0 else (y_one_tau - baseline_output) / min(expected_initial_pulse, -1e-18)
    two_tau_ratio = (y_two_tau - baseline_output) / max(expected_initial_pulse, 1e-18) if expected_initial_pulse >= 0.0 else (y_two_tau - baseline_output) / min(expected_initial_pulse, -1e-18)
    return_ratio = tail_abs / max(abs(expected_initial_pulse), 1e-18)
    settle_mask = (t >= pulse_time) & (t <= tail_time)
    diffs = np.diff(ya[settle_mask])
    direction = -1.0 if expected_initial_pulse > 0.0 else 1.0
    monotonic_fraction = float(np.count_nonzero(direction * diffs >= -1e-8) / diffs.size) if diffs.size else 0.0
    segment_values = ya[settle_mask]
    wrong_side_ratio = 0.0
    if segment_values.size:
        if expected_initial_pulse < 0.0:
            wrong_side = np.maximum(0.0, segment_values - baseline_output)
        else:
            wrong_side = np.maximum(0.0, baseline_output - segment_values)
        wrong_side_ratio = float(np.nanmax(wrong_side)) / max(abs(expected_initial_pulse), 1e-18)
    virtual_ground_abs_max = float(np.nanmax(np.abs(sa[settle_mask]))) if int(np.count_nonzero(settle_mask)) else float(np.nanmax(np.abs(sa)))
    virtual_ground_to_input = virtual_ground_abs_max / max(abs(step_delta), 1e-18)
    cap_current = _trace(waveform, f"I({input_cap})") if input_cap else None
    cap_current_pulse = None
    if cap_current is not None:
        try:
            ca = np.asarray(cap_current, dtype=float)[:n][finite][order][keep]
            if ca.size == t.size and int(np.count_nonzero(settle_mask)):
                cap_current_pulse = float(np.nanmedian(ca[(t >= pulse_time) & (t <= pulse_time + 0.05 * tau)]))
        except Exception:
            cap_current_pulse = None
    ok = (
        pulse_relative_error <= 0.06
        and 0.34 <= one_tau_ratio <= 0.40
        and 0.12 <= two_tau_ratio <= 0.16
        and return_ratio <= 0.02
        and monotonic_fraction >= 0.98
        and wrong_side_ratio <= 0.02
        and virtual_ground_to_input <= 1e-3
    )
    return {
        "name": "inverting_active_highpass_transient_step_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "summing_trace": f"V({sum_node})",
        "input_current_trace": f"I({input_cap})" if input_cap else "",
        "expected_high_frequency_gain": expected_gain,
        "expected_pole_frequency_hz": pole,
        "detected_time_constant_s": tau,
        "step_time_s": step_time,
        "input_step_v": step_delta,
        "baseline_output_v": baseline_output,
        "expected_initial_pulse_v": expected_initial_pulse,
        "pulse_sample_time_s": pulse_time,
        "pulse_sample_output_v": y_pulse,
        "expected_pulse_sample_output_v": expected_pulse_at_sample,
        "pulse_relative_error": pulse_relative_error,
        "one_tau_output_v": y_one_tau,
        "expected_one_tau_output_v": expected_one_tau,
        "one_tau_ratio": one_tau_ratio,
        "two_tau_output_v": y_two_tau,
        "expected_two_tau_output_v": expected_two_tau,
        "two_tau_ratio": two_tau_ratio,
        "tail_abs_output_v": tail_abs,
        "tail_to_initial_pulse_ratio": return_ratio,
        "monotonic_return_fraction": monotonic_fraction,
        "wrong_side_ratio": wrong_side_ratio,
        "virtual_ground_abs_max_v": virtual_ground_abs_max,
        "virtual_ground_to_input_ratio": virtual_ground_to_input,
        "input_cap_current_pulse_a": cap_current_pulse,
        "expected": "inverting active high-pass step response should make an inverted pulse of -Rf/Rin times the step and decay monotonically back to zero with tau=Rin*Cin",
    }


def _zener_clamped_inductor_flyback_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    components = explanation.get("components", [])
    inductor = next((item for item in components if item.get("kind") == "inductor"), {})
    zener = next((item for item in components if item.get("kind") == "diode"), {})
    inductor_name = str(inductor.get("name", ""))
    zener_name = str(zener.get("name", ""))
    inductor_nodes = inductor.get("nodes", [])
    inductor_node = ""
    if isinstance(inductor_nodes, list) and inductor_nodes:
        inductor_node = str(inductor_nodes[0])
    inductance = _parse_numeric_value(str(inductor.get("value", "")))
    zener_nodes = zener.get("nodes", [])
    clamp_node = ""
    if isinstance(zener_nodes, list) and zener_nodes:
        clamp_node = str(zener_nodes[0])
    current_trace = _trace(waveform, f"I({inductor_name})") if inductor_name else None
    zener_trace = _trace(waveform, f"I({zener_name})") if zener_name else None
    clamp_trace = _trace_for_node(waveform, clamp_node) if clamp_node else None
    inductor_voltage_trace = _trace_for_node(waveform, inductor_node) if inductor_node else None
    x = waveform.get("x")
    if current_trace is None or zener_trace is None or clamp_trace is None or x is None:
        return {
            "name": "zener_clamped_inductor_flyback_shape",
            "ok": False,
            "reason": f"missing time axis, I({inductor_name}), I({zener_name}), or V({clamp_node})",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": "zener_clamped_inductor_flyback_shape", "ok": False, "reason": "transient time-axis waveform required"}
    expected_initial = _expected_initial_current(explanation)
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "zener_clamped_inductor_flyback_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    il = np.real(np.asarray(current_trace)).astype(float)
    iz_raw = np.real(np.asarray(zener_trace)).astype(float)
    vclamp = np.real(np.asarray(clamp_trace)).astype(float)
    vinductor = np.real(np.asarray(inductor_voltage_trace)).astype(float) if inductor_voltage_trace is not None else None
    n = min(time.size, il.size, iz_raw.size, vclamp.size)
    if vinductor is not None:
        n = min(n, vinductor.size)
    if n < 32:
        return {"name": "zener_clamped_inductor_flyback_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    il = il[:n]
    iz_raw = iz_raw[:n]
    vclamp = vclamp[:n]
    if vinductor is not None:
        vinductor = vinductor[:n]
    finite = np.isfinite(time) & np.isfinite(il) & np.isfinite(iz_raw) & np.isfinite(vclamp)
    if vinductor is not None:
        finite &= np.isfinite(vinductor)
    time = time[finite]
    il = il[finite]
    iz_raw = iz_raw[finite]
    vclamp = vclamp[finite]
    if vinductor is not None:
        vinductor = vinductor[finite]
    if time.size < 32:
        return {"name": "zener_clamped_inductor_flyback_shape", "ok": False, "reason": "too few finite points"}
    zener_current = -iz_raw
    early_n = max(4, int(0.08 * il.size))
    start_index = int(np.argmax(il[:early_n]))
    time_decay = time[start_index:] - float(time[start_index])
    il_decay = il[start_index:]
    zener_decay = zener_current[start_index:]
    vclamp_decay = vclamp[start_index:]
    vinductor_decay = vinductor[start_index:] if vinductor is not None else None
    peak_il = float(il_decay[0])
    if peak_il <= 1e-12:
        return {"name": "zener_clamped_inductor_flyback_shape", "ok": False, "reason": "no positive initial inductor current"}
    active_mask = il_decay > max(0.05 * peak_il, 1e-9)
    if int(np.count_nonzero(active_mask)) < 8:
        return {"name": "zener_clamped_inductor_flyback_shape", "ok": False, "reason": "too few clamp-conduction samples"}
    active_il = il_decay[active_mask]
    diffs = np.diff(active_il)
    active_diffs = np.abs(diffs) > max(peak_il * 1e-5, 1e-12)
    monotonic_decay_fraction = 1.0
    if int(np.count_nonzero(active_diffs)):
        monotonic_decay_fraction = float(np.count_nonzero(diffs[active_diffs] <= 0.0) / np.count_nonzero(active_diffs))
    search_end = max(early_n, int(0.4 * zener_decay.size))
    peak_zener_current = float(np.max(zener_decay[:search_end]))
    zener_peak_ratio = peak_zener_current / max(peak_il, 1e-15)
    current_error = zener_decay[active_mask] - il_decay[active_mask]
    current_match_nrmse = float(np.sqrt(np.mean(current_error ** 2)) / max(peak_il, 1e-15))
    clamp_median = float(np.median(vclamp_decay[active_mask]))
    clamp_min = float(np.min(vclamp_decay[active_mask]))
    tail_current_ratio = float(np.median(np.abs(il_decay[max(0, int(0.85 * il_decay.size)):])) / max(peak_il, 1e-15))
    below_10 = np.flatnonzero(il_decay <= 0.10 * peak_il)
    time_to_10pct = float(time_decay[int(below_10[0])]) if below_10.size else None
    fitted_slope = None
    expected_slope = None
    slope_relative_error = None
    slope_law_ok = True
    if inductance is not None and inductance > 0.0 and vinductor_decay is not None:
        law_mask = active_mask & (il_decay <= 0.85 * peak_il) & (il_decay >= 0.15 * peak_il)
        if int(np.count_nonzero(law_mask)) < 8:
            law_mask = active_mask
        if int(np.count_nonzero(law_mask)) >= 8:
            fit_time = time_decay[law_mask]
            fit_current = il_decay[law_mask]
            if float(fit_time[-1] - fit_time[0]) > 0.0:
                coeff = np.polyfit(fit_time, fit_current, 1)
                fitted_slope = float(coeff[0])
                expected_slope = float(np.median(vinductor_decay[law_mask]) / inductance)
                if abs(expected_slope) > 1e-15:
                    slope_relative_error = abs(fitted_slope - expected_slope) / abs(expected_slope)
                    slope_law_ok = (
                        fitted_slope < 0.0
                        and expected_slope < 0.0
                        and slope_relative_error <= 0.12
                    )
    initial_relative_error = None
    initial_ok = True
    if expected_initial is not None and abs(expected_initial) > 0.0:
        initial_relative_error = abs(peak_il - expected_initial) / max(abs(expected_initial), 1e-15)
        initial_ok = initial_relative_error <= 0.08
    ok = (
        initial_ok
        and monotonic_decay_fraction >= 0.95
        and 0.75 <= zener_peak_ratio <= 1.30
        and current_match_nrmse <= 0.18
        and clamp_median <= -5.0
        and clamp_min <= -8.0
        and tail_current_ratio <= 0.05
        and (time_to_10pct is None or time_to_10pct <= 7.5e-4)
        and slope_law_ok
    )
    return {
        "name": "zener_clamped_inductor_flyback_shape",
        "ok": ok,
        "inductor_trace": f"I({inductor_name})",
        "zener_trace": f"I({zener_name})",
        "clamp_trace": f"V({clamp_node})",
        "expected_initial_current_a": expected_initial,
        "peak_inductor_current_a": peak_il,
        "initial_relative_error": initial_relative_error,
        "peak_zener_breakdown_current_a": peak_zener_current,
        "zener_peak_to_inductor_peak_ratio": zener_peak_ratio,
        "zener_inductor_current_nrmse": current_match_nrmse,
        "clamp_voltage_median_v": clamp_median,
        "clamp_voltage_min_v": clamp_min,
        "tail_current_to_peak_ratio": tail_current_ratio,
        "time_to_10pct_current_s": time_to_10pct,
        "inductor_voltage_trace": f"V({inductor_node})" if inductor_voltage_trace is not None else "",
        "inductance_h": inductance,
        "fitted_current_decay_slope_a_per_s": fitted_slope,
        "expected_current_decay_slope_from_vl_over_l_a_per_s": expected_slope,
        "slope_law_relative_error": slope_relative_error,
        "decay_start_s": float(time[start_index]),
        "monotonic_decay_fraction": monotonic_decay_fraction,
        "expected": "Zener/TVS flyback clamp should carry inductor current in reverse breakdown, force a high-magnitude clamp voltage, and decay with dI/dt set by V(L)/L",
    }


def _series_rc_snubber_inductor_absorb_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    components = explanation.get("components", [])
    inductor = next((item for item in components if item.get("kind") == "inductor"), {})
    resistor = next((item for item in components if item.get("kind") == "resistor" and str(item.get("name", "")).upper().startswith("RSN")), None)
    if resistor is None:
        resistor = next((item for item in components if item.get("kind") == "resistor"), {})
    capacitor = next((item for item in components if item.get("kind") == "capacitor"), {})
    inductor_name = str(inductor.get("name", ""))
    resistor_name = str(resistor.get("name", ""))
    inductance = _parse_numeric_value(str(inductor.get("value", "")))
    capacitance = _parse_numeric_value(str(capacitor.get("value", "")))
    cap_nodes = capacitor.get("nodes", [])
    snub_node = ""
    if isinstance(cap_nodes, list):
        snub_node = next((str(node) for node in cap_nodes if not _is_ground(str(node))), "")
    il_trace = _trace(waveform, f"I({inductor_name})") if inductor_name else None
    ir_trace = _trace(waveform, f"I({resistor_name})") if resistor_name else None
    vsnub_trace = _trace_for_node(waveform, snub_node) if snub_node else None
    x = waveform.get("x")
    if il_trace is None or ir_trace is None or vsnub_trace is None or x is None:
        return {
            "name": "series_rc_snubber_inductor_absorb_shape",
            "ok": False,
            "reason": f"missing time axis, I({inductor_name}), I({resistor_name}), or V({snub_node})",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": "series_rc_snubber_inductor_absorb_shape", "ok": False, "reason": "transient time-axis waveform required"}
    expected_initial = _expected_initial_current(explanation)
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "series_rc_snubber_inductor_absorb_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    il = np.real(np.asarray(il_trace)).astype(float)
    ir = np.real(np.asarray(ir_trace)).astype(float)
    vsnub = np.real(np.asarray(vsnub_trace)).astype(float)
    n = min(time.size, il.size, ir.size, vsnub.size)
    if n < 32:
        return {"name": "series_rc_snubber_inductor_absorb_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    il = il[:n]
    ir = ir[:n]
    vsnub = vsnub[:n]
    finite = np.isfinite(time) & np.isfinite(il) & np.isfinite(ir) & np.isfinite(vsnub)
    time = time[finite]
    il = il[finite]
    ir = ir[finite]
    vsnub = vsnub[finite]
    if time.size < 32:
        return {"name": "series_rc_snubber_inductor_absorb_shape", "ok": False, "reason": "too few finite points"}
    early_n = max(4, int(0.08 * il.size))
    start_index = int(np.argmax(np.abs(il[:early_n])))
    time_decay = time[start_index:] - float(time[start_index])
    il_decay = il[start_index:]
    ir_decay = ir[start_index:]
    vsnub_decay = vsnub[start_index:]
    peak_il = float(np.max(np.abs(il_decay[:early_n])))
    if peak_il <= 1e-12:
        return {"name": "series_rc_snubber_inductor_absorb_shape", "ok": False, "reason": "no initial inductor-current pulse"}
    peak_ir_abs = float(np.max(np.abs(ir_decay[:max(early_n, int(0.25 * ir_decay.size))])))
    resistor_to_inductor_peak_ratio = peak_ir_abs / max(peak_il, 1e-15)
    vsnub_min = float(np.min(vsnub_decay))
    vsnub_max = float(np.max(vsnub_decay))
    vsnub_excursion = max(abs(vsnub_min), abs(vsnub_max))
    tail_slice = slice(max(0, int(0.85 * il_decay.size)), None)
    tail_current_ratio = float(np.median(np.abs(il_decay[tail_slice])) / max(peak_il, 1e-15))
    tail_resistor_ratio = float(np.median(np.abs(ir_decay[tail_slice])) / max(peak_ir_abs, 1e-15))
    tail_vsnub_ratio = float(np.median(np.abs(vsnub_decay[tail_slice])) / max(vsnub_excursion, 1e-15))
    below_10 = np.flatnonzero(np.abs(il_decay) <= 0.10 * peak_il)
    time_to_10pct = float(time_decay[int(below_10[0])]) if below_10.size else None
    initial_energy = None
    peak_capacitor_energy = None
    capacitor_energy_to_initial = None
    tail_stored_energy_to_initial = None
    if inductance is not None and inductance > 0.0 and capacitance is not None and capacitance > 0.0:
        energy_current = abs(expected_initial) if expected_initial is not None and abs(expected_initial) > 0.0 else peak_il
        initial_energy = float(0.5 * inductance * energy_current * energy_current)
        peak_capacitor_energy = float(0.5 * capacitance * vsnub_excursion * vsnub_excursion)
        if initial_energy > 0.0:
            capacitor_energy_to_initial = peak_capacitor_energy / initial_energy
            tail_il_abs = float(np.max(np.abs(il_decay[tail_slice]))) if il_decay[tail_slice].size else 0.0
            tail_v_abs = float(np.max(np.abs(vsnub_decay[tail_slice]))) if vsnub_decay[tail_slice].size else 0.0
            tail_energy = 0.5 * inductance * tail_il_abs * tail_il_abs + 0.5 * capacitance * tail_v_abs * tail_v_abs
            tail_stored_energy_to_initial = float(tail_energy / initial_energy)
    initial_relative_error = None
    initial_ok = True
    if expected_initial is not None and abs(expected_initial) > 0.0:
        initial_relative_error = abs(peak_il - abs(expected_initial)) / max(abs(expected_initial), 1e-15)
        initial_ok = initial_relative_error <= 0.12
    ok = (
        initial_ok
        and resistor_to_inductor_peak_ratio >= 0.75
        and vsnub_excursion >= 5.0
        and tail_current_ratio <= 0.05
        and tail_resistor_ratio <= 0.05
        and tail_vsnub_ratio <= 0.08
        and (time_to_10pct is None or time_to_10pct <= 2.0e-3)
        and (capacitor_energy_to_initial is None or 0.05 <= capacitor_energy_to_initial <= 0.40)
        and (tail_stored_energy_to_initial is None or tail_stored_energy_to_initial <= 1.0e-4)
    )
    return {
        "name": "series_rc_snubber_inductor_absorb_shape",
        "ok": ok,
        "inductor_trace": f"I({inductor_name})",
        "resistor_trace": f"I({resistor_name})",
        "snubber_voltage_trace": f"V({snub_node})",
        "expected_initial_current_a": expected_initial,
        "peak_inductor_current_abs_a": peak_il,
        "initial_relative_error": initial_relative_error,
        "peak_resistor_current_abs_a": peak_ir_abs,
        "resistor_to_inductor_peak_ratio": resistor_to_inductor_peak_ratio,
        "snubber_voltage_min_v": vsnub_min,
        "snubber_voltage_max_v": vsnub_max,
        "snubber_voltage_excursion_v": vsnub_excursion,
        "tail_current_to_peak_ratio": tail_current_ratio,
        "tail_resistor_current_to_peak_ratio": tail_resistor_ratio,
        "tail_snubber_voltage_to_peak_ratio": tail_vsnub_ratio,
        "time_to_10pct_current_s": time_to_10pct,
        "inductance_h": inductance,
        "capacitance_f": capacitance,
        "initial_inductor_energy_j": initial_energy,
        "peak_snubber_capacitor_energy_j": peak_capacitor_energy,
        "peak_capacitor_energy_to_initial_inductor_energy": capacitor_energy_to_initial,
        "tail_stored_energy_to_initial_inductor_energy": tail_stored_energy_to_initial,
        "expected": "series RC snubber should carry the initial inductor-current pulse, create a capacitor-voltage excursion, dissipate much of the initial magnetic energy, and settle the current tail",
    }


def _lc_tank_oscillation_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    components = explanation.get("components", [])
    capacitor = next((item for item in components if item.get("kind") == "capacitor"), {})
    inductor = next((item for item in components if item.get("kind") == "inductor"), {})
    capacitor_name = str(capacitor.get("name", "C1") or "C1")
    inductor_name = str(inductor.get("name", "L1") or "L1")
    tank_node = str(explanation.get("primary_output_node", "") or "")
    if not tank_node:
        for node in capacitor.get("nodes", [])[:2]:
            if not _is_ground(str(node)):
                tank_node = str(node)
                break
    v_trace = _trace_for_node(waveform, tank_node) if tank_node else None
    i_trace = _trace(waveform, f"I({inductor_name})")
    x = waveform.get("x")
    if v_trace is None or i_trace is None or x is None:
        return {
            "name": "lc_tank_oscillation_shape",
            "ok": False,
            "reason": f"missing time axis, V({tank_node}), or I({inductor_name})",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": "lc_tank_oscillation_shape", "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "lc_tank_oscillation_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    voltage = np.real(np.asarray(v_trace)).astype(float)
    current = np.real(np.asarray(i_trace)).astype(float)
    n = min(time.size, voltage.size, current.size)
    if n < 64:
        return {"name": "lc_tank_oscillation_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    voltage = voltage[:n]
    current = current[:n]
    finite = np.isfinite(time) & np.isfinite(voltage) & np.isfinite(current)
    time = time[finite]
    voltage = voltage[finite]
    current = current[finite]
    if time.size < 64:
        return {"name": "lc_tank_oscillation_shape", "ok": False, "reason": "too few finite points"}
    f0 = _expected_resonance_frequency(explanation)
    inductance = _parse_numeric_value(str(inductor.get("value", "")))
    capacitance = _parse_numeric_value(str(capacitor.get("value", "")))

    def expected_equation_value(name: str) -> float | None:
        for item in explanation.get("dominant_equations", []):
            match = re.search(
                rf"\b{name}\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
                str(item),
            )
            if match:
                try:
                    return float(match.group("value"))
                except Exception:
                    return None
        return None

    expected_voltage_peak = expected_equation_value("expected_voltage_peak")
    expected_current_peak = expected_equation_value("expected_current_peak")
    expected_initial_voltage = expected_equation_value("initial_voltage")
    expected_initial_current = expected_equation_value("initial_current")
    if expected_current_peak is None and inductance and capacitance:
        if expected_voltage_peak is not None:
            expected_current_peak = abs(expected_voltage_peak) * math.sqrt(capacitance / inductance)
    peak_voltage_abs = float(np.max(np.abs(voltage)))
    peak_current_abs = float(np.max(np.abs(current)))
    if peak_voltage_abs <= 1e-12 or peak_current_abs <= 1e-12:
        return {"name": "lc_tank_oscillation_shape", "ok": False, "reason": "missing tank voltage/current oscillation"}
    initial_sign = 1.0 if voltage[0] >= 0.0 else -1.0
    crossings = np.flatnonzero((voltage[:-1] * initial_sign > 0.0) & (voltage[1:] * initial_sign <= 0.0))
    first_zero_crossing = None
    current_at_first_zero = None
    if crossings.size:
        idx = int(crossings[0])
        t0, t1 = float(time[idx]), float(time[idx + 1])
        v0, v1 = float(voltage[idx]), float(voltage[idx + 1])
        if abs(v1 - v0) > 1e-30:
            frac = (0.0 - v0) / (v1 - v0)
            first_zero_crossing = t0 + frac * (t1 - t0)
            current_at_first_zero = float(np.interp(first_zero_crossing, time, current))
    expected_quarter_period = 0.25 / f0 if f0 and f0 > 0.0 else None
    quarter_period_relative_error = (
        abs(first_zero_crossing - expected_quarter_period) / expected_quarter_period
        if first_zero_crossing is not None and expected_quarter_period
        else None
    )
    current_peak_relative_error = (
        abs(peak_current_abs - abs(expected_current_peak)) / max(abs(expected_current_peak), 1e-15)
        if expected_current_peak is not None and abs(expected_current_peak) > 0.0
        else None
    )
    energy_min = None
    energy_max = None
    energy_relative_span = None
    if inductance and inductance > 0.0 and capacitance and capacitance > 0.0:
        energy = 0.5 * capacitance * voltage * voltage + 0.5 * inductance * current * current
        finite_energy = energy[np.isfinite(energy)]
        if finite_energy.size >= 8:
            energy_max = float(np.nanmax(finite_energy))
            active_energy = finite_energy[finite_energy >= 0.05 * energy_max]
            if active_energy.size >= 8:
                energy_min = float(np.nanmin(active_energy))
                energy_max = float(np.nanmax(active_energy))
                energy_relative_span = (energy_max - energy_min) / max(energy_max, 1e-30)
    opposite_polarity_ratio = min(abs(float(np.min(voltage))), abs(float(np.max(voltage)))) / max(peak_voltage_abs, 1e-15)
    current_at_zero_to_peak_ratio = (
        abs(current_at_first_zero) / max(peak_current_abs, 1e-15)
        if current_at_first_zero is not None
        else None
    )
    initial_voltage_to_peak_ratio = abs(float(voltage[0])) / max(peak_voltage_abs, 1e-15)
    expected_initial_voltage_to_peak_ratio = (
        abs(expected_initial_voltage) / max(peak_voltage_abs, 1e-15)
        if expected_initial_voltage is not None
        else None
    )
    current_initial_state = (
        expected_initial_voltage is not None
        and abs(expected_initial_voltage) <= 0.20 * peak_voltage_abs
        and expected_initial_current is not None
        and abs(expected_initial_current) >= 0.20 * peak_current_abs
    )
    voltage_initial_state = (
        expected_initial_voltage is not None
        and abs(expected_initial_voltage) > 0.20 * peak_voltage_abs
    )
    first_voltage_peak_time = None
    current_at_first_voltage_peak = None
    first_voltage_peak_time_relative_error = None
    current_at_voltage_peak_to_peak_ratio = None
    if expected_quarter_period and current_initial_state:
        early_mask = (time >= time[0]) & (time <= time[0] + 2.0 * expected_quarter_period)
        if int(np.count_nonzero(early_mask)) >= 8:
            early_indices = np.flatnonzero(early_mask)
            local_index = int(np.nanargmax(np.abs(voltage[early_indices])))
            peak_index = int(early_indices[local_index])
            first_voltage_peak_time = float(time[peak_index])
            current_at_first_voltage_peak = float(current[peak_index])
            first_voltage_peak_time_relative_error = abs(first_voltage_peak_time - expected_quarter_period) / expected_quarter_period
            current_at_voltage_peak_to_peak_ratio = abs(current_at_first_voltage_peak) / max(peak_current_abs, 1e-15)
    ok = (
        opposite_polarity_ratio >= 0.70
        and (not voltage_initial_state or quarter_period_relative_error is None or quarter_period_relative_error <= 0.08)
        and (current_peak_relative_error is None or current_peak_relative_error <= 0.15)
        and (not voltage_initial_state or current_at_zero_to_peak_ratio is None or current_at_zero_to_peak_ratio >= 0.75)
        and (first_voltage_peak_time_relative_error is None or first_voltage_peak_time_relative_error <= 0.08)
        and (current_at_voltage_peak_to_peak_ratio is None or current_at_voltage_peak_to_peak_ratio <= 0.25)
        and (energy_relative_span is None or energy_relative_span <= 0.08)
    )
    return {
        "name": "lc_tank_oscillation_shape",
        "ok": ok,
        "voltage_trace": f"V({tank_node})",
        "current_trace": f"I({inductor_name})",
        "expected_resonance_frequency_hz": f0,
        "expected_quarter_period_s": expected_quarter_period,
        "measured_first_voltage_zero_crossing_s": first_zero_crossing,
        "quarter_period_relative_error": quarter_period_relative_error,
        "peak_voltage_abs_v": peak_voltage_abs,
        "expected_voltage_peak_v": expected_voltage_peak,
        "peak_current_abs_a": peak_current_abs,
        "expected_current_peak_a": expected_current_peak,
        "expected_initial_voltage_v": expected_initial_voltage,
        "expected_initial_current_a": expected_initial_current,
        "current_peak_relative_error": current_peak_relative_error,
        "current_at_first_voltage_zero_crossing_a": current_at_first_zero,
        "current_at_zero_to_peak_ratio": current_at_zero_to_peak_ratio,
        "initial_voltage_to_peak_ratio": initial_voltage_to_peak_ratio,
        "expected_initial_voltage_to_peak_ratio": expected_initial_voltage_to_peak_ratio,
        "current_initial_state": current_initial_state,
        "voltage_initial_state": voltage_initial_state,
        "measured_first_voltage_peak_time_s": first_voltage_peak_time,
        "first_voltage_peak_time_relative_error": first_voltage_peak_time_relative_error,
        "current_at_first_voltage_peak_a": current_at_first_voltage_peak,
        "current_at_voltage_peak_to_peak_ratio": current_at_voltage_peak_to_peak_ratio,
        "opposite_polarity_voltage_ratio": opposite_polarity_ratio,
        "stored_energy_min_j": energy_min,
        "stored_energy_max_j": energy_max,
        "stored_energy_relative_span": energy_relative_span,
        "expected": "LC tank voltage should oscillate while inductor current peaks near voltage zero crossings",
    }


def _parallel_rlc_damped_tank_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    components = explanation.get("components", [])
    capacitor = next((item for item in components if item.get("kind") == "capacitor"), {})
    inductor = next((item for item in components if item.get("kind") == "inductor"), {})
    inductor_name = str(inductor.get("name", "L1") or "L1")
    tank_node = str(explanation.get("primary_output_node", "") or "")
    if not tank_node:
        for node in capacitor.get("nodes", [])[:2]:
            if not _is_ground(str(node)):
                tank_node = str(node)
                break
    v_trace = _trace_for_node(waveform, tank_node) if tank_node else None
    i_trace = _trace(waveform, f"I({inductor_name})")
    x = waveform.get("x")
    if v_trace is None or i_trace is None or x is None:
        return {
            "name": "parallel_rlc_damped_tank_shape",
            "ok": False,
            "reason": f"missing time axis, V({tank_node}), or I({inductor_name})",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": "parallel_rlc_damped_tank_shape", "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "parallel_rlc_damped_tank_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}

    def expected_equation_value(name: str) -> float | None:
        for item in explanation.get("dominant_equations", []):
            match = re.search(
                rf"\b{name}\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
                str(item),
            )
            if match:
                try:
                    return float(match.group("value"))
                except Exception:
                    return None
        return None

    time = np.asarray(x, dtype=float)
    voltage = np.real(np.asarray(v_trace)).astype(float)
    current = np.real(np.asarray(i_trace)).astype(float)
    n = min(time.size, voltage.size, current.size)
    if n < 64:
        return {"name": "parallel_rlc_damped_tank_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    voltage = voltage[:n]
    current = current[:n]
    finite = np.isfinite(time) & np.isfinite(voltage) & np.isfinite(current)
    time = time[finite]
    voltage = voltage[finite]
    current = current[finite]
    if time.size < 64:
        return {"name": "parallel_rlc_damped_tank_shape", "ok": False, "reason": "too few finite points"}
    peak_voltage_abs = float(np.max(np.abs(voltage)))
    peak_current_abs = float(np.max(np.abs(current)))
    if peak_voltage_abs <= 1e-12 or peak_current_abs <= 1e-12:
        return {"name": "parallel_rlc_damped_tank_shape", "ok": False, "reason": "missing damped tank voltage/current response"}
    inductance = _parse_numeric_value(str(inductor.get("value", "")))
    capacitance = _parse_numeric_value(str(capacitor.get("value", "")))
    initial_sign = 1.0 if voltage[0] >= 0.0 else -1.0
    crossings = np.flatnonzero((voltage[:-1] * initial_sign > 0.0) & (voltage[1:] * initial_sign <= 0.0))
    first_zero_crossing = None
    current_at_first_zero = None
    if crossings.size:
        idx = int(crossings[0])
        t0, t1 = float(time[idx]), float(time[idx + 1])
        v0, v1 = float(voltage[idx]), float(voltage[idx + 1])
        if abs(v1 - v0) > 1e-30:
            frac = (0.0 - v0) / (v1 - v0)
            first_zero_crossing = t0 + frac * (t1 - t0)
            current_at_first_zero = float(np.interp(first_zero_crossing, time, current))
    expected_first_zero = expected_equation_value("first_voltage_zero_estimate")
    first_zero_relative_error = (
        abs(first_zero_crossing - expected_first_zero) / expected_first_zero
        if first_zero_crossing is not None and expected_first_zero and expected_first_zero > 0.0
        else None
    )
    voltage_min = float(np.min(voltage))
    voltage_max = float(np.max(voltage))
    opposite_polarity_ratio = min(abs(voltage_min), abs(voltage_max)) / max(peak_voltage_abs, 1e-15)
    tail_slice = slice(max(0, int(0.75 * voltage.size)), None)
    tail_voltage_ratio = float(np.max(np.abs(voltage[tail_slice])) / max(peak_voltage_abs, 1e-15))
    current_at_zero_to_peak_ratio = (
        abs(current_at_first_zero) / max(peak_current_abs, 1e-15)
        if current_at_first_zero is not None
        else None
    )
    expected_initial_voltage = expected_equation_value("initial_voltage")
    expected_initial_current = expected_equation_value("initial_current")
    damped_frequency = expected_equation_value("damped_frequency")
    expected_quarter_period = 0.25 / damped_frequency if damped_frequency and damped_frequency > 0.0 else None
    current_initial_state = (
        expected_initial_voltage is not None
        and abs(expected_initial_voltage) <= 0.20 * peak_voltage_abs
        and expected_initial_current is not None
        and abs(expected_initial_current) >= 0.20 * peak_current_abs
    )
    voltage_initial_state = (
        expected_initial_voltage is not None
        and abs(expected_initial_voltage) > 0.20 * peak_voltage_abs
    )
    first_voltage_peak_time = None
    current_at_first_voltage_peak = None
    first_voltage_peak_time_relative_error = None
    current_at_voltage_peak_to_peak_ratio = None
    if expected_quarter_period and current_initial_state:
        early_mask = (time >= time[0]) & (time <= time[0] + 2.0 * expected_quarter_period)
        if int(np.count_nonzero(early_mask)) >= 8:
            early_indices = np.flatnonzero(early_mask)
            local_index = int(np.nanargmax(np.abs(voltage[early_indices])))
            peak_index = int(early_indices[local_index])
            first_voltage_peak_time = float(time[peak_index])
            current_at_first_voltage_peak = float(current[peak_index])
            first_voltage_peak_time_relative_error = abs(first_voltage_peak_time - expected_quarter_period) / expected_quarter_period
            current_at_voltage_peak_to_peak_ratio = abs(current_at_first_voltage_peak) / max(peak_current_abs, 1e-15)
    energy_initial = None
    energy_peak = None
    energy_tail_max = None
    energy_tail_to_peak_ratio = None
    if inductance and inductance > 0.0 and capacitance and capacitance > 0.0:
        energy = 0.5 * capacitance * voltage * voltage + 0.5 * inductance * current * current
        finite_energy = energy[np.isfinite(energy)]
        if finite_energy.size >= 8:
            energy_peak = float(np.nanmax(finite_energy))
            active_energy = finite_energy[finite_energy >= 0.05 * energy_peak]
            if active_energy.size >= 8:
                energy_initial = float(active_energy[0])
                energy_tail_max = float(np.nanmax(finite_energy[max(0, int(0.75 * finite_energy.size)):]))
                energy_tail_to_peak_ratio = energy_tail_max / max(energy_peak, 1e-30)
    damping_ratio = expected_equation_value("damping_ratio")
    ok = (
        (damping_ratio is None or damping_ratio < 1.0)
        and 0.45 <= opposite_polarity_ratio <= 0.95
        and tail_voltage_ratio <= 0.35
        and (not voltage_initial_state or first_zero_relative_error is None or first_zero_relative_error <= 0.08)
        and (not voltage_initial_state or current_at_zero_to_peak_ratio is None or current_at_zero_to_peak_ratio >= 0.70)
        and (first_voltage_peak_time_relative_error is None or first_voltage_peak_time_relative_error <= 0.10)
        and (current_at_voltage_peak_to_peak_ratio is None or current_at_voltage_peak_to_peak_ratio <= 0.35)
        and (energy_tail_to_peak_ratio is None or energy_tail_to_peak_ratio <= 0.25)
    )
    return {
        "name": "parallel_rlc_damped_tank_shape",
        "ok": ok,
        "voltage_trace": f"V({tank_node})",
        "current_trace": f"I({inductor_name})",
        "damping_ratio": damping_ratio,
        "expected_first_voltage_zero_crossing_s": expected_first_zero,
        "measured_first_voltage_zero_crossing_s": first_zero_crossing,
        "first_zero_relative_error": first_zero_relative_error,
        "peak_voltage_abs_v": peak_voltage_abs,
        "voltage_min_v": voltage_min,
        "voltage_max_v": voltage_max,
        "opposite_polarity_voltage_ratio": opposite_polarity_ratio,
        "tail_voltage_to_peak_ratio": tail_voltage_ratio,
        "peak_current_abs_a": peak_current_abs,
        "expected_initial_voltage_v": expected_initial_voltage,
        "expected_initial_current_a": expected_initial_current,
        "current_initial_state": current_initial_state,
        "voltage_initial_state": voltage_initial_state,
        "current_at_first_voltage_zero_crossing_a": current_at_first_zero,
        "current_at_zero_to_peak_ratio": current_at_zero_to_peak_ratio,
        "expected_quarter_period_s": expected_quarter_period,
        "measured_first_voltage_peak_time_s": first_voltage_peak_time,
        "first_voltage_peak_time_relative_error": first_voltage_peak_time_relative_error,
        "current_at_first_voltage_peak_a": current_at_first_voltage_peak,
        "current_at_voltage_peak_to_peak_ratio": current_at_voltage_peak_to_peak_ratio,
        "stored_energy_initial_j": energy_initial,
        "stored_energy_peak_j": energy_peak,
        "stored_energy_tail_max_j": energy_tail_max,
        "stored_energy_tail_to_peak_ratio": energy_tail_to_peak_ratio,
        "expected": "parallel RLC tank should ring with a shrinking voltage envelope and current peak near voltage zero crossing",
    }


def _coupled_inductor_transformer_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    primary = str(explanation.get("input_node", "") or "")
    secondary = str(explanation.get("primary_output_node", "") or "")
    primary_trace = _trace_for_node(waveform, primary) if primary else None
    secondary_trace = _trace_for_node(waveform, secondary) if secondary else None
    if primary_trace is None or secondary_trace is None:
        return {
            "name": "coupled_inductor_transformer_shape",
            "ok": False,
            "reason": f"missing V({primary}) or V({secondary})",
        }
    if not _looks_like_frequency_axis(waveform):
        return {"name": "coupled_inductor_transformer_shape", "ok": False, "reason": "AC frequency-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "coupled_inductor_transformer_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}

    def expected_equation_value(name: str) -> float | None:
        for item in explanation.get("dominant_equations", []):
            match = re.search(
                rf"\b{name}\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
                str(item),
            )
            if match:
                try:
                    return float(match.group("value"))
                except Exception:
                    return None
        return None

    expected_ratio = None
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"\bcoupled_voltage_ratio\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            str(item),
        )
        if match:
            try:
                expected_ratio = float(match.group("value"))
            except Exception:
                expected_ratio = None
            break
    if expected_ratio is None or expected_ratio <= 0.0:
        return {"name": "coupled_inductor_transformer_shape", "ok": False, "reason": "missing coupled_voltage_ratio equation"}
    vp = np.asarray(primary_trace)
    vs = np.asarray(secondary_trace)
    n = min(vp.size, vs.size)
    if n < 4:
        return {"name": "coupled_inductor_transformer_shape", "ok": False, "reason": "too few AC points"}
    vp = vp[:n]
    vs = vs[:n]
    ratio = vs / np.where(np.abs(vp) > 1e-15, vp, np.nan)
    ratio_mag = np.abs(ratio)
    finite = np.isfinite(ratio_mag)
    ratio_mag = ratio_mag[finite]
    ratio = ratio[finite]
    if ratio_mag.size < 4:
        return {"name": "coupled_inductor_transformer_shape", "ok": False, "reason": "too few finite ratio points"}
    median_ratio = float(np.median(ratio_mag))
    ratio_error = abs(median_ratio - expected_ratio) / max(expected_ratio, 1e-15)
    spread = float((np.percentile(ratio_mag, 95) - np.percentile(ratio_mag, 5)) / max(median_ratio, 1e-15))
    phase_deg = float(np.angle(np.nanmean(ratio), deg=True))
    expected_polarity = expected_equation_value("voltage_polarity_sign")
    expected_phase_equation = expected_equation_value("expected_voltage_phase_deg")
    if expected_phase_equation is not None:
        expected_phase = 180.0 if abs(expected_phase_equation) > 90.0 else 0.0
    else:
        expected_phase = 0.0 if expected_polarity is None or expected_polarity >= 0.0 else 180.0
    expected_polarity_sign = 1.0 if expected_phase == 0.0 else -1.0
    if expected_polarity is not None:
        expected_polarity_sign = 1.0 if expected_polarity >= 0.0 else -1.0
    measured_polarity_sign = 1.0 if abs(phase_deg) <= 90.0 else -1.0
    polarity_matches_expected = measured_polarity_sign == expected_polarity_sign
    phase_error = abs(phase_deg) if expected_phase == 0.0 else min(abs(phase_deg - 180.0), abs(phase_deg + 180.0))
    reflected_load = expected_equation_value("reflected_load_primary")
    components = explanation.get("components", [])
    primary_inductor = next((item for item in components if item.get("kind") == "inductor"), {})
    primary_l = _parse_numeric_value(str(primary_inductor.get("value", "")))
    frequency = np.asarray(waveform.get("x", []), dtype=float)
    median_frequency = float(np.nanmedian(frequency[:n])) if frequency.size else None
    magnetizing_reactance = (
        2.0 * math.pi * median_frequency * primary_l
        if median_frequency and primary_l and primary_l > 0.0
        else None
    )
    source = next((item for item in components if item.get("kind") == "voltage_source"), {})
    source_current_trace = _trace(waveform, f"I({source.get('name', '')})") if source else None
    measured_input_impedance = None
    reflected_impedance_relative_error = None
    reflected_check_active = False
    if (
        reflected_load is not None
        and reflected_load > 0.0
        and magnetizing_reactance is not None
        and reflected_load < 0.5 * magnetizing_reactance
        and source_current_trace is not None
    ):
        source_current = np.asarray(source_current_trace)[:n]
        source_current = source_current[finite]
        current_mag = np.abs(source_current)
        input_z = np.abs(vp[finite]) / np.where(current_mag > 1e-15, current_mag, np.nan)
        input_z = input_z[np.isfinite(input_z)]
        if input_z.size >= 4:
            measured_input_impedance = float(np.median(input_z))
            reflected_impedance_relative_error = abs(measured_input_impedance - reflected_load) / max(reflected_load, 1e-15)
            reflected_check_active = True
    phase_tolerance_deg = 30.0 if reflected_check_active else 12.0
    ok = (
        ratio_error <= 0.08
        and spread <= 0.05
        and phase_error <= phase_tolerance_deg
        and polarity_matches_expected
        and (not reflected_check_active or (reflected_impedance_relative_error is not None and reflected_impedance_relative_error <= 0.12))
    )
    return {
        "name": "coupled_inductor_transformer_shape",
        "ok": ok,
        "primary_trace": f"V({primary})",
        "secondary_trace": f"V({secondary})",
        "expected_voltage_ratio": expected_ratio,
        "measured_median_voltage_ratio": median_ratio,
        "relative_ratio_error": ratio_error,
        "ratio_spread_5_95": spread,
        "mean_ratio_phase_deg": phase_deg,
        "expected_voltage_phase_deg": expected_phase,
        "expected_voltage_polarity_sign": expected_polarity_sign,
        "measured_voltage_polarity_sign": measured_polarity_sign,
        "polarity_matches_expected": polarity_matches_expected,
        "phase_error_deg": phase_error,
        "phase_tolerance_deg": phase_tolerance_deg,
        "reflected_load_primary_ohm": reflected_load,
        "magnetizing_reactance_ohm": magnetizing_reactance,
        "reflected_check_active": reflected_check_active,
        "measured_primary_input_impedance_ohm": measured_input_impedance,
        "reflected_impedance_relative_error": reflected_impedance_relative_error,
        "expected": "coupled-inductor secondary voltage magnitude should follow k*sqrt(Ls/Lp), and phase/polarity should follow the sensed dotted ends",
    }


def _vccs_transconductance_amp_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    input_trace = _trace_for_node(waveform, inp)
    output_trace = _trace_for_node(waveform, out)
    if input_trace is None or output_trace is None:
        return {"name": "vccs_transconductance_amp_shape", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    if not _looks_like_frequency_axis(waveform):
        return {"name": "vccs_transconductance_amp_shape", "ok": False, "reason": "AC frequency-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "vccs_transconductance_amp_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}

    expected_gain = None
    expected_phase = None
    for item in explanation.get("dominant_equations", []):
        text = str(item)
        gain_match = re.search(
            r"\bvccs_voltage_gain\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            text,
        )
        if gain_match:
            try:
                expected_gain = float(gain_match.group("value"))
            except Exception:
                expected_gain = None
        phase_match = re.search(
            r"\bexpected_voltage_phase_deg\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            text,
        )
        if phase_match:
            try:
                expected_phase = float(phase_match.group("value"))
            except Exception:
                expected_phase = None
    if expected_gain is None or abs(expected_gain) <= 0.0:
        return {"name": "vccs_transconductance_amp_shape", "ok": False, "reason": "missing vccs_voltage_gain equation"}
    if expected_phase is None:
        expected_phase = 0.0 if expected_gain >= 0.0 else 180.0
    vin = np.asarray(input_trace)
    vout = np.asarray(output_trace)
    n = min(vin.size, vout.size)
    if n < 4:
        return {"name": "vccs_transconductance_amp_shape", "ok": False, "reason": "too few AC points"}
    vin = vin[:n]
    vout = vout[:n]
    ratio = vout / np.where(np.abs(vin) > 1e-15, vin, np.nan)
    ratio_mag = np.abs(ratio)
    finite = np.isfinite(ratio_mag)
    ratio = ratio[finite]
    ratio_mag = ratio_mag[finite]
    if ratio_mag.size < 4:
        return {"name": "vccs_transconductance_amp_shape", "ok": False, "reason": "too few finite ratio points"}
    median_gain = float(np.median(ratio_mag))
    gain_error = abs(median_gain - abs(expected_gain)) / max(abs(expected_gain), 1e-15)
    spread = float((np.percentile(ratio_mag, 95) - np.percentile(ratio_mag, 5)) / max(median_gain, 1e-15))
    phase_deg = float(np.angle(np.nanmean(ratio), deg=True))
    phase_error = abs(phase_deg) if abs(expected_phase) < 90.0 else min(abs(phase_deg - 180.0), abs(phase_deg + 180.0))
    ok = gain_error <= 0.03 and spread <= 0.02 and phase_error <= 20.0
    return {
        "name": "vccs_transconductance_amp_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "expected_voltage_gain": expected_gain,
        "measured_median_gain_abs": median_gain,
        "gain_relative_error": gain_error,
        "gain_spread_5_95": spread,
        "expected_voltage_phase_deg": expected_phase,
        "measured_phase_deg": phase_deg,
        "phase_error_deg": phase_error,
        "expected": "VCCS plus grounded load should convert input voltage to load voltage with +/-gm*R gain",
    }


def _vcvs_voltage_gain_cell_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    input_trace = _trace_for_node(waveform, inp)
    output_trace = _trace_for_node(waveform, out)
    if input_trace is None or output_trace is None:
        return {"name": "vcvs_voltage_gain_cell_shape", "ok": False, "reason": f"missing V({inp}) or V({out})"}
    if not _looks_like_frequency_axis(waveform):
        return {"name": "vcvs_voltage_gain_cell_shape", "ok": False, "reason": "AC frequency-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "vcvs_voltage_gain_cell_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}

    expected_gain = None
    expected_phase = None
    for item in explanation.get("dominant_equations", []):
        text = str(item)
        gain_match = re.search(
            r"\bvcvs_voltage_gain\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            text,
        )
        if gain_match:
            try:
                expected_gain = float(gain_match.group("value"))
            except Exception:
                expected_gain = None
        phase_match = re.search(
            r"\bexpected_voltage_phase_deg\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            text,
        )
        if phase_match:
            try:
                expected_phase = float(phase_match.group("value"))
            except Exception:
                expected_phase = None
    if expected_gain is None or abs(expected_gain) <= 0.0:
        return {"name": "vcvs_voltage_gain_cell_shape", "ok": False, "reason": "missing vcvs_voltage_gain equation"}
    if expected_phase is None:
        expected_phase = 0.0 if expected_gain >= 0.0 else 180.0
    vin = np.asarray(input_trace)
    vout = np.asarray(output_trace)
    n = min(vin.size, vout.size)
    if n < 4:
        return {"name": "vcvs_voltage_gain_cell_shape", "ok": False, "reason": "too few AC points"}
    vin = vin[:n]
    vout = vout[:n]
    ratio = vout / np.where(np.abs(vin) > 1e-15, vin, np.nan)
    ratio_mag = np.abs(ratio)
    finite = np.isfinite(ratio_mag)
    ratio = ratio[finite]
    ratio_mag = ratio_mag[finite]
    if ratio_mag.size < 4:
        return {"name": "vcvs_voltage_gain_cell_shape", "ok": False, "reason": "too few finite ratio points"}
    median_gain = float(np.median(ratio_mag))
    gain_error = abs(median_gain - abs(expected_gain)) / max(abs(expected_gain), 1e-15)
    spread = float((np.percentile(ratio_mag, 95) - np.percentile(ratio_mag, 5)) / max(median_gain, 1e-15))
    phase_deg = float(np.angle(np.nanmean(ratio), deg=True))
    phase_error = abs(phase_deg) if abs(expected_phase) < 90.0 else min(abs(phase_deg - 180.0), abs(phase_deg + 180.0))
    ok = gain_error <= 0.03 and spread <= 0.02 and phase_error <= 20.0
    return {
        "name": "vcvs_voltage_gain_cell_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "expected_voltage_gain": expected_gain,
        "measured_median_gain_abs": median_gain,
        "gain_relative_error": gain_error,
        "gain_spread_5_95": spread,
        "expected_voltage_phase_deg": expected_phase,
        "measured_phase_deg": phase_deg,
        "phase_error_deg": phase_error,
        "expected": "VCVS should impose the output voltage as +/-A times the control voltage independent of grounded load resistance",
    }


def _cccs_current_gain_cell_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    sense_name = ""
    if isinstance(roles, dict):
        sense_name = next(
            (
                str(name) for name, role in roles.items()
                if "zero-volt sensing source" in str(role).lower()
            ),
            "",
        )
    input_trace = _trace_for_node(waveform, inp)
    output_trace = _trace_for_node(waveform, out)
    sense_current = _trace(waveform, f"I({sense_name})") if sense_name else None
    if input_trace is None or output_trace is None or sense_current is None:
        return {"name": "cccs_current_gain_cell_shape", "ok": False, "reason": f"missing V({inp}), V({out}), or I({sense_name})"}
    if not _looks_like_frequency_axis(waveform):
        return {"name": "cccs_current_gain_cell_shape", "ok": False, "reason": "AC frequency-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "cccs_current_gain_cell_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}

    expected_gain = None
    expected_phase = None
    sense_resistance = None
    for item in explanation.get("dominant_equations", []):
        text = str(item)
        gain_match = re.search(
            r"\bcccs_voltage_gain\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            text,
        )
        if gain_match:
            try:
                expected_gain = float(gain_match.group("value"))
            except Exception:
                expected_gain = None
        phase_match = re.search(
            r"\bexpected_voltage_phase_deg\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            text,
        )
        if phase_match:
            try:
                expected_phase = float(phase_match.group("value"))
            except Exception:
                expected_phase = None
        sense_match = re.search(
            r"\bsense_resistance\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            text,
        )
        if sense_match:
            try:
                sense_resistance = float(sense_match.group("value"))
            except Exception:
                sense_resistance = None
    if expected_gain is None or abs(expected_gain) <= 0.0:
        return {"name": "cccs_current_gain_cell_shape", "ok": False, "reason": "missing cccs_voltage_gain equation"}
    if sense_resistance is None or sense_resistance <= 0.0:
        return {"name": "cccs_current_gain_cell_shape", "ok": False, "reason": "missing sense_resistance equation"}
    if expected_phase is None:
        expected_phase = 0.0 if expected_gain >= 0.0 else 180.0
    vin = np.asarray(input_trace)
    vout = np.asarray(output_trace)
    isense = np.asarray(sense_current)
    n = min(vin.size, vout.size, isense.size)
    if n < 4:
        return {"name": "cccs_current_gain_cell_shape", "ok": False, "reason": "too few AC points"}
    vin = vin[:n]
    vout = vout[:n]
    isense = isense[:n]
    ratio = vout / np.where(np.abs(vin) > 1e-15, vin, np.nan)
    sense_ratio = isense / np.where(np.abs(vin) > 1e-15, vin, np.nan)
    ratio_mag = np.abs(ratio)
    sense_mag = np.abs(sense_ratio)
    finite = np.isfinite(ratio_mag) & np.isfinite(sense_mag)
    ratio = ratio[finite]
    ratio_mag = ratio_mag[finite]
    sense_mag = sense_mag[finite]
    if ratio_mag.size < 4:
        return {"name": "cccs_current_gain_cell_shape", "ok": False, "reason": "too few finite ratio points"}
    median_gain = float(np.median(ratio_mag))
    gain_error = abs(median_gain - abs(expected_gain)) / max(abs(expected_gain), 1e-15)
    spread = float((np.percentile(ratio_mag, 95) - np.percentile(ratio_mag, 5)) / max(median_gain, 1e-15))
    phase_deg = float(np.angle(np.nanmean(ratio), deg=True))
    phase_error = abs(phase_deg) if abs(expected_phase) < 90.0 else min(abs(phase_deg - 180.0), abs(phase_deg + 180.0))
    expected_sense = 1.0 / sense_resistance
    median_sense = float(np.median(sense_mag))
    sense_error = abs(median_sense - expected_sense) / max(expected_sense, 1e-15)
    ok = gain_error <= 0.03 and spread <= 0.02 and phase_error <= 20.0 and sense_error <= 0.03
    return {
        "name": "cccs_current_gain_cell_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "sense_current_trace": f"I({sense_name})",
        "expected_voltage_gain": expected_gain,
        "measured_median_gain_abs": median_gain,
        "gain_relative_error": gain_error,
        "gain_spread_5_95": spread,
        "expected_voltage_phase_deg": expected_phase,
        "measured_phase_deg": phase_deg,
        "phase_error_deg": phase_error,
        "expected_sense_current_per_volt": expected_sense,
        "measured_sense_current_per_volt": median_sense,
        "sense_current_relative_error": sense_error,
        "expected": "CCCS should multiply current through the named voltage source, then the grounded load converts output current to voltage",
    }


def _ccvs_transresistance_cell_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    sense_name = ""
    if isinstance(roles, dict):
        sense_name = next(
            (
                str(name) for name, role in roles.items()
                if "zero-volt sensing source" in str(role).lower()
            ),
            "",
        )
    input_trace = _trace_for_node(waveform, inp)
    output_trace = _trace_for_node(waveform, out)
    sense_current = _trace(waveform, f"I({sense_name})") if sense_name else None
    if input_trace is None or output_trace is None or sense_current is None:
        return {"name": "ccvs_transresistance_cell_shape", "ok": False, "reason": f"missing V({inp}), V({out}), or I({sense_name})"}
    if not _looks_like_frequency_axis(waveform):
        return {"name": "ccvs_transresistance_cell_shape", "ok": False, "reason": "AC frequency-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "ccvs_transresistance_cell_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}

    expected_gain = None
    expected_phase = None
    sense_resistance = None
    transresistance = None
    for item in explanation.get("dominant_equations", []):
        text = str(item)
        gain_match = re.search(
            r"\bccvs_voltage_gain\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            text,
        )
        if gain_match:
            try:
                expected_gain = float(gain_match.group("value"))
            except Exception:
                expected_gain = None
        phase_match = re.search(
            r"\bexpected_voltage_phase_deg\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            text,
        )
        if phase_match:
            try:
                expected_phase = float(phase_match.group("value"))
            except Exception:
                expected_phase = None
        sense_match = re.search(
            r"\bsense_resistance\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            text,
        )
        if sense_match:
            try:
                sense_resistance = float(sense_match.group("value"))
            except Exception:
                sense_resistance = None
        trans_match = re.search(
            r"\btransresistance\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
            text,
        )
        if trans_match:
            try:
                transresistance = float(trans_match.group("value"))
            except Exception:
                transresistance = None
    if expected_gain is None or abs(expected_gain) <= 0.0:
        return {"name": "ccvs_transresistance_cell_shape", "ok": False, "reason": "missing ccvs_voltage_gain equation"}
    if sense_resistance is None or sense_resistance <= 0.0:
        return {"name": "ccvs_transresistance_cell_shape", "ok": False, "reason": "missing sense_resistance equation"}
    if transresistance is None or abs(transresistance) <= 0.0:
        return {"name": "ccvs_transresistance_cell_shape", "ok": False, "reason": "missing transresistance equation"}
    if expected_phase is None:
        expected_phase = 0.0 if expected_gain >= 0.0 else 180.0
    vin = np.asarray(input_trace)
    vout = np.asarray(output_trace)
    isense = np.asarray(sense_current)
    n = min(vin.size, vout.size, isense.size)
    if n < 4:
        return {"name": "ccvs_transresistance_cell_shape", "ok": False, "reason": "too few AC points"}
    vin = vin[:n]
    vout = vout[:n]
    isense = isense[:n]
    gain_ratio = vout / np.where(np.abs(vin) > 1e-15, vin, np.nan)
    sense_ratio = isense / np.where(np.abs(vin) > 1e-15, vin, np.nan)
    trans_ratio = vout / np.where(np.abs(isense) > 1e-15, isense, np.nan)
    gain_mag = np.abs(gain_ratio)
    sense_mag = np.abs(sense_ratio)
    trans_mag = np.abs(trans_ratio)
    finite = np.isfinite(gain_mag) & np.isfinite(sense_mag) & np.isfinite(trans_mag)
    gain_ratio = gain_ratio[finite]
    gain_mag = gain_mag[finite]
    sense_mag = sense_mag[finite]
    trans_mag = trans_mag[finite]
    if gain_mag.size < 4:
        return {"name": "ccvs_transresistance_cell_shape", "ok": False, "reason": "too few finite ratio points"}
    median_gain = float(np.median(gain_mag))
    gain_error = abs(median_gain - abs(expected_gain)) / max(abs(expected_gain), 1e-15)
    spread = float((np.percentile(gain_mag, 95) - np.percentile(gain_mag, 5)) / max(median_gain, 1e-15))
    phase_deg = float(np.angle(np.nanmean(gain_ratio), deg=True))
    phase_error = abs(phase_deg) if abs(expected_phase) < 90.0 else min(abs(phase_deg - 180.0), abs(phase_deg + 180.0))
    expected_sense = 1.0 / sense_resistance
    median_sense = float(np.median(sense_mag))
    sense_error = abs(median_sense - expected_sense) / max(expected_sense, 1e-15)
    median_transresistance = float(np.median(trans_mag))
    trans_error = abs(median_transresistance - abs(transresistance)) / max(abs(transresistance), 1e-15)
    ok = gain_error <= 0.03 and spread <= 0.02 and phase_error <= 20.0 and sense_error <= 0.03 and trans_error <= 0.03
    return {
        "name": "ccvs_transresistance_cell_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "sense_current_trace": f"I({sense_name})",
        "expected_voltage_gain": expected_gain,
        "measured_median_gain_abs": median_gain,
        "gain_relative_error": gain_error,
        "gain_spread_5_95": spread,
        "expected_voltage_phase_deg": expected_phase,
        "measured_phase_deg": phase_deg,
        "phase_error_deg": phase_error,
        "expected_sense_current_per_volt": expected_sense,
        "measured_sense_current_per_volt": median_sense,
        "sense_current_relative_error": sense_error,
        "expected_transresistance_ohm": transresistance,
        "measured_transresistance_abs_ohm": median_transresistance,
        "transresistance_relative_error": trans_error,
        "expected": "CCVS should impose output voltage as transresistance times current through the named voltage source",
    }


def _voltage_controlled_switch_load_gate_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    control_node = ""
    if isinstance(roles, dict):
        control_node = next(
            (
                str(node) for node, role in roles.items()
                if "switch control node" in str(role).lower()
            ),
            "",
        )
    input_trace = _trace_for_node(waveform, inp)
    output_trace = _trace_for_node(waveform, out)
    control_trace = _trace_for_node(waveform, control_node) if control_node else None
    if input_trace is None or output_trace is None or control_trace is None:
        return {"name": "voltage_controlled_switch_load_gate_shape", "ok": False, "reason": f"missing V({inp}), V({out}), or V({control_node})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "voltage_controlled_switch_load_gate_shape", "ok": False, "reason": "transient waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "voltage_controlled_switch_load_gate_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}

    vin = np.asarray(input_trace, dtype=float)
    vout = np.asarray(output_trace, dtype=float)
    vctrl = np.asarray(control_trace, dtype=float)
    n = min(vin.size, vout.size, vctrl.size)
    if n < 20:
        return {"name": "voltage_controlled_switch_load_gate_shape", "ok": False, "reason": "too few transient points"}
    vin = vin[:n]
    vout = vout[:n]
    vctrl = vctrl[:n]
    finite = np.isfinite(vin) & np.isfinite(vout) & np.isfinite(vctrl)
    vin = vin[finite]
    vout = vout[finite]
    vctrl = vctrl[finite]
    if vin.size < 20:
        return {"name": "voltage_controlled_switch_load_gate_shape", "ok": False, "reason": "too few finite points"}
    ctrl_min = float(np.nanmin(vctrl))
    ctrl_max = float(np.nanmax(vctrl))
    ctrl_swing = ctrl_max - ctrl_min
    if ctrl_swing <= 0.5:
        return {"name": "voltage_controlled_switch_load_gate_shape", "ok": False, "reason": "control waveform has too little swing"}

    def expected_equation_value(name: str) -> float | None:
        for item in explanation.get("dominant_equations", []):
            match = re.search(
                rf"\b{name}\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
                str(item),
            )
            if match:
                try:
                    return float(match.group("value"))
                except Exception:
                    return None
        return None

    expected_on_ratio = expected_equation_value("switch_expected_on_ratio")
    expected_off_ratio = expected_equation_value("switch_expected_off_ratio")
    off_threshold = expected_equation_value("switch_control_off_threshold_estimate")
    on_threshold = expected_equation_value("switch_control_on_threshold_estimate")
    low_threshold_used = ctrl_min + 0.25 * ctrl_swing
    high_threshold_used = ctrl_min + 0.75 * ctrl_swing
    if (
        off_threshold is not None
        and on_threshold is not None
        and off_threshold < on_threshold
        and ctrl_min <= off_threshold <= ctrl_max
        and ctrl_min <= on_threshold <= ctrl_max
    ):
        low_threshold_used = off_threshold
        high_threshold_used = on_threshold
    low_mask = vctrl <= low_threshold_used
    high_mask = vctrl >= high_threshold_used
    if int(np.sum(low_mask)) < 5 or int(np.sum(high_mask)) < 5:
        low_threshold_used = ctrl_min + 0.25 * ctrl_swing
        high_threshold_used = ctrl_min + 0.75 * ctrl_swing
        low_mask = vctrl <= low_threshold_used
        high_mask = vctrl >= high_threshold_used
    if int(np.sum(low_mask)) < 5 or int(np.sum(high_mask)) < 5:
        return {"name": "voltage_controlled_switch_load_gate_shape", "ok": False, "reason": "not enough high/low control samples"}
    vin_scale = max(float(np.nanmedian(np.abs(vin[high_mask]))), 1e-15)
    follow_ratio = float(np.nanmedian(vout[high_mask] / np.where(np.abs(vin[high_mask]) > 1e-15, vin[high_mask], np.nan)))
    off_ratio = float(np.nanmedian(np.abs(vout[low_mask])) / vin_scale)
    high_vout = float(np.nanmedian(vout[high_mask]))
    low_vout = float(np.nanmedian(vout[low_mask]))
    on_ratio_error = (
        abs(follow_ratio - expected_on_ratio) / max(abs(expected_on_ratio), 1e-15)
        if expected_on_ratio is not None and abs(expected_on_ratio) > 0.0
        else None
    )
    off_ratio_error = (
        abs(off_ratio - expected_off_ratio) / max(abs(expected_off_ratio), 1e-15)
        if expected_off_ratio is not None and expected_off_ratio > 0.0
        else None
    )
    on_ok = on_ratio_error <= 0.05 if on_ratio_error is not None else follow_ratio >= 0.85
    off_ok = off_ratio_error <= 0.50 if off_ratio_error is not None else off_ratio <= 0.08
    ok = on_ok and off_ok and high_vout > low_vout + 0.5 * vin_scale
    return {
        "name": "voltage_controlled_switch_load_gate_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "control_trace": f"V({control_node})",
        "control_low_threshold_used": low_threshold_used,
        "control_high_threshold_used": high_threshold_used,
        "expected_on_ratio_from_model": expected_on_ratio,
        "expected_off_ratio_from_model": expected_off_ratio,
        "median_output_high_control": high_vout,
        "median_output_low_control": low_vout,
        "median_follow_ratio_high_control": follow_ratio,
        "median_off_ratio_low_control": off_ratio,
        "on_ratio_relative_error": on_ratio_error,
        "off_ratio_relative_error": off_ratio_error,
        "expected": "voltage-controlled switch should pass the input in the on interval and isolate the load in the off interval",
    }


def _switch_sample_and_hold_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "hold") or "hold")
    roles = explanation.get("component_roles", {})
    control_node = ""
    if isinstance(roles, dict):
        control_node = next(
            (
                str(node) for node, role in roles.items()
                if "sample-control node" in str(role).lower()
            ),
            "",
        )
    input_trace = _trace_for_node(waveform, inp)
    output_trace = _trace_for_node(waveform, out)
    control_trace = _trace_for_node(waveform, control_node) if control_node else None
    if input_trace is None or output_trace is None or control_trace is None:
        return {"name": "switch_sample_and_hold_shape", "ok": False, "reason": f"missing V({inp}), V({out}), or V({control_node})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "switch_sample_and_hold_shape", "ok": False, "reason": "transient waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "switch_sample_and_hold_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}

    vin = np.asarray(input_trace, dtype=float)
    vout = np.asarray(output_trace, dtype=float)
    vctrl = np.asarray(control_trace, dtype=float)
    n = min(vin.size, vout.size, vctrl.size)
    if n < 40:
        return {"name": "switch_sample_and_hold_shape", "ok": False, "reason": "too few transient points"}
    vin = vin[:n]
    vout = vout[:n]
    vctrl = vctrl[:n]
    finite = np.isfinite(vin) & np.isfinite(vout) & np.isfinite(vctrl)
    vin = vin[finite]
    vout = vout[finite]
    vctrl = vctrl[finite]
    if vin.size < 40:
        return {"name": "switch_sample_and_hold_shape", "ok": False, "reason": "too few finite points"}
    ctrl_min = float(np.nanmin(vctrl))
    ctrl_max = float(np.nanmax(vctrl))
    ctrl_swing = ctrl_max - ctrl_min
    if ctrl_swing <= 0.5:
        return {"name": "switch_sample_and_hold_shape", "ok": False, "reason": "control waveform has too little swing"}

    def expected_equation_value(name: str) -> float | None:
        for item in explanation.get("dominant_equations", []):
            match = re.search(
                rf"\b{name}\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
                str(item),
            )
            if match:
                try:
                    return float(match.group("value"))
                except Exception:
                    return None
        return None

    off_threshold = expected_equation_value("switch_control_off_threshold_estimate")
    on_threshold = expected_equation_value("switch_control_on_threshold_estimate")
    low_threshold_used = ctrl_min + 0.25 * ctrl_swing
    high_threshold_used = ctrl_min + 0.75 * ctrl_swing
    if (
        off_threshold is not None
        and on_threshold is not None
        and off_threshold < on_threshold
        and ctrl_min <= off_threshold <= ctrl_max
        and ctrl_min <= on_threshold <= ctrl_max
    ):
        low_threshold_used = off_threshold
        high_threshold_used = on_threshold
    low_mask = vctrl <= low_threshold_used
    high_mask = vctrl >= high_threshold_used
    if int(np.sum(low_mask)) < 8 or int(np.sum(high_mask)) < 8:
        low_threshold_used = ctrl_min + 0.25 * ctrl_swing
        high_threshold_used = ctrl_min + 0.75 * ctrl_swing
        low_mask = vctrl <= low_threshold_used
        high_mask = vctrl >= high_threshold_used
    if int(np.sum(low_mask)) < 8 or int(np.sum(high_mask)) < 8:
        return {"name": "switch_sample_and_hold_shape", "ok": False, "reason": "not enough sample/hold interval points"}
    signal_span = max(float(np.nanpercentile(vin, 95) - np.nanpercentile(vin, 5)), 1e-12)
    track_error = np.abs(vout[high_mask] - vin[high_mask])
    median_track_error = float(np.nanmedian(track_error))
    p90_track_error = float(np.nanpercentile(track_error, 90))
    low_vout = vout[low_mask]
    low_vin = vin[low_mask]
    hold_steps = np.abs(np.diff(low_vout))
    input_steps = np.abs(np.diff(low_vin))
    if hold_steps.size < 4 or input_steps.size < 4:
        return {"name": "switch_sample_and_hold_shape", "ok": False, "reason": "not enough hold interval samples"}
    median_hold_step = float(np.nanmedian(hold_steps))
    median_input_step = float(np.nanmedian(input_steps))
    hold_to_input_step_ratio = median_hold_step / max(median_input_step, 1e-15)
    output_span = float(np.nanpercentile(vout, 95) - np.nanpercentile(vout, 5))
    ok = (
        median_track_error <= 0.08 * signal_span
        and p90_track_error <= 0.18 * signal_span
        and hold_to_input_step_ratio <= 0.08
        and output_span >= 0.35 * signal_span
    )
    return {
        "name": "switch_sample_and_hold_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "control_trace": f"V({control_node})",
        "control_low_threshold_used": low_threshold_used,
        "control_high_threshold_used": high_threshold_used,
        "signal_span_v": signal_span,
        "output_span_v": output_span,
        "median_track_error_high_control_v": median_track_error,
        "p90_track_error_high_control_v": p90_track_error,
        "median_abs_hold_step_low_control_v": median_hold_step,
        "median_abs_input_step_low_control_v": median_input_step,
        "hold_to_input_step_ratio_low_control": hold_to_input_step_ratio,
        "expected": "sample-and-hold should acquire the input when the switch is on and hold a nearly flat capacitor voltage when the switch is off",
    }


def _current_controlled_switch_load_gate_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    inp = str(explanation.get("input_node", "in") or "in")
    out = str(explanation.get("primary_output_node", "out") or "out")
    roles = explanation.get("component_roles", {})
    sense_name = ""
    if isinstance(roles, dict):
        sense_name = next(
            (
                str(name) for name, role in roles.items()
                if "zero-volt sensing source" in str(role).lower()
            ),
            "",
        )
    input_trace = _trace_for_node(waveform, inp)
    output_trace = _trace_for_node(waveform, out)
    sense_current_trace = _trace(waveform, f"I({sense_name})") if sense_name else None
    if input_trace is None or output_trace is None or sense_current_trace is None:
        return {"name": "current_controlled_switch_load_gate_shape", "ok": False, "reason": f"missing V({inp}), V({out}), or I({sense_name})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "current_controlled_switch_load_gate_shape", "ok": False, "reason": "transient waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "current_controlled_switch_load_gate_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}

    vin = np.asarray(input_trace, dtype=float)
    vout = np.asarray(output_trace, dtype=float)
    isense = np.real(np.asarray(sense_current_trace)).astype(float)
    n = min(vin.size, vout.size, isense.size)
    if n < 20:
        return {"name": "current_controlled_switch_load_gate_shape", "ok": False, "reason": "too few transient points"}
    vin = vin[:n]
    vout = vout[:n]
    isense = isense[:n]
    finite = np.isfinite(vin) & np.isfinite(vout) & np.isfinite(isense)
    vin = vin[finite]
    vout = vout[finite]
    isense = isense[finite]
    if vin.size < 20:
        return {"name": "current_controlled_switch_load_gate_shape", "ok": False, "reason": "too few finite points"}
    current_min = float(np.nanmin(isense))
    current_max = float(np.nanmax(isense))
    current_swing = current_max - current_min
    if current_swing <= 1e-9:
        return {"name": "current_controlled_switch_load_gate_shape", "ok": False, "reason": "sense current waveform has too little swing"}

    def expected_equation_value(name: str) -> float | None:
        for item in explanation.get("dominant_equations", []):
            match = re.search(
                rf"\b{name}\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
                str(item),
            )
            if match:
                try:
                    return float(match.group("value"))
                except Exception:
                    return None
        return None

    expected_on_ratio = expected_equation_value("current_switch_expected_on_ratio")
    expected_off_ratio = expected_equation_value("current_switch_expected_off_ratio")
    off_threshold = expected_equation_value("current_switch_off_threshold_estimate")
    on_threshold = expected_equation_value("current_switch_on_threshold_estimate")
    low_threshold_used = current_min + 0.25 * current_swing
    high_threshold_used = current_min + 0.75 * current_swing
    if (
        off_threshold is not None
        and on_threshold is not None
        and off_threshold < on_threshold
        and current_min <= off_threshold <= current_max
        and current_min <= on_threshold <= current_max
    ):
        low_threshold_used = off_threshold
        high_threshold_used = on_threshold
    low_mask = isense <= low_threshold_used
    high_mask = isense >= high_threshold_used
    if int(np.sum(low_mask)) < 5 or int(np.sum(high_mask)) < 5:
        low_threshold_used = current_min + 0.25 * current_swing
        high_threshold_used = current_min + 0.75 * current_swing
        low_mask = isense <= low_threshold_used
        high_mask = isense >= high_threshold_used
    if int(np.sum(low_mask)) < 5 or int(np.sum(high_mask)) < 5:
        return {"name": "current_controlled_switch_load_gate_shape", "ok": False, "reason": "not enough high/low control-current samples"}
    vin_scale = max(float(np.nanmedian(np.abs(vin[high_mask]))), 1e-15)
    follow_ratio = float(np.nanmedian(vout[high_mask] / np.where(np.abs(vin[high_mask]) > 1e-15, vin[high_mask], np.nan)))
    off_ratio = float(np.nanmedian(np.abs(vout[low_mask])) / vin_scale)
    high_vout = float(np.nanmedian(vout[high_mask]))
    low_vout = float(np.nanmedian(vout[low_mask]))
    high_current = float(np.nanmedian(isense[high_mask]))
    low_current = float(np.nanmedian(isense[low_mask]))
    on_ratio_error = (
        abs(follow_ratio - expected_on_ratio) / max(abs(expected_on_ratio), 1e-15)
        if expected_on_ratio is not None and abs(expected_on_ratio) > 0.0
        else None
    )
    off_ratio_error = (
        abs(off_ratio - expected_off_ratio) / max(abs(expected_off_ratio), 1e-15)
        if expected_off_ratio is not None and expected_off_ratio > 0.0
        else None
    )
    on_ok = on_ratio_error <= 0.05 if on_ratio_error is not None else follow_ratio >= 0.85
    off_ok = off_ratio_error <= 0.50 if off_ratio_error is not None else off_ratio <= 0.08
    ok = on_ok and off_ok and high_vout > low_vout + 0.5 * vin_scale
    return {
        "name": "current_controlled_switch_load_gate_shape",
        "ok": ok,
        "input_trace": f"V({inp})",
        "output_trace": f"V({out})",
        "sense_current_trace": f"I({sense_name})",
        "control_low_current_threshold_used": low_threshold_used,
        "control_high_current_threshold_used": high_threshold_used,
        "expected_on_ratio_from_model": expected_on_ratio,
        "expected_off_ratio_from_model": expected_off_ratio,
        "median_sense_current_high_interval": high_current,
        "median_sense_current_low_interval": low_current,
        "median_output_high_current": high_vout,
        "median_output_low_current": low_vout,
        "median_follow_ratio_high_current": follow_ratio,
        "median_off_ratio_low_current": off_ratio,
        "on_ratio_relative_error": on_ratio_error,
        "off_ratio_relative_error": off_ratio_error,
        "expected": "current-controlled switch should pass the input in the on-current interval and isolate the load in the off-current interval",
    }


def _diode_clamped_inductor_freewheel_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    components = explanation.get("components", [])
    inductor = next((item for item in components if item.get("kind") == "inductor"), {})
    diode = next((item for item in components if item.get("kind") == "diode"), {})
    inductor_name = str(inductor.get("name", ""))
    diode_name = str(diode.get("name", ""))
    inductor_nodes = inductor.get("nodes", [])
    inductor_node = ""
    if isinstance(inductor_nodes, list) and inductor_nodes:
        inductor_node = str(inductor_nodes[0])
    inductance = _parse_numeric_value(str(inductor.get("value", "")))
    diode_nodes = diode.get("nodes", [])
    clamp_node = ""
    if isinstance(diode_nodes, list) and len(diode_nodes) >= 2:
        clamp_node = str(diode_nodes[1])
    current_trace = _trace(waveform, f"I({inductor_name})") if inductor_name else None
    diode_trace = _trace(waveform, f"I({diode_name})") if diode_name else None
    clamp_trace = _trace_for_node(waveform, clamp_node) if clamp_node else None
    inductor_voltage_trace = _trace_for_node(waveform, inductor_node) if inductor_node else None
    x = waveform.get("x")
    if current_trace is None or diode_trace is None or clamp_trace is None or x is None:
        return {
            "name": "diode_clamped_inductor_freewheel_shape",
            "ok": False,
            "reason": f"missing time axis, I({inductor_name}), I({diode_name}), or V({clamp_node})",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": "diode_clamped_inductor_freewheel_shape", "ok": False, "reason": "transient time-axis waveform required"}
    expected_initial = _expected_initial_current(explanation)
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "diode_clamped_inductor_freewheel_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    il = np.real(np.asarray(current_trace)).astype(float)
    idio = np.real(np.asarray(diode_trace)).astype(float)
    vclamp = np.real(np.asarray(clamp_trace)).astype(float)
    vinductor = np.real(np.asarray(inductor_voltage_trace)).astype(float) if inductor_voltage_trace is not None else None
    n = min(time.size, il.size, idio.size, vclamp.size)
    if vinductor is not None:
        n = min(n, vinductor.size)
    if n < 32:
        return {"name": "diode_clamped_inductor_freewheel_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    il = il[:n]
    idio = idio[:n]
    vclamp = vclamp[:n]
    if vinductor is not None:
        vinductor = vinductor[:n]
    finite = np.isfinite(time) & np.isfinite(il) & np.isfinite(idio) & np.isfinite(vclamp)
    if vinductor is not None:
        finite &= np.isfinite(vinductor)
    time = time[finite]
    il = il[finite]
    idio = idio[finite]
    vclamp = vclamp[finite]
    if vinductor is not None:
        vinductor = vinductor[finite]
    if time.size < 32:
        return {"name": "diode_clamped_inductor_freewheel_shape", "ok": False, "reason": "too few finite points"}
    early_n = max(4, int(0.08 * il.size))
    peak_il = float(np.max(il[:early_n]))
    if peak_il <= 1e-12:
        return {"name": "diode_clamped_inductor_freewheel_shape", "ok": False, "reason": "no positive initial inductor current"}
    active_mask = il > max(0.05 * peak_il, 1e-9)
    if int(np.count_nonzero(active_mask)) < 8:
        return {"name": "diode_clamped_inductor_freewheel_shape", "ok": False, "reason": "too few diode-conduction samples"}
    diffs = np.diff(il)
    active_diffs = np.abs(diffs) > max(peak_il * 1e-5, 1e-12)
    monotonic_decay_fraction = 1.0
    if int(np.count_nonzero(active_diffs)):
        monotonic_decay_fraction = float(np.count_nonzero(diffs[active_diffs] <= 0.0) / np.count_nonzero(active_diffs))
    peak_diode_current = float(np.max(idio[:max(early_n, int(0.2 * idio.size))]))
    diode_peak_ratio = peak_diode_current / max(peak_il, 1e-15)
    current_error = idio[active_mask] - il[active_mask]
    current_match_nrmse = float(np.sqrt(np.mean(current_error ** 2)) / max(peak_il, 1e-15))
    clamp_median = float(np.median(vclamp[active_mask]))
    clamp_min = float(np.min(vclamp[active_mask]))
    tail_current_ratio = float(np.median(np.abs(il[max(0, int(0.85 * il.size)):])) / max(peak_il, 1e-15))
    fitted_slope = None
    expected_slope = None
    slope_relative_error = None
    slope_law_ok = True
    if inductance is not None and inductance > 0.0 and vinductor is not None:
        law_mask = active_mask & (il <= 0.85 * peak_il) & (il >= 0.15 * peak_il)
        if int(np.count_nonzero(law_mask)) < 8:
            law_mask = active_mask
        if int(np.count_nonzero(law_mask)) >= 8:
            fit_time = time[law_mask]
            fit_current = il[law_mask]
            if float(fit_time[-1] - fit_time[0]) > 0.0:
                coeff = np.polyfit(fit_time, fit_current, 1)
                fitted_slope = float(coeff[0])
                expected_slope = float(np.median(vinductor[law_mask]) / inductance)
                if abs(expected_slope) > 1e-15:
                    slope_relative_error = abs(fitted_slope - expected_slope) / abs(expected_slope)
                    slope_law_ok = (
                        fitted_slope < 0.0
                        and expected_slope < 0.0
                        and slope_relative_error <= 0.12
                    )
    initial_relative_error = None
    initial_ok = True
    if expected_initial is not None and abs(expected_initial) > 0.0:
        initial_relative_error = abs(peak_il - expected_initial) / max(abs(expected_initial), 1e-15)
        initial_ok = initial_relative_error <= 0.08
    ok = (
        initial_ok
        and monotonic_decay_fraction >= 0.97
        and 0.80 <= diode_peak_ratio <= 1.10
        and current_match_nrmse <= 0.08
        and -1.25 <= clamp_median <= -0.2
        and tail_current_ratio <= 0.05
        and slope_law_ok
    )
    return {
        "name": "diode_clamped_inductor_freewheel_shape",
        "ok": ok,
        "inductor_trace": f"I({inductor_name})",
        "diode_trace": f"I({diode_name})",
        "clamp_trace": f"V({clamp_node})",
        "expected_initial_current_a": expected_initial,
        "peak_inductor_current_a": peak_il,
        "initial_relative_error": initial_relative_error,
        "peak_diode_current_a": peak_diode_current,
        "diode_peak_to_inductor_peak_ratio": diode_peak_ratio,
        "diode_inductor_current_nrmse": current_match_nrmse,
        "clamp_voltage_median_v": clamp_median,
        "clamp_voltage_min_v": clamp_min,
        "tail_current_to_peak_ratio": tail_current_ratio,
        "inductor_voltage_trace": f"V({inductor_node})" if inductor_voltage_trace is not None else "",
        "inductance_h": inductance,
        "fitted_current_decay_slope_a_per_s": fitted_slope,
        "expected_current_decay_slope_from_vl_over_l_a_per_s": expected_slope,
        "slope_law_relative_error": slope_relative_error,
        "monotonic_decay_fraction": monotonic_decay_fraction,
        "expected": "diode freewheel path should carry the inductor current while clamping the return node below ground, with decay slope set by V(L)/L",
    }


def _series_rl_step_current_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    components = explanation.get("components", [])
    inductor_name = next((item.get("name") for item in components if item.get("kind") == "inductor"), "")
    current_trace = _trace(waveform, f"I({inductor_name})") if inductor_name else None
    x = waveform.get("x")
    if current_trace is None or x is None:
        return {"name": "series_rl_step_current_shape", "ok": False, "reason": f"missing time axis or I({inductor_name})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "series_rl_step_current_shape", "ok": False, "reason": "transient time-axis waveform required"}
    tau = _expected_rl_tau(explanation)
    final_current = _expected_final_current(explanation)
    if tau is None or tau <= 0.0 or final_current is None:
        return {"name": "series_rl_step_current_shape", "ok": False, "reason": "missing rl_tau or final_current equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "series_rl_step_current_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    current = np.real(np.asarray(current_trace)).astype(float)
    n = min(time.size, current.size)
    if n < 32:
        return {"name": "series_rl_step_current_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    current = current[:n]
    finite = np.isfinite(time) & np.isfinite(current)
    time = time[finite]
    current = current[finite]
    if time.size < 32:
        return {"name": "series_rl_step_current_shape", "ok": False, "reason": "too few finite points"}
    initial = float(current[0])
    delta = final_current - initial
    if abs(delta) <= 1e-15:
        return {"name": "series_rl_step_current_shape", "ok": False, "reason": "ambiguous final-current change"}
    direction = 1.0 if delta >= 0.0 else -1.0
    diffs = np.diff(current)
    active = np.abs(diffs) > max(abs(delta) * 1e-5, 1e-12)
    monotonic_fraction = 1.0
    if int(np.count_nonzero(active)):
        monotonic_fraction = float(np.count_nonzero(direction * diffs[active] >= 0.0) / np.count_nonzero(active))
    target_time = float(time[0] + tau)
    if target_time > float(time[-1]):
        return {"name": "series_rl_step_current_shape", "ok": False, "reason": "run is shorter than one RL time constant"}
    one_tau_current = float(np.interp(target_time, time, current))
    one_tau_fraction = (one_tau_current - initial) / delta
    tail_start = max(0, int(0.8 * current.size))
    tail_current = float(np.median(current[tail_start:]))
    final_relative_error = abs(tail_current - final_current) / max(abs(delta), 1e-15)
    progress = (current - initial) / delta
    fit_mask = (progress > 0.05) & (progress < 0.95) & np.isfinite(progress)
    fitted_tau = None
    tau_relative_error = None
    if int(np.count_nonzero(fit_mask)) >= 8:
        fit_time = time[fit_mask] - float(time[0])
        fit_y = np.log(np.clip(1.0 - progress[fit_mask], 1e-12, 1.0))
        coeff = np.polyfit(fit_time, fit_y, 1)
        if coeff[0] < 0:
            fitted_tau = float(-1.0 / coeff[0])
            tau_relative_error = abs(fitted_tau - tau) / tau
    ok = (
        monotonic_fraction >= 0.97
        and 0.55 <= one_tau_fraction <= 0.72
        and final_relative_error <= 0.05
        and (tau_relative_error is None or tau_relative_error <= 0.08)
    )
    return {
        "name": "series_rl_step_current_shape",
        "ok": ok,
        "trace": f"I({inductor_name})",
        "expected_tau_s": tau,
        "fitted_tau_s": fitted_tau,
        "relative_tau_error": tau_relative_error,
        "expected_final_current_a": final_current,
        "tail_current_a": tail_current,
        "final_relative_error": final_relative_error,
        "one_tau_current_a": one_tau_current,
        "one_tau_fraction": float(one_tau_fraction),
        "monotonic_fraction": monotonic_fraction,
        "expected": "series R-L step current should move exponentially toward V/R with tau=L/R",
    }


def _parallel_rl_current_decay_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    components = explanation.get("components", [])
    inductor_name = next((item.get("name") for item in components if item.get("kind") == "inductor"), "")
    current_trace = _trace(waveform, f"I({inductor_name})") if inductor_name else None
    x = waveform.get("x")
    if current_trace is None or x is None:
        return {"name": "parallel_rl_current_decay_shape", "ok": False, "reason": f"missing time axis or I({inductor_name})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "parallel_rl_current_decay_shape", "ok": False, "reason": "transient time-axis waveform required"}
    tau = _expected_rl_tau(explanation)
    initial_current = _expected_initial_current(explanation)
    if tau is None or tau <= 0.0 or initial_current is None or abs(initial_current) <= 0.0:
        return {"name": "parallel_rl_current_decay_shape", "ok": False, "reason": "missing rl_tau or initial_current equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "parallel_rl_current_decay_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    current = np.real(np.asarray(current_trace)).astype(float)
    n = min(time.size, current.size)
    if n < 32:
        return {"name": "parallel_rl_current_decay_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    current = current[:n]
    finite = np.isfinite(time) & np.isfinite(current)
    time = time[finite]
    current = current[finite]
    if time.size < 32:
        return {"name": "parallel_rl_current_decay_shape", "ok": False, "reason": "too few finite points"}
    early_n = max(4, int(0.08 * current.size))
    start_index = int(np.argmax(np.abs(current[:early_n])))
    time_decay = time[start_index:] - float(time[start_index])
    current_decay = current[start_index:]
    peak_current = float(current_decay[0])
    if abs(peak_current) <= 1e-15:
        return {"name": "parallel_rl_current_decay_shape", "ok": False, "reason": "no nonzero initial-current peak"}
    target_time = tau
    if target_time > float(time_decay[-1]):
        return {"name": "parallel_rl_current_decay_shape", "ok": False, "reason": "run is shorter than one RL time constant"}
    normalized = current_decay / peak_current
    one_tau_fraction = float(np.interp(target_time, time_decay, normalized))
    tail_abs_fraction = float(np.median(np.abs(normalized[max(0, int(0.8 * normalized.size)):])))
    abs_norm = np.abs(normalized)
    diffs = np.diff(abs_norm)
    active = np.abs(diffs) > 1e-5
    monotonic_decay_fraction = 1.0
    if int(np.count_nonzero(active)):
        monotonic_decay_fraction = float(np.count_nonzero(diffs[active] <= 0.0) / np.count_nonzero(active))
    fit_mask = (abs_norm > 0.05) & (abs_norm < 0.95) & np.isfinite(abs_norm)
    fitted_tau = None
    tau_relative_error = None
    if int(np.count_nonzero(fit_mask)) >= 8:
        fit_time = time_decay[fit_mask]
        fit_y = np.log(np.clip(abs_norm[fit_mask], 1e-12, 1.0))
        coeff = np.polyfit(fit_time, fit_y, 1)
        if coeff[0] < 0:
            fitted_tau = float(-1.0 / coeff[0])
            tau_relative_error = abs(fitted_tau - tau) / tau
    peak_relative_error = abs(abs(peak_current) - abs(initial_current)) / max(abs(initial_current), 1e-15)
    ok = (
        peak_relative_error <= 0.05
        and 0.30 <= abs(one_tau_fraction) <= 0.43
        and tail_abs_fraction <= 0.04
        and monotonic_decay_fraction >= 0.97
        and (tau_relative_error is None or tau_relative_error <= 0.08)
    )
    return {
        "name": "parallel_rl_current_decay_shape",
        "ok": ok,
        "trace": f"I({inductor_name})",
        "expected_tau_s": tau,
        "fitted_tau_s": fitted_tau,
        "relative_tau_error": tau_relative_error,
        "expected_initial_current_a": initial_current,
        "peak_current_a": peak_current,
        "peak_relative_error": peak_relative_error,
        "one_tau_fraction": one_tau_fraction,
        "tail_abs_fraction": tail_abs_fraction,
        "monotonic_decay_fraction": monotonic_decay_fraction,
        "decay_start_s": float(time[start_index]),
        "expected": "parallel R-L natural response should exponentially decay from initial current toward zero with tau=L/R",
    }


def _supply_decoupling_load_step_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    vout = _trace_for_node(waveform, out)
    x = waveform.get("x")
    components = explanation.get("components", [])
    current_name = next((item.get("name") for item in components if item.get("kind") == "current_source"), "")
    iload = _trace(waveform, f"I({current_name})") if current_name else None
    if vout is None or x is None:
        return {"name": "supply_decoupling_load_step_shape", "ok": False, "reason": f"missing time axis or V({out})"}
    if iload is None:
        return {"name": "supply_decoupling_load_step_shape", "ok": False, "reason": f"missing I({current_name}) load-current trace"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "supply_decoupling_load_step_shape", "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "supply_decoupling_load_step_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    voltage = np.real(np.asarray(vout)).astype(float)
    load = np.abs(np.real(np.asarray(iload)).astype(float))
    n = min(time.size, voltage.size, load.size)
    if n < 32:
        return {"name": "supply_decoupling_load_step_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    voltage = voltage[:n]
    load = load[:n]
    finite = np.isfinite(time) & np.isfinite(voltage) & np.isfinite(load)
    time = time[finite]
    voltage = voltage[finite]
    load = load[finite]
    if time.size < 32:
        return {"name": "supply_decoupling_load_step_shape", "ok": False, "reason": "too few finite points"}
    load_low = float(np.percentile(load, 5))
    load_high = float(np.percentile(load, 99))
    load_span = load_high - load_low
    if load_span <= max(abs(load_high), 1.0) * 1e-6:
        load_low = float(np.min(load))
        load_high = float(np.max(load))
        load_span = load_high - load_low
    if load_span <= max(abs(load_high), 1.0) * 1e-6:
        return {"name": "supply_decoupling_load_step_shape", "ok": False, "reason": "load current has no clear step"}
    high_mask = load >= (load_low + 0.5 * load_span)
    high_indices = np.flatnonzero(high_mask)
    if high_indices.size < 4:
        return {"name": "supply_decoupling_load_step_shape", "ok": False, "reason": "too few load-step samples"}
    start = int(high_indices[0])
    end = int(high_indices[-1])
    pulse_width = max(4, end - start + 1)
    pre_start = max(0, start - max(4, pulse_width // 2))
    pre_slice = voltage[pre_start:start]
    pulse_slice = voltage[start:end + 1]
    delayed_post_start = end + 1 + 2 * pulse_width
    post_start = delayed_post_start if delayed_post_start + max(4, pulse_width // 2) <= voltage.size else end + 1
    post_end = min(voltage.size, post_start + max(4, pulse_width))
    post_slice = voltage[post_start:post_end]
    if pre_slice.size < 4 or pulse_slice.size < 4 or post_slice.size < 4:
        return {"name": "supply_decoupling_load_step_shape", "ok": False, "reason": "insufficient pre/pulse/post samples"}
    pre_level = float(np.median(pre_slice))
    pulse_min = float(np.min(pulse_slice))
    post_level = float(np.median(post_slice))
    droop = pre_level - pulse_min
    recovery = post_level - pulse_min
    pre_to_post_error = abs(post_level - pre_level)
    ok = (
        droop > max(1e-3, 0.005 * max(abs(pre_level), 1.0))
        and recovery > 0.5 * droop
        and pre_to_post_error <= max(0.1 * max(abs(droop), 1e-9), 0.05 * max(abs(pre_level), 1.0))
    )
    return {
        "name": "supply_decoupling_load_step_shape",
        "ok": ok,
        "trace": f"V({out})",
        "load_trace": f"I({current_name})",
        "load_low_a": load_low,
        "load_high_a": load_high,
        "pre_level_v": pre_level,
        "pulse_min_v": pulse_min,
        "post_level_v": post_level,
        "droop_v": droop,
        "recovery_v": recovery,
        "pre_to_post_error_v": pre_to_post_error,
        "pulse_start_s": float(time[start]),
        "pulse_end_s": float(time[end]),
        "expected": "decoupled rail should droop during a load-current pulse and recover after the pulse ends",
    }


def _current_source_capacitor_ramp_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    x = waveform.get("x")
    if y is None or x is None:
        return {"name": "current_source_capacitor_ramp_shape", "ok": False, "reason": f"missing time axis or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "current_source_capacitor_ramp_shape", "ok": False, "reason": "transient time-axis waveform required"}
    expected_slope = _expected_ramp_slope(explanation)
    if expected_slope is None:
        return {"name": "current_source_capacitor_ramp_shape", "ok": False, "reason": "missing ramp_slope equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "current_source_capacitor_ramp_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    voltage = np.real(np.asarray(y)).astype(float)
    n = min(time.size, voltage.size)
    if n < 16:
        return {"name": "current_source_capacitor_ramp_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    voltage = voltage[:n]
    finite = np.isfinite(time) & np.isfinite(voltage)
    time = time[finite]
    voltage = voltage[finite]
    if time.size < 16:
        return {"name": "current_source_capacitor_ramp_shape", "ok": False, "reason": "too few finite points"}
    lo = int(0.15 * time.size)
    hi = max(lo + 8, int(0.85 * time.size))
    time_fit = time[lo:hi]
    voltage_fit = voltage[lo:hi]
    if time_fit.size < 8:
        return {"name": "current_source_capacitor_ramp_shape", "ok": False, "reason": "too few fit points"}
    coeff = np.polyfit(time_fit, voltage_fit, 1)
    fitted_slope = float(coeff[0])
    fitted = coeff[0] * time_fit + coeff[1]
    residual = voltage_fit - fitted
    ss_res = float(np.sum(residual ** 2))
    centered = voltage_fit - float(np.mean(voltage_fit))
    ss_tot = float(np.sum(centered ** 2))
    r_squared = 1.0 - ss_res / max(ss_tot, 1e-30)
    slope_error = abs(fitted_slope - expected_slope) / max(abs(expected_slope), 1e-30)
    ok = slope_error <= 0.03 and r_squared >= 0.999
    return {
        "name": "current_source_capacitor_ramp_shape",
        "ok": ok,
        "trace": f"V({out})",
        "expected_slope_v_per_s": expected_slope,
        "fitted_slope_v_per_s": fitted_slope,
        "relative_slope_error": slope_error,
        "r_squared": r_squared,
        "fit_start_s": float(time_fit[0]),
        "fit_end_s": float(time_fit[-1]),
        "expected": "constant current into a capacitor should create a linear voltage ramp with slope I/C",
    }


def _capacitive_charge_sharing_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "a") or "a")
    inp = str(explanation.get("input_node", "b") or "b")
    vout_trace = _trace_for_node(waveform, out)
    vin_trace = _trace_for_node(waveform, inp)
    x = waveform.get("x")
    if vout_trace is None or vin_trace is None or x is None:
        return {"name": "capacitive_charge_sharing_shape", "ok": False, "reason": f"missing time axis, V({out}), or V({inp})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "capacitive_charge_sharing_shape", "ok": False, "reason": "transient time-axis waveform required"}
    expected_final = None
    expected_tau = None
    expected_delta = None
    for item in explanation.get("dominant_equations", []):
        text = str(item)
        for name, target in (
            ("charge_sharing_final_voltage", "final"),
            ("charge_sharing_tau", "tau"),
            ("initial_delta_voltage", "delta"),
        ):
            match = re.search(
                rf"\b{name}\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)",
                text,
            )
            if not match:
                continue
            try:
                value = float(match.group("value"))
            except Exception:
                continue
            if target == "final":
                expected_final = value
            elif target == "tau":
                expected_tau = value
            else:
                expected_delta = value
    if expected_final is None or expected_tau is None or expected_tau <= 0.0 or expected_delta is None or abs(expected_delta) <= 0.0:
        return {"name": "capacitive_charge_sharing_shape", "ok": False, "reason": "missing final voltage, tau, or initial delta equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "capacitive_charge_sharing_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    vout = np.real(np.asarray(vout_trace)).astype(float)
    vin = np.real(np.asarray(vin_trace)).astype(float)
    n = min(time.size, vout.size, vin.size)
    if n < 40:
        return {"name": "capacitive_charge_sharing_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    vout = vout[:n]
    vin = vin[:n]
    finite = np.isfinite(time) & np.isfinite(vout) & np.isfinite(vin)
    time = time[finite]
    vout = vout[finite]
    vin = vin[finite]
    if time.size < 40:
        return {"name": "capacitive_charge_sharing_shape", "ok": False, "reason": "too few finite points"}
    diff = vout - vin
    abs_diff = np.abs(diff)
    initial_abs_delta = max(abs(float(diff[0])), abs(expected_delta), 1e-15)
    if expected_tau > float(time[-1] - time[0]):
        return {"name": "capacitive_charge_sharing_shape", "ok": False, "reason": "run is shorter than one expected charge-sharing tau"}
    tail_start = max(0, int(0.85 * time.size))
    tail_vout = float(np.nanmedian(vout[tail_start:]))
    tail_vin = float(np.nanmedian(vin[tail_start:]))
    tail_common = 0.5 * (tail_vout + tail_vin)
    final_error = max(abs(tail_vout - expected_final), abs(tail_vin - expected_final)) / max(initial_abs_delta, 1e-15)
    final_mismatch = abs(tail_vout - tail_vin) / max(initial_abs_delta, 1e-15)
    fit_mask = (
        (abs_diff <= 0.90 * initial_abs_delta)
        & (abs_diff >= 0.08 * initial_abs_delta)
        & np.isfinite(abs_diff)
    )
    fitted_tau = None
    tau_relative_error = None
    if int(np.count_nonzero(fit_mask)) >= 8:
        fit_time = time[fit_mask] - float(time[fit_mask][0])
        fit_y = np.log(np.clip(abs_diff[fit_mask] / initial_abs_delta, 1e-15, None))
        slope, _intercept = np.polyfit(fit_time, fit_y, 1)
        if slope < 0.0:
            fitted_tau = float(-1.0 / slope)
            tau_relative_error = abs(fitted_tau - expected_tau) / max(expected_tau, 1e-15)
    one_tau_diff = float(np.interp(time[0] + expected_tau, time, abs_diff / initial_abs_delta))
    ok = (
        final_error <= 0.03
        and final_mismatch <= 0.03
        and abs(one_tau_diff - math.exp(-1.0)) <= 0.08
        and (tau_relative_error is None or tau_relative_error <= 0.08)
    )
    return {
        "name": "capacitive_charge_sharing_shape",
        "ok": ok,
        "first_trace": f"V({out})",
        "second_trace": f"V({inp})",
        "expected_final_voltage_v": expected_final,
        "tail_first_voltage_v": tail_vout,
        "tail_second_voltage_v": tail_vin,
        "tail_common_voltage_v": tail_common,
        "final_voltage_error_relative_to_initial_delta": final_error,
        "tail_node_mismatch_relative_to_initial_delta": final_mismatch,
        "expected_tau_s": expected_tau,
        "fitted_tau_s": fitted_tau,
        "tau_relative_error": tau_relative_error,
        "normalized_difference_at_one_tau": one_tau_diff,
        "expected_one_tau_difference": math.exp(-1.0),
        "expected": "charge sharing should conserve total capacitor charge while the inter-node voltage difference decays exponentially",
    }


def _parallel_rc_voltage_decay_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    x = waveform.get("x")
    if y is None or x is None:
        return {"name": "parallel_rc_voltage_decay_shape", "ok": False, "reason": f"missing time axis or V({out})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "parallel_rc_voltage_decay_shape", "ok": False, "reason": "transient time-axis waveform required"}
    tau = _expected_rc_tau(explanation)
    initial_voltage = _expected_initial_voltage(explanation)
    if tau is None or tau <= 0.0 or initial_voltage is None or abs(initial_voltage) <= 0.0:
        return {"name": "parallel_rc_voltage_decay_shape", "ok": False, "reason": "missing rc_tau or initial_voltage equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "parallel_rc_voltage_decay_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    voltage = np.real(np.asarray(y)).astype(float)
    n = min(time.size, voltage.size)
    if n < 32:
        return {"name": "parallel_rc_voltage_decay_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    voltage = voltage[:n]
    finite = np.isfinite(time) & np.isfinite(voltage)
    time = time[finite]
    voltage = voltage[finite]
    if time.size < 32:
        return {"name": "parallel_rc_voltage_decay_shape", "ok": False, "reason": "too few finite points"}
    early_n = max(4, int(0.08 * voltage.size))
    start_index = int(np.argmax(np.abs(voltage[:early_n])))
    time_decay = time[start_index:] - float(time[start_index])
    voltage_decay = voltage[start_index:]
    peak_voltage = float(voltage_decay[0])
    if abs(peak_voltage) <= 1e-15:
        return {"name": "parallel_rc_voltage_decay_shape", "ok": False, "reason": "no nonzero initial-voltage peak"}
    if tau > float(time_decay[-1]):
        return {"name": "parallel_rc_voltage_decay_shape", "ok": False, "reason": "run is shorter than one RC time constant"}
    normalized = voltage_decay / peak_voltage
    one_tau_fraction = float(np.interp(tau, time_decay, normalized))
    tail_abs_fraction = float(np.median(np.abs(normalized[max(0, int(0.8 * normalized.size)):])) )
    abs_norm = np.abs(normalized)
    diffs = np.diff(abs_norm)
    active = np.abs(diffs) > 1e-5
    monotonic_decay_fraction = 1.0
    if int(np.count_nonzero(active)):
        monotonic_decay_fraction = float(np.count_nonzero(diffs[active] <= 0.0) / np.count_nonzero(active))
    fit_mask = (abs_norm > 0.05) & (abs_norm < 0.95) & np.isfinite(abs_norm)
    fitted_tau = None
    tau_relative_error = None
    if int(np.count_nonzero(fit_mask)) >= 8:
        fit_time = time_decay[fit_mask]
        fit_y = np.log(np.clip(abs_norm[fit_mask], 1e-12, 1.0))
        coeff = np.polyfit(fit_time, fit_y, 1)
        if coeff[0] < 0:
            fitted_tau = float(-1.0 / coeff[0])
            tau_relative_error = abs(fitted_tau - tau) / tau
    peak_relative_error = abs(abs(peak_voltage) - abs(initial_voltage)) / max(abs(initial_voltage), 1e-15)
    ok = (
        peak_relative_error <= 0.05
        and 0.30 <= abs(one_tau_fraction) <= 0.43
        and tail_abs_fraction <= 0.04
        and monotonic_decay_fraction >= 0.97
        and (tau_relative_error is None or tau_relative_error <= 0.08)
    )
    return {
        "name": "parallel_rc_voltage_decay_shape",
        "ok": ok,
        "trace": f"V({out})",
        "expected_tau_s": tau,
        "fitted_tau_s": fitted_tau,
        "relative_tau_error": tau_relative_error,
        "expected_initial_voltage_v": initial_voltage,
        "peak_voltage_v": peak_voltage,
        "peak_relative_error": peak_relative_error,
        "one_tau_fraction": one_tau_fraction,
        "tail_abs_fraction": tail_abs_fraction,
        "monotonic_decay_fraction": monotonic_decay_fraction,
        "decay_start_s": float(time[start_index]),
        "expected": "parallel R-C natural response should exponentially decay from initial voltage toward zero with tau=R*C",
    }


def _voltage_source_inductor_ramp_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    components = explanation.get("components", [])
    inductor_name = next((item.get("name") for item in components if item.get("kind") == "inductor"), "")
    y = _trace(waveform, f"I({inductor_name})") if inductor_name else None
    x = waveform.get("x")
    if y is None or x is None:
        return {"name": "voltage_source_inductor_ramp_shape", "ok": False, "reason": f"missing time axis or I({inductor_name})"}
    if _looks_like_frequency_axis(waveform):
        return {"name": "voltage_source_inductor_ramp_shape", "ok": False, "reason": "transient time-axis waveform required"}
    expected_slope = _expected_current_ramp_slope(explanation)
    if expected_slope is None:
        return {"name": "voltage_source_inductor_ramp_shape", "ok": False, "reason": "missing current_ramp_slope equation"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "voltage_source_inductor_ramp_shape", "ok": False, "reason": f"numpy unavailable: {exc}"}
    time = np.asarray(x, dtype=float)
    current = np.real(np.asarray(y)).astype(float)
    n = min(time.size, current.size)
    if n < 16:
        return {"name": "voltage_source_inductor_ramp_shape", "ok": False, "reason": "too few transient points"}
    time = time[:n]
    current = current[:n]
    finite = np.isfinite(time) & np.isfinite(current)
    time = time[finite]
    current = current[finite]
    if time.size < 16:
        return {"name": "voltage_source_inductor_ramp_shape", "ok": False, "reason": "too few finite points"}
    lo = int(0.15 * time.size)
    hi = max(lo + 8, int(0.85 * time.size))
    time_fit = time[lo:hi]
    current_fit = current[lo:hi]
    if time_fit.size < 8:
        return {"name": "voltage_source_inductor_ramp_shape", "ok": False, "reason": "too few fit points"}
    coeff = np.polyfit(time_fit, current_fit, 1)
    fitted_slope = float(coeff[0])
    fitted = coeff[0] * time_fit + coeff[1]
    residual = current_fit - fitted
    ss_res = float(np.sum(residual ** 2))
    centered = current_fit - float(np.mean(current_fit))
    ss_tot = float(np.sum(centered ** 2))
    r_squared = 1.0 - ss_res / max(ss_tot, 1e-30)
    slope_error = abs(fitted_slope - expected_slope) / max(abs(expected_slope), 1e-30)
    ok = slope_error <= 0.03 and r_squared >= 0.999
    return {
        "name": "voltage_source_inductor_ramp_shape",
        "ok": ok,
        "trace": f"I({inductor_name})",
        "expected_slope_a_per_s": expected_slope,
        "fitted_slope_a_per_s": fitted_slope,
        "relative_slope_error": slope_error,
        "r_squared": r_squared,
        "fit_start_s": float(time_fit[0]),
        "fit_end_s": float(time_fit[-1]),
        "expected": "constant voltage across an inductor should create a linear current ramp with slope V/L",
    }


def _switching_power_shape_checks(explanation: dict[str, Any], waveform: dict[str, Any]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    components = explanation.get("components", [])
    directives = explanation.get("directives", [])
    topology = str(explanation.get("recognized_topology", ""))
    duty_hint = _expected_pwm_scalar(explanation, "detected_duty_hint")
    expected_switch_high_fraction = None
    if duty_hint is not None:
        expected_switch_high_fraction = 1.0 - duty_hint if topology == "boost_converter" else duty_hint
    sw = _trace(waveform, "V(sw)")
    if sw is None:
        checks.append({"name": "switch_node_timing", "ok": False, "reason": "missing V(sw)"})
    else:
        checks.append(_switch_node_check(
            sw,
            waveform.get("x"),
            expected_high_fraction=expected_switch_high_fraction,
            expected_gate_duty=duty_hint,
            topology=topology,
        ))
    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    switch_nodes = switch.get("nodes", [])
    control_node = ""
    if isinstance(switch_nodes, list) and len(switch_nodes) >= 4:
        control_node = str(switch_nodes[2])
    gate_trace = _trace_for_node(waveform, control_node) if control_node else None
    if sw is not None and gate_trace is not None:
        checks.append(_switch_gate_timing_check(
            gate_trace,
            sw,
            waveform.get("x"),
            expected_gate_duty=duty_hint,
            topology=topology,
            control_node=control_node,
        ))
        checks.append(_switch_node_plateau_level_check(
            components,
            waveform,
            topology,
            control_node,
            str(explanation.get("primary_output_node", "out") or "out"),
        ))
        checks.append(_switching_switch_control_threshold_check(
            components,
            directives,
            waveform,
            topology,
        ))
        checks.append(_switching_switch_control_hysteresis_sequence_check(
            components,
            directives,
            waveform,
            topology,
            expected_gate_duty=duty_hint,
        ))
        checks.append(_switching_switch_control_pulse_edge_timing_check(
            components,
            directives,
            waveform,
            topology,
        ))
        checks.append(_switching_switch_diode_current_steering_timing_check(
            components,
            directives,
            waveform,
            topology,
            str(explanation.get("primary_output_node", "out") or "out"),
        ))
    inductor_name = next((item.get("name") for item in components if item.get("kind") == "inductor"), "")
    il = _trace(waveform, f"I({inductor_name})") if inductor_name else None
    if il is None:
        checks.append({"name": "inductor_triangular_current", "ok": False, "reason": f"missing I({inductor_name})"})
    else:
        checks.append(_triangular_current_check(il, str(inductor_name)))
        checks.append(_switching_inductor_vl_slope_check(
            components,
            waveform,
            str(inductor_name),
            control_node,
        ))
        checks.append(_switching_inductor_edge_to_edge_current_ramp_check(
            components,
            directives,
            waveform,
            topology,
            str(inductor_name),
        ))
        checks.append(_switching_inductor_volt_second_balance_check(
            components,
            waveform,
            str(inductor_name),
            control_node,
        ))
    out = str(explanation.get("primary_output_node", "out") or "out")
    vout = _trace_for_node(waveform, out)
    if vout is not None:
        checks.append(_tail_ripple_check(vout, f"V({out})"))
    if topology == "buck_converter" and inductor_name:
        checks.append(_switching_input_current_path_check(
            components,
            waveform,
            topology,
            str(inductor_name),
            control_node,
        ))
        checks.append(_switching_switch_current_path_check(
            components,
            waveform,
            topology,
            str(inductor_name),
            control_node,
        ))
        checks.append(_switching_switch_ron_drop_check(
            components,
            directives,
            waveform,
            topology,
            control_node,
        ))
        checks.append(_switching_switch_roff_leakage_check(
            components,
            directives,
            waveform,
            topology,
            control_node,
        ))
        checks.append(_switching_storage_aware_power_flow_check(
            components,
            waveform,
            topology,
            out,
            str(inductor_name),
        ))
        checks.append(_switching_output_cap_charge_check(
            components,
            waveform,
            out,
            control_node,
        ))
        checks.append(_switching_output_cap_iv_slope_check(
            components,
            waveform,
            out,
            control_node,
        ))
        checks.append(_buck_output_cap_ripple_extrema_timing_check(
            components,
            waveform,
            out,
        ))
        checks.append(_buck_output_cap_current_share_check(
            components,
            waveform,
            out,
            str(inductor_name),
        ))
        checks.append(_buck_freewheel_diode_current_path_check(
            components,
            waveform,
            str(inductor_name),
            control_node,
        ))
        checks.append(_buck_freewheel_diode_offtime_decay_pulse_shape_check(
            components,
            waveform,
            str(inductor_name),
            control_node,
        ))
        checks.append(_switching_diode_iv_conduction_check(
            components,
            waveform,
            topology,
            out,
            control_node,
        ))
    if topology == "boost_converter":
        checks.append(_switching_input_current_path_check(
            components,
            waveform,
            topology,
            str(inductor_name),
            control_node,
        ))
        checks.append(_switching_switch_current_path_check(
            components,
            waveform,
            topology,
            str(inductor_name),
            control_node,
        ))
        checks.append(_switching_switch_ron_drop_check(
            components,
            directives,
            waveform,
            topology,
            control_node,
        ))
        checks.append(_switching_switch_roff_leakage_check(
            components,
            directives,
            waveform,
            topology,
            control_node,
        ))
        checks.append(_switching_storage_aware_power_flow_check(
            components,
            waveform,
            topology,
            out,
            str(inductor_name),
        ))
        checks.append(_boost_output_diode_cap_current_path_check(
            components,
            waveform,
            out,
            control_node,
        ))
        checks.append(_boost_output_cap_transient_discharge_state_check(
            components,
            waveform,
            out,
            control_node,
        ))
        checks.append(_boost_diode_offtime_decay_pulse_shape_check(
            components,
            waveform,
            out,
            control_node,
            str(inductor_name),
        ))
        checks.append(_boost_discontinuous_idle_interval_check(
            components,
            waveform,
            out,
            control_node,
            str(inductor_name),
        ))
        checks.append(_boost_dcm_inductor_reset_sequence_check(
            components,
            waveform,
            out,
            control_node,
            str(inductor_name),
        ))
        checks.append(_switching_diode_iv_conduction_check(
            components,
            waveform,
            topology,
            out,
            control_node,
        ))
        checks.append(_switching_output_cap_charge_check(
            components,
            waveform,
            out,
            control_node,
        ))
        checks.append(_switching_output_cap_iv_slope_check(
            components,
            waveform,
            out,
            control_node,
        ))
    return checks


def _node_voltage_trace_or_dc(
    waveform: dict[str, Any],
    components: list[dict[str, Any]],
    node: str,
    count: int,
    np_module: Any,
) -> Any:
    if _is_ground(str(node)):
        return np_module.zeros(count, dtype=float)
    trace = _trace_for_node(waveform, str(node))
    if trace is not None:
        return np_module.real(np_module.asarray(trace)).astype(float)
    for source in components:
        if source.get("kind") != "voltage_source":
            continue
        source_nodes = source.get("nodes", [])
        if not isinstance(source_nodes, list) or len(source_nodes) < 2:
            continue
        value = source.get("numeric_value")
        if value is None:
            value = _parse_numeric_value(str(source.get("value", "")))
        if value is None:
            continue
        if str(source_nodes[0]) == str(node) and _is_ground(str(source_nodes[1])):
            return np_module.full(count, float(value), dtype=float)
        if str(source_nodes[1]) == str(node) and _is_ground(str(source_nodes[0])):
            return np_module.full(count, -float(value), dtype=float)
    return None


def _switching_inductor_vl_slope_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    inductor_name: str,
    control_node: str,
) -> dict[str, Any]:
    name = "switching_inductor_vl_slope_law"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed time and terminal-voltage samples are required for the inductor slope-law check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    inductor = next(
        (
            item for item in components
            if item.get("kind") == "inductor" and str(item.get("name", "")).lower() == inductor_name.lower()
        ),
        {},
    )
    nodes = inductor.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 2:
        return {"name": name, "ok": False, "reason": f"missing nodes for {inductor_name}"}
    inductance = inductor.get("numeric_value")
    if inductance is None:
        inductance = _parse_numeric_value(str(inductor.get("value", "")))
    if inductance is None or float(inductance) <= 0.0:
        return {"name": name, "ok": False, "reason": f"missing inductance for {inductor_name}"}

    time_raw = waveform.get("x")
    il_raw = _trace(waveform, f"I({inductor_name})")
    if time_raw is None or il_raw is None:
        return {"name": name, "ok": False, "reason": f"missing time axis or I({inductor_name})"}
    time = np.asarray(time_raw, dtype=float)
    current = np.real(np.asarray(il_raw)).astype(float)

    n = min(time.size, current.size)
    if n < 32:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    va = _node_voltage_trace_or_dc(waveform, components, str(nodes[0]), n, np)
    vb = _node_voltage_trace_or_dc(waveform, components, str(nodes[1]), n, np)
    if va is None or vb is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing terminal voltage for {inductor_name}",
            "required": [f"V({nodes[0]})", f"V({nodes[1]})", "or DC source to ground"],
        }
    va = np.asarray(va, dtype=float)
    vb = np.asarray(vb, dtype=float)
    n = min(n, va.size, vb.size)
    time = time[:n]
    current = current[:n]
    expected = (va[:n] - vb[:n]) / float(inductance)

    gate_on = None
    if control_node:
        gate_raw = _trace_for_node(waveform, control_node)
        if gate_raw is not None:
            gate = np.real(np.asarray(gate_raw)).astype(float)[:n]
            n = min(n, gate.size)
            gate_lo = float(np.nanpercentile(gate[:n], 5.0))
            gate_hi = float(np.nanpercentile(gate[:n], 95.0))
            gate_on = gate[:n] > 0.5 * (gate_lo + gate_hi)
            time = time[:n]
            current = current[:n]
            expected = expected[:n]

    finite = np.isfinite(time) & np.isfinite(current) & np.isfinite(expected)
    if gate_on is not None:
        finite &= np.isfinite(gate_on.astype(float))
    time = time[finite]
    current = current[finite]
    expected = expected[finite]
    if gate_on is not None:
        gate_on = gate_on[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    current = current[increasing]
    expected = expected[increasing]
    if gate_on is not None:
        gate_on = gate_on[increasing]
    if time.size < 32:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    measured = np.gradient(current, time)
    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    stable = time >= tail_start
    if gate_on is not None and gate_on.size == time.size:
        gate_stable = np.ones(time.size, dtype=bool)
        transitions = np.flatnonzero(gate_on[1:] != gate_on[:-1]) + 1
        for index in transitions:
            lo = max(0, int(index) - 1)
            hi = min(time.size, int(index) + 2)
            gate_stable[lo:hi] = False
        stable &= gate_stable

    expected_scale = float(np.nanpercentile(np.abs(expected), 95.0))
    active = stable & np.isfinite(measured) & np.isfinite(expected)
    active &= np.abs(expected) > max(1.0, 0.02 * expected_scale)
    if int(np.count_nonzero(active)) < 16:
        return {
            "name": name,
            "ok": False,
            "reason": "too few stable nonzero vL/L samples",
            "tail_start_s": tail_start,
            "sample_count": int(np.count_nonzero(active)),
        }

    measured_active = measured[active]
    expected_active = expected[active]
    relative_error = np.abs(measured_active - expected_active) / np.maximum(np.abs(expected_active), 1.0)
    if np.nanstd(measured_active) > 1e-12 and np.nanstd(expected_active) > 1e-12:
        corr = float(np.corrcoef(measured_active, expected_active)[0, 1])
    else:
        corr = None
    sign_agreement = float(np.nanmean(np.sign(measured_active) == np.sign(expected_active)))
    median_rel = float(np.nanmedian(relative_error))
    p90_rel = float(np.nanpercentile(relative_error, 90.0))
    p95_rel = float(np.nanpercentile(relative_error, 95.0))
    ok = (
        (corr is not None and corr >= 0.95)
        and sign_agreement >= 0.90
        and median_rel <= 0.05
        and p90_rel <= 0.10
        and p95_rel <= 0.20
    )
    result = {
        "name": name,
        "ok": ok,
        "trace": f"I({inductor_name})",
        "inductor_voltage": f"V({nodes[0]})-V({nodes[1]})",
        "inductance_h": float(inductance),
        "sample_count": int(np.count_nonzero(active)),
        "tail_start_s": tail_start,
        "measured_to_expected_slope_correlation": corr,
        "slope_sign_agreement": sign_agreement,
        "relative_error_median": median_rel,
        "relative_error_p90": p90_rel,
        "relative_error_p95": p95_rel,
        "expected": "switching-converter triangular inductor current should have local slope dI/dt = vL/L",
    }
    if gate_on is not None and gate_on.size == time.size:
        for label, state in (("gate_on", True), ("gate_off", False)):
            mask = active & (gate_on == state)
            if int(np.count_nonzero(mask)) >= 4:
                result[f"{label}_sample_count"] = int(np.count_nonzero(mask))
                result[f"{label}_mean_measured_slope_a_per_s"] = float(np.nanmean(measured[mask]))
                result[f"{label}_mean_expected_slope_a_per_s"] = float(np.nanmean(expected[mask]))
    return result


def _switching_inductor_edge_to_edge_current_ramp_check(
    components: list[dict[str, Any]],
    directives: list[str] | tuple[str, ...],
    waveform: dict[str, Any],
    topology: str,
    inductor_name: str,
) -> dict[str, Any]:
    name = "switching_inductor_edge_to_edge_current_ramp"
    if topology not in {"buck_converter", "boost_converter"}:
        return {"name": name, "ok": True, "skipped": True, "reason": f"not a buck/boost converter: {topology}"}
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed control and inductor-current samples are required for edge-to-edge ramp checks",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    switch_nodes = [str(node) for node in switch.get("nodes", [])[:4]]
    if len(switch_nodes) < 4:
        return {"name": name, "ok": False, "reason": "missing voltage-controlled switch control nodes"}
    model_name = str(switch.get("value", "")).split()[0] if str(switch.get("value", "")).split() else ""
    model_params = _switch_model_params(directives, model_name)
    vt = model_params.get("vt")
    if vt is None:
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": f"missing Vt in switch model {model_name or '<unknown>'}",
        }
    vh = abs(float(model_params.get("vh", 0.0)))
    on_threshold = float(vt) + vh
    off_threshold = float(vt) - vh

    time_raw = waveform.get("x")
    il_raw = _trace(waveform, f"I({inductor_name})")
    if time_raw is None or il_raw is None:
        return {"name": name, "ok": False, "reason": f"missing time axis or I({inductor_name})"}
    time = np.asarray(time_raw, dtype=float)
    current = np.real(np.asarray(il_raw)).astype(float)
    n = min(time.size, current.size)
    ctrl_p = _node_voltage_trace_or_dc(waveform, components, switch_nodes[2], n, np)
    ctrl_n = _node_voltage_trace_or_dc(waveform, components, switch_nodes[3], n, np)
    if ctrl_p is None or ctrl_n is None:
        return {
            "name": name,
            "ok": False,
            "reason": "missing switch control terminal voltage",
            "required": [f"V({switch_nodes[2]})", f"V({switch_nodes[3]})", "or DC source to ground"],
        }
    ctrl_p = np.asarray(ctrl_p, dtype=float)
    ctrl_n = np.asarray(ctrl_n, dtype=float)
    n = min(n, ctrl_p.size, ctrl_n.size)
    time = time[:n]
    current = current[:n]
    control_v = ctrl_p[:n] - ctrl_n[:n]
    finite = np.isfinite(time) & np.isfinite(current) & np.isfinite(control_v)
    time = time[finite]
    current = current[finite]
    control_v = control_v[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    current = current[increasing]
    control_v = control_v[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    def control_edges() -> tuple[Any, list[str]]:
        current_on = bool(control_v[0] >= on_threshold)
        if off_threshold < control_v[0] < on_threshold:
            current_on = bool(control_v[0] >= float(vt))
        edges: list[int] = []
        kinds: list[str] = []
        for index in range(1, time.size):
            value = float(control_v[index])
            if current_on:
                if value <= off_threshold:
                    current_on = False
                    edges.append(index)
                    kinds.append("off")
            elif value >= on_threshold:
                current_on = True
                edges.append(index)
                kinds.append("on")
        return np.asarray(edges, dtype=int), kinds

    edges, kinds = control_edges()
    if edges.size < 4:
        return {"name": name, "ok": False, "reason": "too few Vt/Vh control transitions"}
    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    tail_mask = time[edges] >= tail_start
    tail_edges = edges[tail_mask]
    tail_kinds = [kind for kind, keep in zip(kinds, tail_mask.tolist()) if keep]
    if len(tail_edges) < 4:
        return {"name": name, "ok": False, "reason": "too few tail control transitions", "tail_start_s": tail_start}

    dt_values = np.diff(time)
    positive_dt = dt_values[np.isfinite(dt_values) & (dt_values > 0.0)]
    median_dt = float(np.nanmedian(positive_dt)) if positive_dt.size else 0.0

    def collect_metrics(values: Any) -> dict[str, Any]:
        on_slopes: list[float] = []
        off_slopes: list[float] = []
        on_ranges: list[float] = []
        off_ranges: list[float] = []
        on_monotonic: list[float] = []
        off_monotonic: list[float] = []
        sample_counts: list[int] = []
        periods: list[float] = []
        for target_kind in ("on", "off"):
            same = np.asarray([int(edge) for edge, kind in zip(tail_edges.tolist(), tail_kinds) if kind == target_kind], dtype=int)
            if same.size >= 2:
                periods.extend(float(value) for value in np.diff(time[same]) if value > 0.0)
        period = float(np.nanmedian(np.asarray(periods, dtype=float))) if periods else None
        for pos, (edge_index, edge_kind) in enumerate(zip(tail_edges.tolist(), tail_kinds)):
            if pos + 1 >= len(tail_edges):
                continue
            edge_index = int(edge_index)
            next_index = int(tail_edges[pos + 1])
            dwell = float(time[next_index] - time[edge_index])
            if dwell <= 0.0:
                continue
            margin = max(1.0 * median_dt, 0.03 * dwell)
            mask = (time >= float(time[edge_index] + margin)) & (time <= float(time[next_index] - margin))
            if int(np.count_nonzero(mask)) < 3:
                continue
            local_t = time[mask]
            local_i = values[mask]
            centered_t = local_t - float(np.nanmean(local_t))
            centered_i = local_i - float(np.nanmean(local_i))
            denom = float(np.dot(centered_t, centered_t))
            if denom <= 0.0:
                continue
            slope = float(np.dot(centered_t, centered_i) / denom)
            ripple = float(np.nanmax(local_i) - np.nanmin(local_i))
            diffs = np.diff(local_i)
            tol = max(1e-12, 0.02 * abs(ripple))
            if edge_kind == "on":
                on_slopes.append(slope)
                on_ranges.append(ripple)
                on_monotonic.append(float(np.nanmean(diffs >= -tol)) if diffs.size else 1.0)
            else:
                off_slopes.append(slope)
                off_ranges.append(ripple)
                off_monotonic.append(float(np.nanmean(diffs <= tol)) if diffs.size else 1.0)
            sample_counts.append(int(np.count_nonzero(mask)))
        return {
            "period": period,
            "on_slopes": on_slopes,
            "off_slopes": off_slopes,
            "on_ranges": on_ranges,
            "off_ranges": off_ranges,
            "on_monotonic": on_monotonic,
            "off_monotonic": off_monotonic,
            "sample_counts": sample_counts,
        }

    metrics = collect_metrics(current)
    current_trace = f"I({inductor_name})"
    if len(metrics["on_slopes"]) >= 3 and len(metrics["off_slopes"]) >= 3:
        on_med = float(np.nanmedian(np.asarray(metrics["on_slopes"], dtype=float)))
        off_med = float(np.nanmedian(np.asarray(metrics["off_slopes"], dtype=float)))
        if on_med < 0.0 and off_med > 0.0:
            metrics = collect_metrics(-current)
            current_trace = f"-I({inductor_name})"

    if len(metrics["on_slopes"]) < 3 or len(metrics["off_slopes"]) < 3:
        return {
            "name": name,
            "ok": False,
            "reason": "too few valid on/off edge-to-edge inductor-current intervals",
            "tail_start_s": tail_start,
            "on_interval_count": len(metrics["on_slopes"]),
            "off_interval_count": len(metrics["off_slopes"]),
        }

    on_slopes = np.asarray(metrics["on_slopes"], dtype=float)
    off_slopes = np.asarray(metrics["off_slopes"], dtype=float)
    on_ranges = np.asarray(metrics["on_ranges"], dtype=float)
    off_ranges = np.asarray(metrics["off_ranges"], dtype=float)
    on_monotonic = np.asarray(metrics["on_monotonic"], dtype=float)
    off_monotonic = np.asarray(metrics["off_monotonic"], dtype=float)
    on_slope_p05 = float(np.nanpercentile(on_slopes, 5.0))
    off_slope_p95 = float(np.nanpercentile(off_slopes, 95.0))
    on_range_median = float(np.nanmedian(on_ranges))
    off_range_median = float(np.nanmedian(off_ranges))
    on_monotonic_p05 = float(np.nanpercentile(on_monotonic, 5.0))
    off_monotonic_p05 = float(np.nanpercentile(off_monotonic, 5.0))
    ok = (
        on_slope_p05 > 0.0
        and off_slope_p95 < 0.0
        and on_range_median > 1e-5
        and off_range_median > 1e-5
        and on_monotonic_p05 >= 0.80
        and off_monotonic_p05 >= 0.80
    )
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "inductor_current_trace": current_trace,
        "control_voltage": f"V({switch_nodes[2]})-V({switch_nodes[3]})",
        "tail_start_s": tail_start,
        "on_interval_count": len(metrics["on_slopes"]),
        "off_interval_count": len(metrics["off_slopes"]),
        "median_period_s": metrics["period"],
        "median_timestep_s": median_dt,
        "median_window_sample_count": float(np.nanmedian(np.asarray(metrics["sample_counts"], dtype=float))) if metrics["sample_counts"] else None,
        "on_interval_slope_p05_a_per_s": on_slope_p05,
        "on_interval_slope_median_a_per_s": float(np.nanmedian(on_slopes)),
        "off_interval_slope_p95_a_per_s": off_slope_p95,
        "off_interval_slope_median_a_per_s": float(np.nanmedian(off_slopes)),
        "on_interval_current_range_median_a": on_range_median,
        "off_interval_current_range_median_a": off_range_median,
        "on_interval_monotonic_fraction_p05": on_monotonic_p05,
        "off_interval_monotonic_fraction_p05": off_monotonic_p05,
        "expected": "edge-to-edge inductor current should ramp up during SW-on intervals and ramp down during SW-off/freewheel intervals",
    }


def _switching_inductor_volt_second_balance_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    inductor_name: str,
    control_node: str,
) -> dict[str, Any]:
    name = "switching_inductor_volt_second_balance"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed complete switching cycles are required for the volt-second balance check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    inductor = next(
        (
            item for item in components
            if item.get("kind") == "inductor" and str(item.get("name", "")).lower() == inductor_name.lower()
        ),
        {},
    )
    nodes = inductor.get("nodes", [])
    if not isinstance(nodes, list) or len(nodes) < 2:
        return {"name": name, "ok": False, "reason": f"missing nodes for {inductor_name}"}
    time_raw = waveform.get("x")
    il_raw = _trace(waveform, f"I({inductor_name})")
    if time_raw is None or il_raw is None:
        return {"name": name, "ok": False, "reason": f"missing time axis or I({inductor_name})"}
    gate_raw = _trace_for_node(waveform, control_node) if control_node else None
    if gate_raw is None:
        return {"name": name, "ok": False, "reason": "missing gate/control trace for cycle segmentation"}

    time = np.asarray(time_raw, dtype=float)
    current = np.real(np.asarray(il_raw)).astype(float)
    gate = np.real(np.asarray(gate_raw)).astype(float)
    n = min(time.size, current.size, gate.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    va = _node_voltage_trace_or_dc(waveform, components, str(nodes[0]), n, np)
    vb = _node_voltage_trace_or_dc(waveform, components, str(nodes[1]), n, np)
    if va is None or vb is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing terminal voltage for {inductor_name}",
            "required": [f"V({nodes[0]})", f"V({nodes[1]})", "or DC source to ground"],
        }
    va = np.asarray(va, dtype=float)
    vb = np.asarray(vb, dtype=float)
    n = min(n, va.size, vb.size)
    time = time[:n]
    current = current[:n]
    gate = gate[:n]
    v_l = va[:n] - vb[:n]
    finite = np.isfinite(time) & np.isfinite(current) & np.isfinite(gate) & np.isfinite(v_l)
    time = time[finite]
    current = current[finite]
    gate = gate[finite]
    v_l = v_l[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    current = current[increasing]
    gate = gate[increasing]
    v_l = v_l[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    gate_mid = 0.5 * (float(np.nanpercentile(gate, 5.0)) + float(np.nanpercentile(gate, 95.0)))
    gate_on = gate > gate_mid
    rising = np.flatnonzero((~gate_on[:-1]) & gate_on[1:]) + 1
    falling = np.flatnonzero(gate_on[:-1] & (~gate_on[1:])) + 1
    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    rising_tail = rising[time[rising] >= tail_start]
    falling_tail = falling[time[falling] >= tail_start]
    if rising_tail.size >= 3:
        edges = rising_tail
        edge_type = "rising_gate_edges"
    elif falling_tail.size >= 3:
        edges = falling_tail
        edge_type = "falling_gate_edges"
    else:
        return {
            "name": name,
            "ok": False,
            "reason": "too few complete tail switching cycles",
            "tail_start_s": tail_start,
            "rising_edge_count": int(rising_tail.size),
            "falling_edge_count": int(falling_tail.size),
        }

    def integrate(y: Any, x: Any) -> float:
        return float(np.sum(0.5 * (y[1:] + y[:-1]) * np.diff(x)))

    cycle_mean_v: list[float] = []
    cycle_delta_i: list[float] = []
    cycle_duration: list[float] = []
    for start, stop in zip(edges[:-1], edges[1:]):
        if int(stop) - int(start) < 4:
            continue
        dt = float(time[stop] - time[start])
        if dt <= 0.0:
            continue
        cycle_mean_v.append(integrate(v_l[start:stop + 1], time[start:stop + 1]) / dt)
        cycle_delta_i.append(float(current[stop] - current[start]))
        cycle_duration.append(dt)
    if len(cycle_mean_v) < 6:
        return {"name": name, "ok": False, "reason": "too few usable complete switching cycles"}

    tail = time >= tail_start
    v_scale = float(np.nanpercentile(v_l[tail], 95.0) - np.nanpercentile(v_l[tail], 5.0))
    i_ripple = float(np.nanpercentile(current[tail], 95.0) - np.nanpercentile(current[tail], 5.0))
    mean_v_abs = np.abs(np.asarray(cycle_mean_v, dtype=float))
    delta_i_abs = np.abs(np.asarray(cycle_delta_i, dtype=float))
    median_v_rel = float(np.nanmedian(mean_v_abs) / max(v_scale, 1e-30))
    p95_v_rel = float(np.nanpercentile(mean_v_abs, 95.0) / max(v_scale, 1e-30))
    median_delta_i_rel = float(np.nanmedian(delta_i_abs) / max(i_ripple, 1e-30))
    p95_delta_i_rel = float(np.nanpercentile(delta_i_abs, 95.0) / max(i_ripple, 1e-30))
    ok = (
        median_v_rel <= 0.03
        and p95_v_rel <= 0.08
        and median_delta_i_rel <= 0.12
        and p95_delta_i_rel <= 0.18
    )
    return {
        "name": name,
        "ok": ok,
        "trace": f"I({inductor_name})",
        "inductor_voltage": f"V({nodes[0]})-V({nodes[1]})",
        "cycle_edge_type": edge_type,
        "cycle_count": len(cycle_mean_v),
        "median_period_s": float(np.nanmedian(np.asarray(cycle_duration, dtype=float))),
        "tail_start_s": tail_start,
        "v_l_scale_p95_p05_v": v_scale,
        "i_l_ripple_p95_p05_a": i_ripple,
        "median_abs_cycle_mean_v": float(np.nanmedian(mean_v_abs)),
        "p95_abs_cycle_mean_v": float(np.nanpercentile(mean_v_abs, 95.0)),
        "median_cycle_mean_v_to_vscale": median_v_rel,
        "p95_cycle_mean_v_to_vscale": p95_v_rel,
        "median_abs_cycle_delta_i_a": float(np.nanmedian(delta_i_abs)),
        "p95_abs_cycle_delta_i_a": float(np.nanpercentile(delta_i_abs, 95.0)),
        "median_cycle_delta_i_to_ripple": median_delta_i_rel,
        "p95_cycle_delta_i_to_ripple": p95_delta_i_rel,
        "expected": "in steady switching operation, the inductor's complete-cycle volt-seconds and same-phase current drift should be near zero",
    }


def _switching_output_cap_charge_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    out: str,
    control_node: str,
) -> dict[str, Any]:
    name = "switching_output_cap_charge_consistency"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed complete switching cycles are required for the output-capacitor charge check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    cap = next(
        (
            item for item in components
            if item.get("kind") == "capacitor"
            and out in [str(node) for node in item.get("nodes", [])[:2]]
            and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
        ),
        {},
    )
    cap_name = str(cap.get("name", ""))
    nodes = cap.get("nodes", [])
    if not cap_name or not isinstance(nodes, list) or len(nodes) < 2:
        return {"name": name, "ok": False, "reason": "missing grounded output capacitor"}
    capacitance = cap.get("numeric_value")
    if capacitance is None:
        capacitance = _parse_numeric_value(str(cap.get("value", "")))
    if capacitance is None or float(capacitance) <= 0.0:
        return {"name": name, "ok": False, "reason": f"missing capacitance for {cap_name}"}

    time_raw = waveform.get("x")
    cap_current_raw = _trace(waveform, f"I({cap_name})")
    gate_raw = _trace_for_node(waveform, control_node) if control_node else None
    if time_raw is None or cap_current_raw is None or gate_raw is None:
        return {"name": name, "ok": False, "reason": f"missing time, gate, or I({cap_name}) trace"}
    time = np.asarray(time_raw, dtype=float)
    cap_current = np.real(np.asarray(cap_current_raw)).astype(float)
    gate = np.real(np.asarray(gate_raw)).astype(float)
    n = min(time.size, cap_current.size, gate.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    va = _node_voltage_trace_or_dc(waveform, components, str(nodes[0]), n, np)
    vb = _node_voltage_trace_or_dc(waveform, components, str(nodes[1]), n, np)
    vout = _trace_for_node(waveform, out)
    if va is None or vb is None or vout is None:
        return {"name": name, "ok": False, "reason": f"missing V({out}) or capacitor terminal voltage"}
    va = np.asarray(va, dtype=float)
    vb = np.asarray(vb, dtype=float)
    vout_arr = np.real(np.asarray(vout)).astype(float)
    n = min(n, va.size, vb.size, vout_arr.size)
    time = time[:n]
    gate = gate[:n]
    cap_current = cap_current[:n]
    cap_voltage = va[:n] - vb[:n]
    vout_arr = vout_arr[:n]
    finite = (
        np.isfinite(time)
        & np.isfinite(gate)
        & np.isfinite(cap_current)
        & np.isfinite(cap_voltage)
        & np.isfinite(vout_arr)
    )
    time = time[finite]
    gate = gate[finite]
    cap_current = cap_current[finite]
    cap_voltage = cap_voltage[finite]
    vout_arr = vout_arr[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    gate = gate[increasing]
    cap_current = cap_current[increasing]
    cap_voltage = cap_voltage[increasing]
    vout_arr = vout_arr[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    gate_mid = 0.5 * (float(np.nanpercentile(gate, 5.0)) + float(np.nanpercentile(gate, 95.0)))
    gate_on = gate > gate_mid
    rising = np.flatnonzero((~gate_on[:-1]) & gate_on[1:]) + 1
    falling = np.flatnonzero(gate_on[:-1] & (~gate_on[1:])) + 1
    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    rising_tail = rising[time[rising] >= tail_start]
    falling_tail = falling[time[falling] >= tail_start]
    if rising_tail.size >= 3:
        edges = rising_tail
        edge_type = "rising_gate_edges"
    elif falling_tail.size >= 3:
        edges = falling_tail
        edge_type = "falling_gate_edges"
    else:
        return {
            "name": name,
            "ok": False,
            "reason": "too few complete tail switching cycles",
            "tail_start_s": tail_start,
            "rising_edge_count": int(rising_tail.size),
            "falling_edge_count": int(falling_tail.size),
        }

    def integrate(y: Any, x: Any) -> float:
        return float(np.sum(0.5 * (y[1:] + y[:-1]) * np.diff(x)))

    charge_errors: list[float] = []
    same_sign_votes: list[bool] = []
    cycle_mean_current: list[float] = []
    cycle_delta_vout: list[float] = []
    cycle_duration: list[float] = []
    for start, stop in zip(edges[:-1], edges[1:]):
        if int(stop) - int(start) < 4:
            continue
        dt = float(time[stop] - time[start])
        if dt <= 0.0:
            continue
        q_current = integrate(cap_current[start:stop + 1], time[start:stop + 1])
        q_voltage = float(capacitance) * float(cap_voltage[stop] - cap_voltage[start])
        denom = max(abs(q_current), abs(q_voltage), 1e-12)
        same_error = abs(q_current - q_voltage)
        opposite_error = abs(q_current + q_voltage)
        charge_errors.append(min(same_error, opposite_error) / denom)
        same_sign_votes.append(same_error <= opposite_error)
        cycle_mean_current.append(q_current / dt)
        cycle_delta_vout.append(float(vout_arr[stop] - vout_arr[start]))
        cycle_duration.append(dt)
    if len(charge_errors) < 6:
        return {"name": name, "ok": False, "reason": "too few usable complete switching cycles"}

    tail = time >= tail_start
    output_scale = max(abs(float(np.nanmean(vout_arr[tail]))), 1e-12)
    delta_vout_abs = np.abs(np.asarray(cycle_delta_vout, dtype=float))
    mean_current_abs = np.abs(np.asarray(cycle_mean_current, dtype=float))
    charge_error_arr = np.asarray(charge_errors, dtype=float)
    median_charge_error = float(np.nanmedian(charge_error_arr))
    p95_charge_error = float(np.nanpercentile(charge_error_arr, 95.0))
    median_vout_drift = float(np.nanmedian(delta_vout_abs) / output_scale)
    p95_vout_drift = float(np.nanpercentile(delta_vout_abs, 95.0) / output_scale)
    same_sign_fraction = float(np.nanmean(np.asarray(same_sign_votes, dtype=float)))
    relative_charge_ok = (
        median_charge_error <= 0.05
        and p95_charge_error <= 0.10
        and median_vout_drift <= 0.01
        and p95_vout_drift <= 0.02
    )
    tiny_drift_ok = (
        median_vout_drift <= 5.0e-4
        and p95_vout_drift <= 1.0e-3
        and same_sign_fraction >= 0.80
    )
    ok = relative_charge_ok or tiny_drift_ok
    return {
        "name": name,
        "ok": ok,
        "trace": f"I({cap_name})",
        "capacitor_voltage": f"V({nodes[0]})-V({nodes[1]})",
        "cycle_edge_type": edge_type,
        "cycle_count": len(charge_errors),
        "median_period_s": float(np.nanmedian(np.asarray(cycle_duration, dtype=float))),
        "tail_start_s": tail_start,
        "capacitance_f": float(capacitance),
        "median_charge_integral_relative_error": median_charge_error,
        "p95_charge_integral_relative_error": p95_charge_error,
        "current_sign_matches_cap_voltage_derivative_fraction": same_sign_fraction,
        "median_abs_cycle_mean_current_a": float(np.nanmedian(mean_current_abs)),
        "p95_abs_cycle_mean_current_a": float(np.nanpercentile(mean_current_abs, 95.0)),
        "median_abs_cycle_vout_drift_v": float(np.nanmedian(delta_vout_abs)),
        "p95_abs_cycle_vout_drift_v": float(np.nanpercentile(delta_vout_abs, 95.0)),
        "median_cycle_vout_drift_to_output": median_vout_drift,
        "p95_cycle_vout_drift_to_output": p95_vout_drift,
        "charge_integral_gate_mode": "relative_charge" if relative_charge_ok else "tiny_same_phase_vout_drift",
        "expected": "output capacitor current over a complete switching cycle should account for C*dV; when same-phase output-voltage drift is tiny, avoid over-weighting relative error with a near-zero charge denominator",
    }


def _switching_output_cap_iv_slope_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    out: str,
    control_node: str,
) -> dict[str, Any]:
    name = "switching_output_cap_iv_slope_law"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed time, output voltage, and capacitor current samples are required for the capacitor i=C*dV/dt check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    cap = next(
        (
            item for item in components
            if item.get("kind") == "capacitor"
            and out in [str(node) for node in item.get("nodes", [])[:2]]
            and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
        ),
        {},
    )
    cap_name = str(cap.get("name", ""))
    nodes = cap.get("nodes", [])
    if not cap_name or not isinstance(nodes, list) or len(nodes) < 2:
        return {"name": name, "ok": False, "reason": "missing grounded output capacitor"}
    capacitance = cap.get("numeric_value")
    if capacitance is None:
        capacitance = _parse_numeric_value(str(cap.get("value", "")))
    if capacitance is None or float(capacitance) <= 0.0:
        return {"name": name, "ok": False, "reason": f"missing capacitance for {cap_name}"}

    time_raw = waveform.get("x")
    current_raw = _trace(waveform, f"I({cap_name})")
    if time_raw is None or current_raw is None:
        return {"name": name, "ok": False, "reason": f"missing time axis or I({cap_name})"}

    time = np.asarray(time_raw, dtype=float)
    current = np.real(np.asarray(current_raw)).astype(float)
    n = min(time.size, current.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}

    va = _node_voltage_trace_or_dc(waveform, components, str(nodes[0]), n, np)
    vb = _node_voltage_trace_or_dc(waveform, components, str(nodes[1]), n, np)
    if va is None or vb is None:
        return {"name": name, "ok": False, "reason": f"missing terminal voltage for {cap_name}"}
    va = np.asarray(va, dtype=float)
    vb = np.asarray(vb, dtype=float)
    n = min(n, va.size, vb.size)
    time = time[:n]
    current = current[:n]
    va = va[:n]
    vb = vb[:n]

    nodes_s = [str(node) for node in nodes[:2]]
    if nodes_s[0] == out:
        cap_voltage = va - vb
        cap_current = current
        voltage_trace = f"V({nodes_s[0]})-V({nodes_s[1]})"
    elif nodes_s[1] == out:
        cap_voltage = vb - va
        cap_current = -current
        voltage_trace = f"V({nodes_s[1]})-V({nodes_s[0]})"
    else:
        return {"name": name, "ok": False, "reason": f"{cap_name} is not connected to output node {out}"}

    gate = None
    if control_node:
        gate_raw = _trace_for_node(waveform, control_node)
        if gate_raw is not None:
            gate = np.real(np.asarray(gate_raw)).astype(float)[:n]
            n = min(n, gate.size)
            time = time[:n]
            cap_voltage = cap_voltage[:n]
            cap_current = cap_current[:n]
            gate = gate[:n]

    finite = np.isfinite(time) & np.isfinite(cap_voltage) & np.isfinite(cap_current)
    if gate is not None:
        finite &= np.isfinite(gate)
    time = time[finite]
    cap_voltage = cap_voltage[finite]
    cap_current = cap_current[finite]
    if gate is not None:
        gate = gate[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    cap_voltage = cap_voltage[increasing]
    cap_current = cap_current[increasing]
    if gate is not None:
        gate = gate[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    expected_current = float(capacitance) * np.gradient(cap_voltage, time)
    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    active = time >= tail_start
    if gate is not None and gate.size == time.size:
        gate_lo = float(np.nanpercentile(gate, 5.0))
        gate_hi = float(np.nanpercentile(gate, 95.0))
        gate_on = gate > 0.5 * (gate_lo + gate_hi)
        gate_stable = np.ones(time.size, dtype=bool)
        transitions = np.flatnonzero(gate_on[1:] != gate_on[:-1]) + 1
        for index in transitions:
            lo = max(0, int(index) - 2)
            hi = min(time.size, int(index) + 3)
            gate_stable[lo:hi] = False
        active &= gate_stable
    active &= np.isfinite(expected_current) & np.isfinite(cap_current)

    current_scale = max(
        float(np.nanmean(np.abs(cap_current[active]))) if int(np.count_nonzero(active)) else 0.0,
        float(np.nanmean(np.abs(expected_current[active]))) if int(np.count_nonzero(active)) else 0.0,
        1e-30,
    )
    active &= np.abs(expected_current) > max(1e-6, 0.01 * current_scale)
    if int(np.count_nonzero(active)) < 32:
        return {
            "name": name,
            "ok": False,
            "reason": "too few settled nonzero capacitor-slope samples",
            "tail_start_s": tail_start,
            "sample_count": int(np.count_nonzero(active)),
        }

    measured = cap_current[active]
    expected = expected_current[active]
    corr = _correlation(measured, expected)
    gain = float(np.dot(expected, measured) / max(np.dot(expected, expected), 1e-30))
    abs_error = np.abs(measured - expected)
    scale = max(float(np.nanmean(np.abs(measured))), float(np.nanmean(np.abs(expected))), 1e-30)
    mean_relative_error = float(np.nanmean(abs_error) / scale)
    p95_relative_error = float(np.nanpercentile(abs_error, 95.0) / scale)
    sign_agreement = float(np.nanmean(np.sign(measured) == np.sign(expected)))
    ok = (
        corr is not None
        and corr >= 0.98
        and 0.95 <= gain <= 1.05
        and sign_agreement >= 0.95
        and mean_relative_error <= 0.05
        and p95_relative_error <= 0.12
    )
    return {
        "name": name,
        "ok": ok,
        "trace": f"I({cap_name})",
        "capacitor_voltage": voltage_trace,
        "capacitance_f": float(capacitance),
        "sample_count": int(np.count_nonzero(active)),
        "tail_start_s": tail_start,
        "current_to_cdvdt_correlation": corr,
        "current_to_cdvdt_gain": gain,
        "current_sign_matches_cdvdt_fraction": sign_agreement,
        "mean_current_relative_error": mean_relative_error,
        "p95_current_relative_error": p95_relative_error,
        "measured_current_abs_mean_a": float(np.nanmean(np.abs(measured))),
        "expected_cdvdt_current_abs_mean_a": float(np.nanmean(np.abs(expected))),
        "measured_current_mean_a": float(np.nanmean(measured)),
        "expected_cdvdt_current_mean_a": float(np.nanmean(expected)),
        "expected": "output capacitor ripple current should locally match C*dV(out)/dt, including the sign of charge and discharge intervals",
    }


def _buck_output_cap_ripple_extrema_timing_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    out: str,
) -> dict[str, Any]:
    name = "buck_output_cap_ripple_extrema_timing"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed output voltage and capacitor-current samples are required for ripple-extrema timing",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    cap = next(
        (
            item for item in components
            if item.get("kind") == "capacitor"
            and out in [str(node) for node in item.get("nodes", [])[:2]]
            and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
        ),
        {},
    )
    cap_name = str(cap.get("name", ""))
    nodes = [str(node) for node in cap.get("nodes", [])[:2]]
    if not cap_name or len(nodes) < 2:
        return {"name": name, "ok": False, "reason": "missing grounded output capacitor"}

    time_raw = waveform.get("x")
    vout_raw = _trace_for_node(waveform, out)
    current_raw = _trace(waveform, f"I({cap_name})")
    if time_raw is None or vout_raw is None or current_raw is None:
        return {"name": name, "ok": False, "reason": f"missing time, V({out}), or I({cap_name}) trace"}

    time = np.asarray(time_raw, dtype=float)
    vout = np.real(np.asarray(vout_raw)).astype(float)
    current = np.real(np.asarray(current_raw)).astype(float)
    n = min(time.size, vout.size, current.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    time = time[:n]
    vout = vout[:n]
    current = current[:n]
    if nodes[1] == out:
        current = -current
    finite = np.isfinite(time) & np.isfinite(vout) & np.isfinite(current)
    time = time[finite]
    vout = vout[finite]
    current = current[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    vout = vout[increasing]
    current = current[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    tail = time >= tail_start
    if int(np.count_nonzero(tail)) < 32:
        return {"name": name, "ok": False, "reason": "too few tail samples", "tail_start_s": tail_start}
    time_tail = time[tail]
    vout_tail = vout[tail]
    current_tail = current[tail]
    dt = np.diff(time_tail)
    positive_dt = dt[np.isfinite(dt) & (dt > 0.0)]
    median_dt = float(np.nanmedian(positive_dt)) if positive_dt.size else 0.0
    if median_dt <= 0.0:
        return {"name": name, "ok": False, "reason": "tail time axis is not increasing"}

    dvdt = np.gradient(vout_tail, time_tail)
    current_scale = float(np.nanpercentile(np.abs(current_tail), 95.0))
    if current_scale <= 1e-9:
        return {"name": name, "ok": False, "reason": "output capacitor current is too small for zero-crossing timing"}

    zero_indices: list[int] = []
    transition_kinds: list[str] = []
    for index in range(1, current_tail.size):
        prev = float(current_tail[index - 1])
        now = float(current_tail[index])
        if prev > 0.0 and now <= 0.0:
            zero_indices.append(index)
            transition_kinds.append("max")
        elif prev < 0.0 and now >= 0.0:
            zero_indices.append(index)
            transition_kinds.append("min")
    if len(zero_indices) < 6:
        return {
            "name": name,
            "ok": False,
            "reason": "too few output-capacitor current zero crossings",
            "tail_start_s": tail_start,
            "zero_crossing_count": len(zero_indices),
        }

    slope_sign_ok: list[bool] = []
    current_sign_ok: list[bool] = []
    extremum_kind_ok: list[bool] = []
    slope_flip_ok: list[bool] = []
    before_slope_abs: list[float] = []
    after_slope_abs: list[float] = []
    zero_times: list[float] = []
    for index, kind in zip(zero_indices, transition_kinds):
        before = (
            (time_tail >= float(time_tail[index] - 2.0 * median_dt))
            & (time_tail < float(time_tail[index] - 0.5 * median_dt))
        )
        after = (
            (time_tail > float(time_tail[index] + 0.5 * median_dt))
            & (time_tail <= float(time_tail[index] + 2.0 * median_dt))
        )
        if int(np.count_nonzero(before)) < 1 or int(np.count_nonzero(after)) < 1:
            continue
        before_current = float(np.nanmedian(current_tail[before]))
        after_current = float(np.nanmedian(current_tail[after]))
        before_slope = float(np.nanmedian(dvdt[before]))
        after_slope = float(np.nanmedian(dvdt[after]))
        before_slope_abs.append(abs(before_slope))
        after_slope_abs.append(abs(after_slope))
        zero_times.append(float(time_tail[index]))
        current_sign_ok.append(before_current * after_current < 0.0)
        slope_sign_ok.append(before_slope * before_current > 0.0 and after_slope * after_current > 0.0)
        slope_flip_ok.append(before_slope * after_slope < 0.0)
        extremum_kind_ok.append(
            (kind == "max" and before_slope > 0.0 and after_slope < 0.0)
            or (kind == "min" and before_slope < 0.0 and after_slope > 0.0)
        )

    if len(slope_sign_ok) < 6:
        return {
            "name": name,
            "ok": False,
            "reason": "too few usable capacitor-current zero-crossing windows",
            "tail_start_s": tail_start,
            "usable_zero_crossing_count": len(slope_sign_ok),
        }
    slope_sign_fraction = float(np.nanmean(np.asarray(slope_sign_ok, dtype=float)))
    current_sign_fraction = float(np.nanmean(np.asarray(current_sign_ok, dtype=float)))
    extremum_kind_fraction = float(np.nanmean(np.asarray(extremum_kind_ok, dtype=float)))
    slope_flip_fraction = float(np.nanmean(np.asarray(slope_flip_ok, dtype=float)))
    max_count = sum(1 for kind in transition_kinds if kind == "max")
    min_count = sum(1 for kind in transition_kinds if kind == "min")
    ok = (
        current_sign_fraction >= 0.95
        and slope_sign_fraction >= 0.95
        and slope_flip_fraction >= 0.95
        and extremum_kind_fraction >= 0.95
        and max_count >= 3
        and min_count >= 3
    )
    return {
        "name": name,
        "ok": ok,
        "output_voltage_trace": f"V({out})",
        "output_capacitor_current_trace": f"I({cap_name})",
        "tail_start_s": tail_start,
        "zero_crossing_count": len(zero_indices),
        "usable_zero_crossing_count": len(slope_sign_ok),
        "current_positive_to_negative_count": max_count,
        "current_negative_to_positive_count": min_count,
        "current_sign_flip_fraction": current_sign_fraction,
        "dvdt_matches_cap_current_sign_fraction": slope_sign_fraction,
        "dvdt_sign_flip_fraction": slope_flip_fraction,
        "extremum_kind_matches_current_crossing_fraction": extremum_kind_fraction,
        "median_abs_before_extremum_slope_v_per_s": float(np.nanmedian(np.asarray(before_slope_abs, dtype=float))),
        "median_abs_after_extremum_slope_v_per_s": float(np.nanmedian(np.asarray(after_slope_abs, dtype=float))),
        "first_zero_crossing_time_s": zero_times[0] if zero_times else None,
        "last_zero_crossing_time_s": zero_times[-1] if zero_times else None,
        "expected": "buck output-voltage ripple extrema should occur where output-capacitor current changes sign: positive-to-negative current at maxima and negative-to-positive current at minima",
    }


def _switching_input_current_path_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    topology: str,
    inductor_name: str,
    control_node: str,
) -> dict[str, Any]:
    name = "switching_input_current_path"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed input source current is required for the input-current path check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    switch_nodes = switch.get("nodes", [])
    inductor = next(
        (
            item for item in components
            if item.get("kind") == "inductor" and str(item.get("name", "")).lower() == inductor_name.lower()
        ),
        {},
    )
    inductor_nodes = [str(node) for node in inductor.get("nodes", [])[:2]]
    power_nodes = set(inductor_nodes)
    if isinstance(switch_nodes, list):
        power_nodes.update(str(node) for node in switch_nodes[:2])
    source = {}
    source_supply_node = ""
    for item in components:
        if item.get("kind") != "voltage_source":
            continue
        nodes = item.get("nodes", [])
        if not isinstance(nodes, list) or len(nodes) < 2:
            continue
        n0 = str(nodes[0])
        n1 = str(nodes[1])
        if _is_ground(n0) == _is_ground(n1):
            continue
        supply_node = n1 if _is_ground(n0) else n0
        if supply_node == control_node:
            continue
        if supply_node in power_nodes:
            source = item
            source_supply_node = supply_node
            break
    source_name = str(source.get("name", ""))
    if not source_name:
        return {"name": name, "ok": False, "reason": "missing input voltage source feeding the power path"}

    time_raw = waveform.get("x")
    gate_raw = _trace_for_node(waveform, control_node) if control_node else None
    source_raw = _trace(waveform, f"I({source_name})")
    inductor_raw = _trace(waveform, f"I({inductor_name})")
    if time_raw is None or gate_raw is None or source_raw is None or inductor_raw is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing time, gate, I({source_name}), or I({inductor_name}) trace",
        }
    time = np.asarray(time_raw, dtype=float)
    gate = np.real(np.asarray(gate_raw)).astype(float)
    source_current_raw = np.real(np.asarray(source_raw)).astype(float)
    inductor_current = np.real(np.asarray(inductor_raw)).astype(float)
    n = min(time.size, gate.size, source_current_raw.size, inductor_current.size)
    if n < 32:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    time = time[:n]
    gate = gate[:n]
    source_current_raw = source_current_raw[:n]
    inductor_current = inductor_current[:n]
    finite = (
        np.isfinite(time)
        & np.isfinite(gate)
        & np.isfinite(source_current_raw)
        & np.isfinite(inductor_current)
    )
    time = time[finite]
    gate = gate[finite]
    source_current_raw = source_current_raw[finite]
    inductor_current = inductor_current[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    gate = gate[increasing]
    source_current_raw = source_current_raw[increasing]
    inductor_current = inductor_current[increasing]
    if time.size < 32:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    tail = time >= tail_start
    gate_mid = 0.5 * (float(np.nanpercentile(gate, 5.0)) + float(np.nanpercentile(gate, 95.0)))
    gate_on = gate > gate_mid
    if int(np.count_nonzero(tail & gate_on)) < 4 or int(np.count_nonzero(tail & ~gate_on)) < 4:
        return {"name": name, "ok": False, "reason": "too few gate on/off tail samples"}

    def corr(a: Any, b: Any) -> float:
        aa = np.asarray(a, dtype=float)
        bb = np.asarray(b, dtype=float)
        if aa.size < 4 or bb.size < 4 or np.nanstd(aa) <= 1e-15 or np.nanstd(bb) <= 1e-15:
            return 0.0
        return float(np.corrcoef(aa, bb)[0, 1])

    score_mask = tail & gate_on if topology == "buck_converter" else tail
    raw_corr = corr(source_current_raw[score_mask], inductor_current[score_mask])
    neg_corr = corr((-source_current_raw)[score_mask], inductor_current[score_mask])
    source_delivery_current = source_current_raw if abs(raw_corr) > abs(neg_corr) else -source_current_raw
    source_trace = f"I({source_name})" if abs(raw_corr) > abs(neg_corr) else f"-I({source_name})"
    if float(np.nanmean(source_delivery_current[score_mask])) < 0.0:
        source_delivery_current = -source_delivery_current
        source_trace = f"-{source_trace}" if not source_trace.startswith("-") else source_trace[1:]

    on = tail & gate_on
    off = tail & ~gate_on
    source_on_abs_mean = float(np.nanmean(np.abs(source_delivery_current[on])))
    source_off_abs_mean = float(np.nanmean(np.abs(source_delivery_current[off])))
    inductor_on_abs_mean = float(np.nanmean(np.abs(inductor_current[on])))
    inductor_off_abs_mean = float(np.nanmean(np.abs(inductor_current[off])))
    if topology == "boost_converter":
        match_error = float(
            np.nanmean(np.abs(source_delivery_current[tail] - inductor_current[tail]))
            / max(float(np.nanmean(np.abs(inductor_current[tail]))), 1e-30)
        )
        source_to_inductor_corr = corr(source_delivery_current[tail], inductor_current[tail])
        source_to_inductor_mean_ratio = float(
            np.nanmean(np.abs(source_delivery_current[tail]))
            / max(float(np.nanmean(np.abs(inductor_current[tail]))), 1e-30)
        )
        off_to_on_source_ratio = source_off_abs_mean / max(source_on_abs_mean, 1e-30)
        ok = (
            source_to_inductor_corr >= 0.98
            and match_error <= 0.03
            and 0.95 <= source_to_inductor_mean_ratio <= 1.05
            and off_to_on_source_ratio >= 0.50
        )
        return {
            "name": name,
            "ok": ok,
            "topology": topology,
            "input_source": source_name,
            "input_supply_node": source_supply_node,
            "source_delivery_current_trace": source_trace,
            "inductor_current_trace": f"I({inductor_name})",
            "tail_start_s": tail_start,
            "source_to_inductor_correlation": source_to_inductor_corr,
            "source_to_inductor_relative_error": match_error,
            "source_to_inductor_abs_mean_ratio": source_to_inductor_mean_ratio,
            "source_abs_gate_on_mean_a": source_on_abs_mean,
            "source_abs_gate_off_mean_a": source_off_abs_mean,
            "source_gate_off_to_on_abs_ratio": off_to_on_source_ratio,
            "inductor_abs_gate_on_mean_a": inductor_on_abs_mean,
            "inductor_abs_gate_off_mean_a": inductor_off_abs_mean,
            "expected": "boost input source current should be continuous and should match the series inductor current through both switch states",
        }

    match_error_on = float(
        np.nanmean(np.abs(source_delivery_current[on] - inductor_current[on]))
        / max(inductor_on_abs_mean, 1e-30)
    )
    off_to_on_source_ratio = source_off_abs_mean / max(source_on_abs_mean, 1e-30)
    on_source_to_inductor_ratio = source_on_abs_mean / max(inductor_on_abs_mean, 1e-30)
    ok = (
        match_error_on <= 0.03
        and 0.95 <= on_source_to_inductor_ratio <= 1.05
        and off_to_on_source_ratio <= 0.03
    )
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "input_source": source_name,
        "input_supply_node": source_supply_node,
        "source_delivery_current_trace": source_trace,
        "inductor_current_trace": f"I({inductor_name})",
        "tail_start_s": tail_start,
        "source_abs_gate_on_mean_a": source_on_abs_mean,
        "source_abs_gate_off_mean_a": source_off_abs_mean,
        "source_gate_off_to_on_abs_ratio": off_to_on_source_ratio,
        "inductor_abs_gate_on_mean_a": inductor_on_abs_mean,
        "inductor_abs_gate_off_mean_a": inductor_off_abs_mean,
        "gate_on_source_to_inductor_abs_mean_ratio": on_source_to_inductor_ratio,
        "gate_on_source_to_inductor_relative_error": match_error_on,
        "expected": "buck input source current should be pulsed: it matches inductor current during switch-on and is nearly zero during freewheel off-time",
    }


def _switching_switch_current_path_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    topology: str,
    inductor_name: str,
    control_node: str,
) -> dict[str, Any]:
    name = "switching_switch_current_path"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed switch current is required for the switch-current path check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    switch_name = str(switch.get("name", ""))
    if not switch_name:
        return {"name": name, "ok": False, "reason": "missing voltage-controlled switch"}
    time_raw = waveform.get("x")
    gate_raw = _trace_for_node(waveform, control_node) if control_node else None
    switch_raw = _trace(waveform, f"I({switch_name})")
    inductor_raw = _trace(waveform, f"I({inductor_name})")
    if time_raw is None or gate_raw is None or switch_raw is None or inductor_raw is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing time, gate, I({switch_name}), or I({inductor_name}) trace",
            "required": [f"V({control_node})", f"I({switch_name})", f"I({inductor_name})"],
        }
    time = np.asarray(time_raw, dtype=float)
    gate = np.real(np.asarray(gate_raw)).astype(float)
    switch_current_raw = np.real(np.asarray(switch_raw)).astype(float)
    inductor_current = np.real(np.asarray(inductor_raw)).astype(float)
    n = min(time.size, gate.size, switch_current_raw.size, inductor_current.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    time = time[:n]
    gate = gate[:n]
    switch_current_raw = switch_current_raw[:n]
    inductor_current = inductor_current[:n]
    finite = (
        np.isfinite(time)
        & np.isfinite(gate)
        & np.isfinite(switch_current_raw)
        & np.isfinite(inductor_current)
    )
    time = time[finite]
    gate = gate[finite]
    switch_current_raw = switch_current_raw[finite]
    inductor_current = inductor_current[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    gate = gate[increasing]
    switch_current_raw = switch_current_raw[increasing]
    inductor_current = inductor_current[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    tail = time >= tail_start
    gate_mid = 0.5 * (float(np.nanpercentile(gate, 5.0)) + float(np.nanpercentile(gate, 95.0)))
    gate_on = gate > gate_mid
    on = tail & gate_on
    off = tail & ~gate_on
    if int(np.count_nonzero(on)) < 4 or int(np.count_nonzero(off)) < 4:
        return {"name": name, "ok": False, "reason": "too few gate on/off tail samples"}

    candidates = [
        (f"I({switch_name})", switch_current_raw),
        (f"-I({switch_name})", -switch_current_raw),
    ]
    best_trace = candidates[0][0]
    best_current = candidates[0][1]
    best_error = float("inf")
    best_corr: float | None = None
    for trace_name, candidate in candidates:
        error = float(
            np.nanmean(np.abs(candidate[on] - inductor_current[on]))
            / max(float(np.nanmean(np.abs(inductor_current[on]))), 1e-30)
        )
        corr = _correlation(candidate[on], inductor_current[on])
        score = error - (corr if corr is not None else 0.0) * 1e-3
        if score < best_error:
            best_trace = trace_name
            best_current = candidate
            best_error = score
            best_corr = corr

    if float(np.nanmean(best_current[on])) < 0.0:
        best_current = -best_current
        best_trace = f"-{best_trace}" if not best_trace.startswith("-") else best_trace[1:]
    on_error = float(
        np.nanmean(np.abs(best_current[on] - inductor_current[on]))
        / max(float(np.nanmean(np.abs(inductor_current[on]))), 1e-30)
    )
    on_corr = _correlation(best_current[on], inductor_current[on])
    on_switch_abs_mean = float(np.nanmean(np.abs(best_current[on])))
    off_switch_abs_mean = float(np.nanmean(np.abs(best_current[off])))
    on_inductor_abs_mean = float(np.nanmean(np.abs(inductor_current[on])))
    off_inductor_abs_mean = float(np.nanmean(np.abs(inductor_current[off])))
    on_mean_ratio = on_switch_abs_mean / max(on_inductor_abs_mean, 1e-30)
    off_to_on_ratio = off_switch_abs_mean / max(on_switch_abs_mean, 1e-30)
    off_to_inductor_ratio = off_switch_abs_mean / max(off_inductor_abs_mean, 1e-30)
    ok = (
        on_inductor_abs_mean > 1e-5
        and off_inductor_abs_mean > 1e-5
        and on_corr is not None
        and on_corr >= 0.98
        and on_error <= 0.03
        and 0.95 <= on_mean_ratio <= 1.05
        and off_to_on_ratio <= 0.02
        and off_to_inductor_ratio <= 0.02
    )
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "switch_current_trace": best_trace,
        "inductor_current_trace": f"I({inductor_name})",
        "gate_trace": f"V({control_node})",
        "tail_start_s": tail_start,
        "gate_on_sample_count": int(np.count_nonzero(on)),
        "gate_off_sample_count": int(np.count_nonzero(off)),
        "switch_on_to_inductor_correlation": on_corr,
        "switch_on_to_inductor_relative_error": on_error,
        "switch_on_to_inductor_mean_ratio": on_mean_ratio,
        "switch_current_gate_on_abs_mean_a": on_switch_abs_mean,
        "switch_current_gate_off_abs_mean_a": off_switch_abs_mean,
        "inductor_current_gate_on_abs_mean_a": on_inductor_abs_mean,
        "inductor_current_gate_off_abs_mean_a": off_inductor_abs_mean,
        "switch_off_to_on_current_ratio": off_to_on_ratio,
        "switch_off_to_inductor_current_ratio": off_to_inductor_ratio,
        "expected": "the controlled switch should carry the inductor current only during gate-on intervals and nearly no current while off",
    }


def _switching_switch_ron_drop_check(
    components: list[dict[str, Any]],
    directives: list[str] | tuple[str, ...],
    waveform: dict[str, Any],
    topology: str,
    control_node: str,
) -> dict[str, Any]:
    name = "switching_switch_ron_voltage_drop"
    if topology not in {"buck_converter", "boost_converter"}:
        return {"name": name, "ok": True, "skipped": True, "reason": f"not a buck/boost converter: {topology}"}
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed switch voltage/current samples are required for the Ron voltage-drop check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    switch_name = str(switch.get("name", ""))
    switch_nodes = [str(node) for node in switch.get("nodes", [])[:2]]
    if not switch_name or len(switch_nodes) < 2:
        return {"name": name, "ok": False, "reason": "missing voltage-controlled switch path nodes"}
    model_name = str(switch.get("value", "")).split()[0] if str(switch.get("value", "")).split() else ""
    model_params = _switch_model_params(directives, model_name)
    ron = model_params.get("ron")
    if ron is None or float(ron) <= 0.0:
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": f"missing positive Ron in switch model {model_name or '<unknown>'}",
        }

    time_raw = waveform.get("x")
    gate_raw = _trace_for_node(waveform, control_node) if control_node else None
    switch_raw = _trace(waveform, f"I({switch_name})")
    if time_raw is None or gate_raw is None or switch_raw is None:
        return {"name": name, "ok": False, "reason": f"missing time, V({control_node}), or I({switch_name})"}
    time = np.asarray(time_raw, dtype=float)
    gate = np.real(np.asarray(gate_raw)).astype(float)
    switch_current = np.real(np.asarray(switch_raw)).astype(float)
    n = min(time.size, gate.size, switch_current.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    va = _node_voltage_trace_or_dc(waveform, components, switch_nodes[0], n, np)
    vb = _node_voltage_trace_or_dc(waveform, components, switch_nodes[1], n, np)
    if va is None or vb is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing switch terminal voltage for {switch_name}",
            "required": [f"V({switch_nodes[0]})", f"V({switch_nodes[1]})", "or DC source to ground"],
        }
    va = np.asarray(va, dtype=float)
    vb = np.asarray(vb, dtype=float)
    n = min(n, va.size, vb.size)
    time = time[:n]
    gate = gate[:n]
    switch_current = switch_current[:n]
    switch_voltage = va[:n] - vb[:n]
    finite = np.isfinite(time) & np.isfinite(gate) & np.isfinite(switch_current) & np.isfinite(switch_voltage)
    time = time[finite]
    gate = gate[finite]
    switch_current = switch_current[finite]
    switch_voltage = switch_voltage[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    gate = gate[increasing]
    switch_current = switch_current[increasing]
    switch_voltage = switch_voltage[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    gate_mid = 0.5 * (float(np.nanpercentile(gate, 5.0)) + float(np.nanpercentile(gate, 95.0)))
    gate_on = gate > gate_mid
    stable = np.ones(time.size, dtype=bool)
    transitions = np.flatnonzero(gate_on[1:] != gate_on[:-1]) + 1
    for index in transitions:
        lo = max(0, int(index) - 2)
        hi = min(time.size, int(index) + 3)
        stable[lo:hi] = False
    on = (time >= tail_start) & gate_on & stable
    current_scale = float(np.nanpercentile(np.abs(switch_current[on]), 50.0)) if int(np.count_nonzero(on)) else 0.0
    active = on & (np.abs(switch_current) >= max(1e-6, 0.05 * current_scale))
    if int(np.count_nonzero(active)) < 16:
        return {
            "name": name,
            "ok": False,
            "reason": "too few settled gate-on switch-current samples",
            "tail_start_s": tail_start,
            "sample_count": int(np.count_nonzero(active)),
        }

    measured_r = np.abs(switch_voltage[active]) / np.maximum(np.abs(switch_current[active]), 1e-30)
    ratio = measured_r / float(ron)
    median_ratio = float(np.nanmedian(ratio))
    p05_ratio = float(np.nanpercentile(ratio, 5.0))
    p95_ratio = float(np.nanpercentile(ratio, 95.0))
    median_r = float(np.nanmedian(measured_r))
    ok = (
        0.85 <= median_ratio <= 1.15
        and 0.70 <= p05_ratio <= 1.30
        and 0.70 <= p95_ratio <= 1.30
    )
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "switch": switch_name,
        "switch_model": model_name,
        "switch_voltage": f"V({switch_nodes[0]})-V({switch_nodes[1]})",
        "switch_current_trace": f"I({switch_name})",
        "model_ron_ohm": float(ron),
        "sample_count": int(np.count_nonzero(active)),
        "tail_start_s": tail_start,
        "measured_ron_median_ohm": median_r,
        "measured_ron_p05_ohm": float(np.nanpercentile(measured_r, 5.0)),
        "measured_ron_p95_ohm": float(np.nanpercentile(measured_r, 95.0)),
        "measured_ron_to_model_median": median_ratio,
        "measured_ron_to_model_p05": p05_ratio,
        "measured_ron_to_model_p95": p95_ratio,
        "switch_on_voltage_abs_median_v": float(np.nanmedian(np.abs(switch_voltage[active]))),
        "switch_on_current_abs_median_a": float(np.nanmedian(np.abs(switch_current[active]))),
        "expected": "during gate-on intervals, switch voltage drop divided by switch current should match the LTspice SW model Ron",
    }


def _switching_switch_roff_leakage_check(
    components: list[dict[str, Any]],
    directives: list[str] | tuple[str, ...],
    waveform: dict[str, Any],
    topology: str,
    control_node: str,
) -> dict[str, Any]:
    name = "switching_switch_roff_leakage"
    if topology not in {"buck_converter", "boost_converter"}:
        return {"name": name, "ok": True, "skipped": True, "reason": f"not a buck/boost converter: {topology}"}
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed switch voltage/current samples are required for the Roff leakage check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    switch_name = str(switch.get("name", ""))
    switch_nodes = [str(node) for node in switch.get("nodes", [])[:2]]
    if not switch_name or len(switch_nodes) < 2:
        return {"name": name, "ok": False, "reason": "missing voltage-controlled switch path nodes"}
    model_name = str(switch.get("value", "")).split()[0] if str(switch.get("value", "")).split() else ""
    model_params = _switch_model_params(directives, model_name)
    roff = model_params.get("roff")
    if roff is None or float(roff) <= 0.0:
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": f"missing positive Roff in switch model {model_name or '<unknown>'}",
        }

    time_raw = waveform.get("x")
    gate_raw = _trace_for_node(waveform, control_node) if control_node else None
    switch_raw = _trace(waveform, f"I({switch_name})")
    if time_raw is None or gate_raw is None or switch_raw is None:
        return {"name": name, "ok": False, "reason": f"missing time, V({control_node}), or I({switch_name})"}
    time = np.asarray(time_raw, dtype=float)
    gate = np.real(np.asarray(gate_raw)).astype(float)
    switch_current = np.real(np.asarray(switch_raw)).astype(float)
    n = min(time.size, gate.size, switch_current.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    va = _node_voltage_trace_or_dc(waveform, components, switch_nodes[0], n, np)
    vb = _node_voltage_trace_or_dc(waveform, components, switch_nodes[1], n, np)
    if va is None or vb is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing switch terminal voltage for {switch_name}",
            "required": [f"V({switch_nodes[0]})", f"V({switch_nodes[1]})", "or DC source to ground"],
        }
    va = np.asarray(va, dtype=float)
    vb = np.asarray(vb, dtype=float)
    n = min(n, va.size, vb.size)
    time = time[:n]
    gate = gate[:n]
    switch_current = switch_current[:n]
    switch_voltage = va[:n] - vb[:n]
    finite = np.isfinite(time) & np.isfinite(gate) & np.isfinite(switch_current) & np.isfinite(switch_voltage)
    time = time[finite]
    gate = gate[finite]
    switch_current = switch_current[finite]
    switch_voltage = switch_voltage[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    gate = gate[increasing]
    switch_current = switch_current[increasing]
    switch_voltage = switch_voltage[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    gate_mid = 0.5 * (float(np.nanpercentile(gate, 5.0)) + float(np.nanpercentile(gate, 95.0)))
    gate_on = gate > gate_mid
    stable = np.ones(time.size, dtype=bool)
    transitions = np.flatnonzero(gate_on[1:] != gate_on[:-1]) + 1
    for index in transitions:
        lo = max(0, int(index) - 2)
        hi = min(time.size, int(index) + 3)
        stable[lo:hi] = False
    off = (time >= tail_start) & (~gate_on) & stable
    voltage_scale = float(np.nanpercentile(np.abs(switch_voltage[off]), 50.0)) if int(np.count_nonzero(off)) else 0.0
    active = off & (np.abs(switch_voltage) >= max(1e-3, 0.05 * voltage_scale)) & (np.abs(switch_current) >= 1e-12)
    if int(np.count_nonzero(active)) < 16:
        return {
            "name": name,
            "ok": False,
            "reason": "too few settled gate-off switch-leakage samples",
            "tail_start_s": tail_start,
            "sample_count": int(np.count_nonzero(active)),
        }

    measured_r = np.abs(switch_voltage[active]) / np.maximum(np.abs(switch_current[active]), 1e-30)
    ratio = measured_r / float(roff)
    median_ratio = float(np.nanmedian(ratio))
    p05_ratio = float(np.nanpercentile(ratio, 5.0))
    p95_ratio = float(np.nanpercentile(ratio, 95.0))
    median_r = float(np.nanmedian(measured_r))
    ok = (
        0.80 <= median_ratio <= 1.20
        and 0.60 <= p05_ratio <= 1.40
        and 0.60 <= p95_ratio <= 1.40
    )
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "switch": switch_name,
        "switch_model": model_name,
        "switch_voltage": f"V({switch_nodes[0]})-V({switch_nodes[1]})",
        "switch_current_trace": f"I({switch_name})",
        "model_roff_ohm": float(roff),
        "sample_count": int(np.count_nonzero(active)),
        "tail_start_s": tail_start,
        "measured_roff_median_ohm": median_r,
        "measured_roff_p05_ohm": float(np.nanpercentile(measured_r, 5.0)),
        "measured_roff_p95_ohm": float(np.nanpercentile(measured_r, 95.0)),
        "measured_roff_to_model_median": median_ratio,
        "measured_roff_to_model_p05": p05_ratio,
        "measured_roff_to_model_p95": p95_ratio,
        "switch_off_voltage_abs_median_v": float(np.nanmedian(np.abs(switch_voltage[active]))),
        "switch_off_current_abs_median_a": float(np.nanmedian(np.abs(switch_current[active]))),
        "expected": "during gate-off intervals, switch leakage current should be consistent with the LTspice SW model Roff",
    }


def _switching_switch_control_threshold_check(
    components: list[dict[str, Any]],
    directives: list[str] | tuple[str, ...],
    waveform: dict[str, Any],
    topology: str,
) -> dict[str, Any]:
    name = "switching_switch_control_thresholds"
    if topology not in {"buck_converter", "boost_converter"}:
        return {"name": name, "ok": True, "skipped": True, "reason": f"not a buck/boost converter: {topology}"}
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed switch control voltage samples are required for the Vt/Vh threshold check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    switch_name = str(switch.get("name", ""))
    switch_nodes = [str(node) for node in switch.get("nodes", [])[:4]]
    if not switch_name or len(switch_nodes) < 4:
        return {"name": name, "ok": False, "reason": "missing voltage-controlled switch control nodes"}
    model_name = str(switch.get("value", "")).split()[0] if str(switch.get("value", "")).split() else ""
    model_params = _switch_model_params(directives, model_name)
    vt = model_params.get("vt")
    if vt is None:
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": f"missing Vt in switch model {model_name or '<unknown>'}",
        }
    vh = abs(float(model_params.get("vh", 0.0)))
    on_threshold = float(vt) + vh
    off_threshold = float(vt) - vh

    time_raw = waveform.get("x")
    if time_raw is None:
        return {"name": name, "ok": False, "reason": "missing time axis"}
    time = np.asarray(time_raw, dtype=float)
    n = time.size
    ctrl_p = _node_voltage_trace_or_dc(waveform, components, switch_nodes[2], n, np)
    ctrl_n = _node_voltage_trace_or_dc(waveform, components, switch_nodes[3], n, np)
    if ctrl_p is None or ctrl_n is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing control terminal voltage for {switch_name}",
            "required": [f"V({switch_nodes[2]})", f"V({switch_nodes[3]})", "or DC source to ground"],
        }
    ctrl_p = np.asarray(ctrl_p, dtype=float)
    ctrl_n = np.asarray(ctrl_n, dtype=float)
    n = min(n, ctrl_p.size, ctrl_n.size)
    time = time[:n]
    control_v = ctrl_p[:n] - ctrl_n[:n]
    finite = np.isfinite(time) & np.isfinite(control_v)
    time = time[finite]
    control_v = control_v[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    control_v = control_v[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    control_mid = 0.5 * (float(np.nanpercentile(control_v, 5.0)) + float(np.nanpercentile(control_v, 95.0)))
    control_high = control_v > control_mid
    stable = np.ones(time.size, dtype=bool)
    transitions = np.flatnonzero(control_high[1:] != control_high[:-1]) + 1
    for index in transitions:
        lo = max(0, int(index) - 2)
        hi = min(time.size, int(index) + 3)
        stable[lo:hi] = False
    scored = (time >= tail_start) & stable
    on = scored & (control_v >= on_threshold)
    off = scored & (control_v <= off_threshold)
    ambiguous = scored & ~(on | off)
    if int(np.count_nonzero(on)) < 4 or int(np.count_nonzero(off)) < 4:
        return {
            "name": name,
            "ok": False,
            "reason": "too few control samples above on threshold or below off threshold",
            "tail_start_s": tail_start,
            "on_sample_count": int(np.count_nonzero(on)),
            "off_sample_count": int(np.count_nonzero(off)),
        }
    on_margin = control_v[on] - on_threshold
    off_margin = off_threshold - control_v[off]
    ambiguous_fraction = float(np.count_nonzero(ambiguous) / max(int(np.count_nonzero(scored)), 1))
    on_margin_p05 = float(np.nanpercentile(on_margin, 5.0))
    off_margin_p05 = float(np.nanpercentile(off_margin, 5.0))
    ok = on_margin_p05 >= 0.05 and off_margin_p05 >= 0.05 and ambiguous_fraction <= 0.02
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "switch": switch_name,
        "switch_model": model_name,
        "control_voltage": f"V({switch_nodes[2]})-V({switch_nodes[3]})",
        "model_vt_v": float(vt),
        "model_vh_v": float(model_params.get("vh", 0.0)),
        "on_threshold_v": on_threshold,
        "off_threshold_v": off_threshold,
        "tail_start_s": tail_start,
        "on_sample_count": int(np.count_nonzero(on)),
        "off_sample_count": int(np.count_nonzero(off)),
        "ambiguous_sample_count": int(np.count_nonzero(ambiguous)),
        "ambiguous_fraction": ambiguous_fraction,
        "on_control_min_v": float(np.nanmin(control_v[on])),
        "on_control_margin_p05_v": on_margin_p05,
        "off_control_max_v": float(np.nanmax(control_v[off])),
        "off_control_margin_p05_v": off_margin_p05,
        "expected": "the switch control voltage should be above Vt+|Vh| for stable on intervals and below Vt-|Vh| for stable off intervals",
    }


def _switching_switch_control_hysteresis_sequence_check(
    components: list[dict[str, Any]],
    directives: list[str] | tuple[str, ...],
    waveform: dict[str, Any],
    topology: str,
    *,
    expected_gate_duty: float | None = None,
) -> dict[str, Any]:
    name = "switching_switch_control_hysteresis_sequence"
    if topology not in {"buck_converter", "boost_converter"}:
        return {"name": name, "ok": True, "skipped": True, "reason": f"not a buck/boost converter: {topology}"}
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed switch control voltage samples are required for the Vt/Vh hysteresis sequence check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    switch_name = str(switch.get("name", ""))
    switch_nodes = [str(node) for node in switch.get("nodes", [])[:4]]
    if not switch_name or len(switch_nodes) < 4:
        return {"name": name, "ok": False, "reason": "missing voltage-controlled switch control nodes"}
    model_name = str(switch.get("value", "")).split()[0] if str(switch.get("value", "")).split() else ""
    model_params = _switch_model_params(directives, model_name)
    vt = model_params.get("vt")
    vh_raw = model_params.get("vh")
    if vt is None:
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": f"missing Vt in switch model {model_name or '<unknown>'}",
        }
    if vh_raw is None or abs(float(vh_raw)) <= 0.0:
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": f"missing nonzero Vh in switch model {model_name or '<unknown>'}",
        }
    vh = abs(float(vh_raw))
    on_threshold = float(vt) + vh
    off_threshold = float(vt) - vh

    time_raw = waveform.get("x")
    if time_raw is None:
        return {"name": name, "ok": False, "reason": "missing time axis"}
    time = np.asarray(time_raw, dtype=float)
    n = time.size
    ctrl_p = _node_voltage_trace_or_dc(waveform, components, switch_nodes[2], n, np)
    ctrl_n = _node_voltage_trace_or_dc(waveform, components, switch_nodes[3], n, np)
    if ctrl_p is None or ctrl_n is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing control terminal voltage for {switch_name}",
            "required": [f"V({switch_nodes[2]})", f"V({switch_nodes[3]})", "or DC source to ground"],
        }
    ctrl_p = np.asarray(ctrl_p, dtype=float)
    ctrl_n = np.asarray(ctrl_n, dtype=float)
    n = min(n, ctrl_p.size, ctrl_n.size)
    time = time[:n]
    control_v = ctrl_p[:n] - ctrl_n[:n]
    finite = np.isfinite(time) & np.isfinite(control_v)
    time = time[finite]
    control_v = control_v[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    control_v = control_v[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    state = np.empty(time.size, dtype=bool)
    current_on = bool(control_v[0] >= on_threshold)
    if off_threshold < control_v[0] < on_threshold:
        current_on = bool(control_v[0] >= float(vt))
    edge_indices: list[int] = []
    edge_kinds: list[str] = []
    state[0] = current_on
    for index in range(1, time.size):
        value = float(control_v[index])
        if current_on:
            if value <= off_threshold:
                current_on = False
                edge_indices.append(index)
                edge_kinds.append("off")
        elif value >= on_threshold:
            current_on = True
            edge_indices.append(index)
            edge_kinds.append("on")
        state[index] = current_on

    if len(edge_indices) < 4:
        return {"name": name, "ok": False, "reason": "too few Vt/Vh hysteresis state transitions"}
    edge_index_array = np.asarray(edge_indices, dtype=int)
    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    tail_mask = time[edge_index_array] >= tail_start
    tail_edge_indices = edge_index_array[tail_mask]
    tail_edge_kinds = [kind for kind, keep in zip(edge_kinds, tail_mask.tolist()) if keep]
    on_edge_indices = np.asarray(
        [int(index) for index, kind in zip(tail_edge_indices.tolist(), tail_edge_kinds) if kind == "on"],
        dtype=int,
    )
    off_edge_indices = np.asarray(
        [int(index) for index, kind in zip(tail_edge_indices.tolist(), tail_edge_kinds) if kind == "off"],
        dtype=int,
    )
    if on_edge_indices.size < 2 or off_edge_indices.size < 2:
        return {
            "name": name,
            "ok": False,
            "reason": "too few tail on/off threshold transitions",
            "tail_start_s": tail_start,
            "on_edge_count_tail": int(on_edge_indices.size),
            "off_edge_count_tail": int(off_edge_indices.size),
        }

    dt = np.diff(time)
    positive_dt = dt > 0.0
    tail_dt = (time[:-1] >= tail_start) & positive_dt
    tail_duration = float(np.nansum(dt[tail_dt])) if np.any(tail_dt) else 0.0
    if tail_duration <= 0.0:
        return {"name": name, "ok": False, "reason": "tail interval has no positive duration"}
    on_fraction = float(np.nansum(dt[tail_dt] * state[:-1][tail_dt]) / tail_duration)
    duty_error = abs(on_fraction - expected_gate_duty) if expected_gate_duty is not None else None

    def same_kind_period(indices: Any) -> float | None:
        values = np.asarray(indices, dtype=int)
        if values.size < 2:
            return None
        diffs = np.diff(time[values])
        diffs = diffs[np.isfinite(diffs) & (diffs > 0.0)]
        if diffs.size == 0:
            return None
        return float(np.nanmedian(diffs))

    on_period = same_kind_period(on_edge_indices)
    off_period = same_kind_period(off_edge_indices)
    periods = [value for value in (on_period, off_period) if value is not None and value > 0.0]
    period = float(np.nanmedian(np.asarray(periods, dtype=float))) if periods else None

    edge_times = time[tail_edge_indices]
    adjacent_durations = np.diff(edge_times)
    adjacent_durations = adjacent_durations[np.isfinite(adjacent_durations) & (adjacent_durations > 0.0)]
    min_edge_spacing = float(np.nanmin(adjacent_durations)) if adjacent_durations.size else 0.0
    median_dt = float(np.nanmedian(dt[positive_dt])) if np.any(positive_dt) else 0.0
    min_spacing_limit = max(4.0 * median_dt, 0.03 * period) if period else 4.0 * median_dt
    spacing_ok = min_edge_spacing >= min_spacing_limit

    on_durations: list[float] = []
    off_durations: list[float] = []
    for kind, duration in zip(tail_edge_kinds[:-1], np.diff(edge_times).tolist()):
        if not np.isfinite(duration) or duration <= 0.0:
            continue
        if kind == "on":
            on_durations.append(float(duration))
        else:
            off_durations.append(float(duration))
    median_on_duration = float(np.nanmedian(np.asarray(on_durations, dtype=float))) if on_durations else None
    median_off_duration = float(np.nanmedian(np.asarray(off_durations, dtype=float))) if off_durations else None
    median_on_fraction_of_period = (
        median_on_duration / period
        if median_on_duration is not None and period is not None and period > 0.0
        else None
    )
    median_on_fraction_error = (
        abs(median_on_fraction_of_period - expected_gate_duty)
        if median_on_fraction_of_period is not None and expected_gate_duty is not None
        else None
    )

    on_edge_margin_p05 = float(np.nanpercentile(control_v[on_edge_indices] - on_threshold, 5.0))
    off_edge_margin_p05 = float(np.nanpercentile(off_threshold - control_v[off_edge_indices], 5.0))
    duty_ok = duty_error <= 0.04 if duty_error is not None else 0.02 < on_fraction < 0.98
    median_width_ok = median_on_fraction_error <= 0.08 if median_on_fraction_error is not None else True
    threshold_edge_ok = on_edge_margin_p05 >= -0.02 and off_edge_margin_p05 >= -0.02
    ok = duty_ok and median_width_ok and spacing_ok and threshold_edge_ok
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "switch": switch_name,
        "switch_model": model_name,
        "control_voltage": f"V({switch_nodes[2]})-V({switch_nodes[3]})",
        "model_vt_v": float(vt),
        "model_vh_v": float(vh_raw),
        "on_threshold_v": on_threshold,
        "off_threshold_v": off_threshold,
        "tail_start_s": tail_start,
        "on_edge_count_tail": int(on_edge_indices.size),
        "off_edge_count_tail": int(off_edge_indices.size),
        "measured_on_fraction": on_fraction,
        "expected_gate_duty_fraction": expected_gate_duty,
        "on_fraction_abs_error": duty_error,
        "median_period_s": period,
        "median_on_duration_s": median_on_duration,
        "median_off_duration_s": median_off_duration,
        "median_on_fraction_of_period": median_on_fraction_of_period,
        "median_on_fraction_abs_error": median_on_fraction_error,
        "min_adjacent_edge_spacing_s": min_edge_spacing,
        "min_edge_spacing_limit_s": min_spacing_limit,
        "on_edge_margin_p05_v": on_edge_margin_p05,
        "off_edge_margin_p05_v": off_edge_margin_p05,
        "expected": "the switch control state should enter ON at Vt+|Vh|, return OFF at Vt-|Vh|, and form stable alternating on/off windows rather than chatter around a percentile threshold",
    }


def _switching_switch_control_pulse_edge_timing_check(
    components: list[dict[str, Any]],
    directives: list[str] | tuple[str, ...],
    waveform: dict[str, Any],
    topology: str,
) -> dict[str, Any]:
    name = "switching_switch_control_pulse_edge_timing"
    if topology not in {"buck_converter", "boost_converter"}:
        return {"name": name, "ok": True, "skipped": True, "reason": f"not a buck/boost converter: {topology}"}
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed switch control voltage samples are required for PULSE edge timing",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    switch_name = str(switch.get("name", ""))
    switch_nodes = [str(node) for node in switch.get("nodes", [])[:4]]
    if not switch_name or len(switch_nodes) < 4:
        return {"name": name, "ok": False, "reason": "missing voltage-controlled switch control nodes"}
    ctrl_p, ctrl_n = switch_nodes[2], switch_nodes[3]
    model_name = str(switch.get("value", "")).split()[0] if str(switch.get("value", "")).split() else ""
    model_params = _switch_model_params(directives, model_name)
    vt = model_params.get("vt")
    if vt is None:
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": f"missing Vt in switch model {model_name or '<unknown>'}",
        }
    vh = abs(float(model_params.get("vh", 0.0)))
    on_threshold = float(vt) + vh
    off_threshold = float(vt) - vh

    pulse_source: dict[str, Any] = {}
    orientation = 1.0
    for source in components:
        if source.get("kind") != "voltage_source":
            continue
        nodes = source.get("nodes", [])
        if not isinstance(nodes, list) or len(nodes) < 2:
            continue
        n0 = str(nodes[0])
        n1 = str(nodes[1])
        if n0 == ctrl_p and n1 == ctrl_n:
            pulse_source = source
            orientation = 1.0
            break
        if n0 == ctrl_n and n1 == ctrl_p:
            pulse_source = source
            orientation = -1.0
            break
    pulse = _parse_pulse_params(str(pulse_source.get("value", ""))) if pulse_source else {}
    if not pulse:
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": f"control source for {switch_name} is not an explicit LTspice PULSE source",
        }
    low = orientation * float(pulse["low"])
    high = orientation * float(pulse["high"])
    if not (low < off_threshold < on_threshold < high):
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "PULSE control levels do not bracket the SW on/off thresholds in a rising-low-to-high form",
            "pulse_low_v": low,
            "pulse_high_v": high,
            "on_threshold_v": on_threshold,
            "off_threshold_v": off_threshold,
        }

    time_raw = waveform.get("x")
    if time_raw is None:
        return {"name": name, "ok": False, "reason": "missing time axis"}
    time = np.asarray(time_raw, dtype=float)
    n = time.size
    ctrl_p_trace = _node_voltage_trace_or_dc(waveform, components, ctrl_p, n, np)
    ctrl_n_trace = _node_voltage_trace_or_dc(waveform, components, ctrl_n, n, np)
    if ctrl_p_trace is None or ctrl_n_trace is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing control terminal voltage for {switch_name}",
            "required": [f"V({ctrl_p})", f"V({ctrl_n})", "or DC source to ground"],
        }
    ctrl_p_array = np.asarray(ctrl_p_trace, dtype=float)
    ctrl_n_array = np.asarray(ctrl_n_trace, dtype=float)
    n = min(n, ctrl_p_array.size, ctrl_n_array.size)
    time = time[:n]
    control_v = ctrl_p_array[:n] - ctrl_n_array[:n]
    finite = np.isfinite(time) & np.isfinite(control_v)
    time = time[finite]
    control_v = control_v[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    control_v = control_v[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    def threshold_crossings(level: float, rising: bool) -> Any:
        crossings: list[float] = []
        for index in range(1, time.size):
            y0 = float(control_v[index - 1] - level)
            y1 = float(control_v[index] - level)
            crossed = (y0 < 0.0 <= y1) if rising else (y0 > 0.0 >= y1)
            if not crossed:
                continue
            t0 = float(time[index - 1])
            t1 = float(time[index])
            v0 = float(control_v[index - 1])
            v1 = float(control_v[index])
            if v1 == v0:
                crossings.append(t1)
            else:
                crossings.append(t0 + (level - v0) * (t1 - t0) / (v1 - v0))
        return np.asarray(crossings, dtype=float)

    on_edges = threshold_crossings(on_threshold, rising=True)
    off_edges = threshold_crossings(off_threshold, rising=False)
    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    on_edges = on_edges[on_edges >= tail_start]
    off_edges = off_edges[off_edges >= tail_start]
    if on_edges.size < 3 or off_edges.size < 3:
        return {
            "name": name,
            "ok": False,
            "reason": "too few tail PULSE threshold crossings",
            "tail_start_s": tail_start,
            "on_edge_count_tail": int(on_edges.size),
            "off_edge_count_tail": int(off_edges.size),
        }

    period = float(pulse["period"])
    rise = float(pulse["rise"])
    fall = float(pulse["fall"])
    on_time = float(pulse["on_time"])
    delay = float(pulse["delay"])
    if period <= 0.0 or high <= low:
        return {"name": name, "ok": False, "reason": "invalid parsed PULSE timing"}
    expected_on_phase = (delay + rise * (on_threshold - low) / (high - low)) % period
    expected_off_phase = (
        delay
        + rise
        + on_time
        + fall * (high - off_threshold) / (high - low)
    ) % period

    def phase_errors(edges: Any, expected_phase: float) -> Any:
        return np.abs(((edges - expected_phase + 0.5 * period) % period) - 0.5 * period)

    on_errors = phase_errors(on_edges, expected_on_phase)
    off_errors = phase_errors(off_edges, expected_off_phase)
    dt = np.diff(time)
    positive_dt = dt[np.isfinite(dt) & (dt > 0.0)]
    median_dt = float(np.nanmedian(positive_dt)) if positive_dt.size else 0.0
    phase_error_limit = max(1.5 * median_dt, 0.05 * period)
    count_balance_ok = abs(int(on_edges.size) - int(off_edges.size)) <= 1
    on_error_p95 = float(np.nanpercentile(on_errors, 95.0))
    off_error_p95 = float(np.nanpercentile(off_errors, 95.0))
    ok = count_balance_ok and on_error_p95 <= phase_error_limit and off_error_p95 <= phase_error_limit
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "switch": switch_name,
        "switch_model": model_name,
        "control_source": str(pulse_source.get("name", "")),
        "control_voltage": f"V({ctrl_p})-V({ctrl_n})",
        "model_vt_v": float(vt),
        "model_vh_v": float(model_params.get("vh", 0.0)),
        "on_threshold_v": on_threshold,
        "off_threshold_v": off_threshold,
        "pulse_delay_s": delay,
        "pulse_rise_s": rise,
        "pulse_fall_s": fall,
        "pulse_on_time_s": on_time,
        "pulse_period_s": period,
        "expected_on_edge_phase_s": expected_on_phase,
        "expected_off_edge_phase_s": expected_off_phase,
        "on_edge_count_tail": int(on_edges.size),
        "off_edge_count_tail": int(off_edges.size),
        "on_edge_phase_error_p50_s": float(np.nanpercentile(on_errors, 50.0)),
        "on_edge_phase_error_p95_s": on_error_p95,
        "off_edge_phase_error_p50_s": float(np.nanpercentile(off_errors, 50.0)),
        "off_edge_phase_error_p95_s": off_error_p95,
        "phase_error_limit_s": phase_error_limit,
        "median_timestep_s": median_dt,
        "expected": "SW control threshold crossing times should match the parsed LTspice PULSE delay, rise/fall, on-time, and period after accounting for Vt/Vh crossing levels",
    }


def _switching_switch_diode_current_steering_timing_check(
    components: list[dict[str, Any]],
    directives: list[str] | tuple[str, ...],
    waveform: dict[str, Any],
    topology: str,
    out_node: str,
) -> dict[str, Any]:
    name = "switching_switch_diode_current_steering_timing"
    if topology not in {"buck_converter", "boost_converter"}:
        return {"name": name, "ok": True, "skipped": True, "reason": f"not a buck/boost converter: {topology}"}
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed switch/diode currents are required for current-steering timing",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    switch_name = str(switch.get("name", ""))
    switch_nodes = [str(node) for node in switch.get("nodes", [])[:4]]
    if not switch_name or len(switch_nodes) < 4:
        return {"name": name, "ok": False, "reason": "missing voltage-controlled switch"}
    if topology == "boost_converter":
        diode = next((
            item for item in components
            if item.get("kind") == "diode"
            and len(item.get("nodes", [])) >= 2
            and out_node in [str(node) for node in item.get("nodes", [])[:2]]
        ), {})
    else:
        diode = next((
            item for item in components
            if item.get("kind") == "diode"
            and len(item.get("nodes", [])) >= 2
            and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
        ), {})
    diode_name = str(diode.get("name", ""))
    if not diode_name:
        return {"name": name, "ok": False, "reason": "missing switching diode"}

    model_name = str(switch.get("value", "")).split()[0] if str(switch.get("value", "")).split() else ""
    model_params = _switch_model_params(directives, model_name)
    vt = model_params.get("vt")
    if vt is None:
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": f"missing Vt in switch model {model_name or '<unknown>'}",
        }
    vh = abs(float(model_params.get("vh", 0.0)))
    on_threshold = float(vt) + vh
    off_threshold = float(vt) - vh

    time_raw = waveform.get("x")
    switch_raw = _trace(waveform, f"I({switch_name})")
    diode_raw = _trace(waveform, f"I({diode_name})")
    if time_raw is None or switch_raw is None or diode_raw is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing time, I({switch_name}), or I({diode_name}) trace",
        }
    time = np.asarray(time_raw, dtype=float)
    n = time.size
    ctrl_p = _node_voltage_trace_or_dc(waveform, components, switch_nodes[2], n, np)
    ctrl_n = _node_voltage_trace_or_dc(waveform, components, switch_nodes[3], n, np)
    if ctrl_p is None or ctrl_n is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing control terminal voltage for {switch_name}",
            "required": [f"V({switch_nodes[2]})", f"V({switch_nodes[3]})", "or DC source to ground"],
        }
    switch_current = np.abs(np.real(np.asarray(switch_raw)).astype(float))
    diode_current = np.abs(np.real(np.asarray(diode_raw)).astype(float))
    ctrl_p = np.asarray(ctrl_p, dtype=float)
    ctrl_n = np.asarray(ctrl_n, dtype=float)
    n = min(n, ctrl_p.size, ctrl_n.size, switch_current.size, diode_current.size)
    time = time[:n]
    control_v = ctrl_p[:n] - ctrl_n[:n]
    switch_current = switch_current[:n]
    diode_current = diode_current[:n]
    finite = (
        np.isfinite(time)
        & np.isfinite(control_v)
        & np.isfinite(switch_current)
        & np.isfinite(diode_current)
    )
    time = time[finite]
    control_v = control_v[finite]
    switch_current = switch_current[finite]
    diode_current = diode_current[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    control_v = control_v[increasing]
    switch_current = switch_current[increasing]
    diode_current = diode_current[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    state = np.empty(time.size, dtype=bool)
    current_on = bool(control_v[0] >= on_threshold)
    if off_threshold < control_v[0] < on_threshold:
        current_on = bool(control_v[0] >= float(vt))
    state[0] = current_on
    edge_indices: list[int] = []
    edge_kinds: list[str] = []
    for index in range(1, time.size):
        value = float(control_v[index])
        if current_on:
            if value <= off_threshold:
                current_on = False
                edge_indices.append(index)
                edge_kinds.append("off")
        elif value >= on_threshold:
            current_on = True
            edge_indices.append(index)
            edge_kinds.append("on")
        state[index] = current_on
    if len(edge_indices) < 4:
        return {"name": name, "ok": False, "reason": "too few Vt/Vh control transitions"}
    edge_index_array = np.asarray(edge_indices, dtype=int)
    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    tail_mask = time[edge_index_array] >= tail_start
    tail_edges = edge_index_array[tail_mask]
    tail_kinds = [kind for kind, keep in zip(edge_kinds, tail_mask.tolist()) if keep]
    on_edges = [int(index) for index, kind in zip(tail_edges.tolist(), tail_kinds) if kind == "on"]
    off_edges = [int(index) for index, kind in zip(tail_edges.tolist(), tail_kinds) if kind == "off"]
    if len(on_edges) < 3 or len(off_edges) < 3:
        return {
            "name": name,
            "ok": False,
            "reason": "too few tail on/off transitions",
            "tail_start_s": tail_start,
            "on_edge_count_tail": len(on_edges),
            "off_edge_count_tail": len(off_edges),
        }

    dt = np.diff(time)
    positive_dt = dt[np.isfinite(dt) & (dt > 0.0)]
    median_dt = float(np.nanmedian(positive_dt)) if positive_dt.size else 0.0
    periods: list[float] = []
    for edges in (on_edges, off_edges):
        values = np.asarray(edges, dtype=int)
        if values.size >= 2:
            periods.extend(float(value) for value in np.diff(time[values]) if value > 0.0)
    period = float(np.nanmedian(np.asarray(periods, dtype=float))) if periods else None

    edge_times = time[tail_edges]
    on_ratios: list[float] = []
    off_ratios: list[float] = []
    on_switch_medians: list[float] = []
    on_diode_medians: list[float] = []
    off_switch_medians: list[float] = []
    off_diode_medians: list[float] = []
    window_lengths: list[int] = []
    for pos, (edge_index, edge_kind) in enumerate(zip(tail_edges.tolist(), tail_kinds)):
        if pos + 1 < len(tail_edges):
            dwell = float(time[int(tail_edges[pos + 1])] - time[int(edge_index)])
        elif period is not None:
            dwell = 0.5 * period
        else:
            dwell = 10.0 * median_dt
        if dwell <= 0.0:
            continue
        start_offset = max(2.0 * median_dt, 0.03 * dwell)
        stop_offset = min(0.70 * dwell, max(start_offset + 3.0 * median_dt, 0.20 * (period or dwell)))
        mask = (time >= float(time[int(edge_index)] + start_offset)) & (time <= float(time[int(edge_index)] + stop_offset))
        if int(np.count_nonzero(mask)) < 2:
            continue
        switch_med = float(np.nanmedian(switch_current[mask]))
        diode_med = float(np.nanmedian(diode_current[mask]))
        window_lengths.append(int(np.count_nonzero(mask)))
        if edge_kind == "on":
            on_switch_medians.append(switch_med)
            on_diode_medians.append(diode_med)
            on_ratios.append(switch_med / max(diode_med, 1e-30))
        else:
            off_switch_medians.append(switch_med)
            off_diode_medians.append(diode_med)
            off_ratios.append(diode_med / max(switch_med, 1e-30))

    if len(on_ratios) < 3 or len(off_ratios) < 3:
        return {
            "name": name,
            "ok": False,
            "reason": "too few valid post-edge current windows",
            "on_window_count": len(on_ratios),
            "off_window_count": len(off_ratios),
        }
    on_ratio_p05 = float(np.nanpercentile(np.asarray(on_ratios, dtype=float), 5.0))
    off_ratio_p05 = float(np.nanpercentile(np.asarray(off_ratios, dtype=float), 5.0))
    on_switch_median = float(np.nanmedian(np.asarray(on_switch_medians, dtype=float)))
    on_diode_median = float(np.nanmedian(np.asarray(on_diode_medians, dtype=float)))
    off_switch_median = float(np.nanmedian(np.asarray(off_switch_medians, dtype=float)))
    off_diode_median = float(np.nanmedian(np.asarray(off_diode_medians, dtype=float)))
    ok = (
        on_switch_median > 1e-5
        and off_diode_median > 1e-5
        and on_ratio_p05 >= 20.0
        and off_ratio_p05 >= 20.0
    )
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "switch_current_trace": f"I({switch_name})",
        "diode_current_trace": f"I({diode_name})",
        "control_voltage": f"V({switch_nodes[2]})-V({switch_nodes[3]})",
        "tail_start_s": tail_start,
        "on_edge_count_tail": len(on_edges),
        "off_edge_count_tail": len(off_edges),
        "on_window_count": len(on_ratios),
        "off_window_count": len(off_ratios),
        "median_period_s": period,
        "median_timestep_s": median_dt,
        "median_window_sample_count": float(np.nanmedian(np.asarray(window_lengths, dtype=float))) if window_lengths else None,
        "post_on_switch_over_diode_ratio_p05": on_ratio_p05,
        "post_on_switch_over_diode_ratio_median": float(np.nanmedian(np.asarray(on_ratios, dtype=float))),
        "post_off_diode_over_switch_ratio_p05": off_ratio_p05,
        "post_off_diode_over_switch_ratio_median": float(np.nanmedian(np.asarray(off_ratios, dtype=float))),
        "post_on_switch_current_median_a": on_switch_median,
        "post_on_diode_current_median_a": on_diode_median,
        "post_off_switch_current_median_a": off_switch_median,
        "post_off_diode_current_median_a": off_diode_median,
        "expected": "after each SW ON edge the switch current should dominate the diode current, while after each SW OFF edge the diode current should dominate the switch leakage/current",
    }


def _switching_storage_aware_power_flow_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    topology: str,
    out: str,
    inductor_name: str,
) -> dict[str, Any]:
    name = "switching_storage_aware_power_flow"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed source/load currents are required for the storage-aware power-flow check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    source = next(
        (
            item for item in components
            if item.get("kind") == "voltage_source"
            and str(item.get("name", "")).lower() != "vgate"
        ),
        {},
    )
    source_name = str(source.get("name", ""))
    source_voltage = source.get("numeric_value")
    if source_voltage is None:
        source_voltage = _parse_numeric_value(str(source.get("value", "")))
    if not source_name or source_voltage is None:
        return {"name": name, "ok": False, "reason": "missing DC input source value"}
    cap = next(
        (
            item for item in components
            if item.get("kind") == "capacitor"
            and out in [str(node) for node in item.get("nodes", [])[:2]]
            and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
        ),
        {},
    )
    cap_name = str(cap.get("name", ""))
    cap_nodes = cap.get("nodes", [])
    capacitance = cap.get("numeric_value")
    if capacitance is None:
        capacitance = _parse_numeric_value(str(cap.get("value", "")))
    inductor = next(
        (
            item for item in components
            if item.get("kind") == "inductor" and str(item.get("name", "")).lower() == inductor_name.lower()
        ),
        {},
    )
    inductance = inductor.get("numeric_value")
    if inductance is None:
        inductance = _parse_numeric_value(str(inductor.get("value", "")))
    load = next(
        (
            item for item in components
            if item.get("kind") == "resistor"
            and out in [str(node) for node in item.get("nodes", [])[:2]]
            and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
        ),
        {},
    )
    load_name = str(load.get("name", ""))
    if (
        not cap_name
        or not isinstance(cap_nodes, list)
        or len(cap_nodes) < 2
        or capacitance is None
        or float(capacitance) <= 0.0
        or inductance is None
        or float(inductance) <= 0.0
        or not load_name
    ):
        return {"name": name, "ok": False, "reason": "missing output capacitor, inductor, or load for power-flow check"}

    time_raw = waveform.get("x")
    source_current_raw = _trace(waveform, f"I({source_name})")
    load_current_raw = _trace(waveform, f"I({load_name})")
    inductor_current_raw = _trace(waveform, f"I({inductor_name})")
    vout_raw = _trace_for_node(waveform, out)
    if (
        time_raw is None
        or source_current_raw is None
        or load_current_raw is None
        or inductor_current_raw is None
        or vout_raw is None
    ):
        return {
            "name": name,
            "ok": False,
            "reason": f"missing time, I({source_name}), I({load_name}), I({inductor_name}), or V({out}) trace",
        }

    time = np.asarray(time_raw, dtype=float)
    source_current = np.real(np.asarray(source_current_raw)).astype(float)
    load_current = np.real(np.asarray(load_current_raw)).astype(float)
    inductor_current = np.real(np.asarray(inductor_current_raw)).astype(float)
    vout = np.real(np.asarray(vout_raw)).astype(float)
    n = min(time.size, source_current.size, load_current.size, inductor_current.size, vout.size)
    if n < 32:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    va = _node_voltage_trace_or_dc(waveform, components, str(cap_nodes[0]), n, np)
    vb = _node_voltage_trace_or_dc(waveform, components, str(cap_nodes[1]), n, np)
    if va is None or vb is None:
        return {"name": name, "ok": False, "reason": f"missing capacitor terminal voltage for {cap_name}"}
    va = np.asarray(va, dtype=float)
    vb = np.asarray(vb, dtype=float)
    n = min(n, va.size, vb.size)
    time = time[:n]
    source_current = source_current[:n]
    load_current = load_current[:n]
    inductor_current = inductor_current[:n]
    vout = vout[:n]
    cap_voltage = va[:n] - vb[:n]
    finite = (
        np.isfinite(time)
        & np.isfinite(source_current)
        & np.isfinite(load_current)
        & np.isfinite(inductor_current)
        & np.isfinite(vout)
        & np.isfinite(cap_voltage)
    )
    time = time[finite]
    source_current = source_current[finite]
    load_current = load_current[finite]
    inductor_current = inductor_current[finite]
    vout = vout[finite]
    cap_voltage = cap_voltage[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    source_current = source_current[increasing]
    load_current = load_current[increasing]
    inductor_current = inductor_current[increasing]
    vout = vout[increasing]
    cap_voltage = cap_voltage[increasing]
    if time.size < 32:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    tail = time >= tail_start
    if int(np.count_nonzero(tail)) < 16:
        return {"name": name, "ok": False, "reason": "too few tail samples"}

    pin = -float(source_voltage) * source_current[tail]
    if float(np.nanmean(pin)) < 0.0:
        pin = -pin
        source_power_expression = f"{float(source_voltage):.6g}*I({source_name})"
    else:
        source_power_expression = f"-{float(source_voltage):.6g}*I({source_name})"
    pload = vout[tail] * load_current[tail]
    e_cap = 0.5 * float(capacitance) * cap_voltage[tail] ** 2
    e_ind = 0.5 * float(inductance) * inductor_current[tail] ** 2
    t_tail = time[tail]

    def slope(values: Any) -> float:
        x = t_tail - float(np.nanmean(t_tail))
        y = np.asarray(values, dtype=float) - float(np.nanmean(values))
        denom = float(np.nansum(x * x))
        if denom <= 0.0:
            return 0.0
        return float(np.nansum(x * y) / denom)

    pin_mean = float(np.nanmean(pin))
    pload_mean = float(np.nanmean(pload))
    d_ecap_dt = slope(e_cap)
    d_eind_dt = slope(e_ind)
    loss_residual = pin_mean - pload_mean - d_ecap_dt - d_eind_dt
    scale = max(abs(pin_mean), abs(pload_mean), abs(d_ecap_dt), abs(d_eind_dt), 1e-12)
    residual_ratio = loss_residual / scale
    storage_aware_supply = pin_mean - d_ecap_dt - d_eind_dt
    load_to_storage_supply = pload_mean / max(storage_aware_supply, 1e-12)
    ok = (
        pin_mean > 0.0
        and pload_mean > 0.0
        and storage_aware_supply > 0.0
        and -0.05 <= residual_ratio <= 0.25
        and 0.50 <= load_to_storage_supply <= 1.10
    )
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "input_power_expression": source_power_expression,
        "load_power_expression": f"V({out})*I({load_name})",
        "tail_start_s": tail_start,
        "input_power_mean_w": pin_mean,
        "load_power_mean_w": pload_mean,
        "output_cap_energy_slope_w": d_ecap_dt,
        "inductor_energy_slope_w": d_eind_dt,
        "storage_aware_supply_w": storage_aware_supply,
        "load_to_storage_aware_supply_ratio": load_to_storage_supply,
        "loss_residual_w": loss_residual,
        "loss_residual_to_scale": residual_ratio,
        "vout_tail_start_v": float(vout[tail][0]),
        "vout_tail_end_v": float(vout[tail][-1]),
        "expected": "switching-converter power reading should compare delivered input power with load power after accounting for output-capacitor and inductor energy change",
    }


def _switch_node_plateau_level_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    topology: str,
    control_node: str,
    out: str,
) -> dict[str, Any]:
    name = "switch_node_plateau_levels"
    if topology not in {"buck_converter", "boost_converter"}:
        return {"name": name, "ok": True, "skipped": True, "reason": f"not a buck/boost converter: {topology}"}
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed switch-node plateau levels are required for this check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    source = next(
        (
            item for item in components
            if item.get("kind") == "voltage_source"
            and str(item.get("name", "")).lower() != "vgate"
        ),
        {},
    )
    source_voltage = source.get("numeric_value")
    if source_voltage is None:
        source_voltage = _parse_numeric_value(str(source.get("value", "")))
    if source_voltage is None or float(source_voltage) <= 0.0:
        return {"name": name, "ok": False, "reason": "missing positive input source voltage"}
    time_raw = waveform.get("x")
    gate_raw = _trace_for_node(waveform, control_node) if control_node else None
    sw_raw = _trace_for_node(waveform, "sw")
    if time_raw is None or gate_raw is None or sw_raw is None:
        return {"name": name, "ok": False, "reason": "missing time, gate, or V(sw) trace"}
    time = np.asarray(time_raw, dtype=float)
    gate = np.real(np.asarray(gate_raw)).astype(float)
    sw = np.real(np.asarray(sw_raw)).astype(float)
    n = min(time.size, gate.size, sw.size)
    if n < 32:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    time = time[:n]
    gate = gate[:n]
    sw = sw[:n]
    finite = np.isfinite(time) & np.isfinite(gate) & np.isfinite(sw)
    vout = None
    if topology == "boost_converter":
        vout_raw = _trace_for_node(waveform, out)
        diode = next((item for item in components if item.get("kind") == "diode"), {})
        diode_name = str(diode.get("name", ""))
        diode_current_raw = _trace(waveform, f"I({diode_name})") if diode_name else None
        if vout_raw is None or diode_current_raw is None:
            return {"name": name, "ok": False, "reason": f"missing V({out}) or boost diode current trace"}
        vout = np.real(np.asarray(vout_raw)).astype(float)[:n]
        diode_current = np.real(np.asarray(diode_current_raw)).astype(float)[:n]
        n = min(n, vout.size, diode_current.size)
        time = time[:n]
        gate = gate[:n]
        sw = sw[:n]
        finite = finite[:n] & np.isfinite(vout[:n]) & np.isfinite(diode_current[:n])
    else:
        diode_current = None
    time = time[finite]
    gate = gate[finite]
    sw = sw[finite]
    if topology == "boost_converter":
        vout = vout[:n][finite]
        diode_current = diode_current[:n][finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    gate = gate[increasing]
    sw = sw[increasing]
    if topology == "boost_converter":
        vout = vout[increasing]
        diode_current = diode_current[increasing]
    if time.size < 32:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    tail = time >= tail_start
    gate_mid = 0.5 * (float(np.nanpercentile(gate, 5.0)) + float(np.nanpercentile(gate, 95.0)))
    gate_on = gate > gate_mid
    if int(np.count_nonzero(tail & gate_on)) < 4 or int(np.count_nonzero(tail & ~gate_on)) < 4:
        return {"name": name, "ok": False, "reason": "too few gate on/off tail samples"}

    vin = float(source_voltage)
    if topology == "buck_converter":
        on = tail & gate_on
        off = tail & ~gate_on
        high_error = float(np.nanmedian(np.abs(sw[on] - vin)) / max(vin, 1e-30))
        off_abs_p95 = float(np.nanpercentile(np.abs(sw[off]), 95.0))
        off_median = float(np.nanmedian(sw[off]))
        ok = high_error <= 0.03 and off_abs_p95 <= 1.2 and off_median < 0.2
        return {
            "name": name,
            "ok": ok,
            "topology": topology,
            "tail_start_s": tail_start,
            "input_voltage_v": vin,
            "gate_on_sw_median_v": float(np.nanmedian(sw[on])),
            "gate_on_sw_to_vin_relative_error": high_error,
            "gate_off_sw_median_v": off_median,
            "gate_off_sw_abs_p95_v": off_abs_p95,
            "expected": "buck switch node should sit near the input rail while the switch is on and near the freewheel diode clamp during off-time",
        }

    on = tail & gate_on
    diode_scale = float(np.nanpercentile(np.abs(diode_current[tail]), 95.0))
    cond = tail & (~gate_on) & (np.abs(diode_current) >= max(1e-9, 0.05 * diode_scale))
    if int(np.count_nonzero(cond)) < 4:
        return {"name": name, "ok": False, "reason": "too few boost diode-conduction switch-node samples"}
    on_sw_abs_p95 = float(np.nanpercentile(np.abs(sw[on]), 95.0))
    sw_minus_vout = sw[cond] - vout[cond]
    clamp_median = float(np.nanmedian(sw_minus_vout))
    clamp_p05 = float(np.nanpercentile(sw_minus_vout, 5.0))
    clamp_p95 = float(np.nanpercentile(sw_minus_vout, 95.0))
    ratio_median = float(np.nanmedian(sw[cond] / np.maximum(np.abs(vout[cond]), 1e-30)))
    ok = (
        on_sw_abs_p95 <= max(0.25, 0.03 * vin)
        and clamp_median > 0.05
        and clamp_p05 > -0.20
        and 0.95 <= ratio_median <= 1.15
    )
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "tail_start_s": tail_start,
        "input_voltage_v": vin,
        "gate_on_sw_abs_p95_v": on_sw_abs_p95,
        "diode_conduction_sample_count": int(np.count_nonzero(cond)),
        "diode_conduction_sw_minus_vout_median_v": clamp_median,
        "diode_conduction_sw_minus_vout_p05_v": clamp_p05,
        "diode_conduction_sw_minus_vout_p95_v": clamp_p95,
        "diode_conduction_sw_to_vout_ratio_median": ratio_median,
        "expected": "boost switch node should be near ground while the switch is on and above V(out) by a diode drop while the output diode conducts",
    }


def _switching_diode_iv_conduction_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    topology: str,
    out: str,
    control_node: str,
) -> dict[str, Any]:
    name = "switching_diode_iv_conduction_state"
    if topology not in {"buck_converter", "boost_converter"}:
        return {"name": name, "ok": True, "skipped": True, "reason": f"not a buck/boost converter: {topology}"}
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed diode current and terminal voltage are required for this check",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    if topology == "boost_converter":
        diode = next((
            item for item in components
            if item.get("kind") == "diode"
            and len(item.get("nodes", [])) >= 2
            and out in [str(node) for node in item.get("nodes", [])[:2]]
        ), {})
    else:
        diode = next((
            item for item in components
            if item.get("kind") == "diode"
            and len(item.get("nodes", [])) >= 2
            and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
        ), {})
    diode_name = str(diode.get("name", ""))
    nodes = [str(node) for node in diode.get("nodes", [])[:2]]
    if not diode_name or len(nodes) < 2:
        return {"name": name, "ok": False, "reason": "missing switching diode"}

    time_raw = waveform.get("x")
    current_raw = _trace(waveform, f"I({diode_name})")
    gate_raw = _trace_for_node(waveform, control_node) if control_node else None
    if time_raw is None or current_raw is None or gate_raw is None:
        return {"name": name, "ok": False, "reason": f"missing time, I({diode_name}), or V({control_node})"}

    time = np.asarray(time_raw, dtype=float)
    current = np.real(np.asarray(current_raw)).astype(float)
    gate = np.real(np.asarray(gate_raw)).astype(float)
    n = min(time.size, current.size, gate.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}

    anode_v = _node_voltage_trace_or_dc(waveform, components, nodes[0], n, np)
    cathode_v = _node_voltage_trace_or_dc(waveform, components, nodes[1], n, np)
    if anode_v is None or cathode_v is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing terminal voltage for {diode_name}",
            "required": [f"V({nodes[0]})", f"V({nodes[1]})", "or DC source to ground"],
        }
    anode_v = np.asarray(anode_v, dtype=float)
    cathode_v = np.asarray(cathode_v, dtype=float)
    n = min(n, anode_v.size, cathode_v.size)
    time = time[:n]
    current = current[:n]
    gate = gate[:n]
    diode_voltage = anode_v[:n] - cathode_v[:n]

    finite = np.isfinite(time) & np.isfinite(current) & np.isfinite(gate) & np.isfinite(diode_voltage)
    time = time[finite]
    current = current[finite]
    gate = gate[finite]
    diode_voltage = diode_voltage[finite]
    increasing = np.concatenate(([True], np.diff(time) > 0.0))
    time = time[increasing]
    current = current[increasing]
    gate = gate[increasing]
    diode_voltage = diode_voltage[increasing]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite increasing transient samples"}

    tail_start = float(time[0] + 0.80 * (time[-1] - time[0]))
    tail = time >= tail_start
    gate_mid = 0.5 * (float(np.nanpercentile(gate, 5.0)) + float(np.nanpercentile(gate, 95.0)))
    gate_on = gate > gate_mid
    blocked = tail & gate_on
    current_scale = float(np.nanpercentile(np.abs(current[tail]), 95.0)) if int(np.count_nonzero(tail)) else 0.0
    conducting = tail & (~gate_on) & (np.abs(current) >= max(1e-9, 0.05 * current_scale))
    if int(np.count_nonzero(conducting)) < 4 or int(np.count_nonzero(blocked)) < 4:
        return {
            "name": name,
            "ok": False,
            "reason": "too few conducting or blocked diode samples",
            "tail_start_s": tail_start,
            "conducting_sample_count": int(np.count_nonzero(conducting)),
            "blocked_sample_count": int(np.count_nonzero(blocked)),
        }

    conducting_current = current[conducting]
    conducting_voltage = diode_voltage[conducting]
    blocked_current = current[blocked]
    blocked_voltage = diode_voltage[blocked]
    conducting_abs_mean = float(np.nanmean(np.abs(conducting_current)))
    blocked_abs_mean = float(np.nanmean(np.abs(blocked_current)))
    blocked_to_conducting_current_ratio = blocked_abs_mean / max(conducting_abs_mean, 1e-30)
    conducting_voltage_median = float(np.nanmedian(conducting_voltage))
    conducting_voltage_p05 = float(np.nanpercentile(conducting_voltage, 5.0))
    conducting_voltage_p95 = float(np.nanpercentile(conducting_voltage, 95.0))
    blocked_voltage_median = float(np.nanmedian(blocked_voltage))
    blocked_voltage_p95 = float(np.nanpercentile(blocked_voltage, 95.0))
    conducting_positive_current_fraction = float(np.nanmean(conducting_current > 0.0))
    ok = (
        current_scale > 1e-6
        and conducting_abs_mean > 1e-5
        and blocked_to_conducting_current_ratio <= 0.02
        and conducting_positive_current_fraction >= 0.95
        and 0.10 <= conducting_voltage_median <= 1.20
        and conducting_voltage_p05 > 0.02
        and conducting_voltage_p95 <= 1.30
        and blocked_voltage_median < -0.5
        and blocked_voltage_p95 < -0.05
    )
    return {
        "name": name,
        "ok": ok,
        "topology": topology,
        "diode_current_trace": f"I({diode_name})",
        "diode_voltage": f"V({nodes[0]})-V({nodes[1]})",
        "tail_start_s": tail_start,
        "current_scale_p95_a": current_scale,
        "conducting_sample_count": int(np.count_nonzero(conducting)),
        "blocked_sample_count": int(np.count_nonzero(blocked)),
        "conducting_current_abs_mean_a": conducting_abs_mean,
        "blocked_current_abs_mean_a": blocked_abs_mean,
        "blocked_to_conducting_current_ratio": blocked_to_conducting_current_ratio,
        "conducting_positive_current_fraction": conducting_positive_current_fraction,
        "conducting_diode_voltage_median_v": conducting_voltage_median,
        "conducting_diode_voltage_p05_v": conducting_voltage_p05,
        "conducting_diode_voltage_p95_v": conducting_voltage_p95,
        "blocked_diode_voltage_median_v": blocked_voltage_median,
        "blocked_diode_voltage_p95_v": blocked_voltage_p95,
        "expected": "the switching diode should conduct with positive anode-to-cathode voltage/current and be reverse-biased with nearly zero current during the blocked gate-on interval",
    }


def _buck_freewheel_diode_current_path_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    inductor_name: str,
    control_node: str,
) -> dict[str, Any]:
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "buck_freewheel_diode_current_path", "ok": False, "reason": f"numpy unavailable: {exc}"}

    diode = next((
        item for item in components
        if item.get("kind") == "diode"
        and len(item.get("nodes", [])) >= 2
        and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
    ), {})
    diode_name = str(diode.get("name", ""))
    if not diode_name:
        return {"name": "buck_freewheel_diode_current_path", "ok": False, "reason": "missing buck freewheel diode"}

    diode_trace = _trace(waveform, f"I({diode_name})")
    inductor_trace = _trace(waveform, f"I({inductor_name})")
    gate_trace = _trace_for_node(waveform, control_node) if control_node else None
    if diode_trace is None or inductor_trace is None or gate_trace is None:
        return {
            "name": "buck_freewheel_diode_current_path",
            "ok": False,
            "reason": f"missing I({diode_name}), I({inductor_name}), or V({control_node})",
        }

    diode_current = np.real(np.asarray(diode_trace)).astype(float)
    inductor_current = np.real(np.asarray(inductor_trace)).astype(float)
    gate = np.real(np.asarray(gate_trace)).astype(float)
    n = min(diode_current.size, inductor_current.size, gate.size)
    if n < 32:
        return {"name": "buck_freewheel_diode_current_path", "ok": False, "reason": "too few current samples"}
    diode_current = diode_current[:n]
    inductor_current = inductor_current[:n]
    gate = gate[:n]

    x_axis = waveform.get("x")
    if x_axis is not None:
        time = np.asarray(x_axis, dtype=float)[:n]
        finite = np.isfinite(diode_current) & np.isfinite(inductor_current) & np.isfinite(gate) & np.isfinite(time)
    else:
        time = None
        finite = np.isfinite(diode_current) & np.isfinite(inductor_current) & np.isfinite(gate)
    diode_current = diode_current[finite]
    inductor_current = inductor_current[finite]
    gate = gate[finite]
    if time is not None:
        time = time[finite]
    if diode_current.size < 32:
        return {"name": "buck_freewheel_diode_current_path", "ok": False, "reason": "too few finite current samples"}

    if time is not None and time.size == diode_current.size and time.size >= 32:
        tail_start = float(time[0]) + 0.80 * (float(time[-1]) - float(time[0]))
        tail_mask = time >= tail_start
    else:
        tail_mask = np.zeros(diode_current.size, dtype=bool)
        tail_mask[int(0.80 * diode_current.size):] = True
    if int(np.count_nonzero(tail_mask)) < 16:
        tail_mask = np.ones(diode_current.size, dtype=bool)

    diode_current = diode_current[tail_mask]
    inductor_current = inductor_current[tail_mask]
    gate = gate[tail_mask]
    gate_lo = float(np.nanpercentile(gate, 5.0))
    gate_hi = float(np.nanpercentile(gate, 95.0))
    gate_on = gate > 0.5 * (gate_lo + gate_hi)
    gate_off = ~gate_on
    if int(np.count_nonzero(gate_on)) < 4 or int(np.count_nonzero(gate_off)) < 4:
        return {"name": "buck_freewheel_diode_current_path", "ok": False, "reason": "too few gate on/off samples"}

    on_abs = np.abs(diode_current[gate_on])
    off_diode = diode_current[gate_off]
    off_inductor = inductor_current[gate_off]
    sign = 1.0 if float(np.nanmean(off_diode)) >= 0.0 else -1.0
    off_diode_aligned = sign * off_diode
    off_inductor_aligned = sign * off_inductor
    off_diode_abs_mean = float(np.nanmean(np.abs(off_diode)))
    on_diode_abs_mean = float(np.nanmean(on_abs))
    off_to_on_ratio = off_diode_abs_mean / max(on_diode_abs_mean, 1e-24)
    off_inductor_abs_mean = float(np.nanmean(np.abs(off_inductor_aligned)))
    off_mean_ratio = float(np.nanmean(off_diode_aligned) / max(np.nanmean(off_inductor_aligned), 1e-24))
    corr = _correlation(off_diode_aligned, off_inductor_aligned)
    kcl_abs_mean = float(np.nanmean(np.abs(off_diode_aligned - off_inductor_aligned)))
    kcl_rel = kcl_abs_mean / max(off_inductor_abs_mean, off_diode_abs_mean, 1e-24)
    ok = (
        off_inductor_abs_mean > 1e-4
        and off_diode_abs_mean > 1e-4
        and off_to_on_ratio >= 20.0
        and 0.85 <= off_mean_ratio <= 1.15
        and corr is not None
        and corr >= 0.95
        and kcl_rel <= 0.10
    )
    return {
        "name": "buck_freewheel_diode_current_path",
        "ok": ok,
        "diode_current_trace": f"I({diode_name})",
        "inductor_current_trace": f"I({inductor_name})",
        "gate_trace": f"V({control_node})",
        "diode_current_gate_on_abs_mean_a": on_diode_abs_mean,
        "diode_current_gate_off_abs_mean_a": off_diode_abs_mean,
        "diode_gate_off_to_on_current_ratio": off_to_on_ratio,
        "diode_to_inductor_off_mean_ratio": off_mean_ratio,
        "diode_to_inductor_off_correlation": corr,
        "freewheel_kcl_abs_mean_a": kcl_abs_mean,
        "freewheel_kcl_relative_to_inductor": kcl_rel,
        "expected": "buck freewheel diode should be off during switch-on and carry nearly the inductor current during switch-off",
    }


def _buck_freewheel_diode_offtime_decay_pulse_shape_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    inductor_name: str,
    control_node: str,
) -> dict[str, Any]:
    name = "buck_freewheel_diode_offtime_decay_pulse_shape"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed time, freewheel-diode current, and inductor current samples are required for off-time pulse-shape reading",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    diode = next((
        item for item in components
        if item.get("kind") == "diode"
        and len(item.get("nodes", [])) >= 2
        and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
    ), {})
    inductor = next((
        item for item in components
        if item.get("kind") == "inductor"
        and str(item.get("name", "")).lower() == inductor_name.lower()
    ), {})
    diode_name = str(diode.get("name", ""))
    if not diode_name or not inductor_name or not inductor:
        return {"name": name, "ok": False, "reason": "missing buck freewheel diode or inductor"}

    time_raw = waveform.get("x")
    diode_trace = _trace(waveform, f"I({diode_name})")
    inductor_trace = _trace(waveform, f"I({inductor_name})")
    gate_trace = _trace_for_node(waveform, control_node) if control_node else None
    if time_raw is None or diode_trace is None or inductor_trace is None or gate_trace is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing time axis, I({diode_name}), I({inductor_name}), or V({control_node})",
        }

    time = np.asarray(time_raw, dtype=float)
    diode_current = np.real(np.asarray(diode_trace)).astype(float)
    inductor_current = np.real(np.asarray(inductor_trace)).astype(float)
    gate = np.real(np.asarray(gate_trace)).astype(float)
    n = min(time.size, diode_current.size, inductor_current.size, gate.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    time = time[:n]
    diode_current = diode_current[:n]
    inductor_current = inductor_current[:n]
    gate = gate[:n]
    finite = np.isfinite(time) & np.isfinite(diode_current) & np.isfinite(inductor_current) & np.isfinite(gate)
    time = time[finite]
    diode_current = diode_current[finite]
    inductor_current = inductor_current[finite]
    gate = gate[finite]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite transient samples"}

    tail_start = float(time[0]) + 0.80 * (float(time[-1]) - float(time[0]))
    tail_mask = time >= tail_start
    if int(np.count_nonzero(tail_mask)) < 32:
        tail_mask = np.ones(time.size, dtype=bool)
    time = time[tail_mask]
    diode_current = diode_current[tail_mask]
    inductor_current = inductor_current[tail_mask]
    gate = gate[tail_mask]

    gate_lo = float(np.nanpercentile(gate, 5.0))
    gate_hi = float(np.nanpercentile(gate, 95.0))
    if abs(gate_hi - gate_lo) < 1e-9:
        return {"name": name, "ok": False, "reason": "gate trace does not switch"}
    gate_on = gate > 0.5 * (gate_lo + gate_hi)
    diode_scale = max(
        float(np.nanpercentile(np.abs(diode_current), 95.0)),
        float(np.nanmean(np.abs(diode_current))),
        1e-24,
    )
    conducting = (~gate_on) & (np.abs(diode_current) > max(1e-9, 0.05 * diode_scale))
    indices = np.flatnonzero(conducting)
    if indices.size < 16:
        return {"name": name, "ok": False, "reason": "too few buck freewheel diode conduction samples"}

    raw_segments: list[tuple[int, int]] = []
    start = int(indices[0])
    previous = int(indices[0])
    for current_index in indices[1:]:
        current = int(current_index)
        if current == previous + 1:
            previous = current
            continue
        raw_segments.append((start, previous))
        start = current
        previous = current
    raw_segments.append((start, previous))

    slopes: list[float] = []
    end_to_start_ratios: list[float] = []
    monotonic_fractions: list[float] = []
    correlations: list[float] = []
    gains: list[float] = []
    usable_segments = 0
    for start, stop in raw_segments:
        if stop - start + 1 < 5:
            continue
        segment_time = time[start:stop + 1] - time[start]
        sign = 1.0 if float(np.nanmean(diode_current[start:stop + 1])) >= 0.0 else -1.0
        segment_diode = sign * diode_current[start:stop + 1]
        segment_inductor = sign * inductor_current[start:stop + 1]
        if segment_time.size < 5 or float(segment_time[-1]) <= 0.0:
            continue
        coeff = np.polyfit(segment_time, segment_diode, 1)
        head = max(1, int(segment_diode.size // 5))
        tail = max(1, int(segment_diode.size // 5))
        start_mean = float(np.nanmean(segment_diode[:head]))
        end_mean = float(np.nanmean(segment_diode[-tail:]))
        if start_mean <= 1e-12:
            continue
        slopes.append(float(coeff[0]))
        end_to_start_ratios.append(end_mean / start_mean)
        tolerance = max(1e-9, 0.02 * float(np.nanmax(np.abs(segment_diode))))
        monotonic_fractions.append(float(np.nanmean(np.diff(segment_diode) <= tolerance)))
        corr = _correlation(segment_diode, segment_inductor)
        if corr is not None:
            correlations.append(float(corr))
        gains.append(float(np.dot(segment_inductor, segment_diode) / max(np.dot(segment_inductor, segment_inductor), 1e-24)))
        usable_segments += 1

    if usable_segments < 6:
        return {"name": name, "ok": False, "reason": "too few usable buck freewheel decay pulses"}

    slopes_array = np.asarray(slopes, dtype=float)
    ratios_array = np.asarray(end_to_start_ratios, dtype=float)
    monotonic_array = np.asarray(monotonic_fractions, dtype=float)
    gains_array = np.asarray(gains, dtype=float)
    corr_median = float(np.nanmedian(correlations)) if correlations else None
    negative_slope_fraction = float(np.nanmean(slopes_array < 0.0))
    slope_p95 = float(np.nanpercentile(slopes_array, 95.0))
    end_to_start_ratio_p05 = float(np.nanpercentile(ratios_array, 5.0))
    end_to_start_ratio_p95 = float(np.nanpercentile(ratios_array, 95.0))
    monotonic_fraction_p05 = float(np.nanpercentile(monotonic_array, 5.0))
    gain_median = float(np.nanmedian(gains_array))
    ok = (
        usable_segments >= 6
        and negative_slope_fraction >= 0.95
        and slope_p95 < 0.0
        and end_to_start_ratio_p95 <= 0.75
        and monotonic_fraction_p05 >= 0.90
        and corr_median is not None
        and corr_median >= 0.98
        and 0.85 <= gain_median <= 1.15
    )
    return {
        "name": name,
        "ok": ok,
        "diode_current_trace": f"I({diode_name})",
        "inductor_current_trace": f"I({inductor_name})",
        "gate_trace": f"V({control_node})",
        "diode_conduction_pulse_count": int(usable_segments),
        "negative_slope_fraction": negative_slope_fraction,
        "diode_current_slope_p95_a_per_s": slope_p95,
        "diode_current_end_to_start_ratio_p95": end_to_start_ratio_p95,
        "diode_current_monotonic_nonincreasing_fraction_p05": monotonic_fraction_p05,
        "diode_to_inductor_current_correlation_median": corr_median,
        "inductor_to_diode_current_gain_median": gain_median,
        "expected": "in a buck converter switch-off interval, the freewheel diode current should be the inductor current and should decay while the inductor supplies the load",
    }


def _boost_output_diode_cap_current_path_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    out: str,
    control_node: str,
) -> dict[str, Any]:
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "boost_output_diode_cap_current_path", "ok": False, "reason": f"numpy unavailable: {exc}"}

    diode = next((
        item for item in components
        if item.get("kind") == "diode"
        and len(item.get("nodes", [])) >= 2
        and out in [str(node) for node in item.get("nodes", [])[:2]]
    ), {})
    cap = next((
        item for item in components
        if item.get("kind") == "capacitor"
        and len(item.get("nodes", [])) >= 2
        and out in [str(node) for node in item.get("nodes", [])[:2]]
        and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
    ), {})
    load = next((
        item for item in components
        if item.get("kind") == "resistor"
        and len(item.get("nodes", [])) >= 2
        and out in [str(node) for node in item.get("nodes", [])[:2]]
        and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
    ), {})
    diode_name = str(diode.get("name", ""))
    cap_name = str(cap.get("name", ""))
    if not diode_name or not cap_name:
        return {"name": "boost_output_diode_cap_current_path", "ok": False, "reason": "missing boost diode or output capacitor"}

    diode_trace = _trace(waveform, f"I({diode_name})")
    cap_trace = _trace(waveform, f"I({cap_name})")
    gate_trace = _trace_for_node(waveform, control_node) if control_node else None
    vout_trace = _trace_for_node(waveform, out)
    if diode_trace is None or cap_trace is None or gate_trace is None or vout_trace is None:
        return {
            "name": "boost_output_diode_cap_current_path",
            "ok": False,
            "reason": f"missing I({diode_name}), I({cap_name}), V({control_node}), or V({out})",
        }

    diode_current_raw = np.real(np.asarray(diode_trace)).astype(float)
    cap_current_raw = np.real(np.asarray(cap_trace)).astype(float)
    gate = np.real(np.asarray(gate_trace)).astype(float)
    vout = np.real(np.asarray(vout_trace)).astype(float)
    n = min(diode_current_raw.size, cap_current_raw.size, gate.size, vout.size)
    if n < 32:
        return {"name": "boost_output_diode_cap_current_path", "ok": False, "reason": "too few current samples"}
    diode_current_raw = diode_current_raw[:n]
    cap_current_raw = cap_current_raw[:n]
    gate = gate[:n]
    vout = vout[:n]

    x_axis = waveform.get("x")
    if x_axis is not None:
        time = np.asarray(x_axis, dtype=float)[:n]
        finite = np.isfinite(diode_current_raw) & np.isfinite(cap_current_raw) & np.isfinite(gate) & np.isfinite(vout) & np.isfinite(time)
    else:
        time = None
        finite = np.isfinite(diode_current_raw) & np.isfinite(cap_current_raw) & np.isfinite(gate) & np.isfinite(vout)
    diode_current_raw = diode_current_raw[finite]
    cap_current_raw = cap_current_raw[finite]
    gate = gate[finite]
    vout = vout[finite]
    if time is not None:
        time = time[finite]
    if diode_current_raw.size < 32:
        return {"name": "boost_output_diode_cap_current_path", "ok": False, "reason": "too few finite current samples"}

    if time is not None and time.size == diode_current_raw.size and time.size >= 32:
        tail_start = float(time[0]) + 0.80 * (float(time[-1]) - float(time[0]))
        tail_mask = time >= tail_start
    else:
        tail_mask = np.zeros(diode_current_raw.size, dtype=bool)
        tail_mask[int(0.80 * diode_current_raw.size):] = True
    if int(np.count_nonzero(tail_mask)) < 16:
        tail_mask = np.ones(diode_current_raw.size, dtype=bool)

    diode_current_raw = diode_current_raw[tail_mask]
    cap_current_raw = cap_current_raw[tail_mask]
    gate = gate[tail_mask]
    vout = vout[tail_mask]

    diode_nodes = [str(node) for node in diode.get("nodes", [])[:2]]
    diode_into_output = diode_current_raw if len(diode_nodes) >= 2 and diode_nodes[1] == out else -diode_current_raw
    cap_nodes = [str(node) for node in cap.get("nodes", [])[:2]]
    cap_current_from_output = cap_current_raw if cap_nodes and cap_nodes[0] == out else -cap_current_raw

    load_current = None
    load_name = str(load.get("name", ""))
    if load_name:
        load_trace = _trace(waveform, f"I({load_name})")
        if load_trace is not None:
            lr = np.real(np.asarray(load_trace)).astype(float)[:n]
            lr = lr[finite]
            lr = lr[tail_mask]
            load_nodes = [str(node) for node in load.get("nodes", [])[:2]]
            load_current = lr if load_nodes and load_nodes[0] == out else -lr
        elif load.get("numeric_value"):
            resistance = float(load.get("numeric_value"))
            if resistance > 0.0:
                load_current = vout / resistance
    if load_current is None:
        return {"name": "boost_output_diode_cap_current_path", "ok": False, "reason": "missing output load current estimate"}

    m = min(diode_into_output.size, cap_current_from_output.size, load_current.size, gate.size)
    diode_into_output = diode_into_output[:m]
    cap_current_from_output = cap_current_from_output[:m]
    load_current = load_current[:m]
    gate = gate[:m]
    finite2 = np.isfinite(diode_into_output) & np.isfinite(cap_current_from_output) & np.isfinite(load_current) & np.isfinite(gate)
    diode_into_output = diode_into_output[finite2]
    cap_current_from_output = cap_current_from_output[finite2]
    load_current = load_current[finite2]
    gate = gate[finite2]
    if diode_into_output.size < 16:
        return {"name": "boost_output_diode_cap_current_path", "ok": False, "reason": "too few boost current-path samples"}

    gate_lo = float(np.nanpercentile(gate, 5.0))
    gate_hi = float(np.nanpercentile(gate, 95.0))
    gate_on = gate > 0.5 * (gate_lo + gate_hi)
    if int(np.count_nonzero(gate_on)) < 4 or int(np.count_nonzero(~gate_on)) < 4:
        return {"name": "boost_output_diode_cap_current_path", "ok": False, "reason": "too few gate on/off samples"}

    residual = diode_into_output - load_current
    corr = _correlation(residual, cap_current_from_output)
    gain = float(np.dot(residual, cap_current_from_output) / max(np.dot(residual, residual), 1e-24))
    kcl_error = cap_current_from_output - residual
    cap_abs_mean = float(np.nanmean(np.abs(cap_current_from_output)))
    residual_abs_mean = float(np.nanmean(np.abs(residual)))
    kcl_abs_mean = float(np.nanmean(np.abs(kcl_error)))
    kcl_rel = kcl_abs_mean / max(cap_abs_mean, residual_abs_mean, 1e-24)
    load_mean = float(np.nanmean(load_current))
    diode_gate_on_mean = float(np.nanmean(np.abs(diode_into_output[gate_on])))
    diode_gate_off_mean = float(np.nanmean(np.abs(diode_into_output[~gate_on])))
    diode_off_to_on_ratio = diode_gate_off_mean / max(diode_gate_on_mean, 1e-24)
    cap_gate_on_plus_load_rel = float(
        np.nanmean(np.abs(cap_current_from_output[gate_on] + load_current[gate_on]))
        / max(float(np.nanmean(np.abs(load_current[gate_on]))), 1e-24)
    )
    cap_gate_on_mean = float(np.nanmean(cap_current_from_output[gate_on]))
    cap_gate_off_mean = float(np.nanmean(cap_current_from_output[~gate_on]))
    ok = (
        load_mean > 1e-4
        and diode_gate_off_mean > 1e-4
        and diode_off_to_on_ratio >= 20.0
        and cap_gate_on_plus_load_rel <= 0.15
        and corr is not None
        and corr >= 0.95
        and 0.85 <= gain <= 1.15
        and kcl_rel <= 0.10
    )
    return {
        "name": "boost_output_diode_cap_current_path",
        "ok": ok,
        "diode_current_trace": f"I({diode_name})",
        "output_capacitor_current_trace": f"I({cap_name})",
        "output_load_current_trace": f"I({load_name})" if load_name else f"V({out})/Rload",
        "gate_trace": f"V({control_node})",
        "load_current_mean_a": load_mean,
        "diode_current_gate_on_abs_mean_a": diode_gate_on_mean,
        "diode_current_gate_off_abs_mean_a": diode_gate_off_mean,
        "diode_gate_off_to_on_current_ratio": diode_off_to_on_ratio,
        "capacitor_current_gate_on_mean_a": cap_gate_on_mean,
        "capacitor_current_gate_off_mean_a": cap_gate_off_mean,
        "capacitor_plus_load_gate_on_relative_error": cap_gate_on_plus_load_rel,
        "capacitor_current_abs_mean_a": cap_abs_mean,
        "capacitor_to_diode_minus_load_correlation": corr,
        "capacitor_to_diode_minus_load_gain": gain,
        "kcl_abs_mean_a": kcl_abs_mean,
        "kcl_relative_to_output_current": kcl_rel,
        "expected": "boost output diode should be cut off while the switch is on, and output capacitor current should satisfy I(Cout) ~= I(diode)-I(load) at the output node",
    }


def _boost_output_cap_transient_discharge_state_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    out: str,
    control_node: str,
) -> dict[str, Any]:
    name = "boost_output_cap_transient_discharge_state"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed current orientation and load-current samples are required for transient output-capacitor state reading",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    diode = next((
        item for item in components
        if item.get("kind") == "diode"
        and len(item.get("nodes", [])) >= 2
        and out in [str(node) for node in item.get("nodes", [])[:2]]
    ), {})
    cap = next((
        item for item in components
        if item.get("kind") == "capacitor"
        and len(item.get("nodes", [])) >= 2
        and out in [str(node) for node in item.get("nodes", [])[:2]]
        and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
    ), {})
    load = next((
        item for item in components
        if item.get("kind") == "resistor"
        and len(item.get("nodes", [])) >= 2
        and out in [str(node) for node in item.get("nodes", [])[:2]]
        and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
    ), {})
    diode_name = str(diode.get("name", ""))
    cap_name = str(cap.get("name", ""))
    load_name = str(load.get("name", ""))
    if not diode_name or not cap_name or not load_name:
        return {"name": name, "ok": False, "reason": "missing boost diode, output capacitor, or output load"}

    diode_trace = _trace(waveform, f"I({diode_name})")
    cap_trace = _trace(waveform, f"I({cap_name})")
    load_trace = _trace(waveform, f"I({load_name})")
    gate_trace = _trace_for_node(waveform, control_node) if control_node else None
    vout_trace = _trace_for_node(waveform, out)
    if diode_trace is None or cap_trace is None or gate_trace is None or vout_trace is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing I({diode_name}), I({cap_name}), V({control_node}), or V({out})",
        }

    diode_current_raw = np.real(np.asarray(diode_trace)).astype(float)
    cap_current_raw = np.real(np.asarray(cap_trace)).astype(float)
    gate = np.real(np.asarray(gate_trace)).astype(float)
    vout = np.real(np.asarray(vout_trace)).astype(float)
    x_axis = waveform.get("x")
    n = min(diode_current_raw.size, cap_current_raw.size, gate.size, vout.size)
    if x_axis is not None:
        time = np.asarray(x_axis, dtype=float)
        n = min(n, time.size)
    else:
        time = None
    if load_trace is not None:
        load_raw = np.real(np.asarray(load_trace)).astype(float)
        n = min(n, load_raw.size)
    else:
        resistance = load.get("numeric_value")
        if resistance is None:
            resistance = _parse_numeric_value(str(load.get("value", "")))
        if resistance is None or float(resistance) <= 0.0:
            return {"name": name, "ok": False, "reason": "missing output load current estimate"}
        load_raw = None

    if n < 32:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    diode_current_raw = diode_current_raw[:n]
    cap_current_raw = cap_current_raw[:n]
    gate = gate[:n]
    vout = vout[:n]
    if time is not None:
        time = time[:n]
    if load_raw is not None:
        load_raw = load_raw[:n]

    finite = (
        np.isfinite(diode_current_raw)
        & np.isfinite(cap_current_raw)
        & np.isfinite(gate)
        & np.isfinite(vout)
    )
    if time is not None:
        finite = finite & np.isfinite(time)
    if load_raw is not None:
        finite = finite & np.isfinite(load_raw)
    diode_current_raw = diode_current_raw[finite]
    cap_current_raw = cap_current_raw[finite]
    gate = gate[finite]
    vout = vout[finite]
    if time is not None:
        time = time[finite]
    if load_raw is not None:
        load_raw = load_raw[finite]
    if diode_current_raw.size < 32:
        return {"name": name, "ok": False, "reason": "too few finite transient samples"}

    if time is not None and time.size == diode_current_raw.size and time.size >= 32:
        tail_start = float(time[0]) + 0.80 * (float(time[-1]) - float(time[0]))
        tail_mask = time >= tail_start
    else:
        tail_mask = np.zeros(diode_current_raw.size, dtype=bool)
        tail_mask[int(0.80 * diode_current_raw.size):] = True
    if int(np.count_nonzero(tail_mask)) < 16:
        tail_mask = np.ones(diode_current_raw.size, dtype=bool)

    diode_current_raw = diode_current_raw[tail_mask]
    cap_current_raw = cap_current_raw[tail_mask]
    gate = gate[tail_mask]
    vout = vout[tail_mask]
    if time is not None:
        time = time[tail_mask]
    if load_raw is not None:
        load_raw = load_raw[tail_mask]

    diode_nodes = [str(node) for node in diode.get("nodes", [])[:2]]
    diode_into_output = diode_current_raw if len(diode_nodes) >= 2 and diode_nodes[1] == out else -diode_current_raw
    cap_nodes = [str(node) for node in cap.get("nodes", [])[:2]]
    cap_current_from_output = cap_current_raw if cap_nodes and cap_nodes[0] == out else -cap_current_raw
    if load_raw is not None:
        load_nodes = [str(node) for node in load.get("nodes", [])[:2]]
        load_current = load_raw if load_nodes and load_nodes[0] == out else -load_raw
    else:
        load_current = vout / float(resistance)

    m = min(diode_into_output.size, cap_current_from_output.size, load_current.size, gate.size, vout.size)
    if m < 16:
        return {"name": name, "ok": False, "reason": "too few boost output-capacitor samples"}
    diode_into_output = diode_into_output[:m]
    cap_current_from_output = cap_current_from_output[:m]
    load_current = load_current[:m]
    gate = gate[:m]
    vout = vout[:m]
    finite2 = (
        np.isfinite(diode_into_output)
        & np.isfinite(cap_current_from_output)
        & np.isfinite(load_current)
        & np.isfinite(gate)
        & np.isfinite(vout)
    )
    diode_into_output = diode_into_output[finite2]
    cap_current_from_output = cap_current_from_output[finite2]
    load_current = load_current[finite2]
    gate = gate[finite2]
    vout = vout[finite2]
    if diode_into_output.size < 16:
        return {"name": name, "ok": False, "reason": "too few finite boost output-capacitor samples"}

    gate_lo = float(np.nanpercentile(gate, 5.0))
    gate_hi = float(np.nanpercentile(gate, 95.0))
    if abs(gate_hi - gate_lo) < 1e-9:
        return {"name": name, "ok": False, "reason": "gate trace does not switch"}
    gate_on = gate > 0.5 * (gate_lo + gate_hi)
    if int(np.count_nonzero(gate_on)) < 4 or int(np.count_nonzero(~gate_on)) < 4:
        return {"name": name, "ok": False, "reason": "too few gate on/off samples"}

    diode_scale = max(
        float(np.nanpercentile(np.abs(diode_into_output), 95.0)),
        float(np.nanmean(np.abs(diode_into_output))),
        1e-24,
    )
    diode_conducting = (~gate_on) & (diode_into_output > max(1e-9, 0.05 * diode_scale))
    if int(np.count_nonzero(diode_conducting)) < 4:
        return {"name": name, "ok": False, "reason": "too few diode-conduction samples"}

    gate_on_load_abs_mean = float(np.nanmean(np.abs(load_current[gate_on])))
    gate_on_diode_abs_mean = float(np.nanmean(np.abs(diode_into_output[gate_on])))
    gate_on_diode_to_load_ratio = gate_on_diode_abs_mean / max(gate_on_load_abs_mean, 1e-24)
    gate_on_cap_plus_load_rel = float(
        np.nanmean(np.abs(cap_current_from_output[gate_on] + load_current[gate_on]))
        / max(gate_on_load_abs_mean, 1e-24)
    )
    gate_on_cap_negative_fraction = float(np.nanmean(cap_current_from_output[gate_on] < 0.0))

    residual = diode_into_output[diode_conducting] - load_current[diode_conducting]
    cap_diode_cond = cap_current_from_output[diode_conducting]
    kcl_error = cap_diode_cond - residual
    diode_cond_kcl_rel = float(
        np.nanmean(np.abs(kcl_error))
        / max(float(np.nanmean(np.abs(residual))), float(np.nanmean(np.abs(cap_diode_cond))), 1e-24)
    )
    diode_cond_diode_mean = float(np.nanmean(diode_into_output[diode_conducting]))
    diode_cond_load_mean = float(np.nanmean(load_current[diode_conducting]))
    diode_cond_diode_to_load_ratio = diode_cond_diode_mean / max(diode_cond_load_mean, 1e-24)
    diode_cond_cap_negative_fraction = float(np.nanmean(cap_diode_cond < 0.0))
    diode_cond_cap_positive_fraction = float(np.nanmean(cap_diode_cond > 0.0))

    if diode_cond_diode_to_load_ratio < 0.95:
        cap_state = "net_discharge"
        cap_state_fraction = diode_cond_cap_negative_fraction
    elif diode_cond_diode_to_load_ratio > 1.05:
        cap_state = "net_charge"
        cap_state_fraction = diode_cond_cap_positive_fraction
    else:
        cap_state = "near_balance"
        load_scale = max(float(np.nanmean(np.abs(load_current[diode_conducting]))), 1e-24)
        cap_state_fraction = float(np.nanmean(np.abs(cap_diode_cond) <= 0.15 * load_scale))

    tail_cap_current_mean = float(np.nanmean(cap_current_from_output))
    tail_vout_delta = float(vout[-1] - vout[0]) if vout.size >= 2 else 0.0
    if abs(tail_cap_current_mean) <= 1e-9 or abs(tail_vout_delta) <= 1e-9:
        tail_sign_ok = True
    elif tail_cap_current_mean < 0.0:
        tail_sign_ok = tail_vout_delta < 0.0
    else:
        tail_sign_ok = tail_vout_delta > 0.0

    ok = (
        gate_on_load_abs_mean > 1e-4
        and gate_on_diode_to_load_ratio <= 0.05
        and gate_on_cap_plus_load_rel <= 0.15
        and gate_on_cap_negative_fraction >= 0.95
        and diode_cond_diode_mean > 1e-4
        and diode_cond_kcl_rel <= 0.12
        and cap_state_fraction >= 0.90
        and tail_sign_ok
    )
    return {
        "name": name,
        "ok": ok,
        "diode_current_trace": f"I({diode_name})",
        "output_capacitor_current_trace": f"I({cap_name})",
        "output_load_current_trace": f"I({load_name})",
        "gate_trace": f"V({control_node})",
        "gate_on_diode_to_load_current_ratio": gate_on_diode_to_load_ratio,
        "gate_on_capacitor_plus_load_relative_error": gate_on_cap_plus_load_rel,
        "gate_on_capacitor_negative_fraction": gate_on_cap_negative_fraction,
        "diode_conduction_sample_count": int(np.count_nonzero(diode_conducting)),
        "diode_conduction_diode_to_load_mean_ratio": diode_cond_diode_to_load_ratio,
        "diode_conduction_kcl_relative_error": diode_cond_kcl_rel,
        "diode_conduction_capacitor_state": cap_state,
        "diode_conduction_capacitor_state_fraction": cap_state_fraction,
        "diode_conduction_capacitor_negative_fraction": diode_cond_cap_negative_fraction,
        "diode_conduction_capacitor_positive_fraction": diode_cond_cap_positive_fraction,
        "tail_capacitor_current_mean_a": tail_cap_current_mean,
        "tail_vout_delta_v": tail_vout_delta,
        "expected": "during boost startup or open-loop settling, diode conduction does not by itself mean the output capacitor is charging; compare I(diode) with I(load), so I(Cout) follows I(diode)-I(load) and can remain a net discharge current",
    }


def _boost_diode_offtime_decay_pulse_shape_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    out: str,
    control_node: str,
    inductor_name: str,
) -> dict[str, Any]:
    name = "boost_diode_offtime_decay_pulse_shape"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed time, diode current, and inductor current samples are required for off-time pulse-shape reading",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    diode = next((
        item for item in components
        if item.get("kind") == "diode"
        and len(item.get("nodes", [])) >= 2
        and out in [str(node) for node in item.get("nodes", [])[:2]]
    ), {})
    inductor = next((
        item for item in components
        if item.get("kind") == "inductor"
        and str(item.get("name", "")).lower() == inductor_name.lower()
    ), {})
    diode_name = str(diode.get("name", ""))
    if not diode_name or not inductor_name or not inductor:
        return {"name": name, "ok": False, "reason": "missing boost diode or inductor"}

    time_raw = waveform.get("x")
    diode_trace = _trace(waveform, f"I({diode_name})")
    inductor_trace = _trace(waveform, f"I({inductor_name})")
    gate_trace = _trace_for_node(waveform, control_node) if control_node else None
    if time_raw is None or diode_trace is None or inductor_trace is None or gate_trace is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing time axis, I({diode_name}), I({inductor_name}), or V({control_node})",
        }

    time = np.asarray(time_raw, dtype=float)
    diode_current_raw = np.real(np.asarray(diode_trace)).astype(float)
    inductor_current_raw = np.real(np.asarray(inductor_trace)).astype(float)
    gate = np.real(np.asarray(gate_trace)).astype(float)
    n = min(time.size, diode_current_raw.size, inductor_current_raw.size, gate.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    time = time[:n]
    diode_current_raw = diode_current_raw[:n]
    inductor_current_raw = inductor_current_raw[:n]
    gate = gate[:n]
    finite = np.isfinite(time) & np.isfinite(diode_current_raw) & np.isfinite(inductor_current_raw) & np.isfinite(gate)
    time = time[finite]
    diode_current_raw = diode_current_raw[finite]
    inductor_current_raw = inductor_current_raw[finite]
    gate = gate[finite]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite transient samples"}

    tail_start = float(time[0]) + 0.80 * (float(time[-1]) - float(time[0]))
    tail_mask = time >= tail_start
    if int(np.count_nonzero(tail_mask)) < 32:
        tail_mask = np.ones(time.size, dtype=bool)
    time = time[tail_mask]
    diode_current_raw = diode_current_raw[tail_mask]
    inductor_current_raw = inductor_current_raw[tail_mask]
    gate = gate[tail_mask]

    diode_nodes = [str(node) for node in diode.get("nodes", [])[:2]]
    diode_anode = diode_nodes[0] if diode_nodes else ""
    diode_into_output = diode_current_raw if len(diode_nodes) >= 2 and diode_nodes[1] == out else -diode_current_raw
    inductor_nodes = [str(node) for node in inductor.get("nodes", [])[:2]]
    if len(inductor_nodes) >= 2 and inductor_nodes[1] == diode_anode:
        inductor_toward_diode = inductor_current_raw
    elif len(inductor_nodes) >= 1 and inductor_nodes[0] == diode_anode:
        inductor_toward_diode = -inductor_current_raw
    else:
        return {"name": name, "ok": False, "reason": "inductor is not connected to boost diode anode"}

    gate_lo = float(np.nanpercentile(gate, 5.0))
    gate_hi = float(np.nanpercentile(gate, 95.0))
    if abs(gate_hi - gate_lo) < 1e-9:
        return {"name": name, "ok": False, "reason": "gate trace does not switch"}
    gate_on = gate > 0.5 * (gate_lo + gate_hi)
    diode_scale = max(
        float(np.nanpercentile(np.abs(diode_into_output), 95.0)),
        float(np.nanmean(np.abs(diode_into_output))),
        1e-24,
    )
    conducting = (~gate_on) & (diode_into_output > max(1e-9, 0.05 * diode_scale))
    indices = np.flatnonzero(conducting)
    if indices.size < 16:
        return {"name": name, "ok": False, "reason": "too few boost diode conduction samples"}

    raw_segments: list[tuple[int, int]] = []
    start = int(indices[0])
    previous = int(indices[0])
    for current_index in indices[1:]:
        current = int(current_index)
        if current == previous + 1:
            previous = current
            continue
        raw_segments.append((start, previous))
        start = current
        previous = current
    raw_segments.append((start, previous))

    slopes: list[float] = []
    end_to_start_ratios: list[float] = []
    monotonic_fractions: list[float] = []
    correlations: list[float] = []
    gains: list[float] = []
    usable_segments = 0
    for start, stop in raw_segments:
        if stop - start + 1 < 5:
            continue
        segment_time = time[start:stop + 1] - time[start]
        segment_diode = diode_into_output[start:stop + 1]
        segment_inductor = inductor_toward_diode[start:stop + 1]
        if segment_time.size < 5 or float(segment_time[-1]) <= 0.0:
            continue
        coeff = np.polyfit(segment_time, segment_diode, 1)
        head = max(1, int(segment_diode.size // 5))
        tail = max(1, int(segment_diode.size // 5))
        start_mean = float(np.nanmean(segment_diode[:head]))
        end_mean = float(np.nanmean(segment_diode[-tail:]))
        if start_mean <= 1e-12:
            continue
        slopes.append(float(coeff[0]))
        end_to_start_ratios.append(end_mean / start_mean)
        tolerance = max(1e-9, 0.02 * float(np.nanmax(np.abs(segment_diode))))
        monotonic_fractions.append(float(np.nanmean(np.diff(segment_diode) <= tolerance)))
        corr = _correlation(segment_diode, segment_inductor)
        if corr is not None:
            correlations.append(float(corr))
        gains.append(float(np.dot(segment_inductor, segment_diode) / max(np.dot(segment_inductor, segment_inductor), 1e-24)))
        usable_segments += 1

    if usable_segments < 6:
        return {"name": name, "ok": False, "reason": "too few usable boost diode decay pulses"}

    slopes_array = np.asarray(slopes, dtype=float)
    ratios_array = np.asarray(end_to_start_ratios, dtype=float)
    monotonic_array = np.asarray(monotonic_fractions, dtype=float)
    gains_array = np.asarray(gains, dtype=float)
    corr_median = float(np.nanmedian(correlations)) if correlations else None
    negative_slope_fraction = float(np.nanmean(slopes_array < 0.0))
    slope_p95 = float(np.nanpercentile(slopes_array, 95.0))
    end_to_start_ratio_p05 = float(np.nanpercentile(ratios_array, 5.0))
    end_to_start_ratio_p95 = float(np.nanpercentile(ratios_array, 95.0))
    monotonic_fraction_p05 = float(np.nanpercentile(monotonic_array, 5.0))
    gain_median = float(np.nanmedian(gains_array))
    common_ok = (
        usable_segments >= 6
        and negative_slope_fraction >= 0.95
        and slope_p95 < 0.0
        and monotonic_fraction_p05 >= 0.90
        and corr_median is not None
        and corr_median >= 0.98
        and 0.85 <= gain_median <= 1.15
    )
    dcm_decay_to_zero = end_to_start_ratio_p95 <= 0.35
    ccm_continuous_decay = end_to_start_ratio_p05 >= 0.60
    conduction_mode = "dcm_decay_to_near_zero" if dcm_decay_to_zero else "ccm_continuous_offtime_decay"
    ok = common_ok and (dcm_decay_to_zero or ccm_continuous_decay)
    return {
        "name": name,
        "ok": ok,
        "diode_current_trace": f"I({diode_name})",
        "inductor_current_trace": f"I({inductor_name})",
        "gate_trace": f"V({control_node})",
        "diode_conduction_pulse_count": int(usable_segments),
        "negative_slope_fraction": negative_slope_fraction,
        "diode_current_slope_p95_a_per_s": slope_p95,
        "diode_current_end_to_start_ratio_p05": end_to_start_ratio_p05,
        "diode_current_end_to_start_ratio_p95": end_to_start_ratio_p95,
        "boost_conduction_mode_inferred": conduction_mode,
        "diode_current_monotonic_nonincreasing_fraction_p05": monotonic_fraction_p05,
        "diode_to_inductor_current_correlation_median": corr_median,
        "inductor_to_diode_current_gain_median": gain_median,
        "expected": "in a boost converter off-time interval, the output diode current should be the inductor energy-release current; DCM decays to near zero, while CCM stays positive but still decays and matches I(L)",
    }


def _boost_discontinuous_idle_interval_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    out: str,
    control_node: str,
    inductor_name: str,
) -> dict[str, Any]:
    name = "boost_discontinuous_idle_interval"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed current samples are required for boost DCM idle-interval reading",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    diode = next((
        item for item in components
        if item.get("kind") == "diode"
        and len(item.get("nodes", [])) >= 2
        and out in [str(node) for node in item.get("nodes", [])[:2]]
    ), {})
    inductor = next((
        item for item in components
        if item.get("kind") == "inductor"
        and str(item.get("name", "")).lower() == inductor_name.lower()
    ), {})
    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    diode_name = str(diode.get("name", ""))
    switch_name = str(switch.get("name", ""))
    if not diode_name or not inductor_name or not inductor or not switch_name:
        return {"name": name, "ok": False, "reason": "missing boost diode, inductor, or controlled switch"}
    source = next(
        (
            item for item in components
            if item.get("kind") == "voltage_source"
            and str(item.get("name", "")).lower() != "vgate"
        ),
        {},
    )
    source_voltage = source.get("numeric_value")
    if source_voltage is None:
        source_voltage = _parse_numeric_value(str(source.get("value", "")))
    if source_voltage is None or float(source_voltage) <= 0.0:
        return {"name": name, "ok": False, "reason": "missing positive input source voltage"}

    time_raw = waveform.get("x")
    diode_trace = _trace(waveform, f"I({diode_name})")
    inductor_trace = _trace(waveform, f"I({inductor_name})")
    switch_trace = _trace(waveform, f"I({switch_name})")
    gate_trace = _trace_for_node(waveform, control_node) if control_node else None
    sw_trace = _trace_for_node(waveform, "sw")
    vout_trace = _trace_for_node(waveform, out)
    if (
        time_raw is None
        or diode_trace is None
        or inductor_trace is None
        or switch_trace is None
        or gate_trace is None
        or sw_trace is None
        or vout_trace is None
    ):
        return {
            "name": name,
            "ok": False,
            "reason": f"missing time axis, I({diode_name}), I({inductor_name}), I({switch_name}), V(sw), V({out}), or V({control_node})",
        }

    time = np.asarray(time_raw, dtype=float)
    diode_current_raw = np.real(np.asarray(diode_trace)).astype(float)
    inductor_current_raw = np.real(np.asarray(inductor_trace)).astype(float)
    switch_current = np.real(np.asarray(switch_trace)).astype(float)
    gate = np.real(np.asarray(gate_trace)).astype(float)
    sw = np.real(np.asarray(sw_trace)).astype(float)
    vout = np.real(np.asarray(vout_trace)).astype(float)
    n = min(time.size, diode_current_raw.size, inductor_current_raw.size, switch_current.size, gate.size, sw.size, vout.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    time = time[:n]
    diode_current_raw = diode_current_raw[:n]
    inductor_current_raw = inductor_current_raw[:n]
    switch_current = switch_current[:n]
    gate = gate[:n]
    sw = sw[:n]
    vout = vout[:n]
    finite = (
        np.isfinite(time)
        & np.isfinite(diode_current_raw)
        & np.isfinite(inductor_current_raw)
        & np.isfinite(switch_current)
        & np.isfinite(gate)
        & np.isfinite(sw)
        & np.isfinite(vout)
    )
    time = time[finite]
    diode_current_raw = diode_current_raw[finite]
    inductor_current_raw = inductor_current_raw[finite]
    switch_current = switch_current[finite]
    gate = gate[finite]
    sw = sw[finite]
    vout = vout[finite]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite transient samples"}

    tail_start = float(time[0]) + 0.80 * (float(time[-1]) - float(time[0]))
    tail_mask = time >= tail_start
    if int(np.count_nonzero(tail_mask)) < 32:
        tail_mask = np.ones(time.size, dtype=bool)
    time = time[tail_mask]
    diode_current_raw = diode_current_raw[tail_mask]
    inductor_current_raw = inductor_current_raw[tail_mask]
    switch_current = switch_current[tail_mask]
    gate = gate[tail_mask]
    sw = sw[tail_mask]
    vout = vout[tail_mask]

    diode_nodes = [str(node) for node in diode.get("nodes", [])[:2]]
    diode_anode = diode_nodes[0] if diode_nodes else ""
    diode_into_output = diode_current_raw if len(diode_nodes) >= 2 and diode_nodes[1] == out else -diode_current_raw
    inductor_nodes = [str(node) for node in inductor.get("nodes", [])[:2]]
    if len(inductor_nodes) >= 2 and inductor_nodes[1] == diode_anode:
        inductor_toward_diode = inductor_current_raw
    elif len(inductor_nodes) >= 1 and inductor_nodes[0] == diode_anode:
        inductor_toward_diode = -inductor_current_raw
    else:
        return {"name": name, "ok": False, "reason": "inductor is not connected to boost diode anode"}

    gate_lo = float(np.nanpercentile(gate, 5.0))
    gate_hi = float(np.nanpercentile(gate, 95.0))
    if abs(gate_hi - gate_lo) < 1e-9:
        return {"name": name, "ok": False, "reason": "gate trace does not switch"}
    gate_on = gate > 0.5 * (gate_lo + gate_hi)
    gate_off = ~gate_on
    diode_scale = max(
        float(np.nanpercentile(np.abs(diode_into_output), 95.0)),
        float(np.nanmean(np.abs(diode_into_output))),
        1e-24,
    )
    inductor_scale = max(
        float(np.nanpercentile(np.abs(inductor_toward_diode), 95.0)),
        float(np.nanmean(np.abs(inductor_toward_diode))),
        1e-24,
    )
    switch_scale = max(
        float(np.nanpercentile(np.abs(switch_current), 95.0)),
        float(np.nanmean(np.abs(switch_current))),
        1e-24,
    )
    diode_threshold = max(1e-9, 0.05 * diode_scale)
    inductor_threshold = max(1e-9, 0.05 * inductor_scale)
    switch_threshold = max(1e-9, 0.05 * switch_scale)
    diode_conducting = gate_off & (diode_into_output > diode_threshold)
    idle = (
        gate_off
        & (np.abs(diode_into_output) <= diode_threshold)
        & (np.abs(inductor_toward_diode) <= inductor_threshold)
        & (np.abs(switch_current) <= switch_threshold)
    )

    indices = np.flatnonzero(gate_off)
    if indices.size < 16:
        return {"name": name, "ok": False, "reason": "too few boost off-time samples"}
    off_segments: list[tuple[int, int]] = []
    start = int(indices[0])
    previous = int(indices[0])
    for current_index in indices[1:]:
        current = int(current_index)
        if current == previous + 1:
            previous = current
            continue
        off_segments.append((start, previous))
        start = current
        previous = current
    off_segments.append((start, previous))

    idle_fractions: list[float] = []
    idle_after_flags: list[bool] = []
    idle_diode_ratios: list[float] = []
    idle_inductor_ratios: list[float] = []
    idle_switch_ratios: list[float] = []
    usable_segments = 0
    for start, stop in off_segments:
        if stop - start + 1 < 4:
            continue
        local = np.arange(start, stop + 1)
        local_conducting = local[diode_conducting[start:stop + 1]]
        local_idle = local[idle[start:stop + 1]]
        if local_conducting.size < 2 or local_idle.size < 1:
            continue
        usable_segments += 1
        idle_fractions.append(float(local_idle.size / local.size))
        idle_after_flags.append(bool(local_idle[0] > local_conducting[-1]))
        idle_diode_ratios.append(float(np.nanmean(np.abs(diode_into_output[local_idle])) / diode_scale))
        idle_inductor_ratios.append(float(np.nanmean(np.abs(inductor_toward_diode[local_idle])) / inductor_scale))
        idle_switch_ratios.append(float(np.nanmean(np.abs(switch_current[local_idle])) / switch_scale))

    if usable_segments < 3:
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "no stable DCM idle interval observed; boost may be operating in continuous conduction",
            "off_interval_count": int(len(off_segments)),
            "diode_conduction_sample_count": int(np.count_nonzero(diode_conducting)),
            "idle_sample_count": int(np.count_nonzero(idle)),
        }

    idle_fraction_p05 = float(np.nanpercentile(np.asarray(idle_fractions), 5.0))
    idle_after_fraction = float(np.nanmean(np.asarray(idle_after_flags, dtype=float)))
    idle_diode_ratio_p95 = float(np.nanpercentile(np.asarray(idle_diode_ratios), 95.0))
    idle_inductor_ratio_p95 = float(np.nanpercentile(np.asarray(idle_inductor_ratios), 95.0))
    idle_switch_ratio_p95 = float(np.nanpercentile(np.asarray(idle_switch_ratios), 95.0))
    idle_sw = sw[idle]
    idle_vout = vout[idle]
    vin = float(source_voltage)
    idle_sw_median = float(np.nanmedian(idle_sw))
    idle_sw_to_input_ratio_median = float(np.nanmedian(idle_sw / max(vin, 1e-30)))
    idle_sw_to_vout_ratio_median = float(np.nanmedian(idle_sw / np.maximum(np.abs(idle_vout), 1e-30)))
    ok = (
        usable_segments >= 6
        and idle_after_fraction >= 0.95
        and idle_fraction_p05 >= 0.05
        and idle_diode_ratio_p95 <= 0.08
        and idle_inductor_ratio_p95 <= 0.08
        and idle_switch_ratio_p95 <= 0.08
        and 0.85 <= idle_sw_to_input_ratio_median <= 1.20
        and idle_sw_to_vout_ratio_median <= 0.85
    )
    return {
        "name": name,
        "ok": ok,
        "diode_current_trace": f"I({diode_name})",
        "inductor_current_trace": f"I({inductor_name})",
        "switch_current_trace": f"I({switch_name})",
        "gate_trace": f"V({control_node})",
        "switch_node_trace": "V(sw)",
        "input_voltage_v": vin,
        "off_interval_count": int(len(off_segments)),
        "dcm_idle_interval_count": int(usable_segments),
        "idle_after_diode_conduction_fraction": idle_after_fraction,
        "idle_fraction_p05": idle_fraction_p05,
        "idle_diode_current_to_tail_scale_p95": idle_diode_ratio_p95,
        "idle_inductor_current_to_tail_scale_p95": idle_inductor_ratio_p95,
        "idle_switch_current_to_tail_scale_p95": idle_switch_ratio_p95,
        "idle_switch_node_median_v": idle_sw_median,
        "idle_switch_node_to_input_ratio_median": idle_sw_to_input_ratio_median,
        "idle_switch_node_to_vout_ratio_median": idle_sw_to_vout_ratio_median,
        "diode_conduction_sample_count": int(np.count_nonzero(diode_conducting)),
        "idle_sample_count": int(np.count_nonzero(idle)),
        "expected": "when a boost converter enters discontinuous conduction, each gate-off interval can split into diode energy-transfer followed by an idle interval with switch, diode, and inductor current near zero and the switch node no longer clamped to the output",
    }


def _boost_dcm_inductor_reset_sequence_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    out: str,
    control_node: str,
    inductor_name: str,
) -> dict[str, Any]:
    name = "boost_dcm_inductor_reset_sequence"
    if waveform.get("source") == "waveform_json":
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "RAW-backed current samples are required for boost DCM reset-sequence reading",
        }
    if _looks_like_frequency_axis(waveform):
        return {"name": name, "ok": False, "reason": "transient time-axis waveform required"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": name, "ok": False, "reason": f"numpy unavailable: {exc}"}

    diode = next((
        item for item in components
        if item.get("kind") == "diode"
        and len(item.get("nodes", [])) >= 2
        and out in [str(node) for node in item.get("nodes", [])[:2]]
    ), {})
    inductor = next((
        item for item in components
        if item.get("kind") == "inductor"
        and str(item.get("name", "")).lower() == inductor_name.lower()
    ), {})
    switch = next((item for item in components if item.get("kind") == "voltage_controlled_switch"), {})
    diode_name = str(diode.get("name", ""))
    switch_name = str(switch.get("name", ""))
    if not diode_name or not inductor_name or not inductor or not switch_name:
        return {"name": name, "ok": False, "reason": "missing boost diode, inductor, or controlled switch"}

    time_raw = waveform.get("x")
    diode_trace = _trace(waveform, f"I({diode_name})")
    inductor_trace = _trace(waveform, f"I({inductor_name})")
    switch_trace = _trace(waveform, f"I({switch_name})")
    gate_trace = _trace_for_node(waveform, control_node) if control_node else None
    if time_raw is None or diode_trace is None or inductor_trace is None or switch_trace is None or gate_trace is None:
        return {
            "name": name,
            "ok": False,
            "reason": f"missing time axis, I({diode_name}), I({inductor_name}), I({switch_name}), or V({control_node})",
        }

    time = np.asarray(time_raw, dtype=float)
    diode_current_raw = np.real(np.asarray(diode_trace)).astype(float)
    inductor_current_raw = np.real(np.asarray(inductor_trace)).astype(float)
    switch_current = np.real(np.asarray(switch_trace)).astype(float)
    gate = np.real(np.asarray(gate_trace)).astype(float)
    n = min(time.size, diode_current_raw.size, inductor_current_raw.size, switch_current.size, gate.size)
    if n < 64:
        return {"name": name, "ok": False, "reason": "too few transient samples"}
    time = time[:n]
    diode_current_raw = diode_current_raw[:n]
    inductor_current_raw = inductor_current_raw[:n]
    switch_current = switch_current[:n]
    gate = gate[:n]
    finite = (
        np.isfinite(time)
        & np.isfinite(diode_current_raw)
        & np.isfinite(inductor_current_raw)
        & np.isfinite(switch_current)
        & np.isfinite(gate)
    )
    time = time[finite]
    diode_current_raw = diode_current_raw[finite]
    inductor_current_raw = inductor_current_raw[finite]
    switch_current = switch_current[finite]
    gate = gate[finite]
    if time.size < 64:
        return {"name": name, "ok": False, "reason": "too few finite transient samples"}

    tail_start = float(time[0]) + 0.80 * (float(time[-1]) - float(time[0]))
    tail_mask = time >= tail_start
    if int(np.count_nonzero(tail_mask)) < 32:
        tail_mask = np.ones(time.size, dtype=bool)
    time = time[tail_mask]
    diode_current_raw = diode_current_raw[tail_mask]
    inductor_current_raw = inductor_current_raw[tail_mask]
    switch_current = switch_current[tail_mask]
    gate = gate[tail_mask]

    diode_nodes = [str(node) for node in diode.get("nodes", [])[:2]]
    diode_anode = diode_nodes[0] if diode_nodes else ""
    diode_into_output = diode_current_raw if len(diode_nodes) >= 2 and diode_nodes[1] == out else -diode_current_raw
    inductor_nodes = [str(node) for node in inductor.get("nodes", [])[:2]]
    if len(inductor_nodes) >= 2 and inductor_nodes[1] == diode_anode:
        inductor_toward_diode = inductor_current_raw
    elif len(inductor_nodes) >= 1 and inductor_nodes[0] == diode_anode:
        inductor_toward_diode = -inductor_current_raw
    else:
        return {"name": name, "ok": False, "reason": "inductor is not connected to boost diode anode"}

    gate_lo = float(np.nanpercentile(gate, 5.0))
    gate_hi = float(np.nanpercentile(gate, 95.0))
    if abs(gate_hi - gate_lo) < 1e-9:
        return {"name": name, "ok": False, "reason": "gate trace does not switch"}
    gate_on = gate > 0.5 * (gate_lo + gate_hi)
    gate_off = ~gate_on
    diode_scale = max(
        float(np.nanpercentile(np.abs(diode_into_output), 95.0)),
        float(np.nanmean(np.abs(diode_into_output))),
        1e-24,
    )
    inductor_scale = max(
        float(np.nanpercentile(np.abs(inductor_toward_diode), 95.0)),
        float(np.nanmean(np.abs(inductor_toward_diode))),
        1e-24,
    )
    switch_scale = max(
        float(np.nanpercentile(np.abs(switch_current), 95.0)),
        float(np.nanmean(np.abs(switch_current))),
        1e-24,
    )
    diode_threshold = max(1e-9, 0.05 * diode_scale)
    inductor_threshold = max(1e-9, 0.05 * inductor_scale)
    switch_threshold = max(1e-9, 0.05 * switch_scale)
    diode_conducting = gate_off & (diode_into_output > diode_threshold)
    idle = (
        gate_off
        & (np.abs(diode_into_output) <= diode_threshold)
        & (np.abs(inductor_toward_diode) <= inductor_threshold)
        & (np.abs(switch_current) <= switch_threshold)
    )

    indices = np.flatnonzero(gate_on)
    if indices.size < 16:
        return {"name": name, "ok": False, "reason": "too few boost switch-on samples"}
    on_segments: list[tuple[int, int]] = []
    start = int(indices[0])
    previous = int(indices[0])
    for current_index in indices[1:]:
        current = int(current_index)
        if current == previous + 1:
            previous = current
            continue
        on_segments.append((start, previous))
        start = current
        previous = current
    on_segments.append((start, previous))

    prior_reset_ratios: list[float] = []
    post_reset_ratios: list[float] = []
    on_slope_values: list[float] = []
    on_peak_values: list[float] = []
    sequence_flags: list[bool] = []
    usable_segments = 0
    for start, stop in on_segments:
        if stop - start + 1 < 4:
            continue
        before_start = max(0, start - 10)
        after_stop = min(time.size, stop + 36)
        prior_idle = np.flatnonzero(idle[before_start:start]) + before_start
        following_diode = np.flatnonzero(diode_conducting[stop + 1:after_stop]) + (stop + 1)
        following_idle = np.flatnonzero(idle[stop + 1:after_stop]) + (stop + 1)
        if prior_idle.size < 1 or following_diode.size < 2 or following_idle.size < 1:
            continue
        segment_time = time[start:stop + 1] - time[start]
        segment_current = inductor_toward_diode[start:stop + 1]
        if segment_time.size < 4 or float(segment_time[-1]) <= 0.0:
            continue
        peak_current = float(np.nanmax(segment_current))
        if peak_current <= max(inductor_threshold, 1e-9):
            continue
        coeff = np.polyfit(segment_time, segment_current, 1)
        usable_segments += 1
        prior_reset_ratios.append(float(np.nanmean(np.abs(inductor_toward_diode[prior_idle])) / peak_current))
        post_reset_ratios.append(float(np.nanmean(np.abs(inductor_toward_diode[following_idle])) / peak_current))
        on_slope_values.append(float(coeff[0]))
        on_peak_values.append(peak_current)
        sequence_flags.append(bool(prior_idle[-1] < start < stop < following_diode[0] < following_idle[-1]))

    if usable_segments < 3:
        return {
            "name": name,
            "ok": True,
            "skipped": True,
            "reason": "no stable DCM reset sequence observed; boost may be operating in continuous conduction",
            "on_interval_count": int(len(on_segments)),
            "idle_sample_count": int(np.count_nonzero(idle)),
            "diode_conduction_sample_count": int(np.count_nonzero(diode_conducting)),
        }

    prior_reset_ratio_p95 = float(np.nanpercentile(np.asarray(prior_reset_ratios), 95.0))
    post_reset_ratio_p95 = float(np.nanpercentile(np.asarray(post_reset_ratios), 95.0))
    on_slope_p05 = float(np.nanpercentile(np.asarray(on_slope_values), 5.0))
    on_peak_p05 = float(np.nanpercentile(np.asarray(on_peak_values), 5.0))
    sequence_fraction = float(np.nanmean(np.asarray(sequence_flags, dtype=float)))
    ok = (
        usable_segments >= 6
        and sequence_fraction >= 0.95
        and prior_reset_ratio_p95 <= 0.05
        and post_reset_ratio_p95 <= 0.06
        and on_slope_p05 > 0.0
        and on_peak_p05 >= 0.10 * inductor_scale
    )
    return {
        "name": name,
        "ok": ok,
        "inductor_current_trace": f"I({inductor_name})",
        "diode_current_trace": f"I({diode_name})",
        "switch_current_trace": f"I({switch_name})",
        "gate_trace": f"V({control_node})",
        "dcm_cycle_count": int(usable_segments),
        "state_sequence_fraction": sequence_fraction,
        "prior_idle_inductor_to_on_peak_ratio_p95": prior_reset_ratio_p95,
        "post_idle_inductor_to_on_peak_ratio_p95": post_reset_ratio_p95,
        "switch_on_inductor_slope_p05_a_per_s": on_slope_p05,
        "switch_on_inductor_peak_p05_a": on_peak_p05,
        "expected": "in boost DCM, each cycle should reset inductor current near zero, ramp it during switch-on, transfer it through the diode, and return to near-zero idle current before the next cycle",
    }


def _buck_output_cap_current_share_check(
    components: list[dict[str, Any]],
    waveform: dict[str, Any],
    out: str,
    inductor_name: str,
) -> dict[str, Any]:
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "buck_output_cap_current_share", "ok": False, "reason": f"numpy unavailable: {exc}"}

    inductor = next((item for item in components if item.get("name") == inductor_name), {})
    cap = next((
        item for item in components
        if item.get("kind") == "capacitor"
        and len(item.get("nodes", [])) >= 2
        and out in [str(node) for node in item.get("nodes", [])[:2]]
        and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
    ), {})
    load = next((
        item for item in components
        if item.get("kind") == "resistor"
        and len(item.get("nodes", [])) >= 2
        and out in [str(node) for node in item.get("nodes", [])[:2]]
        and any(_is_ground(str(node)) for node in item.get("nodes", [])[:2])
    ), {})
    cap_name = str(cap.get("name", ""))
    if not cap_name:
        return {"name": "buck_output_cap_current_share", "ok": False, "reason": "missing output capacitor"}
    il_trace = _trace(waveform, f"I({inductor_name})")
    ic_trace = _trace(waveform, f"I({cap_name})")
    vout_trace = _trace_for_node(waveform, out)
    if il_trace is None or ic_trace is None or vout_trace is None:
        return {
            "name": "buck_output_cap_current_share",
            "ok": False,
            "reason": f"missing I({inductor_name}), I({cap_name}), or V({out})",
        }

    il = np.real(np.asarray(il_trace)).astype(float)
    ic_raw = np.real(np.asarray(ic_trace)).astype(float)
    vout = np.real(np.asarray(vout_trace)).astype(float)
    n = min(il.size, ic_raw.size, vout.size)
    if n < 32:
        return {"name": "buck_output_cap_current_share", "ok": False, "reason": "too few current samples"}
    il = il[:n]
    ic_raw = ic_raw[:n]
    vout = vout[:n]

    x_axis = waveform.get("x")
    if x_axis is not None:
        time = np.asarray(x_axis, dtype=float)[:n]
        finite = np.isfinite(il) & np.isfinite(ic_raw) & np.isfinite(vout) & np.isfinite(time)
    else:
        time = None
        finite = np.isfinite(il) & np.isfinite(ic_raw) & np.isfinite(vout)
    il = il[finite]
    ic_raw = ic_raw[finite]
    vout = vout[finite]
    if time is not None:
        time = time[finite]
    if il.size < 32:
        return {"name": "buck_output_cap_current_share", "ok": False, "reason": "too few finite current samples"}

    if time is not None and time.size == il.size and time.size >= 32:
        tail_start = float(time[0]) + 0.80 * (float(time[-1]) - float(time[0]))
        tail_mask = time >= tail_start
    else:
        tail_mask = np.zeros(il.size, dtype=bool)
        tail_mask[int(0.80 * il.size):] = True
    if int(np.count_nonzero(tail_mask)) < 16:
        tail_mask = np.ones(il.size, dtype=bool)

    il = il[tail_mask]
    ic_raw = ic_raw[tail_mask]
    vout = vout[tail_mask]

    inductor_nodes = [str(node) for node in inductor.get("nodes", [])[:2]]
    if len(inductor_nodes) >= 2 and inductor_nodes[1] == out:
        inductor_into_output = il
    elif len(inductor_nodes) >= 2 and inductor_nodes[0] == out:
        inductor_into_output = -il
    else:
        inductor_into_output = il

    cap_nodes = [str(node) for node in cap.get("nodes", [])[:2]]
    cap_out_current = ic_raw if cap_nodes and cap_nodes[0] == out else -ic_raw

    load_current = None
    load_name = str(load.get("name", ""))
    if load_name:
        load_trace = _trace(waveform, f"I({load_name})")
        if load_trace is not None:
            lr = np.real(np.asarray(load_trace)).astype(float)[:n]
            lr = lr[finite]
            lr = lr[tail_mask]
            load_nodes = [str(node) for node in load.get("nodes", [])[:2]]
            load_current = lr if load_nodes and load_nodes[0] == out else -lr
        elif load.get("numeric_value"):
            resistance = float(load.get("numeric_value"))
            if resistance > 0.0:
                load_current = vout / resistance
    if load_current is None:
        return {"name": "buck_output_cap_current_share", "ok": False, "reason": "missing output load current estimate"}

    m = min(inductor_into_output.size, cap_out_current.size, load_current.size)
    inductor_into_output = inductor_into_output[:m]
    cap_out_current = cap_out_current[:m]
    load_current = load_current[:m]
    residual = inductor_into_output - load_current
    finite2 = np.isfinite(inductor_into_output) & np.isfinite(cap_out_current) & np.isfinite(load_current) & np.isfinite(residual)
    inductor_into_output = inductor_into_output[finite2]
    cap_out_current = cap_out_current[finite2]
    load_current = load_current[finite2]
    residual = residual[finite2]
    if residual.size < 16:
        return {"name": "buck_output_cap_current_share", "ok": False, "reason": "too few output current-share samples"}

    residual_std = float(np.nanstd(residual))
    cap_std = float(np.nanstd(cap_out_current))
    corr = _correlation(residual, cap_out_current)
    gain = float(np.dot(residual, cap_out_current) / max(np.dot(residual, residual), 1e-24))
    load_mean = float(np.nanmean(load_current))
    inductor_mean = float(np.nanmean(inductor_into_output))
    cap_mean = float(np.nanmean(cap_out_current))
    cap_abs_mean = float(np.nanmean(np.abs(cap_out_current)))
    residual_abs_mean = float(np.nanmean(np.abs(residual)))
    kcl_error = cap_out_current - residual
    kcl_abs_mean = float(np.nanmean(np.abs(kcl_error)))
    kcl_rel = kcl_abs_mean / max(residual_abs_mean, cap_abs_mean, 1e-24)
    inductor_to_load_mean_ratio = inductor_mean / max(load_mean, 1e-24)
    cap_dc_fraction = abs(cap_mean) / max(cap_abs_mean, 1e-24)
    ok = (
        load_mean > 1e-4
        and residual_std > 1e-5
        and cap_std > 1e-5
        and corr is not None
        and corr >= 0.95
        and 0.85 <= gain <= 1.15
        and kcl_rel <= 0.10
        and 0.85 <= inductor_to_load_mean_ratio <= 1.15
        and cap_dc_fraction <= 0.20
    )
    return {
        "name": "buck_output_cap_current_share",
        "ok": ok,
        "inductor_current_trace": f"I({inductor_name})",
        "output_capacitor_current_trace": f"I({cap_name})",
        "output_load_current_trace": f"I({load_name})" if load_name else f"V({out})/Rload",
        "inductor_mean_into_output_a": inductor_mean,
        "load_current_mean_a": load_mean,
        "inductor_to_load_mean_ratio": inductor_to_load_mean_ratio,
        "capacitor_current_mean_a": cap_mean,
        "capacitor_current_abs_mean_a": cap_abs_mean,
        "capacitor_dc_fraction": cap_dc_fraction,
        "inductor_minus_load_current_abs_mean_a": residual_abs_mean,
        "capacitor_to_inductor_minus_load_correlation": corr,
        "capacitor_to_inductor_minus_load_gain": gain,
        "kcl_abs_mean_a": kcl_abs_mean,
        "kcl_relative_to_ripple_current": kcl_rel,
        "expected": "buck output capacitor current should be the ripple difference between inductor current entering the output node and load current, while average inductor current supplies the load",
    }


def _switch_node_check(
    sw: Any,
    x: Any = None,
    *,
    expected_high_fraction: float | None = None,
    expected_gate_duty: float | None = None,
    topology: str = "",
) -> dict[str, Any]:
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "switch_node_timing", "ok": False, "reason": f"numpy unavailable: {exc}"}
    arr = np.real(np.asarray(sw)).astype(float)
    time = np.asarray(x, dtype=float) if x is not None else None
    if time is not None and time.size >= arr.size:
        time = time[:arr.size]
        finite = np.isfinite(arr) & np.isfinite(time)
        time = time[finite]
        arr = arr[finite]
    else:
        arr = arr[np.isfinite(arr)]
        time = None
    if arr.size < 8:
        return {"name": "switch_node_timing", "ok": False, "reason": "too few points"}
    lo = float(np.nanpercentile(arr, 5.0))
    hi = float(np.nanpercentile(arr, 95.0))
    mid = 0.5 * (lo + hi)
    state = arr > mid
    edges = int(np.count_nonzero(state[1:] != state[:-1]))
    sample_high_fraction = float(np.nanmean(state))
    high_fraction = sample_high_fraction
    estimated_period = None
    if time is not None and time.size == arr.size and time.size >= 8:
        dt = np.diff(time)
        if dt.size and np.all(np.isfinite(dt)) and float(np.nanmax(dt)) > 0.0:
            positive = dt > 0.0
            if np.any(positive):
                high_duration = float(np.nansum(dt[positive] * state[:-1][positive]))
                total_duration = float(np.nansum(dt[positive]))
                if total_duration > 0.0:
                    high_fraction = high_duration / total_duration
        edge_indices = np.flatnonzero(state[1:] != state[:-1]) + 1
        if edge_indices.size >= 4:
            edge_times = time[edge_indices]
            rising_times = edge_times[state[edge_indices]]
            falling_times = edge_times[~state[edge_indices]]
            periods: list[float] = []
            if rising_times.size >= 2:
                periods.extend(float(v) for v in np.diff(rising_times) if v > 0.0)
            if falling_times.size >= 2:
                periods.extend(float(v) for v in np.diff(falling_times) if v > 0.0)
            if periods:
                estimated_period = float(np.nanmedian(np.asarray(periods, dtype=float)))
    pp = hi - lo
    high_fraction_error = (
        abs(high_fraction - expected_high_fraction)
        if expected_high_fraction is not None
        else None
    )
    if topology == "boost_converter" and expected_high_fraction is not None:
        # In DCM the boost switch node is high only during diode energy transfer,
        # not for the entire switch-off interval.
        high_fraction_error = max(0.0, high_fraction - expected_high_fraction)
        duty_ok = 0.02 < high_fraction <= min(0.98, expected_high_fraction + 0.08)
    else:
        duty_ok = high_fraction_error <= 0.08 if high_fraction_error is not None else (0.02 < high_fraction < 0.98)
    return {
        "name": "switch_node_timing",
        "ok": edges >= 2 and duty_ok and pp > 1e-3,
        "topology": topology,
        "edge_count": edges,
        "estimated_high_fraction_by_samples": sample_high_fraction,
        "estimated_high_fraction": high_fraction,
        "estimated_period_s": estimated_period,
        "expected_gate_duty_fraction": expected_gate_duty,
        "expected_switch_node_high_fraction": expected_high_fraction,
        "switch_node_high_fraction_abs_error": high_fraction_error,
        "robust_pp": pp,
        "expected": "switch node should toggle; buck high-state fraction is near D, while boost high-state fraction is bounded by off-time and may shrink in discontinuous conduction",
    }


def _switch_gate_timing_check(
    gate: Any,
    sw: Any,
    x: Any = None,
    *,
    expected_gate_duty: float | None = None,
    topology: str = "",
    control_node: str = "",
) -> dict[str, Any]:
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "switch_gate_timing", "ok": False, "reason": f"numpy unavailable: {exc}"}
    vg = np.real(np.asarray(gate)).astype(float)
    vsw = np.real(np.asarray(sw)).astype(float)
    n = min(vg.size, vsw.size)
    if n < 8:
        return {"name": "switch_gate_timing", "ok": False, "reason": "too few points"}
    vg = vg[:n]
    vsw = vsw[:n]
    time = np.asarray(x, dtype=float)[:n] if x is not None and np.asarray(x).size >= n else None
    finite = np.isfinite(vg) & np.isfinite(vsw)
    if time is not None:
        finite &= np.isfinite(time)
        time = time[finite]
    vg = vg[finite]
    vsw = vsw[finite]
    if vg.size < 8:
        return {"name": "switch_gate_timing", "ok": False, "reason": "too few finite points"}
    gate_lo = float(np.nanpercentile(vg, 5.0))
    gate_hi = float(np.nanpercentile(vg, 95.0))
    sw_lo = float(np.nanpercentile(vsw, 5.0))
    sw_hi = float(np.nanpercentile(vsw, 95.0))
    gate_mid = 0.5 * (gate_lo + gate_hi)
    sw_mid = 0.5 * (sw_lo + sw_hi)
    gate_on = vg > gate_mid
    sw_high = vsw > sw_mid
    if int(np.sum(gate_on)) < 4 or int(np.sum(~gate_on)) < 4:
        return {"name": "switch_gate_timing", "ok": False, "reason": "not enough gate high/low samples"}
    gate_duty = float(np.nanmean(gate_on))
    if time is not None and time.size == vg.size:
        dt = np.diff(time)
        positive = dt > 0.0
        total_duration = float(np.nansum(dt[positive])) if dt.size else 0.0
        if total_duration > 0.0:
            gate_duty = float(np.nansum(dt[positive] * gate_on[:-1][positive]) / total_duration)
    if topology == "boost_converter":
        expected_relation = "switch node low while gate is on"
        relation_fraction = float(np.nanmean(~sw_high[gate_on]))
    else:
        expected_relation = "switch node high while gate is on"
        relation_fraction = float(np.nanmean(sw_high[gate_on]))
    duty_error = abs(gate_duty - expected_gate_duty) if expected_gate_duty is not None else None
    duty_ok = duty_error <= 0.05 if duty_error is not None else 0.02 < gate_duty < 0.98
    ok = duty_ok and relation_fraction >= 0.80 and (sw_hi - sw_lo) > 1e-3
    return {
        "name": "switch_gate_timing",
        "ok": ok,
        "topology": topology,
        "gate_trace": f"V({control_node})" if control_node else "gate",
        "expected_gate_duty_fraction": expected_gate_duty,
        "measured_gate_duty_fraction": gate_duty,
        "gate_duty_abs_error": duty_error,
        "switch_node_relation_fraction": relation_fraction,
        "expected_switch_node_relation": expected_relation,
        "switch_node_robust_pp": sw_hi - sw_lo,
        "expected": "gate/control timing should match the parsed PULSE duty and the switch node should move in the topology-implied direction during gate-on time",
    }


def _triangular_current_check(il: Any, name: str) -> dict[str, Any]:
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "inductor_triangular_current", "ok": False, "reason": f"numpy unavailable: {exc}"}
    arr = np.real(np.asarray(il)).astype(float)
    arr = arr[np.isfinite(arr)]
    if arr.size < 8:
        return {"name": "inductor_triangular_current", "ok": False, "reason": "too few points"}
    diffs = np.diff(arr)
    tol = max((float(np.nanmax(arr) - np.nanmin(arr))) * 1e-4, 1e-12)
    signs = np.sign(diffs[np.abs(diffs) > tol])
    if signs.size < 4:
        changes = 0
    else:
        changes = int(np.count_nonzero(signs[1:] != signs[:-1]))
    pp = float(np.nanpercentile(arr, 95.0) - np.nanpercentile(arr, 5.0))
    return {
        "name": "inductor_triangular_current",
        "ok": changes >= 2 and pp > 1e-6,
        "trace": f"I({name})",
        "slope_sign_change_count": changes,
        "robust_pp": pp,
    }


def _tail_ripple_check(y: Any, trace_name: str) -> dict[str, Any]:
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "tail_ripple", "ok": False, "reason": f"numpy unavailable: {exc}"}
    arr = np.real(np.asarray(y)).astype(float)
    arr = arr[np.isfinite(arr)]
    if arr.size < 8:
        return {"name": "tail_ripple", "ok": False, "reason": "too few points"}
    tail = arr[int(0.8 * arr.size):]
    pp = float(np.nanpercentile(tail, 95.0) - np.nanpercentile(tail, 5.0))
    mean = float(np.nanmean(tail))
    ratio = pp / max(abs(mean), 1e-12)
    return {
        "name": "tail_ripple",
        "ok": ratio < 0.25,
        "trace": trace_name,
        "tail_pp_p05_p95": pp,
        "tail_mean": mean,
        "tail_pp_to_mean_ratio": ratio,
    }


def _rectifier_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    topology = str(explanation.get("recognized_topology", ""))
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    if y is None:
        return {"name": "rectifier_charge_discharge", "ok": False, "reason": f"missing V({out})"}
    base = _tail_ripple_check(y, f"V({out})") | {"name": "rectifier_charge_discharge"}
    if topology == "diode_rectifier":
        try:
            import numpy as np
        except Exception as exc:
            return base | {"ok": False, "reason": f"numpy unavailable for half-wave diode check: {exc}"}
        components = explanation.get("components", [])
        diode_name = ""
        diode_input_node = str(explanation.get("input_node", "") or "")
        reservoir_cap = ""
        for item in components:
            if item.get("kind") != "diode":
                continue
            nodes = item.get("nodes", [])
            if len(nodes) < 2:
                continue
            anode = str(nodes[0])
            cathode = str(nodes[1])
            if cathode == out:
                diode_name = str(item.get("name", ""))
                diode_input_node = diode_input_node or anode
                break
        for item in components:
            if item.get("kind") != "capacitor":
                continue
            nodes = [str(node) for node in item.get("nodes", [])]
            if len(nodes) >= 2 and out in nodes[:2] and any(_is_ground(node) for node in nodes[:2]):
                reservoir_cap = str(item.get("name", ""))
                break
        x = _trace_for_node(waveform, diode_input_node) if diode_input_node else None
        diode_current = _trace(waveform, f"I({diode_name})") if diode_name else None
        cap_current = _trace(waveform, f"I({reservoir_cap})") if reservoir_cap else None
        if x is None or diode_current is None or cap_current is None:
            return base | {
                "ok": False,
                "reason": f"missing half-wave rectifier current traces V({diode_input_node}), I({diode_name}), or I({reservoir_cap})",
            }
        xa = np.real(np.asarray(x)).astype(float)
        ya = np.real(np.asarray(y)).astype(float)
        ia = np.abs(np.real(np.asarray(diode_current)).astype(float))
        ca = np.real(np.asarray(cap_current)).astype(float)
        t_axis = waveform.get("x")
        ta = None
        if t_axis is not None and "freq" not in str(waveform.get("x_name", "time")).lower():
            ta = np.real(np.asarray(t_axis)).astype(float)
        n = min(xa.size, ya.size, ia.size, ca.size, ta.size if ta is not None else xa.size)
        xa = xa[:n]
        ya = ya[:n]
        ia = ia[:n]
        ca = ca[:n]
        if ta is not None:
            ta = ta[:n]
        finite = np.isfinite(xa) & np.isfinite(ya) & np.isfinite(ia) & np.isfinite(ca)
        if ta is not None:
            finite &= np.isfinite(ta)
        xa = xa[finite]
        ya = ya[finite]
        ia = ia[finite]
        ca = ca[finite]
        if ta is not None:
            ta = ta[finite]
        if xa.size < 32:
            return base | {"ok": False, "reason": "too few finite half-wave rectifier points"}
        tail_start = max(0, int(0.80 * xa.size))
        x_tail = xa[tail_start:]
        y_tail = ya[tail_start:]
        i_tail = ia[tail_start:]
        c_tail = ca[tail_start:]
        t_tail = ta[tail_start:] if ta is not None else None
        current_peak = float(np.nanmax(i_tail))
        current_peak_index = int(np.nanargmax(i_tail)) if i_tail.size else 0
        pulse_fraction = 1.0
        if current_peak > 0.0:
            pulse_fraction = float(np.nanmean(i_tail > 0.10 * current_peak))
        diode_on = i_tail > 0.10 * max(current_peak, 1e-24)
        diode_off = ~diode_on
        cap_current_on_mean = None
        cap_current_off_mean = None
        cap_current_on_peak_abs = None
        cap_current_off_peak_abs = None
        cap_current_at_diode_peak = None
        cap_charge_fraction_on = None
        cap_discharge_fraction_off = None
        cap_charge_to_discharge_ratio = None
        cap_charge_discharge_ok = False
        if int(np.count_nonzero(diode_on)) >= 3 and int(np.count_nonzero(diode_off)) >= 8:
            c_on = c_tail[diode_on]
            c_off = c_tail[diode_off]
            cap_current_on_mean = float(np.nanmean(c_on))
            cap_current_off_mean = float(np.nanmean(c_off))
            cap_current_on_peak_abs = float(np.nanmax(np.abs(c_on)))
            cap_current_off_peak_abs = float(np.nanmax(np.abs(c_off)))
            cap_current_at_diode_peak = float(c_tail[current_peak_index])
            charge_sign = 1.0 if cap_current_on_mean >= 0.0 else -1.0
            cap_charge_fraction_on = float(np.nanmean(charge_sign * c_on > 0.0))
            cap_discharge_fraction_off = float(np.nanmean(charge_sign * c_off < 0.0))
            cap_charge_to_discharge_ratio = abs(cap_current_on_mean) / max(abs(cap_current_off_mean), 1e-24)
            cap_charge_discharge_ok = (
                abs(cap_current_on_mean) > 1e-4
                and abs(cap_current_off_mean) > 1e-5
                and cap_current_on_mean * cap_current_off_mean < 0.0
                and cap_charge_fraction_on >= 0.85
                and cap_discharge_fraction_off >= 0.85
                and cap_charge_to_discharge_ratio >= 2.0
                and cap_current_on_peak_abs > 0.50 * current_peak
            )
        input_peak_index = int(np.nanargmax(x_tail))
        output_peak_index = int(np.nanargmax(y_tail))
        input_peak = float(np.nanmax(x_tail))
        output_peak = float(np.nanmax(y_tail))
        input_value_at_current_peak = float(x_tail[current_peak_index])
        output_value_at_current_peak = float(y_tail[current_peak_index])
        input_abs_peak = float(np.nanmax(np.abs(x_tail)))
        input_peak_distance_ratio = abs(input_value_at_current_peak - input_peak) / max(2.0 * input_abs_peak, 1e-24)
        period_estimate = None
        current_to_input_peak_time_delta = None
        current_to_output_peak_time_delta = None
        current_to_input_peak_period_fraction = None
        current_to_output_peak_period_fraction = None
        current_peak_time = None
        input_peak_time = None
        output_peak_time = None
        if t_tail is not None and t_tail.size == i_tail.size:
            current_peak_time = float(t_tail[current_peak_index])
            input_peak_time = float(t_tail[input_peak_index])
            output_peak_time = float(t_tail[output_peak_index])
            current_to_input_peak_time_delta = abs(current_peak_time - input_peak_time)
            current_to_output_peak_time_delta = abs(current_peak_time - output_peak_time)
            centered = x_tail - float(np.nanmean(x_tail))
            crossings: list[float] = []
            for idx in range(1, centered.size):
                prev = float(centered[idx - 1])
                cur = float(centered[idx])
                if prev < 0.0 <= cur:
                    t0 = float(t_tail[idx - 1])
                    t1 = float(t_tail[idx])
                    denom = cur - prev
                    crossings.append(t0 if abs(denom) < 1e-30 else t0 + (0.0 - prev) * (t1 - t0) / denom)
            if len(crossings) >= 2:
                diffs = np.diff(np.asarray(crossings, dtype=float))
                diffs = diffs[np.isfinite(diffs) & (diffs > 0.0)]
                if diffs.size:
                    period_estimate = float(np.nanmedian(diffs))
                    current_to_input_peak_period_fraction = current_to_input_peak_time_delta / max(period_estimate, 1e-24)
                    current_to_output_peak_period_fraction = current_to_output_peak_time_delta / max(period_estimate, 1e-24)
        diode_timing_ok = (
            current_peak > 1e-4
            and 0.0 < pulse_fraction < 0.25
            and input_peak_distance_ratio < 0.15
            and cap_charge_discharge_ok
            and (
                current_to_input_peak_period_fraction is None
                or current_to_input_peak_period_fraction < 0.15
            )
            and (
                current_to_output_peak_period_fraction is None
                or current_to_output_peak_period_fraction < 0.18
            )
        )
        return base | {
            "ok": bool(base.get("ok")) and diode_timing_ok,
            "diode_path_check": "half_wave_single_diode_peak_charging",
            "charging_diode": diode_name,
            "reservoir_capacitor": reservoir_cap,
            "diode_current_trace": f"I({diode_name})",
            "reservoir_capacitor_current_trace": f"I({reservoir_cap})",
            "diode_current_tail_abs_mean_a": float(np.nanmean(i_tail)),
            "diode_current_tail_abs_peak_a": current_peak,
            "diode_current_pulse_fraction_gt_10pct": pulse_fraction,
            "reservoir_capacitor_current_on_mean_a": cap_current_on_mean,
            "reservoir_capacitor_current_off_mean_a": cap_current_off_mean,
            "reservoir_capacitor_current_on_peak_abs_a": cap_current_on_peak_abs,
            "reservoir_capacitor_current_off_peak_abs_a": cap_current_off_peak_abs,
            "reservoir_capacitor_current_at_diode_peak_a": cap_current_at_diode_peak,
            "reservoir_capacitor_charge_fraction_on": cap_charge_fraction_on,
            "reservoir_capacitor_discharge_fraction_off": cap_discharge_fraction_off,
            "reservoir_capacitor_charge_to_discharge_ratio": cap_charge_to_discharge_ratio,
            "input_value_at_diode_current_peak": input_value_at_current_peak,
            "output_value_at_diode_current_peak": output_value_at_current_peak,
            "input_tail_peak": input_peak,
            "output_tail_peak": output_peak,
            "input_peak_distance_ratio_at_current_peak": input_peak_distance_ratio,
            "diode_current_peak_time_s": current_peak_time,
            "input_peak_time_s": input_peak_time,
            "output_peak_time_s": output_peak_time,
            "input_period_estimate_s": period_estimate,
            "current_to_input_peak_time_delta_s": current_to_input_peak_time_delta,
            "current_to_output_peak_time_delta_s": current_to_output_peak_time_delta,
            "current_to_input_peak_period_fraction": current_to_input_peak_period_fraction,
            "current_to_output_peak_period_fraction": current_to_output_peak_period_fraction,
            "reservoir_capacitor_charge_discharge_ok": cap_charge_discharge_ok,
            "half_wave_diode_timing_ok": diode_timing_ok,
        }
    if topology not in {"bridge_rectifier", "center_tapped_full_wave_rectifier"}:
        return base
    try:
        import numpy as np
    except Exception as exc:
        return base | {"ok": False, "reason": f"numpy unavailable for diode path check: {exc}"}

    components = explanation.get("components", [])
    diodes = [
        item for item in components
        if item.get("kind") == "diode" and len(item.get("nodes", [])) >= 2
    ]
    reservoir_cap = ""
    for item in components:
        if item.get("kind") != "capacitor":
            continue
        nodes = [str(node) for node in item.get("nodes", [])]
        if len(nodes) >= 2 and out in nodes[:2] and any(_is_ground(node) for node in nodes[:2]):
            reservoir_cap = str(item.get("name", ""))
            break

    def diode_abs_current(name: str) -> tuple[str, Any]:
        return _first_available_trace(waveform, [f"I({name})"])

    def split_window(ac_a: str, ac_b: str) -> tuple[Any, Any, Any] | tuple[None, None, None]:
        va = _trace_for_node(waveform, ac_a)
        vb = _trace_for_node(waveform, ac_b)
        if va is None or vb is None:
            return None, None, None
        da = np.real(np.asarray(va)).astype(float)
        db = np.real(np.asarray(vb)).astype(float)
        n = min(da.size, db.size)
        da = da[:n]
        db = db[:n]
        finite = np.isfinite(da) & np.isfinite(db)
        da = da[finite]
        db = db[finite]
        if da.size < 32:
            return None, None, None
        start = max(0, int(0.20 * da.size))
        diff = da[start:] - db[start:]
        threshold = max(0.20 * float(np.nanmax(np.abs(diff))), 1e-9)
        positive = diff > threshold
        negative = diff < -threshold
        if int(np.count_nonzero(positive)) < 8 or int(np.count_nonzero(negative)) < 8:
            return None, None, None
        return positive, negative, finite

    def current_array(name: str, finite: Any) -> Any | None:
        _, trace = diode_abs_current(name)
        if trace is None:
            return None
        arr = np.abs(np.real(np.asarray(trace)).astype(float))
        arr = arr[:finite.size]
        arr = arr[finite]
        if arr.size < 32:
            return None
        start = max(0, int(0.20 * arr.size))
        return arr[start:]

    def signed_current_array(name: str, finite: Any) -> Any | None:
        _, trace = _first_available_trace(waveform, [f"I({name})"])
        if trace is None:
            return None
        arr = np.real(np.asarray(trace)).astype(float)
        arr = arr[:finite.size]
        arr = arr[finite]
        arr = arr[np.isfinite(arr)]
        if arr.size < 32:
            return None
        start = max(0, int(0.20 * arr.size))
        return arr[start:]

    def reservoir_current_check(total_charge_current: Any, cap_current: Any) -> dict[str, Any]:
        charge_peak = float(np.nanmax(total_charge_current)) if total_charge_current.size else 0.0
        diode_on = total_charge_current > 0.10 * max(charge_peak, 1e-24)
        diode_off = ~diode_on
        if int(np.count_nonzero(diode_on)) < 3 or int(np.count_nonzero(diode_off)) < 8:
            return {
                "reservoir_capacitor_charge_discharge_ok": False,
                "reason": "too few full-wave charge/discharge samples",
            }
        c_on = cap_current[diode_on]
        c_off = cap_current[diode_off]
        c_on_mean = float(np.nanmean(c_on))
        c_off_mean = float(np.nanmean(c_off))
        charge_sign = 1.0 if c_on_mean >= 0.0 else -1.0
        charge_fraction_on = float(np.nanmean(charge_sign * c_on > 0.0))
        discharge_fraction_off = float(np.nanmean(charge_sign * c_off < 0.0))
        charge_to_discharge_ratio = abs(c_on_mean) / max(abs(c_off_mean), 1e-24)
        c_on_peak_abs = float(np.nanmax(np.abs(c_on)))
        c_off_peak_abs = float(np.nanmax(np.abs(c_off)))
        ok = (
            charge_peak > 1e-4
            and abs(c_on_mean) > 1e-4
            and abs(c_off_mean) > 1e-5
            and c_on_mean * c_off_mean < 0.0
            and charge_fraction_on >= 0.85
            and discharge_fraction_off >= 0.85
            and charge_to_discharge_ratio >= 2.0
            and c_on_peak_abs > 0.25 * charge_peak
        )
        return {
            "reservoir_capacitor_charge_discharge_ok": ok,
            "reservoir_capacitor": reservoir_cap,
            "reservoir_capacitor_current_trace": f"I({reservoir_cap})",
            "reservoir_charge_current_peak_a": charge_peak,
            "reservoir_charge_pulse_fraction_gt_10pct": float(np.nanmean(diode_on)),
            "reservoir_capacitor_current_on_mean_a": c_on_mean,
            "reservoir_capacitor_current_off_mean_a": c_off_mean,
            "reservoir_capacitor_current_on_peak_abs_a": c_on_peak_abs,
            "reservoir_capacitor_current_off_peak_abs_a": c_off_peak_abs,
            "reservoir_capacitor_charge_fraction_on": charge_fraction_on,
            "reservoir_capacitor_discharge_fraction_off": discharge_fraction_off,
            "reservoir_capacitor_charge_to_discharge_ratio": charge_to_discharge_ratio,
        }

    def full_wave_charge_period_check(
        total_charge_current: Any,
        ac_a: str,
        ac_b: str,
        finite: Any,
    ) -> dict[str, Any]:
        x_axis = waveform.get("x")
        if x_axis is None or "time" not in str(waveform.get("x_name", "")).lower():
            return {
                "full_wave_ripple_period_ok": False,
                "reason": "time axis required for full-wave ripple-period check",
            }
        va = _trace_for_node(waveform, ac_a)
        vb = _trace_for_node(waveform, ac_b)
        if va is None or vb is None:
            return {
                "full_wave_ripple_period_ok": False,
                "reason": "missing AC input traces for full-wave ripple-period check",
            }
        time_arr = np.real(np.asarray(x_axis)).astype(float)[:finite.size]
        da = np.real(np.asarray(va)).astype(float)[:finite.size]
        db = np.real(np.asarray(vb)).astype(float)[:finite.size]
        time_arr = time_arr[finite]
        diff = (da - db)[finite]
        if time_arr.size < 32 or diff.size < 32:
            return {
                "full_wave_ripple_period_ok": False,
                "reason": "too few full-wave timing samples",
            }
        start = max(0, int(0.20 * time_arr.size))
        time_arr = time_arr[start:]
        diff = diff[start:]
        n = min(time_arr.size, diff.size, total_charge_current.size)
        time_arr = time_arr[:n]
        diff = diff[:n]
        charge = np.real(np.asarray(total_charge_current)).astype(float)[:n]
        finite2 = np.isfinite(time_arr) & np.isfinite(diff) & np.isfinite(charge)
        time_arr = time_arr[finite2]
        diff = diff[finite2]
        charge = charge[finite2]
        if time_arr.size < 32:
            return {
                "full_wave_ripple_period_ok": False,
                "reason": "too few finite full-wave timing samples",
            }

        centered = diff - float(np.nanmean(diff))
        input_crossings: list[float] = []
        for idx in range(1, centered.size):
            prev = float(centered[idx - 1])
            cur = float(centered[idx])
            if prev < 0.0 <= cur:
                t0 = float(time_arr[idx - 1])
                t1 = float(time_arr[idx])
                denom = cur - prev
                input_crossings.append(t0 if abs(denom) < 1e-30 else t0 + (0.0 - prev) * (t1 - t0) / denom)
        input_period = None
        if len(input_crossings) >= 2:
            input_diffs = np.diff(np.asarray(input_crossings, dtype=float))
            input_diffs = input_diffs[np.isfinite(input_diffs) & (input_diffs > 0.0)]
            if input_diffs.size:
                input_period = float(np.nanmedian(input_diffs))

        charge_peak = float(np.nanmax(charge)) if charge.size else 0.0
        threshold = 0.10 * max(charge_peak, 1e-24)
        pulse_on = charge > threshold
        charge_crossings: list[float] = []
        for idx in range(1, pulse_on.size):
            if not bool(pulse_on[idx - 1]) and bool(pulse_on[idx]):
                t0 = float(time_arr[idx - 1])
                t1 = float(time_arr[idx])
                y0 = float(charge[idx - 1] - threshold)
                y1 = float(charge[idx] - threshold)
                denom = y1 - y0
                charge_crossings.append(t0 if abs(denom) < 1e-30 else t0 + (0.0 - y0) * (t1 - t0) / denom)
        charge_period = None
        if len(charge_crossings) >= 3:
            charge_diffs = np.diff(np.asarray(charge_crossings, dtype=float))
            charge_diffs = charge_diffs[np.isfinite(charge_diffs) & (charge_diffs > 0.0)]
            if charge_diffs.size:
                charge_period = float(np.nanmedian(charge_diffs))

        period_ratio = (
            charge_period / max(input_period, 1e-24)
            if input_period is not None and charge_period is not None
            else None
        )
        pulses_per_input_period = (
            input_period / max(charge_period, 1e-24)
            if input_period is not None and charge_period is not None
            else None
        )
        ok = (
            input_period is not None
            and charge_period is not None
            and period_ratio is not None
            and 0.42 <= period_ratio <= 0.58
        )
        return {
            "full_wave_ripple_period_ok": ok,
            "full_wave_input_period_estimate_s": input_period,
            "full_wave_charge_pulse_period_estimate_s": charge_period,
            "full_wave_charge_period_to_input_ratio": period_ratio,
            "full_wave_charge_pulses_per_input_period": pulses_per_input_period,
            "full_wave_charge_pulse_count": len(charge_crossings),
            "full_wave_charge_pulse_threshold_a": threshold,
        }

    path_detail: dict[str, Any] = {}
    path_ok = False
    if topology == "bridge_rectifier":
        high_side: dict[str, dict[str, Any]] = {}
        low_side: dict[str, dict[str, Any]] = {}
        for diode in diodes:
            nodes = diode.get("nodes", [])
            anode = str(nodes[0])
            cathode = str(nodes[1])
            if cathode == out and not _is_ground(anode):
                high_side[anode] = diode
            if _is_ground(anode) and not _is_ground(cathode):
                low_side[cathode] = diode
        ac_nodes = sorted(set(high_side) & set(low_side))
        if len(ac_nodes) >= 2:
            ac_a, ac_b = ac_nodes[:2]
            positive, negative, finite = split_window(ac_a, ac_b)
            if positive is not None and finite is not None:
                high_a = str(high_side[ac_a].get("name", ""))
                high_b = str(high_side[ac_b].get("name", ""))
                low_a = str(low_side[ac_a].get("name", ""))
                low_b = str(low_side[ac_b].get("name", ""))
                currents = {
                    name: current_array(name, finite)
                    for name in (high_a, high_b, low_a, low_b)
                }
                if all(value is not None for value in currents.values()):
                    ia = currents[high_a]
                    ib = currents[high_b]
                    ila = currents[low_a]
                    ilb = currents[low_b]
                    pos_pair_on = float(np.nanmean(ia[positive]) + np.nanmean(ilb[positive]))
                    pos_pair_off = float(np.nanmean(ia[negative]) + np.nanmean(ilb[negative]))
                    neg_pair_on = float(np.nanmean(ib[negative]) + np.nanmean(ila[negative]))
                    neg_pair_off = float(np.nanmean(ib[positive]) + np.nanmean(ila[positive]))
                    pos_balance = float(np.nanmean(ia[positive]) / max(np.nanmean(ilb[positive]), 1e-24))
                    neg_balance = float(np.nanmean(ib[negative]) / max(np.nanmean(ila[negative]), 1e-24))
                    pos_ratio = pos_pair_on / max(pos_pair_off, 1e-24)
                    neg_ratio = neg_pair_on / max(neg_pair_off, 1e-24)
                    path_ok = (
                        pos_pair_on > 1e-4
                        and neg_pair_on > 1e-4
                        and pos_ratio >= 20.0
                        and neg_ratio >= 20.0
                        and 0.5 <= pos_balance <= 2.0
                        and 0.5 <= neg_balance <= 2.0
                    )
                    total_charge_current = ia + ib + ila + ilb
                    timing_detail = full_wave_charge_period_check(total_charge_current, ac_a, ac_b, finite)
                    path_ok = path_ok and bool(timing_detail.get("full_wave_ripple_period_ok"))
                    cap_current = signed_current_array(reservoir_cap, finite) if reservoir_cap else None
                    reservoir_detail: dict[str, Any] = {}
                    if cap_current is not None:
                        reservoir_detail = reservoir_current_check(total_charge_current, cap_current)
                        path_ok = path_ok and bool(reservoir_detail.get("reservoir_capacitor_charge_discharge_ok"))
                    else:
                        reservoir_detail = {
                            "reservoir_capacitor": reservoir_cap,
                            "reservoir_capacitor_charge_discharge_ok": False,
                            "reason": "missing bridge reservoir-capacitor current trace",
                        }
                        path_ok = False
                    path_detail = {
                        "diode_path_check": "bridge_alternating_diagonal_pairs",
                        "positive_ac_node": ac_a,
                        "negative_ac_node": ac_b,
                        "positive_half_diodes": [high_a, low_b],
                        "negative_half_diodes": [high_b, low_a],
                        "positive_half_pair_current_mean_a": pos_pair_on,
                        "positive_half_pair_off_current_mean_a": pos_pair_off,
                        "negative_half_pair_current_mean_a": neg_pair_on,
                        "negative_half_pair_off_current_mean_a": neg_pair_off,
                        "positive_half_on_off_ratio": pos_ratio,
                        "negative_half_on_off_ratio": neg_ratio,
                        "positive_half_diagonal_balance": pos_balance,
                        "negative_half_diagonal_balance": neg_balance,
                        "full_wave_diode_path_ok": path_ok,
                        **timing_detail,
                        **reservoir_detail,
                    }
    elif topology == "center_tapped_full_wave_rectifier":
        charging = []
        for diode in diodes:
            nodes = diode.get("nodes", [])
            anode = str(nodes[0])
            cathode = str(nodes[1])
            if cathode == out and not _is_ground(anode):
                charging.append(diode)
        if len(charging) >= 2:
            d1, d2 = charging[:2]
            ac1 = str(d1.get("nodes", [""])[0])
            ac2 = str(d2.get("nodes", [""])[0])
            positive, negative, finite = split_window(ac1, ac2)
            if positive is not None and finite is not None:
                d1_name = str(d1.get("name", ""))
                d2_name = str(d2.get("name", ""))
                i1 = current_array(d1_name, finite)
                i2 = current_array(d2_name, finite)
                if i1 is not None and i2 is not None:
                    d1_on = float(np.nanmean(i1[positive]))
                    d1_off = float(np.nanmean(i1[negative]))
                    d2_on = float(np.nanmean(i2[negative]))
                    d2_off = float(np.nanmean(i2[positive]))
                    d1_ratio = d1_on / max(d1_off, 1e-24)
                    d2_ratio = d2_on / max(d2_off, 1e-24)
                    balance = d1_on / max(d2_on, 1e-24)
                    path_ok = d1_on > 1e-4 and d2_on > 1e-4 and d1_ratio >= 20.0 and d2_ratio >= 20.0 and 0.3 <= balance <= 3.0
                    total_charge_current = i1 + i2
                    timing_detail = full_wave_charge_period_check(total_charge_current, ac1, ac2, finite)
                    path_ok = path_ok and bool(timing_detail.get("full_wave_ripple_period_ok"))
                    cap_current = signed_current_array(reservoir_cap, finite) if reservoir_cap else None
                    reservoir_detail: dict[str, Any] = {}
                    if cap_current is not None:
                        reservoir_detail = reservoir_current_check(total_charge_current, cap_current)
                        path_ok = path_ok and bool(reservoir_detail.get("reservoir_capacitor_charge_discharge_ok"))
                    else:
                        reservoir_detail = {
                            "reservoir_capacitor": reservoir_cap,
                            "reservoir_capacitor_charge_discharge_ok": False,
                            "reason": "missing center-tapped reservoir-capacitor current trace",
                        }
                        path_ok = False
                    path_detail = {
                        "diode_path_check": "center_tapped_alternating_charging_diodes",
                        "positive_half_diode": d1_name,
                        "negative_half_diode": d2_name,
                        "positive_half_diode_current_mean_a": d1_on,
                        "positive_half_diode_off_current_mean_a": d1_off,
                        "negative_half_diode_current_mean_a": d2_on,
                        "negative_half_diode_off_current_mean_a": d2_off,
                        "positive_half_on_off_ratio": d1_ratio,
                        "negative_half_on_off_ratio": d2_ratio,
                        "alternating_diode_current_balance": balance,
                        "full_wave_diode_path_ok": path_ok,
                        **timing_detail,
                        **reservoir_detail,
                    }
    if not path_detail:
        return base | {
            "ok": False,
            "reason": "missing full-wave diode-current path traces",
        }
    return base | path_detail | {
        "ok": bool(base.get("ok")) and path_ok,
    }


def _bandpass_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    topology = str(explanation.get("recognized_topology", ""))
    check_name = "resonant_lowpass_peak" if topology == "rlc_resonant_lowpass" else "bandpass_peak"
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    if y is None:
        return {"name": check_name, "ok": False, "reason": f"missing V({out})"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": check_name, "ok": False, "reason": f"numpy unavailable: {exc}"}
    mag = np.abs(np.asarray(y))
    mag = mag[np.isfinite(mag)]
    if mag.size < 8:
        return {"name": check_name, "ok": False, "reason": "too few points"}
    k = max(2, int(0.15 * mag.size))
    edge = max(float(np.nanmedian(mag[:k])), float(np.nanmedian(mag[-k:])))
    peak = float(np.nanmax(mag))
    ratio = peak / max(edge, 1e-18)
    ok = ratio >= 1.5
    result: dict[str, Any] = {
        "name": check_name,
        "ok": ok,
        "peak_to_edge_ratio": ratio,
    }
    f0 = _expected_resonance_frequency(explanation)
    x = waveform.get("x")
    if f0 is not None and x is not None:
        try:
            freq = np.asarray(x, dtype=float)
            n = min(freq.size, mag.size)
            freq = freq[:n]
            mag_n = mag[:n]
            finite = np.isfinite(freq) & np.isfinite(mag_n) & (freq > 0)
            if int(np.count_nonzero(finite)) >= 8:
                freq = freq[finite]
                mag_n = mag_n[finite]
                peak_freq = float(freq[int(np.nanargmax(mag_n))])
                ratio_to_expected = peak_freq / f0
                f0_ok = 0.5 <= ratio_to_expected <= 2.0
                ok = ok and f0_ok
                result.update({
                    "ok": ok,
                    "peak_frequency_hz": peak_freq,
                    "expected_f0_hz": f0,
                    "peak_to_expected_f0_ratio": ratio_to_expected,
                    "f0_gate_ok": f0_ok,
                })
        except Exception as exc:
            result.update({
                "ok": False,
                "reason": f"frequency-axis check failed: {type(exc).__name__}: {exc}",
            })
    if topology == "rlc_bandpass" and f0 is not None and x is not None:
        try:
            freq = np.asarray(x, dtype=float)
            out_complex = np.asarray(y, dtype=complex)
            inp_node = str(explanation.get("input_node", "in") or "in")
            vin = _trace_for_node(waveform, inp_node)
            if vin is not None:
                in_complex = np.asarray(vin, dtype=complex)
                n = min(freq.size, out_complex.size, in_complex.size)
                transfer = out_complex[:n] / np.where(np.abs(in_complex[:n]) > 1e-30, in_complex[:n], complex("nan"))
            else:
                n = min(freq.size, out_complex.size)
                transfer = out_complex[:n]
            freq = freq[:n]
            finite = np.isfinite(freq) & (freq > 0) & np.isfinite(np.real(transfer)) & np.isfinite(np.imag(transfer))
            if int(np.count_nonzero(finite)) >= 8:
                freq = freq[finite]
                transfer = transfer[finite]

                def phase_at(target_hz: float) -> float:
                    index = int(np.nanargmin(np.abs(np.log(freq) - math.log(target_hz))))
                    return float(math.degrees(math.atan2(float(np.imag(transfer[index])), float(np.real(transfer[index])))))

                low_target = min(max(f0 / 10.0, float(np.nanmin(freq))), float(np.nanmax(freq)))
                mid_target = min(max(f0, float(np.nanmin(freq))), float(np.nanmax(freq)))
                high_target = min(max(f0 * 10.0, float(np.nanmin(freq))), float(np.nanmax(freq)))
                low_phase = phase_at(low_target)
                mid_phase = phase_at(mid_target)
                high_phase = phase_at(high_target)
                phase_ok = low_phase >= 30.0 and abs(mid_phase) <= 25.0 and high_phase <= -30.0
                ok = bool(result.get("ok", ok)) and phase_ok
                result.update({
                    "ok": ok,
                    "low_phase_target_hz": low_target,
                    "mid_phase_target_hz": mid_target,
                    "high_phase_target_hz": high_target,
                    "low_band_phase_deg": low_phase,
                    "near_resonance_phase_deg": mid_phase,
                    "high_band_phase_deg": high_phase,
                    "phase_pattern_ok": phase_ok,
                    "phase_expected": "series RLC resistor output should lead below resonance, cross near 0 deg at resonance, and lag above resonance",
                })
        except Exception as exc:
            result.update({
                "ok": False,
                "reason": f"band-pass phase check failed: {type(exc).__name__}: {exc}",
            })
    if topology == "rlc_resonant_lowpass" and f0 is not None and x is not None:
        try:
            freq = np.asarray(x, dtype=float)
            out_complex = np.asarray(y, dtype=complex)
            inp_node = str(explanation.get("input_node", "in") or "in")
            vin = _trace_for_node(waveform, inp_node)
            if vin is not None:
                in_complex = np.asarray(vin, dtype=complex)
                n = min(freq.size, out_complex.size, in_complex.size)
                transfer = out_complex[:n] / np.where(np.abs(in_complex[:n]) > 1e-30, in_complex[:n], complex("nan"))
            else:
                n = min(freq.size, out_complex.size)
                transfer = out_complex[:n]
            freq = freq[:n]
            finite = np.isfinite(freq) & (freq > 0) & np.isfinite(np.real(transfer)) & np.isfinite(np.imag(transfer))
            if int(np.count_nonzero(finite)) >= 8:
                freq = freq[finite]
                transfer = transfer[finite]

                def phase_at(target_hz: float) -> float:
                    index = int(np.nanargmin(np.abs(np.log(freq) - math.log(target_hz))))
                    return float(math.degrees(math.atan2(float(np.imag(transfer[index])), float(np.real(transfer[index])))))

                low_target = min(max(f0 / 10.0, float(np.nanmin(freq))), float(np.nanmax(freq)))
                mid_target = min(max(f0, float(np.nanmin(freq))), float(np.nanmax(freq)))
                high_target = min(max(f0 * 10.0, float(np.nanmin(freq))), float(np.nanmax(freq)))
                low_phase = phase_at(low_target)
                mid_phase = phase_at(mid_target)
                high_phase = phase_at(high_target)
                phase_ok = abs(low_phase) <= 25.0 and -135.0 <= mid_phase <= -45.0 and abs(abs(high_phase) - 180.0) <= 35.0
                ok = bool(result.get("ok", ok)) and phase_ok
                result.update({
                    "ok": ok,
                    "low_phase_target_hz": low_target,
                    "mid_phase_target_hz": mid_target,
                    "high_phase_target_hz": high_target,
                    "low_band_phase_deg": low_phase,
                    "near_resonance_phase_deg": mid_phase,
                    "high_band_phase_deg": high_phase,
                    "phase_pattern_ok": phase_ok,
                    "phase_expected": "series RLC capacitor output should be near 0 deg below resonance, about -90 deg near resonance, and inverted at high frequency",
                })
        except Exception as exc:
            result.update({
                "ok": False,
                "reason": f"resonant low-pass phase check failed: {type(exc).__name__}: {exc}",
            })
    return result


def _notch_shape_check(explanation: dict[str, Any], waveform: dict[str, Any]) -> dict[str, Any]:
    out = str(explanation.get("primary_output_node", "out") or "out")
    y = _trace_for_node(waveform, out)
    if y is None:
        return {"name": "notch_dip", "ok": False, "reason": f"missing V({out})"}
    try:
        import numpy as np
    except Exception as exc:
        return {"name": "notch_dip", "ok": False, "reason": f"numpy unavailable: {exc}"}
    mag = np.abs(np.asarray(y))
    mag = mag[np.isfinite(mag)]
    if mag.size < 12:
        return {"name": "notch_dip", "ok": False, "reason": "too few points"}
    k = max(2, int(0.15 * mag.size))
    edge = max(float(np.nanmedian(mag[:k])), float(np.nanmedian(mag[-k:])))
    notch = float(np.nanmin(mag[k:-k])) if mag.size > 2 * k else float(np.nanmin(mag))
    ratio = notch / max(edge, 1e-18)
    ok = ratio <= 0.35
    result: dict[str, Any] = {
        "name": "notch_dip",
        "ok": ok,
        "passband_edge_median": edge,
        "notch_min": notch,
        "notch_to_passband_ratio": ratio,
    }
    f0 = _expected_resonance_frequency(explanation)
    x = waveform.get("x")
    if f0 is not None and x is not None:
        try:
            freq = np.asarray(x, dtype=float)
            n = min(freq.size, mag.size)
            freq = freq[:n]
            mag_n = mag[:n]
            finite = np.isfinite(freq) & np.isfinite(mag_n) & (freq > 0)
            if int(np.count_nonzero(finite)) >= 8:
                freq = freq[finite]
                mag_n = mag_n[finite]
                notch_freq = float(freq[int(np.nanargmin(mag_n))])
                ratio_to_expected = notch_freq / f0
                f0_ok = 0.5 <= ratio_to_expected <= 2.0
                ok = ok and f0_ok
                result.update({
                    "ok": ok,
                    "notch_frequency_hz": notch_freq,
                    "expected_f0_hz": f0,
                    "notch_to_expected_f0_ratio": ratio_to_expected,
                    "f0_gate_ok": f0_ok,
                })
        except Exception as exc:
            result.update({
                "ok": False,
                "reason": f"frequency-axis check failed: {type(exc).__name__}: {exc}",
            })
    components = explanation.get("components", [])
    inductor_name = ""
    if isinstance(components, list):
        inductor_name = next(
            (
                str(item.get("name"))
                for item in components
                if isinstance(item, dict) and item.get("kind") == "inductor" and item.get("name")
            ),
            "",
        )
    if f0 is not None and x is not None and inductor_name:
        il = _trace(waveform, f"I({inductor_name})")
        if il is None:
            result.update({
                "ok": False,
                "reason": f"missing I({inductor_name}) for notch branch-current peak check",
            })
        else:
            try:
                freq = np.asarray(x, dtype=float)
                current_mag = np.abs(np.asarray(il, dtype=complex))
                n = min(freq.size, current_mag.size)
                freq = freq[:n]
                current_mag = current_mag[:n]
                finite = np.isfinite(freq) & (freq > 0) & np.isfinite(current_mag)
                if int(np.count_nonzero(finite)) >= 8:
                    freq = freq[finite]
                    current_mag = current_mag[finite]
                    current_peak_freq = float(freq[int(np.nanargmax(current_mag))])
                    current_ratio_to_expected = current_peak_freq / f0
                    current_f0_ok = 0.5 <= current_ratio_to_expected <= 2.0
                    ok = bool(result.get("ok", ok)) and current_f0_ok
                    result.update({
                        "ok": ok,
                        "branch_current_trace": f"I({inductor_name})",
                        "branch_current_peak_frequency_hz": current_peak_freq,
                        "branch_current_peak_to_expected_f0_ratio": current_ratio_to_expected,
                        "branch_current_f0_gate_ok": current_f0_ok,
                        "branch_current_expected": "series LC shunt-branch current should peak where output voltage notches",
                    })
            except Exception as exc:
                result.update({
                    "ok": False,
                    "reason": f"branch-current notch check failed: {type(exc).__name__}: {exc}",
                })
    return result


def _looks_like_frequency_axis(waveform: dict[str, Any]) -> bool:
    x_name = str(waveform.get("x_name", "")).lower()
    if "freq" in x_name:
        return True
    x = waveform.get("x")
    try:
        import numpy as np
        arr = np.asarray(x, dtype=float)
        return arr.size > 4 and arr[0] > 0 and arr[-1] / max(arr[0], 1e-30) > 10.0
    except Exception:
        return False


def _expected_resonance_frequency(explanation: dict[str, Any]) -> float | None:
    for item in explanation.get("dominant_equations", []):
        match = re.search(
            r"\bf0\s*~=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*Hz",
            str(item),
        )
        if match:
            try:
                return float(match.group("value"))
            except Exception:
                return None
    return None


def _measure_gate_checks(
    run_report: dict[str, Any],
    gates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not gates:
        return []
    measures = {
        str(item.get("name", "")).lower(): item
        for item in run_report.get("log_summary", {}).get("measures", [])
        if isinstance(item, dict)
    }
    checks: list[dict[str, Any]] = []
    for gate in gates:
        if not isinstance(gate, dict):
            continue
        name = str(gate.get("name", ""))
        measure = measures.get(name.lower())
        if not measure:
            checks.append({
                "name": "measure_gate",
                "ok": False,
                "measure": name,
                "evidence": "missing",
                "reason": "missing .measure result in LTspice log",
            })
            continue
        value = measure.get("value")
        at_value = measure.get("at")
        phase_value = measure.get("phase_deg")
        value_gate_keys = {"min", "max", "abs_max", "target"} & set(gate)
        at_gate_keys = {"at_min", "at_max", "at_target"} & set(gate)
        phase_gate_keys = {"phase_min", "phase_max", "phase_abs_max", "phase_target", "phase_abs_target"} & set(gate)
        ok = True
        reasons: list[str] = []
        if (value_gate_keys or not at_gate_keys) and not isinstance(value, (int, float)):
            ok = False
            reasons.append("measure value is not numeric")
        if value_gate_keys and isinstance(value, (int, float)):
            value_f = float(value)
            if "min" in gate and value_f < float(gate["min"]):
                ok = False
                reasons.append(f"value {value_f:.6g} < min {float(gate['min']):.6g}")
            if "max" in gate and value_f > float(gate["max"]):
                ok = False
                reasons.append(f"value {value_f:.6g} > max {float(gate['max']):.6g}")
            if "abs_max" in gate and abs(value_f) > float(gate["abs_max"]):
                ok = False
                reasons.append(f"abs(value) {abs(value_f):.6g} > {float(gate['abs_max']):.6g}")
            if "target" in gate:
                tolerance = float(gate.get("tolerance", 0.0))
                error = abs(value_f - float(gate["target"]))
                if error > tolerance:
                    ok = False
                    reasons.append(f"abs error {error:.6g} > tolerance {tolerance:.6g}")
        if at_gate_keys and not isinstance(at_value, (int, float)):
            ok = False
            reasons.append("measure at-coordinate is not numeric")
        if at_gate_keys and isinstance(at_value, (int, float)):
            at_f = float(at_value)
            if "at_min" in gate and at_f < float(gate["at_min"]):
                ok = False
                reasons.append(f"at {at_f:.6g} < at_min {float(gate['at_min']):.6g}")
            if "at_max" in gate and at_f > float(gate["at_max"]):
                ok = False
                reasons.append(f"at {at_f:.6g} > at_max {float(gate['at_max']):.6g}")
            if "at_target" in gate:
                tolerance = float(gate.get("at_tolerance", gate.get("tolerance", 0.0)))
                error = abs(at_f - float(gate["at_target"]))
                if error > tolerance:
                    ok = False
                    reasons.append(f"at abs error {error:.6g} > tolerance {tolerance:.6g}")
        if phase_gate_keys and not isinstance(phase_value, (int, float)):
            ok = False
            reasons.append("measure phase_deg is not numeric")
        if phase_gate_keys and isinstance(phase_value, (int, float)):
            phase_f = float(phase_value)
            if "phase_min" in gate and phase_f < float(gate["phase_min"]):
                ok = False
                reasons.append(f"phase {phase_f:.6g} < phase_min {float(gate['phase_min']):.6g}")
            if "phase_max" in gate and phase_f > float(gate["phase_max"]):
                ok = False
                reasons.append(f"phase {phase_f:.6g} > phase_max {float(gate['phase_max']):.6g}")
            if "phase_abs_max" in gate and abs(phase_f) > float(gate["phase_abs_max"]):
                ok = False
                reasons.append(f"abs(phase) {abs(phase_f):.6g} > {float(gate['phase_abs_max']):.6g}")
            if "phase_target" in gate:
                tolerance = float(gate.get("phase_tolerance", 0.0))
                target = float(gate["phase_target"])
                error = abs(((phase_f - target + 180.0) % 360.0) - 180.0)
                if error > tolerance:
                    ok = False
                    reasons.append(f"phase circular error {error:.6g} > tolerance {tolerance:.6g}")
            if "phase_abs_target" in gate:
                tolerance = float(gate.get("phase_tolerance", 0.0))
                error = abs(abs(phase_f) - float(gate["phase_abs_target"]))
                if error > tolerance:
                    ok = False
                    reasons.append(f"abs phase error {error:.6g} > tolerance {tolerance:.6g}")
        checks.append({
            "name": "measure_gate",
            "ok": ok,
            "measure": name,
            "value": value,
            "at": at_value,
            "phase_deg": phase_value,
            "gate": {key: gate[key] for key in ("min", "max", "abs_max", "target", "tolerance", "at_min", "at_max", "at_target", "at_tolerance", "phase_min", "phase_max", "phase_abs_max", "phase_target", "phase_abs_target", "phase_tolerance") if key in gate},
            "reason": "; ".join(reasons),
            "line": measure.get("line", ""),
        })
    return checks


def _measure_ratio_gate_checks(
    run_report: dict[str, Any],
    gates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not gates:
        return []
    measures = {
        str(item.get("name", "")).lower(): item
        for item in run_report.get("log_summary", {}).get("measures", [])
        if isinstance(item, dict)
    }
    checks: list[dict[str, Any]] = []
    for gate in gates:
        if not isinstance(gate, dict):
            continue
        numerator_name = str(gate.get("numerator", ""))
        denominator_name = str(gate.get("denominator", ""))
        numerator = measures.get(numerator_name.lower())
        denominator = measures.get(denominator_name.lower())
        if not numerator or not denominator:
            missing = [
                name for name, item in (
                    (numerator_name, numerator),
                    (denominator_name, denominator),
                )
                if not item
            ]
            checks.append({
                "name": "measure_ratio_gate",
                "ok": False,
                "measure_ratio": f"{numerator_name}/{denominator_name}",
                "evidence": "missing",
                "reason": "missing .measure result(s): " + ", ".join(missing),
            })
            continue
        n_value = numerator.get("value")
        d_value = denominator.get("value")
        ok = isinstance(n_value, (int, float)) and isinstance(d_value, (int, float)) and abs(float(d_value)) > 1e-18
        reasons: list[str] = []
        ratio = None
        if ok:
            ratio = float(n_value) / float(d_value)
            if "target" in gate:
                tolerance = float(gate.get("tolerance", 0.0))
                error = abs(ratio - float(gate["target"]))
                if error > tolerance:
                    ok = False
                    reasons.append(f"abs error {error:.6g} > tolerance {tolerance:.6g}")
            if "min" in gate and ratio < float(gate["min"]):
                ok = False
                reasons.append(f"ratio {ratio:.6g} < min {float(gate['min']):.6g}")
            if "max" in gate and ratio > float(gate["max"]):
                ok = False
                reasons.append(f"ratio {ratio:.6g} > max {float(gate['max']):.6g}")
        else:
            reasons.append("ratio operands are missing, non-numeric, or denominator is zero")
        checks.append({
            "name": "measure_ratio_gate",
            "ok": ok,
            "measure_ratio": f"{numerator_name}/{denominator_name}",
            "numerator_value": n_value,
            "denominator_value": d_value,
            "ratio": ratio,
            "gate": {key: gate[key] for key in ("target", "tolerance", "min", "max") if key in gate},
            "reason": "; ".join(reasons),
        })
    return checks


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------


def operation_waveform_shape_report(
    explanation: dict[str, Any],
    raw_file: str = "",
    waveform_json: str = "",
) -> dict[str, Any]:
    """Run every topology-specific shape check for an operation reading."""
    waveform = _load_waveform_data(raw_file=raw_file, waveform_json=waveform_json)
    if not waveform.get("ok"):
        error = waveform.get("error", "no waveform data")
        check = {"name": "waveform_data", "ok": False, "evidence": "invalid", "reason": error}
        return {
            "ok": False,
            "verdict": "invalid_evidence",
            "recognized_topology": explanation.get("recognized_topology"),
            "primary_output_node": explanation.get("primary_output_node"),
            "input_node": explanation.get("input_node"),
            "error": error,
            "checks": [check],
            "failed_checks": [check],
            "expected_waveform_signatures": explanation.get("expected_waveform_signatures", []),
        }
    checks = _run_shape_checks(explanation, waveform)
    failed = [check for check in checks if not check.get("ok")]
    return {
        "ok": not failed,
        "verdict": _shape_verdict(checks),
        "recognized_topology": explanation.get("recognized_topology"),
        "primary_output_node": explanation.get("primary_output_node"),
        "input_node": explanation.get("input_node"),
        "source": waveform.get("source"),
        "trace_names": sorted(waveform.get("traces", {}).keys()),
        "checks": checks,
        "failed_checks": failed,
        "expected_waveform_signatures": explanation.get("expected_waveform_signatures", []),
    }


def _shape_verdict(checks: list[dict[str, Any]]) -> str:
    """Classify shape checks as passed, failed, unchecked or invalid_evidence.

    ``unchecked`` and ``invalid_evidence`` are not physics failures: no check
    ran, or the evidence was missing or unreadable.  They must not count as
    a successful negative control.
    """
    tags = {check.get("evidence") for check in checks if not check.get("ok")}
    if "invalid" in tags or "missing" in tags:
        return "invalid_evidence"
    if checks and all(check.get("evidence") == "unchecked" for check in checks):
        return "unchecked"
    return "failed" if any(not check.get("ok") for check in checks) else "passed"


def _drill_row_status(shape_report: dict[str, Any], measure_checks: list[dict[str, Any]]) -> str:
    verdict = shape_report.get("verdict") or ("passed" if shape_report.get("ok") else "failed")
    if verdict in {"invalid_evidence", "unchecked"}:
        return verdict
    if any(not check.get("ok") and check.get("evidence") in {"missing", "invalid"} for check in measure_checks):
        return "invalid_evidence"
    return "evaluated"


def check_operation_waveform_shape(
    netlist: str,
    raw_file: str = "",
    waveform_json: str = "",
    assumed_output_node: str = "",
) -> str:
    """Compare an operation reading against waveform shape for any supported family.

    Args:
        netlist: SPICE/LTspice netlist text used for the static reading.
        raw_file: Optional LTspice binary ``.raw`` path; traces are resampled
            onto a uniform (time) or logarithmic (frequency) grid.
        waveform_json: Optional waveform JSON,
            ``{"time": [...], "traces": {"V(out)": [...]}}`` or with a
            ``"frequency"`` axis.  Takes precedence over ``raw_file``.
        assumed_output_node: Optional output-node hint.
    """
    explanation = json.loads(circuit_explain_operation(netlist, assumed_output_node=assumed_output_node))
    report = operation_waveform_shape_report(explanation, raw_file=raw_file, waveform_json=waveform_json)
    return json.dumps(report, ensure_ascii=False, indent=2, default=_json_default)


def circuit_run_waveform_shape_drill(max_cases: int = 12, save_dir: str = "") -> str:
    """Run the synthetic waveform-shape drill.

    Each author-made case carries its own analytic waveform, so no simulator
    is needed.  ``save_dir`` optionally writes the JSON report there.
    """
    cases = _waveform_shape_drill_cases()
    selected = cases[:max(1, min(int(max_cases), len(cases)))]
    results: list[dict[str, Any]] = []
    for case in selected:
        report = json.loads(check_operation_waveform_shape(
            case["netlist"],
            waveform_json=json.dumps(case["waveform"], ensure_ascii=False),
            assumed_output_node=case.get("assumed_output_node", ""),
        ))
        expected_ok = bool(case.get("expected_ok", True))
        status = _drill_row_status(report, [])
        results.append({
            "name": case["name"],
            "status": status,
            "expected_ok": expected_ok,
            "actual_ok": bool(report.get("ok")),
            "ok": status == "evaluated" and bool(report.get("ok")) == expected_ok,
            "verdict": report.get("verdict"),
            "recognized_topology": report.get("recognized_topology"),
            "failed_checks": report.get("failed_checks", []),
        })
    failed = [row for row in results if not row["ok"]]
    report = {
        "ok": not failed,
        "case_count": len(results),
        "available_case_count": len(cases),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": results,
        "next_training_focus": (
            ["Run circuit_run_raw_waveform_shape_drill with simulated RAW files for the same checkers."]
            if not failed else
            ["Repair waveform-shape checker thresholds or topology-specific expectations."]
        ),
    }
    _save_report(report, save_dir, "waveform_shape_drill")
    return json.dumps(report, ensure_ascii=False, indent=2, default=_json_default)


def raw_waveform_shape_drill_cases() -> list[dict[str, Any]]:
    """Return the RAW-backed drill cases (netlists, hypotheses and gates)."""
    return _raw_waveform_shape_drill_cases()


def circuit_run_raw_waveform_shape_drill(
    max_cases: int = 64,
    start_index: int = 0,
    raw_dir: str = "",
    waveforms_json: str = "",
    logs_json: str = "",
    save_dir: str = "",
) -> str:
    """Check caller-simulated results for the RAW-backed waveform-shape drill.

    The cases are netlists only.  Run them with any LTspice installation and
    supply the results, keyed by case name:

    * ``raw_dir``: a folder holding ``<case name>.raw`` and, for the
      ``.measure`` gates, ``<case name>.log``;
    * ``waveforms_json``: ``{"<case name>": {"time": [...], "traces": {...}}}``
      (takes precedence over a RAW file);
    * ``logs_json``: ``{"<case name>": "<log text>"}`` or a list of parsed
      measure rows (takes precedence over a log file).

    Cases without a waveform are reported as ``not_run`` with their netlist
    so they can be simulated; they do not count as failures.  ``ok`` is true
    only when at least one case was evaluated and none failed.
    """
    cases = _raw_waveform_shape_drill_cases()
    start = max(0, int(start_index))
    selected = cases[start:start + max(1, min(int(max_cases), len(cases)))]
    try:
        waveforms = json.loads(waveforms_json) if waveforms_json.strip() else {}
        logs = json.loads(logs_json) if logs_json.strip() else {}
        if not isinstance(waveforms, dict) or not isinstance(logs, dict):
            raise ValueError("waveforms_json and logs_json must be JSON objects keyed by case name")
    except ValueError as exc:
        return json.dumps({"ok": False, "error": f"input parse error: {exc}"}, ensure_ascii=False, indent=2)
    folder = Path(raw_dir) if raw_dir.strip() else None
    results: list[dict[str, Any]] = []
    for case in selected:
        name = case["name"]
        check_netlist = case.get("check_netlist", case["netlist"])
        expected_ok = bool(case.get("expected_ok", True))
        waveform_text = ""
        raw_path = ""
        if name in waveforms:
            waveform_text = json.dumps(waveforms[name], ensure_ascii=False)
        elif folder is not None and (folder / f"{name}.raw").is_file():
            raw_path = str(folder / f"{name}.raw")
        if not waveform_text and not raw_path:
            results.append({
                "name": name,
                "status": "not_run",
                "expected_ok": expected_ok,
                "hypothesis": case.get("hypothesis", ""),
                "netlist": case["netlist"],
                "measure_gate_names": [str(g.get("name", "")) for g in case.get("measure_gates", [])],
            })
            continue
        shape_report = json.loads(check_operation_waveform_shape(
            check_netlist,
            raw_file=raw_path,
            waveform_json=waveform_text,
            assumed_output_node=case.get("assumed_output_node", ""),
        ))
        run_report = {"log_summary": {"measures": _case_measures(name, logs, folder)}}
        measure_checks = _measure_gate_checks(run_report, case.get("measure_gates", []))
        measure_ratio_checks = _measure_ratio_gate_checks(run_report, case.get("measure_ratio_gates", []))
        measure_failed = [check for check in [*measure_checks, *measure_ratio_checks] if not check.get("ok")]
        actual_ok = bool(shape_report.get("ok")) and not measure_failed
        status = _drill_row_status(shape_report, [*measure_checks, *measure_ratio_checks])
        results.append({
            "name": name,
            "status": status,
            "expected_ok": expected_ok,
            "actual_ok": actual_ok,
            # A failure counts as a negative control only when it came from
            # readable evidence; unreadable RAW or missing measures do not.
            "ok": status == "evaluated" and actual_ok == expected_ok,
            "verdict": shape_report.get("verdict"),
            "recognized_topology": shape_report.get("recognized_topology"),
            "waveform_source": "waveforms_json" if waveform_text else raw_path,
            "failed_checks": shape_report.get("failed_checks", []),
            "checks": shape_report.get("checks", []),
            "measure_checks": measure_checks,
            "measure_ratio_checks": measure_ratio_checks,
            "failed_measure_checks": measure_failed,
            "error": shape_report.get("error", ""),
        })
    evaluated = [row for row in results if row["status"] == "evaluated"]
    invalid = [row for row in results if row["status"] in {"invalid_evidence", "unchecked"}]
    failed = [row for row in evaluated if not row["ok"]]
    if invalid:
        focus = ["Resupply the invalid_evidence/unchecked cases: unreadable RAW, missing .measure or no shape check."]
    elif not evaluated:
        focus = ["Simulate the not_run netlists and supply their RAW and log files."]
    elif failed:
        focus = ["Repair RAW parsing, saved probes, or topology-specific shape thresholds."]
    else:
        focus = ["Add compensation, nonlinear headroom, bypass-pole, Miller-rolloff and resonance drills."]
    report = {
        "ok": bool(evaluated) and not failed and not invalid,
        "case_count": len(results),
        "available_case_count": len(cases),
        "start_index": start,
        "evaluated": len(evaluated),
        "invalid_evidence": len(invalid),
        "not_run": len(results) - len(evaluated) - len(invalid),
        "passed": len(evaluated) - len(failed),
        "failed": len(failed),
        "results": results,
        "next_training_focus": focus,
    }
    _save_report(report, save_dir, "raw_waveform_shape_drill")
    return json.dumps(report, ensure_ascii=False, indent=2, default=_json_default)


def _case_measures(name: str, logs: dict[str, Any], folder: Path | None) -> list[dict[str, Any]]:
    entry = logs.get(name)
    if isinstance(entry, list):
        return [row for row in entry if isinstance(row, dict)]
    text = entry if isinstance(entry, str) else ""
    if not text and folder is not None and (folder / f"{name}.log").is_file():
        data = (folder / f"{name}.log").read_bytes()
        if data.startswith(b"\xff\xfe") or data[1:2] == b"\x00":
            text = data.decode("utf-16-le", errors="replace").lstrip("\ufeff")
        else:
            text = data.decode("utf-8", errors="replace")
    if not text:
        return []
    return summarize_measure_log(text).get("measures", [])


def _json_default(value: Any) -> Any:
    if hasattr(value, "tolist"):
        return value.tolist()
    if isinstance(value, complex):
        return {"real": value.real, "imag": value.imag}
    return str(value)


def _save_report(report: dict[str, Any], save_dir: str, stem: str) -> None:
    if not save_dir:
        return
    path = Path(save_dir)
    path.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    target = path / f"{stem}_{stamp}.json"
    report["saved_path"] = str(target)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=_json_default), encoding="utf-8")
