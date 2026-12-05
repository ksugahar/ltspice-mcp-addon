import json
import math

import pytest

from ltspice_knowhow import (
    circuit_check_operation_probe_coverage,
    circuit_check_operation_waveform_shape,
    circuit_compare_operation_blocks_to_known_families,
    circuit_explain_asc_operation,
    circuit_explain_asc_operation_blocks,
    circuit_explain_operation,
    circuit_explain_operation_blocks,
    netlist_to_asc,
    topology_equivalent,
)


RC = """* RC low-pass
V1 in 0 AC 1
R1 in out 10k
C1 out 0 15.9n
.ac dec 50 10 100k
.end
"""
LOADED_RC = """* Loaded RC low-pass
V1 in 0 PULSE(0 1 0)
R1 in out 10k
RLOAD out 0 20k
C1 out 0 100n
.tran 0 5m
.end
"""
FILTER_AND_GAIN = """* RC filter followed by a non-inverting gain stage
V1 in 0 AC 1
RFILT in filt 10k
CFILT filt 0 10n
EOP out 0 filt nfb 1e6
RF out nfb 90k
RG nfb 0 10k
RLOAD out 0 100k
.ac dec 80 10 1Meg
.end
"""


def test_reading_drill_rc_lowpass_and_disconnected_capacitor():
    report = json.loads(circuit_explain_operation(RC, focus="small-signal"))
    assert report["ok"]
    assert report["focus"] == "small-signal"
    assert report["recognized_topology"] == "rc_lowpass"
    assert report["primary_output_node"] == "out"
    explanation = json.dumps(report).lower()
    assert all(term in explanation for term in ("capacitor", "tau", "low-pass"))

    disconnected = RC.replace("C1 out 0", "C1 isolated 0")
    report = json.loads(circuit_explain_operation(disconnected))
    assert report["recognized_topology"] == "unclassified"


def test_block_drill_loaded_rc_component_roles():
    report = json.loads(circuit_explain_operation_blocks(LOADED_RC))
    assert report["recognized_topology"] == "loaded_rc_lowpass"
    blocks = {block["id"]: block["components"] for block in report["operation_blocks"]}
    for block, component in (
        ("excitation", "V1"),
        ("input_conditioning", "R1"),
        ("energy_storage", "C1"),
        ("output_load", "RLOAD"),
    ):
        assert component in blocks[block]


def test_block_drill_output_boundary_excludes_downstream_gain():
    whole = json.loads(circuit_explain_operation_blocks(FILTER_AND_GAIN))
    assert whole["recognized_topology"] == "rc_lowpass_non_inverting_amp"
    scoped = json.loads(circuit_explain_operation_blocks(
        FILTER_AND_GAIN, assumed_output_node="filt",
    ))
    assert scoped["recognized_topology"] == "rc_lowpass"
    assert scoped["primary_output_node"] == "filt"
    blocks = {block["id"]: set(block["components"]) for block in scoped["operation_blocks"]}
    assert "CFILT" in blocks["energy_storage"]
    assert {"EOP", "RF", "RG", "RLOAD"} <= blocks["remaining_network"]


@pytest.mark.parametrize(
    "netlist,read_cir,read_asc,key",
    [
        (RC, circuit_explain_operation, circuit_explain_asc_operation, "explanation"),
        (LOADED_RC, circuit_explain_operation_blocks,
         circuit_explain_asc_operation_blocks, "block_reading"),
    ],
)
def test_drill_asc_and_cir_read_the_same_connections(netlist, read_cir, read_asc, key):
    asc = netlist_to_asc(netlist)
    cir = json.loads(read_cir(netlist))
    result = json.loads(read_asc(asc, include_netlist=True))
    assert result["ok"], result
    assert result["source_format"] == "asc"
    assert topology_equivalent(netlist, result["netlist"])[0]
    for field in ("recognized_topology", "primary_output_node", "input_node"):
        assert result[key][field] == cir[field]
    if "operation_blocks" in cir:
        for field in ("operation_blocks", "block_interactions"):
            assert result[key][field] == cir[field]
    assert "netlist" not in json.loads(read_asc(asc))


def test_family_match_and_disconnected_variant():
    matches = json.loads(circuit_compare_operation_blocks_to_known_families(LOADED_RC))
    assert matches["verdict"] == "exact_known_family"
    assert matches["best_match"]["score"] == 1.0
    disconnected = LOADED_RC.replace("C1 out 0", "C1 isolated 0")
    matches = json.loads(circuit_compare_operation_blocks_to_known_families(disconnected))
    assert matches["verdict"] != "exact_known_family"
    assert not matches["best_match"]["topology_exact"]


def test_probe_coverage_plan_complete_and_missing():
    plan = json.loads(circuit_check_operation_probe_coverage(LOADED_RC))
    assert plan["ok"] and not plan["coverage_checked"]
    complete = json.loads(circuit_check_operation_probe_coverage(
        LOADED_RC, "v(IN), V(OUT), i(c1)",
    ))
    assert complete["ok"] and complete["coverage_checked"], complete
    missing = json.loads(circuit_check_operation_probe_coverage(LOADED_RC, "V(in)"))
    assert not missing["ok"]
    assert {"v(out)", "i(c1)"} <= {
        trace.lower() for trace in missing["missing_block_required_traces"]
    }


@pytest.mark.parametrize("highpass", [False, True])
def test_ac_shape_accepts_analytic_response_and_rejects_wrong_shape(highpass):
    netlist = RC
    if highpass:
        netlist = RC.replace("R1 in out 10k", "R1 out 0 10k").replace(
            "C1 out 0 15.9n", "C1 in out 15.9n",
        )
    frequencies = [10 ** (1 + index / 10) for index in range(41)]
    omega_tau = [2 * math.pi * f * 10_000 * 15.9e-9 for f in frequencies]
    magnitudes = [
        (x if highpass else 1) / math.sqrt(1 + x * x) for x in omega_tau
    ]
    payload = {"frequency": frequencies, "traces": {"V(out)": magnitudes}}
    report = json.loads(circuit_check_operation_waveform_shape(netlist, json.dumps(payload)))
    assert report["ok"], report
    payload["traces"]["V(out)"] = magnitudes[::-1]
    report = json.loads(circuit_check_operation_waveform_shape(netlist, json.dumps(payload)))
    assert not report["ok"] and report["failed_checks"]


@pytest.mark.parametrize("frequency,magnitude", [
    ([1] * 8, [1] * 8),
    (list(range(1, 9)), [0] * 8),
    (list(range(1, 9)), [1] * 7),
])
def test_ac_shape_rejects_invalid_evidence(frequency, magnitude):
    payload = {"frequency": frequency, "traces": {"V(out)": magnitude}}
    report = json.loads(circuit_check_operation_waveform_shape(RC, json.dumps(payload)))
    assert not report["ok"] and report["failed_checks"]


def test_family_match_uses_the_drill_catalog():
    from ltspice_knowhow import operation_drills

    known = json.loads(circuit_compare_operation_blocks_to_known_families(LOADED_RC))
    drill = json.loads(operation_drills.circuit_compare_operation_blocks_to_drill_families(LOADED_RC))
    assert known["catalog"] == drill["catalog"] == "operation_block_drill_cases"
    assert known["best_match"] == drill["best_match"] and known["verdict"] == drill["verdict"]
    assert len(known["top_matches"]) > 1
