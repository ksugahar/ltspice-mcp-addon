"""Schematic and PWL replay identity checks."""

from __future__ import annotations

import math
from collections.abc import Mapping


SCHEMATIC = "asc_symbol_pin_order_net_alias_netlist_line_mapping_owner_identity"
PWL = "pwl_time_value_duplicate_sort_compression_raw_owner_identity"


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text)


def _generation(contract: Mapping[str, object], *names: str) -> bool:
    value = str(contract.get("generation_id") or "")
    return bool(value) and all(contract.get(name) == value for name in names)


def _schematic_ok(contract: Mapping[str, object]) -> bool:
    pins = contract.get("symbol_pin_order")
    aliases = contract.get("net_aliases")
    lines = contract.get("emitted_netlist_lines")
    return (
        _generation(contract, "symbol_generation_id", "pin_generation_id", "alias_generation_id", "netlist_generation_id", "line_generation_id", "owner_generation_id", "result_generation_id")
        and isinstance(pins, Mapping)
        and bool(pins)
        and all(isinstance(order, list) and bool(order) and len(order) == len(set(order)) for order in pins.values())
        and contract.get("parsed_symbol_pin_order") == pins
        and isinstance(aliases, Mapping)
        and bool(aliases)
        and len(set(aliases.values())) == len(aliases)
        and contract.get("parsed_net_aliases") == aliases
        and isinstance(lines, list)
        and bool(lines)
        and all(isinstance(line, str) and line.strip() for line in lines)
        and contract.get("parsed_netlist_lines") == lines
        and str(contract.get("schematic_owner") or "").startswith("ltspice/schematic-")
        and contract.get("parsed_schematic_owner") == contract.get("schematic_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def _valid_points(value: object) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(point, list) and len(point) == 2 and all(isinstance(item, (int, float)) and math.isfinite(float(item)) for item in point) for point in value)


def _last_value_points(points: list[list[float]]) -> list[list[float]]:
    latest = {float(time): [time, value] for time, value in points}
    return [latest[time] for time in sorted(latest)]


def _pwl_ok(contract: Mapping[str, object]) -> bool:
    source = contract.get("source_points")
    canonical = _last_value_points(source) if _valid_points(source) else []
    return (
        _generation(contract, "duplicate_generation_id", "sort_generation_id", "compression_generation_id", "raw_generation_id", "owner_generation_id", "result_generation_id")
        and contract.get("duplicate_time_policy") == contract.get("parsed_duplicate_time_policy") == "last_value_wins"
        and _valid_points(source)
        and contract.get("parsed_source_points") == source
        and contract.get("sorted_points") == contract.get("parsed_sorted_points") == canonical
        and contract.get("compressed_points") == contract.get("parsed_compressed_points") == canonical
        and contract.get("raw_rows") == contract.get("parsed_raw_rows") == canonical
        and str(contract.get("source_owner") or "").startswith("ltspice/pwl-")
        and contract.get("parsed_source_owner") == contract.get("source_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v48_run(run: Mapping[str, object]) -> bool:
    if not isinstance(run, Mapping):
        return False
    schematic = run.get(SCHEMATIC)
    pwl = run.get(PWL)
    if schematic is None and pwl is None:
        return True
    return isinstance(schematic, Mapping) and isinstance(pwl, Mapping) and _schematic_ok(schematic) and _pwl_ok(pwl)
