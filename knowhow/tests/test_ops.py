"""The knowhow ops; the add-on's knowhow tool is tested in tests/."""
from __future__ import annotations

import pytest

from ltspice_knowhow import ops

RC = """* rc
V1 in 0 1
R1 in out 1k
C1 out 0 1u
.tran 1m
.end
"""

RC_RENAMED = """* rc renamed
V1 a 0 1
R1 a b 1k
C1 b 0 1u
.tran 1m
.end
"""

RL = """* rl
V1 in 0 1
R1 in out 1k
L1 out 0 1m
.tran 1m
.end
"""


def test_the_ops_are_the_conversion_ops():
    assert set(ops.all_ops()) == {
        "netlist_to_asc", "netlist_to_sheet", "asc_to_netlist", "netlist_to_schemdraw",
        "check_circuit", "info_circuit", "compare_topology", "guide",
    }


def test_a_round_trip_keeps_the_circuit():
    asc = ops.circuit_netlist_to_asc(RC)
    assert asc.startswith("Version")
    back = ops.circuit_asc_to_netlist(asc)
    assert ops.circuit_compare_topology(RC, back)["equivalent"] is True


def test_topology_ignores_node_names():
    assert ops.circuit_compare_topology(RC, RC_RENAMED)["equivalent"] is True
    assert ops.circuit_compare_topology(RC, RL)["equivalent"] is False


def test_check_and_info_take_a_format():
    report = ops.circuit_check_circuit(RC, "cir")
    assert report["format"] == "cir"
    assert ops.circuit_info_circuit(RC, ".cir")["format"] == "cir"
    with pytest.raises(ValueError):
        ops.circuit_check_circuit(RC, "spice")


@pytest.mark.parametrize("topic", ["ltspice_format", "schemdraw"])
def test_every_guide_is_installed(topic):
    assert not ops.circuit_guide(topic).startswith("Guide")
    assert ops.circuit_guide().startswith("Topics:")
