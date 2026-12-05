from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v52_review import HIERARCHY, RAW_LAYOUT, validate_ltspice_v52_run


PROMOTED_CASE_IDS = {
    "v52_source_tool_raw_endian_fastaccess_variableoffset_precision_run_owner_mismatch",
    "v52_source_tool_hierarchical_netalias_pinorder_subckt_instance_scope_owner_mismatch",
}


def _run() -> dict[str, object]:
    generation = "ltspice-source-v52"
    generations = lambda names: {name: generation for name in names}
    variables = ["time", "V(out)", "I(R1)"]
    offsets = {"time": 0, "V(out)": 8, "I(R1)": 16}
    precision = {name: "float64" for name in variables}
    aliases = {"top/out": "top/xamp:n001", "top/sense": "top/xamp:n002"}
    return {
        RAW_LAYOUT: {
            "generation_id": generation, **generations(("endian_generation_id", "layout_generation_id", "offset_generation_id", "precision_generation_id", "owner_generation_id", "result_generation_id")),
            "endianness": "little", "parsed_endianness": "little", "fast_access": True, "parsed_fast_access": True,
            "variable_order": variables, "parsed_variable_order": variables,
            "variable_offsets_bytes": offsets, "parsed_variable_offsets_bytes": offsets,
            "variable_precision": precision, "parsed_variable_precision": precision,
            "run_owner": "ltspice/raw:v52", "parsed_run_owner": "ltspice/raw:v52",
            "result_sha256": "1" * 64, "parsed_result_sha256": "1" * 64,
        },
        HIERARCHY: {
            "generation_id": generation, **generations(("alias_generation_id", "pin_generation_id", "subckt_generation_id", "instance_generation_id", "scope_generation_id", "owner_generation_id", "result_generation_id")),
            "net_aliases": aliases, "parsed_net_aliases": aliases,
            "pin_order": ["in", "out", "vdd", "vss"], "parsed_pin_order": ["in", "out", "vdd", "vss"],
            "subcircuit_name": "AMP", "parsed_subcircuit_name": "AMP",
            "instance_path": "XTOP:XAMP", "parsed_instance_path": "XTOP:XAMP",
            "instance_scope": "top/xamp", "parsed_instance_scope": "top/xamp",
            "netlist_owner": "ltspice/netlist:v52", "parsed_netlist_owner": "ltspice/netlist:v52",
            "result_sha256": "2" * 64, "parsed_result_sha256": "2" * 64,
        },
    }


def test_v52_positive_identity_is_accepted() -> None:
    assert validate_ltspice_v52_run(_run()) is True


def test_v52_frozen_source_counterfactuals_are_rejected() -> None:
    value = deepcopy(_run())
    value[RAW_LAYOUT].update({"parsed_endianness": "big", "parsed_fast_access": False, "parsed_variable_offsets_bytes": {"time": 16, "V(out)": 8, "I(R1)": 0}, "parsed_run_owner": "ltspice/raw:foreign"})
    value[HIERARCHY].update({"parsed_net_aliases": {"top/out": "top/xother:n001"}, "parsed_pin_order": ["out", "in", "vss", "vdd"], "parsed_instance_scope": "top/xother", "parsed_netlist_owner": "ltspice/netlist:foreign"})
    assert validate_ltspice_v52_run(value) is False


def test_v52_self_consistent_invalid_offset_and_scope_are_rejected() -> None:
    value = deepcopy(_run())
    offsets = {"time": 0, "V(out)": 4, "I(R1)": 8}
    value[RAW_LAYOUT]["variable_offsets_bytes"] = value[RAW_LAYOUT]["parsed_variable_offsets_bytes"] = offsets
    value[HIERARCHY]["instance_scope"] = value[HIERARCHY]["parsed_instance_scope"] = "top/../outside"
    assert validate_ltspice_v52_run(value) is False
