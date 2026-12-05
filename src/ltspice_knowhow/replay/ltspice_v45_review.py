"""Source-side replay checks for LTSpice v45 artifacts."""

from __future__ import annotations

from collections.abc import Mapping

from .ltspice_v44_review import validate_ltspice_v44_run


def _digest(value: object) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text.lower())


def _bound(value: Mapping[str, object], owner_key: str) -> bool:
    release = str(value.get("release_id") or "")
    owner = str(value.get(owner_key) or "")
    generation = str(value.get("generation_id") or "")
    return (
        bool(release)
        and value.get("parsed_release_id") == release
        and bool(owner)
        and value.get(f"parsed_{owner_key}") == owner
        and bool(generation)
        and value.get("parsed_generation_id") == generation
        and _digest(value.get("result_sha256"))
        and value.get("parsed_result_sha256") == value.get("result_sha256")
    )


def validate_ltspice_v45_run(run: Mapping[str, object]) -> bool:
    """Validate v44 replay closure plus v45 release and ownership bindings."""
    if not isinstance(run, Mapping) or not validate_ltspice_v44_run(run):
        return False
    subckt = run.get("subckt_v45_include_precedence_parameter_scope_node_alias_identity")
    step = run.get("step_v45_measure_row_plot_offset_timebase_segment_identity")
    if subckt is None and step is None:
        return True
    return (
        isinstance(subckt, Mapping)
        and _bound(subckt, "netlist_owner")
        and isinstance(step, Mapping)
        and _bound(step, "measure_owner")
    )
