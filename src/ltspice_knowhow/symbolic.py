"""Symbolic linear-circuit analysis through the optional ``lcapy`` package.

``lcapy`` is not a dependency of ``ltspice_knowhow``.  When it is not installed,
:func:`symbolic_analysis` returns an explanatory error string instead of
raising, and :func:`lcapy_available` reports ``False``.

Lcapy uses its own netlist syntax, which is close to SPICE for passive parts
and ideal sources.  :func:`clean_netlist_for_lcapy` keeps those element lines
and drops comments and dot directives before handing the text to Lcapy.
"""
from __future__ import annotations

import importlib
import math
from typing import Any


ANALYSIS_TYPES = ("transfer", "impedance", "admittance")
BODE_FREQUENCIES_HZ = (1.0, 10.0, 100.0, 1e3, 1e4, 1e5, 1e6)
_LCAPY_ELEMENT_PREFIXES = "RLCVIWE"


def lcapy_available() -> bool:
    """Return True when the optional ``lcapy`` package can be imported."""
    return _import_lcapy() is not None


def clean_netlist_for_lcapy(netlist: str) -> str:
    """Keep the R, L, C, V, I, W and E element lines that Lcapy understands."""
    from .parser.netlist_to_asc import without_title

    lines = []
    for line in without_title(netlist).splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("*") or stripped.startswith("."):
            continue
        if stripped[0].upper() in _LCAPY_ELEMENT_PREFIXES:
            lines.append(stripped)
    return "\n".join(lines)


def symbolic_analysis(
    netlist: str,
    input_node: str = "1",
    output_node: str = "2",
    analysis_type: str = "transfer",
) -> str:
    """Closed-form transfer function, impedance or admittance using Lcapy.

    Args:
        netlist: SPICE-like netlist text (R, L, C, V, I supported).  Comments
            and directives such as ``.tran`` or ``.end`` are ignored.
        input_node: Input node name (default ``'1'``).
        output_node: Output node name (default ``'2'``).
        analysis_type: ``'transfer'`` (default), ``'impedance'`` or
            ``'admittance'``.

    Returns:
        Markdown report.  For ``transfer`` it contains H(s), the DC gain,
        poles, zeros and a Bode magnitude/phase table at decade frequencies.
        Errors are returned as strings starting with ``ERROR:``.
    """
    if analysis_type not in ANALYSIS_TYPES:
        return (
            f"ERROR: Unknown analysis_type '{analysis_type}'. "
            "Use transfer/impedance/admittance."
        )
    lcapy = _import_lcapy()
    if lcapy is None:
        return "ERROR: lcapy not installed. Install with: pip install lcapy"

    lcapy_netlist = clean_netlist_for_lcapy(netlist)
    if not lcapy_netlist:
        return "ERROR: No passive components found for symbolic analysis"

    try:
        cct = lcapy.Circuit(lcapy_netlist)
    except Exception as exc:
        return f"ERROR: Lcapy failed to parse netlist: {exc}\n\nCleaned netlist:\n{lcapy_netlist}"

    lines = [
        "## Symbolic Analysis (Lcapy)",
        "",
        "### Cleaned Netlist",
        "```",
        lcapy_netlist,
        "```",
        "",
    ]
    try:
        if analysis_type == "transfer":
            lines += _transfer_report(cct, input_node, output_node)
        elif analysis_type == "impedance":
            z = cct.impedance(input_node, "0")
            lines += [f"### Impedance Z({input_node},0)", "```", f"Z(s) = {z}", "```"]
        else:
            y = cct.admittance(input_node, "0")
            lines += [f"### Admittance Y({input_node},0)", "```", f"Y(s) = {y}", "```"]
    except Exception as exc:
        lines.append(f"\n**Analysis error:** {exc}")
    return "\n".join(lines)


def _transfer_report(cct: Any, input_node: str, output_node: str) -> list[str]:
    h = cct.transfer(input_node, "0", output_node, "0")
    lines = [
        f"### Transfer Function H(s) = V({output_node})/V({input_node})",
        "```",
        f"H(s) = {h}",
        "```",
        "",
    ]
    try:
        lines.append(f"**DC gain:** H(0) = {h(0)}")
    except Exception:
        pass
    try:
        poles = list(h.poles().keys())
        zeros = list(h.zeros().keys())
        lines.append(f"**Poles ({len(poles)}):** {poles}")
        lines.append(f"**Zeros ({len(zeros)}):** {zeros}")
    except Exception:
        pass
    lines += [
        "",
        "### Bode Plot",
        "| Frequency [Hz] | Magnitude [dB] | Phase [°] |",
        "|----------------|----------------|-----------|",
    ]
    for f in BODE_FREQUENCIES_HZ:
        try:
            value = h(1j * 2.0 * math.pi * f)
            val = complex(getattr(value, "cval", value))
            mag = abs(val)
            mag_db = 20.0 * math.log10(mag) if mag > 0 else -float("inf")
            phase_deg = math.degrees(math.atan2(val.imag, val.real))
            lines.append(f"| {f:>14.3g} | {mag_db:+14.2f} | {phase_deg:+9.1f} |")
        except Exception:
            lines.append(f"| {f:>14.3g} | (eval failed)  |           |")
    return lines


def _import_lcapy() -> Any:
    try:
        return importlib.import_module("lcapy")
    except ImportError:
        return None
