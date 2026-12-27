"""LTspice reads the first line of a netlist as its title."""
from __future__ import annotations

import subprocess

import pytest

from ltspice_knowhow.cli import _count_components
from ltspice_knowhow.parser.asc_parser import _find_ltspice_exe, _has_interactive_windows_desktop
from ltspice_knowhow.parser.netlist_to_asc import NetlistParser, without_title

REST = "V1 in 0 1\nR1 in out 1k\nC1 out 0 1n\n.tran 1m\n.end\n"
TITLES = [
    "Buck converter 12 V", "Colpitts oscillator test", "Relay driver circuit", "LC filter",
    "Voltage doubler", "Diode in 5 V circuit", "RC low pass", "Low-pass filter 1 kHz",
    "Half bridge 100 V", "Ideal transformer demo", "MOSFET switch test",
    "Error amplifier 3", "Simple test", "Emitter follower", "Transformer test", "Kelvin sensing demo",
    "Gain stage out 2", "Current mirror", "Inverter 3 phase", "Output stage", "X-ray tube supply",
    "Q factor test", "Class D amplifier", "Five resistors in parallel", "JFET source follower",
    "Boost converter: Vin=12 Vout=24", "Regulator V=5", "単純な回路",
]
PARTS = [
    "R9 in 0 1k", "Rload out 0 {RL}", "C9 out 0 1n", "L9 in out 10u Rser=1m", "V9 b 0 SINE(0 1 1k)",
    "Vin out 0 AC 1", "I9 0 out 1m", "D9 out 0 DX", "Q9 out in 0 QX", "M9 out in 0 0 MX",
    "B9 out 0 V=V(in)", "E9 out 0 in 0 2", "S9 out 0 in 0 SW", "X9 in out 0 sub", "Vdd in out 5",
    "T9 in 0 out 0 Td=1n Z0=50", "Rfeedback in out 10k",
]


@pytest.mark.parametrize("title", TITLES)
def test_a_title_is_no_part(title: str) -> None:
    parser = NetlistParser().parse_string(f"{title}\n{REST}")
    assert [c.name for c in parser.components] == ["V1", "R1", "C1"]
    assert parser.title == title
    assert _count_components(f"{title}\n{REST}") == 3


def test_a_title_shaped_like_a_diode_requires_deck_mode() -> None:
    text = f"Differential pair in bipolar\n{REST}"
    assert NetlistParser().parse_string(text).components[0].name == "Differential"
    assert NetlistParser("deck").parse_string(text).components[0].name == "V1"


@pytest.mark.parametrize("part", PARTS)
def test_a_part_on_the_first_line_is_kept(part: str) -> None:
    parser = NetlistParser().parse_string(f"{part}\n{REST}")
    assert [c.name for c in parser.components] == [part.split()[0], "V1", "R1", "C1"]
    assert without_title(f"{part}\n{REST}").startswith(part)


@pytest.mark.parametrize("part", ["R1 a b 1k", "D1 a b DX"])
def test_a_part_alone_is_kept(part: str) -> None:
    assert len(NetlistParser().parse_string(part).components) == 1


@pytest.mark.skipif(
    _find_ltspice_exe() is None or not _has_interactive_windows_desktop(),
    reason="LTspice is not available",
)
def test_ltspice_skips_the_title(tmp_path) -> None:
    cir = tmp_path / "t.cir"
    cir.write_text("Buck converter 12 V\nV1 in 0 1\nR1 in 0 1k\n.op\n.end\n")
    subprocess.run([str(_find_ltspice_exe()), "-b", str(cir)], timeout=60, check=False)
    raw = cir.with_suffix(".raw").read_bytes().replace(b"\0", b"").lower()
    assert b"i(r1)" in raw and b"uck" not in raw.split(b"variables:")[1]
