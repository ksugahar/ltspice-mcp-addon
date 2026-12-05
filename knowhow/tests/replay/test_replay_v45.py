from ltspice_knowhow.replay.ltspice_v45_review import validate_ltspice_v45_run

PROMOTED_CASE_IDS = (
    "v45_source_subckt_include_precedence_parameter_scope_node_alias_raw_log_owner_mismatch",
    "v45_source_step_sweep_measure_row_plot_offset_timebase_segment_result_owner_mismatch",
)


def _positive():
    return {
        "subckt_v45_include_precedence_parameter_scope_node_alias_identity": {
            "generation_id": "subckt-v45",
            "parsed_generation_id": "subckt-v45",
            "release_id": "LTSpice-2026.1",
            "parsed_release_id": "LTSpice-2026.1",
            "netlist_owner": "netlist/current",
            "parsed_netlist_owner": "netlist/current",
            "result_sha256": "b" * 64,
            "parsed_result_sha256": "b" * 64,
        },
        "step_v45_measure_row_plot_offset_timebase_segment_identity": {
            "generation_id": "step-v45",
            "parsed_generation_id": "step-v45",
            "release_id": "LTSpice-2026.1",
            "parsed_release_id": "LTSpice-2026.1",
            "measure_owner": "measure/current",
            "parsed_measure_owner": "measure/current",
            "result_sha256": "c" * 64,
            "parsed_result_sha256": "c" * 64,
        },
    }


def test_v45_source_release_owner_digest_identity():
    assert validate_ltspice_v45_run(_positive()) is True


def test_v45_source_rejects_release_mutation():
    run = _positive()
    run["step_v45_measure_row_plot_offset_timebase_segment_identity"]["parsed_release_id"] = "LTSpice-2025.4"
    assert validate_ltspice_v45_run(run) is False
