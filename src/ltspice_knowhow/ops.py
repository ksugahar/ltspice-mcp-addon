"""The ops of the add-on's ``knowhow`` tool.

Plain functions, importable without the server: each op is a ``circuit_*``
function here, called by its name without the prefix. Every op works offline
on the text it is given; none starts LTspice.
"""
from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any, Callable

from .conversion import asc_to_netlist, netlist_to_asc, netlist_to_schemdraw, netlist_to_sheet
from .topology import topology_equivalent, topology_signature

_FORMATS = ("asc", "cir", "py")
_GUIDES = {
    "ltspice_format": "ltspice_format_guide.md",
    "schemdraw": "schemdraw_guide.md",
}


def _format(fmt: str) -> str:
    value = str(fmt or "").strip().lower().lstrip(".")
    if value == "net":
        value = "cir"
    if value not in _FORMATS:
        raise ValueError(f"format must be one of {', '.join(_FORMATS)}, got {fmt!r}")
    return value


def circuit_netlist_to_asc(netlist: str, asy_search_dirs: list[str] | None = None, title_mode: str = "guess") -> str:
    """Convert a SPICE netlist to LTspice .asc schematic text with automatic placement."""
    return netlist_to_asc(netlist, asy_search_dirs=asy_search_dirs, title_mode=title_mode)


def circuit_netlist_to_sheet(netlist: str, asy_search_dirs: list[str] | None = None, title_mode: str = "guess") -> dict[str, Any]:
    """Convert a SPICE netlist to a schematic that draws its own subcircuits as blocks.

    Returns ``asc`` and ``symbols`` (file name to text). Save every symbol file
    in the folder of the .asc, or LTspice finds no symbol.
    """
    return netlist_to_sheet(netlist, asy_search_dirs=asy_search_dirs, title_mode=title_mode)


def circuit_asc_to_netlist(asc_text: str, asy_search_dirs: list[str] | None = None) -> str:
    """Extract a SPICE netlist from LTspice .asc text with the pure-Python extractor.

    The op starts no LTspice; the library's ``asc_to_netlist(use_ltspice=True)``
    asks an installed LTspice instead.
    """
    return asc_to_netlist(asc_text, use_ltspice=False, asy_search_dirs=asy_search_dirs)


def circuit_netlist_to_schemdraw(netlist: str, name: str = "circuit", title_mode: str = "guess") -> str:
    """Convert a SPICE netlist to a Schemdraw Python script drawn with the same layout."""
    return netlist_to_schemdraw(netlist, name, title_mode)


def circuit_check_circuit(text: str, fmt: str = "cir", asy_search_dirs: list[str] | None = None,
                          title_mode: str = "guess") -> dict[str, Any]:
    """Lint .asc, .cir or Schemdraw text and check that a round trip keeps the topology.

    ``fmt`` is ``asc``, ``cir`` or ``py``. Returns ``info`` and ``warnings``;
    ``ok`` is true when there are no warnings.
    """
    from .cli import check_text

    info, warnings = check_text(text, _format(fmt), asy_search_dirs=asy_search_dirs, use_ltspice=False,
                                title_mode=title_mode)
    return {"ok": not warnings, "format": _format(fmt), "info": list(info), "warnings": list(warnings)}


def circuit_info_circuit(text: str, fmt: str = "cir", asy_search_dirs: list[str] | None = None,
                         title_mode: str = "guess") -> dict[str, Any]:
    """Summarize .asc, .cir or Schemdraw text: components, nodes and directives."""
    from .cli import info_text

    return info_text(text, _format(fmt), asy_search_dirs=asy_search_dirs, title_mode=title_mode)


def circuit_compare_topology(netlist_a: str, netlist_b: str) -> dict[str, Any]:
    """Compare two netlists for the same connectivity, ignoring node names."""
    same, detail = topology_equivalent(netlist_a, netlist_b)
    return {
        "equivalent": bool(same),
        "signature_a": topology_signature(netlist_a),
        "signature_b": topology_signature(netlist_b),
        "detail": detail,
    }


def circuit_guide(topic: str = "") -> str:
    """Return a guide as Markdown. Topics: ltspice_format, schemdraw."""
    key = str(topic or "").strip().lower()
    if key not in _GUIDES:
        return "Topics: " + ", ".join(sorted(_GUIDES))
    path = Path(__file__).resolve().parent / "guides" / _GUIDES[key]
    if not path.is_file():
        return f"Guide {key!r} is missing from this installation."
    return path.read_text(encoding="utf-8")


def tool_functions() -> dict[str, Callable[..., Any]]:
    """Every op function, by its ``circuit_*`` name."""
    return dict(sorted(
        (name, value) for name, value in globals().items()
        if name.startswith("circuit_") and inspect.isfunction(value) and value.__module__ == __name__
    ))


def op_name(function_name: str) -> str:
    """The op a ``circuit_*`` function is called by: its name without the prefix."""
    return function_name.removeprefix("circuit_")


def all_ops() -> dict[str, Callable[..., Any]]:
    """Every op by name."""
    return {op_name(n): f for n, f in tool_functions().items()}
