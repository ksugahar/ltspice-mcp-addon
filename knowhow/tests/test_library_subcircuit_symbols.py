"""An X part with a library symbol is wired and keeps the library's model."""
from __future__ import annotations

import subprocess

import pytest

from ltspice_knowhow import netlist_to_asc
from ltspice_knowhow.parser.asc_parser import (
    AsyParser,
    _find_ltspice_exe,
    _has_interactive_windows_desktop,
)

CIRCUITS = {
    "LT1001": (
        "V1 in 0 AC 1\nVP vcc 0 15\nVM vee 0 -15\nR1 x 0 1k\nR2 x out 99k\n"
        "XU1 in x vcc vee out LT1001\n.lib LTC.lib\n.ac dec 10 1 10Meg"
    ),
    "NE555": (
        "V1 vcc 0 5\nR1 vcc d 10k\nR2 d t 10k\nC1 t 0 10n\nC2 cv 0 10n\nR3 out 0 10k\n"
        "XU1 0 t out vcc cv t d vcc NE555\n.lib NE555.sub\n.ic V(t)=0\n.tran 1m"
    ),
}

pytestmark = pytest.mark.skipif(
    AsyParser.get_terminal_offsets("LT1001", "R0") is None,
    reason="LTspice's symbol library is not available",
)


def _sheet(name: str) -> str:
    return netlist_to_asc(f"* {name}\n{CIRCUITS[name]}\n.end\n")


@pytest.mark.parametrize("name", CIRCUITS)
def test_the_symbol_keeps_the_file_its_model_is_in(name: str) -> None:
    lines = _sheet(name).splitlines()
    assert any(line.startswith(f"SYMBOL {name} ") for line in lines)
    assert not any(line.startswith("SYMATTR SpiceModel") for line in lines)


@pytest.mark.parametrize("name", CIRCUITS)
def test_every_net_is_labelled_once(name: str) -> None:
    flags = [line.split()[3] for line in _sheet(name).splitlines() if line.startswith("FLAG")]
    nets = [flag for flag in flags if flag != "0"]
    assert len(nets) == len(set(nets))


def test_a_sheet_of_sixty_parts_is_wired() -> None:
    rows = [f"L{k} n{k - 1} n{k} 1u\nC{k} n{k} 0 400p" for k in range(1, 31)]
    asc = netlist_to_asc("* t\nV1 n0 0 AC 1\n" + "\n".join(rows) + "\n.ac dec 10 1k 1Meg\n.end\n")
    flags = [line.split()[3] for line in asc.splitlines() if line.startswith("FLAG")]
    assert sorted(f for f in flags if f != "0") == sorted(f"n{k}" for k in range(31))


@pytest.mark.skipif(
    _find_ltspice_exe() is None or not _has_interactive_windows_desktop(),
    reason="LTspice is not available",
)
@pytest.mark.parametrize("name", CIRCUITS)
def test_ltspice_runs_the_sheet(name: str, tmp_path) -> None:
    sheet = tmp_path / "t.asc"
    sheet.write_text(_sheet(name), encoding="utf-8")
    subprocess.run([str(_find_ltspice_exe()), "-Run", "-b", str(sheet)], timeout=60, check=False)
    assert (tmp_path / "t.raw").stat().st_size > 0
