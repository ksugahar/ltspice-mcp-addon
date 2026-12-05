"""Stepped-measure and model-inheritance replay identity checks."""

from __future__ import annotations

import math
from collections.abc import Mapping

from .ltspice_v57_review import validate_ltspice_v57_run


MEASURE = "measure_step_parameter_order_unit_status_run_owner_identity"
MODEL = "model_parameter_inheritance_temperature_corner_netlist_owner_identity"


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(character in "0123456789abcdef" for character in text)


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _generation(contract: Mapping[str, object], *fields: str) -> bool:
    generation = str(contract.get("generation_id") or "")
    return bool(generation) and all(contract.get(field) == generation for field in fields)


def _parameter_tuple_ok(value: object, expected_names: list[str] | None) -> tuple[bool, list[str]]:
    if not isinstance(value, list) or not value:
        return False, []
    names: list[str] = []
    for parameter in value:
        if not (
            isinstance(parameter, Mapping)
            and set(parameter) == {"name", "value", "unit"}
            and isinstance(parameter.get("name"), str)
            and bool(parameter.get("name"))
            and _number(parameter.get("value"))
            and isinstance(parameter.get("unit"), str)
            and bool(parameter.get("unit"))
        ):
            return False, []
        names.append(parameter["name"])
    valid = len(names) == len(set(names)) and (expected_names is None or names == expected_names)
    return valid, names


def _measure_ok(contract: Mapping[str, object]) -> bool:
    steps = contract.get("steps")
    steps_ok = isinstance(steps, list) and bool(steps)
    expected_names: list[str] | None = None
    measurement_name = ""
    result_unit = ""
    if steps_ok:
        for expected_index, step in enumerate(steps):
            if not isinstance(step, Mapping):
                steps_ok = False
                break
            parameters_ok, names = _parameter_tuple_ok(step.get("parameter_tuple"), expected_names)
            expected_names = names if expected_names is None else expected_names
            current_measurement = step.get("measurement_name")
            current_unit = step.get("result_unit")
            if expected_index == 0:
                measurement_name = current_measurement if isinstance(current_measurement, str) else ""
                result_unit = current_unit if isinstance(current_unit, str) else ""
            steps_ok = (
                parameters_ok
                and step.get("step_index") == expected_index
                and isinstance(current_measurement, str)
                and bool(current_measurement)
                and current_measurement == measurement_name
                and _number(step.get("result_value"))
                and isinstance(current_unit, str)
                and bool(current_unit)
                and current_unit == result_unit
                and step.get("status") == "success"
            )
            if not steps_ok:
                break
    return (
        _generation(contract, "parameter_generation_id", "order_generation_id", "unit_generation_id", "status_generation_id", "run_generation_id", "owner_generation_id", "result_generation_id")
        and steps_ok
        and contract.get("replayed_steps") == steps
        and str(contract.get("run_id") or "").startswith("run:")
        and contract.get("replayed_run_id") == contract.get("run_id")
        and str(contract.get("run_owner") or "").startswith("ltspice/run:")
        and contract.get("replayed_run_owner") == contract.get("run_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("replayed_result_sha256") == contract.get("result_sha256")
    )


def _parameter_mapping(value: object, *, allow_empty: bool = False) -> dict[str, float] | None:
    if not isinstance(value, Mapping) or (not value and not allow_empty):
        return None
    if not all(isinstance(name, str) and bool(name) and _number(parameter) for name, parameter in value.items()):
        return None
    return {name: float(parameter) for name, parameter in value.items()}


def _model_ok(contract: Mapping[str, object]) -> bool:
    base = _parameter_mapping(contract.get("base_parameters"))
    overrides = _parameter_mapping(contract.get("instance_overrides"), allow_empty=True)
    resolved = _parameter_mapping(contract.get("resolved_parameters"))
    inheritance_ok = base is not None and overrides is not None and resolved is not None
    if inheritance_ok:
        inheritance_ok = set(overrides) <= set(base) and resolved == {**base, **overrides}
    temperature = contract.get("temperature_c")
    corner = contract.get("corner")
    replay_fields = (
        "base_parameters", "instance_overrides", "resolved_parameters", "temperature_c", "corner",
        "model_revision_sha256", "netlist_owner",
    )
    return (
        _generation(contract, "base_generation_id", "override_generation_id", "resolved_generation_id", "temperature_generation_id", "corner_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id")
        and inheritance_ok
        and _number(temperature)
        and float(temperature) > -273.15
        and corner in {"slow", "typical", "fast"}
        and all(contract.get("replayed_" + field) == contract.get(field) for field in replay_fields)
        and _digest(contract.get("model_revision_sha256"))
        and str(contract.get("netlist_owner") or "").startswith("ltspice/netlist:")
        and _digest(contract.get("result_sha256"))
        and contract.get("replayed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v56_run(run: Mapping[str, object]) -> bool:
    """Validate optional v56 source identities, requiring the pair when present."""
    if not isinstance(run, Mapping):
        return False
    measure = run.get(MEASURE)
    model = run.get(MODEL)
    if measure is None and model is None:
        return validate_ltspice_v57_run(run)
    return isinstance(measure, Mapping) and isinstance(model, Mapping) and _measure_ok(measure) and _model_ok(model) and validate_ltspice_v57_run(run)
