"""Transient-startup and device-operating-point replay checks."""

from __future__ import annotations

import math
from collections.abc import Mapping


STARTUP = "startup_uic_initialcondition_operatingpoint_timestep_waveform_run_owner_identity"
DEVICE = "device_operatingpoint_model_instance_temperature_bias_log_netlist_owner_identity"
_BOLTZMANN = 1.380649e-23
_ELEMENTARY_CHARGE = 1.602176634e-19


def validate_ltspice_v60_run(run: Mapping[str, object]) -> bool:
    """Validate optional v60 source replay identities as a required pair."""
    if not isinstance(run, Mapping):
        return False
    startup = run.get(STARTUP)
    device = run.get(DEVICE)
    if startup is None and device is None:
        return True
    return isinstance(startup, Mapping) and isinstance(device, Mapping) and _startup_ok(startup) and _device_ok(device)


def _startup_ok(row: Mapping[str, object]) -> bool:
    use_uic = row.get("use_uic")
    initial = row.get("initial_conditions")
    source = row.get("source_voltage_v")
    tau = row.get("time_constant_s")
    times = _vector(row.get("waveform_time_s"), nonnegative=True)
    steps = _vector(row.get("accepted_timestep_s"), positive=True)
    maximum_step = row.get("maximum_timestep_s")
    waveform = _vector(row.get("waveform_voltage_v"))
    initial_voltage = initial.get("V(out)") if isinstance(initial, Mapping) else None
    trace_ok = (
        isinstance(use_uic, bool) and use_uic
        and row.get("operating_point_policy") == "skipped_by_uic"
        and _number(initial_voltage) and _number(source) and _number(tau, positive=True)
        and len(times) >= 2 and len(waveform) == len(times) and len(steps) == len(times) - 1
        and all(left < right for left, right in zip(times, times[1:]))
        and all(_close(actual, right - left) for actual, left, right in zip(steps, times, times[1:]))
        and _number(maximum_step, positive=True) and max(steps) <= float(maximum_step) * (1.0 + 1.0e-9)
    )
    expected = [float(source) + (float(initial_voltage) - float(source)) * math.exp(-time / float(tau)) for time in times] if trace_ok else []
    fields = (
        "use_uic", "initial_conditions", "operating_point_policy", "source_voltage_v", "time_constant_s",
        "waveform_time_s", "accepted_timestep_s", "maximum_timestep_s", "waveform_voltage_v", "run_id", "run_owner",
    )
    return (
        _generation(row, "uic_generation_id", "initialcondition_generation_id", "operatingpoint_generation_id", "timestep_generation_id", "waveform_generation_id", "run_generation_id", "owner_generation_id", "result_generation_id")
        and trace_ok and all(_close(actual, wanted) for actual, wanted in zip(waveform, expected))
        and _bound(row, fields, "replayed_")
        and str(row.get("run_id") or "").startswith("run:")
        and str(row.get("run_owner") or "").startswith("ltspice/run:")
        and _digest(row.get("result_sha256")) and row.get("replayed_result_sha256") == row.get("result_sha256")
    )


def _device_ok(row: Mapping[str, object]) -> bool:
    temperature_c = row.get("temperature_c")
    thermal_voltage = row.get("thermal_voltage_v")
    collector_current = row.get("collector_current_a")
    beta = row.get("forward_beta")
    early_voltage = row.get("early_voltage_v")
    bias = row.get("terminal_bias_v")
    temperature_k = float(temperature_c) + 273.15 if _number(temperature_c) else math.nan
    inputs_ok = (
        row.get("device_type") == "bjt_npn" and temperature_k > 0.0
        and all(_number(value, positive=True) for value in (thermal_voltage, collector_current, beta, early_voltage))
        and isinstance(bias, Mapping) and set(bias) == {"vbe", "vce", "vbc"}
        and all(_number(value) for value in bias.values())
        and _close(float(bias["vbc"]), float(bias["vbe"]) - float(bias["vce"]))
    )
    expected_thermal = _BOLTZMANN * temperature_k / _ELEMENTARY_CHARGE if inputs_ok else math.nan
    expected_gm = float(collector_current) / expected_thermal if inputs_ok else math.nan
    expected_rpi = float(beta) / expected_gm if inputs_ok else math.nan
    expected_go = float(collector_current) / float(early_voltage) if inputs_ok else math.nan
    physics_ok = (
        inputs_ok and _close(thermal_voltage, expected_thermal)
        and _close(row.get("logged_transconductance_s"), expected_gm)
        and _close(row.get("logged_input_resistance_ohm"), expected_rpi)
        and _close(row.get("logged_output_conductance_s"), expected_go)
    )
    fields = (
        "device_type", "model_revision_sha256", "instance_id", "temperature_c", "terminal_bias_v",
        "collector_current_a", "forward_beta", "early_voltage_v", "thermal_voltage_v",
        "logged_transconductance_s", "logged_input_resistance_ohm", "logged_output_conductance_s",
        "netlist_revision_sha256", "netlist_owner",
    )
    return (
        _generation(row, "model_generation_id", "instance_generation_id", "temperature_generation_id", "bias_generation_id", "log_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id")
        and physics_ok and str(row.get("instance_id") or "").startswith("Q")
        and _digest(row.get("model_revision_sha256")) and _digest(row.get("netlist_revision_sha256"))
        and str(row.get("netlist_owner") or "").startswith("ltspice/netlist:")
        and _bound(row, fields, "replayed_")
        and _digest(row.get("result_sha256")) and row.get("replayed_result_sha256") == row.get("result_sha256")
    )


def _generation(row: Mapping[str, object], *fields: str) -> bool:
    generation = str(row.get("generation_id") or "")
    return bool(generation) and all(row.get(field) == generation for field in fields)


def _bound(row: Mapping[str, object], fields: tuple[str, ...], prefix: str) -> bool:
    return all(row.get(prefix + field) == row.get(field) for field in fields)


def _number(value: object, *, positive: bool = False) -> bool:
    valid = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
    return valid and (not positive or float(value) > 0.0)


def _vector(value: object, *, positive: bool = False, nonnegative: bool = False) -> list[float]:
    if not isinstance(value, list) or not value:
        return []
    if not all(_number(item) and (not positive or float(item) > 0.0) and (not nonnegative or float(item) >= 0.0) for item in value):
        return []
    return [float(item) for item in value]


def _close(left: object, right: object) -> bool:
    return _number(left) and _number(right) and math.isclose(float(left), float(right), rel_tol=1.0e-9, abs_tol=1.0e-12)


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(character in "0123456789abcdef" for character in text)
