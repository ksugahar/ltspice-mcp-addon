import random

import pytest

from ltspice_knowhow import ops
from ltspice_knowhow.parser.netlist_to_asc import AscGenerator

def deck(cards):
    return "* test\n" + cards.replace("|", "\n") + "\n.end\n"


def roundtrip(cards):
    return ops.circuit_asc_to_netlist(ops.circuit_netlist_to_asc(deck(cards)))


@pytest.mark.parametrize("name", ["res", "cap", "voltage"])
def test_x_call_never_uses_primitive(name):
    card = f"X1 a 0 {name}"
    assert card in roundtrip(f"{card}|.subckt {name} p n|R1 p n 1|.ends")


@pytest.mark.parametrize(("start", "end"), [(".if(0)", ".endif"), (".IF (1)", ".ENDIF"),
                                            (".feature", ".endfeature")])
def test_scopes_preserve_cards_in_order(start, end):
    block = f"{start}|C1 a 0 1p|R2 a 0 1k|{end}"
    assert block.replace("|", "\n") in roundtrip("R1 a 0 1k|" + block)
    assert not ops.circuit_compare_topology(deck(block), deck("C1 a 0 1p|R2 a 0 1k"))["equivalent"]


@pytest.mark.parametrize("first", ["R2 a 0 R = V(a)", "C2 a 0 C = V(a)", "L2 a 0 L = V(a)"])
def test_title_loss_warns(first):
    result = ops.circuit_check_circuit(first + "\nV1 a 0 1\nR1 a 0 1\n.end")
    assert any("first line" in warning.lower() for warning in result["warnings"])


@pytest.mark.parametrize("title", ["\n", " \n", "\t\r\n"])
def test_blank_title(title):
    asc = ops.circuit_netlist_to_asc(title + "V1 a 0 1\nR1 a 0 1\n.end", title_mode="deck")
    assert "V1 a 0 1" in ops.circuit_asc_to_netlist(asc)


@pytest.mark.parametrize("card,old,new", [
    ("Q1 c b e bulk 2N2222", "bulk", "e"),
    ("Q1 c b e case qext", "case", "0"),
    ("M1 d g s pow m=2|.model pow VDMOS", "pow m=2", "bulk ext"),
    ("X1 a b z|.subckt z p q|R1 p q 1|.ends", "p q 1", "p 0 1"),
    ("X1 a b z|.subckt z p q|C1 p q 1p|.ends", "p q 1p", "0 q 1p"),
    ("X1 a z|.subckt z p|R1 p 0 1|.ends", "X1 a z", "X1 a b z"),
    ("V1 a 0 1|R1 b 0 R=V(a)", "V(a)", "V(b)"),
    ("V1 a 0 1|C1 b 0 Q=V(a)", "V(a)", "V(b)"),
    ("V1 a 0 1|L1 b 0 Flux=V(a)", "V(a)", "V(b)"),
])
def test_connectivity_change_is_not_equivalent(card, old, new):
    assert not ops.circuit_compare_topology(deck(card), deck(card.replace(old, new)))["equivalent"]


@pytest.mark.parametrize("count", [1, 4, 5])
def test_generated_block_model_without_overrides(tmp_path, count):
    nodes = ' '.join(f'n{i}' for i in range(count))
    card = f"X1 {nodes} box"
    sheet = ops.circuit_netlist_to_sheet(deck(f"{card}|.subckt box {nodes}|R1 n0 0 1|.ends"))
    for name, contents in sheet["symbols"].items():
        (tmp_path / name).write_text(contents, encoding="ascii")
    assert card in ops.circuit_asc_to_netlist(sheet["asc"], [str(tmp_path)]).splitlines()


@pytest.mark.parametrize("params", ["Avol=3Meg GBW=1Meg", "GBW=2Meg", ""])
def test_universal_opamp_instance_values(params):
    card = f"X1 a b c d e level2 {params}".rstrip()
    assert card in roundtrip(card + "|.lib UniversalOpamp.lib").splitlines()


@pytest.mark.parametrize("kind", ["PMOS", "NMOS"])
def test_mos_instance_parameter_lines(kind):
    asc = ops.circuit_netlist_to_asc(deck(f"M1 d g s b pet|.model pet {kind}"))
    asc = asc.replace("SYMATTR Value pet", "SYMATTR Value pet\nSYMATTR SpiceLine W=10u\nSYMATTR SpiceLine2 L=1u")
    assert "M1 d g s b pet W=10u L=1u" in ops.circuit_asc_to_netlist(asc)


@pytest.mark.parametrize("expr", ["I=V(in)", "i = 2*V(in)", "I={V(in)}"])
def test_behavioral_current_glyph(expr):
    cards = deck(f"V1 in 0 1|R1 in 0 2|B1 out 0 {expr}")
    assert "SYMBOL bi " in ops.circuit_netlist_to_asc(cards)
    assert any("elm.SourceI()" in line and expr in line
               for line in ops.circuit_netlist_to_schemdraw(cards).splitlines())


@pytest.mark.parametrize("path", [r'"C:\new;a\dev.lib"', r'"models\nested.lib"', r'"models\next.lib"'])
def test_literal_include_path(path):
    assert f".include {path}" in roundtrip(f"R1 a 0 1|.include {path}").splitlines()


@pytest.mark.parametrize("model", ["line", "line2", "myLtra"])
def test_lossy_transmission_line_model(model):
    card = f"O1 a 0 b 0 {model}"
    assert card in roundtrip(f"{card}|.model {model} LTRA(R=1 L=1u C=2p len=1)").splitlines()


@pytest.mark.parametrize("card", ["E2 z 0 VALUE = {V(a) + 1}", "G2 z 0 VALUE = {V(a)}", "B2 z 0 I = V(a)"])
def test_lint_counts_only_real_nodes(card):
    result = ops.circuit_check_circuit(deck(f"V1 a 0 1|R1 A 0 1|{card}|R2 z 0 1"))
    assert not any("floating node" in warning for warning in result["warnings"])


@pytest.mark.parametrize("limit", [0, 80])
def test_seeded_cards(monkeypatch, limit):
    monkeypatch.setattr(AscGenerator, "READABLE_LIMIT", limit)
    rng = random.Random(20261227)
    templates = [
        ("R", "a 0 12k tc=0.1"), ("C", "A 0 1p IC=2"), ("L", "a 0 2u Rser=1"),
        ("V", "a 0 1 AC 2"), ("I", "a 0 1u"), ("D", "a 0 dio area=2"),
        ("Q", "a b c bulk qb"), ("M", "a b c 0 fet W=1u"), ("J", "a b c jf"),
        ("B", "a 0 I=V(b)"), ("E", "a 0 b 0 2"), ("F", "a 0 V1 2"),
        ("G", "a 0 b 0 2"), ("H", "a 0 V1 2"), ("S", "a 0 b 0 sw"),
        ("W", "a 0 V1 sw"), ("T", "a 0 b 0 Z0=50 TD=1n"),
        ("O", "a 0 b 0 line"), ("K", "L1 L2 0.9"), ("X", "a BOX gain = 3"),
    ]
    rng.shuffle(templates)
    scoped = "V9 a 0 1|.if(0)|C9 a 0 1p|.endif|.subckt BOX p|R9 p 0 1|.ends"
    # Small batches exercise both layouts without expensive dense-sheet searches.
    for offset in range(0, len(templates), 4):
        expected = [f"{kind}1 {body}" for kind, body in templates[offset:offset + 4]]
        cards = "|".join([*expected, scoped])
        recovered = {line.split()[0]: line.split()[1:] for line in roundtrip(cards).splitlines()
                     if line and line[0].isalpha()}
        for card in expected:
            name, *tokens = card.split()
            assert recovered[name] == tokens or [
                token.casefold() if token == "A" else token for token in tokens
            ] == recovered[name]
        assert ".if(0)\nC9 a 0 1p\n.endif" in roundtrip(cards)
    supported = [(kind, body) for kind, body in templates if kind in "RCLVI"]
    baseline = deck("|".join(f"{kind}1 {body}" for kind, body in supported))
    assert ops.circuit_compare_topology(baseline, baseline)["equivalent"]
    mutated = baseline.replace("R1 a 0", "R1 isolated 0")
    assert not ops.circuit_compare_topology(baseline, mutated)["equivalent"]

@pytest.mark.parametrize("name", ["res", "cap", "ind"])
def test_shadowing_block_uses_resolved_pin_positions(tmp_path, name):
    (tmp_path / f"{name}.asy").write_text(
        "Version 4\nSymbolType BLOCK\nRECTANGLE Normal -32 -32 32 32\n"
        f"SYMATTR Prefix X\nSYMATTR Value {name}\n"
        "PIN -32 0 LEFT 8\nPINATTR SpiceOrder 1\n"
        "PIN 32 0 RIGHT 8\nPINATTR SpiceOrder 2\n", encoding="ascii")
    cards = deck(f"X1 a 0 {name}|.subckt {name} p n|R1 p n 1|.ends")
    asc = ops.circuit_netlist_to_asc(cards, [str(tmp_path)])
    x, y = next(tuple(map(int, line.split()[2:4])) for line in asc.splitlines()
                if line.startswith(f"SYMBOL {name} "))
    wire_ends = {tuple(map(int, end)) for line in asc.splitlines() if line.startswith("WIRE ")
                 for end in (line.split()[1:3], line.split()[3:5])}
    assert {(x - 32, y), (x + 32, y)} <= wire_ends


@pytest.mark.parametrize("distance", [1000320, 1000640, 1000960])
def test_split_penalty_caps_remaining_span(distance):
    from dataclasses import replace

    from ltspice_knowhow.parser import sheet_layout as layout

    shape = replace(layout._RES, closed=tuple((128, y) for y in range(-320, 401, 16)))
    parts = [layout.Part(shape, ("n", "0"), f"R{i}", "1") for i in range(2)]
    placed = [layout.Placed(0, 0, "R0"), layout.Placed(distance, 0, "R0")]
    router = layout._Router(parts, placed)
    hopeless = lambda split, crossings, length: (
        1000000 * split + layout.CROSSING_STEPS * layout.GRID * crossings + length >= 1000160
    )
    assert router.route(hopeless) is not None
