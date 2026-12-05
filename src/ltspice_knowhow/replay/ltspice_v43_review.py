"""Source-side checks for include resolution and RAW ownership."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence


def _sha256(value: object) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text.lower())


def include_library_identity_ok(run: Mapping[str, object]) -> bool:
    fields = (
        "include_path", "library_section", "search_path", "selected_model",
        "shadowed_model", "parameter_scope", "expanded_netlist_owner",
    )
    return (
        bool(str(run.get("include_generation_id") or ""))
        and bool(str(run.get("include_path") or ""))
        and bool(str(run.get("library_section") or ""))
        and isinstance(run.get("search_path"), Sequence)
        and len(run.get("search_path") or []) >= 2
        and bool(str(run.get("selected_model") or ""))
        and bool(str(run.get("shadowed_model") or ""))
        and run.get("selected_model") != run.get("shadowed_model")
        and bool(str(run.get("parameter_scope") or ""))
        and bool(str(run.get("expanded_netlist_owner") or ""))
        and all(run.get(f"parsed_{field}") == run.get(field) for field in fields)
        and _sha256(run.get("netlist_sha256"))
        and run.get("parsed_netlist_sha256") == run.get("netlist_sha256")
        and _sha256(run.get("result_sha256"))
        and run.get("parsed_result_sha256") == run.get("result_sha256")
    )


def raw_binary_identity_ok(run: Mapping[str, object]) -> bool:
    try:
        step = int(run.get("stepped_run_index") or -1)
        samples = int(run.get("sample_count") or 0)
    except (TypeError, ValueError):
        return False
    variables = run.get("variable_table")
    return (
        str(run.get("raw_generation_id") or "")
        and str(run.get("byte_order") or "") == "little"
        and isinstance(variables, Sequence)
        and len(variables) >= 2
        and len(set(variables)) == len(variables)
        and str(run.get("complex_trace_layout") or "") == "real_imag_interleaved"
        and step >= 0
        and samples > 0
        and bool(str(run.get("result_owner") or ""))
        and bool(str(run.get("netlist_owner") or ""))
        and all(run.get(f"parsed_{field}") == run.get(field) for field in (
            "byte_order", "variable_table", "complex_trace_layout",
            "stepped_run_index", "sample_count", "result_owner", "netlist_owner",
        ))
        and _sha256(run.get("raw_sha256"))
        and run.get("parsed_raw_sha256") == run.get("raw_sha256")
        and _sha256(run.get("netlist_sha256"))
        and run.get("parsed_netlist_sha256") == run.get("netlist_sha256")
    )
