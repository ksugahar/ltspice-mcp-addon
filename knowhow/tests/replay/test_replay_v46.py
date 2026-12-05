from ltspice_knowhow.replay.ltspice_v46_review import validate_ltspice_v46_run


PROMOTED_CASE_IDS = (
    "v46_source_tool_subckt_include_path_case_restart_partial_raw_log_mismatch",
    "v46_source_tool_step_sweep_missing_row_measure_timeout_process_exit_mismatch",
)


def _positive():
    return {
        "subckt_v46_include_path_case_restart_partial_raw_log_identity": {
            "generation_id": "subckt-v46",
            "result_generation_id": "subckt-v46",
            "include_path_case": "models/Shared.lib",
            "result_include_path_case": "models/Shared.lib",
            "restart_index": 2,
            "result_restart_index": 2,
            "raw_partial": False,
            "result_raw_partial": False,
            "log_partial": False,
            "result_log_partial": False,
            "raw_status": "complete",
            "result_raw_status": "complete",
            "log_status": "complete",
            "result_log_status": "complete",
            "process_exit_code": 0,
            "result_process_exit_code": 0,
            "netlist_owner": "netlist/current",
            "result_netlist_owner": "netlist/current",
            "raw_sha256": "a" * 64,
            "result_raw_sha256": "a" * 64,
            "result_sha256": "b" * 64,
            "accepted_result_sha256": "b" * 64,
        },
        "step_v46_missing_row_measure_timeout_process_exit_identity": {
            "generation_id": "step-v46",
            "result_generation_id": "step-v46",
            "expected_row_count": 5,
            "result_expected_row_count": 5,
            "observed_row_count": 5,
            "result_observed_row_count": 5,
            "missing_row_indices": [],
            "result_missing_row_indices": [],
            "measure_status": "complete",
            "result_measure_status": "complete",
            "measure_timeout_s": 30.0,
            "result_measure_timeout_s": 30.0,
            "process_status": "exited_cleanly",
            "result_process_status": "exited_cleanly",
            "process_exit_code": 0,
            "result_process_exit_code": 0,
            "raw_partial": False,
            "result_raw_partial": False,
            "measure_owner": "measure/current",
            "result_measure_owner": "measure/current",
            "raw_sha256": "c" * 64,
            "result_raw_sha256": "c" * 64,
            "result_sha256": "d" * 64,
            "accepted_result_sha256": "d" * 64,
        },
    }


def test_v46_source_replay_identity():
    assert validate_ltspice_v46_run(_positive()) is True


def test_v46_source_rejects_missing_row_mutation():
    value = _positive()
    value["step_v46_missing_row_measure_timeout_process_exit_identity"]["result_observed_row_count"] = 4
    assert validate_ltspice_v46_run(value) is False
