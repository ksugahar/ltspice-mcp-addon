"""Offline checks for exact ASC contacts and topology comparisons."""

import pytest

from ltspice_knowhow.conversion import asc_to_netlist, netlist_to_asc
from ltspice_knowhow.topology import topology_equivalent


def _read(body, **kwargs):
    return asc_to_netlist("Version 4\nSHEET 1 880 680\n" + body,
                          use_ltspice=False, **kwargs)


def test_direct_contact_does_not_snap_to_adjacent_flag():
    deck = _read("""FLAG 16 16 P001
FLAG 48 96 aux
FLAG 16 176 0
SYMBOL res 0 0 R0
SYMATTR InstName R1
SYMATTR Value 1k
SYMBOL res 0 80 R0
SYMATTR InstName R2
SYMATTR Value 2k
""")
    assert "R1 P001 P002 1k\nR2 P002 0 2k" in deck


@pytest.mark.parametrize(("rotation", "first", "second"), [
    ("R90", (-16, 16), (-96, 16)),
    ("M90", (16, 16), (96, 16)),
    ("M270", (-16, -16), (-96, -16)),
])
def test_rotated_and_mirrored_contacts(rotation, first, second):
    deck = _read(f"""FLAG {first[0]} {first[1]} input
FLAG {second[0]} {second[1]} 0
SYMBOL res 0 0 {rotation}
SYMATTR InstName R1
SYMATTR Value 1k
""")
    assert "R1 input 0 1k" in deck


def test_spice_directive_escape_round_trip():
    directive = r'.include "C:\new;test\device.lib"'
    sheet = netlist_to_asc(f"* title\nR1 x 0 1k\n{directive}\n.end")
    assert r'.include "C:\\new;test\\device.lib"' in sheet
    assert directive in asc_to_netlist(sheet, use_ltspice=False).splitlines()


def test_external_library_change_declines_topology_comparison():
    deck = "* title\nV1 a 0 1\nX1 a 0 cell\n.include first.lib\n.end"
    assert topology_equivalent(deck, deck)[0]
    equivalent, detail = topology_equivalent(deck, deck.replace("first", "second"))
    assert not equivalent
    assert "external library" in detail["reason"]


def test_nested_parameter_condition_declines_topology_comparison():
    deck = """* title
V1 a 0 1
X1 a 0 cell
.param enable=1
.subckt cell p n
.if (enable)
R1 p n 1k
.else
C1 p n 1p
.endif
.ends
.end
"""
    equivalent, detail = topology_equivalent(deck, deck.replace("enable=1", "enable=0"))
    assert not equivalent
    assert "unresolved nested condition" in detail["reason"]


def test_bjt_substrate_can_share_a_name_with_an_unrelated_model():
    deck = """* title
V1 a 0 1
R1 a 0 1k
Q1 a a 0 b transistor
.model b D
.model a D
.model transistor NPN
R2 b 0 1k
.end
"""
    equivalent, detail = topology_equivalent(deck, deck.replace("0 b transistor", "0 a transistor"))
    assert not equivalent
    assert detail["pin_incidences_a"] == detail["pin_incidences_b"] == 10


def test_prefix_override_and_temp_symbol_isolation(tmp_path, monkeypatch):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    (tmp_path / "res.asy").write_text(
        "Version 4\nSymbolType CELL\nSYMATTR Prefix C\n"
        "PIN 0 0 LEFT 8\nPINATTR SpiceOrder 1\n"
        "PIN 0 80 LEFT 8\nPINATTR SpiceOrder 2\n",
        encoding="utf-8",
    )
    body = """FLAG 16 16 input
FLAG 16 96 0
SYMBOL res 0 0 R0
SYMATTR InstName X1
SYMATTR Prefix X
SYMATTR Value cell
"""
    assert "X1 input 0 cell" in _read(body)


def test_a_dropped_part_and_a_doubly_named_net_are_reported_in_the_output():
    import warnings

    from ltspice_knowhow.ops import circuit_asc_to_netlist, circuit_check_circuit

    sheet = """Version 4
SHEET 1 880 680
FLAG 16 16 first
FLAG 16 16 second
FLAG 16 96 0
SYMBOL res 0 0 R0
SYMATTR InstName R1
SYMATTR Value 1k
SYMBOL no_such_part 200 0 R0
SYMATTR InstName U7
"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        netlist = circuit_asc_to_netlist(sheet)
        checked = circuit_check_circuit(sheet, "asc")
    notes = [line for line in netlist.splitlines() if line.startswith("* WARNING: ")]
    assert any("U7" in note and "missing" in note for note in notes)
    assert any("first, second" in note for note in notes)
    assert not checked["ok"]
    assert any("U7" in warning and "missing" in warning for warning in checked["warnings"])
    assert any("first, second" in warning for warning in checked["warnings"])


def test_node_references_are_not_reported_as_undefined_parameters():
    from ltspice_knowhow.ops import circuit_check_circuit

    deck = "* t\nV1 a 0 1\n.param Gain=2\nE1 b 0 VALUE={gain*V(a,0)+I(V1)+missing}\nR1 b 0 1k\n.end\n"
    found = [w for w in circuit_check_circuit(deck)["warnings"] if "without .param" in w]
    assert len(found) == 1 and found[0].endswith(": missing")
