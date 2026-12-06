"""netlist_to_schemdraw draws the circuit it is given, as one sees it."""
from __future__ import annotations

import glob
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ltspice_knowhow import netlist_to_schemdraw, schemdraw_to_netlist
from ltspice_knowhow.topology import topology_equivalent
from schemdraw_check import visible_netlist
from test_sheet_layout import CIRCUITS, _netlist

HERE = os.path.dirname(__file__)
CASES = {name: _netlist(name) for name in CIRCUITS}
for path in sorted(glob.glob(os.path.join(HERE, "fixtures", "bidirectional", "*.cir"))):
    with open(path, encoding="utf-8") as handle:
        CASES[os.path.basename(path)[:-4]] = handle.read()


@pytest.mark.parametrize("name", CASES)
def test_the_picture_shows_the_netlist(name: str, tmp_path, capsys) -> None:
    pytest.importorskip("schemdraw")
    netlist = CASES[name]
    seen = visible_netlist(netlist_to_schemdraw(netlist, name), netlist, str(tmp_path))
    assert topology_equivalent(netlist, seen)[0], seen


@pytest.mark.parametrize("name", CASES)
def test_the_script_still_reads_back(name: str, tmp_path, monkeypatch) -> None:
    pytest.importorskip("schemdraw")
    monkeypatch.chdir(tmp_path)
    netlist = CASES[name]
    back = schemdraw_to_netlist(netlist_to_schemdraw(netlist, name), name)
    assert topology_equivalent(netlist, back)[0]


def test_stock_parts_are_not_boxed() -> None:
    script = netlist_to_schemdraw(_netlist("amplifier"), "amplifier")
    assert "elm.Ic(" not in script and "PinBox(" not in script
    assert "elm.BjtNpn()" in script


@pytest.mark.parametrize("name", CASES)
def test_only_unknown_symbols_are_boxed(name: str) -> None:
    script = netlist_to_schemdraw(CASES[name], name)
    boxed = [line.split(".label('")[1].split("'")[0]
             for line in script.splitlines() if line.lstrip().startswith("PinBox(")]
    assert not [part for part in boxed if part[0].upper() in "RCLDVIBQ"], boxed


def test_a_waveform_source_shows_its_plus_pin() -> None:
    """schemdraw draws no + on a sine or pulse source; the script adds one."""
    script = netlist_to_schemdraw(_netlist("amplifier"), "amplifier")
    sine = [line for line in script.splitlines() if "elm.SourceSin()" in line]
    assert sine and all(".label('+'," in line for line in sine)


@pytest.mark.parametrize("name", ["amplifier", "bridge"])
def test_the_hidden_netlist_widens_no_picture(name: str) -> None:
    pytest.importorskip("schemdraw")
    import schemdraw.elements as elm

    script = netlist_to_schemdraw(_netlist(name), name).split("    _saved")[0]
    space: dict = {}
    exec(script, space)
    boxes = [(e.get_bbox(transform=True), isinstance(e, elm.Annotate)) for e in space["d"].elements]
    shown = [b for b, hidden in boxes if not hidden]
    for box, hidden in boxes:
        if hidden:
            assert min(b.xmin for b in shown) <= box.xmin and box.xmax <= max(b.xmax for b in shown)
            assert min(b.ymin for b in shown) <= box.ymin and box.ymax <= max(b.ymax for b in shown)


def test_writing_the_script_needs_no_schemdraw() -> None:
    code = (
        "import sys; sys.modules['schemdraw'] = None\n"
        "from ltspice_knowhow import netlist_to_schemdraw\n"
        f"print(len(netlist_to_schemdraw({_netlist('bridge')!r})))\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
