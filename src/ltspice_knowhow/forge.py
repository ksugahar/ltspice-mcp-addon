"""Offline circuit-topology forge: mutation operators and contract drills.

This module goes one step beyond selecting a known template.  It takes a
plausible first-pass seed, applies small typed topology mutations, maps every
mutation onto the seed's operation blocks, and derives the RAW/.measure plan
that a later simulator run must satisfy before any candidate is promoted.

Everything here is static and self-contained: seeds are generated from
first-order design equations, netlists are checked with ``ltspice_knowhow``'s own
lint/conversion stack, and operation blocks are compared with
``ltspice_knowhow.operation_reading``.  Running LTspice is left to the caller;
:func:`circuit_evaluate_mutation_measure_log` scores the resulting ``.log``.

The forge never claims that a candidate is novel or patentable.  It keeps a
traceable trail of unusual but checkable candidates for human review.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path
import re
from typing import Any, Callable

from ._forge_helpers import (
    _eng,
    _extract_current,
    _extract_frequency,
    _extract_resistance,
    _extract_voltage_ratio,
    _operation_block_plan_for_topology,
    _topology_generation_contract,
    _validate_generation_contract_against_schema,
    _validate_operation_block_plan,
)

from .forge_history import ForgeTrialHistory

# ---------------------------------------------------------------------------
# Seed templates
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SeedTemplate:
    """Reusable topology template used as a forge seed."""

    key: str
    title: str
    summary: str
    keywords: tuple[str, ...]
    ports: tuple[str, ...]
    strengths: tuple[str, ...]
    cautions: tuple[str, ...]
    builder: Callable[[str, str], dict[str, Any]]


def _check_netlist(netlist: str) -> dict[str, Any]:
    try:
        from .cli import check_text

        info, warn = check_text(netlist, "cir", None, use_ltspice=False)
        return {"ok": not warn, "info": info, "warnings": warn}
    except Exception as exc:  # pragma: no cover - defensive boundary
        return {"ok": False, "info": [], "warnings": [f"{type(exc).__name__}: {exc}"]}


def _convert_netlist_to_asc(netlist: str) -> dict[str, Any]:
    try:
        from .conversion import netlist_to_asc

        return {"ok": True, "asc_text": netlist_to_asc(netlist)}
    except Exception as exc:  # pragma: no cover - defensive boundary
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _schema_from_netlist(netlist: str) -> dict[str, Any]:
    """Build a structured schema (component instances + nets) from a netlist."""
    components = _component_table(netlist)
    instances: list[dict[str, Any]] = []
    nets: dict[str, list[str]] = {}
    for ref, record in components.items():
        nodes = list(record.get("nodes", []))
        instances.append({
            "name": ref,
            "prefix": record.get("prefix", ""),
            "value": record.get("value", ""),
            "nodes": nodes,
        })
        for pin_index, node in enumerate(nodes, start=1):
            nets.setdefault(node, []).append(f"{ref}:{pin_index}")
    return {
        "componentInstances": instances,
        "nets": [{"name": name, "pins": pins} for name, pins in nets.items()],
    }


def _design(
    netlist: str,
    assumptions: list[str],
    calculations: dict[str, Any],
    design_notes: list[str],
) -> dict[str, Any]:
    return {
        "netlist": netlist,
        "schema": _schema_from_netlist(netlist),
        "assumptions": assumptions,
        "calculations": calculations,
        "design_notes": design_notes,
    }


def _build_rc_lowpass(goal: str, constraints: str) -> dict[str, Any]:
    fc = _extract_frequency(goal, constraints, default=1_000.0)
    r = _extract_resistance(goal, constraints, default=10_000.0)
    c = 1.0 / (2.0 * math.pi * r * fc)
    netlist = "\n".join([
        "* Forge seed: RC low-pass filter",
        "V1 in 0 AC 1",
        f"R1 in out {_eng(r, 'ohm')}",
        f"C1 out 0 {_eng(c, 'F')}",
        f".ac dec 50 {_eng(max(fc / 100.0, 1.0), 'Hz')} {_eng(fc * 100.0, 'Hz')}",
        ".end",
    ])
    return _design(
        netlist,
        assumptions=[f"Target cutoff assumed {fc:.6g} Hz.", "Source and load impedance are ignored."],
        calculations={"R_ohm": r, "C_farad": c, "fc_hz": fc},
        design_notes=["fc = 1 / (2 pi R C); buffer the output if the load is not much larger than R1."],
    )


def _build_rc_highpass(goal: str, constraints: str) -> dict[str, Any]:
    fc = _extract_frequency(goal, constraints, default=1_000.0)
    r = _extract_resistance(goal, constraints, default=10_000.0)
    c = 1.0 / (2.0 * math.pi * r * fc)
    netlist = "\n".join([
        "* Forge seed: RC high-pass filter",
        "V1 in 0 AC 1",
        f"C1 in out {_eng(c, 'F')}",
        f"R1 out 0 {_eng(r, 'ohm')}",
        f".ac dec 50 {_eng(max(fc / 100.0, 1.0), 'Hz')} {_eng(fc * 100.0, 'Hz')}",
        ".end",
    ])
    return _design(
        netlist,
        assumptions=[f"Target cutoff assumed {fc:.6g} Hz.", "Load impedance is assumed high relative to R1."],
        calculations={"R_ohm": r, "C_farad": c, "fc_hz": fc},
        design_notes=["fc = 1 / (2 pi R C); bias the next stage explicitly after AC coupling."],
    )


def _build_voltage_divider(goal: str, constraints: str) -> dict[str, Any]:
    vin, vout = _extract_voltage_ratio(goal, constraints)
    r_bottom = _extract_resistance(goal, constraints, default=10_000.0)
    if vin > vout > 0:
        r_top = r_bottom * (vin / vout - 1.0)
    else:
        r_top = r_bottom
        vin = vin or 5.0
        vout = vin / 2.0
    ratio = r_bottom / (r_top + r_bottom)
    netlist = "\n".join([
        "* Forge seed: resistive voltage divider",
        f"V1 in 0 DC {vin:.6g}",
        f"R1 in out {_eng(r_top, 'ohm')}",
        f"R2 out 0 {_eng(r_bottom, 'ohm')}",
        ".op",
        ".end",
    ])
    return _design(
        netlist,
        assumptions=[f"Input {vin:.6g} V, output target {vout:.6g} V, negligible load current."],
        calculations={"R_top_ohm": r_top, "R_bottom_ohm": r_bottom, "ratio": ratio},
        design_notes=["Lower resistor values stiffen the output but increase quiescent loss."],
    )


def _pwm_softstart_expr(period: float, duty: float, soft_start: float) -> str:
    """Behavioral PWM gate source whose duty ramps linearly to ``duty``."""
    period_s = _eng(period, "s")
    soft_start_s = _eng(soft_start, "s")
    duty_control = f"{duty:.8g}*min(time/{soft_start_s},1)"
    return f"V=if((time/{period_s}-floor(time/{period_s}))<{duty_control},10,0)"


def _build_buck_converter(goal: str, constraints: str) -> dict[str, Any]:
    vin, vout = _extract_voltage_ratio(goal, constraints)
    if vin <= vout:
        vin, vout = 24.0, 5.0
    iout = _extract_current(goal, constraints, default=1.0)
    fsw = _extract_frequency(goal, constraints, default=100_000.0)
    period = 1.0 / fsw
    r_load = max(vout / max(iout, 1e-3), 0.05)
    switch_r_on = 0.05
    diode_drop_est = 0.55
    l_dcr = max(0.02, min(0.25, 0.08 / max(iout, 0.2)))
    # Volt-second balance including diode drop and conduction losses.
    duty = (vout + iout * l_dcr + diode_drop_est) / max(vin - iout * switch_r_on + diode_drop_est, 1e-3)
    duty = min(0.85, max(0.05, duty))
    ripple_fraction = 0.2
    delta_i = max(iout * ripple_fraction, 0.1)
    inductance = max((vin - vout) * duty / (delta_i * fsw), 1e-6)
    ripple_v_target = max(vout * 0.01, 0.02)
    capacitance = max(delta_i / (8.0 * fsw * ripple_v_target), 10e-6)
    c_esr = max(0.015, min(0.15, ripple_v_target / max(delta_i, 0.1)))
    soft_start = max(1.0e-3, min(5.0e-3, 200.0 * period))
    tstop = max(500.0 * period, 5e-3, soft_start * 4.0)
    maxstep = period / 80.0
    netlist = "\n".join([
        "* Forge seed: asynchronous PWM buck converter with soft-start",
        f"VIN vin 0 DC {vin:.6g}",
        f"BSS gate 0 {_pwm_softstart_expr(period, duty, soft_start)}",
        "SMAIN vin sw gate 0 SW_MAIN",
        f"L1 sw lx {_eng(inductance, 'H')}",
        f"RL1 lx out {_eng(l_dcr, 'ohm')}",
        f"RCOUT out cout {_eng(c_esr, 'ohm')}",
        f"COUT cout 0 {_eng(capacitance, 'F')}",
        f"RLOAD out 0 {_eng(r_load, 'ohm')}",
        "D1 0 sw DFREE",
        f".model SW_MAIN SW(Ron={_eng(switch_r_on, 'ohm')} Roff=10Meg Vt=4 Vh=0.5)",
        ".model DFREE D(Is=20n Rs=35m N=1.2 Cjo=120p Tt=30n)",
        f".tran 0 {_eng(tstop, 's')} 0 {_eng(maxstep, 's')} startup",
        ".save V(vin) V(sw) V(out) V(cout) V(gate) I(L1) I(VIN) I(SMAIN) I(D1)",
        ".end",
    ])
    return _design(
        netlist,
        assumptions=[
            f"Input/output target assumed {vin:.6g} V -> {vout:.6g} V.",
            f"Load current assumed {iout:.6g} A, so RLOAD={r_load:.6g} ohm.",
            f"Open-loop duty {duty:.3f} ramped in over {soft_start * 1e3:.4g} ms.",
            f"Switching frequency assumed {fsw:.6g} Hz.",
        ],
        calculations={
            "vin_v": vin,
            "vout_target_v": vout,
            "iout_a": iout,
            "rload_ohm": r_load,
            "fsw_hz": fsw,
            "duty": duty,
            "period_s": period,
            "inductor_h": inductance,
            "target_inductor_ripple_a": delta_i,
            "cout_f": capacitance,
            "soft_start_s": soft_start,
            "switch_ron_ohm": switch_r_on,
            "diode_drop_est_v": diode_drop_est,
            "l_dcr_ohm": l_dcr,
            "cout_esr_ohm": c_esr,
        },
        design_notes=[
            "Duty is seeded from average inductor voltage with diode drop and conduction-loss terms.",
            "L is sized for about 20% peak-to-peak ripple; COUT from the triangular ripple estimate.",
            "Open-loop seed only: a real supply needs feedback, current limit and thermal checks.",
        ],
    )


def _build_boost_converter(goal: str, constraints: str) -> dict[str, Any]:
    vin, vout = _extract_voltage_ratio(goal, constraints)
    if vin >= vout:
        vin, vout = 12.0, 24.0
    iout = _extract_current(goal, constraints, default=1.0)
    fsw = _extract_frequency(goal, constraints, default=100_000.0)
    period = 1.0 / fsw
    r_load = max(vout / max(iout, 1e-3), 0.05)
    diode_drop_est = 0.45
    duty = 1.0 - vin / max(vout + diode_drop_est, vin + 1e-9)
    duty = max(0.05, min(0.88, duty))
    input_current = iout / max(1.0 - duty, 0.05)
    delta_i = max(0.3 * input_current, 0.1)
    inductance = max(vin * duty / (delta_i * fsw), 1e-6)
    ripple_v_target = max(vout * 0.01, 0.02)
    capacitance = max(iout * duty / (fsw * ripple_v_target), 10e-6)
    cout_esr = max(0.01, min(0.1, ripple_v_target / max(input_current + 0.5 * delta_i, 0.1)))
    inductor_dcr = max(0.02, min(0.2, 0.05 / max(input_current, 0.25)))
    soft_start = max(1.0e-3, min(5.0e-3, 300.0 * period))
    tstop = max(600.0 * period, 5e-3, soft_start * 4.0)
    maxstep = period / 80.0
    netlist = "\n".join([
        "* Forge seed: soft-start PWM boost converter",
        f"VIN vin 0 DC {vin:.6g}",
        f"BSS gate 0 {_pwm_softstart_expr(period, duty, soft_start)}",
        f"L1 vin lsw {_eng(inductance, 'H')}",
        f"RL1 lsw sw {_eng(inductor_dcr, 'ohm')}",
        "SMAIN sw 0 gate 0 SW_MAIN",
        "D1 sw out DFAST",
        f"RCOUT out cout {_eng(cout_esr, 'ohm')}",
        f"COUT cout 0 {_eng(capacitance, 'F')}",
        f"RLOAD out 0 {_eng(r_load, 'ohm')}",
        ".model SW_MAIN SW(Ron=45m Roff=20Meg Vt=4 Vh=0.4)",
        ".model DFAST D(Is=10n Rs=40m N=1.15 Cjo=80p Tt=20n)",
        f".tran 0 {_eng(tstop, 's')} 0 {_eng(maxstep, 's')} startup",
        ".save V(vin) V(sw) V(out) V(gate) I(L1) I(VIN) I(SMAIN) I(D1)",
        ".end",
    ])
    return _design(
        netlist,
        assumptions=[
            f"Input/output target assumed {vin:.6g} V -> {vout:.6g} V.",
            f"Load current assumed {iout:.6g} A, so RLOAD={r_load:.6g} ohm.",
            f"PWM duty {duty:.4f} ramped in over {soft_start * 1e3:.4g} ms.",
            f"Switching frequency assumed {fsw:.6g} Hz.",
        ],
        calculations={
            "vin_v": vin,
            "vout_target_v": vout,
            "iout_a": iout,
            "rload_ohm": r_load,
            "fsw_hz": fsw,
            "period_s": period,
            "duty": duty,
            "input_current_seed_a": input_current,
            "target_inductor_ripple_a": delta_i,
            "inductor_h": inductance,
            "inductor_dcr_ohm": inductor_dcr,
            "cout_f": capacitance,
            "cout_esr_ohm": cout_esr,
            "soft_start_s": soft_start,
            "diode_drop_est_v": diode_drop_est,
        },
        design_notes=[
            "Duty follows D = 1 - Vin / (Vout + Vdiode); input current is Iout / (1 - D).",
            "L is sized for about 30% input-current ripple; COUT from Iout * D / (fsw * dV).",
            "Soft-start ramps duty linearly because an open-loop boost step overshoots strongly.",
            "Open-loop seed only: a real supply needs feedback, current limit and switch-stress checks.",
        ],
    )


def _templates() -> dict[str, SeedTemplate]:
    return {
        "rc_lowpass": SeedTemplate(
            key="rc_lowpass",
            title="Passive RC low-pass filter",
            summary="One-pole low-pass seed for noise reduction and bandwidth limiting.",
            keywords=("lowpass", "low-pass", "lp", "filter", "noise", "cutoff", "anti-alias"),
            ports=("in", "out", "0"),
            strengths=("minimal", "stable", "easy to simulate"),
            cautions=("load impedance changes cutoff", "one pole gives only -20 dB/dec"),
            builder=_build_rc_lowpass,
        ),
        "rc_highpass": SeedTemplate(
            key="rc_highpass",
            title="Passive RC high-pass filter",
            summary="One-pole high-pass seed for AC coupling and DC blocking.",
            keywords=("highpass", "high-pass", "hp", "ac coupling", "dc block", "filter"),
            ports=("in", "out", "0"),
            strengths=("minimal", "removes DC offset", "easy to tune"),
            cautions=("source/load impedance changes cutoff", "one pole gives only +20 dB/dec"),
            builder=_build_rc_highpass,
        ),
        "voltage_divider": SeedTemplate(
            key="voltage_divider",
            title="Resistive voltage divider",
            summary="Two-resistor divider seed for sensing or bias generation.",
            keywords=("divider", "divide", "scale", "adc", "sense", "bias", "attenuate"),
            ports=("in", "out", "0"),
            strengths=("simple", "predictable ratio"),
            cautions=("wastes DC current", "needs a buffer for low-impedance loads"),
            builder=_build_voltage_divider,
        ),
        "buck_converter": SeedTemplate(
            key="buck_converter",
            title="Asynchronous PWM buck converter seed",
            summary="Step-down switching seed with switch, freewheel diode, L/C output filter, DCR/ESR and load.",
            keywords=(
                "buck", "step-down", "converter", "switching", "regulator",
                "pwm", "ripple", "power",
            ),
            ports=("vin", "sw", "out", "0"),
            strengths=("power stage is explicit", "transient-ready", "includes DCR/ESR seeds"),
            cautions=("open-loop PWM seed", "needs current limit and feedback", "layout parasitics matter"),
            builder=_build_buck_converter,
        ),
        "boost_converter": SeedTemplate(
            key="boost_converter",
            title="Soft-start PWM boost converter seed",
            summary="Step-up switching seed with a linearly ramped duty, diode rectifier, output RC and load.",
            keywords=(
                "boost", "step-up", "converter", "switching", "regulator",
                "pwm", "soft-start", "soft start", "overshoot", "ripple", "power",
            ),
            ports=("vin", "sw", "out", "0"),
            strengths=("soft-start is explicit", "transient-ready", "startup overshoot is observable"),
            cautions=("behavioral PWM seed", "needs feedback and current limit", "switch stress not signed off"),
            builder=_build_boost_converter,
        ),
    }


_TOPOLOGY_ALIASES = {
    "lowpass": "rc_lowpass",
    "low_pass": "rc_lowpass",
    "highpass": "rc_highpass",
    "high_pass": "rc_highpass",
    "divider": "voltage_divider",
    "buck": "buck_converter",
    "step_down": "buck_converter",
    "stepdown": "buck_converter",
    "boost": "boost_converter",
    "step_up": "boost_converter",
    "stepup": "boost_converter",
}


def _score_template(template: SeedTemplate, text: str) -> tuple[float, list[str]]:
    matched = [kw for kw in template.keywords if kw in text]
    score = float(len(matched))
    if template.key.replace("_", " ") in text:
        score += 2.0
    if template.key in text:
        score += 2.0
    return score, matched


def circuit_forge_suggest_topologies(
    goal: str,
    constraints: str = "",
    limit: int = 5,
) -> dict[str, Any]:
    """Rank forge seed topologies for a design goal by keyword match.

    Every candidate carries its machine-readable operation-block plan and
    generation contract so the selected seed can be validated before mutation.
    """
    text = f"{goal} {constraints}".lower()
    templates = _templates()
    candidates: list[dict[str, Any]] = []
    for template in templates.values():
        score, matched = _score_template(template, text)
        if score > 0:
            candidates.append(_suggestion_row(template, score, matched))
    if not candidates:
        candidates = [_suggestion_row(templates["rc_lowpass"], 0.1, [])]
    candidates.sort(key=lambda item: item["score"], reverse=True)
    limit = max(1, min(int(limit), len(candidates)))
    return {
        "goal": goal,
        "constraints": constraints,
        "candidates": candidates[:limit],
        "workflow": [
            "choose topology",
            "generate first-pass SPICE seed",
            "check netlist and operation-block contract",
            "apply typed mutation operators",
            "simulate and score RAW/.measure evidence",
        ],
    }


def _suggestion_row(template: SeedTemplate, score: float, matched: list[str]) -> dict[str, Any]:
    return {
        "topology": template.key,
        "title": template.title,
        "score": round(score, 3),
        "matched_keywords": matched,
        "summary": template.summary,
        "ports": list(template.ports),
        "operation_block_plan": _operation_block_plan_for_topology(template.key),
        "generation_contract": _topology_generation_contract(template.key),
        "strengths": list(template.strengths),
        "cautions": list(template.cautions),
    }


def _resolve_topology(topology: str, goal: str, constraints: str) -> str:
    templates = _templates()
    if topology:
        key = topology.strip().lower().replace("-", "_").replace(" ", "_")
        key = _TOPOLOGY_ALIASES.get(key, key)
        if key in templates:
            return key
    return circuit_forge_suggest_topologies(goal, constraints, limit=1)["candidates"][0]["topology"]


def circuit_forge_seed_circuit(
    goal: str,
    constraints: str = "",
    topology: str = "",
    include_asc: bool = True,
) -> dict[str, Any]:
    """Generate a first-pass seed circuit with its operation-block contract.

    Returns the netlist, a structured schema derived from it, the
    operation-block plan, the generation-contract validation against the
    schema, an offline netlist check and (optionally) the converted ``.asc``.
    """
    selected = _resolve_topology(topology, goal, constraints)
    template = _templates()[selected]
    design = template.builder(goal, constraints)
    netlist = design["netlist"]
    plan = _operation_block_plan_for_topology(selected)
    result: dict[str, Any] = {
        "goal": goal,
        "constraints": constraints,
        "topology": selected,
        "title": template.title,
        "operation_block_plan": plan,
        "generation_contract": _topology_generation_contract(selected),
        "netlist": netlist,
        "structured_schema": design["schema"],
        "assumptions": design["assumptions"],
        "calculations": design["calculations"],
        "design_notes": design["design_notes"],
        "generation_contract_validation": _validate_generation_contract_against_schema(
            plan, design["schema"],
        ),
    }
    if include_asc:
        result["asc"] = _convert_netlist_to_asc(netlist)
    result["check"] = _check_netlist(netlist)
    return result


def circuit_run_topology_generation_contract_drill(max_cases: int = 3) -> dict[str, Any]:
    """Run static drills for spec-to-topology generation contracts.

    Topology suggestions must carry a machine-readable operation-block plan,
    and the generated first-pass netlist must carry the same plan, resolve
    every port and probe, and reject a deliberately broken plan.
    """
    cases = [
        {
            "name": "boost_spec_returns_power_stage_block_plan",
            "goal": "12V to 18V boost converter with low ripple",
            "constraints": "load 1A switching frequency 150kHz",
            "expected_topology": "boost_converter",
            "required_blocks": {"excitation_input", "control_drive", "switching_energy_storage", "rectification_transfer", "output_filter_load"},
        },
        {
            "name": "buck_spec_returns_freewheel_block_plan",
            "goal": "24V to 5V buck converter for 2A load",
            "constraints": "switching regulator low ripple",
            "expected_topology": "buck_converter",
            "required_blocks": {"excitation_input", "control_drive", "switching_power_core", "freewheel_rectification", "output_filter_load"},
        },
        {
            "name": "filter_spec_returns_passive_state_block_plan",
            "goal": "1 kHz low-pass filter",
            "constraints": "10k source-friendly passive seed",
            "expected_topology": "rc_lowpass",
            "required_blocks": {"excitation_input", "passive_filter_state", "output_load_boundary"},
        },
    ][:max(1, min(int(max_cases), 3))]
    results: list[dict[str, Any]] = []
    for case in cases:
        suggestions = circuit_forge_suggest_topologies(case["goal"], case["constraints"], limit=5)
        selected_candidate = next(
            (
                item for item in suggestions.get("candidates", [])
                if item.get("topology") == case["expected_topology"]
            ),
            suggestions.get("candidates", [{}])[0],
        )
        invented = circuit_forge_seed_circuit(
            case["goal"],
            case["constraints"],
            topology=case["expected_topology"],
            include_asc=False,
        )
        candidate_plan = selected_candidate.get("operation_block_plan", [])
        invented_plan = invented.get("operation_block_plan", [])
        candidate_contract = _validate_operation_block_plan(candidate_plan)
        invented_contract = _validate_operation_block_plan(invented_plan)
        artifact_contract = invented.get("generation_contract_validation", {})
        invalid_plan = json.loads(json.dumps(invented_plan))
        if invalid_plan:
            invalid_plan[0]["required_ports"] = list(invalid_plan[0].get("required_ports", [])) + ["ghost_port"]
        negative_artifact_contract = _validate_generation_contract_against_schema(
            invalid_plan,
            invented.get("structured_schema", {}),
        )
        candidate_block_ids = {str(block.get("id", "")) for block in candidate_plan if isinstance(block, dict)}
        invented_block_ids = {str(block.get("id", "")) for block in invented_plan if isinstance(block, dict)}
        missing_required = sorted(set(case["required_blocks"]) - invented_block_ids)
        check_ok = bool(invented.get("check", {}).get("ok", False))
        ok = (
            selected_candidate.get("topology") == case["expected_topology"]
            and candidate_contract["ok"]
            and invented_contract["ok"]
            and artifact_contract.get("ok") is True
            and negative_artifact_contract.get("ok") is False
            and not missing_required
            and candidate_block_ids == invented_block_ids
            and check_ok
        )
        results.append({
            "name": case["name"],
            "ok": ok,
            "expected_topology": case["expected_topology"],
            "suggested_topology": selected_candidate.get("topology"),
            "candidate_contract": candidate_contract,
            "invented_contract": invented_contract,
            "artifact_contract": artifact_contract,
            "negative_artifact_contract": negative_artifact_contract,
            "candidate_block_ids": sorted(candidate_block_ids),
            "invented_block_ids": sorted(invented_block_ids),
            "missing_required_blocks": missing_required,
            "netlist_check_ok": check_ok,
            "netlist_check_warnings": invented.get("check", {}).get("warnings", []),
        })
    failed = [row for row in results if not row["ok"]]
    return {
        "ok": not failed,
        "case_count": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "results": results,
        "next_training_focus": (
            ["Attach these operation-block plans to generated topology mutation candidates before RAW validation."]
            if not failed else
            ["Repair spec-to-topology generation contracts before treating candidates as forge seeds."]
        ),
    }


# ---------------------------------------------------------------------------
# Forge: seed -> typed mutations -> static contracts
# ---------------------------------------------------------------------------

def circuit_forge_invention_candidates(
    goal: str = "12V to 24V boost converter stress audit low ripple",
    constraints: str = "load 1A switching frequency 150kHz",
    topology: str = "",
    max_candidates: int = 6,
    include_artifacts: bool = False,
    prior_art_notes: list[str] | None = None,
) -> str:
    """Generate topology-mutated candidates with static contracts (offline).

    Args:
        goal: Natural-language target circuit.
        constraints: Design constraints such as load current and frequency.
        topology: Optional seed topology.  Empty means keyword resolution.
        max_candidates: Maximum mutated candidates to return.
        include_artifacts: Include full netlist, ASC text and the netlist
            with mutation ``.save``/``.meas`` directives in each candidate.
        prior_art_notes: Optional caller-supplied prior-art text snippets.
            A mutation family mentioned there gets a novelty penalty.

    Returns:
        JSON with the seed, novelty-ranked candidates, block deltas, RAW
        validation plans and the next move.  No simulator is run; run each
        ``simulation_netlist`` yourself and score the ``.log`` with
        :func:`circuit_evaluate_mutation_measure_log`.
    """
    timestamp = datetime.now().isoformat(timespec="seconds")
    max_candidates = max(1, min(int(max_candidates), 12))
    seed = circuit_forge_seed_circuit(goal, constraints, topology=topology, include_asc=True)
    seed_topology = str(seed.get("topology") or topology or "")
    seed_netlist = str(seed.get("netlist", ""))
    calculators = seed.get("calculations", {})
    operation_block_plan = seed.get("operation_block_plan", [])
    generation_contract = seed.get("generation_contract", {})
    generation_contract_validation = seed.get("generation_contract_validation", {})
    operation_block_ids = [
        str(block.get("id", ""))
        for block in operation_block_plan
        if isinstance(block, dict) and block.get("id")
    ]
    operation_block_contract_ok = bool(generation_contract_validation.get("ok"))
    prior_art = {"matches": [str(note) for note in (prior_art_notes or []) if str(note).strip()]}
    mutations = _mutate_seed(seed_topology, seed_netlist, calculators)
    baseline_signature = _netlist_signature(seed_netlist)

    candidates: list[dict[str, Any]] = []
    for mutation in mutations[:max_candidates]:
        netlist = mutation["netlist"]
        check = _check_netlist(netlist)
        asc = _convert_netlist_to_asc(netlist)
        signature = _netlist_signature(netlist)
        novelty = _novelty_score(
            mutation=mutation,
            baseline_signature=baseline_signature,
            candidate_signature=signature,
            prior_art=prior_art,
        )
        mutation_block_delta = _mutation_block_delta(
            mutation=mutation,
            baseline_netlist=seed_netlist,
            candidate_netlist=netlist,
            seed_block_ids=operation_block_ids,
        )
        mutation_block_delta_validation = _validate_mutation_block_delta_against_netlist(
            mutation_block_delta,
            netlist,
            operation_block_ids,
        )
        mutation_raw_validation_plan = _mutation_raw_validation_plan(
            mutation_block_delta,
            mutation_block_delta_validation,
        )
        mutation_raw_validation_plan_validation = _validate_mutation_raw_validation_plan_against_netlist(
            mutation_raw_validation_plan,
            mutation_block_delta,
            netlist,
        )
        item: dict[str, Any] = {
            "name": mutation["name"],
            "family": mutation["family"],
            "hypothesis": mutation["hypothesis"],
            "mutation_notes": mutation["notes"],
            "mutation_calculations": mutation.get("calculations", calculators),
            "mutation_block_delta": mutation_block_delta,
            "mutation_block_delta_validation": mutation_block_delta_validation,
            "mutation_raw_validation_plan": mutation_raw_validation_plan,
            "mutation_raw_validation_plan_validation": mutation_raw_validation_plan_validation,
            "novelty": novelty,
            "check_ok": check.get("ok"),
            "check_warnings": check.get("warnings", []),
            "asc_ok": asc.get("ok"),
            "signature": signature,
            "topology": seed_topology,
            "operation_block_plan": operation_block_plan,
            "operation_block_ids": operation_block_ids,
            "generation_contract": generation_contract,
            "generation_contract_validation": generation_contract_validation,
            "operation_block_contract_ok": operation_block_contract_ok,
            "forge_score": novelty["score"],
        }
        if include_artifacts:
            item["netlist"] = netlist
            item["asc_text"] = asc.get("asc_text")
            item["simulation_netlist"] = _netlist_with_measure_directives(
                netlist,
                mutation_raw_validation_plan
                if mutation_raw_validation_plan_validation.get("ok") else {},
            )
        candidates.append(item)

    candidates.sort(key=lambda item: item.get("forge_score", 0.0), reverse=True)
    result = {
        "ok": True,
        "timestamp": timestamp,
        "goal": goal,
        "constraints": constraints,
        "seed_topology": seed_topology,
        "operation_block_plan": operation_block_plan,
        "operation_block_ids": operation_block_ids,
        "generation_contract": generation_contract,
        "generation_contract_validation": generation_contract_validation,
        "baseline": {
            "check_ok": seed.get("check", {}).get("ok"),
            "asc_ok": seed.get("asc", {}).get("ok"),
            "calculations": calculators,
            "signature": baseline_signature,
            "operation_block_contract_ok": operation_block_contract_ok,
            "operation_block_count": len(operation_block_ids),
        },
        "prior_art_summary": {"count": len(prior_art["matches"]), "source": "caller-supplied notes"},
        "candidates": candidates,
        "next_invention_move": _next_invention_move(candidates),
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


def circuit_evaluate_mutation_measure_log(
    raw_validation_plan: dict[str, Any],
    log_text: str,
) -> dict[str, Any]:
    """Score an LTspice ``.log`` against a candidate's mutation RAW plan.

    Parses ``.meas`` rows with :func:`ltspice_knowhow.measure.summarize_measure_log`
    and applies the three measured gates: every planned measure present,
    every mutation probe active, and family-specific consistency (for
    example series-current continuity through an RC snubber).
    """
    from .measure import summarize_measure_log

    summary = summarize_measure_log(log_text)
    results = _mutation_measure_results_from_rows(summary.get("measures", []), raw_validation_plan)
    activity = _mutation_measure_activity_from_results(results, raw_validation_plan)
    consistency = _mutation_measure_family_consistency_from_results(results, raw_validation_plan)
    return {
        "ok": bool(results.get("ok")) and bool(activity.get("ok")) and bool(consistency.get("ok")),
        "family": raw_validation_plan.get("family") if isinstance(raw_validation_plan, dict) else "",
        "mutation_measure_results": results,
        "mutation_measure_activity": activity,
        "mutation_measure_family_consistency": consistency,
        "log_warnings": summary.get("warnings", []),
    }


# Bump this when mutation-log scoring semantics change.
_MUTATION_LOG_EVALUATOR = "mutation_measure_log/v1"


def circuit_evaluate_mutation_trial(
    history: ForgeTrialHistory,
    netlist: str,
    parameters: dict[str, Any],
    conditions: dict[str, Any],
    raw_validation_plan: dict[str, Any],
    *,
    log_text: str | None = None,
    artifacts: dict[str, str] | None = None,
) -> dict[str, Any] | None:
    """Reuse a trial or score and save a caller-supplied measurement log.

    Call without a log before running the simulator. A missing or failed
    result returns None. Supply the finished log and solver/model provenance
    in conditions. A passing retry can replace a failed result.
    """
    identity_conditions = {
        "evaluator": _MUTATION_LOG_EVALUATOR,
        "run": conditions,
        "validation_plan": raw_validation_plan,
    }
    cached = history.lookup(netlist, parameters, identity_conditions)
    if cached is not None and cached["verdict"].get("ok") is True:
        return cached
    if log_text is None:
        return None
    if not log_text.strip():
        raise ValueError("completed trial requires a non-empty measurement log")
    verdict = circuit_evaluate_mutation_measure_log(raw_validation_plan, log_text)
    measurements = {
        row["id"]: row["value"]
        for row in verdict["mutation_measure_results"].get("measures", [])
    }
    return history.record(
        netlist, parameters, identity_conditions,
        measurements=measurements, verdict=verdict, artifacts=artifacts or {},
    )


def circuit_mutation_sweep_plan(
    candidate: dict[str, Any],
    sweep_points: int = 3,
    apply_to_netlist: bool = True,
) -> dict[str, Any]:
    """Plan a bounded parameter sweep for one forge candidate (not executed).

    With ``apply_to_netlist`` and a candidate that carries ``netlist`` (use
    ``include_artifacts=True``), each point also gets the rewritten netlist
    with the candidate's ``.save``/``.meas`` directives attached.
    """
    plan = _mutation_sweep_plan(candidate, max(1, min(int(sweep_points), 7)))
    if not apply_to_netlist or not plan.get("ok") or not candidate.get("netlist"):
        return plan
    raw_plan = candidate.get("mutation_raw_validation_plan", {})
    for point in plan.get("points", []):
        applied = _apply_sweep_point(str(candidate.get("netlist", "")), point)
        point["applied"] = applied.get("ok", False)
        if applied.get("ok"):
            point["netlist"] = _netlist_with_measure_directives(
                str(applied["netlist"]),
                raw_plan if isinstance(raw_plan, dict) else {},
            )
        else:
            point["reason"] = applied.get("reason")
    return plan


def _save_report(report: dict[str, Any], save_dir: str, stem: str) -> None:
    if not save_dir:
        return
    path = Path(save_dir)
    path.mkdir(parents=True, exist_ok=True)
    target = path / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{stem}.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report["saved_path"] = str(target)


def circuit_forge_topology_contract_drill(max_cases: int = 2, save_dir: str = "") -> dict[str, Any]:
    """Run static drills that forge candidates preserve block-level contracts.

    Each candidate must keep the seed's operation blocks, map its mutation to
    a known block, resolve every probe, and its RAW plan must reject a set of
    deliberately broken variants (ghost probe, missing trace, ghost measure,
    zero-activity measures, and a snubber series-current mismatch).
    ``save_dir`` optionally writes the JSON report there.
    """
    cases = [
        {
            "name": "boost_forge_candidates_preserve_operation_block_contract",
            "goal": "12V to 18V boost converter with low ripple and stress-aware damping",
            "constraints": "load 1A switching frequency 150kHz",
            "topology": "boost_converter",
            "min_candidates": 3,
        },
        {
            "name": "buck_forge_candidates_preserve_operation_block_contract",
            "goal": "24V to 5V buck converter for 2A load",
            "constraints": "switching regulator low ripple",
            "topology": "buck_converter",
            "min_candidates": 2,
        },
    ][:max(1, min(int(max_cases), 2))]
    results: list[dict[str, Any]] = []
    for case in cases:
        payload = json.loads(circuit_forge_invention_candidates(
            goal=case["goal"],
            constraints=case["constraints"],
            topology=case["topology"],
            max_candidates=3,
            include_artifacts=True,
        ))
        seed_block_ids = list(payload.get("operation_block_ids", []))
        candidates = payload.get("candidates", [])
        candidate_checks: list[dict[str, Any]] = []
        for item in candidates:
            candidate_block_ids = list(item.get("operation_block_ids", []))
            mutation_delta = item.get("mutation_block_delta", {}) or {}
            mutation_delta_validation = item.get("mutation_block_delta_validation", {}) or {}
            added_component_refs = list(mutation_delta.get("added_component_refs", []))
            target_block_id = mutation_delta.get("target_block_id")
            raw_plan = item.get("mutation_raw_validation_plan", {}) or {}
            raw_plan_validation = item.get("mutation_raw_validation_plan_validation", {}) or {}
            invalid_delta = json.loads(json.dumps(mutation_delta))
            invalid_delta["validation_probe_hints"] = list(
                invalid_delta.get("validation_probe_hints", [])
            ) + ["I(GHOST_PROBE)"]
            invalid_delta_validation = _validate_mutation_block_delta_against_netlist(
                invalid_delta,
                str(item.get("netlist", "")),
                seed_block_ids,
            )
            missing_trace_plan = json.loads(json.dumps(raw_plan))
            if missing_trace_plan.get("required_traces"):
                missing_trace_plan["required_traces"] = list(missing_trace_plan["required_traces"])[1:]
            missing_trace_validation = _validate_mutation_raw_validation_plan_against_netlist(
                missing_trace_plan,
                mutation_delta,
                str(item.get("netlist", "")),
            )
            ghost_measure_plan = json.loads(json.dumps(raw_plan))
            ghost_measure_plan["required_traces"] = list(ghost_measure_plan.get("required_traces", [])) + ["I(GHOST_PROBE)"]
            ghost_measure_plan["measure_specs"] = list(ghost_measure_plan.get("measure_specs", [])) + [{
                "id": "ghost_probe_max",
                "probe": "I(GHOST_PROBE)",
                "metric": "max",
                "directive": ".meas TRAN ghost_probe_max MAX I(GHOST_PROBE)",
                "intent": "negative contract probe",
            }]
            ghost_measure_plan["measure_directives"] = list(ghost_measure_plan.get("measure_directives", [])) + [
                ".meas TRAN ghost_probe_max MAX I(GHOST_PROBE)"
            ]
            ghost_measure_validation = _validate_mutation_raw_validation_plan_against_netlist(
                ghost_measure_plan,
                mutation_delta,
                str(item.get("netlist", "")),
            )
            zero_measure_rows = [
                {
                    "id": spec.get("id"),
                    "probe": spec.get("probe"),
                    "metric": spec.get("metric"),
                    "value": 0.0,
                    "line": f"{spec.get('id')}: synthetic zero-activity negative drill",
                }
                for spec in raw_plan.get("measure_specs", [])
                if isinstance(spec, dict)
            ]
            zero_measure_activity = _mutation_measure_activity_from_results(
                {
                    "ok": True,
                    "expected": len(zero_measure_rows),
                    "present": len(zero_measure_rows),
                    "missing": [],
                    "measures": zero_measure_rows,
                },
                raw_plan,
            )
            family_mismatch_rows = _synthetic_family_mismatch_measure_rows(raw_plan)
            family_mismatch_consistency = _mutation_measure_family_consistency_from_results(
                {
                    "ok": True,
                    "expected": len(family_mismatch_rows),
                    "present": len(family_mismatch_rows),
                    "missing": [],
                    "measures": family_mismatch_rows,
                },
                raw_plan,
            )
            family_consistency_rule_count = len(
                family_mismatch_consistency.get("checks", [])
            )
            candidate_checks.append({
                "name": item.get("name"),
                "topology": item.get("topology"),
                "check_ok": item.get("check_ok"),
                "asc_ok": item.get("asc_ok"),
                "operation_block_contract_ok": item.get("operation_block_contract_ok"),
                "generation_contract_ok": item.get("generation_contract_validation", {}).get("ok"),
                "block_ids_match_seed": candidate_block_ids == seed_block_ids,
                "operation_block_count": len(candidate_block_ids),
                "has_generation_contract": bool(item.get("generation_contract")),
                "mutation_block_delta_ok": mutation_delta.get("ok"),
                "mutation_block_delta_validation_ok": mutation_delta_validation.get("ok"),
                "mutation_probe_count": mutation_delta_validation.get("checked_probes"),
                "mutation_delta_validation_warnings": mutation_delta_validation.get("warnings", []),
                "invalid_probe_rejected": invalid_delta_validation.get("ok") is False,
                "mutation_raw_plan_ok": raw_plan.get("ok"),
                "mutation_raw_plan_validation_ok": raw_plan_validation.get("ok"),
                "raw_required_trace_count": len(raw_plan.get("required_traces", [])),
                "raw_measure_spec_count": len(raw_plan.get("measure_specs", [])),
                "missing_trace_rejected": missing_trace_validation.get("ok") is False,
                "ghost_measure_rejected": ghost_measure_validation.get("ok") is False,
                "zero_measure_activity_rejected": (
                    zero_measure_activity.get("ok") is False
                    and len(zero_measure_activity.get("inactive_probes", [])) > 0
                ),
                "zero_measure_inactive_probe_count": len(
                    zero_measure_activity.get("inactive_probes", [])
                ),
                "family_consistency_rule_count": family_consistency_rule_count,
                "family_current_mismatch_rejected": (
                    family_consistency_rule_count == 0
                    or family_mismatch_consistency.get("ok") is False
                ),
                "family_current_mismatch_checks": family_mismatch_consistency.get("checks", []),
                "target_block_id": target_block_id,
                "target_block_known": target_block_id in seed_block_ids,
                "added_component_refs": added_component_refs,
                "added_component_count": len(added_component_refs),
                "added_nodes": mutation_delta.get("added_nodes", []),
                "validation_probe_hints": mutation_delta.get("validation_probe_hints", []),
            })
        failed_candidates = [
            item for item in candidate_checks
            if not (
                item["topology"] == payload.get("seed_topology")
                and item["check_ok"] is True
                and item["asc_ok"] is True
                and item["operation_block_contract_ok"] is True
                and item["generation_contract_ok"] is True
                and item["block_ids_match_seed"] is True
                and item["operation_block_count"] > 0
                and item["has_generation_contract"] is True
                and item["mutation_block_delta_ok"] is True
                and item["mutation_block_delta_validation_ok"] is True
                and item["mutation_probe_count"] > 0
                and item["invalid_probe_rejected"] is True
                and item["mutation_raw_plan_ok"] is True
                and item["mutation_raw_plan_validation_ok"] is True
                and item["raw_required_trace_count"] > 0
                and item["raw_measure_spec_count"] >= item["raw_required_trace_count"]
                and item["missing_trace_rejected"] is True
                and item["ghost_measure_rejected"] is True
                and item["zero_measure_activity_rejected"] is True
                and item["zero_measure_inactive_probe_count"] == item["raw_required_trace_count"]
                and item["family_current_mismatch_rejected"] is True
                and item["target_block_known"] is True
                and item["added_component_count"] > 0
            )
        ]
        ok = (
            payload.get("ok") is True
            and payload.get("seed_topology") == case["topology"]
            and payload.get("generation_contract_validation", {}).get("ok") is True
            and len(candidates) >= int(case["min_candidates"])
            and not failed_candidates
        )
        results.append({
            "name": case["name"],
            "ok": ok,
            "seed_topology": payload.get("seed_topology"),
            "candidate_count": len(candidates),
            "min_candidates": case["min_candidates"],
            "seed_block_ids": seed_block_ids,
            "candidate_checks": candidate_checks,
            "failed_candidates": failed_candidates,
        })
    failed = [row for row in results if not row["ok"]]
    all_candidate_checks = [
        check
        for row in results
        for check in row.get("candidate_checks", [])
    ]
    report = {
        "ok": not failed,
        "case_count": len(results),
        "passed": len(results) - len(failed),
        "failed": len(failed),
        "invalid_probe_rejected": all(
            check.get("invalid_probe_rejected") is True
            for check in all_candidate_checks
        ),
        "missing_trace_rejected": all(
            check.get("missing_trace_rejected") is True
            for check in all_candidate_checks
        ),
        "ghost_measure_rejected": all(
            check.get("ghost_measure_rejected") is True
            for check in all_candidate_checks
        ),
        "zero_measure_activity_rejected": all(
            check.get("zero_measure_activity_rejected") is True
            for check in all_candidate_checks
        ),
        "family_current_mismatch_rejected": all(
            check.get("family_current_mismatch_rejected") is True
            for check in all_candidate_checks
        ),
        "family_consistency_rule_count": sum(
            int(check.get("family_consistency_rule_count") or 0)
            for check in all_candidate_checks
        ),
        "results": results,
        "next_training_focus": (
            ["Run selected mutation_raw_validation_plan measure directives on promoted candidates."]
            if not failed else
            ["Repair forge candidate mutation RAW validation plans before scoring topology mutations."]
        ),
    }
    _save_report(report, save_dir, "forge_topology_contract_drill")
    return report


def circuit_mutation_operator_catalog(topology: str = "") -> str:
    """Describe implemented topology-mutation operators and invention gaps.

    The forge already mutates circuit topology, but useful invention requires
    typed operators, block-local validation probes, RAW/.measure gates, novelty
    triage, and focused parameter sweeps.  This tool exposes that state in a
    machine-readable form so the next loop can add operators deliberately.
    """
    topology_key = topology.strip().lower()
    operators = [
        {
            "family": "boost_rc_snubber",
            "topologies": ["boost_converter"],
            "operation_blocks": ["switching_energy_storage"],
            "mutation": "Add an RC branch from switch node to ground through a snubber node.",
            "added_components": ["RSNUB", "CSNUB"],
            "required_probes": ["I(RSNUB)", "I(CSNUB)", "V(snub)"],
            "validation_gates": [
                "component/node probe resolution",
                ".save plus .meas MAX/MIN/PP coverage",
                "mutation_measure_activity",
                "snubber series-current consistency",
            ],
            "sweep": {
                "enabled": True,
                "strategy": "Sweep snubber impedance while approximately preserving RC time constant.",
                "components": ["RSNUB", "CSNUB"],
                "calculation_keys": ["snubber_r_ohm", "snubber_c_f"],
                "maturity": "verified",
            },
        },
        {
            "family": "boost_post_lc_filter",
            "topologies": ["boost_converter"],
            "operation_blocks": ["output_filter_load", "rectification_transfer"],
            "mutation": "Split rectifier reservoir and load rail with a post-LC section.",
            "added_components": ["LPOST", "RPOST", "CPOST"],
            "required_probes": ["I(LPOST)", "I(RPOST)", "I(CPOST)", "V(preout)", "V(post)"],
            "validation_gates": [
                "component/node probe resolution",
                ".save plus .meas MAX/MIN/PP coverage",
                "mutation_measure_activity",
                "focused convergence and parameter sweep still needed",
            ],
            "sweep": {
                "enabled": True,
                "strategy": "Sweep post-filter L/C split while preserving the nominal resonance product.",
                "components": ["LPOST", "RPOST", "CPOST"],
                "calculation_keys": ["post_filter_l_h", "post_filter_r_ohm", "post_filter_c_f"],
                "maturity": "experimental",
            },
        },
        {
            "family": "boost_parallel_damping_branch",
            "topologies": ["boost_converter"],
            "operation_blocks": ["output_filter_load"],
            "mutation": "Add a lossy dynamic branch across the output rail.",
            "added_components": ["RDAMP", "CDAMP"],
            "required_probes": ["I(RDAMP)", "I(CDAMP)", "V(ndamp)"],
            "validation_gates": [
                "component/node probe resolution",
                ".save plus .meas MAX/MIN/PP coverage",
                "mutation_measure_activity",
            ],
            "sweep": {
                "enabled": True,
                "strategy": "Sweep damping-branch impedance while approximately preserving RC time constant.",
                "components": ["RDAMP", "CDAMP"],
                "calculation_keys": ["damping_r_ohm", "damping_c_f"],
                "maturity": "experimental",
            },
        },
        {
            "family": "buck_rc_snubber",
            "topologies": ["buck_converter"],
            "operation_blocks": ["switching_power_core", "freewheel_rectification"],
            "mutation": "Add an RC snubber from switch node to ground.",
            "added_components": ["RSNUB", "CSNUB"],
            "required_probes": ["I(RSNUB)", "I(CSNUB)", "V(snub)"],
            "validation_gates": [
                "component/node probe resolution",
                ".save plus .meas MAX/MIN/PP coverage",
                "mutation_measure_activity",
                "snubber series-current consistency",
            ],
            "sweep": {
                "enabled": True,
                "strategy": "Sweep snubber impedance while approximately preserving RC time constant.",
                "components": ["RSNUB", "CSNUB"],
                "calculation_keys": ["snubber_r_ohm", "snubber_c_f"],
                "maturity": "verified",
            },
        },
        {
            "family": "buck_output_feedforward_cap",
            "topologies": ["buck_converter"],
            "operation_blocks": ["switching_power_core", "output_filter_load"],
            "mutation": "Add a high-frequency feed-forward capacitor around the output inductor path.",
            "added_components": ["CFF"],
            "required_probes": ["I(CFF)"],
            "validation_gates": [
                "component/node probe resolution",
                ".save plus .meas MAX/MIN/PP coverage",
                "mutation_measure_activity",
            ],
            "sweep": {
                "enabled": True,
                "strategy": "Sweep feed-forward capacitance around the nominal design point.",
                "components": ["CFF"],
                "calculation_keys": ["feedforward_c_f"],
                "maturity": "experimental",
            },
        },
        {
            "family": "generic_bleeder",
            "topologies": ["generic"],
            "operation_blocks": ["output_load_boundary", "output_filter_load"],
            "mutation": "Add a weak output bleeder for simulation observability.",
            "added_components": ["RBLEED"],
            "required_probes": ["I(RBLEED)"],
            "validation_gates": ["static lint only; low novelty"],
            "sweep": {
                "enabled": False,
                "strategy": "No sweep strategy is registered for low-novelty generic bleeders.",
                "components": [],
                "calculation_keys": [],
                "maturity": "static_only",
            },
        },
    ]
    if topology_key:
        operators = [
            operator for operator in operators
            if topology_key in operator["topologies"]
            or topology_key.replace("_converter", "") in {
                item.replace("_converter", "") for item in operator["topologies"]
            }
        ]
    result = {
        "ok": True,
        "topology_filter": topology_key,
        "mutation_is_implemented": True,
        "implemented_operator_count": len(operators),
        "operators": operators,
        "what_is_needed_for_invention": [
            "Represent circuits as typed operation-block graphs, not only text netlists.",
            "Grow a library of block-local mutation operators with explicit port contracts.",
            "Run fast static validity gates before simulation: topology, probe coverage, and known-family comparison.",
            "Run bounded LTspice evidence gates: RAW/.measure activity, family consistency, and objective metrics.",
            "Add focused parameter sweeps after a mutation passes once; do not promote a single lucky point.",
            "Compare against known families and prior art before calling a topology novel.",
            "Keep human review for patentability and safety-critical interpretation.",
        ],
        "next_best_operator_work": [
            "Turn ad-hoc mutation functions into data-driven operator specs.",
            "Add post-LC convergence-aware sweep gates before treating that family as mature.",
            "Add crossover/multi-block mutations only after one-block operators have reliable validation.",
        ],
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


def circuit_run_mutation_operator_contract_drill(save_dir: str = "") -> dict[str, Any]:
    """Verify mutation operator specs stay aligned with sweep implementation."""
    catalog = _loads_json_tool(circuit_mutation_operator_catalog())
    operators = [
        item for item in catalog.get("operators", [])
        if isinstance(item, dict)
    ]
    checks: list[dict[str, Any]] = []
    failed: list[str] = []
    seen_families: set[str] = set()
    for operator in operators:
        family = str(operator.get("family", ""))
        seen_families.add(family)
        missing_fields = [
            key for key in (
                "family",
                "topologies",
                "operation_blocks",
                "added_components",
                "required_probes",
                "validation_gates",
                "sweep",
            )
            if not operator.get(key)
        ]
        sweep = operator.get("sweep", {})
        if not isinstance(sweep, dict):
            sweep = {}
        sweep_enabled = bool(sweep.get("enabled"))
        maturity = str(sweep.get("maturity") or ("disabled" if not sweep_enabled else ""))
        valid_maturity = (
            (not sweep_enabled and maturity in {"static_only", "disabled"})
            or (sweep_enabled and maturity in {"verified", "experimental"})
        )
        synthetic_calculations = _synthetic_mutation_calculations(family)
        missing_calculation_keys = [
            key for key in sweep.get("calculation_keys", [])
            if key not in synthetic_calculations
        ]
        sweep_values = (
            _sweep_component_values(family, synthetic_calculations, 1.0)
            if sweep_enabled else {}
        )
        component_values = sweep_values.get("component_values", {})
        missing_sweep_components = [
            ref for ref in sweep.get("components", [])
            if ref not in component_values
        ]
        ok = (
            bool(family)
            and not missing_fields
            and valid_maturity
            and (
                not sweep_enabled
                or (
                    bool(sweep.get("strategy"))
                    and not missing_calculation_keys
                    and not missing_sweep_components
                    and bool(component_values)
                )
            )
        )
        if not ok:
            failed.append(family or "<missing family>")
        checks.append({
            "family": family,
            "ok": ok,
            "sweep_enabled": sweep_enabled,
            "maturity": maturity,
            "valid_maturity": valid_maturity,
            "maturity_requirement": _sweep_maturity_requirement(maturity),
            "missing_fields": missing_fields,
            "missing_calculation_keys": missing_calculation_keys,
            "missing_sweep_components": missing_sweep_components,
            "component_values": component_values,
        })

    required_sweep_families = {
        "boost_rc_snubber",
        "boost_post_lc_filter",
        "boost_parallel_damping_branch",
        "buck_rc_snubber",
        "buck_output_feedforward_cap",
    }
    missing_required_sweep_families = sorted(required_sweep_families - seen_families)
    report = {
        "ok": not failed and not missing_required_sweep_families,
        "operator_count": len(operators),
        "failed_families": failed,
        "missing_required_sweep_families": missing_required_sweep_families,
        "experimental_sweep_families": sorted(
            item["family"] for item in checks
            if item.get("sweep_enabled") and item.get("maturity") == "experimental"
        ),
        "checks": checks,
        "next_training_focus": (
            ["Promote experimental sweep families with RAW-backed robustness checks."]
            if not failed and not missing_required_sweep_families else
            ["Repair mutation operator specs before adding new mutation families."]
        ),
    }
    _save_report(report, save_dir, "mutation_operator_contract_drill")
    return report


# ---------------------------------------------------------------------------
# Static invention pipeline gates
# ---------------------------------------------------------------------------

def _loads_json_tool(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict):
        return payload
    if not isinstance(payload, str):
        return {"ok": False, "error": f"expected JSON string, got {type(payload).__name__}"}
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"JSON parse failed: {exc}"}
    return data if isinstance(data, dict) else {"ok": False, "error": "tool returned non-object JSON"}


def _operation_block_graph_from_plan(
    operation_block_plan: Any,
    candidates: list[dict[str, Any]],
) -> dict[str, Any]:
    blocks = [
        block for block in operation_block_plan
        if isinstance(block, dict) and block.get("id")
    ] if isinstance(operation_block_plan, list) else []
    nodes: list[dict[str, Any]] = []
    for block in blocks:
        block_id = str(block.get("id", ""))
        nodes.append({
            "id": block_id,
            "label": str(block.get("label") or block.get("name") or block_id),
            "role": str(block.get("role") or block.get("function") or ""),
            "ports": _block_ports(block),
            "state_variables": _string_list(block.get("state_variables")),
            "validation_probes": _string_list(block.get("validation_probes")),
        })

    edges: list[dict[str, Any]] = []
    for left_idx, left in enumerate(nodes):
        left_ports = set(left.get("ports", []))
        if not left_ports:
            continue
        for right in nodes[left_idx + 1:]:
            shared_ports = sorted(left_ports & set(right.get("ports", [])))
            if shared_ports:
                edges.append({
                    "source": left["id"],
                    "target": right["id"],
                    "kind": "shared_port",
                    "ports": shared_ports,
                })

    overlays: list[dict[str, Any]] = []
    for candidate in candidates:
        delta = candidate.get("mutation_block_delta", {})
        if not isinstance(delta, dict):
            continue
        target = str(delta.get("target_block_id", ""))
        impacted = [
            str(block_id) for block_id in delta.get("impacted_block_ids", [])
            if isinstance(block_id, str)
        ]
        overlays.append({
            "candidate": candidate.get("name"),
            "family": candidate.get("family"),
            "target_block_id": target,
            "impacted_block_ids": impacted,
            "added_component_refs": delta.get("added_component_refs", []),
            "added_nodes": delta.get("added_nodes", []),
        })
        for block_id in impacted:
            if target and block_id and block_id != target:
                edges.append({
                    "source": target,
                    "target": block_id,
                    "kind": "mutation_impacts",
                    "candidate": candidate.get("name"),
                })

    node_ids = {node["id"] for node in nodes}
    return {
        "ok": bool(nodes),
        "node_count": len(nodes),
        "edge_count": len(edges),
        "nodes": nodes,
        "edges": edges,
        "mutation_overlays": overlays,
        "warnings": [
            overlay["candidate"]
            for overlay in overlays
            if overlay.get("target_block_id") not in node_ids
        ],
    }


def _block_ports(block: dict[str, Any]) -> list[str]:
    for key in ("required_ports", "ports", "external_nodes"):
        values = _string_list(block.get(key))
        if values:
            return values
    return []


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value if str(item)]
    if isinstance(value, tuple):
        return [str(item) for item in value if str(item)]
    return []


def _candidate_known_family_gate(candidate: dict[str, Any]) -> dict[str, Any]:
    netlist = str(candidate.get("netlist", ""))
    if not netlist:
        return {
            "ok": False,
            "verdict": "not_checked",
            "reason": "candidate netlist is not available",
        }
    try:
        from .operation_reading import circuit_compare_operation_blocks_to_known_families

        report = _loads_json_tool(circuit_compare_operation_blocks_to_known_families(
            netlist,
            top_k=4,
        ))
    except Exception as exc:  # pragma: no cover - defensive MCP boundary
        return {
            "ok": False,
            "verdict": "comparison_failed",
            "reason": str(exc),
        }
    best = report.get("best_match", {}) if isinstance(report.get("best_match"), dict) else {}
    verdict = str(report.get("verdict", "unknown"))
    return {
        "ok": bool(report.get("ok")),
        "verdict": verdict,
        "recognized_topology": report.get("recognized_topology"),
        "best_match_name": best.get("name"),
        "best_match_score": best.get("score"),
        "machine_novelty_warning": verdict in {
            "exact_known_family",
            "known_family_variant",
        },
        "top_matches": [
            {
                "name": match.get("name"),
                "score": match.get("score"),
                "topology_exact": match.get("topology_exact"),
            }
            for match in report.get("top_matches", [])
            if isinstance(match, dict)
        ],
    }


def _candidate_static_gates(
    candidate: dict[str, Any],
    block_graph: dict[str, Any],
    known_family_gate: dict[str, Any],
) -> dict[str, Any]:
    delta_validation = candidate.get("mutation_block_delta_validation", {})
    raw_plan_validation = candidate.get("mutation_raw_validation_plan_validation", {})
    delta = candidate.get("mutation_block_delta", {})
    probe_hints = delta.get("validation_probe_hints", []) if isinstance(delta, dict) else []
    gates = {
        "topology": bool(candidate.get("check_ok")) and bool(candidate.get("asc_ok")),
        "operation_block_graph": bool(block_graph.get("ok")) and bool(candidate.get("operation_block_contract_ok")),
        "topology_to_block_delta": bool(delta.get("ok")) and bool(delta_validation.get("ok")),
        "probe": bool(probe_hints) and bool(delta_validation.get("ok")),
        "raw_measure_plan": bool(raw_plan_validation.get("ok")),
        "known_family": bool(known_family_gate.get("ok")),
    }
    return {
        "ok": all(gates.values()),
        "gates": gates,
        "warnings": (
            list(delta_validation.get("warnings", []))
            + list(raw_plan_validation.get("warnings", []))
        ),
        "known_family_verdict": known_family_gate.get("verdict"),
        "interpretation": (
            "Static gates passed; candidate is eligible for measured gates."
            if all(gates.values())
            else "Static gates blocked this candidate before promotion."
        ),
    }


def _candidate_invention_gap_gate(
    candidate: dict[str, Any],
    known_family_gate: dict[str, Any],
) -> dict[str, Any]:
    """Describe whether a candidate has a traceable gap from known families.

    This gate does not decide patentability. It only blocks candidates that are
    exact known-family matches or whose topology delta cannot be localized to
    an operation block with validation probes.
    """
    delta = candidate.get("mutation_block_delta", {})
    if not isinstance(delta, dict):
        delta = {}
    novelty = candidate.get("novelty", {})
    if not isinstance(novelty, dict):
        novelty = {}
    verdict = str(known_family_gate.get("verdict", "unknown"))
    best_match_score = _safe_float(known_family_gate.get("best_match_score"))
    novelty_score = _safe_float(novelty.get("score"))
    added_refs = _string_list(delta.get("added_component_refs"))
    rewired_refs = _string_list(delta.get("rewired_component_refs"))
    added_nodes = _string_list(delta.get("added_nodes"))
    probe_hints = _string_list(delta.get("validation_probe_hints"))
    impacted_blocks = _string_list(delta.get("impacted_block_ids"))
    target_block_id = str(delta.get("target_block_id") or "")
    localized_delta = bool(
        delta.get("ok")
        and target_block_id
        and impacted_blocks
        and (added_refs or rewired_refs)
    )
    has_probe_evidence = bool(probe_hints)
    exact_known = verdict == "exact_known_family"
    enough_gap = novelty_score >= 0.50 or verdict in {
        "weak_known_similarity",
        "structurally_unmatched_candidate",
    }
    ok = bool(
        not exact_known
        and localized_delta
        and has_probe_evidence
        and enough_gap
    )
    reasons: list[str] = []
    if exact_known:
        reasons.append("candidate is an exact known-family match")
    if not localized_delta:
        reasons.append("mutation delta is not localized to a valid operation block")
    if not has_probe_evidence:
        reasons.append("mutation delta has no block-local validation probes")
    if not enough_gap:
        reasons.append("novelty score is too low for invention-gap promotion")
    return {
        "ok": ok,
        "verdict": verdict,
        "closest_known_family": known_family_gate.get("best_match_name"),
        "closest_known_family_score": best_match_score,
        "known_family_distance": round(max(0.0, 1.0 - best_match_score), 6),
        "novelty_score": novelty_score,
        "target_block_id": target_block_id,
        "impacted_block_ids": impacted_blocks,
        "added_component_refs": added_refs,
        "rewired_component_refs": rewired_refs,
        "added_nodes": added_nodes,
        "validation_probe_hints": probe_hints,
        "gap_kind": _invention_gap_kind(verdict, novelty_score, impacted_blocks),
        "reason": "; ".join(reasons),
    }


def _invention_gap_kind(
    verdict: str,
    novelty_score: float,
    impacted_blocks: list[str],
) -> str:
    if verdict == "exact_known_family":
        return "known_family_repetition"
    if verdict == "structurally_unmatched_candidate":
        return "structurally_unmatched_block_signature"
    if verdict == "weak_known_similarity":
        return "weakly_matched_block_signature"
    if len(impacted_blocks) >= 2:
        return "multi_block_variant"
    if novelty_score >= 0.70:
        return "strong_local_variant"
    return "incremental_local_variant"


def _safe_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _mutation_sweep_plan(candidate: dict[str, Any], sweep_points: int) -> dict[str, Any]:
    family = str(candidate.get("family", ""))
    operator = _mutation_operator_spec(family)
    sweep_contract = operator.get("sweep", {}) if isinstance(operator.get("sweep"), dict) else {}
    if not operator or not sweep_contract.get("enabled"):
        return {
            "ok": False,
            "executed": False,
            "family": family,
            "strategy": _sweep_strategy_text(family),
            "points": [],
            "point_count": 0,
            "reason": "no enabled sweep contract for this mutation family",
        }
    calculations = candidate.get("mutation_calculations", {})
    if not isinstance(calculations, dict):
        calculations = {}
    factors = _sweep_factors(sweep_points)
    points: list[dict[str, Any]] = []
    for factor in factors:
        values = _sweep_component_values(family, calculations, factor)
        if not values:
            continue
        point_calculations = {**calculations}
        point_calculations.update(values.get("numeric_calculations", {}))
        points.append({
            "factor": factor,
            "component_values": values.get("component_values", {}),
            "calculations": point_calculations,
        })
    return {
        "ok": bool(points),
        "executed": False,
        "family": family,
        "strategy": str(sweep_contract.get("strategy") or _sweep_strategy_text(family)),
        "sweep_contract": sweep_contract,
        "points": points,
        "point_count": len(points),
        "reason": "" if points else "no data-driven sweep spec for this mutation family",
    }


def _sweep_factors(count: int) -> list[float]:
    if count <= 1:
        return [1.0]
    if count == 2:
        return [0.85, 1.15]
    if count == 3:
        return [0.75, 1.0, 1.35]
    lo, hi = 0.6, 1.5
    step = (hi - lo) / max(count - 1, 1)
    return [round(lo + step * idx, 4) for idx in range(count)]


def _sweep_component_values(
    family: str,
    calculations: dict[str, Any],
    factor: float,
) -> dict[str, Any]:
    try:
        if "snubber" in family:
            r = float(calculations["snubber_r_ohm"]) * factor
            c = float(calculations["snubber_c_f"]) / max(factor, 1e-9)
            return {
                "component_values": {
                    "RSNUB": _eng(r, "ohm"),
                    "CSNUB": _eng(c, "F"),
                },
                "numeric_calculations": {
                    "snubber_r_ohm": r,
                    "snubber_c_f": c,
                },
            }
        if family == "boost_post_lc_filter":
            lval = float(calculations["post_filter_l_h"]) * factor
            rval = float(calculations["post_filter_r_ohm"])
            cval = float(calculations["post_filter_c_f"]) / max(factor, 1e-9)
            return {
                "component_values": {
                    "LPOST": _eng(lval, "H"),
                    "RPOST": _eng(rval, "ohm"),
                    "CPOST": _eng(cval, "F"),
                },
                "numeric_calculations": {
                    "post_filter_l_h": lval,
                    "post_filter_r_ohm": rval,
                    "post_filter_c_f": cval,
                },
            }
        if family == "boost_parallel_damping_branch":
            r = float(calculations["damping_r_ohm"]) * factor
            c = float(calculations["damping_c_f"]) / max(factor, 1e-9)
            return {
                "component_values": {
                    "RDAMP": _eng(r, "ohm"),
                    "CDAMP": _eng(c, "F"),
                },
                "numeric_calculations": {
                    "damping_r_ohm": r,
                    "damping_c_f": c,
                },
            }
        if family == "buck_output_feedforward_cap":
            c = float(calculations["feedforward_c_f"]) * factor
            return {
                "component_values": {"CFF": _eng(c, "F")},
                "numeric_calculations": {"feedforward_c_f": c},
            }
    except (KeyError, TypeError, ValueError):
        return {}
    return {}


def _mutation_operator_spec(family: str) -> dict[str, Any]:
    catalog = _loads_json_tool(circuit_mutation_operator_catalog())
    for operator in catalog.get("operators", []):
        if isinstance(operator, dict) and operator.get("family") == family:
            return operator
    return {}


def _synthetic_mutation_calculations(family: str) -> dict[str, float]:
    if "snubber" in family:
        return {
            "snubber_r_ohm": 22.0,
            "snubber_c_f": 1.0e-9,
        }
    if family == "boost_post_lc_filter":
        return {
            "post_filter_l_h": 22.0e-6,
            "post_filter_r_ohm": 0.1,
            "post_filter_c_f": 4.7e-6,
        }
    if family == "boost_parallel_damping_branch":
        return {
            "damping_r_ohm": 4.7,
            "damping_c_f": 1.0e-6,
        }
    if family == "buck_output_feedforward_cap":
        return {"feedforward_c_f": 470.0e-9}
    return {}


def _sweep_strategy_text(family: str) -> str:
    if "snubber" in family:
        return "Sweep snubber impedance while approximately preserving RC time constant."
    if family == "boost_post_lc_filter":
        return "Sweep post-filter L/C split while preserving the nominal resonance product."
    if family == "boost_parallel_damping_branch":
        return "Sweep damping-branch impedance while approximately preserving RC time constant."
    if family == "buck_output_feedforward_cap":
        return "Sweep feed-forward capacitance around the nominal design point."
    return "No sweep strategy is registered for this family."


def _apply_sweep_point(netlist: str, point: dict[str, Any]) -> dict[str, Any]:
    values = point.get("component_values", {}) if isinstance(point, dict) else {}
    if not netlist or not isinstance(values, dict) or not values:
        return {"ok": False, "reason": "missing netlist or component values"}
    changed: list[str] = []
    text = netlist
    for ref, value in values.items():
        text, did_change = _replace_component_value(text, str(ref), str(value))
        if did_change:
            changed.append(str(ref))
    missing = sorted(set(str(ref) for ref in values) - set(changed))
    if missing:
        return {
            "ok": False,
            "reason": f"sweep component values could not be applied: {missing}",
        }
    return {"ok": True, "netlist": text, "changed": changed}


def _replace_component_value(netlist: str, ref: str, value: str) -> tuple[str, bool]:
    lines = netlist.splitlines()
    changed = False
    for idx, raw in enumerate(lines):
        parts = raw.split()
        if not parts or parts[0].upper() != ref.upper():
            continue
        pin_count = min(_pin_count(ref[:1].upper()), max(0, len(parts) - 1))
        lines[idx] = " ".join(parts[:1 + pin_count] + [value])
        changed = True
    suffix = "\n" if netlist.endswith("\n") else ""
    return "\n".join(lines) + suffix, changed


def _candidate_sweep_maturity_gate(candidate: dict[str, Any]) -> dict[str, Any]:
    family = str(candidate.get("family", ""))
    operator = _mutation_operator_spec(family)
    sweep_contract = operator.get("sweep", {}) if isinstance(operator.get("sweep"), dict) else {}
    maturity = str(sweep_contract.get("maturity") or "unknown")
    parameter_sweep = candidate.get("parameter_sweep", {})
    if not isinstance(parameter_sweep, dict):
        parameter_sweep = {}
    sweep_ok = bool(parameter_sweep.get("ok"))
    executed = bool(parameter_sweep.get("executed"))
    point_count = int(parameter_sweep.get("point_count") or 0)
    passed_points = int(parameter_sweep.get("passed_points") or 0)
    rows = parameter_sweep.get("rows", [])
    if not isinstance(rows, list):
        rows = []
    robust_rows = [
        row for row in rows
        if isinstance(row, dict)
        and bool(row.get("ok"))
        and bool(row.get("measure_ok", True))
        and bool(row.get("activity_ok", True))
        and bool(row.get("family_consistency_ok", True))
        and not row.get("quality_flags")
    ]
    if not sweep_contract.get("enabled"):
        return {
            "ok": False,
            "maturity": maturity,
            "reason": "no enabled sweep contract for this mutation family",
        }
    if maturity == "verified":
        return {
            "ok": sweep_ok,
            "maturity": maturity,
            "reason": "" if sweep_ok else "verified family still requires a passing parameter sweep",
            "point_count": point_count,
            "passed_points": passed_points,
        }
    if maturity == "experimental":
        robust = (
            sweep_ok
            and executed
            and point_count >= 3
            and passed_points == point_count
            and len(robust_rows) == point_count
        )
        return {
            "ok": robust,
            "maturity": maturity,
            "requires_raw_backed_robustness": True,
            "min_points": 3,
            "point_count": point_count,
            "passed_points": passed_points,
            "robust_rows": len(robust_rows),
            "reason": "" if robust else (
                "experimental sweep family needs at least three RAW/.measure-backed passing sweep points"
            ),
        }
    return {
        "ok": False,
        "maturity": maturity,
        "reason": f"unsupported sweep maturity: {maturity}",
    }


def _sweep_maturity_requirement(maturity: str) -> str:
    if maturity == "verified":
        return "must still pass a bounded parameter sweep in the current candidate context"
    if maturity == "experimental":
        return "requires at least three RAW/.measure-backed passing sweep points before human-review promotion"
    if maturity == "static_only":
        return "not eligible for measured invention promotion"
    return "unsupported maturity; repair the operator contract"


def _candidate_human_review_gate(
    candidate: dict[str, Any],
    prior_art_gate: dict[str, Any],
) -> dict[str, Any]:
    static_ok = bool(candidate.get("static_gates", {}).get("ok"))
    invention_gap_gate = candidate.get("invention_gap_gate", {})
    invention_gap_ok = bool(invention_gap_gate.get("ok")) if isinstance(invention_gap_gate, dict) else False
    measured_ok = bool(candidate.get("measured_gates", {}).get("ok"))
    sweep_ok = bool(candidate.get("parameter_sweep", {}).get("ok"))
    sweep_maturity_gate = candidate.get("sweep_maturity_gate", {})
    sweep_maturity_ok = bool(sweep_maturity_gate.get("ok")) if isinstance(sweep_maturity_gate, dict) else False
    known = candidate.get("known_family_gate", {})
    verdict = str(known.get("verdict", "unknown")) if isinstance(known, dict) else "unknown"
    questions = [
        "Does the mutation create a new operation mode or only tune a known block?",
        "Is the measured benefit useful under realistic tolerances and parasitics?",
        "Is the added complexity acceptable for the intended application?",
    ]
    warnings: list[str] = []
    if verdict == "exact_known_family":
        warnings.append("Known-family comparator reports an exact known-family match.")
    elif verdict == "known_family_variant":
        warnings.append("Known-family comparator reports a close known-family variant.")
    if isinstance(invention_gap_gate, dict) and invention_gap_gate.get("reason"):
        warnings.append(str(invention_gap_gate.get("reason")))
    if isinstance(sweep_maturity_gate, dict) and sweep_maturity_gate.get("reason"):
        warnings.append(str(sweep_maturity_gate.get("reason")))
    return {
        "ok": (
            static_ok
            and invention_gap_ok
            and measured_ok
            and sweep_ok
            and sweep_maturity_ok
            and bool(prior_art_gate.get("ok"))
        ),
        "static_ok": static_ok,
        "invention_gap_ok": invention_gap_ok,
        "invention_gap_kind": (
            invention_gap_gate.get("gap_kind") if isinstance(invention_gap_gate, dict) else "missing"
        ),
        "measured_ok": measured_ok,
        "sweep_ok": sweep_ok,
        "sweep_maturity_ok": sweep_maturity_ok,
        "sweep_maturity": (
            sweep_maturity_gate.get("maturity") if isinstance(sweep_maturity_gate, dict) else "missing"
        ),
        "prior_art_ok": bool(prior_art_gate.get("ok")),
        "known_family_verdict": verdict,
        "machine_status": _machine_candidate_status(verdict),
        "warnings": warnings,
        "human_questions": questions,
    }


def _machine_candidate_status(verdict: str) -> str:
    if verdict == "exact_known_family":
        return "validated_known_family_or_minor_variation"
    if verdict == "known_family_variant":
        return "validated_variant_needs_prior_art_review"
    if verdict == "weak_known_similarity":
        return "weakly_matched_candidate_needs_human_review"
    if verdict == "structurally_unmatched_candidate":
        return "structurally_unmatched_candidate_needs_human_review"
    return "candidate_needs_human_review"


def _summarize_candidate_gate(
    candidates: list[dict[str, Any]],
    gate_name: str,
) -> dict[str, Any]:
    rows = []
    for candidate in candidates:
        gate = candidate.get(gate_name, {})
        rows.append({
            "name": candidate.get("name"),
            "family": candidate.get("family"),
            "ok": bool(gate.get("ok")) if isinstance(gate, dict) else False,
            "reason": gate.get("reason") if isinstance(gate, dict) else "missing gate",
        })
    passed_count = sum(1 for row in rows if row.get("ok"))
    return {
        "ok": bool(rows) and passed_count == len(rows),
        "candidate_count": len(rows),
        "passed_count": passed_count,
        "rows": rows,
    }


def _pipeline_best_candidate(candidates: list[dict[str, Any]]) -> dict[str, Any]:
    if not candidates:
        return {}
    best = sorted(
        candidates,
        key=lambda item: float(item.get("forge_score", 0.0) or 0.0),
        reverse=True,
    )[0]
    return {
        "name": best.get("name"),
        "family": best.get("family"),
        "forge_score": best.get("forge_score"),
        "known_family_verdict": best.get("known_family_gate", {}).get("verdict"),
        "invention_gap_ok": best.get("invention_gap_gate", {}).get("ok"),
        "invention_gap_kind": best.get("invention_gap_gate", {}).get("gap_kind"),
        "human_review_status": best.get("human_review_gate", {}).get("machine_status"),
        "parameter_sweep_ok": best.get("parameter_sweep", {}).get("ok"),
        "sweep_maturity_ok": best.get("sweep_maturity_gate", {}).get("ok"),
        "sweep_maturity": best.get("sweep_maturity_gate", {}).get("maturity"),
    }


def _strip_pipeline_artifacts(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    stripped = json.loads(json.dumps(candidates, ensure_ascii=False))
    for candidate in stripped:
        if not isinstance(candidate, dict):
            continue
        for key in ("netlist", "asc_text", "simulation_netlist"):
            candidate.pop(key, None)
    return stripped


# ---------------------------------------------------------------------------
# Mutation operators, block deltas and RAW/.measure plans
# ---------------------------------------------------------------------------

def _mutate_seed(topology: str, netlist: str, calculations: dict[str, Any]) -> list[dict[str, Any]]:
    if topology == "boost_converter":
        return _boost_mutations(netlist, calculations)
    if topology == "buck_converter":
        return _buck_mutations(netlist, calculations)
    return _generic_mutations(netlist, calculations)


def _boost_mutations(netlist: str, calculations: dict[str, Any]) -> list[dict[str, Any]]:
    vout = float(calculations.get("vout_target_v") or 24.0)
    iout = float(calculations.get("iout_a") or 1.0)
    fsw = float(calculations.get("fsw_hz") or 100_000.0)
    l1 = float(calculations.get("inductor_h") or 100e-6)
    cout = float(calculations.get("cout_f") or 10e-6)
    rload = float(calculations.get("rload_ohm") or max(vout / max(iout, 1e-3), 1.0))
    snub_c = min(max(1.0 / max(fsw * max(rload, 1.0) * 50.0, 1e-9), 220e-12), 6.8e-9)
    snub_r = min(max(0.6 * (l1 / max(snub_c, 1e-12)) ** 0.5, 3.3), 68.0)
    post_l = min(max(0.18 * l1, 2.2e-6), 680e-6)
    post_r = min(max(0.01 * rload, 20e-3), 0.5)
    post_c = min(max(0.35 * cout, 2.2e-6), 220e-6)
    damp_r = min(max(0.12 * rload, 0.5), 33.0)
    damp_c = min(max(0.12 * cout, 470e-9), 47e-6)

    return [
        {
            "name": "boost_switch_snubber_mutation",
            "family": "boost_rc_snubber",
            "hypothesis": "Add a switch-node RC snubber to trade a little efficiency for cleaner stress behavior.",
            "notes": [
                "Mutates only the parasitic-energy path; power path remains recognizable.",
                "Novelty comes from measured stress-aware damping rather than ideal duty tuning.",
            ],
            "netlist": _insert_before_end(
                netlist,
                [
                    f"RSNUB sw snub {_eng(snub_r, 'ohm')}",
                    f"CSNUB snub 0 {_eng(snub_c, 'F')}",
                ],
            ),
            "calculations": {**calculations, "snubber_r_ohm": snub_r, "snubber_c_f": snub_c},
        },
        {
            "name": "boost_post_lc_output_mutation",
            "family": "boost_post_lc_filter",
            "hypothesis": "Split the boost output into rectifier reservoir and load rail through a damped post-LC section.",
            "notes": [
                "Changes the output energy delivery topology, not just component values.",
                "Aims to lower load ripple while preserving the boost reservoir dynamics.",
            ],
            "netlist": _boost_post_lc_netlist(netlist, post_l, post_r, post_c),
            "calculations": {
                **calculations,
                "post_filter_l_h": post_l,
                "post_filter_r_ohm": post_r,
                "post_filter_c_f": post_c,
            },
        },
        {
            "name": "boost_damped_reservoir_mutation",
            "family": "boost_parallel_damping_branch",
            "hypothesis": "Add a frequency-selective damping branch across the output rail to tame open-loop startup/ripple modes.",
            "notes": [
                "Adds a lossy dynamic path instead of simply increasing bulk capacitance.",
                "Useful if startup overshoot is oscillatory rather than pure duty error.",
            ],
            "netlist": _insert_before_end(
                netlist,
                [
                    f"RDAMP out ndamp {_eng(damp_r, 'ohm')}",
                    f"CDAMP ndamp 0 {_eng(damp_c, 'F')}",
                ],
            ),
            "calculations": {**calculations, "damping_r_ohm": damp_r, "damping_c_f": damp_c},
        },
    ]


def _buck_mutations(netlist: str, calculations: dict[str, Any]) -> list[dict[str, Any]]:
    fsw = float(calculations.get("fsw_hz") or 100_000.0)
    l1 = float(calculations.get("inductor_h") or 100e-6)
    cout = float(calculations.get("cout_f") or 10e-6)
    snub_c = min(max(1.0 / max(fsw * 2.0e6, 1e-9), 220e-12), 4.7e-9)
    snub_r = min(max(0.45 * (l1 / max(snub_c, 1e-12)) ** 0.5, 3.3), 56.0)
    ff_c = min(max(0.08 * cout, 100e-9), 10e-6)
    return [
        {
            "name": "buck_switch_snubber_mutation",
            "family": "buck_rc_snubber",
            "hypothesis": "Add an RC snubber from the switch node to ground to reduce diode/switch-node stress.",
            "notes": ["Stress mutation; power conversion path remains intact."],
            "netlist": _insert_before_end(
                netlist,
                [
                    f"RSNUB sw snub {_eng(snub_r, 'ohm')}",
                    f"CSNUB snub 0 {_eng(snub_c, 'F')}",
                ],
            ),
            "calculations": {**calculations, "snubber_r_ohm": snub_r, "snubber_c_f": snub_c},
        },
        {
            "name": "buck_feedforward_cap_mutation",
            "family": "buck_output_feedforward_cap",
            "hypothesis": "Add a small high-frequency feed-forward capacitor around the inductor DCR path.",
            "notes": ["Creates a second high-frequency current path; must be judged by ripple and stress."],
            "netlist": _insert_before_end(netlist, [f"CFF sw out {_eng(ff_c, 'F')}"]),
            "calculations": {**calculations, "feedforward_c_f": ff_c},
        },
    ]


def _generic_mutations(netlist: str, calculations: dict[str, Any]) -> list[dict[str, Any]]:
    return [{
        "name": "measurement_bleeder_mutation",
        "family": "generic_bleeder",
        "hypothesis": "Add a very light output bleeder to make floating or high-Q nodes better behaved in simulation.",
        "notes": ["Generic safety mutation; low novelty."],
        "netlist": _insert_before_end(netlist, ["RBLEED out 0 10Meg"]),
        "calculations": calculations,
    }]


def _mutation_block_delta(
    mutation: dict[str, Any],
    baseline_netlist: str,
    candidate_netlist: str,
    seed_block_ids: list[str],
) -> dict[str, Any]:
    baseline_components = _component_table(baseline_netlist)
    candidate_components = _component_table(candidate_netlist)
    baseline_nodes = {
        node
        for record in baseline_components.values()
        for node in record.get("nodes", [])
    }
    candidate_nodes = {
        node
        for record in candidate_components.values()
        for node in record.get("nodes", [])
    }
    added_refs = sorted(ref for ref in candidate_components if ref not in baseline_components)
    rewired_refs = sorted(
        ref for ref in baseline_components.keys() & candidate_components.keys()
        if baseline_components[ref].get("nodes", []) != candidate_components[ref].get("nodes", [])
    )
    added_nodes = sorted(node for node in candidate_nodes - baseline_nodes if node != "0")
    target_block_id, impacted_block_ids = _mutation_target_blocks(
        str(mutation.get("family", "")),
        seed_block_ids,
    )
    validation_probe_hints = (
        [f"I({ref})" for ref in added_refs]
        + [f"V({node})" for node in added_nodes]
    )
    rewired_components = [
        {
            "name": ref,
            "before_nodes": baseline_components[ref].get("nodes", []),
            "after_nodes": candidate_components[ref].get("nodes", []),
        }
        for ref in rewired_refs
    ]
    ok = bool(
        target_block_id
        and target_block_id in seed_block_ids
        and impacted_block_ids
        and (added_refs or rewired_refs)
        and validation_probe_hints
    )
    return {
        "ok": ok,
        "family": mutation.get("family", ""),
        "target_block_id": target_block_id,
        "impacted_block_ids": impacted_block_ids,
        "added_component_refs": added_refs,
        "added_components": [
            {
                "name": ref,
                "prefix": candidate_components[ref].get("prefix", ""),
                "nodes": candidate_components[ref].get("nodes", []),
                "value": candidate_components[ref].get("value", ""),
            }
            for ref in added_refs
        ],
        "added_nodes": added_nodes,
        "rewired_component_refs": rewired_refs,
        "rewired_components": rewired_components,
        "validation_probe_hints": validation_probe_hints,
        "interpretation": (
            f"Mutation maps added/rewired parts into operation block {target_block_id}."
            if ok else
            "Mutation could not be mapped to a known operation block."
        ),
    }


def _mutation_target_blocks(family: str, seed_block_ids: list[str]) -> tuple[str, list[str]]:
    family_targets = {
        "boost_rc_snubber": ["switching_energy_storage"],
        "boost_post_lc_filter": ["output_filter_load", "rectification_transfer"],
        "boost_parallel_damping_branch": ["output_filter_load"],
        "buck_rc_snubber": ["switching_power_core", "freewheel_rectification"],
        "buck_output_feedforward_cap": ["switching_power_core", "output_filter_load"],
        "generic_bleeder": ["output_load_boundary", "output_filter_load"],
    }
    requested = family_targets.get(family, [])
    impacted = [block_id for block_id in requested if block_id in seed_block_ids]
    if impacted:
        return impacted[0], impacted
    fallback = next(
        (block_id for block_id in seed_block_ids if "output" in block_id),
        seed_block_ids[0] if seed_block_ids else "",
    )
    return fallback, [fallback] if fallback else []


def _validate_mutation_block_delta_against_netlist(
    delta: Any,
    candidate_netlist: str,
    seed_block_ids: list[str],
) -> dict[str, Any]:
    warnings: list[str] = []
    if not isinstance(delta, dict):
        return {"ok": False, "warnings": ["mutation_block_delta must be an object"]}
    components = _component_table(candidate_netlist)
    nodes = {
        node
        for record in components.values()
        for node in record.get("nodes", [])
    }
    target_block_id = delta.get("target_block_id")
    if not isinstance(target_block_id, str) or not target_block_id:
        warnings.append("target_block_id must be a non-empty string")
    elif target_block_id not in seed_block_ids:
        warnings.append(f"target_block_id does not resolve to seed operation block: {target_block_id}")

    impacted = delta.get("impacted_block_ids", [])
    if not isinstance(impacted, list) or not impacted:
        warnings.append("impacted_block_ids must be a non-empty list")
        impacted = []
    for block_id in impacted:
        if not isinstance(block_id, str) or not block_id:
            warnings.append("impacted_block_ids entries must be non-empty strings")
        elif block_id not in seed_block_ids:
            warnings.append(f"impacted block does not resolve to seed operation block: {block_id}")

    added_refs = delta.get("added_component_refs", [])
    if not isinstance(added_refs, list):
        warnings.append("added_component_refs must be a list")
        added_refs = []
    for ref in added_refs:
        if not isinstance(ref, str) or not ref:
            warnings.append("added_component_refs entries must be non-empty strings")
        elif ref not in components:
            warnings.append(f"added component ref does not resolve to candidate netlist: {ref}")

    added_nodes = delta.get("added_nodes", [])
    if not isinstance(added_nodes, list):
        warnings.append("added_nodes must be a list")
        added_nodes = []
    for node in added_nodes:
        if not isinstance(node, str) or not node:
            warnings.append("added_nodes entries must be non-empty strings")
        elif node not in nodes:
            warnings.append(f"added node does not resolve to candidate netlist: {node}")

    rewired_refs = delta.get("rewired_component_refs", [])
    if not isinstance(rewired_refs, list):
        warnings.append("rewired_component_refs must be a list")
        rewired_refs = []
    for ref in rewired_refs:
        if not isinstance(ref, str) or not ref:
            warnings.append("rewired_component_refs entries must be non-empty strings")
        elif ref not in components:
            warnings.append(f"rewired component ref does not resolve to candidate netlist: {ref}")

    probes = delta.get("validation_probe_hints", [])
    if not isinstance(probes, list) or not probes:
        warnings.append("validation_probe_hints must be a non-empty list")
        probes = []
    checked_probes = 0
    for probe in probes:
        if not isinstance(probe, str) or not probe.strip():
            warnings.append("validation_probe_hints entries must be non-empty strings")
            continue
        match = re.fullmatch(r"([VI])\(([^()\s]+)\)", probe.strip(), flags=re.IGNORECASE)
        if not match:
            warnings.append(f"validation probe should be V(node) or I(component): {probe}")
            continue
        kind, target = match.group(1).upper(), match.group(2)
        checked_probes += 1
        if kind == "V" and target not in nodes:
            warnings.append(f"voltage probe does not resolve to candidate node: {probe}")
        if kind == "I" and target not in components:
            warnings.append(f"current probe does not resolve to candidate component: {probe}")

    return {
        "ok": not warnings,
        "warnings": warnings,
        "checked_probes": checked_probes,
        "checked_added_components": len(added_refs),
        "checked_added_nodes": len(added_nodes),
        "checked_rewired_components": len(rewired_refs),
    }


def _mutation_raw_validation_plan(
    delta: dict[str, Any],
    delta_validation: dict[str, Any],
) -> dict[str, Any]:
    probes = [
        str(probe)
        for probe in delta.get("validation_probe_hints", [])
        if isinstance(probe, str) and probe.strip()
    ]
    measure_specs: list[dict[str, Any]] = []
    for probe in probes:
        parsed = _parse_probe(probe)
        if not parsed:
            continue
        kind, target = parsed
        metrics = ("max", "min", "pp")
        for metric in metrics:
            measure_id = _measure_id(delta.get("family", ""), target, metric)
            directive_metric = {"max": "MAX", "min": "MIN", "pp": "PP"}[metric]
            measure_specs.append({
                "id": measure_id,
                "probe": probe,
                "metric": metric,
                "directive": f".meas TRAN {measure_id} {directive_metric} {probe}",
                "intent": _measure_intent(kind, metric, delta),
            })
    save_traces = _dedupe_keep_order(probes + _default_raw_score_traces(str(delta.get("family", ""))))
    plan_ok = bool(delta.get("ok") and delta_validation.get("ok") and measure_specs)
    return {
        "ok": plan_ok,
        "source": "mutation_block_delta.validation_probe_hints",
        "family": delta.get("family", ""),
        "target_block_id": delta.get("target_block_id", ""),
        "impacted_block_ids": delta.get("impacted_block_ids", []),
        "required_traces": probes,
        "save_traces": save_traces,
        "save_directives": [".save " + " ".join(save_traces)] if save_traces else [],
        "measure_specs": measure_specs,
        "measure_directives": [spec["directive"] for spec in measure_specs],
        "family_focus": _raw_validation_family_focus(
            str(delta.get("family", "")),
            str(delta.get("target_block_id", "")),
        ),
    }


def _validate_mutation_raw_validation_plan_against_netlist(
    plan: Any,
    delta: Any,
    candidate_netlist: str,
) -> dict[str, Any]:
    warnings: list[str] = []
    if not isinstance(plan, dict):
        return {"ok": False, "warnings": ["mutation_raw_validation_plan must be an object"]}
    if not isinstance(delta, dict):
        return {"ok": False, "warnings": ["mutation_block_delta must be an object"]}
    if not _has_tran_analysis(candidate_netlist):
        warnings.append("candidate netlist must contain a .tran analysis for TRAN measure directives")
    components = _component_table(candidate_netlist)
    nodes = {
        node
        for record in components.values()
        for node in record.get("nodes", [])
    }
    delta_probes = [
        probe for probe in delta.get("validation_probe_hints", [])
        if isinstance(probe, str) and probe.strip()
    ]
    required_traces = plan.get("required_traces", [])
    if not isinstance(required_traces, list) or not required_traces:
        warnings.append("required_traces must be a non-empty list")
        required_traces = []
    required_set = set()
    for trace in required_traces:
        if not isinstance(trace, str) or not trace.strip():
            warnings.append("required_traces entries must be non-empty strings")
            continue
        required_set.add(trace)
        probe_warning = _probe_resolution_warning(trace, components, nodes)
        if probe_warning:
            warnings.append(probe_warning)
    delta_set = set(delta_probes)
    missing = sorted(delta_set - required_set)
    extra = sorted(required_set - delta_set)
    if missing:
        warnings.append(f"required_traces missing mutation probe hints: {', '.join(missing)}")
    if extra:
        warnings.append(f"required_traces contain probes outside mutation delta: {', '.join(extra)}")
    save_traces = plan.get("save_traces", [])
    if not isinstance(save_traces, list) or not save_traces:
        warnings.append("save_traces must be a non-empty list")
        save_traces = []
    save_trace_set: set[str] = set()
    for trace in save_traces:
        if not isinstance(trace, str) or not trace.strip():
            warnings.append("save_traces entries must be non-empty strings")
            continue
        save_trace_set.add(trace)
        probe_warning = _probe_resolution_warning(trace, components, nodes)
        if probe_warning:
            warnings.append(probe_warning)
    missing_save = sorted(required_set - save_trace_set)
    if missing_save:
        warnings.append(f"save_traces missing required traces: {', '.join(missing_save)}")
    save_directives = plan.get("save_directives", [])
    if not isinstance(save_directives, list) or not save_directives:
        warnings.append("save_directives must be a non-empty list")
        save_directives = []
    directive_save_traces: set[str] = set()
    for directive in save_directives:
        if not isinstance(directive, str) or not directive.strip().lower().startswith(".save "):
            warnings.append("save_directives entries must start with .save")
            continue
        directive_save_traces.update(_extract_probes_from_measure_directive(directive))
    missing_save_directive = sorted(required_set - directive_save_traces)
    if missing_save_directive:
        warnings.append(
            f"save_directives missing required traces: {', '.join(missing_save_directive)}"
        )

    measure_specs = plan.get("measure_specs", [])
    if not isinstance(measure_specs, list) or not measure_specs:
        warnings.append("measure_specs must be a non-empty list")
        measure_specs = []
    seen_ids: set[str] = set()
    checked_measure_specs = 0
    covered_probes: set[str] = set()
    for index, spec in enumerate(measure_specs):
        if not isinstance(spec, dict):
            warnings.append(f"measure_specs[{index}] must be an object")
            continue
        spec_id = spec.get("id")
        probe = spec.get("probe")
        metric = spec.get("metric")
        directive = spec.get("directive")
        if not isinstance(spec_id, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", spec_id):
            warnings.append(f"measure_specs[{index}].id must be a stable .meas token")
        elif spec_id in seen_ids:
            warnings.append(f"duplicate measure spec id: {spec_id}")
        else:
            seen_ids.add(spec_id)
        if metric not in {"max", "min", "pp"}:
            warnings.append(f"measure_specs[{index}].metric must be max/min/pp")
        if not isinstance(probe, str) or probe not in required_set:
            warnings.append(f"measure_specs[{index}].probe must reference required_traces")
        else:
            covered_probes.add(probe)
            probe_warning = _probe_resolution_warning(probe, components, nodes)
            if probe_warning:
                warnings.append(probe_warning)
        if not isinstance(directive, str) or not directive.startswith(".meas TRAN "):
            warnings.append(f"measure_specs[{index}].directive must start with .meas TRAN")
        else:
            directive_probes = _extract_probes_from_measure_directive(directive)
            if probe and probe not in directive_probes:
                warnings.append(f"measure_specs[{index}].directive does not contain its probe")
            for directive_probe in directive_probes:
                probe_warning = _probe_resolution_warning(directive_probe, components, nodes)
                if probe_warning:
                    warnings.append(probe_warning)
        checked_measure_specs += 1
    uncovered = sorted(required_set - covered_probes)
    if uncovered:
        warnings.append(f"measure_specs do not cover required traces: {', '.join(uncovered)}")
    directives = plan.get("measure_directives", [])
    if not isinstance(directives, list) or len(directives) != len(measure_specs):
        warnings.append("measure_directives must align one-for-one with measure_specs")
    return {
        "ok": not warnings,
        "warnings": warnings,
        "checked_required_traces": len(required_set),
        "checked_measure_specs": checked_measure_specs,
    }


def _netlist_with_measure_directives(netlist: str, plan: dict[str, Any]) -> str:
    directives = [
        str(item).strip()
        for item in (
            list(plan.get("save_directives", []))
            + list(plan.get("measure_directives", []))
        )
        if isinstance(item, str) and item.strip()
    ] if isinstance(plan, dict) else []
    if not directives:
        return netlist
    existing = {
        line.strip().lower()
        for line in netlist.splitlines()
        if line.strip().lower().startswith(".meas")
    }
    additions = [
        directive
        for directive in directives
        if directive.lower() not in existing
    ]
    if not additions:
        return netlist
    return _insert_before_end(netlist, additions)


def _mutation_measure_results_from_rows(
    measures: Any,
    plan: dict[str, Any],
) -> dict[str, Any]:
    """Match parsed ``.meas`` rows (name/value/line) to a RAW validation plan."""
    if not isinstance(plan, dict) or not plan.get("measure_specs"):
        return {"ok": True, "expected": 0, "present": 0, "missing": []}
    expected_specs = [
        spec for spec in plan.get("measure_specs", [])
        if isinstance(spec, dict) and isinstance(spec.get("id"), str)
    ]
    by_name = {
        str(item.get("name", "")).lower(): item
        for item in (measures if isinstance(measures, list) else [])
        if isinstance(item, dict)
    }
    present: list[dict[str, Any]] = []
    missing: list[str] = []
    for spec in expected_specs:
        measure_id = str(spec["id"])
        row = by_name.get(measure_id.lower())
        if row is None:
            missing.append(measure_id)
            continue
        present.append({
            "id": measure_id,
            "probe": spec.get("probe"),
            "metric": spec.get("metric"),
            "value": row.get("value"),
            "line": row.get("line"),
        })
    return {
        "ok": not missing and len(present) == len(expected_specs),
        "expected": len(expected_specs),
        "present": len(present),
        "missing": missing,
        "measures": present,
    }

def _mutation_measure_activity_from_results(
    results: dict[str, Any],
    plan: dict[str, Any],
) -> dict[str, Any]:
    thresholds = {
        "current_activity_a": 1e-9,
        "voltage_activity_v": 1e-6,
    }
    if not isinstance(plan, dict) or not plan.get("measure_specs"):
        return {
            "ok": True,
            "expected_probe_count": 0,
            "present_probe_count": 0,
            "active_probe_count": 0,
            "inactive_probes": [],
            "probes": [],
            "thresholds": thresholds,
        }
    expected_probes = _dedupe_keep_order([
        str(spec.get("probe"))
        for spec in plan.get("measure_specs", [])
        if isinstance(spec, dict) and isinstance(spec.get("probe"), str)
    ])
    rows_by_probe: dict[str, list[dict[str, Any]]] = {probe: [] for probe in expected_probes}
    measure_rows = results.get("measures", []) if isinstance(results, dict) else []
    for row in measure_rows:
        if not isinstance(row, dict):
            continue
        probe = row.get("probe")
        if isinstance(probe, str):
            rows_by_probe.setdefault(probe, []).append(row)

    probes: list[dict[str, Any]] = []
    inactive: list[str] = []
    for probe in expected_probes:
        parsed = _parse_probe(probe)
        kind = parsed[0] if parsed else ""
        metric_values: dict[str, float] = {}
        numeric_values: list[float] = []
        for row in rows_by_probe.get(probe, []):
            metric = str(row.get("metric", "")).lower()
            value = _measure_numeric_value(row.get("value"))
            if value is None:
                continue
            metric_values[metric] = value
            numeric_values.append(value)
        pp = abs(metric_values.get("pp", 0.0))
        max_abs = max(
            [
                abs(metric_values[key])
                for key in ("max", "min")
                if key in metric_values
            ] or [0.0]
        )
        threshold = (
            thresholds["current_activity_a"]
            if kind == "I" else thresholds["voltage_activity_v"]
        )
        active = bool(numeric_values) and (pp > threshold or max_abs > threshold)
        reason = ""
        if not parsed:
            reason = "unrecognized_probe"
        elif not numeric_values:
            reason = "no_numeric_measures"
        elif not active:
            reason = "below_activity_threshold"
        if not active:
            inactive.append(probe)
        probes.append({
            "probe": probe,
            "kind": kind,
            "active": active,
            "threshold": threshold,
            "pp": metric_values.get("pp"),
            "max_abs": max_abs,
            "metrics": metric_values,
            "reason": reason,
        })

    return {
        "ok": bool(expected_probes) and not inactive,
        "expected_probe_count": len(expected_probes),
        "present_probe_count": sum(1 for probe in expected_probes if rows_by_probe.get(probe)),
        "active_probe_count": sum(1 for probe in probes if probe.get("active")),
        "inactive_probes": inactive,
        "probes": probes,
        "thresholds": thresholds,
    }


def _mutation_measure_family_consistency_from_results(
    results: dict[str, Any],
    plan: dict[str, Any],
) -> dict[str, Any]:
    family = str(plan.get("family", "")) if isinstance(plan, dict) else ""
    if "snubber" not in family:
        return {"ok": True, "family": family, "checks": [], "warnings": []}

    metrics_by_probe = _measure_metrics_by_probe(results)
    current_probes = [
        probe for probe in metrics_by_probe
        if (_parse_probe(probe) or ("", ""))[0] == "I"
    ]
    warnings: list[str] = []
    checks: list[dict[str, Any]] = []
    min_ratio = 0.85

    snubber_current_probes = [
        probe for probe in current_probes
        if "SNUB" in probe.upper()
    ] or current_probes
    if len(snubber_current_probes) < 2:
        warnings.append("snubber consistency requires two current probes")
    else:
        checks.append(_series_current_continuity_check(
            metrics_by_probe,
            _choose_snubber_current_pair(snubber_current_probes),
            name="snubber_series_current_continuity",
            min_ratio=min_ratio,
            ok_text="snubber resistor and capacitor currents are continuous",
            fail_text="snubber resistor and capacitor currents do not look like one series branch",
        ))

    return {
        "ok": not warnings and all(check.get("ok") is True for check in checks),
        "family": family,
        "checks": checks,
        "warnings": warnings,
    }


def _synthetic_family_mismatch_measure_rows(plan: Any) -> list[dict[str, Any]]:
    family = str(plan.get("family", "")) if isinstance(plan, dict) else ""
    if not isinstance(plan, dict) or "snubber" not in family:
        return []
    rows: list[dict[str, Any]] = []
    for spec in plan.get("measure_specs", []):
        if not isinstance(spec, dict):
            continue
        probe = str(spec.get("probe", ""))
        metric = str(spec.get("metric", "")).lower()
        parsed = _parse_probe(probe)
        target = parsed[1].upper() if parsed else ""
        base = 10.0 if parsed and parsed[0] == "V" else 1.0
        if parsed and parsed[0] == "I" and target.startswith("R") and "SNUB" in target:
            base = 0.01
        if metric == "max":
            value = 0.5 * base
        elif metric == "min":
            value = -0.5 * base
        elif metric == "pp":
            value = base
        else:
            continue
        rows.append({
            "id": spec.get("id"),
            "probe": probe,
            "metric": metric,
            "value": value,
            "line": f"{spec.get('id')}: synthetic family-mismatch negative drill",
        })
    return rows


def _measure_metrics_by_probe(results: Any) -> dict[str, dict[str, float]]:
    metrics_by_probe: dict[str, dict[str, float]] = {}
    measure_rows = results.get("measures", []) if isinstance(results, dict) else []
    for row in measure_rows:
        if not isinstance(row, dict):
            continue
        probe = row.get("probe")
        metric = str(row.get("metric", "")).lower()
        value = _measure_numeric_value(row.get("value"))
        if not isinstance(probe, str) or metric not in {"max", "min", "pp"} or value is None:
            continue
        metrics_by_probe.setdefault(probe, {})[metric] = value
    return metrics_by_probe


def _series_current_continuity_check(
    metrics_by_probe: dict[str, dict[str, float]],
    pair: tuple[str, str],
    *,
    name: str,
    min_ratio: float,
    ok_text: str,
    fail_text: str,
) -> dict[str, Any]:
    first_metrics = metrics_by_probe.get(pair[0], {})
    second_metrics = metrics_by_probe.get(pair[1], {})
    first_pp = abs(first_metrics.get("pp", 0.0))
    second_pp = abs(second_metrics.get("pp", 0.0))
    first_peak = _metrics_peak_abs(first_metrics)
    second_peak = _metrics_peak_abs(second_metrics)
    pp_ratio = _bounded_min_over_max(first_pp, second_pp)
    peak_ratio = _bounded_min_over_max(first_peak, second_peak)
    ok = pp_ratio >= min_ratio and peak_ratio >= min_ratio
    return {
        "name": name,
        "ok": ok,
        "current_probes": list(pair),
        "pp_ratio": pp_ratio,
        "peak_ratio": peak_ratio,
        "min_ratio": min_ratio,
        "first_pp": first_pp,
        "second_pp": second_pp,
        "first_peak_abs": first_peak,
        "second_peak_abs": second_peak,
        "interpretation": ok_text if ok else fail_text,
    }


def _choose_snubber_current_pair(probes: list[str]) -> tuple[str, str]:
    cap = next((probe for probe in probes if re.search(r"I\(C[^)]*SNUB", probe, re.IGNORECASE)), None)
    res = next((probe for probe in probes if re.search(r"I\(R[^)]*SNUB", probe, re.IGNORECASE)), None)
    if cap and res:
        return cap, res
    return probes[0], probes[1]


def _metrics_peak_abs(metrics: dict[str, float]) -> float:
    return max([abs(metrics[key]) for key in ("max", "min") if key in metrics] or [0.0])


def _bounded_min_over_max(first: float, second: float) -> float:
    high = max(abs(first), abs(second))
    if high <= 0.0:
        return 0.0
    return min(abs(first), abs(second)) / high


def _measure_numeric_value(value: Any) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def _has_tran_analysis(netlist: str) -> bool:
    return any(
        line.strip().lower().startswith(".tran")
        for line in netlist.splitlines()
    )


def _parse_probe(probe: str) -> tuple[str, str] | None:
    match = re.fullmatch(r"([VI])\(([^()\s]+)\)", probe.strip(), flags=re.IGNORECASE)
    if not match:
        return None
    return match.group(1).upper(), match.group(2)


def _probe_resolution_warning(
    probe: str,
    components: dict[str, dict[str, Any]],
    nodes: set[str],
) -> str:
    parsed = _parse_probe(probe)
    if not parsed:
        return f"probe should be V(node) or I(component): {probe}"
    kind, target = parsed
    if kind == "V" and target not in nodes:
        return f"voltage probe does not resolve to candidate node: {probe}"
    if kind == "I" and target not in components:
        return f"current probe does not resolve to candidate component: {probe}"
    return ""


def _extract_probes_from_measure_directive(directive: str) -> list[str]:
    return [
        f"{match.group(1).upper()}({match.group(2)})"
        for match in re.finditer(r"([VI])\(([^()\s]+)\)", directive, flags=re.IGNORECASE)
    ]


def _default_raw_score_traces(family: str) -> list[str]:
    if family.startswith(("boost_", "buck_")):
        return ["V(out)", "V(sw)", "I(L1)", "V(gate)"]
    return []


def _dedupe_keep_order(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def _measure_id(family: Any, target: str, metric: str) -> str:
    raw = f"mut_{family}_{target}_{metric}"
    token = re.sub(r"[^A-Za-z0-9_]+", "_", raw).strip("_").lower()
    if not token or token[0].isdigit():
        token = "mut_" + token
    return token[:80]


def _measure_intent(kind: str, metric: str, delta: dict[str, Any]) -> str:
    block = delta.get("target_block_id", "mutation block")
    if kind == "I":
        return f"Check {metric} current activity through a mutation component in {block}."
    return f"Check {metric} voltage excursion at a mutation node in {block}."


def _raw_validation_family_focus(family: str, target_block_id: str) -> list[str]:
    if "snubber" in family:
        return [
            "Confirm the snubber branch carries switching-edge current.",
            "Compare switch-node and snubber-node voltage excursions before promotion.",
        ]
    if "post_lc" in family:
        return [
            "Confirm post-filter current is active and reservoir/load nodes are separately observable.",
            "Compare preout/post/out ripple before treating the mutation as an output-filter improvement.",
        ]
    if "damping_branch" in family:
        return [
            "Confirm the damping branch carries transient current.",
            "Compare output rail overshoot and ring-down with the seed.",
        ]
    if "feedforward" in family:
        return [
            "Confirm the feed-forward path carries high-frequency current.",
            "Compare output ripple and switch-node stress with the seed.",
        ]
    return [f"Check mutation probes for block {target_block_id} before candidate scoring."]


def _boost_post_lc_netlist(netlist: str, post_l: float, post_r: float, post_c: float) -> str:
    text = netlist
    text = re.sub(r"^D1\s+sw\s+out\s+", "D1 sw preout ", text, flags=re.MULTILINE)
    additions = [
        f"LPOST preout post {_eng(post_l, 'H')}",
        f"RPOST post out {_eng(post_r, 'ohm')}",
        f"CPOST out 0 {_eng(post_c, 'F')}",
    ]
    return _insert_before_end(text, additions)


def _insert_before_end(netlist: str, additions: list[str]) -> str:
    lines = netlist.rstrip().splitlines()
    end_idx = next((idx for idx, line in enumerate(lines) if line.strip().lower() == ".end"), len(lines))
    return "\n".join(lines[:end_idx] + additions + lines[end_idx:]) + "\n"


def _component_table(netlist: str) -> dict[str, dict[str, Any]]:
    from .parser.netlist_to_asc import without_title

    components: dict[str, dict[str, Any]] = {}
    for raw in without_title(netlist).splitlines():
        line = raw.strip()
        if not line or line.startswith("*") or line.startswith("."):
            continue
        parts = line.split()
        if not parts:
            continue
        ref = parts[0]
        prefix = ref[0].upper()
        pin_count = min(_pin_count(prefix), max(0, len(parts) - 1))
        nodes = parts[1:1 + pin_count]
        value = " ".join(parts[1 + pin_count:])
        components[ref] = {
            "name": ref,
            "prefix": prefix,
            "nodes": nodes,
            "value": value,
        }
    return components


def _netlist_signature(netlist: str) -> dict[str, Any]:
    components: dict[str, int] = {}
    nodes: set[str] = set()
    directives: list[str] = []
    component_lines = 0
    from .parser.netlist_to_asc import without_title

    for raw in without_title(netlist).splitlines():
        line = raw.strip()
        if not line or line.startswith("*"):
            continue
        if line.startswith("."):
            directives.append(line.split()[0].lower())
            continue
        prefix = line[0].upper()
        components[prefix] = components.get(prefix, 0) + 1
        component_lines += 1
        parts = line.split()
        pin_count = _pin_count(prefix)
        for node in parts[1:1 + pin_count]:
            if not _looks_like_value(node):
                nodes.add(node)
    return {
        "component_count": component_lines,
        "components": components,
        "node_count": len(nodes),
        "directives": sorted(set(directives)),
    }


def _pin_count(prefix: str) -> int:
    return {"V": 2, "I": 2, "R": 2, "C": 2, "L": 2, "D": 2, "S": 4, "B": 2, "E": 4, "F": 2, "G": 4, "H": 2}.get(prefix, 2)


def _looks_like_value(token: str) -> bool:
    return bool(re.match(r"^[+-]?\d", token)) or token.startswith("{")


def _novelty_score(
    mutation: dict[str, Any],
    baseline_signature: dict[str, Any],
    candidate_signature: dict[str, Any],
    prior_art: dict[str, Any],
) -> dict[str, Any]:
    base_components = baseline_signature.get("components", {})
    cand_components = candidate_signature.get("components", {})
    added_kinds = {
        key: cand_components.get(key, 0) - base_components.get(key, 0)
        for key in set(base_components) | set(cand_components)
        if cand_components.get(key, 0) > base_components.get(key, 0)
    }
    added_component_count = max(
        0,
        int(candidate_signature.get("component_count", 0)) - int(baseline_signature.get("component_count", 0)),
    )
    family = str(mutation.get("family", ""))
    rare_family_bonus = 0.0
    if any(key in family for key in ("post_lc", "damping_branch", "feedforward")):
        rare_family_bonus = 0.25
    elif "snubber" in family:
        rare_family_bonus = 0.15
    prior_penalty = _prior_art_family_penalty(family, prior_art)
    score = 0.35 + 0.10 * added_component_count + rare_family_bonus - prior_penalty
    score = max(0.0, min(1.0, score))
    return {
        "score": round(score, 4),
        "added_component_count": added_component_count,
        "added_kinds": added_kinds,
        "rare_family_bonus": rare_family_bonus,
        "prior_art_penalty": prior_penalty,
        "interpretation": (
            "structurally different from the seed"
            if score >= 0.55 else "mostly an incremental mutation"
        ),
    }


def _prior_art_family_penalty(family: str, prior_art: dict[str, Any]) -> float:
    blob = json.dumps(prior_art.get("matches", [])[:8], ensure_ascii=False).lower()
    if not blob:
        return 0.0
    terms = {
        "snubber": ("snubber", "rc damping", "switch-node damping"),
        "post_lc": ("post filter", "lc filter", "pi filter"),
        "damping_branch": ("damping", "damper", "zobel"),
        "feedforward": ("feedforward", "feed-forward"),
    }
    for key, needles in terms.items():
        if key in family and any(needle in blob for needle in needles):
            return 0.15
    return 0.0


def _forge_score(item: dict[str, Any]) -> float:
    score = float(item.get("novelty", {}).get("score", 0.0))
    sim = item.get("simulation", {})
    flags = [flag for flag in sim.get("quality_flags", []) if flag != "ok"]
    if sim.get("ok"):
        score += 0.20
    score -= 0.10 * len(flags)
    metric_score = sim.get("score")
    target = sim.get("target_vout")
    if isinstance(metric_score, (int, float)) and isinstance(target, (int, float)) and target:
        score += max(0.0, 0.20 - min(0.20, float(metric_score) / max(float(target), 1.0)))
    il_ratio = sim.get("il_peak_ratio")
    if isinstance(il_ratio, (int, float)) and float(il_ratio) < 2.0:
        score += 0.05
    return round(max(0.0, min(1.0, score)), 4)


def _next_invention_move(candidates: list[dict[str, Any]]) -> str:
    if not candidates:
        return "No candidate survived generation; broaden mutation families."
    best = candidates[0]
    flags = [flag for flag in best.get("simulation", {}).get("quality_flags", []) if flag != "ok"]
    if flags:
        return (
            f"Best candidate {best['name']} still has {flags}; mutate the controller or damping values next."
        )
    return (
        f"Promote {best['name']} to a focused sweep: vary its new components and compare against the seed."
    )



# ---------------------------------------------------------------------------
# Static invention pipeline (no simulator)
# ---------------------------------------------------------------------------

def circuit_run_static_invention_pipeline(
    goal: str = "12V to 24V boost converter stress audit low ripple",
    constraints: str = "load 1A switching frequency 150kHz",
    topology: str = "boost_converter",
    max_candidates: int = 3,
    sweep_points: int = 3,
    include_artifacts: bool = False,
    prior_art_notes: list[str] | None = None,
) -> str:
    """Run the static half of the mutation-to-review pipeline.

    Builds the operation-block graph, applies typed mutation operators, runs
    static gates (netlist check, block contract, block delta, probe and RAW
    plan), compares each candidate with known operation-block families from
    :mod:`ltspice_knowhow.operation_reading`, records the invention-gap gate and
    plans (but does not execute) a bounded parameter sweep.  Measured gates
    stay open until the caller runs the simulation netlists and scores the
    logs with :func:`circuit_evaluate_mutation_measure_log`; human review is
    always required before calling any candidate new.
    """
    timestamp = datetime.now().isoformat(timespec="seconds")
    max_candidates = max(1, min(int(max_candidates), 6))
    sweep_points = max(1, min(int(sweep_points), 7))
    forge = _loads_json_tool(circuit_forge_invention_candidates(
        goal=goal,
        constraints=constraints,
        topology=topology,
        max_candidates=max_candidates,
        include_artifacts=True,
        prior_art_notes=prior_art_notes,
    ))
    candidates = [item for item in forge.get("candidates", []) if isinstance(item, dict)]
    block_graph = _operation_block_graph_from_plan(forge.get("operation_block_plan", []), candidates)
    operator_catalog = _loads_json_tool(circuit_mutation_operator_catalog(
        topology or str(forge.get("seed_topology", "")),
    ))
    operator_specs = operator_catalog.get("operators", [])
    for candidate in candidates:
        known_family_gate = _candidate_known_family_gate(candidate)
        candidate["known_family_gate"] = known_family_gate
        candidate["invention_gap_gate"] = _candidate_invention_gap_gate(candidate, known_family_gate)
        candidate["static_gates"] = _candidate_static_gates(candidate, block_graph, known_family_gate)
        candidate["measured_gates"] = {
            "ok": False,
            "skipped": True,
            "reason": "offline pipeline; run simulation_netlist and score the log",
        }
        candidate["parameter_sweep_plan"] = _mutation_sweep_plan(candidate, sweep_points)
        candidate["parameter_sweep"] = {
            "ok": False,
            "skipped": True,
            "reason": "sweep is planned but not executed offline",
        }
        candidate["sweep_maturity_gate"] = _candidate_sweep_maturity_gate(candidate)
    prior_art_count = int(forge.get("prior_art_summary", {}).get("count") or 0)
    prior_art_gate = {
        "ok": prior_art_count > 0,
        "summary": forge.get("prior_art_summary", {}),
        "interpretation": (
            "Caller-supplied prior-art context is present; do not infer patentability from it."
            if prior_art_count > 0
            else "No prior-art context was supplied; a prior-art search is still required."
        ),
    }
    for candidate in candidates:
        candidate["human_review_gate"] = _candidate_human_review_gate(candidate, prior_art_gate)
    statically_ready = [
        candidate for candidate in candidates
        if candidate.get("static_gates", {}).get("ok")
        and candidate.get("invention_gap_gate", {}).get("ok")
    ]
    result = {
        "ok": True,
        "pipeline_complete": False,
        "timestamp": timestamp,
        "goal": goal,
        "constraints": constraints,
        "seed_topology": forge.get("seed_topology"),
        "ready_for_measurement": bool(statically_ready),
        "ready_for_measurement_count": len(statically_ready),
        "ready_for_human_review": False,
        "stages": {
            "operation_block_graph": block_graph,
            "mutation_operator_specs": {
                "ok": bool(operator_specs),
                "implemented_operator_count": len(operator_specs),
                "operators": operator_specs,
            },
            "static_gates": _summarize_candidate_gate(candidates, "static_gates"),
            "invention_gap": _summarize_candidate_gate(candidates, "invention_gap_gate"),
            "measured_gates": _summarize_candidate_gate(candidates, "measured_gates"),
            "sweep_maturity": _summarize_candidate_gate(candidates, "sweep_maturity_gate"),
            "prior_art_gate": prior_art_gate,
            "human_review_gate": _summarize_candidate_gate(candidates, "human_review_gate"),
        },
        "candidates": candidates if include_artifacts else _strip_pipeline_artifacts(candidates),
        "best_candidate": _pipeline_best_candidate(statically_ready or candidates),
        "human_must_judge": [
            "Whether the operation mode is genuinely new over the closest known-family and prior-art matches.",
            "Whether measured benefits are useful enough to justify added parts and stress/efficiency tradeoffs.",
            "Whether parameter-sweep robustness remains under realistic tolerances and parasitics.",
            "Whether safety, manufacturability, and claim scope make sense before any invention disclosure.",
        ],
    }
    return json.dumps(result, ensure_ascii=False, indent=2)
