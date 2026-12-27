import pytest

from ltspice_knowhow import ops


def deck(cards):
    return "* test\n" + cards.replace("|", "\n") + "\n.end\n"


def roundtrip(cards, **kwargs):
    return ops.circuit_asc_to_netlist(ops.circuit_netlist_to_asc(deck(cards), **kwargs), **kwargs)


def test_conditional():
    block = ".if (0)\nR2 a 0 2k\n.if (1)\nC1 a 0 1n\n.endif\n.endif"
    assert block in roundtrip("V1 a 0 1\n" + block)


@pytest.mark.parametrize("card", ["M1 d g s 0 ext L=1u W=10u", "Q1 c b e 9 ext"])
def test_external_transistors(card):
    assert card in roundtrip(card + "|.include dev.lib")


def test_fallback_source(monkeypatch):
    from ltspice_knowhow.parser.netlist_to_asc import AscGenerator

    monkeypatch.setattr(AscGenerator, "READABLE_LIMIT", 0)
    assert "G1 out 0 VALUE={V(a)}" in roundtrip("V1 a 0 1|R1 A 0 2k|G1 out 0 VALUE={V(a)}")


def test_library_parameters(tmp_path):
    (tmp_path / "gainbox.asy").write_text(
        "Version 4\nSymbolType BLOCK\nRECTANGLE Normal -32 -32 32 32\n"
        "SYMATTR Prefix X\nSYMATTR Value gainbox\n"
        "PIN -32 0 LEFT 8\nPINATTR SpiceOrder 1\n"
        "PIN 32 0 RIGHT 8\nPINATTR SpiceOrder 2\n", encoding="ascii")
    cards = "X1 a 0 gainbox gain=7|.subckt gainbox p n|R1 p n {gain}|.ends"
    assert "X1 a 0 gainbox gain=7" in roundtrip(cards, asy_search_dirs=[str(tmp_path)])


def test_nested_subcircuit():
    block = ".subckt outer p n\n.subckt inner u v\nR2 u v 2\n.ends inner\nR3 p n 3\n.ends outer"
    assert block in roundtrip("R1 a 0 1k\n" + block)


def test_title_modes():
    assert "InstName RC" not in ops.circuit_netlist_to_asc("RC in 0 1k\nV1 in 0 1", title_mode="deck")
    assert "!W1 a 0 V1 mysw" in ops.circuit_netlist_to_asc("W1 a 0 V1 mysw\nV1 a 0 1")
    assert any("first line" in warning.lower() for warning in
               ops.circuit_check_circuit("RC in 0 1k\nV1 in 0 1")["warnings"])


@pytest.mark.parametrize("prefix", ["E", "G"])
def test_behavioral_expression(prefix):
    card = f"{prefix}1 out 0 VALUE={{V(a) + V(b)}}"
    assert "!" + card in ops.circuit_netlist_to_asc(deck("V1 a 0 1|" + card))


def test_generated_block(tmp_path):
    sheet = ops.circuit_netlist_to_sheet(deck(
        "V1 a 0 1|X1 a 0 pair k=7|.subckt pair p n params: k=1|R1 p n {k}|.ends"))
    for filename, content in sheet["symbols"].items():
        (tmp_path / filename).write_text(content, encoding="ascii")
    assert "X1 a 0 pair k=7" in ops.circuit_asc_to_netlist(sheet["asc"], [str(tmp_path)])


def test_four_pin_readback():
    card = "M1 d g s 0 myfet L=1u W=10u"
    assert card in roundtrip(card + "|.model myfet NMOS")


def test_schemdraw_missing_device():
    with pytest.raises(ValueError, match="X1"):
        ops.circuit_netlist_to_schemdraw(deck("V1 a 0 1|R1 a 0 1k|X1 a 0 missingbox|.include dev.lib"))


@pytest.mark.parametrize(("a", "b"), [
    ("R1 a 0 1k|W1 a 0 V1 sw|V1 b 0 1", "R1 a 0 1k|V1 b 0 1"),
    ("V1 a 0 1|V2 b 0 2|R1 a 0 1|F1 c 0 V1 2", "V1 a 0 1|V2 b 0 2|R1 a 0 1|F1 c 0 V2 2"),
    ("M1 d g s 0 ext", "M1 d g s s ext"),
    ("R1 a b 1|R2 b c 1|R3 c d 1|R4 d a 1", "R1 a b 1|R2 b a 1|R3 c d 1|R4 d c 1"),
])
def test_distinct_topologies(a, b):
    assert not ops.circuit_compare_topology(deck(a), deck(b))["equivalent"]


def test_quoted_include():
    assert '!.include "a;b.lib"' in ops.circuit_netlist_to_asc(deck('R1 a 0 1k|.include "a;b.lib"'))


def test_case_insensitivity():
    assert ops.circuit_compare_topology(deck("V1 in 0 1|R1 IN 0 1"),
                                        deck("V1 in 0 1|R1 in 0 1"))["equivalent"]


@pytest.mark.parametrize("limit", [0, 100])
def test_both_layouts_preserve_ordered_pins(monkeypatch, limit):
    from ltspice_knowhow.parser.netlist_to_asc import AscGenerator

    monkeypatch.setattr(AscGenerator, "READABLE_LIMIT", limit)
    result = roundtrip("V1 in 0 1|G1 out 0 IN 0 2|R1 out 0 1k")
    assert "G1 out 0 in 0 2" in result


def test_scoped_text_keeps_source_order():
    cards = '.include "a;b.lib"|.if (0)|W1 a 0 V1 sw|.endif|M1 d g s 0 ext L=1u|.param V=2'
    assert cards.replace("|", "\n") in roundtrip(cards)


def test_controller_names_can_be_renamed():
    a = deck("V1 a 0 1|R1 a 0 1|W1 b 0 V1 sw")
    b = deck("v2 x 0 1|r7 x 0 1|w9 y 0 V2 sw")
    assert ops.circuit_compare_topology(a, b)["equivalent"]


def test_unsupported_topology_is_inconclusive():
    result = ops.circuit_compare_topology(deck("B1 a 0 V=V(b)"), deck("B1 a 0 V=V(c)"))
    assert not result["equivalent"]
    assert "B1" in result["detail"]["reason"]


@pytest.mark.parametrize(("symbol", "pins"), [
    ("f", ((0, 0), (0, 80))),
    ("h", ((0, 16), (0, 96))),
    ("bi", ((0, 0), (0, 80))),
    ("bi2", ((0, 80), (0, 0))),
    ("nigbt", ((48, 0), (0, 80), (48, 96))),
])
def test_built_in_pins_match_the_ltspice_26_symbols(symbol, pins):
    from ltspice_knowhow.parser.asc_parser import TERMINAL_OFFSETS, TERMINAL_OFFSETS_3

    table = TERMINAL_OFFSETS_3 if len(pins) == 3 else TERMINAL_OFFSETS
    assert tuple(tuple(p) for p in table[symbol]["R0"]) == pins


def test_a_current_controlled_source_keeps_the_readable_sheet():
    asc = ops.circuit_netlist_to_asc("* t\nV1 a 0 1\nR1 a 0 1\nF1 c 0 V1 2\nR2 c 0 1\n.end\n")
    x, y = next(tuple(map(int, l.split()[2:4])) for l in asc.splitlines() if l.startswith("SYMBOL f "))
    ends = {tuple(map(int, w)) for l in asc.splitlines() if l.startswith("WIRE ")
            for w in (l.split()[1:3], l.split()[3:5])}
    assert (x, y) in ends and (x, y + 80) in ends
