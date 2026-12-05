"""Library parts with a right-hand pin, missing pin numbers, and A devices."""
from __future__ import annotations

import pytest

from ltspice_knowhow import netlist_to_asc
from ltspice_knowhow.parser import sheet_layout as layout
from ltspice_knowhow.parser.asc_parser import AsyParser

REGULATOR = layout.Shape(((0, 96), (128, 0), (-128, 0)), "DRL", (-128, -64, 128, 96), ("R0",))
LIBRARY = pytest.mark.skipif(
    AsyParser.get_terminal_offsets("LT1086", "R0") is None,
    reason="LTspice's symbol library is not available",
)


def test_the_name_leaves_the_right_hand_pin_free() -> None:
    part = layout.Part(REGULATOR, ("adj", "out", "in"), "XU1", "LT1086")
    router = layout._Router([part], [layout.Placed()])
    for pin, outs in router.exit.items():
        assert not outs & router.blocked, pin


@LIBRARY
def test_a_regulator_is_wired() -> None:
    asc = netlist_to_asc(
        "* t\nV1 in 0 10\nR1 out adj 121\nR2 adj 0 365\nR3 out 0 50\n"
        "XU1 adj out in LT1086\n.lib LT1083.lib\n.op\n.end\n"
    )
    flags = sorted(x.split()[3] for x in asc.splitlines() if x.startswith("FLAG"))
    assert [f for f in flags if f != "0"] == ["adj", "in", "out"]


@LIBRARY
@pytest.mark.parametrize("nodes", ["set out in in", "nc set out in in"])
def test_a_symbol_without_pin_one_is_not_drawn(nodes: str) -> None:
    asc = netlist_to_asc(
        f"* t\nV1 in 0 5\nR1 set 0 330k\nR2 out 0 10\nXU1 {nodes} LT3080\n.lib LT3080.sub\n.op\n.end\n"
    )
    assert f"!XU1 {nodes} LT3080" in asc
    assert "SYMBOL LT3080" not in asc


@LIBRARY
def test_a_sheet_with_a_devices_is_wired() -> None:
    asc = netlist_to_asc(
        "* t\nV1 clk 0 PULSE(0 1 1u 10n 10n 5u 10u)\nA1 qb 0 clk 0 0 qb q 0 DFLOP\n"
        "R1 q 0 10k\n.tran 0 1m\n.end\n"
    )
    assert "SYMBOL dflop " in asc
    assert "!A1" not in asc
    flags = sorted(x.split()[3] for x in asc.splitlines() if x.startswith("FLAG"))
    assert flags == ["0", "0", "clk", "q", "qb"]
