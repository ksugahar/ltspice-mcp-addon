from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v48_review import PWL, SCHEMATIC, validate_ltspice_v48_run


PROMOTED_CASE_IDS = (
    "v48_source_tool_asc_symbol_pin_order_net_alias_netlist_line_mapping_owner_mismatch",
    "v48_source_tool_pwl_time_value_duplicate_sort_compression_raw_owner_mismatch",
)


def _positive():
    schematic = "schematic-v48"
    pwl = "pwl-v48"
    pins = {"U1": ["IN+", "IN-", "OUT", "V+", "V-"]}
    aliases = {"N001": "VIN", "N002": "VOUT"}
    lines = ["XU1 VIN 0 VOUT VCC VEE OPAMP", "R1 VOUT 0 10k"]
    source = [[0.0, 0.0], [1.0e-3, 1.0], [1.0e-3, 2.0], [2.0e-3, 0.0]]
    canonical = [[0.0, 0.0], [1.0e-3, 2.0], [2.0e-3, 0.0]]
    return {
        SCHEMATIC: {
            "generation_id": schematic, **{key: schematic for key in ("symbol_generation_id", "pin_generation_id", "alias_generation_id", "netlist_generation_id", "line_generation_id", "owner_generation_id", "result_generation_id")},
            "symbol_pin_order": pins, "parsed_symbol_pin_order": pins,
            "net_aliases": aliases, "parsed_net_aliases": aliases,
            "emitted_netlist_lines": lines, "parsed_netlist_lines": lines,
            "schematic_owner": "ltspice/schematic-v48", "parsed_schematic_owner": "ltspice/schematic-v48",
            "result_sha256": "3" * 64, "parsed_result_sha256": "3" * 64,
        },
        PWL: {
            "generation_id": pwl, **{key: pwl for key in ("duplicate_generation_id", "sort_generation_id", "compression_generation_id", "raw_generation_id", "owner_generation_id", "result_generation_id")},
            "duplicate_time_policy": "last_value_wins", "parsed_duplicate_time_policy": "last_value_wins",
            "source_points": source, "parsed_source_points": source,
            "sorted_points": canonical, "parsed_sorted_points": canonical,
            "compressed_points": canonical, "parsed_compressed_points": canonical,
            "raw_rows": canonical, "parsed_raw_rows": canonical,
            "source_owner": "ltspice/pwl-v48", "parsed_source_owner": "ltspice/pwl-v48",
            "result_sha256": "4" * 64, "parsed_result_sha256": "4" * 64,
        },
    }


def test_v48_source_replay_identity():
    assert validate_ltspice_v48_run(_positive()) is True


def test_v48_source_rejects_schematic_mapping_mutation():
    value = deepcopy(_positive())
    value[SCHEMATIC].update({"parsed_symbol_pin_order": {"U1": ["OUT", "IN+", "IN-"]}, "parsed_net_aliases": {"N001": "VOUT"}, "parsed_netlist_lines": ["XU1 VOUT 0 VIN OPAMP"], "parsed_schematic_owner": "ltspice/schematic-old"})
    assert validate_ltspice_v48_run(value) is False


def test_v48_source_rejects_pwl_mapping_mutation():
    value = deepcopy(_positive())
    value[PWL].update({"parsed_duplicate_time_policy": "first_value_wins", "parsed_sorted_points": [[0.0, 0.0], [1.0e-3, 1.0]], "parsed_compressed_points": [[0.0, 0.0]], "parsed_raw_rows": [[0.0, 0.0]], "parsed_source_owner": "ltspice/pwl-old"})
    assert validate_ltspice_v48_run(value) is False


def test_v48_source_rejects_self_consistent_wrong_duplicate_policy():
    value = deepcopy(_positive())
    value[PWL]["duplicate_time_policy"] = value[PWL]["parsed_duplicate_time_policy"] = "first_value_wins"
    assert validate_ltspice_v48_run(value) is False
