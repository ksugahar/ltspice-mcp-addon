"""Subcircuit-hierarchy and noise-integration replay checks."""

from __future__ import annotations

import math
from collections.abc import Mapping

from .ltspice_behavioral_pwl_review import validate_ltspice_v59_run


HIERARCHY = "recursive_subcircuit_hierarchy_pinmap_model_netlist_owner_identity"
NOISE = "noise_seed_run_spectrum_integration_bandwidth_owner_identity"


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(character in "0123456789abcdef" for character in text)


def _number(value: object, *, nonnegative: bool = False) -> bool:
    valid = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
    return valid and (not nonnegative or float(value) >= 0.0)


def _vector(value: object, *, nonnegative: bool = False) -> list[float]:
    if not isinstance(value, list) or not value or not all(_number(item, nonnegative=nonnegative) for item in value):
        return []
    return [float(item) for item in value]


def _generation(contract: Mapping[str, object], *fields: str) -> bool:
    generation = str(contract.get("generation_id") or "")
    return bool(generation) and all(contract.get(field) == generation for field in fields)


def _close(left: float, right: float) -> bool:
    return math.isclose(left, right, rel_tol=1.0e-10, abs_tol=1.0e-18)


def _hierarchy_graph_ok(root: object, pins: object, edges: object, paths: object, bindings: object) -> bool:
    if not isinstance(root, str) or not root or not isinstance(pins, Mapping) or root not in pins or not isinstance(edges, list) or not isinstance(paths, list) or not isinstance(bindings, Mapping):
        return False
    pin_sets: dict[str, list[str]] = {}
    for name, values in pins.items():
        if not isinstance(name, str) or not name or not isinstance(values, list) or not values or len(values) != len(set(values)) or not all(isinstance(item, str) and item for item in values):
            return False
        pin_sets[name] = values
    children: dict[str, list[tuple[str, str]]] = {name: [] for name in pin_sets}
    instance_names: set[tuple[str, str]] = set()
    for edge in edges:
        if not isinstance(edge, Mapping) or set(edge) != {"parent", "instance", "child", "pin_map"}:
            return False
        parent, instance, child, pin_map = edge["parent"], edge["instance"], edge["child"], edge["pin_map"]
        if parent not in pin_sets or child not in pin_sets or not isinstance(instance, str) or not instance or (parent, instance) in instance_names or not isinstance(pin_map, Mapping):
            return False
        if set(pin_map) != set(pin_sets[child]) or not all(isinstance(value, str) and value for value in pin_map.values()):
            return False
        instance_names.add((parent, instance))
        children[parent].append((instance, child))
    visiting: set[str] = set()
    visited: set[str] = set()
    expected_paths: list[str] = []

    def visit(name: str, prefix: str) -> bool:
        if name in visiting:
            return False
        visiting.add(name)
        visited.add(name)
        for instance, child in children[name]:
            path = prefix + "/" + instance
            expected_paths.append(path)
            if not visit(child, path):
                return False
        visiting.remove(name)
        return True

    if not visit(root, root) or visited != set(pin_sets) or sorted(paths) != sorted(expected_paths) or len(paths) != len(set(paths)):
        return False
    return bool(bindings) and all(isinstance(path, str) and any(path.startswith(instance_path + "/") for instance_path in expected_paths) and isinstance(model, str) and model for path, model in bindings.items())


def _hierarchy_ok(contract: Mapping[str, object]) -> bool:
    fields = ("root_subcircuit", "subcircuit_pins", "hierarchy_edges", "hierarchy_instance_paths", "model_bindings")
    return (
        _generation(contract, "hierarchy_generation_id", "pinmap_generation_id", "model_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id")
        and _hierarchy_graph_ok(*(contract.get(field) for field in fields))
        and all(contract.get("replayed_" + field) == contract.get(field) for field in fields)
        and _digest(contract.get("netlist_revision_sha256"))
        and contract.get("replayed_netlist_revision_sha256") == contract.get("netlist_revision_sha256")
        and str(contract.get("netlist_owner") or "").startswith("ltspice/netlist:")
        and contract.get("replayed_netlist_owner") == contract.get("netlist_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("replayed_result_sha256") == contract.get("result_sha256")
    )


def _noise_ok(contract: Mapping[str, object]) -> bool:
    seed = contract.get("random_seed")
    frequency = _vector(contract.get("frequency_hz"), nonnegative=True)
    density = _vector(contract.get("noise_density_v_per_sqrt_hz"), nonnegative=True)
    band = contract.get("integration_band_hz")
    trace_ok = len(frequency) >= 2 and len(frequency) == len(density) and all(left < right for left, right in zip(frequency, frequency[1:]))
    band_ok = isinstance(band, Mapping) and set(band) == {"lower_hz", "upper_hz"} and _number(band.get("lower_hz"), nonnegative=True) and _number(band.get("upper_hz"), nonnegative=True) and trace_ok and _close(float(band["lower_hz"]), frequency[0]) and _close(float(band["upper_hz"]), frequency[-1])
    variance = sum((right_f - left_f) * (left_n**2 + right_n**2) / 2.0 for left_f, right_f, left_n, right_n in zip(frequency, frequency[1:], density, density[1:])) if band_ok else math.nan
    integrated = math.sqrt(variance) if variance >= 0.0 else math.nan
    replay_fields = ("random_seed", "run_id", "frequency_hz", "noise_density_v_per_sqrt_hz", "integration_band_hz", "integrated_noise_v_rms", "run_owner")
    return (
        _generation(contract, "seed_generation_id", "run_generation_id", "spectrum_generation_id", "integration_generation_id", "bandwidth_generation_id", "owner_generation_id", "result_generation_id")
        and isinstance(seed, int) and not isinstance(seed, bool) and seed >= 0
        and band_ok and _number(contract.get("integrated_noise_v_rms"), nonnegative=True) and _close(float(contract["integrated_noise_v_rms"]), integrated)
        and str(contract.get("run_id") or "").startswith("run:")
        and str(contract.get("run_owner") or "").startswith("ltspice/run:")
        and all(contract.get("replayed_" + field) == contract.get(field) for field in replay_fields)
        and _digest(contract.get("result_sha256"))
        and contract.get("replayed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v58_run(run: Mapping[str, object]) -> bool:
    """Validate optional v58 source identities, requiring the pair when present."""
    if not isinstance(run, Mapping):
        return False
    if not validate_ltspice_v59_run(run):
        return False
    hierarchy = run.get(HIERARCHY)
    noise = run.get(NOISE)
    if hierarchy is None and noise is None:
        return True
    return isinstance(hierarchy, Mapping) and isinstance(noise, Mapping) and _hierarchy_ok(hierarchy) and _noise_ok(noise)
