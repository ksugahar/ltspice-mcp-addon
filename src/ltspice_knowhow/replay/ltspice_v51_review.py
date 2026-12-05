"""Transient-RAW and parameter-expression replay identity checks."""

from __future__ import annotations

import math
from collections.abc import Mapping

from .ltspice_v52_review import validate_ltspice_v52_run


RAW_TRANSIENT = "raw_transient_step_segment_table_samplecount_owner_identity"
PARAMETER = "parameter_suffix_token_scope_resolvedvalue_netlist_owner_identity"
SUFFIX_SCALE = {"": 1.0, "T": 1.0e12, "G": 1.0e9, "Meg": 1.0e6, "k": 1.0e3, "m": 1.0e-3, "u": 1.0e-6, "n": 1.0e-9, "p": 1.0e-12, "f": 1.0e-15}


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text)


def _generation(contract: Mapping[str, object], *names: str) -> bool:
    generation = str(contract.get("generation_id") or "")
    return bool(generation) and all(contract.get(name) == generation for name in names)


def _finite(values: object, *, length: int | None = None) -> bool:
    if not isinstance(values, list) or (length is not None and len(values) != length):
        return False
    return all(
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        for value in values
    )


def _raw_transient_ok(contract: Mapping[str, object]) -> bool:
    segments = contract.get("step_segments")
    times = contract.get("time_segments_s")
    variables = contract.get("variable_order")
    tables = contract.get("variable_tables")
    counts = contract.get("sample_counts")
    if not (
        isinstance(segments, list)
        and len(segments) >= 2
        and len(segments) == len(set(segments))
        and isinstance(times, list)
        and len(times) == len(segments)
        and isinstance(variables, list)
        and bool(variables)
        and len(variables) == len(set(variables))
        and isinstance(tables, Mapping)
        and set(tables) == set(segments)
        and isinstance(counts, list)
        and len(counts) == len(segments)
        and all(isinstance(count, int) and not isinstance(count, bool) and count >= 2 for count in counts)
    ):
        return False
    for index, segment in enumerate(segments):
        segment_times = times[index]
        table = tables.get(segment)
        if not (
            _finite(segment_times, length=counts[index])
            and float(segment_times[0]) == 0.0
            and all(float(left) < float(right) for left, right in zip(segment_times, segment_times[1:]))
            and isinstance(table, Mapping)
            and set(table) == set(variables)
            and all(_finite(table[variable], length=counts[index]) for variable in variables)
        ):
            return False
    return (
        _generation(
            contract,
            "time_generation_id", "segment_generation_id", "table_generation_id",
            "sample_count_generation_id", "owner_generation_id", "result_generation_id",
        )
        and contract.get("time_reset_at_segment_boundary") is True
        and contract.get("parsed_time_reset_at_segment_boundary") is True
        and contract.get("parsed_step_segments") == segments
        and contract.get("parsed_time_segments_s") == times
        and contract.get("parsed_variable_order") == variables
        and contract.get("parsed_variable_tables") == tables
        and contract.get("parsed_sample_counts") == counts
        and str(contract.get("run_owner") or "").startswith("ltspice/raw-transient-")
        and contract.get("parsed_run_owner") == contract.get("run_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def _token_value(token: object) -> float | None:
    if not isinstance(token, Mapping):
        return None
    numeric = str(token.get("numeric") or "")
    suffix = str(token.get("suffix") or "")
    scale = token.get("scale")
    if suffix not in SUFFIX_SCALE or not isinstance(scale, (int, float)) or isinstance(scale, bool):
        return None
    try:
        value = float(numeric)
    except ValueError:
        return None
    if not math.isfinite(value) or not math.isclose(float(scale), SUFFIX_SCALE[suffix], rel_tol=0.0, abs_tol=0.0):
        return None
    return value * float(scale)


def _parameter_ok(contract: Mapping[str, object]) -> bool:
    tokens = contract.get("suffix_tokens")
    resolved = contract.get("resolved_value")
    if not isinstance(tokens, list) or not tokens:
        return False
    values = [_token_value(token) for token in tokens]
    if any(value is None for value in values):
        return False
    expected = sum(float(value) for value in values if value is not None)
    return (
        _generation(
            contract,
            "expression_generation_id", "token_generation_id", "scope_generation_id",
            "resolved_generation_id", "owner_generation_id", "result_generation_id",
        )
        and bool(str(contract.get("parameter_name") or ""))
        and contract.get("parsed_parameter_name") == contract.get("parameter_name")
        and bool(str(contract.get("expression") or ""))
        and contract.get("parsed_expression") == contract.get("expression")
        and contract.get("parsed_suffix_tokens") == tokens
        and str(contract.get("scope") or "").startswith(("global", "subckt:"))
        and contract.get("parsed_scope") == contract.get("scope")
        and isinstance(resolved, (int, float))
        and not isinstance(resolved, bool)
        and math.isclose(float(resolved), expected, rel_tol=1.0e-12, abs_tol=1.0e-15)
        and contract.get("parsed_resolved_value") == resolved
        and str(contract.get("netlist_owner") or "").startswith("ltspice/netlist-")
        and contract.get("parsed_netlist_owner") == contract.get("netlist_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v51_run(run: Mapping[str, object]) -> bool:
    if not isinstance(run, Mapping):
        return False
    raw_transient = run.get(RAW_TRANSIENT)
    parameter = run.get(PARAMETER)
    if raw_transient is None and parameter is None:
        return validate_ltspice_v52_run(run)
    return (
        isinstance(raw_transient, Mapping)
        and isinstance(parameter, Mapping)
        and _raw_transient_ok(raw_transient)
        and _parameter_ok(parameter)
        and validate_ltspice_v52_run(run)
    )
