from copy import deepcopy
import math

from ltspice_knowhow.replay.ltspice_startup_device_review import DEVICE, STARTUP, validate_ltspice_v60_run


CASE_IDS = {
    "v60_source_tool_startup_uic_initialcondition_operatingpoint_timestep_waveform_run_owner_mismatch",
    "v60_source_tool_device_operatingpoint_model_instance_temperature_bias_log_netlist_owner_mismatch",
}


def _row(name, fields, values, digit):
    return {"generation_id": name, **{field: name for field in fields}, **values, **{"replayed_" + key: value for key, value in values.items()}, "result_sha256": digit * 64, "replayed_result_sha256": digit * 64}


def _run():
    times = [0.0, 1e-4, 2e-4, 3e-4]
    source, initial, tau = 5.0, 1.0, 1e-3
    startup = {
        "use_uic": True, "initial_conditions": {"V(out)": initial},
        "operating_point_policy": "skipped_by_uic", "source_voltage_v": source,
        "time_constant_s": tau, "waveform_time_s": times,
        "accepted_timestep_s": [1e-4, 1e-4, 1e-4], "maximum_timestep_s": 1e-4,
        "waveform_voltage_v": [source + (initial - source) * math.exp(-time / tau) for time in times],
        "run_id": "run:test", "run_owner": "ltspice/run:test",
    }
    temperature_c = 27.0
    thermal_voltage = 1.380649e-23 * (temperature_c + 273.15) / 1.602176634e-19
    collector_current, beta, early_voltage = 1e-3, 100.0, 100.0
    gm = collector_current / thermal_voltage
    device = {
        "device_type": "bjt_npn", "model_revision_sha256": "4" * 64,
        "instance_id": "Q1", "temperature_c": temperature_c,
        "terminal_bias_v": {"vbe": 0.7, "vce": 5.0, "vbc": -4.3},
        "collector_current_a": collector_current, "forward_beta": beta,
        "early_voltage_v": early_voltage, "thermal_voltage_v": thermal_voltage,
        "logged_transconductance_s": gm, "logged_input_resistance_ohm": beta / gm,
        "logged_output_conductance_s": collector_current / early_voltage,
        "netlist_revision_sha256": "5" * 64, "netlist_owner": "ltspice/netlist:test",
    }
    return {
        STARTUP: _row("startup", ("uic_generation_id", "initialcondition_generation_id", "operatingpoint_generation_id", "timestep_generation_id", "waveform_generation_id", "run_generation_id", "owner_generation_id", "result_generation_id"), startup, "3"),
        DEVICE: _row("device", ("model_generation_id", "instance_generation_id", "temperature_generation_id", "bias_generation_id", "log_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id"), device, "6"),
    }


def test_v60_case_ids_are_frozen():
    assert len(CASE_IDS) == 2


def test_v60_positive_identities_are_accepted():
    assert validate_ltspice_v60_run(_run())


def test_v60_frozen_replay_mutations_are_rejected():
    value = deepcopy(_run())
    value[STARTUP].update(replayed_use_uic=False, replayed_initial_conditions={"V(out)": 99.0}, replayed_operating_point_policy="solved", replayed_accepted_timestep_s=[9.0], replayed_waveform_voltage_v=[99.0], replayed_run_owner="ltspice/run:stale")
    value[DEVICE].update(replayed_model_revision_sha256="f" * 64, replayed_instance_id="QST", replayed_temperature_c=-273.15, replayed_terminal_bias_v={"vbe": 9.0}, replayed_logged_transconductance_s=99.0, replayed_netlist_owner="ltspice/netlist:stale")
    assert not validate_ltspice_v60_run(value)


def test_v60_self_consistent_replay_contradictions_are_rejected():
    value = deepcopy(_run())
    value[STARTUP]["waveform_voltage_v"] = value[STARTUP]["replayed_waveform_voltage_v"] = [9.0] * 4
    value[DEVICE]["logged_transconductance_s"] = value[DEVICE]["replayed_logged_transconductance_s"] = 99.0
    assert not validate_ltspice_v60_run(value)
