from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v56_review import MEASURE, MODEL, validate_ltspice_v56_run


PROMOTED_CASE_IDS = {
    "v56_source_tool_measure_step_parameter_order_unit_status_run_owner_mismatch",
    "v56_source_tool_model_parameter_inheritance_temperature_corner_netlist_owner_mismatch",
}


def _run() -> dict[str, object]:
    measure_generation = "measure-source-v56"
    model_generation = "model-source-v56"
    steps = [
        {"step_index": 0, "parameter_tuple": [{"name": "RLOAD", "value": 10.0, "unit": "ohm"}, {"name": "VIN", "value": 5.0, "unit": "V"}], "measurement_name": "gain", "result_value": 0.8, "result_unit": "V/V", "status": "success"},
        {"step_index": 1, "parameter_tuple": [{"name": "RLOAD", "value": 20.0, "unit": "ohm"}, {"name": "VIN", "value": 5.0, "unit": "V"}], "measurement_name": "gain", "result_value": 0.9, "result_unit": "V/V", "status": "success"},
    ]
    base = {"IS": 1.0e-14, "BF": 100.0, "VAF": 80.0}
    overrides = {"BF": 150.0}
    resolved = {**base, **overrides}
    return {
        MEASURE: {
            "generation_id": measure_generation, **{field: measure_generation for field in ("parameter_generation_id", "order_generation_id", "unit_generation_id", "status_generation_id", "run_generation_id", "owner_generation_id", "result_generation_id")},
            "steps": steps, "replayed_steps": steps,
            "run_id": "run:measure-v56", "replayed_run_id": "run:measure-v56",
            "run_owner": "ltspice/run:measure-v56", "replayed_run_owner": "ltspice/run:measure-v56",
            "result_sha256": "c" * 64, "replayed_result_sha256": "c" * 64,
        },
        MODEL: {
            "generation_id": model_generation, **{field: model_generation for field in ("base_generation_id", "override_generation_id", "resolved_generation_id", "temperature_generation_id", "corner_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id")},
            "base_parameters": base, "replayed_base_parameters": base,
            "instance_overrides": overrides, "replayed_instance_overrides": overrides,
            "resolved_parameters": resolved, "replayed_resolved_parameters": resolved,
            "temperature_c": 27.0, "replayed_temperature_c": 27.0,
            "corner": "typical", "replayed_corner": "typical",
            "model_revision_sha256": "d" * 64, "replayed_model_revision_sha256": "d" * 64,
            "netlist_owner": "ltspice/netlist:model-v56", "replayed_netlist_owner": "ltspice/netlist:model-v56",
            "result_sha256": "e" * 64, "replayed_result_sha256": "e" * 64,
        },
    }


def test_v56_positive_identity_is_accepted() -> None:
    assert validate_ltspice_v56_run(_run()) is True


def test_v56_frozen_source_counterfactuals_are_rejected() -> None:
    value = deepcopy(_run())
    value[MEASURE].update({"replayed_steps": list(reversed(value[MEASURE]["steps"])), "replayed_run_owner": "ltspice/run:stale"})
    value[MODEL].update({"replayed_resolved_parameters": {"BF": 50.0}, "replayed_netlist_owner": "ltspice/netlist:stale"})
    assert validate_ltspice_v56_run(value) is False


def test_v56_self_consistent_bad_step_order_and_status_are_rejected() -> None:
    value = deepcopy(_run())
    steps = list(reversed(value[MEASURE]["steps"]))
    steps[0] = {**steps[0], "status": "failed"}
    value[MEASURE]["steps"] = value[MEASURE]["replayed_steps"] = steps
    assert validate_ltspice_v56_run(value) is False


def test_v56_self_consistent_bad_parameter_inheritance_is_rejected() -> None:
    value = deepcopy(_run())
    bad = {"IS": 1.0e-14, "BF": 50.0, "VAF": 80.0}
    value[MODEL]["resolved_parameters"] = value[MODEL]["replayed_resolved_parameters"] = bad
    assert validate_ltspice_v56_run(value) is False
