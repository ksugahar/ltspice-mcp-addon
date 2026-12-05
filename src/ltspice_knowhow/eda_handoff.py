"""Operation review packets and EDA-neutral schematic/PCB handoff packets.

Offline helpers built on :mod:`ltspice_knowhow.operation_reading`.  The review
packet gathers block reading, probe coverage, caller-supplied RAW/.measure
summary and caller-supplied prior-art summary into a handoff for human review;
it never runs a simulator or a search and is never a novelty conclusion.  The
EDA handoff packet separates physical part candidates from simulation-only
sources, ideal switches, dependent sources and directives, and its validator
checks the packet contract.  Drills use small inline circuits and write a JSON
report only when ``save_dir`` is given.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from .operation_drills import (
    _interaction_mentions_reference_node,
    _json_or_text_summary,
    _split_required_features,
    _validate_prior_art_summary_contract,
    circuit_triage_operation_invention_candidate,
)
from .operation_reading import (
    Component,
    _apply_directive_initial_conditions,
    _is_ground,
    _node_map,
    _parse_netlist,
    circuit_check_operation_probe_coverage,
    circuit_compare_operation_blocks_to_known_families,
    circuit_explain_operation_blocks,
)

__all__ = [
    "circuit_prepare_operation_review_packet",
    "circuit_run_operation_review_packet_drill",
    "circuit_prepare_eda_handoff_packet",
    "circuit_validate_eda_handoff_packet",
    "circuit_run_eda_handoff_packet_drill",
    "circuit_run_eda_handoff_packet_contract_drill",
]


# Matches the loaded-RC reference in the known-family catalog.
_KNOWN_LOADED_RC_NETLIST = "\n".join([
    "* review-packet drill: loaded RC low-pass",
    "V1 in 0 AC 1",
    "R1 in out 1k",
    "C1 out 0 100n",
    "RL out 0 10k",
    ".ac dec 10 10 100k",
    ".end",
])


def circuit_prepare_operation_review_packet(
    netlist: str,
    available_traces: str = "",
    raw_validation_summary: str = "",
    prior_art_summary: str = "",
    assumed_output_node: str = "",
) -> str:
    """Prepare a structured operation-mode review packet after triage.

    The packet is a handoff artifact for human novelty/patentability review,
    not a novelty conclusion.  It is marked ready only when known-family,
    probe-coverage, RAW, and prior-art gates have all passed.
    """
    triage = json.loads(circuit_triage_operation_invention_candidate(
        netlist,
        available_traces=available_traces,
        raw_validation_summary=raw_validation_summary,
        prior_art_summary=prior_art_summary,
        assumed_output_node=assumed_output_node,
    ))
    block_reading = json.loads(circuit_explain_operation_blocks(
        netlist,
        assumed_output_node=assumed_output_node,
    ))
    probe = json.loads(circuit_check_operation_probe_coverage(
        netlist,
        available_traces=available_traces,
        assumed_output_node=assumed_output_node,
    ))
    interactions = [str(item) for item in block_reading.get("block_interactions", [])]
    reference_node_leaks = [
        interaction
        for interaction in interactions
        if _interaction_mentions_reference_node(interaction)
    ]
    required_prior_art_features = _operation_review_required_prior_art_features(block_reading)
    prior_art_feature_gate = _operation_review_prior_art_feature_gate(
        prior_art_summary,
        required_prior_art_features,
    )
    triage_ready = triage.get("decision") == "ready_for_human_novelty_assessment"
    prior_art_features_ok = bool(prior_art_feature_gate.get("ok"))
    ready = bool(triage_ready and not reference_node_leaks and prior_art_features_ok)
    packet_status = (
        "ready_for_human_review" if ready else
        "prior_art_feature_chart_incomplete" if triage_ready and not prior_art_features_ok else
        "interaction_filter_failed" if triage_ready and reference_node_leaks else
        "blocked_by_triage"
    )
    return json.dumps({
        "ok": True,
        "ready_for_human_review": ready,
        "status": packet_status,
        "triage_decision": triage.get("decision", ""),
        "required_next_steps": [] if ready else triage.get("required_next_steps", []),
        "review_packet": {
            "scope": (
                "candidate operating-mode review packet; not a novelty, patentability, "
                "or freedom-to-operate conclusion"
            ),
            "recognized_topology": block_reading.get("recognized_topology", ""),
            "primary_output_node": block_reading.get("primary_output_node", ""),
            "input_node": block_reading.get("input_node", ""),
            "block_interactions": interactions,
            "reference_node_interaction_leaks": reference_node_leaks,
            "required_prior_art_features": required_prior_art_features,
            "operation_blocks": _operation_review_packet_blocks(block_reading, probe),
            "known_family_gate": triage.get("known_family_gate", {}),
            "evidence_gates": {
                "probe_coverage": triage.get("probe_coverage_gate", {}),
                "raw_validation": triage.get("raw_validation_gate", {}),
                "prior_art": triage.get("prior_art_gate", {}),
                "prior_art_feature_coverage": prior_art_feature_gate,
            },
            "review_warnings": [
                "Human review must check claim wording against the attached prior-art evidence.",
                "Do not treat an unmatched block signature as proof of a new operating mode.",
                "Keep LTspice RAW/.measure artifacts attached to every waveform claim.",
            ],
        },
    }, ensure_ascii=False, indent=2)


def circuit_run_operation_review_packet_drill(
    max_cases: int = 5,
    save_dir: str | Path | None = None,
) -> str:
    """Run static drills for operation-mode human-review packets."""
    candidate_netlist = "\n".join([
        "* review-packet candidate: current source, storage node, and biased clamp mix",
        "I1 n 0 DC 1m",
        "C1 n 0 1u",
        "D1 n clamp D",
        "VCL clamp 0 DC 2",
        "RLEAK n 0 100k",
        ".model D D(Is=1e-14)",
        ".tran 0 5m",
        ".end",
    ])
    available = "\n".join(["V(n)", "V(clamp)", "I(C1)", "I(D1)"])
    raw_ok = json.dumps({
        "ok": True,
        "source": "raw_shape_drill",
        "artifacts": ["operation-review-packet-raw.json"],
        "trace_names": ["V(n)", "V(clamp)", "I(C1)", "I(D1)"],
        "checks": [{"name": "block-local current paths consistent", "ok": True}],
        "measure_checks": [{"name": "clamp peak window", "ok": True}],
    })
    clear_prior_art = {
        "reviewed": True,
        "search_lanes": ["patents", "papers", "web"],
        "query_log": [
            {"source": "patents", "query": "current source storage clamp circuit"},
            {"source": "papers", "query": "capacitor current source diode clamp transient"},
            {"source": "web", "query": "biased diode clamp current source capacitor"},
        ],
        "closest_references": [
            {
                "id": "REF-A",
                "title": "Current-source capacitor clamp example",
                "date": "2019-01-01",
                "source": "web",
                "url": "https://example.invalid/ref-a",
                "feature_coverage": {
                    "current source": "explicit",
                    "bias reference": "explicit",
                    "storage node": "explicit",
                    "biased clamp": "similar",
                    "feedback path": "explicit",
                },
            }
        ],
        "feature_chart": [
            {"feature": "current source", "best_coverage": "explicit", "reference": "REF-A"},
            {"feature": "bias reference", "best_coverage": "explicit", "reference": "REF-A"},
            {"feature": "storage node", "best_coverage": "explicit", "reference": "REF-A"},
            {"feature": "biased clamp", "best_coverage": "similar", "reference": "REF-A"},
            {"feature": "feedback path", "best_coverage": "explicit", "reference": "REF-A"},
        ],
        "blocking_prior_art_found": False,
        "limitations": ["bounded static drill; not a live search"],
    }
    incomplete_feature_prior_art = dict(clear_prior_art)
    incomplete_feature_prior_art["feature_chart"] = [
        {"feature": "current source", "best_coverage": "explicit", "reference": "REF-A"},
        {"feature": "storage node", "best_coverage": "explicit", "reference": "REF-A"},
        {"feature": "biased clamp", "best_coverage": "similar", "reference": "REF-A"},
    ]
    specs = [
        {
            "name": "review_packet_ready_candidate",
            "netlist": candidate_netlist,
            "assumed_output_node": "n",
            "available_traces": available,
            "raw_validation_summary": raw_ok,
            "prior_art_summary": json.dumps(clear_prior_art),
            "expected_ready": True,
            "expected_status": "ready_for_human_review",
            "required_interaction_fragment": "node(s) n",
        },
        {
            "name": "review_packet_blocks_unstructured_raw_summary",
            "netlist": candidate_netlist,
            "assumed_output_node": "n",
            "available_traces": available,
            "raw_validation_summary": "waveforms look good",
            "prior_art_summary": json.dumps(clear_prior_art),
            "expected_ready": False,
            "expected_status": "blocked_by_triage",
            "expected_decision": "candidate_needs_structured_raw_validation_summary",
        },
        {
            "name": "review_packet_blocks_incomplete_prior_art_feature_chart",
            "netlist": candidate_netlist,
            "assumed_output_node": "n",
            "available_traces": available,
            "raw_validation_summary": raw_ok,
            "prior_art_summary": json.dumps(incomplete_feature_prior_art),
            "expected_ready": False,
            "expected_status": "prior_art_feature_chart_incomplete",
            "expected_decision": "ready_for_human_novelty_assessment",
            "expected_missing_features": ["bias reference", "feedback path"],
        },
        {
            "name": "review_packet_blocked_without_prior_art",
            "netlist": candidate_netlist,
            "assumed_output_node": "n",
            "available_traces": available,
            "raw_validation_summary": raw_ok,
            "expected_ready": False,
            "expected_status": "blocked_by_triage",
            "expected_decision": "candidate_needs_prior_art_review",
        },
        {
            "name": "review_packet_blocks_exact_known_family",
            "netlist": _KNOWN_LOADED_RC_NETLIST,
            "expected_ready": False,
            "expected_status": "blocked_by_triage",
            "expected_decision": "known_operating_family_not_new",
        },
    ][:max(1, min(int(max_cases), 5))]
    results: list[dict[str, Any]] = []
    for spec in specs:
        packet = json.loads(circuit_prepare_operation_review_packet(
            spec["netlist"],
            available_traces=spec.get("available_traces", ""),
            raw_validation_summary=spec.get("raw_validation_summary", ""),
            prior_art_summary=spec.get("prior_art_summary", ""),
            assumed_output_node=spec.get("assumed_output_node", ""),
        ))
        interactions = [
            str(item)
            for item in packet.get("review_packet", {}).get("block_interactions", [])
        ]
        reference_node_leaks = packet.get("review_packet", {}).get("reference_node_interaction_leaks", [])
        required_fragment = str(spec.get("required_interaction_fragment", "") or "").lower()
        required_ok = (
            not required_fragment
            or any(required_fragment in interaction.lower() for interaction in interactions)
        )
        decision_ok = (
            not spec.get("expected_decision")
            or packet.get("triage_decision") == spec.get("expected_decision")
        )
        missing_features = packet.get("review_packet", {}).get(
            "evidence_gates", {}
        ).get("prior_art_feature_coverage", {}).get("missing_required_features", [])
        expected_missing_features = [
            str(item) for item in spec.get("expected_missing_features", [])
        ]
        missing_features_ok = set(expected_missing_features).issubset(set(missing_features))
        ok = (
            bool(packet.get("ready_for_human_review")) == bool(spec["expected_ready"])
            and packet.get("status") == spec["expected_status"]
            and decision_ok
            and required_ok
            and missing_features_ok
            and not reference_node_leaks
        )
        results.append({
            "name": spec["name"],
            "ok": ok,
            "expected_ready": spec["expected_ready"],
            "actual_ready": packet.get("ready_for_human_review"),
            "expected_status": spec["expected_status"],
            "actual_status": packet.get("status"),
            "expected_decision": spec.get("expected_decision", ""),
            "actual_decision": packet.get("triage_decision", ""),
            "required_interaction_fragment": required_fragment,
            "expected_missing_features": expected_missing_features,
            "actual_missing_features": missing_features,
            "reference_node_leaks": reference_node_leaks,
            "interaction_count": len(interactions),
        })
    failed = [row for row in results if not row["ok"]]
    report = {
        "ok": not failed,
        "case_count": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": results,
        "next_training_focus": (
            ["Apply review packets to a live invented circuit with real prior-art evidence."]
            if not failed else
            ["Repair review packet gating so only fully evidenced candidates enter human review."]
        ),
    }
    _save_drill_report(report, save_dir, 'operation_review_packet_drill')
    return json.dumps(report, ensure_ascii=False, indent=2)


def circuit_prepare_eda_handoff_packet(
    netlist: str,
    review_packet_json: str = "",
    assumed_output_node: str = "",
    external_interface_nodes: str = "",
) -> str:
    """Prepare a generic schematic/PCB handoff packet from an LTspice netlist.

    This is intentionally EDA-neutral.  It separates physical component
    candidates from simulation-only sources, dependent sources, directives, and
    placeholders before a schematic/PCB tool receives the design.
    """
    components, directives = _parse_netlist(netlist)
    components = _apply_directive_initial_conditions(components, directives)
    block_reading = json.loads(circuit_explain_operation_blocks(
        netlist,
        assumed_output_node=assumed_output_node,
    ))
    review_packet = _json_or_text_summary(review_packet_json.strip()) if review_packet_json.strip() else {}
    external_nodes = set(_split_required_features(external_interface_nodes))
    component_rows = [_eda_handoff_component_row(component) for component in components]
    simulation_only = [
        row for row in component_rows
        if row.get("implementation_status") != "physical_candidate"
    ]
    physical_candidates = [
        row for row in component_rows
        if row.get("implementation_status") == "physical_candidate"
    ]
    net_rows = _eda_handoff_net_rows(components, external_nodes)
    followups = _eda_handoff_followups(component_rows, directives, review_packet, external_nodes)
    pcb_layout_blockers = [
        "Assign verified footprints and vendor/manufacturer parts.",
        "Replace simulation-only sources and dependent/behavioral elements with physical connectors, ICs, or test fixtures.",
        "Run ERC/DRC in the target EDA tool before PCB layout release.",
    ]
    return json.dumps({
        "ok": True,
        "schematic_handoff_ready": bool(component_rows),
        "pcb_layout_ready": False,
        "pcb_layout_blockers": pcb_layout_blockers,
        "source_layer": "LTspice netlist -> operation blocks -> generic EDA handoff",
        "eda_target_note": (
            "EDA-neutral packet; verify importer/library behavior in the chosen schematic or PCB tool."
        ),
        "review_packet_gate": {
            "provided": isinstance(review_packet, dict) and bool(review_packet),
            "ready_for_human_review": (
                bool(review_packet.get("ready_for_human_review"))
                if isinstance(review_packet, dict) else
                False
            ),
            "status": review_packet.get("status", "") if isinstance(review_packet, dict) else "",
        },
        "recognized_topology": block_reading.get("recognized_topology", ""),
        "primary_output_node": block_reading.get("primary_output_node", ""),
        "component_count": len(component_rows),
        "physical_candidate_count": len(physical_candidates),
        "simulation_only_or_placeholder_count": len(simulation_only),
        "net_count": len(net_rows),
        "external_interface_count": sum(
            1 for row in net_rows
            if row.get("role") == "external_interface"
        ),
        "blocker_count": len(pcb_layout_blockers),
        "followup_count": len(followups),
        "external_interface_nodes": sorted(external_nodes),
        "components": component_rows,
        "nets": net_rows,
        "simulation_directives": directives,
        "operation_blocks": [
            {
                "id": block.get("id", ""),
                "label": block.get("label", ""),
                "components": block.get("components", []),
                "nodes": block.get("nodes", []),
            }
            for block in block_reading.get("operation_blocks", [])
            if isinstance(block, dict)
        ],
        "followups": followups,
    }, ensure_ascii=False, indent=2)


def circuit_validate_eda_handoff_packet(
    handoff_packet_json: str,
) -> str:
    """Validate the machine-readable EDA schematic/PCB handoff packet."""
    data = _json_or_text_summary(handoff_packet_json.strip())
    validation = _validate_eda_handoff_packet_contract(data)
    return json.dumps(validation, ensure_ascii=False, indent=2)


def circuit_run_eda_handoff_packet_drill(
    max_cases: int = 3,
    save_dir: str | Path | None = None,
) -> str:
    """Run static drills for generic EDA schematic/PCB handoff packets."""
    ideal_opamp_netlist = "\n".join([
        "* EDA handoff drill: ideal op-amp represented by dependent source",
        "VIN in 0 AC 1",
        "RIN in nsum 10k",
        "RF out nsum 100k",
        "EOP out 0 0 nsum 1e5",
        "RLOAD out 0 10k",
        ".ac dec 10 10 100k",
        ".end",
    ])
    led_netlist = "\n".join([
        "* EDA handoff drill: battery, switch, resistor, LED",
        "VBT bat 0 DC 3",
        "S1 bat nsw ctrl 0 SW",
        "VCTRL ctrl 0 DC 1",
        "RLED nsw led 220",
        "DLED led 0 DRED",
        ".model SW SW(Ron=0.1 Roff=1Meg Vt=0.5 Vh=0)",
        ".model DRED D(Is=1e-14)",
        ".op",
        ".end",
    ])
    review_candidate_netlist = "\n".join([
        "* EDA handoff drill: current source, storage node, and biased clamp mix",
        "I1 n 0 DC 1m",
        "C1 n 0 1u",
        "D1 n clamp D",
        "VCL clamp 0 DC 2",
        "RLEAK n 0 100k",
        ".model D D(Is=1e-14)",
        ".tran 0 5m",
        ".end",
    ])
    specs = [
        {
            "name": "eda_handoff_flags_dependent_source_opamp",
            "netlist": ideal_opamp_netlist,
            "expected_simulation_only_names": ["VIN", "EOP"],
            "expected_physical_names": ["RIN", "RF", "RLOAD"],
            "expected_pcb_layout_ready": False,
        },
        {
            "name": "eda_handoff_led_requires_source_and_switch_mapping",
            "netlist": led_netlist,
            "expected_simulation_only_names": ["VBT", "S1", "VCTRL"],
            "expected_physical_names": ["RLED", "DLED"],
            "expected_pcb_layout_ready": False,
        },
        {
            "name": "eda_handoff_review_candidate_separates_sources_from_parts",
            "netlist": review_candidate_netlist,
            "assumed_output_node": "n",
            "expected_simulation_only_names": ["I1", "VCL"],
            "expected_physical_names": ["C1", "D1", "RLEAK"],
            "expected_pcb_layout_ready": False,
        },
    ][:max(1, min(int(max_cases), 3))]
    results: list[dict[str, Any]] = []
    for spec in specs:
        packet = json.loads(circuit_prepare_eda_handoff_packet(
            spec["netlist"],
            assumed_output_node=spec.get("assumed_output_node", ""),
        ))
        by_name = {
            str(row.get("name", "")): row
            for row in packet.get("components", [])
            if isinstance(row, dict)
        }
        simulation_only_missing = [
            name for name in spec.get("expected_simulation_only_names", [])
            if by_name.get(name, {}).get("implementation_status") == "physical_candidate"
            or name not in by_name
        ]
        physical_missing = [
            name for name in spec.get("expected_physical_names", [])
            if by_name.get(name, {}).get("implementation_status") != "physical_candidate"
        ]
        pcb_ready_ok = bool(packet.get("pcb_layout_ready")) == bool(spec["expected_pcb_layout_ready"])
        ok = not simulation_only_missing and not physical_missing and pcb_ready_ok
        results.append({
            "name": spec["name"],
            "ok": ok,
            "expected_simulation_only_names": spec.get("expected_simulation_only_names", []),
            "simulation_only_missing": simulation_only_missing,
            "expected_physical_names": spec.get("expected_physical_names", []),
            "physical_missing": physical_missing,
            "expected_pcb_layout_ready": spec["expected_pcb_layout_ready"],
            "actual_pcb_layout_ready": packet.get("pcb_layout_ready"),
            "physical_candidate_count": packet.get("physical_candidate_count"),
            "simulation_only_or_placeholder_count": packet.get("simulation_only_or_placeholder_count"),
        })
    failed = [row for row in results if not row["ok"]]
    report = {
        "ok": not failed,
        "case_count": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": results,
        "next_training_focus": (
            ["Attach EDA-neutral handoff packets to concrete review candidates before schematic/PCB entry."]
            if not failed else
            ["Repair EDA handoff classification so simulation-only elements are not treated as PCB parts."]
        ),
    }
    _save_drill_report(report, save_dir, 'eda_handoff_packet_drill')
    return json.dumps(report, ensure_ascii=False, indent=2)


def circuit_run_eda_handoff_packet_contract_drill(
    max_cases: int = 61,
    save_dir: str | Path | None = None,
) -> str:
    """Run static drills for EDA handoff packet contract validation."""
    led_netlist = "\n".join([
        "* EDA handoff contract drill: battery, switch, resistor, LED",
        "VBT bat 0 DC 3",
        "S1 bat nsw ctrl 0 SW",
        "VCTRL ctrl 0 DC 1",
        "RLED nsw led 220",
        "DLED led 0 DRED",
        ".model SW SW(Ron=0.1 Roff=1Meg Vt=0.5 Vh=0)",
        ".model DRED D(Is=1e-14)",
        ".op",
        ".end",
    ])
    ideal_opamp_netlist = "\n".join([
        "* EDA handoff contract drill: ideal op-amp represented by dependent source",
        "VIN in 0 AC 1",
        "RIN in nsum 10k",
        "RF out nsum 100k",
        "EOP out 0 0 nsum 1e5",
        "RLOAD out 0 10k",
        ".ac dec 10 10 100k",
        ".end",
    ])
    floating_netlist = "\n".join([
        "* EDA handoff contract drill: floating output node",
        "V1 in 0 DC 5",
        "R1 in out 1k",
        ".op",
        ".end",
    ])
    duplicate_designator_netlist = "\n".join([
        "* EDA handoff contract drill: duplicate reference designator",
        "V1 in 0 DC 5",
        "R1 in mid 1k",
        "R1 mid 0 2k",
        ".op",
        ".end",
    ])
    missing_value_netlist = "\n".join([
        "* EDA handoff contract drill: missing passive value",
        "V1 in 0 DC 5",
        "R1 in 0",
        ".op",
        ".end",
    ])
    valid_packet = json.loads(circuit_prepare_eda_handoff_packet(led_netlist))
    inconsistent_counts = dict(valid_packet)
    inconsistent_counts["component_count"] = 999
    pcb_ready_with_placeholders = dict(valid_packet)
    pcb_ready_with_placeholders["pcb_layout_ready"] = True
    dependent_as_physical = json.loads(circuit_prepare_eda_handoff_packet(ideal_opamp_netlist))
    for row in dependent_as_physical.get("components", []):
        if isinstance(row, dict) and row.get("name") == "EOP":
            row["implementation_status"] = "physical_candidate"
    dependent_as_physical["physical_candidate_count"] = 4
    dependent_as_physical["simulation_only_or_placeholder_count"] = 1
    floating_packet = json.loads(circuit_prepare_eda_handoff_packet(floating_netlist, assumed_output_node="out"))
    external_interface_packet = json.loads(circuit_prepare_eda_handoff_packet(
        floating_netlist,
        assumed_output_node="out",
        external_interface_nodes="out",
    ))
    unknown_external_interface_packet = json.loads(circuit_prepare_eda_handoff_packet(
        floating_netlist,
        assumed_output_node="out",
        external_interface_nodes="uot",
    ))
    duplicate_designator_packet = json.loads(circuit_prepare_eda_handoff_packet(duplicate_designator_netlist))
    missing_value_packet = json.loads(circuit_prepare_eda_handoff_packet(missing_value_netlist))
    invalid_physical_value_field_packet = json.loads(json.dumps(valid_packet))
    for row in invalid_physical_value_field_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["value"] = ["220"]
    pin_count_mismatch_packet = json.loads(json.dumps(valid_packet))
    for row in pin_count_mismatch_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["nodes"] = ["nsw"]
    prefix_kind_mismatch_packet = json.loads(json.dumps(valid_packet))
    for row in prefix_kind_mismatch_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["kind"] = "capacitor"
    duplicate_pin_net_packet = json.loads(json.dumps(valid_packet))
    for row in duplicate_pin_net_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["nodes"] = ["nsw", "nsw"]
    net_pin_mismatch_packet = json.loads(json.dumps(valid_packet))
    for row in net_pin_mismatch_packet.get("nets", []):
        if isinstance(row, dict) and row.get("name") == "nsw":
            row["component_pins"] = ["S1:2", "RLED:2"]
    duplicate_net_component_pin_packet = json.loads(json.dumps(valid_packet))
    for row in duplicate_net_component_pin_packet.get("nets", []):
        if isinstance(row, dict) and row.get("name") == "nsw":
            row["component_pins"] = ["S1:2", "RLED:1", "RLED:1"]
            row["connected_component_count"] = 3
    duplicate_net_name_packet = json.loads(json.dumps(valid_packet))
    for row in duplicate_net_name_packet.get("nets", []):
        if isinstance(row, dict) and row.get("name") == "nsw":
            duplicate_net_name_packet.setdefault("nets", []).append(json.loads(json.dumps(row)))
            duplicate_net_name_packet["net_count"] = len(duplicate_net_name_packet.get("nets", []))
            break
    net_count_mismatch_packet = json.loads(json.dumps(valid_packet))
    net_count_mismatch_packet["net_count"] = 999
    net_connected_count_type_mismatch_packet = json.loads(json.dumps(valid_packet))
    for row in net_connected_count_type_mismatch_packet.get("nets", []):
        if isinstance(row, dict) and row.get("name") == "nsw":
            row["connected_component_count"] = "2"
    count_type_mismatch_packet = json.loads(json.dumps(valid_packet))
    count_type_mismatch_packet["net_count"] = str(count_type_mismatch_packet.get("net_count", ""))
    invalid_component_node_packet = json.loads(json.dumps(valid_packet))
    for row in invalid_component_node_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["nodes"] = ["nsw", ""]
    for row in invalid_component_node_packet.get("nets", []):
        if isinstance(row, dict) and row.get("name") == "led":
            pins = [pin for pin in row.get("component_pins", []) if pin != "RLED:2"]
            row["component_pins"] = pins
            row["connected_component_count"] = len(pins)
    invalid_net_component_pin_packet = json.loads(json.dumps(valid_packet))
    for row in invalid_net_component_pin_packet.get("nets", []):
        if isinstance(row, dict) and row.get("name") == "nsw":
            row["component_pins"] = ["S1:2", "RLED"]
    invalid_component_name_packet = json.loads(json.dumps(valid_packet))
    for row in invalid_component_name_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["name"] = "R LED"
    invalid_node_token_packet = json.loads(json.dumps(valid_packet))
    for row in invalid_node_token_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "S1":
            row["nodes"] = ["bat", "n sw", "ctrl", "0"]
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["nodes"] = ["n sw", "led"]
    for row in invalid_node_token_packet.get("nets", []):
        if isinstance(row, dict) and row.get("name") == "nsw":
            row["name"] = "n sw"
            row["component_pins"] = ["S1:2", "RLED:1"]
    invalid_net_role_packet = json.loads(json.dumps(valid_packet))
    for row in invalid_net_role_packet.get("nets", []):
        if isinstance(row, dict) and row.get("name") == "nsw":
            row["role"] = "connected net"
    invalid_component_eda_role_packet = json.loads(json.dumps(valid_packet))
    for row in invalid_component_eda_role_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["eda_role"] = "physical component candidate"
    component_status_role_mismatch_packet = json.loads(json.dumps(valid_packet))
    for row in component_status_role_mismatch_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["eda_role"] = "source_or_fixture"
    invalid_component_handoff_note_packet = json.loads(json.dumps(valid_packet))
    for row in invalid_component_handoff_note_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["handoff_notes"] = ["Assign footprint.", ""]
    invalid_component_scalar_packet = json.loads(json.dumps(valid_packet))
    for row in invalid_component_scalar_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["prefix"] = ["R"]
            row["kind"] = ["resistor"]
            row["implementation_status"] = 7
    invalid_component_source_line_packet = json.loads(json.dumps(valid_packet))
    for row in invalid_component_source_line_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["source_line"] = ["RLED nsw led 220"]
    mismatched_component_source_line_packet = json.loads(json.dumps(valid_packet))
    for row in mismatched_component_source_line_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["source_line"] = "RWRONG nsw led 220"
    mismatched_component_source_nodes_packet = json.loads(json.dumps(valid_packet))
    for row in mismatched_component_source_nodes_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["source_line"] = "RLED bat led 220"
    mismatched_component_source_value_packet = json.loads(json.dumps(valid_packet))
    for row in mismatched_component_source_value_packet.get("components", []):
        if isinstance(row, dict) and row.get("name") == "RLED":
            row["value"] = "330"
    invalid_top_level_text_packet = json.loads(json.dumps(valid_packet))
    invalid_top_level_text_packet["pcb_layout_blockers"] = list(invalid_top_level_text_packet.get("pcb_layout_blockers", [])) + [""]
    invalid_top_level_text_packet["blocker_count"] = len(invalid_top_level_text_packet["pcb_layout_blockers"])
    invalid_top_level_text_packet["followups"] = list(invalid_top_level_text_packet.get("followups", [])) + [""]
    invalid_top_level_text_packet["followup_count"] = len(invalid_top_level_text_packet["followups"])
    missing_nonphysical_blockers_packet = json.loads(json.dumps(valid_packet))
    missing_nonphysical_blockers_packet["pcb_layout_blockers"] = []
    missing_nonphysical_blockers_packet["blocker_count"] = 0
    false_ok_packet = json.loads(json.dumps(valid_packet))
    false_ok_packet["ok"] = False
    invalid_external_interface_entry_packet = json.loads(json.dumps(external_interface_packet))
    invalid_external_interface_entry_packet["external_interface_nodes"] = ["out", "", 7]
    duplicate_external_interface_node_packet = json.loads(json.dumps(external_interface_packet))
    duplicate_external_interface_node_packet["external_interface_nodes"] = ["out", "out"]
    external_interface_count_mismatch_packet = json.loads(json.dumps(external_interface_packet))
    external_interface_count_mismatch_packet["external_interface_count"] = 999
    invalid_simulation_directives_packet = json.loads(json.dumps(valid_packet))
    invalid_simulation_directives_packet["simulation_directives"] = ".tran 0 1m"
    invalid_operation_blocks_packet = json.loads(json.dumps(valid_packet))
    invalid_operation_blocks_packet["operation_blocks"] = "source -> load"
    unknown_operation_block_component_packet = json.loads(json.dumps(valid_packet))
    if unknown_operation_block_component_packet.get("operation_blocks"):
        unknown_operation_block_component_packet["operation_blocks"][0]["components"] = ["VCTRL", "U404"]
    unknown_operation_block_node_packet = json.loads(json.dumps(valid_packet))
    if unknown_operation_block_node_packet.get("operation_blocks"):
        unknown_operation_block_node_packet["operation_blocks"][0]["nodes"] = ["ctrl", "ghost_net"]
    incomplete_operation_block_component_node_packet = json.loads(json.dumps(valid_packet))
    for block in incomplete_operation_block_component_node_packet.get("operation_blocks", []):
        if isinstance(block, dict) and block.get("components") == ["S1"]:
            block["nodes"] = ["ctrl", "0"]
    invalid_operation_block_list_fields_packet = json.loads(json.dumps(valid_packet))
    if invalid_operation_block_list_fields_packet.get("operation_blocks"):
        invalid_operation_block_list_fields_packet["operation_blocks"][0]["components"] = "R1"
        invalid_operation_block_list_fields_packet["operation_blocks"][0]["nodes"] = "in out"
    invalid_operation_block_scalar_fields_packet = json.loads(json.dumps(valid_packet))
    if invalid_operation_block_scalar_fields_packet.get("operation_blocks"):
        invalid_operation_block_scalar_fields_packet["operation_blocks"][0]["id"] = ["bias_reference"]
        invalid_operation_block_scalar_fields_packet["operation_blocks"][0]["label"] = 7
    duplicate_operation_block_id_packet = json.loads(json.dumps(valid_packet))
    if duplicate_operation_block_id_packet.get("operation_blocks"):
        duplicate_operation_block_id_packet["operation_blocks"].append(
            json.loads(json.dumps(duplicate_operation_block_id_packet["operation_blocks"][0]))
        )
    invalid_external_interface_mapping_packet = json.loads(json.dumps(external_interface_packet))
    for row in invalid_external_interface_mapping_packet.get("nets", []):
        if isinstance(row, dict) and row.get("name") == "out":
            row["interface_mapping_required"] = "yes"
    invalid_top_level_boolean_packet = json.loads(json.dumps(valid_packet))
    invalid_top_level_boolean_packet["schematic_handoff_ready"] = "true"
    false_schematic_ready_packet = json.loads(json.dumps(valid_packet))
    false_schematic_ready_packet["schematic_handoff_ready"] = False
    invalid_top_level_string_packet = json.loads(json.dumps(valid_packet))
    invalid_top_level_string_packet["source_layer"] = 7
    invalid_top_level_string_packet["eda_target_note"] = ["EDA-neutral but not a scalar string"]
    unknown_source_layer_packet = json.loads(json.dumps(valid_packet))
    unknown_source_layer_packet["source_layer"] = "README specification -> direct EDA handoff"
    unknown_eda_target_note_packet = json.loads(json.dumps(valid_packet))
    unknown_eda_target_note_packet["eda_target_note"] = "EasyEDA Pro import verified; ready for PCB layout."
    invalid_operation_metadata_packet = json.loads(json.dumps(valid_packet))
    invalid_operation_metadata_packet["recognized_topology"] = ["unclassified"]
    invalid_operation_metadata_packet["primary_output_node"] = 7
    invalid_recognized_topology_token_packet = json.loads(json.dumps(valid_packet))
    invalid_recognized_topology_token_packet["recognized_topology"] = "EasyEDA Pro verified novel switching LED controller"
    unknown_primary_output_node_packet = json.loads(json.dumps(valid_packet))
    unknown_primary_output_node_packet["primary_output_node"] = "ghost_out"
    invalid_review_packet_gate_packet = json.loads(json.dumps(valid_packet))
    invalid_review_packet_gate_packet["review_packet_gate"] = {
        "provided": "false",
        "ready_for_human_review": "no",
        "status": ["ready"],
    }
    invalid_review_packet_gate_status_packet = json.loads(json.dumps(valid_packet))
    invalid_review_packet_gate_status_packet["review_packet_gate"] = {
        "provided": True,
        "ready_for_human_review": True,
        "status": "looks ready",
    }
    inconsistent_review_packet_gate_packet = json.loads(json.dumps(valid_packet))
    inconsistent_review_packet_gate_packet["review_packet_gate"] = {
        "provided": False,
        "ready_for_human_review": True,
        "status": "ready_for_human_review",
    }
    missing_review_packet_gate_blocked_status_packet = json.loads(json.dumps(valid_packet))
    missing_review_packet_gate_blocked_status_packet["review_packet_gate"] = {
        "provided": True,
        "ready_for_human_review": False,
        "status": "",
    }
    review_packet_gate_ready_blocked_status_packet = json.loads(json.dumps(valid_packet))
    review_packet_gate_ready_blocked_status_packet["review_packet_gate"] = {
        "provided": True,
        "ready_for_human_review": True,
        "status": "blocked_by_triage",
    }

    specs = [
        {
            "name": "eda_handoff_contract_accepts_generated_packet",
            "packet": valid_packet,
            "expected_contract_ok": True,
            "expected_status": "schematic_handoff_ready_pcb_blocked",
        },
        {
            "name": "eda_handoff_contract_rejects_unstructured_text",
            "packet": "handoff looks fine",
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_count_mismatch",
            "packet": inconsistent_counts,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_pcb_ready_with_placeholders",
            "packet": pcb_ready_with_placeholders,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_dependent_source_as_physical",
            "packet": dependent_as_physical,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_dangling_net",
            "packet": floating_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_accepts_explicit_external_interface",
            "packet": external_interface_packet,
            "expected_contract_ok": True,
            "expected_status": "schematic_handoff_ready_pcb_blocked",
        },
        {
            "name": "eda_handoff_contract_rejects_unknown_external_interface",
            "packet": unknown_external_interface_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_duplicate_component_name",
            "packet": duplicate_designator_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_missing_physical_value",
            "packet": missing_value_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_physical_value_field",
            "packet": invalid_physical_value_field_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_physical_pin_count_mismatch",
            "packet": pin_count_mismatch_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_prefix_kind_mismatch",
            "packet": prefix_kind_mismatch_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_duplicate_pin_net",
            "packet": duplicate_pin_net_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_net_pin_mismatch",
            "packet": net_pin_mismatch_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_duplicate_net_component_pin_refs",
            "packet": duplicate_net_component_pin_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_duplicate_net_names",
            "packet": duplicate_net_name_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_net_count_mismatch",
            "packet": net_count_mismatch_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_net_connected_count_type_mismatch",
            "packet": net_connected_count_type_mismatch_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_summary_count_type_mismatch",
            "packet": count_type_mismatch_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_component_node",
            "packet": invalid_component_node_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_net_component_pin",
            "packet": invalid_net_component_pin_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_component_name",
            "packet": invalid_component_name_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_node_token",
            "packet": invalid_node_token_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_net_role",
            "packet": invalid_net_role_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_component_eda_role",
            "packet": invalid_component_eda_role_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_component_status_role_mismatch",
            "packet": component_status_role_mismatch_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_component_handoff_note",
            "packet": invalid_component_handoff_note_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_component_scalar_fields",
            "packet": invalid_component_scalar_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_component_source_line",
            "packet": invalid_component_source_line_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_mismatched_component_source_line",
            "packet": mismatched_component_source_line_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_mismatched_component_source_nodes",
            "packet": mismatched_component_source_nodes_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_mismatched_component_source_value",
            "packet": mismatched_component_source_value_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_top_level_text_entries",
            "packet": invalid_top_level_text_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_missing_nonphysical_blockers",
            "packet": missing_nonphysical_blockers_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_false_ok_flag",
            "packet": false_ok_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_external_interface_node_entry",
            "packet": invalid_external_interface_entry_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_duplicate_external_interface_node_entry",
            "packet": duplicate_external_interface_node_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_external_interface_count_mismatch",
            "packet": external_interface_count_mismatch_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_simulation_directives_shape",
            "packet": invalid_simulation_directives_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_operation_blocks_shape",
            "packet": invalid_operation_blocks_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_unknown_operation_block_component",
            "packet": unknown_operation_block_component_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_unknown_operation_block_node",
            "packet": unknown_operation_block_node_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_incomplete_operation_block_component_nodes",
            "packet": incomplete_operation_block_component_node_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_operation_block_list_fields",
            "packet": invalid_operation_block_list_fields_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_operation_block_scalar_fields",
            "packet": invalid_operation_block_scalar_fields_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_duplicate_operation_block_ids",
            "packet": duplicate_operation_block_id_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_external_interface_mapping_flag",
            "packet": invalid_external_interface_mapping_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_non_boolean_readiness_flag",
            "packet": invalid_top_level_boolean_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_false_schematic_ready_flag",
            "packet": false_schematic_ready_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_top_level_string_fields",
            "packet": invalid_top_level_string_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_unknown_source_layer",
            "packet": unknown_source_layer_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_unknown_eda_target_note",
            "packet": unknown_eda_target_note_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_operation_metadata_fields",
            "packet": invalid_operation_metadata_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_free_text_recognized_topology",
            "packet": invalid_recognized_topology_token_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_unknown_primary_output_node",
            "packet": unknown_primary_output_node_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_invalid_review_packet_gate",
            "packet": invalid_review_packet_gate_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_unknown_review_packet_gate_status",
            "packet": invalid_review_packet_gate_status_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_inconsistent_review_packet_gate_state",
            "packet": inconsistent_review_packet_gate_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_missing_review_packet_gate_blocked_status",
            "packet": missing_review_packet_gate_blocked_status_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
        {
            "name": "eda_handoff_contract_rejects_ready_review_packet_gate_blocked_status",
            "packet": review_packet_gate_ready_blocked_status_packet,
            "expected_contract_ok": False,
            "expected_status": "invalid_contract",
        },
    ][:max(1, min(int(max_cases), 61))]
    results: list[dict[str, Any]] = []
    for spec in specs:
        packet = spec["packet"]
        text = json.dumps(packet) if isinstance(packet, dict) else str(packet)
        validation = json.loads(circuit_validate_eda_handoff_packet(text))
        ok = (
            bool(validation.get("contract_ok")) == bool(spec["expected_contract_ok"])
            and validation.get("status") == spec["expected_status"]
        )
        results.append({
            "name": spec["name"],
            "ok": ok,
            "expected_contract_ok": spec["expected_contract_ok"],
            "actual_contract_ok": validation.get("contract_ok"),
            "expected_status": spec["expected_status"],
            "actual_status": validation.get("status"),
            "missing_fields": validation.get("missing_fields", []),
            "warnings": validation.get("warnings", []),
        })
    failed = [row for row in results if not row["ok"]]
    report = {
        "ok": not failed,
        "case_count": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": results,
        "next_training_focus": (
            ["Attach EDA handoff packet validation before any target-EDA bridge consumes the packet."]
            if not failed else
            ["Repair EDA handoff contract validation so malformed packets cannot pass downstream."]
        ),
    }
    _save_drill_report(report, save_dir, 'eda_handoff_packet_contract_drill')
    return json.dumps(report, ensure_ascii=False, indent=2)


def _operation_review_packet_blocks(
    block_reading: dict[str, Any],
    probe: dict[str, Any],
) -> list[dict[str, Any]]:
    coverage_by_id = {
        str(row.get("id", "") or ""): row
        for row in probe.get("block_probe_coverage", [])
        if isinstance(row, dict)
    }
    packet_blocks: list[dict[str, Any]] = []
    for block in block_reading.get("operation_blocks", []):
        if not isinstance(block, dict):
            continue
        block_id = str(block.get("id", "") or "")
        coverage = coverage_by_id.get(block_id, {})
        packet_blocks.append({
            "id": block_id,
            "label": block.get("label", ""),
            "function": block.get("function", ""),
            "components": block.get("components", []),
            "nodes": block.get("nodes", []),
            "interfaces": block.get("interfaces", {}),
            "required_traces": coverage.get("required_traces", []),
            "present_required_traces": coverage.get("present_required_traces", []),
            "missing_required_traces": coverage.get("missing_required_traces", []),
            "evidence": block.get("evidence", []),
        })
    return packet_blocks


def _operation_review_required_prior_art_features(block_reading: dict[str, Any]) -> list[str]:
    blocks = [
        block for block in block_reading.get("operation_blocks", [])
        if isinstance(block, dict)
    ]
    block_ids = {str(block.get("id", "") or "") for block in blocks}
    component_kinds = {
        str(component.get("kind", "") or "")
        for component in block_reading.get("components", [])
        if isinstance(component, dict)
    }
    features: list[str] = []

    def add(feature: str) -> None:
        if feature and feature not in features:
            features.append(feature)

    if "current_source" in component_kinds:
        add("current source")
    if "voltage_source" in component_kinds and "bias_reference" in block_ids:
        add("bias reference")
    if "energy_storage" in block_ids:
        add("storage node")
    if "protection_rectification" in block_ids:
        if "bias_reference" in block_ids:
            add("biased clamp")
        else:
            add("nonlinear clamp or rectification path")
    if "feedback" in block_ids:
        add("feedback path")
    if "control_drive" in block_ids:
        add("control drive")
    if "active_core" in block_ids:
        add("active core")
    if "current_mirror_core" in block_ids:
        add("current mirror")
    if "active_load" in block_ids:
        add("active load")
    return features[:8]


def _operation_review_prior_art_feature_gate(
    prior_art_summary: str,
    required_features: list[str],
) -> dict[str, Any]:
    if not prior_art_summary.strip():
        return {
            "ok": False,
            "status": "missing",
            "required_features": required_features,
            "missing_required_features": required_features,
            "validation": {},
        }
    data = _json_or_text_summary(prior_art_summary.strip())
    validation = _validate_prior_art_summary_contract(data, required_features)
    missing_required = [
        warning.rsplit(": ", 1)[-1]
        for warning in validation.get("warnings", [])
        if str(warning).startswith("required feature missing from feature_chart:")
    ]
    return {
        "ok": bool(validation.get("ok")),
        "status": validation.get("status", "invalid_contract"),
        "required_features": required_features,
        "missing_required_features": missing_required,
        "validation": validation,
    }


def _eda_handoff_component_row(component: Component) -> dict[str, Any]:
    status = "physical_candidate"
    role = "physical_component_candidate"
    notes: list[str] = []
    prefix = component.prefix.upper()
    if component.kind in {"voltage_source", "current_source"}:
        status = "simulation_only_or_fixture"
        role = "source_or_fixture"
        notes.append(
            "Map to a connector, battery holder, supply rail, current-source IC, "
            "or test fixture before PCB layout."
        )
    elif component.kind in {"vcvs", "vccs", "cccs", "ccvs", "behavioral_source"} or prefix in {"E", "G", "F", "H", "B"}:
        status = "simulation_only_or_placeholder"
        role = "dependent_or_behavioral_source"
        notes.append(
            "Replace the ideal dependent or behavioral source with a real IC, "
            "subcircuit implementation, or fixture before PCB layout."
        )
    elif component.kind in {"voltage_controlled_switch", "current_controlled_switch"} or prefix in {"S", "W"}:
        status = "simulation_only_or_placeholder"
        role = "ideal_switch_model"
        notes.append(
            "Replace the ideal switch model with a MOSFET, analog switch, relay, "
            "or IC and assign real pins and footprints."
        )
    elif component.kind == "subcircuit":
        status = "implementation_placeholder"
        role = "subcircuit_or_ic_symbol"
        notes.append("Map subcircuit pins to a real symbol/footprint or expand into physical parts.")
    elif component.kind == "magnetic_coupling":
        status = "implementation_placeholder"
        role = "coupled_inductor_or_transformer_relation"
        notes.append("Map coupling statements to a coupled-inductor or transformer part and winding pinout.")
    elif component.kind in {"resistor", "capacitor", "inductor", "diode", "bjt", "mosfet", "jfet"}:
        status = "physical_candidate"
        role = "physical_component_candidate"
        notes.append("Assign footprint, tolerance/rating, manufacturer part, and orientation/pin mapping.")
    else:
        status = "implementation_placeholder"
        role = "unclassified_component"
        notes.append("Review this LTspice model before schematic/PCB handoff.")
    return {
        "name": component.name,
        "kind": component.kind,
        "prefix": component.prefix,
        "nodes": list(component.nodes),
        "value": component.value,
        "implementation_status": status,
        "eda_role": role,
        "handoff_notes": notes,
        "source_line": component.line,
    }


def _eda_handoff_net_rows(
    components: list[Component],
    external_interface_nodes: set[str] | None = None,
) -> list[dict[str, Any]]:
    external_interface_nodes = external_interface_nodes or set()
    rows: list[dict[str, Any]] = []
    for node, members in sorted(_node_map(components).items()):
        if _is_ground(node):
            role = "reference"
        elif node in external_interface_nodes:
            role = "external_interface"
        elif len(members) <= 1:
            role = "dangling_or_probe_only"
        else:
            role = "connected_net"
        row = {
            "name": node,
            "role": role,
            "component_pins": members,
            "connected_component_count": len(members),
        }
        if role == "external_interface":
            row["interface_mapping_required"] = True
            row["handoff_note"] = "Map this node to an explicit connector, testpoint, load, or external interface."
        rows.append(row)
    return rows


def _eda_handoff_followups(
    component_rows: list[dict[str, Any]],
    directives: list[str],
    review_packet: Any,
    external_interface_nodes: set[str] | None = None,
) -> list[str]:
    external_interface_nodes = external_interface_nodes or set()
    followups = [
        "Assign schematic symbols, footprints, ratings, tolerances, and part numbers for all physical candidates.",
        "Run ERC/DRC and library-pin checks in the chosen EDA tool before layout release.",
    ]
    simulation_only = [
        str(row.get("name", ""))
        for row in component_rows
        if row.get("implementation_status") != "physical_candidate"
    ]
    if simulation_only:
        followups.append(
            "Replace or map simulation-only/placeholder elements before PCB layout: "
            + ", ".join(name for name in simulation_only if name)
            + "."
        )
    if directives:
        followups.append("Translate simulation directives into documentation/test setup, not PCB parts.")
    if external_interface_nodes:
        followups.append(
            "Map external interface nodes to connectors, testpoints, loads, or harness pins: "
            + ", ".join(sorted(external_interface_nodes))
            + "."
        )
    if not (isinstance(review_packet, dict) and review_packet.get("ready_for_human_review")):
        followups.append(
            "Attach an operation review packet when this handoff is used for invention or operating-mode review."
        )
    return followups


def _validate_eda_handoff_packet_contract(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {
            "ok": False,
            "contract_ok": False,
            "status": "invalid_contract",
            "missing_fields": ["json_object"],
            "warnings": ["eda_handoff_packet must be a JSON object"],
        }
    missing: list[str] = []
    warnings: list[str] = []
    required_fields = [
        "ok",
        "schematic_handoff_ready",
        "pcb_layout_ready",
        "pcb_layout_blockers",
        "source_layer",
        "eda_target_note",
        "component_count",
        "physical_candidate_count",
        "simulation_only_or_placeholder_count",
        "net_count",
        "blocker_count",
        "followup_count",
        "review_packet_gate",
        "recognized_topology",
        "primary_output_node",
        "components",
        "nets",
        "simulation_directives",
        "operation_blocks",
        "followups",
    ]
    for field in required_fields:
        if field not in data:
            missing.append(field)
    components = data.get("components", [])
    nets = data.get("nets", [])
    blockers = data.get("pcb_layout_blockers", [])
    followups = data.get("followups", [])
    simulation_directives = data.get("simulation_directives", [])
    operation_blocks = data.get("operation_blocks", [])
    declared_external_interfaces = data.get("external_interface_nodes", [])
    if not isinstance(components, list) or not components:
        missing.append("components[]")
        components = []
    if not isinstance(nets, list):
        missing.append("nets[]")
        nets = []
    if not isinstance(blockers, list):
        missing.append("pcb_layout_blockers[]")
        blockers = []
    if not isinstance(followups, list):
        missing.append("followups[]")
        followups = []
    invalid_simulation_directives: list[dict[str, Any]] = []
    if not isinstance(simulation_directives, list):
        invalid_simulation_directives.append({
            "index": None,
            "actual_type": type(simulation_directives).__name__,
            "actual_value": simulation_directives,
            "expected": "list",
        })
        simulation_directives = []
    else:
        for item_index, directive in enumerate(simulation_directives):
            if type(directive) is not str or not directive.strip() or not directive.strip().startswith("."):
                invalid_simulation_directives.append({
                    "index": item_index,
                    "actual_type": type(directive).__name__,
                    "actual_value": directive,
                    "expected": "non-empty .directive string",
                })
    invalid_operation_blocks: list[dict[str, Any]] = []
    first_operation_block_id_indexes: dict[str, int] = {}
    duplicate_operation_block_ids: list[dict[str, Any]] = []
    operation_block_component_refs: list[dict[str, Any]] = []
    operation_block_node_refs: list[dict[str, Any]] = []
    operation_block_node_sets: dict[int, set[str]] = {}
    if not isinstance(operation_blocks, list):
        invalid_operation_blocks.append({
            "index": None,
            "actual_type": type(operation_blocks).__name__,
            "actual_value": operation_blocks,
            "expected": "list",
        })
        operation_blocks = []
    else:
        for item_index, block in enumerate(operation_blocks):
            if not isinstance(block, dict):
                invalid_operation_blocks.append({
                    "index": item_index,
                    "actual_type": type(block).__name__,
                    "actual_value": block,
                    "expected": "object",
                })
                continue
            for field in ["id", "label"]:
                value = block.get(field)
                if type(value) is not str or not value.strip():
                    invalid_operation_blocks.append({
                        "index": item_index,
                        "field": field,
                        "actual_type": type(value).__name__,
                        "actual_value": value,
                        "expected": "non-empty string",
                    })
            block_id = block.get("id")
            if type(block_id) is str and block_id.strip():
                normalized_block_id = block_id.strip()
                if normalized_block_id in first_operation_block_id_indexes:
                    duplicate_operation_block_ids.append({
                        "id": normalized_block_id,
                        "first_index": first_operation_block_id_indexes[normalized_block_id],
                        "duplicate_index": item_index,
                    })
                else:
                    first_operation_block_id_indexes[normalized_block_id] = item_index
            for field in ["components", "nodes"]:
                values = block.get(field, [])
                if not isinstance(values, list):
                    invalid_operation_blocks.append({
                        "index": item_index,
                        "field": field,
                        "actual_type": type(values).__name__,
                        "actual_value": values,
                        "expected": "list of non-empty strings",
                    })
                    continue
                for value_index, value in enumerate(values):
                    if type(value) is not str or not value.strip():
                        invalid_operation_blocks.append({
                            "index": item_index,
                            "field": field,
                            "value_index": value_index,
                            "actual_type": type(value).__name__,
                            "actual_value": value,
                            "expected": "non-empty string",
                        })
                    elif field == "components":
                        operation_block_component_refs.append({
                            "block_index": item_index,
                            "block_id": block_id if type(block_id) is str else "",
                            "component": value.strip(),
                        })
                    elif field == "nodes":
                        operation_block_node_sets.setdefault(item_index, set()).add(value.strip())
                        operation_block_node_refs.append({
                            "block_index": item_index,
                            "block_id": block_id if type(block_id) is str else "",
                            "node": value.strip(),
                        })
    invalid_top_level_string_fields: list[dict[str, Any]] = []
    allowed_source_layers = {
        "LTspice netlist -> operation blocks -> generic EDA handoff",
    }
    allowed_eda_target_notes = {
        "EDA-neutral packet; verify importer/library behavior in the chosen schematic or PCB tool.",
    }
    for field_name, allow_empty in [
        ("source_layer", False),
        ("eda_target_note", False),
        ("recognized_topology", False),
        ("primary_output_node", True),
    ]:
        if field_name not in data:
            continue
        field_value = data.get(field_name)
        if type(field_value) is not str or (not allow_empty and not field_value.strip()):
            invalid_top_level_string_fields.append({
                "field": field_name,
                "actual_type": type(field_value).__name__,
                "actual_value": field_value,
                "expected": "string" if allow_empty else "non-empty string",
            })
            continue
        if field_name == "source_layer" and field_value not in allowed_source_layers:
            invalid_top_level_string_fields.append({
                "field": field_name,
                "actual_type": type(field_value).__name__,
                "actual_value": field_value,
                "expected": "known source layer",
                "allowed_values": sorted(allowed_source_layers),
            })
        elif field_name == "eda_target_note" and field_value not in allowed_eda_target_notes:
            invalid_top_level_string_fields.append({
                "field": field_name,
                "actual_type": type(field_value).__name__,
                "actual_value": field_value,
                "expected": "known EDA target note",
                "allowed_values": sorted(allowed_eda_target_notes),
            })
        elif field_name == "recognized_topology" and not re.match(r"^\S+$", field_value.strip()):
            invalid_top_level_string_fields.append({
                "field": field_name,
                "actual_type": type(field_value).__name__,
                "actual_value": field_value,
                "expected": "whitespace-free topology token",
            })
    invalid_review_packet_gate_fields: list[dict[str, Any]] = []
    allowed_review_packet_gate_statuses = {
        "",
        "ready_for_human_review",
        "prior_art_feature_chart_incomplete",
        "interaction_filter_failed",
        "blocked_by_triage",
    }
    if "review_packet_gate" in data:
        review_packet_gate = data.get("review_packet_gate")
        if not isinstance(review_packet_gate, dict):
            invalid_review_packet_gate_fields.append({
                "field": "review_packet_gate",
                "actual_type": type(review_packet_gate).__name__,
                "actual_value": review_packet_gate,
                "expected": "object",
            })
        else:
            for field_name in ["provided", "ready_for_human_review"]:
                field_value = review_packet_gate.get(field_name)
                if type(field_value) is not bool:
                    invalid_review_packet_gate_fields.append({
                        "field": f"review_packet_gate.{field_name}",
                        "actual_type": type(field_value).__name__ if field_name in review_packet_gate else "missing",
                        "actual_value": field_value,
                        "expected": "JSON boolean",
                    })
            field_value = review_packet_gate.get("status")
            if type(field_value) is not str:
                invalid_review_packet_gate_fields.append({
                    "field": "review_packet_gate.status",
                    "actual_type": type(field_value).__name__ if "status" in review_packet_gate else "missing",
                    "actual_value": field_value,
                    "expected": "string",
                })
            elif field_value not in allowed_review_packet_gate_statuses:
                invalid_review_packet_gate_fields.append({
                    "field": "review_packet_gate.status",
                    "actual_type": type(field_value).__name__,
                    "actual_value": field_value,
                    "expected": "known operation review packet status",
                    "allowed_values": sorted(allowed_review_packet_gate_statuses),
                })
            provided_value = review_packet_gate.get("provided")
            ready_value = review_packet_gate.get("ready_for_human_review")
            status_value = review_packet_gate.get("status")
            if (
                type(provided_value) is bool
                and type(ready_value) is bool
                and type(status_value) is str
                and status_value in allowed_review_packet_gate_statuses
            ):
                if not provided_value and (ready_value or status_value):
                    invalid_review_packet_gate_fields.append({
                        "field": "review_packet_gate",
                        "actual_value": {
                            "provided": provided_value,
                            "ready_for_human_review": ready_value,
                            "status": status_value,
                        },
                        "expected": "provided=false requires ready_for_human_review=false and empty status",
                    })
                elif provided_value and ready_value and status_value != "ready_for_human_review":
                    invalid_review_packet_gate_fields.append({
                        "field": "review_packet_gate.status",
                        "actual_value": status_value,
                        "expected": "ready_for_human_review when ready_for_human_review=true",
                    })
                elif provided_value and not ready_value and status_value == "ready_for_human_review":
                    invalid_review_packet_gate_fields.append({
                        "field": "review_packet_gate.status",
                        "actual_value": status_value,
                        "expected": "blocked review status when ready_for_human_review=false",
                    })
                elif provided_value and not ready_value and not status_value:
                    invalid_review_packet_gate_fields.append({
                        "field": "review_packet_gate.status",
                        "actual_value": status_value,
                        "expected": "blocked review status when a review packet is provided but not ready",
                    })
    invalid_top_level_text_entries: list[dict[str, Any]] = []
    for field_name, values in [
        ("pcb_layout_blockers", blockers),
        ("followups", followups),
    ]:
        if not isinstance(values, list):
            continue
        for item_index, item in enumerate(values):
            if type(item) is not str or not item.strip():
                invalid_top_level_text_entries.append({
                    "field": field_name,
                    "index": item_index,
                    "actual_type": type(item).__name__,
                    "actual_value": item,
                })
    boolean_type_mismatches: list[dict[str, Any]] = []
    for field_name in ["ok", "schematic_handoff_ready", "pcb_layout_ready"]:
        if field_name in data and type(data.get(field_name)) is not bool:
            boolean_type_mismatches.append({
                "field": field_name,
                "actual_type": type(data.get(field_name)).__name__,
                "actual_value": data.get(field_name),
            })
    if declared_external_interfaces is None:
        declared_external_interfaces = []
    if not isinstance(declared_external_interfaces, list):
        warnings.append("external_interface_nodes should be a list when present")
        declared_external_interfaces = []

    node_net_token_pattern = re.compile(r"^\S+$")
    declared_external_interface_names: list[str] = []
    first_external_interface_indexes: dict[str, int] = {}
    invalid_external_interface_nodes: list[dict[str, Any]] = []
    duplicate_external_interface_nodes: list[dict[str, Any]] = []
    for item_index, node in enumerate(declared_external_interfaces):
        if type(node) is not str:
            invalid_external_interface_nodes.append({
                "index": item_index,
                "actual_type": type(node).__name__,
                "actual_value": node,
            })
            continue
        node_name = node.strip()
        if not node_name or not node_net_token_pattern.match(node_name):
            invalid_external_interface_nodes.append({
                "index": item_index,
                "actual_type": "str",
                "actual_value": node,
            })
            continue
        if node_name in first_external_interface_indexes:
            duplicate_external_interface_nodes.append({
                "name": node_name,
                "first_index": first_external_interface_indexes[node_name],
                "duplicate_index": item_index,
            })
        else:
            first_external_interface_indexes[node_name] = item_index
        declared_external_interface_names.append(node_name)
    allowed_net_roles = {
        "reference",
        "connected_net",
        "dangling_or_probe_only",
        "external_interface",
    }
    dangling_nets: list[str] = []
    external_interface_nets: list[str] = []
    net_names: set[str] = set()
    first_net_name_indexes: dict[str, int] = {}
    observed_pin_refs_by_net: dict[str, set[str]] = {}
    invalid_net_names: list[dict[str, Any]] = []
    duplicate_net_names: list[dict[str, Any]] = []
    invalid_net_roles: list[dict[str, Any]] = []
    invalid_net_component_pins: list[dict[str, Any]] = []
    duplicate_net_component_pins: list[dict[str, Any]] = []
    invalid_net_connected_component_counts: list[dict[str, Any]] = []
    invalid_external_interface_mapping_flags: list[dict[str, Any]] = []
    for index, row in enumerate(nets):
        if not isinstance(row, dict):
            warnings.append(f"nets[{index}] is not an object")
            continue
        raw_net_name = row.get("name", "")
        net_name = raw_net_name.strip() if type(raw_net_name) is str else str(raw_net_name)
        if type(raw_net_name) is not str or not net_name or not node_net_token_pattern.match(net_name):
            invalid_net_names.append({
                "index": index,
                "actual_type": type(raw_net_name).__name__,
                "actual_value": raw_net_name,
            })
        if net_name:
            if net_name in net_names:
                duplicate_net_names.append({
                    "name": net_name,
                    "first_index": first_net_name_indexes.get(net_name),
                    "duplicate_index": index,
                })
            else:
                first_net_name_indexes[net_name] = index
            net_names.add(net_name)
        for field in ["name", "role", "component_pins", "connected_component_count"]:
            if field not in row:
                warnings.append(f"nets[{index}] should include {field}")
        raw_role = row.get("role", "")
        role = raw_role.strip() if type(raw_role) is str else str(raw_role)
        if type(raw_role) is not str or role not in allowed_net_roles:
            invalid_net_roles.append({
                "net": net_name or f"nets[{index}]",
                "actual_type": type(raw_role).__name__,
                "actual_value": raw_role,
            })
        pins = row.get("component_pins", [])
        if not isinstance(pins, list):
            warnings.append(f"nets[{index}] component_pins should be a list")
            pins = []
        if net_name:
            observed_pins: set[str] = set()
            for pin_index, pin in enumerate(pins):
                if type(pin) is not str:
                    invalid_net_component_pins.append({
                        "net": net_name,
                        "index": pin_index,
                        "actual_type": type(pin).__name__,
                        "actual_value": pin,
                    })
                    continue
                pin_ref = pin.strip()
                if not pin_ref or not re.match(r"^[^:\s]+:[1-9]\d*$", pin_ref):
                    invalid_net_component_pins.append({
                        "net": net_name,
                        "index": pin_index,
                        "actual_type": "str",
                        "actual_value": pin,
                    })
                    continue
                if pin_ref in observed_pins:
                    duplicate_net_component_pins.append({
                        "net": net_name,
                        "index": pin_index,
                        "pin_ref": pin_ref,
                    })
                observed_pins.add(pin_ref)
            observed_pin_refs_by_net[net_name] = observed_pins
        raw_connected_count = row.get("connected_component_count")
        if type(raw_connected_count) is not int:
            invalid_net_connected_component_counts.append({
                "net": net_name or f"nets[{index}]",
                "actual_type": type(raw_connected_count).__name__,
                "actual_value": raw_connected_count,
                "expected": len(pins),
            })
        elif raw_connected_count != len(pins):
            invalid_net_connected_component_counts.append({
                "net": net_name or f"nets[{index}]",
                "actual_type": "int",
                "actual_value": raw_connected_count,
                "expected": len(pins),
            })
        if role == "dangling_or_probe_only":
            dangling_nets.append(str(row.get("name", "")))
        if role == "external_interface":
            external_interface_nets.append(net_name)
            if len(pins) < 1:
                warnings.append(f"nets[{index}] external_interface should include at least one component pin")
            raw_mapping_required = row.get("interface_mapping_required")
            if type(raw_mapping_required) is not bool or raw_mapping_required is not True:
                invalid_external_interface_mapping_flags.append({
                    "net": net_name or f"nets[{index}]",
                    "actual_type": type(raw_mapping_required).__name__,
                    "actual_value": raw_mapping_required,
                })
    unknown_external_interfaces = [
        node
        for node in declared_external_interface_names
        if node not in net_names
    ]
    for node in unknown_external_interfaces:
        warnings.append(f"external_interface_nodes entry does not match any net: {node}")
    external_interface_role_names = {node for node in external_interface_nets if node}
    for node_name in declared_external_interface_names:
        if node_name in net_names and node_name not in external_interface_role_names:
            warnings.append(f"external_interface_nodes entry was not emitted as external_interface: {node_name}")
    primary_output_node = data.get("primary_output_node")
    if type(primary_output_node) is str and primary_output_node.strip():
        normalized_primary_output_node = primary_output_node.strip()
        if normalized_primary_output_node not in net_names:
            warnings.append(f"primary_output_node should match a net name: {normalized_primary_output_node}")

    allowed_statuses = {
        "physical_candidate",
        "simulation_only_or_fixture",
        "simulation_only_or_placeholder",
        "implementation_placeholder",
    }
    allowed_component_eda_roles = {
        "physical_component_candidate",
        "source_or_fixture",
        "dependent_or_behavioral_source",
        "ideal_switch_model",
        "subcircuit_or_ic_symbol",
        "coupled_inductor_or_transformer_relation",
        "unclassified_component",
    }
    expected_eda_roles_by_status = {
        "physical_candidate": {"physical_component_candidate"},
        "simulation_only_or_fixture": {"source_or_fixture"},
        "simulation_only_or_placeholder": {
            "dependent_or_behavioral_source",
            "ideal_switch_model",
        },
        "implementation_placeholder": {
            "subcircuit_or_ic_symbol",
            "coupled_inductor_or_transformer_relation",
            "unclassified_component",
        },
    }
    physical_count = 0
    nonphysical_count = 0
    component_reference_pattern = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
    component_names: list[str] = []
    invalid_component_names: list[dict[str, Any]] = []
    invalid_component_eda_roles: list[dict[str, Any]] = []
    invalid_component_scalar_fields: list[dict[str, Any]] = []
    invalid_component_source_lines: list[dict[str, Any]] = []
    component_source_line_name_mismatches: list[dict[str, Any]] = []
    component_source_line_node_mismatches: list[dict[str, Any]] = []
    component_source_line_value_mismatches: list[dict[str, Any]] = []
    component_status_role_mismatches: list[dict[str, Any]] = []
    invalid_component_handoff_notes: list[dict[str, Any]] = []
    invalid_physical_value_fields: list[dict[str, Any]] = []
    missing_physical_values: list[str] = []
    pin_count_mismatches: list[dict[str, Any]] = []
    prefix_kind_mismatches: list[dict[str, Any]] = []
    duplicate_pin_nets: list[dict[str, Any]] = []
    count_type_mismatches: list[dict[str, Any]] = []
    invalid_component_nodes: list[dict[str, Any]] = []
    component_nodes_by_name: dict[str, list[str]] = {}
    expected_pin_refs_by_net: dict[str, set[str]] = {}
    physical_disallowed_kinds = {
        "voltage_source",
        "current_source",
        "vcvs",
        "vccs",
        "cccs",
        "ccvs",
        "behavioral_source",
        "voltage_controlled_switch",
        "current_controlled_switch",
        "subcircuit",
        "magnetic_coupling",
    }
    physical_value_required_kinds = {
        "resistor",
        "capacitor",
        "inductor",
        "diode",
        "bjt",
        "mosfet",
        "jfet",
    }
    expected_pin_counts = {
        "resistor": 2,
        "capacitor": 2,
        "inductor": 2,
        "diode": 2,
        "bjt": 3,
        "jfet": 3,
        "mosfet": 4,
    }
    expected_prefix_by_kind = {
        "resistor": "R",
        "capacitor": "C",
        "inductor": "L",
        "diode": "D",
        "bjt": "Q",
        "jfet": "J",
        "mosfet": "M",
        "voltage_source": "V",
        "current_source": "I",
        "vcvs": "E",
        "vccs": "G",
        "cccs": "F",
        "ccvs": "H",
        "behavioral_source": "B",
        "voltage_controlled_switch": "S",
        "current_controlled_switch": "W",
        "subcircuit": "X",
        "magnetic_coupling": "K",
    }
    for index, row in enumerate(components):
        if not isinstance(row, dict):
            warnings.append(f"components[{index}] is not an object")
            continue
        for field in ["name", "prefix", "kind", "nodes", "implementation_status", "eda_role", "handoff_notes", "source_line"]:
            if field not in row:
                warnings.append(f"components[{index}] should include {field}")
        raw_name = row.get("name", "")
        name = raw_name.strip() if type(raw_name) is str else str(raw_name)
        raw_kind = row.get("kind", "")
        kind = raw_kind.strip() if type(raw_kind) is str else ""
        raw_prefix = row.get("prefix", "")
        prefix = raw_prefix.strip() if type(raw_prefix) is str else ""
        raw_status = row.get("implementation_status", "")
        status = raw_status.strip() if type(raw_status) is str else ""
        for field_name, actual_value in [
            ("prefix", raw_prefix),
            ("kind", raw_kind),
            ("implementation_status", raw_status),
        ]:
            if field_name in row and (type(actual_value) is not str or not actual_value.strip()):
                invalid_component_scalar_fields.append({
                    "name": name or f"components[{index}]",
                    "field": field_name,
                    "actual_type": type(actual_value).__name__,
                    "actual_value": actual_value,
                })
        if type(raw_name) is not str or not name or not component_reference_pattern.match(name):
            invalid_component_names.append({
                "index": index,
                "actual_type": type(raw_name).__name__,
                "actual_value": raw_name,
            })
        raw_source_line = row.get("source_line")
        if type(raw_source_line) is not str or not raw_source_line.strip():
            invalid_component_source_lines.append({
                "name": name or f"components[{index}]",
                "actual_type": type(raw_source_line).__name__ if "source_line" in row else "missing",
                "actual_value": raw_source_line,
            })
        elif name:
            source_line_tokens = raw_source_line.strip().split()
            source_line_first_token = source_line_tokens[0]
            if source_line_first_token != name:
                component_source_line_name_mismatches.append({
                    "name": name,
                    "source_line_first_token": source_line_first_token,
                })
            else:
                raw_nodes = row.get("nodes", [])
                if isinstance(raw_nodes, list):
                    normalized_nodes = [
                        node.strip()
                        for node in raw_nodes
                        if isinstance(node, str) and node.strip()
                    ]
                    source_line_nodes = source_line_tokens[1:1 + len(normalized_nodes)]
                    if normalized_nodes and source_line_nodes != normalized_nodes:
                        component_source_line_node_mismatches.append({
                            "name": name,
                            "expected_nodes": normalized_nodes,
                            "source_line_nodes": source_line_nodes,
                        })
                    else:
                        raw_value_for_source_line = row.get("value", "")
                        if type(raw_value_for_source_line) is str and raw_value_for_source_line.strip():
                            value_tokens = raw_value_for_source_line.strip().split()
                            source_line_value_tokens = source_line_tokens[1 + len(normalized_nodes):]
                            if source_line_value_tokens[:len(value_tokens)] != value_tokens:
                                component_source_line_value_mismatches.append({
                                    "name": name,
                                    "expected_value_tokens": value_tokens,
                                    "source_line_value_tokens": source_line_value_tokens,
                                })
        if name:
            component_names.append(name)
        expected_prefix = expected_prefix_by_kind.get(kind)
        if expected_prefix and (prefix.upper() != expected_prefix or not name.upper().startswith(expected_prefix)):
            prefix_kind_mismatches.append({
                "name": name or f"components[{index}]",
                "kind": kind,
                "expected_prefix": expected_prefix,
                "actual_prefix": prefix,
            })
        if status not in allowed_statuses:
            warnings.append(f"components[{index}] has unknown implementation_status: {status}")
        raw_eda_role = row.get("eda_role", "")
        eda_role = raw_eda_role.strip() if type(raw_eda_role) is str else str(raw_eda_role)
        if type(raw_eda_role) is not str or eda_role not in allowed_component_eda_roles:
            invalid_component_eda_roles.append({
                "name": name or f"components[{index}]",
                "actual_type": type(raw_eda_role).__name__,
                "actual_value": raw_eda_role,
            })
        else:
            expected_roles = expected_eda_roles_by_status.get(status, set())
            if expected_roles and eda_role not in expected_roles:
                component_status_role_mismatches.append({
                    "name": name or f"components[{index}]",
                    "implementation_status": status,
                    "eda_role": eda_role,
                    "expected_eda_roles": sorted(expected_roles),
                })
        if status == "physical_candidate":
            physical_count += 1
            if kind in physical_disallowed_kinds:
                warnings.append(
                    f"components[{index}] {row.get('name', '')} is a LTspice-only kind but marked physical_candidate"
                )
            if kind in physical_value_required_kinds:
                raw_value = row.get("value", "")
                if type(raw_value) is not str:
                    invalid_physical_value_fields.append({
                        "name": name or f"components[{index}]",
                        "kind": kind,
                        "field": "value",
                        "actual_type": type(raw_value).__name__,
                        "actual_value": raw_value,
                    })
                elif not raw_value.strip():
                    missing_physical_values.append(name or f"components[{index}]")
        else:
            nonphysical_count += 1
        nodes = row.get("nodes", [])
        if not isinstance(nodes, list) or len(nodes) < 2:
            warnings.append(f"components[{index}] should include at least two nodes")
        if isinstance(nodes, list):
            if name:
                component_nodes_by_name[name] = [
                    node.strip()
                    for node in nodes
                    if type(node) is str and node.strip()
                ]
            invalid_nodes: list[dict[str, Any]] = []
            for pin_index, node in enumerate(nodes, start=1):
                if type(node) is not str:
                    invalid_nodes.append({
                        "pin": pin_index,
                        "actual_type": type(node).__name__,
                        "actual_value": node,
                    })
                elif not node.strip():
                    invalid_nodes.append({
                        "pin": pin_index,
                        "actual_type": "str",
                        "actual_value": node,
                    })
                elif not node_net_token_pattern.match(node.strip()):
                    invalid_nodes.append({
                        "pin": pin_index,
                        "actual_type": "str",
                        "actual_value": node,
                    })
            if invalid_nodes:
                invalid_component_nodes.append({
                    "name": name or f"components[{index}]",
                    "kind": kind,
                    "invalid_nodes": invalid_nodes,
                })
        if isinstance(nodes, list) and name:
            for pin_index, node in enumerate(nodes, start=1):
                node_name = node.strip() if isinstance(node, str) else ""
                if node_name:
                    expected_pin_refs_by_net.setdefault(node_name, set()).add(f"{name}:{pin_index}")
        if status == "physical_candidate" and isinstance(nodes, list):
            normalized_nodes = [node.strip() for node in nodes if isinstance(node, str) and node.strip()]
            repeated_nodes = sorted({
                node
                for node in normalized_nodes
                if normalized_nodes.count(node) > 1
            })
            if repeated_nodes:
                duplicate_pin_nets.append({
                    "name": name or f"components[{index}]",
                    "kind": kind,
                    "duplicate_nets": repeated_nodes,
                })
        expected_pin_count = expected_pin_counts.get(str(row.get("kind", "")))
        if expected_pin_count is not None and isinstance(nodes, list) and len(nodes) != expected_pin_count:
            pin_count_mismatches.append({
                "name": name or f"components[{index}]",
                "kind": str(row.get("kind", "")),
                "expected": expected_pin_count,
                "actual": len(nodes),
            })
        handoff_notes = row.get("handoff_notes", [])
        if not isinstance(handoff_notes, list) or not handoff_notes:
            warnings.append(f"components[{index}] should include handoff_notes[]")
        elif isinstance(handoff_notes, list):
            bad_notes: list[dict[str, Any]] = []
            for note_index, note in enumerate(handoff_notes):
                if type(note) is not str or not note.strip():
                    bad_notes.append({
                        "index": note_index,
                        "actual_type": type(note).__name__,
                        "actual_value": note,
                    })
            if bad_notes:
                invalid_component_handoff_notes.append({
                    "name": name or f"components[{index}]",
                    "invalid_notes": bad_notes,
                })
    duplicate_component_names = sorted({
        name
        for name in component_names
        if component_names.count(name) > 1
    })
    component_name_set = set(component_names)
    unknown_operation_block_component_refs = [
        ref
        for ref in operation_block_component_refs
        if ref["component"] not in component_name_set
    ]
    unknown_operation_block_node_refs = [
        ref
        for ref in operation_block_node_refs
        if ref["node"] not in net_names
    ]
    incomplete_operation_block_component_nodes = []
    for ref in operation_block_component_refs:
        component_nodes = component_nodes_by_name.get(ref["component"], [])
        if not component_nodes:
            continue
        block_nodes = operation_block_node_sets.get(ref["block_index"], set())
        missing_nodes = sorted(node for node in component_nodes if node not in block_nodes)
        if missing_nodes:
            incomplete_operation_block_component_nodes.append({
                "block_index": ref["block_index"],
                "block_id": ref["block_id"],
                "component": ref["component"],
                "missing_nodes": missing_nodes,
            })
    for name in duplicate_component_names:
        warnings.append(f"duplicate component name/reference designator: {name}")
    for item in unknown_operation_block_component_refs:
        warnings.append(
            "operation_blocks component reference must match a component name: "
            f"{item['component']} at operation_blocks[{item['block_index']}]"
        )
    for item in unknown_operation_block_node_refs:
        warnings.append(
            "operation_blocks node reference must match a net name: "
            f"{item['node']} at operation_blocks[{item['block_index']}]"
        )
    for item in incomplete_operation_block_component_nodes:
        warnings.append(
            "operation_blocks nodes must include all nets used by referenced components: "
            f"{item['component']} missing {', '.join(item['missing_nodes'])} at operation_blocks[{item['block_index']}]"
        )
    for item in invalid_component_names:
        warnings.append(
            "component name/reference designator must be an EDA-safe token: "
            f"components[{item['index']}]"
        )
    for item in invalid_component_eda_roles:
        warnings.append(
            "component eda_role must be a known machine-readable role: "
            f"{item['name']}"
        )
    for item in invalid_component_scalar_fields:
        warnings.append(
            "component scalar fields prefix, kind, and implementation_status must be non-empty strings: "
            f"{item['name']} {item['field']}"
        )
    for item in invalid_component_source_lines:
        warnings.append(f"component source_line must be a non-empty string: {item['name']}")
    for item in component_source_line_name_mismatches:
        warnings.append(
            "component source_line first token must match component name/reference designator: "
            f"{item['name']} got {item['source_line_first_token']}"
        )
    for item in component_source_line_node_mismatches:
        warnings.append(
            "component source_line node tokens must match component nodes: "
            f"{item['name']} expected {', '.join(item['expected_nodes'])} got {', '.join(item['source_line_nodes'])}"
        )
    for item in component_source_line_value_mismatches:
        warnings.append(
            "component source_line value/model tokens must match component value/model: "
            f"{item['name']} expected {' '.join(item['expected_value_tokens'])} got {' '.join(item['source_line_value_tokens'])}"
        )
    for item in component_status_role_mismatches:
        warnings.append(
            "component implementation_status and eda_role disagree: "
            f"{item['name']} status {item['implementation_status']} role {item['eda_role']}"
        )
    for item in invalid_component_handoff_notes:
        indices = ", ".join(str(note["index"]) for note in item["invalid_notes"])
        warnings.append(f"component handoff_notes entries must be non-empty strings: {item['name']} note(s) {indices}")
    for name in missing_physical_values:
        warnings.append(f"physical component candidate is missing value/model: {name}")
    for item in invalid_physical_value_fields:
        warnings.append(
            "physical component candidate value/model must be a non-empty string: "
            f"{item['name']}"
        )
    for item in pin_count_mismatches:
        warnings.append(
            "physical component candidate has wrong pin count: "
            f"{item['name']} expected {item['expected']} got {item['actual']}"
        )
    for item in prefix_kind_mismatches:
        warnings.append(
            "component prefix/name does not match kind: "
            f"{item['name']} expected {item['expected_prefix']} for {item['kind']}"
        )
    for item in duplicate_pin_nets:
        warnings.append(
            "physical component candidate has duplicate pin net: "
            f"{item['name']} on {', '.join(item['duplicate_nets'])}"
        )
    for item in invalid_component_nodes:
        pins = ", ".join(str(node["pin"]) for node in item["invalid_nodes"])
        warnings.append(f"component nodes must be non-empty whitespace-free strings: {item['name']} pin(s) {pins}")
    for item in invalid_net_names:
        warnings.append(f"net names must be non-empty whitespace-free strings: nets[{item['index']}]")
    for item in duplicate_net_names:
        warnings.append(
            "net names must be unique in the EDA handoff net table: "
            f"{item['name']} at nets[{item['duplicate_index']}]"
        )
    for item in invalid_net_roles:
        warnings.append(
            "net role must be one of reference, connected_net, dangling_or_probe_only, external_interface: "
            f"{item['net']}"
        )
    for item in invalid_net_component_pins:
        warnings.append(
            "net component_pins entries must be NAME:PIN positive-integer strings: "
            f"{item['net']}[{item['index']}]"
        )
    for item in duplicate_net_component_pins:
        warnings.append(
            "net component_pins entries must not repeat the same pin reference: "
            f"{item['net']} {item['pin_ref']}"
        )
    for item in invalid_net_connected_component_counts:
        warnings.append(
            "net connected_component_count must be an integer matching component_pins length: "
            f"{item['net']}"
        )
    net_pin_mismatches: list[dict[str, Any]] = []
    for net_name in sorted(set(expected_pin_refs_by_net) | set(observed_pin_refs_by_net)):
        expected_refs = expected_pin_refs_by_net.get(net_name, set())
        observed_refs = observed_pin_refs_by_net.get(net_name, set())
        missing_refs = sorted(expected_refs - observed_refs)
        unexpected_refs = sorted(observed_refs - expected_refs)
        if missing_refs or unexpected_refs:
            net_pin_mismatches.append({
                "net": net_name,
                "missing_component_pins": missing_refs,
                "unexpected_component_pins": unexpected_refs,
            })
    for item in net_pin_mismatches:
        parts: list[str] = []
        if item["missing_component_pins"]:
            parts.append("missing " + ", ".join(item["missing_component_pins"]))
        if item["unexpected_component_pins"]:
            parts.append("unexpected " + ", ".join(item["unexpected_component_pins"]))
        warnings.append(
            "net component_pins do not match component nodes for "
            f"{item['net']}: " + "; ".join(parts)
        )
    for item in invalid_top_level_text_entries:
        warnings.append(
            "top-level EDA handoff text entries must be non-empty strings: "
            f"{item['field']}[{item['index']}]"
        )
    for item in invalid_external_interface_nodes:
        warnings.append(
            "external_interface_nodes entries must be non-empty whitespace-free strings: "
            f"external_interface_nodes[{item['index']}]"
        )
    for item in duplicate_external_interface_nodes:
        warnings.append(
            "external_interface_nodes entries must be unique: "
            f"{item['name']} at external_interface_nodes[{item['duplicate_index']}]"
        )
    for item in invalid_external_interface_mapping_flags:
        warnings.append(
            "external_interface interface_mapping_required must be JSON boolean true: "
            f"{item['net']}"
        )
    for item in invalid_simulation_directives:
        suffix = (
            "simulation_directives"
            if item["index"] is None else
            f"simulation_directives[{item['index']}]"
        )
        warnings.append(f"{suffix} must be a non-empty .directive string list")
    for item in invalid_operation_blocks:
        if item["index"] is None:
            suffix = "operation_blocks"
            expected = "a list of operation-block objects"
        elif "field" in item:
            suffix = f"operation_blocks[{item['index']}].{item['field']}"
            expected = item["expected"]
        else:
            suffix = f"operation_blocks[{item['index']}]"
            expected = "an operation-block object"
        warnings.append(f"{suffix} must be {expected}")
    for item in duplicate_operation_block_ids:
        warnings.append(
            "operation block ids must be unique in operation_blocks: "
            f"{item['id']} at operation_blocks[{item['duplicate_index']}]"
        )
    for item in invalid_review_packet_gate_fields:
        warnings.append(
            "review_packet_gate fields must keep their JSON object contract: "
            f"{item['field']}"
        )
    for item in boolean_type_mismatches:
        warnings.append(f"{item['field']} should be a JSON boolean")
    for item in invalid_top_level_string_fields:
        warnings.append(f"{item['field']} should be a {item['expected']}")

    summary_count_expectations = {
        "component_count": (len(components), "components length"),
        "physical_candidate_count": (physical_count, "classified components"),
        "simulation_only_or_placeholder_count": (nonphysical_count, "classified components"),
        "net_count": (len(nets), "nets length"),
        "external_interface_count": (len(external_interface_nets), "external_interface nets"),
        "blocker_count": (len(blockers), "pcb_layout_blockers length"),
        "followup_count": (len(followups), "followups length"),
    }
    for field, (expected_count, label) in summary_count_expectations.items():
        if field not in data:
            continue
        actual_count = data.get(field)
        if type(actual_count) is not int:
            count_type_mismatches.append({
                "field": field,
                "actual_type": type(actual_count).__name__,
                "actual_value": actual_count,
            })
            warnings.append(f"{field} should be an integer count")
        elif actual_count != expected_count:
            warnings.append(f"{field} does not match {label}")

    raw_schematic_ready = data.get("schematic_handoff_ready")
    raw_pcb_ready = data.get("pcb_layout_ready")
    schematic_ready = raw_schematic_ready if type(raw_schematic_ready) is bool else False
    pcb_ready = raw_pcb_ready if type(raw_pcb_ready) is bool else False
    raw_ok = data.get("ok")
    if type(raw_ok) is bool and not raw_ok:
        warnings.append("ok should be true for a generated non-empty EDA handoff packet")
    if type(raw_schematic_ready) is bool and not schematic_ready:
        warnings.append("schematic_handoff_ready should be true for a non-empty packet")
    if pcb_ready and nonphysical_count:
        warnings.append("pcb_layout_ready cannot be true while simulation-only or placeholder elements remain")
    if pcb_ready and blockers:
        warnings.append("pcb_layout_ready cannot be true while pcb_layout_blockers are listed")
    if nonphysical_count and not blockers:
        warnings.append("nonphysical elements require pcb_layout_blockers")
    if dangling_nets:
        warnings.append("dangling nets require explicit connector, testpoint, or load mapping: " + ", ".join(dangling_nets))
    eda_target_note = data.get("eda_target_note", "")
    if type(eda_target_note) is str and "EDA" not in eda_target_note:
        warnings.append("eda_target_note should state that the packet is EDA-neutral or target-tool checked")

    contract_ok = not missing and not warnings
    status = (
        "pcb_layout_ready_claimed" if contract_ok and pcb_ready else
        "schematic_handoff_ready_pcb_blocked" if contract_ok and schematic_ready else
        "invalid_contract"
    )
    return {
        "ok": contract_ok,
        "contract_ok": contract_ok,
        "status": status,
        "schematic_handoff_ready": schematic_ready if contract_ok else False,
        "pcb_layout_ready": pcb_ready if contract_ok else False,
        "component_count": len(components),
        "duplicate_component_names": duplicate_component_names,
        "invalid_component_names": invalid_component_names,
        "invalid_component_eda_roles": invalid_component_eda_roles,
        "invalid_component_scalar_fields": invalid_component_scalar_fields,
        "invalid_component_source_lines": invalid_component_source_lines,
        "component_status_role_mismatches": component_status_role_mismatches,
        "invalid_component_handoff_notes": invalid_component_handoff_notes,
        "invalid_physical_value_fields": invalid_physical_value_fields,
        "missing_physical_values": missing_physical_values,
        "pin_count_mismatches": pin_count_mismatches,
        "prefix_kind_mismatches": prefix_kind_mismatches,
        "duplicate_pin_nets": duplicate_pin_nets,
        "net_pin_mismatches": net_pin_mismatches,
        "count_type_mismatches": count_type_mismatches,
        "invalid_component_nodes": invalid_component_nodes,
        "invalid_net_names": invalid_net_names,
        "duplicate_net_names": duplicate_net_names,
        "invalid_net_roles": invalid_net_roles,
        "invalid_net_component_pins": invalid_net_component_pins,
        "duplicate_net_component_pins": duplicate_net_component_pins,
        "invalid_net_connected_component_counts": invalid_net_connected_component_counts,
        "invalid_top_level_string_fields": invalid_top_level_string_fields,
        "invalid_review_packet_gate_fields": invalid_review_packet_gate_fields,
        "invalid_top_level_text_entries": invalid_top_level_text_entries,
        "invalid_simulation_directives": invalid_simulation_directives,
        "invalid_operation_blocks": invalid_operation_blocks,
        "duplicate_operation_block_ids": duplicate_operation_block_ids,
        "boolean_type_mismatches": boolean_type_mismatches,
        "physical_candidate_count": physical_count,
        "simulation_only_or_placeholder_count": nonphysical_count,
        "net_count": len(nets),
        "dangling_net_count": len(dangling_nets),
        "dangling_nets": dangling_nets,
        "external_interface_count": len(external_interface_nets),
        "external_interface_nets": external_interface_nets,
        "invalid_external_interface_nodes": invalid_external_interface_nodes,
        "duplicate_external_interface_nodes": duplicate_external_interface_nodes,
        "invalid_external_interface_mapping_flags": invalid_external_interface_mapping_flags,
        "unknown_external_interface_nodes": unknown_external_interfaces,
        "blocker_count": len(blockers),
        "followup_count": len(followups),
        "missing_fields": sorted(set(missing)),
        "warnings": warnings,
    }


def _now_id(prefix: str) -> str:
    return f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{prefix}"


def _save_drill_report(report: dict[str, Any], save_dir: str | Path | None, prefix: str) -> None:
    """Write a drill report as JSON when ``save_dir`` is given."""
    if save_dir is None:
        return
    directory = Path(save_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{_now_id(prefix)}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["saved_path"] = str(path)
