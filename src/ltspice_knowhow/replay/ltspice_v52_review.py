"""RAW-layout and hierarchical-netlist replay identity checks."""

from __future__ import annotations

from collections.abc import Mapping

from .ltspice_v53_review import validate_ltspice_v53_run


RAW_LAYOUT = "raw_endian_fastaccess_variableoffset_precision_run_owner_identity"
HIERARCHY = "hierarchical_netalias_pinorder_subckt_instance_scope_owner_identity"
_WIDTHS = {"float32": 4, "float64": 8}


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text)


def _generation(contract: Mapping[str, object], *names: str) -> bool:
    generation = str(contract.get("generation_id") or "")
    return bool(generation) and all(contract.get(name) == generation for name in names)


def _raw_layout_ok(contract: Mapping[str, object]) -> bool:
    variables = contract.get("variable_order")
    offsets = contract.get("variable_offsets_bytes")
    precision = contract.get("variable_precision")
    if not (
        isinstance(variables, list) and bool(variables) and len(variables) == len(set(variables))
        and all(isinstance(name, str) and bool(name) for name in variables)
        and isinstance(offsets, Mapping) and set(offsets) == set(variables)
        and isinstance(precision, Mapping) and set(precision) == set(variables)
        and all(precision[name] in _WIDTHS for name in variables)
    ):
        return False
    expected: dict[str, int] = {}
    cursor = 0
    for name in variables:
        expected[name] = cursor
        cursor += _WIDTHS[str(precision[name])]
    return (
        _generation(contract, "endian_generation_id", "layout_generation_id", "offset_generation_id", "precision_generation_id", "owner_generation_id", "result_generation_id")
        and contract.get("endianness") in {"little", "big"}
        and isinstance(contract.get("fast_access"), bool)
        and offsets == expected
        and contract.get("parsed_endianness") == contract.get("endianness")
        and contract.get("parsed_fast_access") == contract.get("fast_access")
        and contract.get("parsed_variable_order") == variables
        and contract.get("parsed_variable_offsets_bytes") == offsets
        and contract.get("parsed_variable_precision") == precision
        and str(contract.get("run_owner") or "").startswith("ltspice/raw:")
        and contract.get("parsed_run_owner") == contract.get("run_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def _hierarchy_ok(contract: Mapping[str, object]) -> bool:
    aliases = contract.get("net_aliases")
    pins = contract.get("pin_order")
    subcircuit = str(contract.get("subcircuit_name") or "")
    instance = str(contract.get("instance_path") or "")
    scope = str(contract.get("instance_scope") or "")
    valid_scope = bool(scope) and not scope.startswith("/") and ".." not in scope.replace("\\", "/").split("/")
    return (
        _generation(contract, "alias_generation_id", "pin_generation_id", "subckt_generation_id", "instance_generation_id", "scope_generation_id", "owner_generation_id", "result_generation_id")
        and isinstance(aliases, Mapping) and bool(aliases)
        and all(isinstance(left, str) and isinstance(right, str) and left and right for left, right in aliases.items())
        and isinstance(pins, list) and bool(pins) and len(pins) == len(set(pins))
        and all(isinstance(pin, str) and bool(pin) for pin in pins)
        and bool(subcircuit) and instance.startswith("X") and valid_scope
        and contract.get("parsed_net_aliases") == aliases
        and contract.get("parsed_pin_order") == pins
        and contract.get("parsed_subcircuit_name") == subcircuit
        and contract.get("parsed_instance_path") == instance
        and contract.get("parsed_instance_scope") == scope
        and str(contract.get("netlist_owner") or "").startswith("ltspice/netlist:")
        and contract.get("parsed_netlist_owner") == contract.get("netlist_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v52_run(run: Mapping[str, object]) -> bool:
    if not isinstance(run, Mapping):
        return False
    raw_layout = run.get(RAW_LAYOUT)
    hierarchy = run.get(HIERARCHY)
    if raw_layout is None and hierarchy is None:
        return validate_ltspice_v53_run(run)
    return isinstance(raw_layout, Mapping) and isinstance(hierarchy, Mapping) and _raw_layout_ok(raw_layout) and _hierarchy_ok(hierarchy) and validate_ltspice_v53_run(run)
