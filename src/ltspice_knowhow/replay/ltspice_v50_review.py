"""Library-resolution and AC-RAW replay identity checks."""

from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import PurePosixPath

from .ltspice_v51_review import validate_ltspice_v51_run


LIBRARY = "library_include_section_search_path_case_checksum_owner_identity"
RAW_AC = "raw_ac_complex_representation_frequency_order_variable_scale_owner_identity"


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text)


def _generation(contract: Mapping[str, object], *names: str) -> bool:
    value = str(contract.get("generation_id") or "")
    return bool(value) and all(contract.get(name) == value for name in names)


def _safe_relative_path(value: object) -> bool:
    text = str(value or "").replace("\\", "/")
    path = PurePosixPath(text)
    return bool(text) and not path.is_absolute() and ":" not in text and ".." not in path.parts


def _library_ok(contract: Mapping[str, object]) -> bool:
    directive = str(contract.get("include_directive") or "")
    library_file = str(contract.get("library_file") or "")
    section = str(contract.get("library_section") or "")
    search = contract.get("search_path_order")
    tokens = directive.split()
    directive_ok = (
        len(tokens) == 3
        and tokens[0].lower() == ".lib"
        and tokens[1] == library_file
        and tokens[2] == section
    )
    return (
        _generation(
            contract,
            "directive_generation_id",
            "section_generation_id",
            "search_generation_id",
            "case_generation_id",
            "checksum_generation_id",
            "owner_generation_id",
            "result_generation_id",
        )
        and directive_ok
        and _safe_relative_path(library_file)
        and bool(section)
        and section == section.upper()
        and isinstance(search, list)
        and bool(search)
        and len(search) == len(set(search))
        and all(_safe_relative_path(root) for root in search)
        and contract.get("filename_case_policy") == "case_preserving_insensitive"
        and contract.get("parsed_include_directive") == directive
        and contract.get("parsed_library_file") == library_file
        and contract.get("parsed_library_section") == section
        and contract.get("parsed_search_path_order") == search
        and contract.get("parsed_filename_case_policy") == contract.get("filename_case_policy")
        and _digest(contract.get("library_sha256"))
        and contract.get("parsed_library_sha256") == contract.get("library_sha256")
        and str(contract.get("library_owner") or "").startswith("ltspice/library-")
        and contract.get("parsed_library_owner") == contract.get("library_owner")
    )


def _raw_ac_ok(contract: Mapping[str, object]) -> bool:
    frequencies = contract.get("frequency_hz")
    variables = contract.get("variable_order")
    scales = contract.get("variable_scales")
    frequencies_ok = (
        isinstance(frequencies, list)
        and len(frequencies) >= 2
        and all(isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value)) and float(value) > 0.0 for value in frequencies)
        and all(float(left) < float(right) for left, right in zip(frequencies, frequencies[1:]))
    )
    variables_ok = (
        isinstance(variables, list)
        and len(variables) >= 2
        and len(variables) == len(set(variables))
        and variables[0] == "frequency"
        and all(isinstance(variable, str) and variable for variable in variables)
    )
    scales_ok = (
        isinstance(scales, Mapping)
        and isinstance(variables, list)
        and set(scales) == set(variables)
        and scales.get("frequency") == "real_hz"
        and all(scales.get(variable) == "complex_phasor" for variable in variables[1:])
    )
    return (
        _generation(
            contract,
            "representation_generation_id",
            "frequency_generation_id",
            "variable_generation_id",
            "scale_generation_id",
            "owner_generation_id",
            "result_generation_id",
        )
        and contract.get("complex_representation") == "interleaved_real_imag_float64"
        and contract.get("parsed_complex_representation") == contract.get("complex_representation")
        and frequencies_ok
        and contract.get("parsed_frequency_hz") == frequencies
        and variables_ok
        and contract.get("parsed_variable_order") == variables
        and scales_ok
        and contract.get("parsed_variable_scales") == scales
        and str(contract.get("run_owner") or "").startswith("ltspice/run-")
        and contract.get("parsed_run_owner") == contract.get("run_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v50_run(run: Mapping[str, object]) -> bool:
    if not isinstance(run, Mapping):
        return False
    if not validate_ltspice_v51_run(run):
        return False
    library = run.get(LIBRARY)
    raw_ac = run.get(RAW_AC)
    if library is None and raw_ac is None:
        return True
    return (
        isinstance(library, Mapping)
        and isinstance(raw_ac, Mapping)
        and _library_ok(library)
        and _raw_ac_ok(raw_ac)
    )
