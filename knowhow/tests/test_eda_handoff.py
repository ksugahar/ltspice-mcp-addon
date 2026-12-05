import json

import pytest

from ltspice_knowhow.eda_handoff import (
    circuit_prepare_eda_handoff_packet,
    circuit_prepare_operation_review_packet,
    circuit_run_eda_handoff_packet_contract_drill,
    circuit_run_eda_handoff_packet_drill,
    circuit_run_operation_review_packet_drill,
    circuit_validate_eda_handoff_packet,
)


DIVIDER = """* resistive divider with a supply source
V1 in 0 DC 5
R1 in out 1k
R2 out 0 2k
.op
.end
"""
GAIN_CELL = """* inverting gain with an ideal amplifier as a dependent source
VIN in 0 AC 1
RIN in nsum 10k
RF out nsum 100k
EOP out 0 0 nsum 1e5
RLOAD out 0 10k
.ac dec 10 10 100k
.end
"""
SWITCHED_LED = """* switch, series resistor and diode from a battery source
VBT bat 0 DC 3
S1 bat nsw ctrl 0 SW
VCTRL ctrl 0 DC 1
RLED nsw led 220
DLED led 0 DX
.model SW SW(Ron=0.1 Roff=1Meg Vt=0.5 Vh=0)
.model DX D(Is=1e-14)
.op
.end
"""
CLAMPED_STORAGE = """* current source charging a capacitor with a biased diode clamp
I1 n 0 DC 1m
C1 n 0 1u
D1 n clamp D
VCL clamp 0 DC 2
RLEAK n 0 100k
.model D D(Is=1e-14)
.tran 0 5m
.end
"""
LOADED_RC = """* loaded RC low-pass
V1 in 0 AC 1
R1 in out 1k
C1 out 0 100n
RL out 0 10k
.ac dec 10 10 100k
.end
"""
CLAMP_TRACES = "V(n), V(clamp), I(C1), I(D1)"


def _raw_summary(ok: bool = True) -> str:
    return json.dumps({
        "ok": ok,
        "source": "caller_raw_check",
        "artifacts": ["clamp-run.json"],
        "trace_names": ["V(n)", "V(clamp)", "I(C1)", "I(D1)"],
        "checks": [{"name": "clamp holds node", "ok": ok}],
        "measure_checks": [{"name": "peak window", "ok": ok}],
    })


def _prior_art(features: list[str]) -> str:
    return json.dumps({
        "reviewed": True,
        "search_lanes": ["patents", "papers"],
        "query_log": [{"source": "patents", "query": "capacitor clamp current source"}],
        "closest_references": [{
            "id": "R1", "title": "placeholder reference", "date": "2020-01-01", "source": "papers",
        }],
        "feature_chart": [
            {"feature": feature, "best_coverage": "explicit", "reference": "R1"}
            for feature in features
        ],
        "blocking_prior_art_found": False,
        "limitations": ["test fixture; not a search"],
    })


ALL_CLAMP_FEATURES = ["current source", "bias reference", "storage node", "biased clamp", "feedback path"]


def _by_name(packet):
    return {row["name"]: row for row in packet["components"]}


# --- operation review packet -------------------------------------------------

def test_review_packet_ready_with_full_evidence():
    packet = json.loads(circuit_prepare_operation_review_packet(
        CLAMPED_STORAGE,
        available_traces=CLAMP_TRACES,
        raw_validation_summary=_raw_summary(),
        prior_art_summary=_prior_art(ALL_CLAMP_FEATURES),
        assumed_output_node="n",
    ))
    assert packet["ready_for_human_review"] is True
    assert packet["status"] == "ready_for_human_review"
    assert packet["triage_decision"] == "ready_for_human_novelty_assessment"
    review = packet["review_packet"]
    assert "not a novelty" in review["scope"]
    assert review["reference_node_interaction_leaks"] == []
    assert set(review["required_prior_art_features"]) == set(ALL_CLAMP_FEATURES)
    assert review["operation_blocks"]


def test_review_packet_reports_missing_prior_art_features():
    packet = json.loads(circuit_prepare_operation_review_packet(
        CLAMPED_STORAGE,
        available_traces=CLAMP_TRACES,
        raw_validation_summary=_raw_summary(),
        prior_art_summary=_prior_art(["current source", "storage node", "biased clamp"]),
        assumed_output_node="n",
    ))
    assert packet["ready_for_human_review"] is False
    assert packet["status"] == "prior_art_feature_chart_incomplete"
    missing = packet["review_packet"]["evidence_gates"]["prior_art_feature_coverage"]["missing_required_features"]
    assert set(missing) == {"bias reference", "feedback path"}


@pytest.mark.parametrize(
    ("raw", "prior", "traces", "decision"),
    [
        ("looks fine", _prior_art(ALL_CLAMP_FEATURES), CLAMP_TRACES,
         "candidate_needs_structured_raw_validation_summary"),
        ("", _prior_art(ALL_CLAMP_FEATURES), CLAMP_TRACES, "candidate_needs_raw_validation"),
        (_raw_summary(ok=False), _prior_art(ALL_CLAMP_FEATURES), CLAMP_TRACES, "candidate_failed_raw_validation"),
        (_raw_summary(), "", CLAMP_TRACES, "candidate_needs_prior_art_review"),
        (_raw_summary(), "{}", CLAMP_TRACES, "candidate_needs_structured_prior_art_summary"),
        (_raw_summary(), _prior_art(ALL_CLAMP_FEATURES), "", "candidate_needs_block_probe_coverage"),
    ],
)
def test_review_packet_blocked_by_triage_gates(raw, prior, traces, decision):
    packet = json.loads(circuit_prepare_operation_review_packet(
        CLAMPED_STORAGE,
        available_traces=traces,
        raw_validation_summary=raw,
        prior_art_summary=prior,
        assumed_output_node="n",
    ))
    assert packet["ready_for_human_review"] is False
    assert packet["status"] == "blocked_by_triage"
    assert packet["triage_decision"] == decision
    assert packet["required_next_steps"]


def test_review_packet_blocks_blocking_prior_art():
    prior = json.loads(_prior_art(ALL_CLAMP_FEATURES))
    prior["blocking_prior_art_found"] = True
    packet = json.loads(circuit_prepare_operation_review_packet(
        CLAMPED_STORAGE,
        available_traces=CLAMP_TRACES,
        raw_validation_summary=_raw_summary(),
        prior_art_summary=json.dumps(prior),
        assumed_output_node="n",
    ))
    assert packet["triage_decision"] == "prior_art_blocks_new_operating_mode_claim"
    assert packet["ready_for_human_review"] is False


def test_review_packet_known_family_is_not_new():
    packet = json.loads(circuit_prepare_operation_review_packet(LOADED_RC))
    assert packet["triage_decision"] == "known_operating_family_not_new"
    assert packet["review_packet"]["known_family_gate"]["verdict"] == "exact_known_family"


# --- EDA handoff packet ------------------------------------------------------

def test_handoff_separates_sources_and_dependent_sources():
    packet = json.loads(circuit_prepare_eda_handoff_packet(GAIN_CELL))
    rows = _by_name(packet)
    assert rows["VIN"]["implementation_status"] == "simulation_only_or_fixture"
    assert rows["EOP"]["eda_role"] == "dependent_or_behavioral_source"
    for name in ("RIN", "RF", "RLOAD"):
        assert rows[name]["implementation_status"] == "physical_candidate"
    assert packet["pcb_layout_ready"] is False
    assert packet["physical_candidate_count"] == 3
    assert packet["simulation_only_or_placeholder_count"] == 2
    assert ".ac dec 10 10 100k" in packet["simulation_directives"]


def test_handoff_maps_ideal_switch_and_followups():
    packet = json.loads(circuit_prepare_eda_handoff_packet(SWITCHED_LED))
    rows = _by_name(packet)
    assert rows["S1"]["eda_role"] == "ideal_switch_model"
    assert rows["DLED"]["implementation_status"] == "physical_candidate"
    joined = " ".join(packet["followups"])
    assert "VBT" in joined and "S1" in joined and "VCTRL" in joined
    assert packet["review_packet_gate"]["provided"] is False


def test_handoff_external_interface_and_dangling_nets():
    floating = "V1 in 0 DC 5\nR1 in out 1k\n.op\n.end\n"
    plain = json.loads(circuit_prepare_eda_handoff_packet(floating, assumed_output_node="out"))
    nets = {row["name"]: row for row in plain["nets"]}
    assert nets["out"]["role"] == "dangling_or_probe_only"
    assert nets["0"]["role"] == "reference"

    mapped = json.loads(circuit_prepare_eda_handoff_packet(
        floating, assumed_output_node="out", external_interface_nodes="out",
    ))
    nets = {row["name"]: row for row in mapped["nets"]}
    assert nets["out"]["role"] == "external_interface"
    assert nets["out"]["interface_mapping_required"] is True
    assert mapped["external_interface_count"] == 1


def test_handoff_records_review_packet_gate():
    review = circuit_prepare_operation_review_packet(
        CLAMPED_STORAGE,
        available_traces=CLAMP_TRACES,
        raw_validation_summary=_raw_summary(),
        prior_art_summary=_prior_art(ALL_CLAMP_FEATURES),
        assumed_output_node="n",
    )
    packet = json.loads(circuit_prepare_eda_handoff_packet(
        CLAMPED_STORAGE, review_packet_json=review, assumed_output_node="n",
    ))
    gate = packet["review_packet_gate"]
    assert gate == {"provided": True, "ready_for_human_review": True, "status": "ready_for_human_review"}


# --- EDA handoff validation --------------------------------------------------

@pytest.mark.parametrize("netlist", [DIVIDER, GAIN_CELL, SWITCHED_LED, CLAMPED_STORAGE])
def test_validator_accepts_generated_packets(netlist):
    packet = circuit_prepare_eda_handoff_packet(netlist)
    result = json.loads(circuit_validate_eda_handoff_packet(packet))
    assert result["ok"] is True, result["warnings"]
    assert result["contract_ok"] is True
    assert result["pcb_layout_ready"] is False


def _tampered(mutate):
    packet = json.loads(circuit_prepare_eda_handoff_packet(GAIN_CELL))
    mutate(packet)
    return json.loads(circuit_validate_eda_handoff_packet(json.dumps(packet)))


def _set_row(packet, section, name, key, value):
    for row in packet[section]:
        if row["name"] == name:
            row[key] = value


@pytest.mark.parametrize(
    "mutate",
    [
        lambda p: p.__setitem__("component_count", 99),
        lambda p: p.__setitem__("pcb_layout_ready", True),
        lambda p: _set_row(p, "components", "EOP", "implementation_status", "physical_candidate"),
        lambda p: _set_row(p, "components", "RIN", "nodes", ["in"]),
        lambda p: _set_row(p, "components", "RIN", "kind", "capacitor"),
        lambda p: _set_row(p, "components", "RIN", "value", ""),
        lambda p: _set_row(p, "nets", "nsum", "component_pins", ["RIN:2"]),
        lambda p: p["components"].append(dict(p["components"][1])),
        lambda p: p.pop("nets"),
    ],
)
def test_validator_rejects_tampered_packets(mutate):
    result = _tampered(mutate)
    assert result["ok"] is False


def test_validator_rejects_non_json_text():
    result = json.loads(circuit_validate_eda_handoff_packet("not a packet"))
    assert result["ok"] is False


# --- drills ------------------------------------------------------------------

@pytest.mark.parametrize(
    ("drill", "cases"),
    [
        (circuit_run_operation_review_packet_drill, 5),
        (circuit_run_eda_handoff_packet_drill, 3),
        (circuit_run_eda_handoff_packet_contract_drill, 61),
    ],
)
def test_drills_pass_without_writing(drill, cases):
    report = json.loads(drill(max_cases=cases))
    assert report["ok"] is True, [row for row in report["results"] if not row["ok"]]
    assert report["case_count"] == cases
    assert "saved_path" not in report


def test_drill_saves_report_when_asked(tmp_path):
    report = json.loads(circuit_run_eda_handoff_packet_drill(max_cases=1, save_dir=tmp_path / "drills"))
    saved = tmp_path / "drills"
    files = list(saved.glob("*_eda_handoff_packet_drill.json"))
    assert len(files) == 1
    assert report["saved_path"] == str(files[0])
    assert json.loads(files[0].read_text(encoding="utf-8"))["ok"] is True
