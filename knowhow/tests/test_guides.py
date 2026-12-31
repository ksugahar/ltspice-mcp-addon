"""The guides name only what the package has, and their examples and tables hold."""
from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

import ltspice_knowhow
from ltspice_knowhow.conversion import netlist_to_asc, schemdraw_to_netlist
from ltspice_knowhow.parser.asc_parser import AsyParser

GUIDES = Path(ltspice_knowhow.__file__).parent / "guides"
FORMAT = (GUIDES / "ltspice_format_guide.md").read_text(encoding="utf-8")
SCHEMDRAW = (GUIDES / "schemdraw_guide.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("path", sorted(GUIDES.glob("*.md")), ids=lambda p: p.name)
def test_every_name_exists(path):
    for name in set(re.findall(r"\bltspice_knowhow(?:\.\w+)+", path.read_text(encoding="utf-8"))):
        parts = name.split(".")
        for cut in range(len(parts), 0, -1):
            try:
                found = importlib.import_module(".".join(parts[:cut]))
                break
            except ModuleNotFoundError:
                continue
        for attribute in parts[cut:]:
            found = getattr(found, attribute)


def test_schemdraw_example_gives_the_netlist_shown():
    code, shown = re.search(r"```python\n(.*?)```.*?```text\n(.*?)```", SCHEMDRAW, re.S).groups()
    names: dict = {}
    exec(code, names)
    assert names["netlist"].strip() == shown.strip()
    assert "SYMBOL voltage" in names["asc_text"]


def test_format_example_is_what_the_converter_writes():
    example = FORMAT[FORMAT.index("### Minimal example"):]
    netlist, sheet = re.findall(r"```text\n(.*?)```", example, re.S)[:2]
    assert netlist_to_asc(netlist).strip() == sheet.strip()


def test_pin_table_is_the_one_in_use():
    rows = re.findall(r"^\| (`.*?`) \| (R\d+) \| `(.*?)` \| `(.*?)` \|$", FORMAT, re.M)
    assert len(rows) == 16
    for symbols, rotation, *pins in rows:
        shown = tuple(eval(pin, {"x": 0, "y": 0}) for pin in pins)
        for symbol in re.findall(r"`(\w+)`", symbols):
            assert AsyParser.get_terminal_offsets(symbol, rotation) == shown, (symbol, rotation)


def _up(element: str) -> list[str]:
    return schemdraw_to_netlist(
        "with schemdraw.Drawing(show=False) as d:\n    elm.Ground()\n"
        f"    elm.{element}().up().label('1 5')\n    elm.Resistor().right().label('R1 1k')\n"
    ).splitlines()[1:-1]


@pytest.mark.parametrize(
    ("element", "nodes"),
    [(name, "1 0") for name in ("SourceV", "SourceSin", "SourcePulse", "SourceSquare", "SourceRamp",
                                "SourceTriangle", "SourceControlledV")]
    + [(name, "0 1") for name in ("SourceI", "SourceControlledI", "BatteryCell", "Battery", "BatteryDouble")],
)
def test_first_node_of_a_source_is_the_drawn_one(element, nodes):
    """+ at the end, the long plate at the start, and an arrow from start to end."""
    assert _up(element)[0].split()[1:3] == nodes.split()


def test_a_part_without_a_spice_element_is_reported():
    lines = _up("Fuse")
    assert lines[0].startswith("* WARNING: Fuse") and lines[1:] == ["R1 1 2 1k"]
