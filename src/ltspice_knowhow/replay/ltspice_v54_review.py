"""Stepped-RAW and conditional-include replay identity checks."""

from __future__ import annotations

import math
from collections.abc import Mapping

from .ltspice_v55_review import validate_ltspice_v55_run


STEPPED = "raw_steppedplot_offset_pointcount_variablestride_run_owner_identity"
CONDITIONAL = "conditional_include_expression_paramscope_branch_netlist_owner_identity"


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(character in "0123456789abcdef" for character in text)


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _generation(contract: Mapping[str, object], *fields: str) -> bool:
    generation = str(contract.get("generation_id") or "")
    return bool(generation) and all(contract.get(field) == generation for field in fields)


def _stepped_ok(contract: Mapping[str, object]) -> bool:
    plots = contract.get("stepped_plots")
    plots_ok = isinstance(plots, list) and bool(plots)
    expected_offset = 0
    step_keys: set[tuple[tuple[str, float], ...]] = set()
    if plots_ok:
        for plot in plots:
            if not isinstance(plot, Mapping) or set(plot) != {"plot_offset_bytes", "point_count", "variable_stride", "step_tuple"}:
                plots_ok = False
                break
            offset = plot["plot_offset_bytes"]
            points = plot["point_count"]
            stride = plot["variable_stride"]
            step = plot["step_tuple"]
            if not (
                isinstance(offset, int) and not isinstance(offset, bool) and offset == expected_offset
                and isinstance(points, int) and not isinstance(points, bool) and points > 0
                and isinstance(stride, int) and not isinstance(stride, bool) and stride > 0
                and isinstance(step, Mapping) and bool(step)
                and all(isinstance(name, str) and name and _number(value) for name, value in step.items())
            ):
                plots_ok = False
                break
            key = tuple(sorted((name, float(value)) for name, value in step.items()))
            if key in step_keys:
                plots_ok = False
                break
            step_keys.add(key)
            expected_offset += points * stride * 8
    return (
        _generation(contract, "offset_generation_id", "point_generation_id", "stride_generation_id", "step_generation_id", "owner_generation_id", "result_generation_id")
        and plots_ok and contract.get("parsed_stepped_plots") == plots
        and str(contract.get("run_owner") or "").startswith("ltspice/raw:") and contract.get("parsed_run_owner") == contract.get("run_owner")
        and _digest(contract.get("result_sha256")) and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def _conditional_ok(contract: Mapping[str, object]) -> bool:
    scope = contract.get("parameter_scope")
    expression = contract.get("include_expression")
    temperature = scope.get("TEMP") if isinstance(scope, Mapping) else None
    expression_value = _number(temperature) and float(temperature) >= 100.0
    expected_branch = "then" if expression_value else "else"
    expected_model = "model:hot" if expression_value else "model:cold"
    return (
        _generation(contract, "expression_generation_id", "scope_generation_id", "branch_generation_id", "model_generation_id", "owner_generation_id", "result_generation_id")
        and expression == "TEMP>=100" and contract.get("parsed_include_expression") == expression
        and isinstance(scope, Mapping) and set(scope) == {"TEMP"} and _number(temperature) and contract.get("parsed_parameter_scope") == scope
        and isinstance(contract.get("expression_value"), bool) and contract.get("expression_value") == expression_value and contract.get("parsed_expression_value") == expression_value
        and contract.get("selected_branch") == expected_branch and contract.get("parsed_selected_branch") == expected_branch
        and contract.get("included_model") == expected_model and contract.get("parsed_included_model") == expected_model
        and str(contract.get("netlist_owner") or "").startswith("ltspice/netlist:") and contract.get("parsed_netlist_owner") == contract.get("netlist_owner")
        and _digest(contract.get("result_sha256")) and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v54_run(run: Mapping[str, object]) -> bool:
    """Validate optional v54 source identities, requiring the pair when present."""
    if not isinstance(run, Mapping):
        return False
    stepped = run.get(STEPPED)
    conditional = run.get(CONDITIONAL)
    if stepped is None and conditional is None:
        return validate_ltspice_v55_run(run)
    return isinstance(stepped, Mapping) and isinstance(conditional, Mapping) and _stepped_ok(stepped) and _conditional_ok(conditional) and validate_ltspice_v55_run(run)
