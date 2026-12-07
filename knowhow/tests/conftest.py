"""Shared pytest configuration.

The converter now defaults to the *auto* extraction backend (it uses
LTspice's own ``-netlist`` when LTspice.exe is installed). That is the
right production default, but it would make the test suite slow,
machine-dependent, and non-deterministic. This autouse fixture pins the
default back to the pure-Python extractor for every test by setting
``LTSPICE_NETLIST_PREFER=0``; tests that specifically exercise the
LTspice backend opt in explicitly and are skipped when LTspice is
absent (see ``test_ltspice_backend.py``).
"""
from __future__ import annotations

import os
import sys

import pytest

# The Schemdraw tests draw figures. Without this, matplotlib picks its Tk
# backend on Windows, which fails on a Python whose Tcl/Tk is not installed
# (the CI runner's) and opens windows elsewhere. Set before any test imports
# matplotlib.
os.environ["MPLBACKEND"] = "Agg"

# Fixture folders hold generated scripts named like tests; they are data.
collect_ignore_glob = ["fixtures/*"]


@pytest.fixture(autouse=True)
def _deterministic_pure_python_backend(monkeypatch):
    monkeypatch.setenv("LTSPICE_NETLIST_PREFER", "0")


@pytest.fixture(autouse=True)
def _close_figures():
    """Close the figures a test drew, so a long run keeps no hundreds open."""
    yield
    plt = sys.modules.get("matplotlib.pyplot")
    if plt is not None:
        plt.close("all")
