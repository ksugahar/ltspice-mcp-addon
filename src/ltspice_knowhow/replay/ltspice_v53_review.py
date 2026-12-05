"""Complex-RAW and library-resolution replay identity checks."""

from __future__ import annotations

import math
from collections.abc import Mapping

from .ltspice_v54_review import validate_ltspice_v54_run


RAW_COMPLEX = "raw_complex_ac_realimag_variableorder_frequency_owner_identity"
LIBRARY = "include_library_searchpath_section_model_duplicate_owner_identity"


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text)


def _generation(contract: Mapping[str, object], *names: str) -> bool:
    generation = str(contract.get("generation_id") or "")
    return bool(generation) and all(contract.get(name) == generation for name in names)


def _finite_vector(value: object, *, positive: bool = False) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(item, (int, float)) and not isinstance(item, bool) and math.isfinite(float(item)) and (not positive or float(item) > 0.0) for item in value)


def _raw_complex_ok(contract: Mapping[str, object]) -> bool:
    order = contract.get("variable_order")
    frequency = contract.get("frequency_hz")
    real = contract.get("real_values")
    imaginary = contract.get("imag_values")
    signals = order[1:] if isinstance(order, list) else []
    arrays_ok = (
        isinstance(order, list) and len(order) >= 2 and order[0] == "frequency" and len(order) == len(set(order))
        and all(isinstance(name, str) and bool(name) for name in order)
        and _finite_vector(frequency, positive=True) and all(right > left for left, right in zip(frequency, frequency[1:]))
        and isinstance(real, Mapping) and isinstance(imaginary, Mapping) and set(real) == set(imaginary) == set(signals)
        and all(_finite_vector(real[name]) and _finite_vector(imaginary[name]) and len(real[name]) == len(imaginary[name]) == len(frequency) for name in signals)
    )
    return (
        arrays_ok
        and _generation(contract, "layout_generation_id", "variable_generation_id", "frequency_generation_id", "owner_generation_id", "result_generation_id")
        and contract.get("complex_layout") == "split-real-imag"
        and all(contract.get("parsed_" + name) == contract.get(name) for name in ("complex_layout", "variable_order", "frequency_hz", "real_values", "imag_values"))
        and str(contract.get("run_owner") or "").startswith("ltspice/raw:")
        and contract.get("parsed_run_owner") == contract.get("run_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def _library_ok(contract: Mapping[str, object]) -> bool:
    search = contract.get("include_search_path")
    section = str(contract.get("library_section") or "")
    model = str(contract.get("requested_model") or "")
    candidates = contract.get("candidate_model_origins")
    policy = contract.get("duplicate_policy")
    resolved = contract.get("resolved_model_origin")
    expected_suffix = f"#{section}:{model}"
    structure_ok = (
        isinstance(search, list) and bool(search) and len(search) == len(set(search))
        and all(isinstance(path, str) and path.startswith("library:") for path in search)
        and section in {"typ", "min", "max"} and bool(model) and not any(char.isspace() for char in model)
        and isinstance(candidates, list) and bool(candidates) and len(candidates) == len(set(candidates))
        and all(isinstance(candidate, str) and candidate.endswith(expected_suffix) and any(candidate.startswith(root) for root in search) for candidate in candidates)
        and policy in {"first-match", "error"}
        and ((policy == "first-match" and resolved == candidates[0]) or (policy == "error" and len(candidates) == 1 and resolved == candidates[0]))
    )
    return (
        structure_ok
        and _generation(contract, "search_generation_id", "section_generation_id", "model_generation_id", "duplicate_generation_id", "owner_generation_id", "result_generation_id")
        and all(contract.get("parsed_" + name) == contract.get(name) for name in ("include_search_path", "library_section", "requested_model", "candidate_model_origins", "duplicate_policy", "resolved_model_origin"))
        and str(contract.get("netlist_owner") or "").startswith("ltspice/netlist:")
        and contract.get("parsed_netlist_owner") == contract.get("netlist_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v53_run(run: Mapping[str, object]) -> bool:
    """Validate optional v53 source identities, requiring the pair when present."""
    if not isinstance(run, Mapping):
        return False
    raw_complex = run.get(RAW_COMPLEX)
    library = run.get(LIBRARY)
    if raw_complex is None and library is None:
        return validate_ltspice_v54_run(run)
    return isinstance(raw_complex, Mapping) and isinstance(library, Mapping) and _raw_complex_ok(raw_complex) and _library_ok(library) and validate_ltspice_v54_run(run)
