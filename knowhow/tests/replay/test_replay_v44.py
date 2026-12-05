from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v44_review import validate_ltspice_v44_run


SUBCKT_CASE = "v44_source_subckt_parameter_scope_include_precedence_nodealias_raw_log_generation_owner_mismatch"
STEP_CASE = "v44_source_step_sweep_measure_row_plot_offset_timebase_raw_segment_owner_mismatch"


def _source():
    subckt_generation = "source-subckt-844"
    subckt_fields = {
        "parameter_scope": "instance>subckt>global",
        "include_precedence": ["project/lib", "shared/lib"],
        "node_alias_map": {"out": "n001", "sense": "n002"},
        "raw_plot_name": "Transient Analysis", "log_plot_name": "Transient Analysis",
    }
    subckt = {
        "source_subckt_generation_id": subckt_generation,
        **{name: subckt_generation for name in ("parameter_subckt_generation_id", "include_subckt_generation_id", "nodealias_subckt_generation_id", "raw_subckt_generation_id", "log_subckt_generation_id", "result_subckt_generation_id")},
        **subckt_fields, **{f"parsed_{name}": value for name, value in subckt_fields.items()},
        "netlist_owner": "ltspice/netlist-844", "parsed_netlist_owner": "ltspice/netlist-844",
        "result_owner": "ltspice/result-844", "parsed_result_owner": "ltspice/result-844",
        "raw_sha256": "5" * 64, "parsed_raw_sha256": "5" * 64,
        "result_sha256": "6" * 64, "parsed_result_sha256": "6" * 64,
    }
    step_generation = "source-step-844"
    step_fields = {"step_row_index": 2, "plot_offset_s": 2e-6, "timebase_start_s": 0.0, "timebase_stop_s": 1e-4, "raw_segment_index": 2}
    step = {
        "source_step_generation_id": step_generation,
        **{name: step_generation for name in ("step_measure_generation_id", "plot_offset_step_generation_id", "timebase_step_generation_id", "raw_segment_step_generation_id", "result_step_generation_id")},
        **step_fields, **{f"parsed_{name}": value for name, value in step_fields.items()},
        "measure_owner": "ltspice/measure-844", "parsed_measure_owner": "ltspice/measure-844",
        "result_owner": "ltspice/result-844", "parsed_result_owner": "ltspice/result-844",
        "raw_sha256": "7" * 64, "parsed_raw_sha256": "7" * 64,
        "result_sha256": "8" * 64, "parsed_result_sha256": "8" * 64,
    }
    return {
        "subckt_parameter_scope_include_precedence_nodealias_raw_log_generation_owner_mismatch_identity": subckt,
        "step_sweep_measure_row_plot_offset_timebase_raw_segment_owner_mismatch_identity": step,
    }


def test_v44_source_positive_subckt_and_step_closure():
    assert validate_ltspice_v44_run(_source()) is True


def test_v44_source_rejects_subckt_owner_mismatch():
    run = _source()
    run["subckt_parameter_scope_include_precedence_nodealias_raw_log_generation_owner_mismatch_identity"]["parsed_netlist_owner"] = "ltspice/old"
    assert validate_ltspice_v44_run(run) is False


def test_v44_source_rejects_step_segment_mismatch():
    run = deepcopy(_source())
    run["step_sweep_measure_row_plot_offset_timebase_raw_segment_owner_mismatch_identity"]["parsed_raw_segment_index"] = 99
    assert validate_ltspice_v44_run(run) is False


assert SUBCKT_CASE and STEP_CASE
