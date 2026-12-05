"""Subcircuit and stepped-RAW replay identity checks."""

from __future__ import annotations

from collections.abc import Mapping


SUBCKT = "subckt_parameter_override_scope_expression_unit_pinorder_netlist_owner_identity"
STEPPED_RAW = "raw_stepped_plot_offset_variable_table_endian_compression_run_owner_identity"


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text)


def _generation(contract: Mapping[str, object], *names: str) -> bool:
    value = str(contract.get("generation_id") or "")
    return bool(value) and all(contract.get(name) == value for name in names)


def _subckt_ok(contract: Mapping[str, object]) -> bool:
    overrides = contract.get("parameter_overrides"); scopes = contract.get("parameter_scopes"); units = contract.get("expression_units")
    pins = contract.get("pin_order"); lines = contract.get("netlist_lines")
    return (
        _generation(contract, "override_generation_id", "scope_generation_id", "expression_generation_id", "unit_generation_id", "pin_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id")
        and isinstance(overrides, Mapping) and bool(overrides) and all(isinstance(name, str) and name and isinstance(expression, str) and expression for name, expression in overrides.items()) and contract.get("parsed_parameter_overrides") == overrides
        and isinstance(scopes, Mapping) and set(scopes) == set(overrides) and all(scope == "instance" for scope in scopes.values()) and contract.get("parsed_parameter_scopes") == scopes
        and isinstance(units, Mapping) and set(units) == set(overrides) and all(unit in {"1", "ohm", "farad", "henry", "volt", "ampere"} for unit in units.values()) and contract.get("parsed_expression_units") == units
        and isinstance(pins, list) and bool(pins) and len(pins) == len(set(pins)) and all(isinstance(pin, str) and pin for pin in pins) and contract.get("parsed_pin_order") == pins
        and isinstance(lines, list) and len(lines) >= 2 and all(isinstance(line, str) and line.strip() for line in lines) and contract.get("parsed_netlist_lines") == lines
        and str(contract.get("subckt_owner") or "").startswith("ltspice/subckt-") and contract.get("parsed_subckt_owner") == contract.get("subckt_owner")
        and _digest(contract.get("result_sha256")) and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def _stepped_raw_ok(contract: Mapping[str, object]) -> bool:
    offsets = contract.get("plot_offsets"); variables = contract.get("variable_table")
    return (
        _generation(contract, "plot_generation_id", "offset_generation_id", "variable_generation_id", "endian_generation_id", "compression_generation_id", "run_generation_id", "owner_generation_id", "result_generation_id")
        and isinstance(offsets, list) and len(offsets) >= 2 and all(isinstance(offset, int) and not isinstance(offset, bool) and offset >= 0 for offset in offsets) and all(left < right for left, right in zip(offsets, offsets[1:])) and contract.get("parsed_plot_offsets") == offsets
        and isinstance(variables, list) and bool(variables) and len(variables) == len(set(variables)) and variables[0].lower() == "time" and all(isinstance(variable, str) and variable for variable in variables) and contract.get("parsed_variable_table") == variables
        and contract.get("endianness") == contract.get("parsed_endianness") == "little"
        and contract.get("compression") == contract.get("parsed_compression") == "fastaccess"
        and str(contract.get("run_uuid") or "").startswith("run:") and contract.get("parsed_run_uuid") == contract.get("run_uuid")
        and str(contract.get("raw_owner") or "").startswith("ltspice/raw-") and contract.get("parsed_raw_owner") == contract.get("raw_owner")
        and _digest(contract.get("result_sha256")) and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v49_run(run: Mapping[str, object]) -> bool:
    if not isinstance(run, Mapping): return False
    subckt = run.get(SUBCKT); stepped_raw = run.get(STEPPED_RAW)
    if subckt is None and stepped_raw is None: return True
    return isinstance(subckt, Mapping) and isinstance(stepped_raw, Mapping) and _subckt_ok(subckt) and _stepped_raw_ok(stepped_raw)
