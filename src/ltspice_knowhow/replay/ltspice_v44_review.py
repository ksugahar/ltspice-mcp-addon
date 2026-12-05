"""Source-side replay checks for LTSpice v44 artifacts."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence


def _sha256(value: object) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text.lower())


def _mirror_ok(contract: Mapping[str, object], fields: Sequence[str]) -> bool:
    try:
        return all(math.isclose(float(contract[field]), float(contract[f"parsed_{field}"]), rel_tol=1e-12, abs_tol=1e-18) for field in fields)
    except (KeyError, TypeError, ValueError):
        return False


def _lineage_ok(contract: Mapping[str, object], generation: str, fields: Sequence[str], owner: str) -> bool:
    return (
        bool(generation)
        and all(contract.get(name) == generation for name in fields)
        and bool(str(contract.get(owner) or ""))
        and contract.get(f"parsed_{owner}") == contract.get(owner)
        and _sha256(contract.get("raw_sha256"))
        and contract.get("parsed_raw_sha256") == contract.get("raw_sha256")
        and _sha256(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def _buck_ok(contract: Mapping[str, object]) -> bool:
    fields = ("startup_window_start_s", "startup_window_stop_s", "inductor_current_avg_a", "inductor_current_ripple_a", "output_voltage_v", "output_ripple_v", "input_power_w", "output_power_w", "efficiency_fraction", "energy_start_j", "energy_end_j", "energy_balance_residual_j")
    try:
        values = {name: float(contract[name]) for name in fields}
    except (KeyError, TypeError, ValueError):
        return False
    return (
        _lineage_ok(contract, str(contract.get("buck_generation_id") or ""), ("startup_buck_generation_id", "inductor_current_buck_generation_id", "ripple_buck_generation_id", "efficiency_buck_generation_id", "energy_buck_generation_id", "waveform_buck_generation_id", "result_buck_generation_id"), "netlist_owner")
        and all(math.isfinite(value) for value in values.values())
        and values["startup_window_stop_s"] > values["startup_window_start_s"] >= 0.0
        and values["inductor_current_avg_a"] > 0.0 and values["inductor_current_ripple_a"] >= 0.0
        and values["output_voltage_v"] > 0.0 and values["output_ripple_v"] >= 0.0
        and values["input_power_w"] > 0.0 and values["output_power_w"] > 0.0
        and 0.0 < values["efficiency_fraction"] <= 1.0
        and values["energy_start_j"] >= 0.0 and values["energy_end_j"] >= 0.0
        and abs(values["energy_balance_residual_j"]) <= 1e-12
        and math.isclose(values["output_power_w"], values["input_power_w"] * values["efficiency_fraction"], rel_tol=1e-12)
        and _mirror_ok(contract, fields)
    )


def _noise_ok(contract: Mapping[str, object]) -> bool:
    fields = ("frequency_hz", "transfer_magnitude_v_per_v", "input_referred_psd_v2_per_hz", "bandwidth_hz", "integrated_noise_v_rms", "correlation_coefficient", "output_noise_v_rms")
    try:
        values = {name: float(contract[name]) for name in fields}
    except (KeyError, TypeError, ValueError):
        return False
    return (
        _lineage_ok(contract, str(contract.get("noise_generation_id") or ""), ("transfer_noise_generation_id", "input_psd_noise_generation_id", "bandwidth_noise_generation_id", "correlation_noise_generation_id", "measure_noise_generation_id", "waveform_noise_generation_id", "result_noise_generation_id"), "netlist_owner")
        and all(math.isfinite(value) for value in values.values())
        and values["frequency_hz"] > 0.0 and values["transfer_magnitude_v_per_v"] >= 0.0
        and values["input_referred_psd_v2_per_hz"] >= 0.0 and values["bandwidth_hz"] > 0.0
        and values["integrated_noise_v_rms"] >= 0.0 and -1.0 <= values["correlation_coefficient"] <= 1.0
        and values["output_noise_v_rms"] >= 0.0
        and math.isclose(values["integrated_noise_v_rms"] ** 2, values["input_referred_psd_v2_per_hz"] * values["bandwidth_hz"], rel_tol=1e-12, abs_tol=1e-18)
        and math.isclose(values["output_noise_v_rms"], values["integrated_noise_v_rms"] * values["transfer_magnitude_v_per_v"], rel_tol=1e-12, abs_tol=1e-18)
        and _mirror_ok(contract, fields)
    )


def _subckt_ok(contract: Mapping[str, object]) -> bool:
    generation = str(contract.get("source_subckt_generation_id") or "")
    fields = ("parameter_scope", "include_precedence", "node_alias_map", "raw_plot_name", "log_plot_name")
    return (
        bool(generation)
        and all(contract.get(name) == generation for name in (
            "parameter_subckt_generation_id", "include_subckt_generation_id",
            "nodealias_subckt_generation_id", "raw_subckt_generation_id",
            "log_subckt_generation_id", "result_subckt_generation_id",
        ))
        and all(contract.get(f"parsed_{name}") == contract.get(name) for name in fields)
        and bool(str(contract.get("netlist_owner") or ""))
        and contract.get("parsed_netlist_owner") == contract.get("netlist_owner")
        and bool(str(contract.get("result_owner") or ""))
        and contract.get("parsed_result_owner") == contract.get("result_owner")
        and _sha256(contract.get("raw_sha256"))
        and contract.get("parsed_raw_sha256") == contract.get("raw_sha256")
        and _sha256(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def _step_ok(contract: Mapping[str, object]) -> bool:
    generation = str(contract.get("source_step_generation_id") or "")
    fields = ("step_row_index", "plot_offset_s", "timebase_start_s", "timebase_stop_s", "raw_segment_index")
    try:
        values = {name: float(contract[name]) for name in fields}
        parsed = {name: float(contract[f"parsed_{name}"]) for name in fields}
    except (KeyError, TypeError, ValueError):
        return False
    return (
        bool(generation)
        and all(contract.get(name) == generation for name in (
            "step_measure_generation_id", "plot_offset_step_generation_id",
            "timebase_step_generation_id", "raw_segment_step_generation_id",
            "result_step_generation_id",
        ))
        and values == parsed
        and values["step_row_index"] >= 0.0
        and values["plot_offset_s"] >= 0.0
        and values["timebase_stop_s"] > values["timebase_start_s"]
        and values["raw_segment_index"] >= 0.0
        and bool(str(contract.get("measure_owner") or ""))
        and contract.get("parsed_measure_owner") == contract.get("measure_owner")
        and bool(str(contract.get("result_owner") or ""))
        and contract.get("parsed_result_owner") == contract.get("result_owner")
        and _sha256(contract.get("raw_sha256"))
        and contract.get("parsed_raw_sha256") == contract.get("raw_sha256")
        and _sha256(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v44_run(run: Mapping[str, object]) -> bool:
    """Validate optional parsed v44 identities on one source replay."""
    buck_key = "buck_transient_startup_inductorcurrent_outputripple_efficiency_energy_waveform_result_identity"
    noise_key = "noise_ac_transfer_inputreferred_psd_bandwidth_correlation_measure_owner_identity"
    subckt_key = "subckt_parameter_scope_include_precedence_nodealias_raw_log_generation_owner_mismatch_identity"
    step_key = "step_sweep_measure_row_plot_offset_timebase_raw_segment_owner_mismatch_identity"
    buck = run.get(buck_key)
    noise = run.get(noise_key)
    subckt = run.get(subckt_key)
    step = run.get(step_key)
    return (
        (buck is None or (isinstance(buck, Mapping) and _buck_ok(buck)))
        and (noise is None or (isinstance(noise, Mapping) and _noise_ok(noise)))
        and (subckt is None or (isinstance(subckt, Mapping) and _subckt_ok(subckt)))
        and (step is None or (isinstance(step, Mapping) and _step_ok(step)))
    )
