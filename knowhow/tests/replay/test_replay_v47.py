from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v47_review import validate_ltspice_v47_run


PROMOTED_CASE_IDS = (
    "v47_source_tool_include_library_dependency_graph_model_digest_owner_mismatch",
    "v47_source_tool_raw_log_netlist_run_uuid_sweep_tuple_order_mismatch",
)


def _positive():
    return {
        "include_v47_library_dependency_model_owner_identity": {
            "generation_id": "include-v47",
            "include_generation_id": "include-v47",
            "library_generation_id": "include-v47",
            "dependency_generation_id": "include-v47",
            "model_generation_id": "include-v47",
            "result_generation_id": "include-v47",
            "include_resolution": ["project/models/main.lib", "vendor/diodes.lib"],
            "parsed_include_resolution": ["project/models/main.lib", "vendor/diodes.lib"],
            "dependency_edges": [["top.net", "project/models/main.lib"], ["project/models/main.lib", "vendor/diodes.lib"]],
            "parsed_dependency_edges": [["top.net", "project/models/main.lib"], ["project/models/main.lib", "vendor/diodes.lib"]],
            "model_digests": {"DFAST": "6" * 64, "QSW": "7" * 64},
            "parsed_model_digests": {"DFAST": "6" * 64, "QSW": "7" * 64},
            "run_owner": "ltspice/run-v47",
            "parsed_run_owner": "ltspice/run-v47",
            "result_sha256": "8" * 64,
            "parsed_result_sha256": "8" * 64,
        },
        "replay_v47_raw_log_netlist_uuid_sweep_order_identity": {
            "generation_id": "replay-v47",
            "raw_generation_id": "replay-v47",
            "log_generation_id": "replay-v47",
            "netlist_generation_id": "replay-v47",
            "sweep_generation_id": "replay-v47",
            "result_generation_id": "replay-v47",
            "raw_run_uuid": "run-v47",
            "log_run_uuid": "run-v47",
            "netlist_run_uuid": "run-v47",
            "sweep_tuple_order": [["TEMP", 25.0], ["TEMP", 75.0], ["TEMP", 125.0]],
            "parsed_sweep_tuple_order": [["TEMP", 25.0], ["TEMP", 75.0], ["TEMP", 125.0]],
            "result_owner": "ltspice/result-v47",
            "parsed_result_owner": "ltspice/result-v47",
            "raw_sha256": "9" * 64,
            "parsed_raw_sha256": "9" * 64,
            "log_sha256": "a" * 64,
            "parsed_log_sha256": "a" * 64,
        },
    }


def test_v47_source_replay_identity():
    assert validate_ltspice_v47_run(_positive()) is True


def test_v47_source_rejects_include_dependency_model_and_owner_mutation():
    value = deepcopy(_positive())
    include = value["include_v47_library_dependency_model_owner_identity"]
    include["parsed_include_resolution"] = ["vendor/diodes.lib", "project/models/main.lib"]
    include["parsed_dependency_edges"] = [["top.net", "vendor/diodes.lib"]]
    include["parsed_model_digests"]["QSW"] = "b" * 64
    include["parsed_run_owner"] = "ltspice/run-old"
    assert validate_ltspice_v47_run(value) is False


def test_v47_source_rejects_raw_log_netlist_run_and_sweep_order_mutation():
    value = deepcopy(_positive())
    replay = value["replay_v47_raw_log_netlist_uuid_sweep_order_identity"]
    replay["log_run_uuid"] = "run-v47-other"
    replay["netlist_run_uuid"] = "run-v47-old"
    replay["parsed_sweep_tuple_order"] = [["TEMP", 125.0], ["TEMP", 75.0], ["TEMP", 25.0]]
    assert validate_ltspice_v47_run(value) is False
