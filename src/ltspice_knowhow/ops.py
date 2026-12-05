"""The ops of the ``knowhow`` tool of the ltspice-mcp server.

Plain functions, importable without the server. Each published op is a
``circuit_*`` function of this package; :func:`all_ops` adds the private ops
of an ``internal/`` folder when one is present (:mod:`.internal`).

Every published op works offline on the text it is given; none starts
LTspice. Simulation is the server's ``run_experiments``.
"""
from __future__ import annotations

import inspect

from pathlib import Path
from typing import Any, Callable

from . import (
    eda_handoff,
    forge,
    knowledge,
    operation_drills,
    operation_reading,
    operation_waveforms,
)
from .conversion import asc_to_netlist, netlist_to_asc, netlist_to_sheet
from .conversion import netlist_to_schemdraw
from .measure import summarize_measure_log, summarize_stepped_measure_log
from .patentability import patentability_search_plan
from .simulator_theory import mna_micro_demo, simulator_principles, simulator_theory
from .topology import topology_equivalent, topology_signature


# Library functions named circuit_* that are not tools: they take Python
# objects (a trial-history store) that a tool call cannot pass.
_NOT_TOOLS = frozenset({"circuit_evaluate_mutation_trial"})

_LIBRARY_MODULES = (
    operation_reading,
    operation_drills,
    operation_waveforms,
    eda_handoff,
    forge,
    knowledge,
)

_FORMATS = ("asc", "cir", "py")
_GUIDES = {
    "conversion_gates": "CONVERSION_GATES.md",
    "ltspice_format": "ltspice_format_guide.md",
    "pyltspice_api": "pyltspice_api.md",
    "schemdraw": "schemdraw_guide.md",
}


def _format(fmt: str) -> str:
    value = str(fmt or "").strip().lower().lstrip(".")
    if value == "net":
        value = "cir"
    if value not in _FORMATS:
        raise ValueError(f"format must be one of {', '.join(_FORMATS)}, got {fmt!r}")
    return value


def circuit_netlist_to_asc(netlist: str, asy_search_dirs: list[str] | None = None) -> str:
    """Convert a SPICE netlist to LTspice .asc schematic text with automatic placement."""
    return netlist_to_asc(netlist, asy_search_dirs=asy_search_dirs)


def circuit_netlist_to_sheet(netlist: str, asy_search_dirs: list[str] | None = None) -> dict[str, Any]:
    """Convert a SPICE netlist to a schematic that draws its own subcircuits as blocks.

    Returns ``asc`` and ``symbols`` (file name to text). Save every symbol file
    in the folder of the .asc, or LTspice finds no symbol.
    """
    return netlist_to_sheet(netlist, asy_search_dirs=asy_search_dirs)


def circuit_asc_to_netlist(asc_text: str, asy_search_dirs: list[str] | None = None) -> str:
    """Extract a SPICE netlist from LTspice .asc text with the pure-Python extractor.

    The op starts no LTspice; the library's ``asc_to_netlist(use_ltspice=True)``
    asks an installed LTspice instead.
    """
    return asc_to_netlist(asc_text, use_ltspice=False, asy_search_dirs=asy_search_dirs)


def circuit_netlist_to_schemdraw(netlist: str, name: str = "circuit") -> str:
    """Convert a SPICE netlist to a Schemdraw Python script."""
    return netlist_to_schemdraw(netlist, name)


def circuit_check_circuit(text: str, fmt: str = "cir", asy_search_dirs: list[str] | None = None) -> dict[str, Any]:
    """Lint .asc, .cir or Schemdraw text and check that a round trip keeps the topology.

    ``fmt`` is ``asc``, ``cir`` or ``py``. Returns ``info`` and ``warnings``;
    ``ok`` is true when there are no warnings.
    """
    from .cli import check_text

    info, warnings = check_text(text, _format(fmt), asy_search_dirs=asy_search_dirs, use_ltspice=False)
    return {"ok": not warnings, "format": _format(fmt), "info": list(info), "warnings": list(warnings)}


def circuit_info_circuit(text: str, fmt: str = "cir", asy_search_dirs: list[str] | None = None) -> dict[str, Any]:
    """Summarize .asc, .cir or Schemdraw text: components, nodes and directives."""
    from .cli import info_text

    return info_text(text, _format(fmt), asy_search_dirs=asy_search_dirs)


def circuit_compare_topology(netlist_a: str, netlist_b: str) -> dict[str, Any]:
    """Compare two netlists for the same connectivity, ignoring node names."""
    same, detail = topology_equivalent(netlist_a, netlist_b)
    return {
        "equivalent": bool(same),
        "signature_a": topology_signature(netlist_a),
        "signature_b": topology_signature(netlist_b),
        "detail": detail,
    }


def circuit_summarize_measure_log(log_text: str, stepped: bool = False) -> dict[str, Any]:
    """Read .measure results from LTspice log text; ``stepped`` for .step runs."""
    if stepped:
        return summarize_stepped_measure_log(log_text)
    return summarize_measure_log(log_text)


def circuit_patentability_search_plan(
    title: str,
    features: list[str],
    effects: list[str] | None = None,
    domains: list[str] | None = None,
    include_japanese: bool = True,
) -> dict[str, Any]:
    """Plan a prior-art search (queries and classes) for a circuit idea. It does not search."""
    return patentability_search_plan(
        title, features, effects=effects, domains=domains, include_japanese=include_japanese
    )


def circuit_symbolic_analysis(
    netlist: str,
    input_node: str = "1",
    output_node: str = "2",
    analysis_type: str = "transfer",
) -> str:
    """Closed-form transfer function, impedance or admittance with Lcapy (optional dependency)."""
    from .symbolic import symbolic_analysis

    return symbolic_analysis(netlist, input_node, output_node, analysis_type)


def circuit_simulator_principles(topic: str = "overview") -> str:
    """Guide to SPICE simulator internals: flow, mna, dc, transient, ac, stamps, nonlinear."""
    return simulator_principles(topic)


def circuit_sim_theory() -> str:
    """Formulation reference for SPICE-class simulators (MNA, integration, Newton)."""
    return simulator_theory()


def circuit_mna_micro_demo(case: str = "all") -> dict[str, Any]:
    """Run tiny MNA demos (DC divider, RC backward Euler, diode Newton) and return the matrices."""
    return mna_micro_demo(case)


def _docs_dir() -> Path:
    return Path(__file__).resolve().parent / "guides"


def circuit_guide(topic: str = "") -> str:
    """Return a guide as Markdown. Topics: conversion_gates, ltspice_format, pyltspice_api, schemdraw."""
    key = str(topic or "").strip().lower()
    if key not in _GUIDES:
        return "Topics: " + ", ".join(sorted(_GUIDES))
    path = _docs_dir() / _GUIDES[key]
    if not path.is_file():
        return f"Guide {key!r} is missing from this installation."
    return path.read_text(encoding="utf-8")


# --- registry -----------------------------------------------------------------

def _library_tools() -> dict[str, Callable[..., Any]]:
    tools: dict[str, Callable[..., Any]] = {}
    for module in _LIBRARY_MODULES:
        for name, value in vars(module).items():
            if (
                name.startswith("circuit_")
                and name not in _NOT_TOOLS
                and inspect.isfunction(value)
                and value.__module__ == module.__name__
            ):
                tools[name] = value
    return tools


def _local_tools() -> dict[str, Callable[..., Any]]:
    here = globals()
    return {
        name: value
        for name, value in here.items()
        if name.startswith("circuit_") and inspect.isfunction(value) and value.__module__ == __name__
    }


def tool_functions() -> dict[str, Callable[..., Any]]:
    """Every published op function, by its ``circuit_*`` name."""
    tools = _library_tools()
    tools.update(_local_tools())
    return dict(sorted(tools.items()))


def op_name(function_name: str) -> str:
    """The op a ``circuit_*`` function is called by: its name without the prefix."""
    return function_name.removeprefix("circuit_")


def all_ops() -> dict[str, tuple[str, Callable[..., Any]]]:
    """Every op by name, with its source: ``published`` or ``internal``.

    A published op keeps its name when an internal function has the same one.
    """
    from .internal import internal_ops

    ops = {op_name(n): ("published", f) for n, f in tool_functions().items()}
    for name, fn in internal_ops().ops.items():
        ops.setdefault(op_name(name), ("internal", fn))
    return dict(sorted(ops.items()))
