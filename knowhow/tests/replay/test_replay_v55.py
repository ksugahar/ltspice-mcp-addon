from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v55_review import RAW, SUBCKT, validate_ltspice_v55_run


PROMOTED_CASE_IDS = {
    "v55_source_tool_raw_endian_precision_flag_offset_variable_owner_mismatch",
    "v55_source_tool_subckt_parameteroverride_hierarchy_model_pinorder_netlist_owner_mismatch",
}


def _run() -> dict[str, object]:
    raw_generation = "raw-source-v55"
    subckt_generation = "subckt-source-v55"
    flags = ["complex", "forward"]
    variables = [{"index": 0, "name": "frequency", "unit": "Hz"}, {"index": 1, "name": "V(out)", "unit": "V"}]
    overrides = {"GAIN": 10.0, "BIAS": 0.65}
    hierarchy = ["XTOP", "XAMP"]
    models = {"Q1": "model:npn", "D1": "model:clamp"}
    pins = ["in", "out", "vcc", "0"]
    return {
        RAW: {
            "generation_id": raw_generation, **{field: raw_generation for field in ("endian_generation_id", "precision_generation_id", "flag_generation_id", "offset_generation_id", "variable_generation_id", "owner_generation_id", "result_generation_id")},
            "endianness": "little", "parsed_endianness": "little",
            "numeric_precision": "float64", "parsed_numeric_precision": "float64",
            "flags": flags, "parsed_flags": flags,
            "data_offset_bytes": 512, "parsed_data_offset_bytes": 512,
            "variable_table": variables, "parsed_variable_table": variables,
            "run_owner": "ltspice/raw:v55", "parsed_run_owner": "ltspice/raw:v55",
            "result_sha256": "7" * 64, "parsed_result_sha256": "7" * 64,
        },
        SUBCKT: {
            "generation_id": subckt_generation, **{field: subckt_generation for field in ("override_generation_id", "hierarchy_generation_id", "model_generation_id", "pin_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id")},
            "parameter_overrides": overrides, "parsed_parameter_overrides": overrides,
            "instance_hierarchy": hierarchy, "parsed_instance_hierarchy": hierarchy,
            "model_bindings": models, "parsed_model_bindings": models,
            "pin_order": pins, "parsed_pin_order": pins,
            "netlist_revision_sha256": "8" * 64, "parsed_netlist_revision_sha256": "8" * 64,
            "netlist_owner": "ltspice/netlist:v55", "parsed_netlist_owner": "ltspice/netlist:v55",
            "result_sha256": "9" * 64, "parsed_result_sha256": "9" * 64,
        },
    }


def test_v55_positive_identity_is_accepted() -> None:
    assert validate_ltspice_v55_run(_run()) is True


def test_v55_frozen_source_counterfactuals_are_rejected() -> None:
    value = deepcopy(_run())
    value[RAW].update({"parsed_endianness": "big", "parsed_run_owner": "ltspice/raw:stale"})
    value[SUBCKT].update({"parsed_pin_order": ["out", "in"], "parsed_netlist_owner": "ltspice/netlist:stale"})
    assert validate_ltspice_v55_run(value) is False


def test_v55_self_consistent_invalid_layout_and_hierarchy_are_rejected() -> None:
    value = deepcopy(_run())
    value[RAW]["data_offset_bytes"] = value[RAW]["parsed_data_offset_bytes"] = 510
    hierarchy = ["XAMP", "XAMP"]
    value[SUBCKT]["instance_hierarchy"] = value[SUBCKT]["parsed_instance_hierarchy"] = hierarchy
    assert validate_ltspice_v55_run(value) is False


def test_v55_malformed_values_reject_without_raising() -> None:
    value = deepcopy(_run())
    value[RAW]["variable_table"] = [{"index": [0]}]
    value[SUBCKT]["parameter_overrides"] = {"GAIN": [10.0]}
    assert validate_ltspice_v55_run(value) is False
