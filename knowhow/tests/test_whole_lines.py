"""Nothing a netlist says is lost: continued lines and lesser elements."""
from __future__ import annotations

import pytest

from ltspice_knowhow import netlist_to_asc
from ltspice_knowhow.parser.netlist_to_asc import NetlistParser

HEAD = "* t\nV1 a 0 1\nR1 a b 1k\n"


@pytest.mark.parametrize("between", ["", "* a comment\n", "\n"])
def test_a_continued_line_is_one_line(between: str) -> None:
    asc = netlist_to_asc(f"* t\nV1 a 0 1\nR1 a b ; note\n{between}+ 47k ; note\nC1 b 0 1n\n.tran\n+ 1m\n.end\n")
    assert "SYMATTR Value 47k" in asc
    assert "!.tran 1m" in asc


def test_a_continued_line_in_a_subcircuit() -> None:
    parser = NetlistParser().parse_string("* t\nX1 a 0 s\n.subckt s p\n+ q\nR1 p q 1k\n.ends\n.end\n")
    assert parser.directives[0].text == r".subckt s p q\nR1 p q 1k\n.ends"


@pytest.mark.parametrize(
    "line",
    ["W1 b 0 V1 SX", "Z1 b a 0 MESF", "U1 b c 0 URCX L=1", "N1 a b OSDIX", "P1 a b CPLX", "Y1 a b MX"],
)
def test_an_element_without_a_symbol_stays_text(line: str) -> None:
    assert f"!{line}" in netlist_to_asc(f"{HEAD}{line}\n.tran 1m\n.end\n")


def test_a_lossy_line_is_drawn() -> None:
    asc = netlist_to_asc(
        f"{HEAD}O1 b 0 c 0 CAB\nR2 c 0 50\n.model CAB LTRA(Len=1 R=1 L=1u C=1n)\n.tran 1m\n.end\n"
    )
    assert "SYMBOL ltline " in asc
    assert "SYMATTR InstName O1\nSYMATTR Value CAB" in asc


def test_a_title_may_begin_with_the_letter_of_a_lossy_line() -> None:
    parser = NetlistParser().parse_string("Oscillator with two stages\nV1 a 0 1\nR1 a 0 1k\n.end\n")
    assert [c.name for c in parser.components] == ["V1", "R1"]


@pytest.mark.parametrize(("kind", "name"), [("NMOS", "nmos4"), ("PMOS", "pmos4")])
def test_a_body_on_its_own_node_is_a_fourth_pin(kind: str, name: str) -> None:
    asc = netlist_to_asc(
        f"* t\nV1 d 0 5\nV2 g 0 2\nR1 s 0 1k\nM1 d g s 0 MX W=1u L=1u\n.model MX {kind}(Vto=1)\n.op\n.end\n"
    )
    assert f"SYMBOL {name} " in asc
    assert "SYMATTR Value MX W=1u L=1u" in asc
    assert "!M1" not in asc
