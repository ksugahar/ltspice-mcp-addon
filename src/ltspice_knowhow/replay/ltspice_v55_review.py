"""RAW-layout and subcircuit replay identity checks."""

from __future__ import annotations

import math
from collections.abc import Mapping

from .ltspice_v56_review import validate_ltspice_v56_run


RAW = "raw_binary_layout_variable_owner_identity"
SUBCKT = "subckt_override_hierarchy_model_pin_owner_identity"


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(character in "0123456789abcdef" for character in text)


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _generation(contract: Mapping[str, object], *fields: str) -> bool:
    generation = str(contract.get("generation_id") or "")
    return bool(generation) and all(contract.get(field) == generation for field in fields)


def _raw_ok(contract: Mapping[str, object]) -> bool:
    endianness = contract.get("endianness")
    precision = contract.get("numeric_precision")
    flags = contract.get("flags")
    offset = contract.get("data_offset_bytes")
    variables = contract.get("variable_table")
    flags_ok = (
        isinstance(flags, list) and bool(flags) and len(flags) == len(set(flags))
        and all(flag in {"real", "complex", "forward", "stepped"} for flag in flags)
        and not ({"real", "complex"} <= set(flags))
    )
    alignment = 8 if precision == "float64" else 4 if precision == "float32" else 0
    offset_ok = isinstance(offset, int) and not isinstance(offset, bool) and offset >= 0 and alignment > 0 and offset % alignment == 0
    variables_ok = isinstance(variables, list) and len(variables) >= 2
    names: list[str] = []
    if variables_ok:
        for expected_index, variable in enumerate(variables):
            if not (
                isinstance(variable, Mapping) and set(variable) == {"index", "name", "unit"}
                and variable.get("index") == expected_index
                and isinstance(variable.get("name"), str) and bool(variable.get("name"))
                and isinstance(variable.get("unit"), str) and bool(variable.get("unit"))
            ):
                variables_ok = False
                break
            names.append(variable["name"])
        variables_ok = variables_ok and len(names) == len(set(names))
        if variables_ok and "complex" in set(flags):
            variables_ok = names[0] == "frequency" and variables[0]["unit"] == "Hz"
    return (
        _generation(contract, "endian_generation_id", "precision_generation_id", "flag_generation_id", "offset_generation_id", "variable_generation_id", "owner_generation_id", "result_generation_id")
        and endianness in {"little", "big"} and contract.get("parsed_endianness") == endianness
        and precision in {"float32", "float64"} and contract.get("parsed_numeric_precision") == precision
        and flags_ok and contract.get("parsed_flags") == flags
        and offset_ok and contract.get("parsed_data_offset_bytes") == offset
        and variables_ok and contract.get("parsed_variable_table") == variables
        and str(contract.get("run_owner") or "").startswith("ltspice/raw:") and contract.get("parsed_run_owner") == contract.get("run_owner")
        and _digest(contract.get("result_sha256")) and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def _subckt_ok(contract: Mapping[str, object]) -> bool:
    overrides = contract.get("parameter_overrides")
    hierarchy = contract.get("instance_hierarchy")
    models = contract.get("model_bindings")
    pins = contract.get("pin_order")
    overrides_ok = (
        isinstance(overrides, Mapping) and bool(overrides)
        and all(isinstance(name, str) and name and _number(value) for name, value in overrides.items())
    )
    hierarchy_ok = (
        isinstance(hierarchy, list) and len(hierarchy) >= 2 and len(hierarchy) == len(set(hierarchy))
        and all(isinstance(instance, str) and instance.startswith("X") and len(instance) > 1 for instance in hierarchy)
    )
    models_ok = (
        isinstance(models, Mapping) and bool(models)
        and all(isinstance(device, str) and device and isinstance(model, str) and model.startswith("model:") and len(model) > len("model:") for device, model in models.items())
    )
    pins_ok = isinstance(pins, list) and len(pins) >= 2 and len(pins) == len(set(pins)) and all(isinstance(pin, str) and pin for pin in pins)
    return (
        _generation(contract, "override_generation_id", "hierarchy_generation_id", "model_generation_id", "pin_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id")
        and overrides_ok and contract.get("parsed_parameter_overrides") == overrides
        and hierarchy_ok and contract.get("parsed_instance_hierarchy") == hierarchy
        and models_ok and contract.get("parsed_model_bindings") == models
        and pins_ok and contract.get("parsed_pin_order") == pins
        and _digest(contract.get("netlist_revision_sha256")) and contract.get("parsed_netlist_revision_sha256") == contract.get("netlist_revision_sha256")
        and str(contract.get("netlist_owner") or "").startswith("ltspice/netlist:") and contract.get("parsed_netlist_owner") == contract.get("netlist_owner")
        and _digest(contract.get("result_sha256")) and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v55_run(run: Mapping[str, object]) -> bool:
    """Validate optional v55 source identities, requiring the pair when present."""
    if not isinstance(run, Mapping):
        return False
    raw = run.get(RAW)
    subckt = run.get(SUBCKT)
    if raw is None and subckt is None:
        return validate_ltspice_v56_run(run)
    return isinstance(raw, Mapping) and isinstance(subckt, Mapping) and _raw_ok(raw) and _subckt_ok(subckt) and validate_ltspice_v56_run(run)
