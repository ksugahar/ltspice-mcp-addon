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
def test_the_picture_shows_the_netlist(name: str, tmp_path) -> None:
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


def _shown(cards: str) -> str:
    script = netlist_to_schemdraw(f"* t\n{cards}\n.end\n", "t")
    return "\n".join(line for line in script.splitlines()
                     if "elm.Annotate()" not in line and not line.lstrip().startswith("#"))


WINDINGS = "V1 p 0 AC 1\nL1 p 0 1m\nL2 s 0 1m\nR1 s 0 1k"
WARNING = "* WARNING: No pin definition for LTspice symbol unk: U1 is missing from this netlist"


@pytest.mark.parametrize("card", [
    "K1 L1 L2 .9", ".include load.inc", r'.inc "C:\new\lib\nmos.inc"', ".lib x.lib", WARNING])
def test_what_no_wire_shows_is_written_and_read_back(card, tmp_path, monkeypatch) -> None:
    pytest.importorskip("schemdraw")
    monkeypatch.chdir(tmp_path)
    plain, noted = _shown(WINDINGS), _shown(f"{WINDINGS}\n{card}")
    assert noted != plain and "Not drawn:" in noted
    assert ("\u2022" in noted) == card.startswith("K")
    back = schemdraw_to_netlist(netlist_to_schemdraw(f"* t\n{WINDINGS}\n{card}\n.end\n", "t"), "t")
    assert back.splitlines().count(card) == 1


def test_a_gate_shows_its_function_and_real_pin_numbers() -> None:
    drawn = {_shown(f"V1 a 0 1\nA1 a 0 0 0 0 {pins} 0 {kind}\nR1 b 0 1k")
             for pins in ("b 0", "0 b") for kind in ("BUF", "SCHMITT")}
    assert len(drawn) == 4


def test_names_outside_ascii_and_dollar_signs_survive(tmp_path, monkeypatch) -> None:
    pytest.importorskip("schemdraw")
    monkeypatch.chdir(tmp_path)
    cards = ["V1 net\u03b1 0 1", "R1 net\u03b2 $G__a 10\u00b5", "R2 $G__a 0 1k"]
    netlist = "* t\n" + "\n".join(cards) + "\n.end\n"
    back = schemdraw_to_netlist(netlist_to_schemdraw(netlist, "t"), "t")
    assert back.splitlines()[1:4] == cards
    assert list(tmp_path.glob("t.*")), "the drawing was not saved"


@pytest.mark.parametrize("name", [".end", ".op", ".tran", "$G_.end", "K1", "CARD:.end", "REMARK:.end", "DIRECTIVE:.end",
                                  "SPICELINE:.end", "NODE:x"])
def test_a_net_named_like_a_card_is_still_a_net(name, tmp_path, monkeypatch) -> None:
    pytest.importorskip("schemdraw")
    monkeypatch.chdir(tmp_path)
    cards = [f"V1 {name} 0 1", f"L1 {name} 0 1m", "L2 s 0 1m", "R1 s 0 1k", "K1 L1 L2 .9"]
    netlist = "* t\n" + "\n".join(cards) + "\n.end\n"
    back = schemdraw_to_netlist(netlist_to_schemdraw(netlist, "t"), "t")
    assert back.splitlines()[1:] == cards + [".end"]
    # The scripts of the first release kept their cards under other labels.
    if "$" not in name:
        old = netlist_to_schemdraw(netlist, "t").replace("label('CARD:", "label('SPICELINE:")
        back = schemdraw_to_netlist(old.replace("label('DIRECTIVE:", "label('"), "t")
        assert back.splitlines()[1:] == cards + [".end"]


@pytest.mark.parametrize("path", [r'"C:\new\load.inc"', r'C:\new\load.inc', r'models\new\load.inc',
                                  r'C:\rev.2\new\load.inc', 'load.inc',
                                  r'models\new\load.inc ; note', r'models\new\load', r'"C:\my new\new.inc"',
                                  'load.inc\n* rev.2'])
def test_a_path_in_an_older_script_stays_on_one_line(path) -> None:
    schemdraw = pytest.importorskip("schemdraw")
    import schemdraw.elements as elm
    from ltspice_knowhow.parser.schemdraw_to_cir import schemdraw_to_cir
    with schemdraw.Drawing(show=False) as d:
        for text in ("SPICELINE:R1 a 0 1k",
                     r'.subckt cell p n\n.include ' + path.replace('\n', r'\n') + r'\nR2 p n 1k\n.ends'):
            d.add(elm.Annotate().at((0, 0)).delta(1, 1).label(text))
    assert schemdraw_to_cir(d).splitlines()[1:] == [
        "R1 a 0 1k", ".subckt cell p n", *(".include " + path).split("\n"), "R2 p n 1k", ".ends", ".end"]


@pytest.mark.parametrize("card", ["A1 1 0 0 0 0 0 2 0 BUF", "SPICELINE:R2 b 0 2k", "K1 L1 L2 .9", ".tran 1m", ".op"])
def test_a_card_written_by_hand_in_a_visible_label_is_read(card) -> None:
    schemdraw = pytest.importorskip("schemdraw")
    import schemdraw.elements as elm
    from ltspice_knowhow.parser.schemdraw_to_cir import schemdraw_to_cir
    with schemdraw.Drawing(show=False) as d:
        d.add(elm.Resistor().at((4, 3)).down().label("R1\n1k"))
        d.add(elm.Ground())
        d.add(elm.Label().at((2, 4)).label(card))
    assert card.split(":")[-1] in schemdraw_to_cir(d).splitlines()


@pytest.mark.parametrize("hidden", [False, True])
@pytest.mark.parametrize("prefix", ["SPICELINE:", "CARD:"])
def test_a_drawn_part_never_vanishes_silently(prefix, hidden) -> None:
    schemdraw = pytest.importorskip("schemdraw")
    import schemdraw.elements as elm
    from ltspice_knowhow.parser.schemdraw_to_cir import schemdraw_to_cir
    with schemdraw.Drawing(show=False) as d:
        d.add(elm.SourceV().at((0, 3)).down().label("V1\n1"))
        d.add(elm.Ground())
        d.add(elm.Resistor().at((4, 3)).down().label("R1\n1k"))
        d.add(elm.Ground())
        label = elm.Annotate().at((2, 4)).delta(1, 1) if hidden else elm.Label().at((2, 4))
        d.add(label.label(prefix + "R2 1 2 2k"))
    lines = schemdraw_to_cir(d).splitlines()
    assert "R2 1 2 2k" in lines
    for name in ("V1", "R1"):
        assert any(line.startswith((name + " ", f"* WARNING: {name} ")) for line in lines), lines


def _by_hand(*labels, hidden=False, parts=()) -> list:
    schemdraw = pytest.importorskip("schemdraw")
    import schemdraw.elements as elm
    from ltspice_knowhow.parser.schemdraw_to_cir import schemdraw_to_cir
    with schemdraw.Drawing(show=False) as d:
        for i, (kind, label) in enumerate(parts):
            part = getattr(elm, kind)().at((3 * i, 3)).down()
            for text in [label] if isinstance(label, str) else label:
                part.label(text)
            d.add(part)
            d.add(elm.Ground())
        for text in labels:
            d.add((elm.Annotate().at((2, 4)).delta(1, 1) if hidden else elm.Label().at((2, 4))).label(text))
    return schemdraw_to_cir(d).splitlines()[1:]


@pytest.mark.parametrize("hidden", [False, True])
@pytest.mark.parametrize("end", [".ends cell", ".ends"])
@pytest.mark.parametrize("prefix", ["CARD:", "SPICELINE:"])
def test_cards_keep_the_order_in_which_they_are_written(prefix, end, hidden) -> None:
    if hidden and end == ".ends":
        end = ".ENDS"
    cards = [prefix + "V1 a 0 1", prefix + "X1 a 0 cell", ".subckt cell p n", prefix + "R1 p n 1k", end, ".tran 1"]
    plain = [card.replace(prefix, "") for card in cards] + [".end"]
    if hidden or " " in end:
        assert _by_hand(*cards, hidden=hidden) == plain
    assert _by_hand("\n".join(cards)) == plain


def test_a_model_or_an_inner_card_does_not_stand_for_a_drawn_part() -> None:
    parts = [("Diode", "D1\nD2")]
    warning = "* WARNING: D1 is drawn but has no card: it is missing from this netlist"
    assert warning in _by_hand("CARD:V1 1 0 1", "CARD:D2 1 0 D2", ".model D2 D", hidden=True, parts=parts)
    assert warning in _by_hand("CARD:V1 1 0 1", ".subckt c p n", "CARD:D1 p n x", ".ends c", hidden=True, parts=parts)
    assert warning not in _by_hand("CARD:V1 1 0 1", "CARD:D1 1 0 D2", hidden=True, parts=parts)


def test_every_label_of_an_element_is_read() -> None:
    schemdraw = pytest.importorskip("schemdraw")
    import schemdraw.elements as elm
    from ltspice_knowhow.parser.schemdraw_to_cir import schemdraw_to_cir
    with schemdraw.Drawing(show=False) as d:
        d.add(elm.Label().label("SPICELINE:R1 a 0 1k", loc="top").label("SPICELINE:R2 a 0 2k", loc="bottom"))
        d.add(elm.Resistor().at((4, 3)).down().label("R3").label("1k").label("CARD:R4 a 0 1k"))
        d.add(elm.Ground())
    lines = schemdraw_to_cir(d).splitlines()
    assert {"R1 a 0 1k", "R2 a 0 2k", "R4 a 0 1k"} < set(lines)
    assert sum(line.startswith("R") for line in lines) == 4


def test_a_quote_in_a_comment_does_not_join_lines() -> None:
    block = ['.subckt cell p n', '.inc load.inc ; 2" board', 'R2 p n 1k ; 3" board', 'R3 p n 2k', '.ends']
    assert _by_hand("SPICELINE:X1 a 0 cell", r"\n".join(block), hidden=True) == ["X1 a 0 cell", *block, ".end"]


@pytest.mark.parametrize("hidden", [False, True])
def test_a_block_written_beside_hidden_cards_keeps_its_delimiters(hidden) -> None:
    schemdraw = pytest.importorskip("schemdraw")
    import schemdraw.elements as elm
    from ltspice_knowhow.parser.schemdraw_to_cir import schemdraw_to_cir
    cards = [".if 1", "R1 a 0 1k", ".else", "R2 a 0 2k", ".endif", ".subckt c p n", "R3 p n 1", ".ends"]
    with schemdraw.Drawing(show=False) as d:
        if hidden:
            d.add(elm.Annotate().at((2, 0)).delta(1, 1).label("SPICELINE:V1 a 0 1"))
        for card in cards:
            d.add(elm.Label().at((2, 1)).label(card if card[0] == "." else "SPICELINE:" + card))
    assert schemdraw_to_cir(d).splitlines()[1:] == ["V1 a 0 1"] * hidden + cards + [".end"]


@pytest.mark.parametrize("labels, card", [
    (["R3", "1k"], "R3 1 0 1k"), (["1k", "R3"], "R3 1 0 1k"), (["R3\n1k"], "R3 1 0 1k"),
    (["R3 1k"], "R3 1 0 1k"), (["R3", "1k", "tc=0.1"], "R3 1 0 1k tc=0.1"),
    ([["+", "R3", "-"], "1k"], "R3 1 0 1k"),
    (["R3 1k", "tc=0.1"], "R3 1 0 1k tc=0.1"), (["1k", "R-3"], "R-3 1 0 1k"), (["R.load", "1k"], "R.load 1 0 1k"),
    (["load resistor", "1k"], "Rload_resistor 1 0 1k"), (["1k", "tc=0.1"], "R1 1 0 1k tc=0.1"), (["3", "1k"], "R3 1 0 1k"),
    (["100", "R2"], "R2 1 0 100"), (["100", "tc=0.1"], "R1 1 0 100 tc=0.1"), (["R2", "100"], "R2 1 0 100"), (["R3", "1k", "CARD:R4 a 0 2k"], "R3 1 0 1k"),
])
def test_a_part_keeps_its_value_however_it_is_labelled(labels, card) -> None:
    schemdraw = pytest.importorskip("schemdraw")
    import schemdraw.elements as elm
    from ltspice_knowhow.parser.schemdraw_to_cir import schemdraw_to_cir
    with schemdraw.Drawing(show=False) as d:
        part = elm.Resistor().at((0, 3)).down()
        for label in labels:
            part.label(label)
        d.add(part)
        d.add(elm.Ground())
    lines = schemdraw_to_cir(d).splitlines()
    assert lines[1] == card
    assert ("R4 a 0 2k" in lines) == (len(labels) == 3 and "CARD" in labels[2])


def test_cards_on_parts_and_in_lists_are_read() -> None:
    schemdraw = pytest.importorskip("schemdraw")
    import schemdraw.elements as elm
    from ltspice_knowhow.parser.schemdraw_to_cir import schemdraw_to_cir
    with schemdraw.Drawing(show=False) as d:
        d.add(elm.Resistor().at((0, 3)).down().label("R1\n1k").label("K1 L1 L2 .9 ; pair", loc="bottom"))
        d.add(elm.Ground())
        d.add(elm.Line().at((9, 0)).right().label(["SPICELINE:L1 a 0 1m", "SPICELINE:L2 b 0 1m"]))
    assert schemdraw_to_cir(d).splitlines()[1:] == [
        "R1 1 0 1k", "K1 L1 L2 .9 ; pair", "L1 a 0 1m", "L2 b 0 1m", ".end"]


def test_a_block_keeps_a_prefixed_delimiter() -> None:
    cards = [".if 1", "SPICELINE:R1 a 0 1k", "DIRECTIVE:.else", "SPICELINE:R2 a 0 2k", ".endif"]
    assert _by_hand(*cards) == [".if 1", "R1 a 0 1k", ".else", "R2 a 0 2k", ".endif", ".end"]


@pytest.mark.parametrize("value", ["AC 1 PULSE(0 5 1u 1n 1n 5u 10u 4)", "PULSE(0 5 1u 1n 1n 5u 10u 4) AC 1",
                                   "AC 1 0 PWL(0 0 1 1 2 2 3 3 4 4)", "A 1 2 3 4 5 6 7 8 9 10"])
def test_a_long_value_is_not_a_second_part(value) -> None:
    netlist = f"* t\nV1 a 0 {value}\nR1 a 0 1k\n.end\n"
    script = netlist_to_schemdraw(netlist, "t").replace("d.save(", "str(")
    assert schemdraw_to_netlist(script, "t").splitlines()[1:] == netlist.splitlines()[1:]


@pytest.mark.parametrize("prefix", ["", "DIRECTIVE:", "CARD:", "SPICELINE:"])
def test_a_list_on_a_wire_keeps_block_delimiters(prefix) -> None:
    schemdraw = pytest.importorskip("schemdraw")
    import schemdraw.elements as elm
    from ltspice_knowhow.parser.schemdraw_to_cir import schemdraw_to_cir
    with schemdraw.Drawing(show=False) as d:
        d.add(elm.Line().right().label([".if 1", "CARD:R1 a 0 1k", prefix + ".else", "CARD:R2 a 0 2k", ".endif"]))
    assert schemdraw_to_cir(d).splitlines()[1:] == [".if 1", "R1 a 0 1k", ".else", "R2 a 0 2k", ".endif", ".end"]


@pytest.mark.parametrize("labels, card", [
    (["DC 5", "AC 1"], "V1 0 1 DC 5 AC 1"), (["5", "AC 1"], "V1 0 1 5 AC 1"), (["AC 1", "V7"], "V7 0 1 AC 1"),
    (["V7", "5", "AC 1"], "V7 0 1 5 AC 1"), (["7", "5"], "V7 0 1 5"), (["5", "V7"], "V7 0 1 5")])
def test_a_source_keeps_its_value_however_it_is_labelled(labels, card) -> None:
    assert card in _by_hand(parts=[("SourceV", labels)])


def test_a_card_on_a_wire_is_not_a_piece_of_another() -> None:
    schemdraw = pytest.importorskip("schemdraw")
    import schemdraw.elements as elm
    from ltspice_knowhow.parser.schemdraw_to_cir import schemdraw_to_cir
    cards = ["L1 a 0 1m ; K1 L1 L2 .95", "L2 b 0 1m", "K1 L1 L2 .9", "AC a 0 0 0 0 b 0 0 BUF"]
    with schemdraw.Drawing(show=False) as d:
        for card in cards[:2]:
            d.add(elm.Annotate().at((0, 0)).delta(1, 1).label("SPICELINE:" + card))
        for card in cards[2:]:
            d.add(elm.Line().at((9, 0)).right().label(card))
    assert schemdraw_to_cir(d).splitlines()[1:] == cards + [".end"]


@pytest.mark.parametrize("part, labels, cards", [
    ("Diode", ["BAT54", "D2"], ["D2 1 0 BAT54"]), ("Diode", ["D2", "BAT54"], ["D2 1 0 BAT54"]),
    ("Diode", ["load", "D4148"], ["Dload 1 0 D4148"]), ("Diode", ["DFAST", "D3"], ["D3 1 0 DFAST"]),
    ("Diode", ["D3", "DFAST"], ["D3 1 0 DFAST"]),
    ("Diode", ["BAT54", "D-2"], ["D-2 1 0 BAT54"]), ("Diode", ["D1N4148", "D_ab1"], ["D_ab1 1 0 D1N4148"]),
    ("Resistor", ["100", "tc={abs(-0.1)}", "R2"], ["R2 1 0 100 tc={abs(-0.1)}"]),
    ("Resistor", ["100", "tc={abs(-0.1)}"], ["R1 1 0 100 tc={abs(-0.1)}"]),
    ("SourceV", ["5", "PULSE(0 1 0 1n 1n 1m 2m)", "V7"], ["V7 0 1 5 PULSE(0 1 0 1n 1n 1m 2m)"]),
    ("Resistor", ["R1", "1k", "AC a 0 0 0 0 b 0 0 BUF"], ["R1 1 0 1k", "AC a 0 0 0 0 b 0 0 BUF"])])
def test_labels_in_any_order_give_the_same_part(part, labels, cards) -> None:
    assert _by_hand(parts=[(part, labels)]) == cards + [".end"]


def test_a_comment_does_not_hide_a_card_on_a_part() -> None:
    lines = _by_hand("SPICELINE:L1 a 0 1m ; K1 L1 L2 .9", "SPICELINE:L2 b 0 1m", hidden=True,
                     parts=[("Inductor2", ["L1", "1m", "K1 L1 L2 .9"])])
    assert "K1 L1 L2 .9" in lines
