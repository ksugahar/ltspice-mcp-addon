"""Netlist, LTspice schematic and Schemdraw conversion for ltspice-mcp-addon.

``ltspice_knowhow`` ships with the ltspice-mcp-addon server, whose ``knowhow``
tool calls it. It imports nothing of ``ltspice_mcp``, so it also works as a
plain library.

Public API
----------
- netlist_to_asc(netlist) -> str                 (parts placed, wires routed)
- netlist_to_sheet(netlist) -> {"asc", "symbols"} (own subcircuits as blocks)
- netlist_to_schemdraw(netlist, name) -> str     (the same layout, as a script)
- asc_to_netlist(asc_text, use_ltspice=None) -> str   # None = LTspice if installed
- schemdraw_to_netlist(script, title) -> str
- topology_signature(netlist) -> str             (node-rename-invariant)
- topology_equivalent(netlist_a, netlist_b) -> (bool, info)

CLI
---
- ltspice-convert                    (convert, check, info)
"""
from __future__ import annotations

from .conversion import (
    netlist_to_schemdraw,
    schemdraw_to_netlist,
    netlist_to_asc,
    netlist_to_sheet,
    asc_to_netlist,
)
from .topology import topology_signature, topology_equivalent

__all__ = [
    "netlist_to_schemdraw",
    "schemdraw_to_netlist",
    "netlist_to_asc",
    "netlist_to_sheet",
    "asc_to_netlist",
    "topology_signature",
    "topology_equivalent",
]

try:
    from importlib.metadata import PackageNotFoundError, version as _version

    __version__ = _version("ltspice-knowhow")
except PackageNotFoundError:  # running from a source checkout
    __version__ = "0.1.0.dev0"
