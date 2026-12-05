"""Parameter-expression and Monte Carlo replay identity checks."""

from __future__ import annotations

import ast
import math
import operator
import random
from collections.abc import Mapping

from .ltspice_v58_review import validate_ltspice_v58_run


PARAMETER = "parameter_expression_dependency_order_unit_cycle_netlist_owner_identity"
MONTE_CARLO = "montecarlo_seed_distribution_sample_measurement_run_owner_identity"

_BINARY = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.Pow: operator.pow}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(character in "0123456789abcdef" for character in text)


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def _generation(contract: Mapping[str, object], *fields: str) -> bool:
    generation = str(contract.get("generation_id") or "")
    return bool(generation) and all(contract.get(field) == generation for field in fields)


def _close(left: float, right: float) -> bool:
    return math.isclose(left, right, rel_tol=1.0e-10, abs_tol=1.0e-14)


def _expression(node: ast.AST, values: Mapping[str, float]) -> float:
    if isinstance(node, ast.Expression):
        return _expression(node.body, values)
    if isinstance(node, ast.Constant) and _number(node.value):
        return float(node.value)
    if isinstance(node, ast.Name) and node.id in values:
        return values[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        value = _BINARY[type(node.op)](_expression(node.left, values), _expression(node.right, values))
        if not math.isfinite(value):
            raise ValueError("non-finite expression")
        return value
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        return _UNARY[type(node.op)](_expression(node.operand, values))
    raise ValueError("unsupported parameter expression")


def _names(node: ast.AST) -> set[str]:
    return {item.id for item in ast.walk(node) if isinstance(item, ast.Name)}


def _has_cycle(graph: Mapping[str, set[str]]) -> bool:
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(name: str) -> bool:
        if name in visiting:
            return True
        if name in visited:
            return False
        visiting.add(name)
        if any(dependency not in graph or visit(dependency) for dependency in graph[name]):
            return True
        visiting.remove(name)
        visited.add(name)
        return False

    return any(visit(name) for name in graph)


def _definitions_ok(definitions: object, order: object, cycle_detected: object) -> bool:
    if not isinstance(definitions, list) or not definitions or not isinstance(order, list) or not order:
        return False
    records: dict[str, Mapping[str, object]] = {}
    graph: dict[str, set[str]] = {}
    for definition in definitions:
        if not isinstance(definition, Mapping) or set(definition) != {"name", "expression", "dependencies", "unit", "value"}:
            return False
        name = definition.get("name")
        expression = definition.get("expression")
        dependencies = definition.get("dependencies")
        if not isinstance(name, str) or not name or name in records or not isinstance(expression, str) or not expression or not isinstance(dependencies, list) or len(dependencies) != len(set(dependencies)) or not all(isinstance(item, str) and item for item in dependencies) or not isinstance(definition.get("unit"), str) or not definition.get("unit") or not _number(definition.get("value")):
            return False
        try:
            parsed = ast.parse(expression, mode="eval")
        except SyntaxError:
            return False
        if _names(parsed) != set(dependencies):
            return False
        records[name] = definition
        graph[name] = set(dependencies)
    actual_cycle = _has_cycle(graph)
    if not isinstance(cycle_detected, bool) or cycle_detected != actual_cycle or actual_cycle or order != list(records) or set(order) != set(records):
        return False
    values: dict[str, float] = {}
    for name in order:
        record = records[name]
        if not graph[name] <= values.keys():
            return False
        try:
            calculated = _expression(ast.parse(str(record["expression"]), mode="eval"), values)
        except (ArithmeticError, ValueError, SyntaxError):
            return False
        if not _close(calculated, float(record["value"])):
            return False
        values[name] = calculated
    return True


def _parameter_ok(contract: Mapping[str, object]) -> bool:
    definitions = contract.get("parameter_definitions")
    order = contract.get("evaluation_order")
    cycle = contract.get("cycle_detected")
    return (
        _generation(contract, "expression_generation_id", "dependency_generation_id", "order_generation_id", "unit_generation_id", "cycle_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id")
        and _definitions_ok(definitions, order, cycle)
        and contract.get("replayed_parameter_definitions") == definitions
        and contract.get("replayed_evaluation_order") == order
        and contract.get("replayed_cycle_detected") == cycle
        and _digest(contract.get("netlist_revision_sha256"))
        and contract.get("replayed_netlist_revision_sha256") == contract.get("netlist_revision_sha256")
        and str(contract.get("netlist_owner") or "").startswith("ltspice/netlist:")
        and contract.get("replayed_netlist_owner") == contract.get("netlist_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("replayed_result_sha256") == contract.get("result_sha256")
    )


def _monte_carlo_ok(contract: Mapping[str, object]) -> bool:
    seed = contract.get("random_seed")
    distribution = contract.get("distribution")
    sample_index = contract.get("sample_index")
    sample = contract.get("sampled_parameter_value")
    distribution_ok = (
        isinstance(distribution, Mapping) and set(distribution) == {"name", "mean", "stddev", "unit"}
        and distribution.get("name") == "normal" and _number(distribution.get("mean")) and _number(distribution.get("stddev"))
        and float(distribution["stddev"]) > 0.0 and isinstance(distribution.get("unit"), str) and bool(distribution.get("unit"))
    )
    inputs_ok = isinstance(seed, int) and not isinstance(seed, bool) and seed >= 0 and isinstance(sample_index, int) and not isinstance(sample_index, bool) and 0 <= sample_index <= 10000 and distribution_ok and _number(sample)
    if inputs_ok:
        rng = random.Random(seed)
        expected = [rng.gauss(float(distribution["mean"]), float(distribution["stddev"])) for _ in range(sample_index + 1)][-1]
        sample_ok = _close(float(sample), expected)
    else:
        sample_ok = False
    replay_fields = ("random_seed", "distribution", "sample_index", "sampled_parameter_value", "measurement_name", "measurement_value", "measurement_unit", "run_id", "run_owner")
    return (
        _generation(contract, "seed_generation_id", "distribution_generation_id", "sample_generation_id", "measurement_generation_id", "run_generation_id", "owner_generation_id", "result_generation_id")
        and sample_ok and isinstance(contract.get("measurement_name"), str) and bool(contract.get("measurement_name"))
        and _number(contract.get("measurement_value")) and isinstance(contract.get("measurement_unit"), str) and bool(contract.get("measurement_unit"))
        and str(contract.get("run_id") or "").startswith("run:") and str(contract.get("run_owner") or "").startswith("ltspice/run:")
        and all(contract.get("replayed_" + field) == contract.get(field) for field in replay_fields)
        and _digest(contract.get("result_sha256")) and contract.get("replayed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v57_run(run: Mapping[str, object]) -> bool:
    """Validate optional v57 source identities, requiring the pair when present."""
    if not isinstance(run, Mapping):
        return False
    parameter = run.get(PARAMETER)
    monte_carlo = run.get(MONTE_CARLO)
    if parameter is None and monte_carlo is None:
        return validate_ltspice_v58_run(run)
    return isinstance(parameter, Mapping) and isinstance(monte_carlo, Mapping) and _parameter_ok(parameter) and _monte_carlo_ok(monte_carlo) and validate_ltspice_v58_run(run)
