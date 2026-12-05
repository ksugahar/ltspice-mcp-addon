from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v54_review import CONDITIONAL, STEPPED, validate_ltspice_v54_run


PROMOTED_CASE_IDS = {
    "v54_source_tool_raw_steppedplot_offset_pointcount_variablestride_run_owner_mismatch",
    "v54_source_tool_conditional_include_expression_paramscope_branch_netlist_owner_mismatch",
}


def _run() -> dict[str, object]:
    stepped_generation = "stepped-source-v54"
    conditional_generation = "conditional-source-v54"
    plots = [{"plot_offset_bytes": 0, "point_count": 3, "variable_stride": 4, "step_tuple": {"RLOAD": 10.0, "TEMP": 25.0}}, {"plot_offset_bytes": 96, "point_count": 2, "variable_stride": 4, "step_tuple": {"RLOAD": 20.0, "TEMP": 25.0}}]
    scope = {"TEMP": 125.0}
    return {
        STEPPED: {
            "generation_id": stepped_generation, **{field: stepped_generation for field in ("offset_generation_id", "point_generation_id", "stride_generation_id", "step_generation_id", "owner_generation_id", "result_generation_id")},
            "stepped_plots": plots, "parsed_stepped_plots": plots,
            "run_owner": "ltspice/raw:v54", "parsed_run_owner": "ltspice/raw:v54",
            "result_sha256": "3" * 64, "parsed_result_sha256": "3" * 64,
        },
        CONDITIONAL: {
            "generation_id": conditional_generation, **{field: conditional_generation for field in ("expression_generation_id", "scope_generation_id", "branch_generation_id", "model_generation_id", "owner_generation_id", "result_generation_id")},
            "include_expression": "TEMP>=100", "parsed_include_expression": "TEMP>=100",
            "parameter_scope": scope, "parsed_parameter_scope": scope,
            "expression_value": True, "parsed_expression_value": True,
            "selected_branch": "then", "parsed_selected_branch": "then",
            "included_model": "model:hot", "parsed_included_model": "model:hot",
            "netlist_owner": "ltspice/netlist:v54", "parsed_netlist_owner": "ltspice/netlist:v54",
            "result_sha256": "4" * 64, "parsed_result_sha256": "4" * 64,
        },
    }


def test_v54_positive_identity_is_accepted() -> None:
    assert validate_ltspice_v54_run(_run()) is True


def test_v54_frozen_source_counterfactuals_are_rejected() -> None:
    value = deepcopy(_run())
    value[STEPPED]["parsed_run_owner"] = "ltspice/raw:stale"
    value[CONDITIONAL]["parsed_selected_branch"] = "else"
    assert validate_ltspice_v54_run(value) is False


def test_v54_self_consistent_invalid_semantics_are_rejected() -> None:
    value = deepcopy(_run())
    value[STEPPED]["stepped_plots"] = value[STEPPED]["parsed_stepped_plots"] = [{"plot_offset_bytes": 1, "point_count": 3, "variable_stride": 4, "step_tuple": {"RLOAD": 10.0}}]
    value[CONDITIONAL]["selected_branch"] = value[CONDITIONAL]["parsed_selected_branch"] = "else"
    assert validate_ltspice_v54_run(value) is False


def test_v54_malformed_values_reject_without_raising() -> None:
    value = deepcopy(_run())
    value[STEPPED]["stepped_plots"] = [{"plot_offset_bytes": [0]}]
    value[CONDITIONAL]["parameter_scope"] = {"TEMP": [125.0]}
    assert validate_ltspice_v54_run(value) is False
