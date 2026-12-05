from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v49_review import STEPPED_RAW, SUBCKT, validate_ltspice_v49_run


PROMOTED_CASE_IDS = (
    "v49_source_tool_subckt_parameter_override_scope_expression_unit_pinorder_netlist_owner_mismatch",
    "v49_source_tool_raw_stepped_plot_offset_variable_table_endian_compression_run_owner_mismatch",
)


def _positive():
    subckt = "subckt-v49"; raw = "raw-v49"
    overrides = {"GAIN": "2*BASE", "RLOAD": "10k"}; scopes = {"GAIN": "instance", "RLOAD": "instance"}; units = {"GAIN": "1", "RLOAD": "ohm"}
    pins = ["IN", "OUT", "VCC", "0"]; lines = ["XU1 VIN VOUT VCC 0 AMP GAIN=2 RLOAD=10k", ".subckt AMP IN OUT VCC 0 params: GAIN=1 RLOAD=1k"]
    offsets = [0, 1024, 2048]; variables = ["time", "V(out)", "I(R1)"]
    return {
        SUBCKT: {
            "generation_id": subckt, **{key: subckt for key in ("override_generation_id", "scope_generation_id", "expression_generation_id", "unit_generation_id", "pin_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id")},
            "parameter_overrides": overrides, "parsed_parameter_overrides": overrides, "parameter_scopes": scopes, "parsed_parameter_scopes": scopes,
            "expression_units": units, "parsed_expression_units": units, "pin_order": pins, "parsed_pin_order": pins, "netlist_lines": lines, "parsed_netlist_lines": lines,
            "subckt_owner": "ltspice/subckt-test", "parsed_subckt_owner": "ltspice/subckt-test", "result_sha256": "3" * 64, "parsed_result_sha256": "3" * 64,
        },
        STEPPED_RAW: {
            "generation_id": raw, **{key: raw for key in ("plot_generation_id", "offset_generation_id", "variable_generation_id", "endian_generation_id", "compression_generation_id", "run_generation_id", "owner_generation_id", "result_generation_id")},
            "plot_offsets": offsets, "parsed_plot_offsets": offsets, "variable_table": variables, "parsed_variable_table": variables,
            "endianness": "little", "parsed_endianness": "little", "compression": "fastaccess", "parsed_compression": "fastaccess",
            "run_uuid": "run:test", "parsed_run_uuid": "run:test", "raw_owner": "ltspice/raw-test", "parsed_raw_owner": "ltspice/raw-test",
            "result_sha256": "4" * 64, "parsed_result_sha256": "4" * 64,
        },
    }


def test_v49_source_replay_identity(): assert validate_ltspice_v49_run(_positive()) is True


def test_v49_source_rejects_subckt_mutation():
    value = deepcopy(_positive()); value[SUBCKT].update({"parsed_parameter_scopes": {"GAIN": "global", "RLOAD": "model"}, "parsed_pin_order": ["OUT", "IN", "VCC", "0"], "parsed_subckt_owner": "ltspice/subckt-old"})
    assert validate_ltspice_v49_run(value) is False


def test_v49_source_rejects_stepped_raw_mutation():
    value = deepcopy(_positive()); value[STEPPED_RAW].update({"parsed_plot_offsets": [2048, 1024, 0], "parsed_variable_table": ["time", "I(R1)", "V(out)"], "parsed_endianness": "big", "parsed_raw_owner": "ltspice/raw-old"})
    assert validate_ltspice_v49_run(value) is False


def test_v49_source_rejects_self_consistent_noncanonical_replay():
    value = deepcopy(_positive()); value[SUBCKT]["parameter_scopes"] = value[SUBCKT]["parsed_parameter_scopes"] = {"GAIN": "global", "RLOAD": "model"}
    value[STEPPED_RAW]["endianness"] = value[STEPPED_RAW]["parsed_endianness"] = "big"
    assert validate_ltspice_v49_run(value) is False
