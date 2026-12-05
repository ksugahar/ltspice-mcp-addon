"""LTspice's universal op-amp is drawn as its symbol with the line's own numbers."""
from __future__ import annotations

import re
import subprocess

import pytest

from ltspice_knowhow import netlist_to_asc
from ltspice_knowhow.parser.asc_parser import (
    AsyParser,
    _find_ltspice_exe,
    _has_interactive_windows_desktop,
)

pytestmark = pytest.mark.skipif(
    AsyParser.get_terminal_offsets("UniversalOpAmp2", "R0") is None,
    reason="LTspice's symbol library is not available",
)

LIB = ".lib UniversalOpAmp2.lib"
CALLS = {
    "level1": "Avol=1Meg GBW=10Meg",
    "level2": "Avol=1Meg GBW=10Meg Slew=10Meg En=10n",
    "level3a": "Avol=100k phimargin=60",
    "level4": "Avol={av} GBW=1Meg",
}
PLAIN = {"none": ("level2", "")}


def _sheet(model: str, values: str, more: str) -> str:
    return netlist_to_asc(
        "* t\nV1 in 0 AC 1\nVP vcc 0 15\nVM vee 0 -15\nR1 in x 10k\nR2 x out 100k\n"
        f"XU1 0 x vcc vee out {model} {values}\n{more}\n.param av=1Meg\n.ac dec 10 10 1Meg\n.end\n"
    )


@pytest.mark.parametrize("model", CALLS)
def test_the_op_amp_is_a_symbol_and_its_numbers_are_shown(model: str) -> None:
    lib = f".lib UniversalOpAmp{model[5:]}.lib"
    asc = _sheet(model, CALLS[model], lib)
    assert f"SYMBOL UniversalOpAmp{model[5:]} " in asc
    assert "!XU1" not in asc
    assert f";XU1 {model} {CALLS[model]}" in asc


@pytest.mark.parametrize(
    "more",
    [
        ".lib mine.lib",
        f"{LIB}\n.subckt level2 1 2 3 4 5\nR1 1 5 1k\n.ends",
    ],
)
def test_another_level2_stays_text(more: str) -> None:
    assert "!XU1 0 x vcc vee out level2" in _sheet("level2", "Avol=1", more)


@pytest.mark.skipif(
    _find_ltspice_exe() is None or not _has_interactive_windows_desktop(),
    reason="LTspice is not available",
)
@pytest.mark.parametrize("model, values", [*CALLS.items(), *PLAIN.values()])
def test_ltspice_reads_the_same_line(model: str, values: str, tmp_path) -> None:
    sheet = tmp_path / "t.asc"
    lib = f".lib UniversalOpAmp{model[5:]}.lib"
    sheet.write_text(_sheet(model, values, lib), encoding="utf-8")
    subprocess.run([str(_find_ltspice_exe()), "-netlist", str(sheet)], timeout=60, check=False)
    net = (tmp_path / "t.net").read_bytes().replace(b"\0", b"").decode("latin1")
    line = next(row for row in net.splitlines() if "XU1 " in row and row[:1] == "X")
    got = re.sub(r"^.*?XU1 ", "XU1 ", line).split(";")[0].split()
    assert got == f"XU1 0 x vcc vee out {model} {values}".split()
