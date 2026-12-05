"""Offline drills and evidence gates for circuit operation reading.

The drills run the static operation reader over author-made synthetic
netlists and check topology, output node, physical concepts, block grouping,
block interactions and known-family matching.  The triage and summary gates
only check what can be checked from the netlist and from caller-supplied
trace lists, RAW/.measure summaries and prior-art summaries.  Nothing here
launches a simulator or searches the web, patent offices or publications.

Reports are returned as JSON.  When ``save_dir`` is given, each drill report
is also written there as a timestamped JSON file.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from ._operation_drill_cases import operation_block_drill_cases, operation_drill_cases
from .conversion import netlist_to_asc
from .operation_reading import (
    _apply_directive_initial_conditions,
    _known_operation_block_verdict,
    _operation_block_signature,
    _parse_netlist,
    _score_operation_block_family_match,
    circuit_check_operation_probe_coverage,
    circuit_compare_operation_blocks_to_known_families,
    circuit_explain_asc_operation,
    circuit_explain_asc_operation_blocks,
    circuit_explain_operation,
    circuit_explain_operation_blocks,
)

__all__ = [
    "circuit_compare_operation_blocks_to_drill_families",
    "circuit_run_operation_block_drill",
    "circuit_run_operation_block_interaction_drill",
    "circuit_run_operation_block_known_family_drill",
    "circuit_run_operation_invention_triage_drill",
    "circuit_run_operation_prior_art_summary_drill",
    "circuit_run_operation_raw_validation_summary_drill",
    "circuit_run_operation_reading_drill",
    "circuit_triage_operation_invention_candidate",
    "circuit_validate_operation_prior_art_summary",
    "circuit_validate_operation_raw_validation_summary",
]


# Synthetic candidate used by the interaction, known-family and triage drills.
_UNMATCHED_STORAGE_CLAMP_LINES = [
    "I1 n 0 DC 1m",
    "C1 n 0 1u",
    "D1 n clamp D",
    "VCL clamp 0 DC 2",
    "RLEAK n 0 100k",
    ".model D D(Is=1e-14)",
    ".tran 0 5m",
    ".end",
]

_LOADED_RC_NONINVERTING_VARIANT = "\n".join([
    "* known-family variant: RC low-pass feeding non-inverting gain stage with explicit output load",
    "VIN in 0 AC 1",
    "RIN in filt 1k",
    "CFILT filt 0 100n",
    "XU1 filt fb out OPAMP",
    "RF out fb 20k",
    "RG fb 0 10k",
    "RLOAD out 0 10k",
    ".subckt OPAMP noninv inv out",
    "EOP out 0 noninv inv 1e5",
    ".ends OPAMP",
    ".ac dec 5 10 100k",
    ".end",
])


def _unmatched_storage_clamp(title: str) -> str:
    return "\n".join([f"* {title}: current source, storage node, and biased clamp mix",
                      *_UNMATCHED_STORAGE_CLAMP_LINES])


def _synthetic_prior_art_summary(blocking: bool = False) -> dict[str, Any]:
    """Synthetic summary shaped like a reviewed search; no search is run."""
    coverage = "explicit" if blocking else "similar"
    return {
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
                    "storage node": "explicit",
                    "biased clamp": "similar",
                },
            }
        ],
        "feature_chart": [
            {"feature": "current source", "best_coverage": "explicit", "reference": "REF-A"},
            {"feature": "storage node", "best_coverage": "explicit", "reference": "REF-A"},
            {"feature": "biased clamp", "best_coverage": coverage, "reference": "REF-A"},
        ],
        "blocking_prior_art_found": blocking,
        "limitations": ["bounded static drill; not a live search"],
    }


# ---------------------------------------------------------------------------
# Operation-reading drill
# ---------------------------------------------------------------------------


def circuit_run_operation_reading_drill(
    problem_set: str = "core",
    start_index: int = 0,
    max_cases: int = 12,
    save_dir: str = "",
) -> str:
    """Run deterministic no-simulation drills for circuit-operation reading.

    Args:
        problem_set: Currently ``core``: primitive motifs, multi-stage chains,
            nonideal power paths, bias networks, and output-node false positives.
        start_index: Zero-based start index.
        max_cases: Maximum cases to run.
        save_dir: Optional directory for the JSON report.

    Returns:
        JSON report.  Each case checks topology recognition and whether the
        explanation contains the expected physical concepts.  Cases marked for
        it are also converted to ASC and read again.
    """
    cases = operation_drill_cases(problem_set)
    start = max(0, int(start_index))
    stop = min(len(cases), start + max(1, int(max_cases)))
    selected = cases[start:stop]
    results: list[dict[str, Any]] = []
    for case in selected:
        explanation = json.loads(circuit_explain_operation(
            case["netlist"],
            assumed_output_node=case.get("assumed_output_node", ""),
        ))
        text = json.dumps(explanation, ensure_ascii=False).lower()
        missing = [
            concept for concept in case["required_concepts"]
            if concept.lower() not in text
        ]
        topology_ok = explanation.get("recognized_topology") == case["expected_topology"]
        expected_output = case.get("expected_output_node", "")
        output_node_ok = not expected_output or explanation.get("primary_output_node") == expected_output
        component_values = {
            component.get("name"): component.get("value")
            for component in explanation.get("components", [])
            if component.get("name")
        }
        value_mismatches = [
            {"name": name, "expected": expected, "actual": component_values.get(name)}
            for name, expected in case.get("expected_component_values", {}).items()
            if component_values.get(name) != expected
        ]
        ok = topology_ok and output_node_ok and not missing and not value_mismatches
        results.append({
            "name": case["name"],
            "expected_topology": case["expected_topology"],
            "recognized_topology": explanation.get("recognized_topology"),
            "topology_ok": topology_ok,
            "expected_output_node": expected_output,
            "recognized_output_node": explanation.get("primary_output_node"),
            "output_node_ok": output_node_ok,
            "missing_concepts": missing,
            "value_mismatches": value_mismatches,
            "ok": ok,
            "summary": explanation.get("summary"),
        })

    failed = [row for row in results if not row["ok"]]
    asc_cir_pair_checks = _run_asc_cir_pair_checks(selected)
    pair_failed = [row for row in asc_cir_pair_checks if not row.get("ok") and not row.get("skipped")]
    report = {
        "ok": not failed and not pair_failed,
        "problem_set": problem_set,
        "start_index": start,
        "end_index": stop,
        "total_cases": len(cases),
        "case_count": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": results,
        "asc_cir_pair_checks": asc_cir_pair_checks,
        "lessons": _operation_drill_lessons(results),
        "next_training_focus": _operation_next_training_focus(results, asc_cir_pair_checks),
    }
    return _finish_report(report, save_dir, "operation_reading_drill")


# ---------------------------------------------------------------------------
# Operation-block drills
# ---------------------------------------------------------------------------


def circuit_run_operation_block_drill(max_cases: int = 12, save_dir: str = "") -> str:
    """Run deterministic operation-block decomposition drills.

    Each case checks topology, required blocks and their member components.
    Cases marked for it are also read through ASC conversion, and cases with
    a probe-coverage spec check that a complete trace list passes and an
    incomplete one names the missing block trace.
    """
    cases = operation_block_drill_cases()
    selected = cases[:max(1, min(int(max_cases), len(cases)))]
    results: list[dict[str, Any]] = []
    for case in selected:
        report = json.loads(circuit_explain_operation_blocks(
            case["netlist"],
            assumed_output_node=case.get("assumed_output_node", ""),
        ))
        blocks = {
            block.get("id"): block
            for block in report.get("operation_blocks", [])
            if isinstance(block, dict)
        }
        missing_blocks = [
            block_id for block_id in case.get("required_block_ids", [])
            if block_id not in blocks or not blocks[block_id].get("components")
        ]
        missing_components: list[str] = []
        for block_id, component_names in case.get("required_components", {}).items():
            block_components = set(blocks.get(block_id, {}).get("components", []))
            for component_name in component_names:
                if component_name not in block_components:
                    missing_components.append(f"{block_id}:{component_name}")
        topology_ok = report.get("recognized_topology") == case.get("expected_topology")
        ok = topology_ok and not missing_blocks and not missing_components
        results.append({
            "name": case["name"],
            "ok": ok,
            "recognized_topology": report.get("recognized_topology"),
            "expected_topology": case.get("expected_topology"),
            "topology_ok": topology_ok,
            "block_ids": [block.get("id") for block in report.get("operation_blocks", [])],
            "missing_blocks": missing_blocks,
            "missing_components": missing_components,
            "operation_blocks": report.get("operation_blocks", []),
        })
    failed = [row for row in results if not row["ok"]]
    asc_cir_pair_checks = _run_operation_block_asc_pair_checks(selected)
    pair_failed = [row for row in asc_cir_pair_checks if not row.get("ok") and not row.get("skipped")]
    coverage_checks = _run_operation_block_probe_coverage_checks(selected)
    coverage_failed = [row for row in coverage_checks if not row.get("ok") and not row.get("skipped")]
    if failed:
        focus = ["Repair operation-block grouping heuristics for missing expected blocks/components."]
    elif pair_failed:
        focus = ["Repair ASC/CIR paired operation-block reading so schematic conversion preserves block boundaries."]
    elif coverage_failed:
        focus = ["Repair block-local probe coverage so complete trace sets pass and incomplete sets identify the missing block trace."]
    else:
        focus = ["Add variant/unmatched block-signature cases after more invented-circuit examples exist."]
    report = {
        "ok": not failed and not pair_failed and not coverage_failed,
        "total_cases": len(cases),
        "case_count": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": results,
        "asc_cir_pair_checks": asc_cir_pair_checks,
        "block_probe_coverage_checks": coverage_checks,
        "next_training_focus": focus,
    }
    return _finish_report(report, save_dir, "operation_block_drill")


def circuit_compare_operation_blocks_to_drill_families(
    netlist: str,
    assumed_output_node: str = "",
    top_k: int = 5,
) -> str:
    """Compare a circuit's block signature to the block-drill families.

    Kept for callers of the earlier name: it is now the same as
    ``circuit_compare_operation_blocks_to_known_families``, whose reference
    catalog is every case of the operation-block drill.  This is a novelty
    filter only, not a patentability decision.
    """
    base = json.loads(circuit_compare_operation_blocks_to_known_families(
        netlist,
        assumed_output_node=assumed_output_node,
        top_k=top_k,
    ))
    return json.dumps(base, ensure_ascii=False, indent=2)


def circuit_run_operation_block_known_family_drill(max_cases: int = 5, save_dir: str = "") -> str:
    """Run static drills for operation-block known-family comparison."""
    cases_by_name = {case["name"]: case for case in operation_block_drill_cases()}
    specs = [
        {
            "name": "known_family_bjt_differential_pair",
            "source_case": "blocks_bjt_long_tailed_differential_pair",
            "expected_top_match": "blocks_bjt_long_tailed_differential_pair",
            "expected_verdict": "exact_known_family",
        },
        {
            "name": "known_family_zener_shunt_regulator",
            "source_case": "blocks_zener_shunt_regulator",
            "expected_top_match": "blocks_zener_shunt_regulator",
            "expected_verdict": "exact_known_family",
        },
        {
            "name": "known_family_buck_power_stage",
            "source_case": "blocks_buck_converter_power_stage",
            "expected_top_match": "blocks_buck_converter_power_stage",
            "expected_verdict": "exact_known_family",
        },
        {
            "name": "known_variant_rc_lowpass_noninverting_amp_with_load",
            "netlist": _LOADED_RC_NONINVERTING_VARIANT,
            "expected_top_match": "blocks_rc_lowpass_into_noninverting_amp_chain",
            "expected_verdict": "known_family_variant",
        },
        {
            "name": "unmatched_current_source_storage_clamp_mix",
            "netlist": _unmatched_storage_clamp("unmatched candidate"),
            "expected_verdict": "structurally_unmatched_candidate",
        },
    ][:max(1, min(int(max_cases), 5))]
    results: list[dict[str, Any]] = []
    for spec in specs:
        source_case = cases_by_name.get(spec.get("source_case", ""), {})
        netlist = spec.get("netlist") or source_case["netlist"]
        comparison = json.loads(circuit_compare_operation_blocks_to_drill_families(
            netlist,
            assumed_output_node=source_case.get("assumed_output_node", ""),
            top_k=3,
        ))
        best_name = comparison.get("best_match", {}).get("name", "")
        verdict = comparison.get("verdict", "")
        expected_top_match = spec.get("expected_top_match", "")
        top_match_ok = not expected_top_match or best_name == expected_top_match
        results.append({
            "name": spec["name"],
            "ok": top_match_ok and verdict == spec["expected_verdict"],
            "expected_top_match": expected_top_match,
            "actual_top_match": best_name,
            "expected_verdict": spec["expected_verdict"],
            "actual_verdict": verdict,
            "recognized_topology": comparison.get("recognized_topology", ""),
            "score": comparison.get("best_match", {}).get("score"),
        })
    failed = [row for row in results if not row["ok"]]
    report = {
        "ok": not failed,
        "case_count": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": results,
        "next_training_focus": (
            ["Connect known-family verdicts to block-local probe coverage, RAW validation, and prior-art review."]
            if not failed else
            ["Repair known-family block-signature scoring so exact known drills match themselves first."]
        ),
    }
    return _finish_report(report, save_dir, "operation_block_known_family_drill")


def circuit_run_operation_block_interaction_drill(max_cases: int = 3, save_dir: str = "") -> str:
    """Run static drills for block-to-block interaction wording.

    The interaction list is later used as a claim-style operating-mode
    summary, so reference-node-only adjacency must not look like a functional
    coupling.
    """
    cases_by_name = {case["name"]: case for case in operation_block_drill_cases()}
    specs = [
        {
            "name": "interaction_ignores_reference_only_bias_adjacency",
            "netlist": _unmatched_storage_clamp("interaction drill"),
            "assumed_output_node": "n",
            "required_fragments": ["node(s) n"],
            "min_interactions": 2,
            "forbid_reference_node": True,
        },
        {
            "name": "interaction_keeps_buck_gate_and_switch_nodes",
            "source_case": "blocks_buck_converter_power_stage",
            "required_fragments": ["node(s) gate", "node(s) sw"],
            "min_interactions": 3,
            "forbid_reference_node": True,
        },
        {
            "name": "interaction_preserves_explicit_cascade_notes",
            "source_case": "blocks_rc_lowpass_into_noninverting_amp_chain",
            "required_fragments": ["cascade", "op-amp input impedance"],
            "min_interactions": 2,
            "forbid_reference_node": True,
        },
    ][:max(1, min(int(max_cases), 3))]
    results: list[dict[str, Any]] = []
    for spec in specs:
        source_case = cases_by_name.get(spec.get("source_case", ""), {})
        netlist = spec.get("netlist") or source_case["netlist"]
        assumed_output = spec.get("assumed_output_node", source_case.get("assumed_output_node", ""))
        block_reading = json.loads(circuit_explain_operation_blocks(
            netlist,
            assumed_output_node=assumed_output,
        ))
        interactions = [str(item) for item in block_reading.get("block_interactions", [])]
        missing_fragments = [
            fragment
            for fragment in (str(item).lower() for item in spec.get("required_fragments", []))
            if not any(fragment in interaction.lower() for interaction in interactions)
        ]
        reference_node_leaks = [
            interaction for interaction in interactions
            if _interaction_mentions_reference_node(interaction)
        ] if spec.get("forbid_reference_node") else []
        min_ok = len(interactions) >= int(spec.get("min_interactions", 0))
        results.append({
            "name": spec["name"],
            "ok": min_ok and not missing_fragments and not reference_node_leaks,
            "interaction_count": len(interactions),
            "min_interactions_ok": min_ok,
            "missing_fragments": missing_fragments,
            "reference_node_leaks": reference_node_leaks,
            "interactions": interactions,
        })
    failed = [row for row in results if not row["ok"]]
    report = {
        "ok": not failed,
        "case_count": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": results,
        "next_training_focus": (
            ["Use filtered block interactions as the claim-style review packet skeleton."]
            if not failed else
            ["Repair block-interaction wording so reference-node-only adjacency is not overclaimed."]
        ),
    }
    return _finish_report(report, save_dir, "operation_block_interaction_drill")


# ---------------------------------------------------------------------------
# Invention-candidate triage
# ---------------------------------------------------------------------------


def circuit_triage_operation_invention_candidate(
    netlist: str,
    available_traces: str = "",
    raw_validation_summary: str = "",
    prior_art_summary: str = "",
    assumed_output_node: str = "",
) -> str:
    """Gate an invention candidate through known-family and evidence checks.

    This does not grant novelty and runs no simulation or search.  It routes
    the circuit into known, known-variant or review-candidate lanes using the
    block-drill family catalog, the caller's trace list, and the caller's
    RAW/.measure and prior-art summaries, and reports the missing evidence
    before any new-operating-mode claim.
    """
    known = json.loads(circuit_compare_operation_blocks_to_drill_families(
        netlist,
        assumed_output_node=assumed_output_node,
        top_k=5,
    ))
    probe = json.loads(circuit_check_operation_probe_coverage(
        netlist,
        available_traces=available_traces,
        assumed_output_node=assumed_output_node,
    ))
    raw_gate = _triage_raw_validation_gate(raw_validation_summary)
    prior_art_gate = _triage_prior_art_gate(prior_art_summary)
    probe_checked = bool(available_traces.strip())
    probe_ok = bool(probe.get("ok")) if probe_checked else False
    verdict = str(known.get("verdict", "") or "")
    decision, required_next_steps = _operation_invention_triage_decision(
        known_verdict=verdict,
        probe_checked=probe_checked,
        probe_ok=probe_ok,
        raw_gate=raw_gate,
        prior_art_gate=prior_art_gate,
    )
    return json.dumps({
        "ok": True,
        "decision": decision,
        "required_next_steps": required_next_steps,
        "known_family_gate": {
            "verdict": verdict,
            "recognized_topology": known.get("recognized_topology", ""),
            "best_match": known.get("best_match", {}),
        },
        "probe_coverage_gate": {
            "checked": probe_checked,
            "ok": probe_ok,
            "missing_required_traces": probe.get("missing_required_traces", []),
            "missing_block_required_traces": probe.get("missing_block_required_traces", []),
        },
        "raw_validation_gate": raw_gate,
        "prior_art_gate": prior_art_gate,
        "triage_note": (
            "Only the final review lane is ready for human novelty assessment; "
            "it is still not a novelty or patentability conclusion."
        ),
    }, ensure_ascii=False, indent=2)


def circuit_run_operation_invention_triage_drill(max_cases: int = 7, save_dir: str = "") -> str:
    """Run static drills for operation-level invention candidate triage."""
    cases_by_name = {case["name"]: case for case in operation_block_drill_cases()}
    unmatched = _unmatched_storage_clamp("invention-triage candidate")
    traces = "\n".join(["V(n)", "V(clamp)", "I(C1)", "I(D1)"])
    raw_ok = json.dumps({
        "ok": True,
        "source": "raw_shape_drill",
        "artifacts": ["operation-invention-triage-raw.json"],
        "trace_names": ["V(n)", "V(clamp)", "I(C1)", "I(D1)"],
        "checks": [{"name": "block-local current paths consistent", "ok": True}],
        "measure_checks": [{"name": "clamp peak window", "ok": True}],
    })
    specs = [
        {
            "name": "triage_exact_known_family_stops",
            "netlist": cases_by_name["blocks_bjt_long_tailed_differential_pair"]["netlist"],
            "expected_decision": "known_operating_family_not_new",
        },
        {
            "name": "triage_known_variant_needs_delta_evidence",
            "netlist": _LOADED_RC_NONINVERTING_VARIANT,
            "expected_decision": "known_variant_needs_design_delta_evidence",
        },
        {
            "name": "triage_unmatched_needs_block_probes",
            "netlist": unmatched,
            "assumed_output_node": "n",
            "expected_decision": "candidate_needs_block_probe_coverage",
        },
        {
            "name": "triage_unmatched_with_unstructured_raw_needs_contract",
            "netlist": unmatched,
            "assumed_output_node": "n",
            "available_traces": traces,
            "raw_validation_summary": "waveforms look good",
            "expected_decision": "candidate_needs_structured_raw_validation_summary",
        },
        {
            "name": "triage_unmatched_with_probe_and_raw_needs_prior_art",
            "netlist": unmatched,
            "assumed_output_node": "n",
            "available_traces": traces,
            "raw_validation_summary": raw_ok,
            "expected_decision": "candidate_needs_prior_art_review",
        },
        {
            "name": "triage_unmatched_with_clear_prior_art_ready_for_review",
            "netlist": unmatched,
            "assumed_output_node": "n",
            "available_traces": traces,
            "raw_validation_summary": raw_ok,
            "prior_art_summary": json.dumps(_synthetic_prior_art_summary()),
            "expected_decision": "ready_for_human_novelty_assessment",
        },
        {
            "name": "triage_unmatched_with_blocking_prior_art_stops",
            "netlist": unmatched,
            "assumed_output_node": "n",
            "available_traces": traces,
            "raw_validation_summary": raw_ok,
            # The source drill flips only the blocking flag here.
            "prior_art_summary": json.dumps({**_synthetic_prior_art_summary(), "blocking_prior_art_found": True}),
            "expected_decision": "prior_art_blocks_new_operating_mode_claim",
        },
    ][:max(1, min(int(max_cases), 7))]
    results: list[dict[str, Any]] = []
    for spec in specs:
        triage = json.loads(circuit_triage_operation_invention_candidate(
            spec["netlist"],
            available_traces=spec.get("available_traces", ""),
            raw_validation_summary=spec.get("raw_validation_summary", ""),
            prior_art_summary=spec.get("prior_art_summary", ""),
            assumed_output_node=spec.get("assumed_output_node", ""),
        ))
        decision = triage.get("decision", "")
        results.append({
            "name": spec["name"],
            "ok": decision == spec["expected_decision"],
            "expected_decision": spec["expected_decision"],
            "actual_decision": decision,
            "known_family_verdict": triage.get("known_family_gate", {}).get("verdict"),
            "probe_checked": triage.get("probe_coverage_gate", {}).get("checked"),
            "probe_ok": triage.get("probe_coverage_gate", {}).get("ok"),
            "raw_status": triage.get("raw_validation_gate", {}).get("status"),
            "prior_art_status": triage.get("prior_art_gate", {}).get("status"),
        })
    failed = [row for row in results if not row["ok"]]
    report = {
        "ok": not failed,
        "case_count": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": results,
        "next_training_focus": (
            ["Wire triage review candidates to an explicit prior-art summary contract."]
            if not failed else
            ["Repair invention triage decision gates so evidence is not overclaimed."]
        ),
    }
    return _finish_report(report, save_dir, "operation_invention_triage_drill")


# ---------------------------------------------------------------------------
# Summary contracts
# ---------------------------------------------------------------------------


def circuit_validate_operation_prior_art_summary(
    prior_art_summary: str,
    required_features: str = "",
) -> str:
    """Validate a caller-supplied, machine-readable prior-art summary.

    The summary is evidence metadata, not the search itself, and no search is
    run here.  It should record search lanes, query strings, closest
    references, feature-chart coverage and limitations so the triage gate can
    distinguish missing search work from a reviewed candidate.
    """
    data = _json_or_text_summary(prior_art_summary.strip())
    required = _split_required_features(required_features)
    return json.dumps(_validate_prior_art_summary_contract(data, required), ensure_ascii=False, indent=2)


def circuit_run_operation_prior_art_summary_drill(max_cases: int = 3, save_dir: str = "") -> str:
    """Run static drills for the prior-art summary contract."""
    blocking_summary = _synthetic_prior_art_summary(blocking=True)
    incomplete_summary = {
        "reviewed": True,
        "query_log": [{"source": "web", "query": "clamp circuit"}],
    }
    features = "current source; storage node; biased clamp"
    specs = [
        {
            "name": "prior_art_summary_clear_contract",
            "summary": _synthetic_prior_art_summary(),
            "expected_ok": True,
            "expected_status": "reviewed_no_blocking_prior_art_reported",
        },
        {
            "name": "prior_art_summary_blocking_contract",
            "summary": blocking_summary,
            "expected_ok": True,
            "expected_status": "blocking_prior_art_found",
        },
        {
            "name": "prior_art_summary_incomplete_contract",
            "summary": incomplete_summary,
            "expected_ok": False,
            "expected_status": "invalid_contract",
        },
    ][:max(1, min(int(max_cases), 3))]
    results: list[dict[str, Any]] = []
    for spec in specs:
        validation = json.loads(circuit_validate_operation_prior_art_summary(
            json.dumps(spec["summary"]),
            required_features=features,
        ))
        ok = (
            bool(validation.get("ok")) == bool(spec["expected_ok"])
            and validation.get("status") == spec["expected_status"]
        )
        results.append({
            "name": spec["name"],
            "ok": ok,
            "expected_ok": spec["expected_ok"],
            "actual_ok": validation.get("ok"),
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
            ["Use the prior-art summary contract in candidate reviews with real search evidence."]
            if not failed else
            ["Repair prior-art summary validation so incomplete evidence cannot pass triage."]
        ),
    }
    return _finish_report(report, save_dir, "operation_prior_art_summary_drill")


def circuit_validate_operation_raw_validation_summary(
    raw_validation_summary: str,
    required_traces: str = "",
) -> str:
    """Validate a caller-supplied, machine-readable RAW/.measure summary."""
    data = _json_or_text_summary(raw_validation_summary.strip())
    required = _split_required_features(required_traces)
    return json.dumps(_validate_raw_validation_summary_contract(data, required), ensure_ascii=False, indent=2)


def circuit_run_operation_raw_validation_summary_drill(max_cases: int = 4, save_dir: str = "") -> str:
    """Run static drills for the RAW/.measure summary contract."""
    clear_summary = {
        "ok": True,
        "source": "raw_shape_drill",
        "artifacts": ["operation_raw_shape_drill.json"],
        "trace_names": ["V(n)", "V(clamp)", "I(C1)", "I(D1)"],
        "checks": [
            {"name": "block-local current paths", "ok": True},
            {"name": "clamp conduction interval", "ok": True},
        ],
        "measure_checks": [
            {"name": "v_n_max", "ok": True, "value": 2.7, "unit": "V"},
        ],
    }
    failed_summary = dict(clear_summary)
    failed_summary["ok"] = False
    failed_summary["checks"] = [
        {"name": "block-local current paths", "ok": False, "reason": "missing diode current pulse"}
    ]
    incomplete_summary = {"ok": True, "checks": ["looks plausible"]}
    traces = "V(n); V(clamp); I(C1); I(D1)"
    specs = [
        {
            "name": "raw_validation_summary_clear_contract",
            "summary": clear_summary,
            "expected": (True, True, "passed"),
        },
        {
            "name": "raw_validation_summary_failed_contract",
            "summary": failed_summary,
            "expected": (True, False, "failed"),
        },
        {
            "name": "raw_validation_summary_incomplete_contract",
            "summary": incomplete_summary,
            "expected": (False, False, "invalid_contract"),
        },
        {
            "name": "raw_validation_summary_unstructured_rejected",
            "summary": "waveforms look good",
            "expected": (False, False, "invalid_contract"),
        },
    ][:max(1, min(int(max_cases), 4))]
    results: list[dict[str, Any]] = []
    for spec in specs:
        summary = spec["summary"]
        text = json.dumps(summary) if isinstance(summary, dict) else str(summary)
        validation = json.loads(circuit_validate_operation_raw_validation_summary(
            text,
            required_traces=traces,
        ))
        contract_ok, validation_ok, status = spec["expected"]
        ok = (
            bool(validation.get("contract_ok")) == contract_ok
            and bool(validation.get("validation_ok")) == validation_ok
            and validation.get("status") == status
        )
        results.append({
            "name": spec["name"],
            "ok": ok,
            "expected_contract_ok": contract_ok,
            "actual_contract_ok": validation.get("contract_ok"),
            "expected_validation_ok": validation_ok,
            "actual_validation_ok": validation.get("validation_ok"),
            "expected_status": status,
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
            ["Use the RAW/.measure summary contract in candidate review packets."]
            if not failed else
            ["Repair RAW/.measure summary validation so free text cannot pass triage."]
        ),
    }
    return _finish_report(report, save_dir, "operation_raw_validation_summary_drill")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _finish_report(report: dict[str, Any], save_dir: str, prefix: str) -> str:
    if save_dir:
        directory = Path(save_dir)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{datetime.now().strftime('%Y%m%d_%H%M%S_%f')}_{prefix}.json"
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        report["saved_path"] = str(path)
    return json.dumps(report, ensure_ascii=False, indent=2)


_DRILL_FAMILY_SIGNATURES: list[dict[str, Any]] | None = None


def _drill_family_signatures() -> list[dict[str, Any]]:
    global _DRILL_FAMILY_SIGNATURES
    if _DRILL_FAMILY_SIGNATURES is None:
        signatures: list[dict[str, Any]] = []
        for case in operation_block_drill_cases():
            components, directives = _parse_netlist(case["netlist"])
            components = _apply_directive_initial_conditions(components, directives)
            component_by_name = {component.name: component for component in components}
            blocks: list[dict[str, Any]] = []
            for block_id in case.get("required_block_ids", []):
                names = list(case.get("required_components", {}).get(block_id, []))
                block_nodes: set[str] = set()
                for name in names:
                    component = component_by_name.get(name)
                    if component:
                        block_nodes.update(component.nodes)
                blocks.append({"id": block_id, "components": names, "nodes": sorted(block_nodes)})
            signatures.append(_operation_block_signature(
                name=case["name"],
                topology=case.get("expected_topology", ""),
                blocks=blocks,
                components=components,
            ))
        _DRILL_FAMILY_SIGNATURES = signatures
    return [dict(item) for item in _DRILL_FAMILY_SIGNATURES]


def _interaction_mentions_reference_node(interaction: str) -> bool:
    return bool(re.search(r"node\(s\)[^.]*\b(?:0|gnd|ground)\b", interaction, flags=re.IGNORECASE))


def _operation_invention_triage_decision(
    known_verdict: str,
    probe_checked: bool,
    probe_ok: bool,
    raw_gate: dict[str, Any],
    prior_art_gate: dict[str, Any],
) -> tuple[str, list[str]]:
    if known_verdict == "exact_known_family":
        return "known_operating_family_not_new", [
            "Document the known operating family and only review implementation-specific design choices."
        ]
    if known_verdict == "known_family_variant":
        return "known_variant_needs_design_delta_evidence", [
            "State the exact block-level delta from the closest known family.",
            "Verify the delta with block-local probes and RAW/.measure checks.",
            "Search prior art for the same block interaction before claiming novelty.",
        ]
    if known_verdict == "weak_known_similarity":
        return "weak_similarity_needs_closest_family_review", [
            "Inspect closest block-family matches and decide whether this is a variant.",
            "Collect block-local probe coverage before escalating to RAW validation.",
        ]
    if not probe_checked or not probe_ok:
        return "candidate_needs_block_probe_coverage", [
            "Save or supply all required operation and block-local traces.",
            "Resolve missing required traces before treating the block signature as evidence.",
        ]
    raw_status = raw_gate.get("status")
    if raw_status == "missing":
        return "candidate_needs_raw_validation", [
            "Run RAW/.measure checks for the claimed block interactions and supply the summary.",
        ]
    if raw_status == "invalid_contract":
        return "candidate_needs_structured_raw_validation_summary", [
            "Provide a machine-readable RAW/.measure summary with source, artifacts, trace names, checks, and ok status.",
        ]
    if raw_status == "failed":
        return "candidate_failed_raw_validation", [
            "Repair the circuit or the operation hypothesis before prior-art review.",
        ]
    prior_status = prior_art_gate.get("status")
    if prior_status == "missing":
        return "candidate_needs_prior_art_review", [
            "Search literature, patents, and public circuit disclosures for the same block interaction, "
            "then supply the prior-art summary.",
        ]
    if prior_status == "invalid_contract":
        return "candidate_needs_structured_prior_art_summary", [
            "Provide a machine-readable prior-art summary with search lanes, query log, closest references, "
            "feature chart, and limitations.",
        ]
    if prior_status == "blocking_prior_art_found":
        return "prior_art_blocks_new_operating_mode_claim", [
            "Treat the circuit as known or narrow the claim to a verified implementation delta.",
        ]
    return "ready_for_human_novelty_assessment", [
        "Prepare a claim-style block interaction summary for human review.",
        "Keep RAW/.measure artifacts and prior-art notes attached to the candidate.",
    ]


def _triage_raw_validation_gate(raw_validation_summary: str) -> dict[str, Any]:
    text = raw_validation_summary.strip()
    if not text:
        return {"checked": False, "status": "missing", "ok": False}
    data = _json_or_text_summary(text)
    validation = _validate_raw_validation_summary_contract(data, [])
    if validation.get("contract_ok"):
        return {
            "checked": True,
            "status": validation.get("status"),
            "ok": bool(validation.get("validation_ok")),
            "summary": data,
            "validation": validation,
        }
    return {
        "checked": False,
        "status": "invalid_contract",
        "ok": False,
        "summary": data if isinstance(data, dict) else str(data),
        "validation": validation,
    }


def _triage_prior_art_gate(prior_art_summary: str) -> dict[str, Any]:
    text = prior_art_summary.strip()
    if not text:
        return {"checked": False, "status": "missing", "blocking_prior_art_found": False}
    data = _json_or_text_summary(text)
    validation = _validate_prior_art_summary_contract(data, [])
    if validation.get("ok"):
        return {
            "checked": True,
            "status": validation.get("status"),
            "blocking_prior_art_found": validation.get("blocking_prior_art_found", False),
            "summary": data,
            "validation": validation,
        }
    return {
        "checked": False,
        "status": "invalid_contract",
        "blocking_prior_art_found": False,
        "summary": data if isinstance(data, dict) else str(data),
        "validation": validation,
    }


def _json_or_text_summary(text: str) -> Any:
    try:
        return json.loads(text)
    except Exception:
        return text


def _validate_raw_validation_summary_contract(data: Any, required_traces: list[str]) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {
            "ok": False,
            "contract_ok": False,
            "validation_ok": False,
            "status": "invalid_contract",
            "missing_fields": ["json_object"],
            "warnings": ["raw_validation_summary must be a JSON object"],
        }
    missing: list[str] = []
    warnings: list[str] = []
    if "ok" not in data and "passed" not in data:
        missing.append("ok")
    source = data.get("source", "")
    artifacts = data.get("artifacts", [])
    trace_names = data.get("trace_names", data.get("traces", []))
    checks = data.get("checks", [])
    measure_checks = data.get("measure_checks", [])
    if not isinstance(source, str) or not source.strip():
        missing.append("source")
    if not isinstance(artifacts, list) or not artifacts:
        missing.append("artifacts[]")
    if not isinstance(trace_names, list) or not trace_names:
        missing.append("trace_names[]")
    if not isinstance(checks, list) or not checks:
        missing.append("checks[]")
    for index, check in enumerate(checks if isinstance(checks, list) else []):
        if isinstance(check, str):
            continue
        if not isinstance(check, dict):
            warnings.append(f"checks[{index}] is not an object or string")
            continue
        if not check.get("name"):
            warnings.append(f"checks[{index}] should include name")
        if "ok" not in check and "passed" not in check:
            warnings.append(f"checks[{index}] should include ok")
    for index, check in enumerate(measure_checks if isinstance(measure_checks, list) else []):
        if not isinstance(check, dict):
            warnings.append(f"measure_checks[{index}] is not an object")
            continue
        if not check.get("name"):
            warnings.append(f"measure_checks[{index}] should include name")
        if "ok" not in check and "passed" not in check:
            warnings.append(f"measure_checks[{index}] should include ok")
    normalized_traces = (
        {str(item).strip().lower() for item in trace_names if str(item).strip()}
        if isinstance(trace_names, list) else set()
    )
    missing_required_traces = [
        trace for trace in required_traces if trace.lower() not in normalized_traces
    ]
    for trace in missing_required_traces:
        warnings.append(f"required trace missing from trace_names: {trace}")
    contract_ok = not missing and not warnings
    validation_ok = bool(data.get("ok", data.get("passed", False))) if contract_ok else False
    status = (
        "passed" if contract_ok and validation_ok else
        "failed" if contract_ok else
        "invalid_contract"
    )
    return {
        "ok": bool(contract_ok and validation_ok),
        "contract_ok": contract_ok,
        "validation_ok": validation_ok,
        "status": status,
        "source": source if isinstance(source, str) else "",
        "artifact_count": len(artifacts) if isinstance(artifacts, list) else 0,
        "trace_count": len(trace_names) if isinstance(trace_names, list) else 0,
        "check_count": len(checks) if isinstance(checks, list) else 0,
        "measure_check_count": len(measure_checks) if isinstance(measure_checks, list) else 0,
        "required_traces": required_traces,
        "missing_required_traces": missing_required_traces,
        "missing_fields": sorted(set(missing)),
        "warnings": warnings,
    }


def _validate_prior_art_summary_contract(data: Any, required_features: list[str]) -> dict[str, Any]:
    if not isinstance(data, dict):
        return {
            "ok": False,
            "status": "invalid_contract",
            "missing_fields": ["json_object"],
            "warnings": ["prior_art_summary must be a JSON object"],
            "blocking_prior_art_found": False,
        }
    missing: list[str] = []
    warnings: list[str] = []
    for field in ["reviewed", "search_lanes", "query_log", "closest_references", "feature_chart", "limitations"]:
        if field not in data:
            missing.append(field)
    search_lanes = data.get("search_lanes", [])
    query_log = data.get("query_log", [])
    references = data.get("closest_references", [])
    chart = data.get("feature_chart", [])
    limitations = data.get("limitations", [])
    if not isinstance(search_lanes, list) or not search_lanes:
        missing.append("search_lanes[]")
    if not isinstance(query_log, list) or not query_log:
        missing.append("query_log[]")
    if not isinstance(references, list) or not references:
        missing.append("closest_references[]")
    if not isinstance(chart, list) or not chart:
        missing.append("feature_chart[]")
    if not isinstance(limitations, list) or not limitations:
        missing.append("limitations[]")
    for index, item in enumerate(query_log if isinstance(query_log, list) else []):
        if not isinstance(item, dict):
            warnings.append(f"query_log[{index}] is not an object")
            continue
        if not item.get("source") or not item.get("query"):
            warnings.append(f"query_log[{index}] should include source and query")
    for index, ref in enumerate(references if isinstance(references, list) else []):
        if not isinstance(ref, dict):
            warnings.append(f"closest_references[{index}] is not an object")
            continue
        for field in ["id", "title", "date", "source"]:
            if not ref.get(field):
                warnings.append(f"closest_references[{index}] should include {field}")
    chart_features = {
        str(row.get("feature", "")).strip().lower()
        for row in chart
        if isinstance(row, dict)
    } if isinstance(chart, list) else set()
    for feature in required_features:
        if feature.lower() not in chart_features:
            warnings.append(f"required feature missing from feature_chart: {feature}")
    blocking = bool(
        data.get("blocking_prior_art_found")
        or data.get("same_operating_mode_found")
        or data.get("closest_prior_art_blocks_claim")
    )
    reviewed = bool(data.get("reviewed", False))
    if not reviewed:
        missing.append("reviewed=true")
    ok = not missing and not warnings
    status = (
        "blocking_prior_art_found" if ok and blocking else
        "reviewed_no_blocking_prior_art_reported" if ok else
        "invalid_contract"
    )
    return {
        "ok": ok,
        "status": status,
        "reviewed": reviewed,
        "blocking_prior_art_found": blocking,
        "search_lanes": search_lanes if isinstance(search_lanes, list) else [],
        "query_count": len(query_log) if isinstance(query_log, list) else 0,
        "closest_reference_count": len(references) if isinstance(references, list) else 0,
        "feature_chart_count": len(chart) if isinstance(chart, list) else 0,
        "missing_fields": sorted(set(missing)),
        "warnings": warnings,
    }


def _split_required_features(required_features: str) -> list[str]:
    return [item.strip() for item in re.split(r"[;\n,]+", required_features) if item.strip()]


def _run_asc_cir_pair_checks(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for case in (case for case in cases if case.get("asc_pair")):
        name = case.get("name", "")
        try:
            cir = json.loads(circuit_explain_operation(
                case["netlist"],
                assumed_output_node=case.get("assumed_output_node", ""),
            ))
            asc_result = json.loads(circuit_explain_asc_operation(
                netlist_to_asc(case["netlist"]),
                assumed_output_node=case.get("assumed_output_node", ""),
            ))
            asc = asc_result.get("explanation", {})
            topology_ok = (
                cir.get("recognized_topology") == asc.get("recognized_topology") == case.get("expected_topology")
            )
            output_ok = cir.get("primary_output_node") == asc.get("primary_output_node")
            checks.append({
                "name": name,
                "ok": bool(asc_result.get("ok")) and topology_ok and output_ok,
                "cir_topology": cir.get("recognized_topology"),
                "asc_topology": asc.get("recognized_topology"),
                "cir_output_node": cir.get("primary_output_node"),
                "asc_output_node": asc.get("primary_output_node"),
                "topology_ok": topology_ok,
                "output_node_ok": output_ok,
            })
        except Exception as exc:
            checks.append({"name": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return checks


def _run_operation_block_asc_pair_checks(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for case in (case for case in cases if case.get("block_asc_pair")):
        name = case.get("name", "")
        try:
            cir = json.loads(circuit_explain_operation_blocks(
                case["netlist"],
                assumed_output_node=case.get("assumed_output_node", ""),
            ))
            asc_result = json.loads(circuit_explain_asc_operation_blocks(
                netlist_to_asc(case["netlist"]),
                assumed_output_node=case.get("assumed_output_node", ""),
            ))
            asc = asc_result.get("block_reading", {})
            cir_map = {
                block.get("id"): set(block.get("components", []))
                for block in cir.get("operation_blocks", []) if isinstance(block, dict)
            }
            asc_map = {
                block.get("id"): set(block.get("components", []))
                for block in asc.get("operation_blocks", []) if isinstance(block, dict)
            }
            required = case.get("required_components", {})
            missing_cir = [
                f"{block_id}:{part}" for block_id, parts in required.items()
                for part in parts if part not in cir_map.get(block_id, set())
            ]
            missing_asc = [
                f"{block_id}:{part}" for block_id, parts in required.items()
                for part in parts if part not in asc_map.get(block_id, set())
            ]
            topology_ok = (
                cir.get("recognized_topology") == asc.get("recognized_topology") == case.get("expected_topology")
            )
            output_ok = cir.get("primary_output_node") == asc.get("primary_output_node")
            block_ids_ok = all(
                block_id in cir_map and block_id in asc_map
                for block_id in case.get("required_block_ids", [])
            )
            checks.append({
                "name": name,
                "ok": (bool(asc_result.get("ok")) and topology_ok and output_ok
                       and block_ids_ok and not missing_cir and not missing_asc),
                "cir_topology": cir.get("recognized_topology"),
                "asc_topology": asc.get("recognized_topology"),
                "cir_output_node": cir.get("primary_output_node"),
                "asc_output_node": asc.get("primary_output_node"),
                "topology_ok": topology_ok,
                "output_node_ok": output_ok,
                "block_ids_ok": block_ids_ok,
                "missing_cir_components": missing_cir,
                "missing_asc_components": missing_asc,
            })
        except Exception as exc:
            checks.append({"name": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return checks


def _run_operation_block_probe_coverage_checks(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for case in (case for case in cases if case.get("block_probe_coverage")):
        name = case.get("name", "")
        spec = case.get("block_probe_coverage", {})
        try:
            complete = json.loads(circuit_check_operation_probe_coverage(
                case["netlist"],
                available_traces="\n".join(spec.get("complete_traces", [])),
                assumed_output_node=case.get("assumed_output_node", ""),
            ))
            incomplete = json.loads(circuit_check_operation_probe_coverage(
                case["netlist"],
                available_traces="\n".join(spec.get("incomplete_traces", [])),
                assumed_output_node=case.get("assumed_output_node", ""),
            ))
            expected_missing = {str(item) for item in spec.get("expected_missing", [])}
            actual_missing = set(incomplete.get("missing_block_required_traces", []))
            complete_ok = bool(complete.get("ok"))
            incomplete_fails = not bool(incomplete.get("ok"))
            missing_ok = expected_missing.issubset(actual_missing)
            checks.append({
                "name": name,
                "ok": complete_ok and incomplete_fails and missing_ok,
                "complete_ok": complete_ok,
                "incomplete_fails": incomplete_fails,
                "expected_missing": sorted(expected_missing),
                "actual_missing": sorted(actual_missing),
                "missing_ok": missing_ok,
            })
        except Exception as exc:
            checks.append({"name": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
    return checks


def _operation_drill_lessons(results: list[dict[str, Any]]) -> list[str]:
    lessons: list[str] = []
    for row in results:
        if row["ok"]:
            lessons.append(f"Read {row['name']} as {row['recognized_topology']} from topology alone.")
        else:
            lessons.append(
                f"Weak read {row['name']}: expected {row['expected_topology']}, "
                f"got {row['recognized_topology']}, output {row.get('recognized_output_node')}, "
                f"missing {row['missing_concepts']}."
            )
    return lessons[-24:]


def _operation_next_training_focus(
    results: list[dict[str, Any]],
    asc_cir_pair_checks: list[dict[str, Any]] | None = None,
) -> list[str]:
    focus: list[str] = []
    for row in results:
        if not row["topology_ok"]:
            focus.append(f"Add recognizer coverage for {row['expected_topology']}.")
        if not row.get("output_node_ok", True):
            focus.append(
                f"Teach output-node selection for {row['name']}: expected {row.get('expected_output_node')}, "
                f"got {row.get('recognized_output_node')}."
            )
        for concept in row["missing_concepts"]:
            focus.append(f"Make explanations explicitly mention {concept}.")
    if focus:
        return focus
    topologies = {str(row.get("recognized_topology", "")) for row in results}
    names = {str(row.get("name", "")) for row in results}
    if any(not row.get("ok") and not row.get("skipped") for row in asc_cir_pair_checks or []):
        focus.append("Repair ASC/CIR paired reading so schematic geometry and netlist connectivity explain identically.")
    if "opamp_feedback_compensation" not in topologies:
        focus.append("Add feedback-compensation drills where the same RC part is a signal filter in one circuit and a loop-compensation pole in another.")
    if not {"mosfet_common_source", "mosfet_source_follower"}.issubset(topologies):
        focus.append("Add MOSFET/JFET small-signal stages and distinguish source follower versus common-source operation.")
    if "loaded_rc_lowpass" not in topologies:
        focus.append("Add cascaded loading drills where a second stage changes the first stage's pole or DC gain.")
    if "same_chain_internal_filter_node" not in names:
        focus.append("Add false-positive drills where the same schematic is read differently depending on requested output node.")
    if not focus:
        focus.extend([
            "Add quantitative waveform-shape checks: sign/phase, monotonic settling, ripple, and switch-state timing should match the operation reading.",
            "Add loop-stability drills: distinguish signal filtering, feedback compensation, and parasitic poles.",
            "Add hierarchical subcircuit drills: read local function of each block before flattening the whole circuit.",
        ])
    return focus
