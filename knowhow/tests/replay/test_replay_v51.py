from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v51_review import PARAMETER, RAW_TRANSIENT, validate_ltspice_v51_run


CASE_IDS = {
    "v51_source_tool_raw_transient_time_reset_step_segment_variable_samplecount_owner_mismatch",
    "v51_source_tool_parameter_expression_suffix_token_scope_resolvedvalue_netlist_owner_mismatch",
}


def _generation(prefix: str, names: tuple[str, ...]) -> dict[str, str]:
    return {"generation_id": prefix, **{name: prefix for name in names}}


def _run():
    segments = ["step:R=1k", "step:R=2k"]
    times = [[0.0, 1.0, 2.0], [0.0, 1.0, 2.0]]
    tables = {
        "step:R=1k": {"V(out)": [0.0, 0.5, 1.0]},
        "step:R=2k": {"V(out)": [0.0, 0.25, 0.5]},
    }
    raw = {
        **_generation("raw-v51-test", (
            "time_generation_id", "segment_generation_id", "table_generation_id",
            "sample_count_generation_id", "owner_generation_id", "result_generation_id",
        )),
        "step_segments": segments, "parsed_step_segments": segments,
        "time_segments_s": times, "parsed_time_segments_s": times,
        "variable_order": ["V(out)"], "parsed_variable_order": ["V(out)"],
        "variable_tables": tables, "parsed_variable_tables": tables,
        "sample_counts": [3, 3], "parsed_sample_counts": [3, 3],
        "time_reset_at_segment_boundary": True, "parsed_time_reset_at_segment_boundary": True,
        "run_owner": "ltspice/raw-transient-v51-test",
        "parsed_run_owner": "ltspice/raw-transient-v51-test",
        "result_sha256": "c" * 64, "parsed_result_sha256": "c" * 64,
    }
    tokens = [
        {"numeric": "10", "suffix": "k", "scale": 1000.0},
        {"numeric": "5", "suffix": "m", "scale": 0.001},
    ]
    parameter = {
        **_generation("param-v51-test", (
            "expression_generation_id", "token_generation_id", "scope_generation_id",
            "resolved_generation_id", "owner_generation_id", "result_generation_id",
        )),
        "parameter_name": "RLOAD", "parsed_parameter_name": "RLOAD",
        "expression": "10k + 5m", "parsed_expression": "10k + 5m",
        "suffix_tokens": tokens, "parsed_suffix_tokens": tokens,
        "scope": "subckt:amp", "parsed_scope": "subckt:amp",
        "resolved_value": 10000.005, "parsed_resolved_value": 10000.005,
        "netlist_owner": "ltspice/netlist-v51-test",
        "parsed_netlist_owner": "ltspice/netlist-v51-test",
        "result_sha256": "d" * 64, "parsed_result_sha256": "d" * 64,
    }
    return {RAW_TRANSIENT: raw, PARAMETER: parameter}


def test_v51_source_replay_identity():
    assert validate_ltspice_v51_run(_run()) is True


def test_v51_source_rejects_raw_transient_mutation():
    value = deepcopy(_run())
    value[RAW_TRANSIENT]["parsed_time_reset_at_segment_boundary"] = False
    assert validate_ltspice_v51_run(value) is False


def test_v51_source_rejects_parameter_suffix_mutation():
    value = deepcopy(_run())
    value[PARAMETER]["parsed_suffix_tokens"][0]["suffix"] = "Meg"
    assert validate_ltspice_v51_run(value) is False
