"""A devices and a netlist's own subcircuits drawn as symbols."""
from __future__ import annotations

import subprocess

import pytest

from ltspice_knowhow import netlist_to_asc, netlist_to_sheet
from ltspice_knowhow.ops import circuit_netlist_to_sheet
from ltspice_knowhow.parser.asc_parser import (
    AsyParser,
    _find_ltspice_exe,
    _has_interactive_windows_desktop,
)

LIBRARY = pytest.mark.skipif(
    AsyParser.get_terminal_offsets("dflop", "R0") is None,
    reason="LTspice's symbol library is not available",
)
OWN = (
    "* t\nV1 in 0 AC 1\nX1 in out 0 rc r=2k\nR1 out 0 10k\n"
    ".subckt rc a b g r=1k\nR1 a b {r}\nC1 b g 1n\n.ends\n.ac dec 10 10 1Meg\n.end\n"
)
GATE = (
    "* t\nV1 a 0 1\nV2 b 0 1\nA1 a b 0 0 0 0 y 0 AND Td=10n\nR1 y 0 1k\n.tran 1u\n.end\n"
)


def test_an_own_subcircuit_is_a_block_with_its_symbol_file() -> None:
    sheet = netlist_to_sheet(OWN)
    assert list(sheet["symbols"]) == ["sub_rc.asy"]
    symbol = sheet["symbols"]["sub_rc.asy"]
    assert "SYMATTR Prefix X" in symbol and "SYMATTR Value rc" in symbol
    names = [x.split()[2] for x in symbol.splitlines() if x.startswith("PINATTR PinName")]
    assert names == ["a", "b", "g"]
    assert "SYMBOL sub_rc " in sheet["asc"]
    assert "SYMATTR SpiceLine r=2k" in sheet["asc"]
    assert "!X1" not in sheet["asc"]
    assert circuit_netlist_to_sheet(OWN) == sheet


def test_netlist_to_asc_keeps_it_as_text() -> None:
    asc = netlist_to_asc(OWN)
    assert "!X1 in out 0 rc r=2k" in asc
    assert "sub_rc" not in asc


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (".ac dec", ".save V(x1:b)\n.ac dec"),  # LTspice names the drawn part's inside otherwise
        ("X1 in out 0", "X1 in out"),  # not the subcircuit's pins
        (".subckt rc", ".subckt other"),  # not in the netlist
    ],
)
def test_one_the_block_cannot_say_stays_text(old: str, new: str) -> None:
    sheet = netlist_to_sheet(OWN.replace(old, new))
    assert sheet["symbols"] == {}
    assert "!X1 " in sheet["asc"]


@LIBRARY
def test_an_a_device_is_its_symbol_with_unused_pins_open() -> None:
    asc = netlist_to_asc(GATE)
    assert "SYMBOL and " in asc
    assert "SYMATTR InstName A1\nSYMATTR Value Td=10n" in asc
    flags = sorted(x.split()[3] for x in asc.splitlines() if x.startswith("FLAG"))
    assert flags == ["0", "0", "0", "a", "b", "y"]


@LIBRARY
@pytest.mark.parametrize(
    "line", ["A1 a b 0 0 0 0 y 0 NOSUCH", "A1 0 0 0 0 0 0 0 0 AND", 'A1 a b 0 0 0 0 y 0 AND X="1"']
)
def test_an_a_device_without_a_symbol_for_it_stays_text(line: str) -> None:
    asc = netlist_to_asc(GATE.replace("A1 a b 0 0 0 0 y 0 AND Td=10n", line))
    assert f"!{line}" in asc


@LIBRARY
@pytest.mark.skipif(
    _find_ltspice_exe() is None or not _has_interactive_windows_desktop(),
    reason="LTspice is not available",
)
@pytest.mark.parametrize(
    ("netlist", "line"),
    [(GATE, "A1 a b 0 0 0 0 y 0 AND Td=10n"), (OWN, "X1 in out 0 rc r=2k")],
)
def test_ltspice_reads_the_same_line_back(netlist: str, line: str, tmp_path) -> None:
    sheet = netlist_to_sheet(netlist)
    for name, text in sheet["symbols"].items():
        (tmp_path / name).write_text(text)
    asc = tmp_path / "t.asc"
    asc.write_text(sheet["asc"])
    subprocess.run([str(_find_ltspice_exe()), "-netlist", str(asc)], timeout=60, check=False)
    data = asc.with_suffix(".net").read_bytes()
    text = data.decode("utf-16" if data[:2] == b"\xff\xfe" else "cp1252")
    assert line.lower() in text.lower()
