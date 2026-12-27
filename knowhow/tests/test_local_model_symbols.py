"""Devices with a local ``.model`` are drawn as symbols, not as text lines."""
from __future__ import annotations

import subprocess

import pytest

from ltspice_knowhow import asc_to_netlist, netlist_to_asc
from ltspice_knowhow.parser.asc_parser import (
    _find_ltspice_exe,
    _has_interactive_windows_desktop,
)

DRAWN = {
    "diode": ("D1 a b DX", ".model DX D(Is=1e-14)", "diode", "DX"),
    "diode_area": ("D1 a b DX 2", ".model DX D(Is=1e-14)", "diode", "DX 2"),
    "npn": ("Q1 a b c QX", ".model QX NPN(Bf=100)", "npn", "QX"),
    # The type decides the symbol, not the model's name.
    "pnp": ("Q1 a b c QX", ".model QX PNP(Bf=100)", "pnp", "QX"),
    "npn_grounded_substrate": ("Q1 a b c 0 QX", ".model QX NPN(Bf=100)", "npn", "QX"),
    "njf": ("J1 a b c JX", ".model JX NJF(Vto=-2)", "njf", "JX"),
    "pjf": ("J1 a b c JX", ".model JX PJF(Vto=-2)", "pjf", "JX"),
    "nmos": ("M1 a b c c MX L=1u W=10u", ".model MX NMOS(Vto=1)", "nmos", "MX L=1u W=10u"),
    "pmos": ("M1 a b c c MX", ".model MX PMOS(Vto=-1)", "pmos", "MX"),
    "vdmos_three_nodes": ("M1 a b c MX", ".model MX VDMOS(Vto=3)", "nmos", "MX"),
    "vdmos_p": ("M1 a b c MX", ".model MX VDMOS(pchan Vto=-3)", "pmos", "MX"),
    # LTspice writes the source as the body itself, also for a VDMOS.
    "vdmos_explicit_body": ("M1 a b c c MX", ".model MX VDMOS(pchan Vto=-3)", "pmos", "MX"),
}

#: The symbol cannot say what these lines say, so they stay text.
KEPT_AS_TEXT = {
    "substrate_not_ground": ("Q1 a b c sub QX", ".model QX NPN(Bf=100)"),
    "ako": ("D1 a b DX", ".model DX ako:DY D(Is=1e-14)"),
    # LTspice would also load its library, and stop at two definitions.
    "library_part": ("Q1 a b c 2N3904", ".model 2N3904 NPN(Bf=100)"),
    # LTspice writes ".model NPN NPN" itself beside a drawn transistor.
    "built_in_name": ("Q1 a b c NPN", ".model NPN NPN(Bf=100)"),
    "wrong_type": ("D1 a b DX", ".model DX NPN(Bf=100)"),
}

LOADS = "V1 a 0 5\nR1 a b 1k\nR2 b 0 2k\nR3 c 0 3k\nR4 sub 0 4k\n"


_LIVE = pytest.mark.skipif(
    _find_ltspice_exe() is None or not _has_interactive_windows_desktop(),
    reason="LTspice is not available",
)


def _netlist(line: str, model: str) -> str:
    return f"* t\n{LOADS}{line}\n{model}\n.op\n.end\n"


def _cards(netlist: str) -> dict[str, list[str]]:
    """Each device card by name, with its node names and value."""
    rows = [line.split() for line in netlist.lower().splitlines()]
    return {parts[0]: parts[1:] for parts in rows if parts and parts[0][0].isalpha()}


@pytest.mark.parametrize("case", DRAWN)
def test_a_local_model_device_is_drawn(case: str) -> None:
    line, model, symbol, value = DRAWN[case]
    asc = netlist_to_asc(_netlist(line, model))
    if case == "npn_grounded_substrate":
        assert f"!{line}" in asc
        assert line in asc_to_netlist(asc, use_ltspice=False).splitlines()
        return
    assert f"SYMBOL {symbol} " in asc
    assert f"SYMATTR InstName {line.split()[0]}" in asc
    assert f"SYMATTR Value {value}" in asc.splitlines()
    assert f"!{line}" not in asc


@pytest.mark.parametrize("case", KEPT_AS_TEXT)
def test_a_device_no_symbol_can_say_stays_text(case: str) -> None:
    line, model = KEPT_AS_TEXT[case]
    asc = netlist_to_asc(_netlist(line, model))
    assert f"!{line}" in asc
    assert line in asc_to_netlist(asc, use_ltspice=False).splitlines()


@pytest.mark.parametrize("case", DRAWN)
def test_a_drawn_device_keeps_its_nodes_in_the_python_reader(case: str) -> None:
    line, model, _symbol, _value = DRAWN[case]
    name = line.split()[0].lower()
    last = 3 if name.startswith("d") else 4
    back = _cards(asc_to_netlist(netlist_to_asc(_netlist(line, model))))
    assert back[name][: last - 1] == line.lower().split()[1:last]


@_LIVE
def test_ltspice_runs_a_local_model_named_like_a_library_part(tmp_path) -> None:
    line, model = KEPT_AS_TEXT["library_part"]
    sheet = tmp_path / "t.asc"
    sheet.write_text(netlist_to_asc(_netlist(line, model)), encoding="utf-8")
    subprocess.run([str(_find_ltspice_exe()), "-Run", "-b", str(sheet)], timeout=60, check=False)
    log = (tmp_path / "t.log").read_bytes().replace(b"\0", b"").decode("latin1")
    assert "multiple definitions" not in log
    assert (tmp_path / "t.raw").stat().st_size > 0


@_LIVE
@pytest.mark.parametrize("case", DRAWN)
def test_ltspice_reads_the_same_circuit(case: str, tmp_path) -> None:
    line, model, _symbol, value = DRAWN[case]
    sheet = tmp_path / "t.asc"
    sheet.write_text(netlist_to_asc(_netlist(line, model)), encoding="utf-8")
    subprocess.run([str(_find_ltspice_exe()), "-netlist", str(sheet)], timeout=60, check=False)
    back = _cards((tmp_path / "t.net").read_bytes().replace(b"\0", b"").decode("latin1"))
    for name, card in _cards(LOADS).items():
        assert back[name] == card, name
    name = line.split()[0].lower()
    last = 3 if name.startswith("d") else 4
    assert back[name][: last - 1] == line.lower().split()[1:last]
    wanted = value.lower().split()
    assert back[name][-len(wanted) :] == wanted
