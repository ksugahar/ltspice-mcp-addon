"""A converted sheet is wired, keeps its circuit and draws nothing over another."""
from __future__ import annotations

import re
import time

import pytest

from ltspice_knowhow import asc_to_netlist, netlist_to_asc, topology_equivalent
from ltspice_knowhow.parser import sheet_layout as sl

CIRCUITS = {
    "rc": "V1 in 0 AC 1\nR1 in out 1k\nC1 out 0 100n\n.ac dec 20 10 100k",
    "bridge": (
        "V1 a b SINE(0 10 50)\nD1 a p DI\nD2 b p DI\nD3 0 a DI\nD4 0 b DI\n"
        "R1 p 0 100\n.model DI D(Ron=1m)\n.tran 60m"
    ),
    "amplifier": (
        "VCC vcc 0 12\nVS s 0 SINE(0 10m 1k)\nC1 s b 10u\nR1 vcc b 47k\nR2 b 0 10k\n"
        "RC vcc c 4.7k\nRE e 0 1k\nCE e 0 100u\nQ1 c b e QN\nC2 c out 10u\nRL out 0 100k\n"
        ".model QN NPN(Bf=200)\n.tran 10m"
    ),
    "switch": (
        "V1 vin 0 12\nVG g 0 PULSE(0 1 0 1n 1n 4.999u 10u)\nS1 vin sw g 0 SWI\nD1 0 sw DI\n"
        "L1 sw out 100u\nC1 out 0 100u\nR1 out 0 5\n.model SWI SW(Ron=1m)\n.model DI D\n.tran 20m"
    ),
    "controlled": (
        "V1 in 0 AC 1\nR1 in a 1k\nE1 b 0 a 0 10\nR2 b c 1k\nC1 c 0 1n\nG1 0 d c 0 1m\n"
        "R3 d 0 1k\n.ac dec 20 1k 10Meg"
    ),
}


def _netlist(name: str) -> str:
    return f"* {name}\n{CIRCUITS[name]}\n.end\n"


@pytest.mark.parametrize("name", CIRCUITS)
def test_every_net_is_wired_and_labelled_once(name: str) -> None:
    asc = netlist_to_asc(_netlist(name))
    labels = re.findall(r"(?m)^FLAG \S+ \S+ (\S+)", asc)
    named = [label for label in labels if label != "0"]
    assert sorted(named) == sorted(set(named))
    assert all(
        a == c or b == d
        for a, b, c, d in re.findall(r"(?m)^WIRE (\S+) (\S+) (\S+) (\S+)", asc)
    )


@pytest.mark.parametrize("name", CIRCUITS)
def test_the_circuit_is_kept(name: str) -> None:
    netlist = _netlist(name)
    same, info = topology_equivalent(netlist, asc_to_netlist(netlist_to_asc(netlist)))
    assert same, info


@pytest.mark.parametrize("name", CIRCUITS)
def test_one_netlist_gives_one_sheet(name: str) -> None:
    assert netlist_to_asc(_netlist(name)) == netlist_to_asc(_netlist(name))


def _part(shape: str, nodes: tuple[str, ...], name: str, value: str = "1k") -> sl.Part:
    return sl.Part(sl.SHAPES[shape], nodes, name, value, shape == "voltage")


def test_nothing_is_drawn_over_a_part_or_its_text() -> None:
    parts = [
        _part("voltage", ("in", "0"), "V1", "PULSE(0 1 0 1n 1n 4.999u 10u)"),
        _part("res", ("in", "b"), "R1"),
        _part("npn", ("c", "b", "0"), "Q1", "QN"),
        _part("res", ("in", "c"), "R2"),
        _part("cap", ("c", "0"), "C1", "100n"),
    ]
    drawing = sl.draw_sheet(parts)
    assert drawing is not None
    boxes = []
    for part, at in zip(parts, drawing.parts):
        boxes.append(sl._moved(sl._turned_box(part.shape.box, at.turn), at.x, at.y))
        boxes += [
            sl._text_box(at.x + x, at.y + y, text) for _n, text, x, y in sl._texts(part, at.turn)
        ]
    for i, one in enumerate(boxes):
        assert not any(sl._meet(one, other) for other in boxes[i + 1 :])
    for a, b, c, d in drawing.wires:
        wire = (min(a, c), min(b, d), max(a, c), max(b, d))
        for x0, y0, x1, y1 in boxes:
            inside = wire[0] < x1 and x0 < wire[2] and wire[1] < y1 and y0 < wire[3]
            assert not inside


def test_the_check_refuses_a_sheet_that_joins_two_nets() -> None:
    pins = {(0, 0): "a", (64, 0): "b"}
    flags = [(0, 0, "a"), (64, 0, "b")]
    assert sl.same_nodes(pins, [], flags)
    assert not sl.same_nodes(pins, [(0, 0, 64, 0)], flags)


def test_the_check_refuses_a_net_left_apart() -> None:
    pins = {(0, 0): "a", (64, 0): "a"}
    assert not sl.same_nodes(pins, [], [(0, 0, "a")])
    assert sl.same_nodes(pins, [], [(0, 0, "a"), (64, 0, "a")])
    assert sl.same_nodes(pins, [(0, 0, 64, 0)], [(0, 0, "a")])


def test_the_check_refuses_a_wire_ltspice_leaves_out() -> None:
    pins = {(0, 0): "a", (64, 0): "a"}
    flags = [(0, 0, "a")]
    assert not sl.same_nodes(pins, [(0, 0, 64, 0)], flags, [[(0, 0), (64, 0)]])


def test_a_sheet_of_the_largest_size_is_drawn_in_reasonable_time() -> None:
    lines = ["V1 n0 0 1"]
    for i in range(13):
        lines += [f"R{i} n{i} n{i + 1} 1k", f"C{i} n{i + 1} 0 1n", f"L{i} n{i + 1} m{i} 1u"]
    netlist = "* ladder\n" + "\n".join(lines) + "\n.op\n.end\n"
    start = time.perf_counter()
    asc = netlist_to_asc(netlist)
    assert time.perf_counter() - start < 60
    same, info = topology_equivalent(netlist, asc_to_netlist(asc))
    assert same, info


def _flow_part(name: str, nodes: tuple[str, ...], source: bool = False) -> sl.Part:
    return sl.Part(sl._VOLT if source else sl._RES, nodes, name, "1", source)


def test_layers_count_parts_from_the_source() -> None:
    parts = [_flow_part("V1", ("in", "0"), True), _flow_part("R1", ("in", "out")), _flow_part("C1", ("out", "0"))]
    assert sl.signal_layers(parts) == {0: 0, 1: 1, 2: 2}


def test_a_supply_rail_and_ground_lead_nowhere() -> None:
    parts = [
        _flow_part("VCC", ("vcc", "0"), True),
        _flow_part("R1", ("vcc", "a")),
        _flow_part("R2", ("vcc", "b")),
        _flow_part("R3", ("vcc", "c")),
        _flow_part("R4", ("d", "0")),
    ]
    assert sl.signal_layers(parts) == {0: 0}


def _symbol_x(asc: str) -> dict[str, int]:
    xs, last = {}, None
    for line in asc.splitlines():
        if line.startswith("SYMBOL "):
            last = int(line.split()[2])
        elif line.startswith("SYMATTR InstName ") and last is not None:
            xs[line.split()[2]] = last
    return xs


@pytest.mark.parametrize(("name", "order"), [("rc", ["V1", "R1", "C1"]), ("controlled", ["V1", "R1", "E1"])])
def test_the_signal_runs_from_left_to_right(name: str, order: list[str]) -> None:
    xs = _symbol_x(netlist_to_asc(_netlist(name)))
    assert [xs[n] for n in order] == sorted(xs[n] for n in order)


def test_a_long_value_is_written_on_its_parts_left() -> None:
    source = sl.Part(sl._VOLT, ("in", "0"), "V1", "PULSE(0 1 0 1n 1n 4.999u 10u)", True)
    texts = {n: (text, x, y) for n, text, x, y in sl._texts(source, "R0")}
    body = sl._turned_box(sl._VOLT.box, "R0")
    text, x, y = texts[3]
    assert x + sl.text_width(text) < body[0] and body[1] < y < body[3]
    assert texts[0][1] > body[2]  # the name on the right
    # Set by its right end in the sheet, so that it ends at the part.
    assert sl.value_on_left(source, "R0")
    assert any(w.startswith("WINDOW 3 ") and w.endswith(" Right 2") for w in sl._windows(source, "R0"))
    short = sl.Part(sl._VOLT, ("in", "0"), "V1", "1", True)
    assert not sl.value_on_left(short, "R0")
    assert {n: x for n, _t, x, _y in sl._texts(short, "R0")}[3] > body[2]


@pytest.mark.parametrize("name", CIRCUITS)
def test_labels_are_written_level(name: str) -> None:
    # LTspice writes a label upright when it stands on an upright wire only.
    asc = netlist_to_asc(_netlist(name))
    wires = [tuple(map(int, line.split()[1:5])) for line in asc.splitlines() if line.startswith("WIRE ")]
    flags = [line.split() for line in asc.splitlines() if line.startswith("FLAG ")]
    for _f, x, y, net in flags:
        if net == "0":
            continue
        on = [w for w in wires if sl._on((int(x), int(y)), w)]
        assert on and any(w[1] == w[3] for w in on), (net, x, y)


def test_the_signal_source_stands_left_of_the_bias_supply() -> None:
    # VS drives the amplifier; VCC only biases it.
    xs = _symbol_x(netlist_to_asc(_netlist("amplifier")))
    assert xs["VS"] < xs["C1"] and xs["VS"] < xs["VCC"]


@pytest.mark.parametrize("name", [*CIRCUITS, "boost"])
def test_ground_symbols_hang_downwards(name: str) -> None:
    # LTspice turns a ground symbol along the wire it ends.
    netlist = _netlist(name) if name in CIRCUITS else (
        "* boost\nVIN vin 0 DC 96\nBSS gate 0 V=if((time/10u-floor(time/10u))<0.5,10,0)\n"
        "L1 vin sw 1m\nSMAIN sw 0 gate 0 SWM\nD1 sw out DF\nCOUT out 0 245u\nRLOAD out 0 192\n"
        ".model SWM SW(Ron=45m Vt=4)\n.model DF D\n.tran 75m\n.end\n")
    asc = netlist_to_asc(netlist)
    wires = [tuple(map(int, line.split()[1:5])) for line in asc.splitlines() if line.startswith("WIRE ")]
    for line in asc.splitlines():
        if line.startswith("FLAG ") and line.split()[3] == "0":
            x, y = map(int, line.split()[1:3])
            above = [w for w in wires if (x, y) in (w[:2], w[2:])
                     and (w[2:] if w[:2] == (x, y) else w[:2])[0] == x
                     and (w[2:] if w[:2] == (x, y) else w[:2])[1] < y]
            assert above, (x, y)


def test_a_grounded_load_hangs_below_its_net() -> None:
    netlist = ("* boost\nVIN vin 0 DC 96\nBSS gate 0 V=if((time/10u-floor(time/10u))<0.5,10,0)\n"
               "L1 vin lsw 1m\nRL1 lsw sw 80m\nSMAIN sw 0 gate 0 SWM\nD1 sw out DF\n"
               "RCOUT out cout 40m\nCOUT cout 0 245u\nRLOAD out 0 192\n"
               ".model SWM SW(Ron=45m Vt=4)\n.model DF D\n.tran 75m\n.end\n")
    asc = netlist_to_asc(netlist)
    ys = {}
    last = None
    for line in asc.splitlines():
        if line.startswith("SYMBOL "):
            last = int(line.split()[3])
        elif line.startswith("SYMATTR InstName ") and last is not None:
            ys[line.split()[2]] = last
    out = [int(line.split()[2]) for line in asc.splitlines() if line.startswith("FLAG ") and line.endswith(" out")]
    # The load starts at its net's wire or below it, never above.
    assert out and ys["RLOAD"] >= out[0] - 16


def test_grounds_stand_on_one_line_at_the_foot() -> None:
    # Series parts on top, branches in the middle, grounded parts at the foot.
    netlist = ("* boost\nVIN vin 0 DC 96\nBSS gate 0 V=if((time/10u-floor(time/10u))<0.5,10,0)\n"
               "L1 vin lsw 1m\nRL1 lsw sw 80m\nSMAIN sw 0 gate 0 SWM\nD1 sw out DF\n"
               "RCOUT out cout 40m\nCOUT cout 0 245u\nRLOAD out 0 192\n"
               ".model SWM SW(Ron=45m Vt=4)\n.model DF D\n.tran 75m\n.end\n")
    asc = netlist_to_asc(netlist)
    grounds = [int(line.split()[2]) for line in asc.splitlines()
               if line.startswith("FLAG ") and line.split()[3] == "0"]
    # The control pin's ground of the switch steps out and down beside it.
    assert max(grounds) - min(grounds) <= 96


def _symbols(asc: str) -> dict[str, tuple[int, int, str]]:
    out, last = {}, None
    for line in asc.splitlines():
        if line.startswith("SYMBOL "):
            last = line.split()[2:5]
        elif line.startswith("SYMATTR InstName ") and last is not None:
            out[line.split()[2]] = (int(last[0]), int(last[1]), last[2])
    return out


def test_a_t_filter_keeps_its_two_inductors_in_one_level_line() -> None:
    asc = netlist_to_asc("* t\nI1 0 n2 AC 1\nL1 n2 n1 1m\nC1 n1 0 100n\nL2 n1 out 1m\n"
                         "RL out 0 50\n.ac dec 100 1k 1Meg\n.end\n")
    s = _symbols(asc)
    assert s["L1"][2] in ("R90", "R270") and s["L2"][2] in ("R90", "R270")
    assert s["L1"][1] == s["L2"][1]


def _wires(asc: str) -> list:
    return [tuple(map(int, line.split()[1:5])) for line in asc.splitlines() if line.startswith("WIRE ")]


def _crossings(asc: str) -> int:
    wires = _wires(asc)
    level = [w for w in wires if w[1] == w[3]]
    upright = [w for w in wires if w[0] == w[2]]
    return sum(1 for h in level for v in upright
               if min(h[0], h[2]) < v[0] < max(h[0], h[2])
               and min(v[1], v[3]) < h[1] < max(v[1], v[3]))


def test_the_bridge_is_drawn_short_without_crossings() -> None:
    asc = netlist_to_asc(_netlist("bridge"))
    wires = _wires(asc)
    assert _crossings(asc) == 0
    # 15 % shorter than the 1616 drawn before the bands were reworked.
    assert sum(abs(w[0] - w[2]) + abs(w[1] - w[3]) for w in wires) <= 1373


def test_a_crossing_is_mended_by_moving_a_part() -> None:
    # The gate drive used to stand right of the switch, its wire across sw.
    netlist = "".join(line + "\n" for line in (
        "* buck",
        "VIN vin 0 DC 24",
        "BSS gate 0 V=if((time/10u-floor(time/10u))<0.23,10,0)",
        "SMAIN vin sw gate 0 SW_MAIN",
        "L1 sw lx 109.4u",
        "RL1 lx out 40m",
        "RCOUT out cout 125m",
        "COUT cout 0 10u",
        "RLOAD out 0 2.5",
        "D1 0 sw DFREE",
        ".model SW_MAIN SW(Ron=10m Roff=1Meg Vt=5)",
        ".model DFREE D",
        ".tran 1m",
        ".end",
    ))
    assert _crossings(netlist_to_asc(netlist)) == 0
