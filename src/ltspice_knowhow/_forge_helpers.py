"""Small pure helpers used by :mod:`ltspice_knowhow.forge`.

These are offline, dependency-free utilities: goal-text value extraction,
engineering-notation formatting, operation-block plan construction and the
static validators that check a block plan against a generated schema.
"""
from __future__ import annotations

import json
import re
from typing import Any


# ---------------------------------------------------------------------------
# Engineering notation and goal-text extraction
# ---------------------------------------------------------------------------

def _eng(value: float, unit: str) -> str:
    suffixes = [
        (1e9, "G"),
        (1e6, "Meg"),
        (1e3, "k"),
        (1.0, ""),
        (1e-3, "m"),
        (1e-6, "u"),
        (1e-9, "n"),
        (1e-12, "p"),
    ]
    abs_value = abs(value)
    for scale, suffix in suffixes:
        if abs_value >= scale or scale == 1e-12:
            number = value / scale
            if unit in {"ohm", "F", "H", "Hz", "s"}:
                return f"{number:.4g}{suffix}"
            return f"{number:.4g}{suffix}{unit}"
    return f"{value:.4g}"


def _number_with_suffix(value: str, suffix: str) -> float:
    scale = {
        "": 1.0,
        "m": 1e-3,
        "k": 1e3,
        "M": 1e6,
        "meg": 1e6,
        "g": 1e9,
    }
    # Frequency suffixes arrive lower-cased, so a bare "m" in a frequency
    # context is MHz rather than millihertz.
    s = suffix
    if suffix == "m":
        s = "M"
    return float(value) * scale.get(s, 1.0)


def _extract_frequency(goal: str, constraints: str, default: float) -> float:
    text = f"{goal} {constraints}"
    patterns = [
        r"(?i)(?:fc|cutoff|corner|resonant|resonance|f0|frequency)\s*(?:=|:|at|around|near)?\s*([0-9.]+)\s*([kmg]?hz)",
        r"(?i)([0-9.]+)\s*([kmg]?hz)",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return _number_with_suffix(match.group(1), match.group(2).lower().replace("hz", ""))
    return default


def _extract_resistance(goal: str, constraints: str, default: float) -> float:
    text = f"{goal} {constraints}"
    match = re.search(r"(?i)([0-9.]+)\s*(meg|k|m)?(?:ohm|ohms|r)\b", text)
    if not match:
        return default
    suffix = (match.group(2) or "").lower()
    if suffix == "meg":
        suffix = "M"
    return _number_with_suffix(match.group(1), suffix)


def _extract_current(goal: str, constraints: str, default: float) -> float:
    text = f"{goal} {constraints}"
    patterns = [
        r"(?i)(?:current|load|iout|output current)\s*(?:=|:|at|around|near)?\s*([0-9.]+)\s*(ma|a)\b",
        r"(?i)([0-9.]+)\s*(ma|a)\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            value = float(match.group(1))
            suffix = match.group(2).lower()
            return value * (1e-3 if suffix == "ma" else 1.0)
    return default


def _extract_voltage_ratio(goal: str, constraints: str) -> tuple[float, float]:
    text = f"{goal} {constraints}"
    patterns = [
        r"(?i)([0-9.]+)\s*v\s*(?:input|in|vin|supply)?\s*(?:to|->|=>)\s*([0-9.]+)\s*v\s*(?:output|out|vout)?",
        r"(?i)from\s*([0-9.]+)\s*v\s*to\s*([0-9.]+)\s*v",
        r"(?i)(?:input|in|vin|supply)\s*(?:=|:)?\s*([0-9.]+)\s*v.*?(?:output|out|vout)\s*(?:=|:)?\s*([0-9.]+)\s*v",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return float(match.group(1)), float(match.group(2))
    return 5.0, 2.5


# ---------------------------------------------------------------------------
# Operation-block plans and generation contracts
# ---------------------------------------------------------------------------

def _block_plan(
    block_id: str,
    label: str,
    role: str,
    required_ports: list[str],
    validation_probes: list[str],
    state_variables: list[str] | None = None,
    design_degrees_of_freedom: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": block_id,
        "label": label,
        "role": role,
        "required_ports": required_ports,
        "state_variables": state_variables or [],
        "design_degrees_of_freedom": design_degrees_of_freedom or [],
        "validation_probes": validation_probes,
    }


def _operation_block_plan_for_topology(topology: str) -> list[dict[str, Any]]:
    plans: dict[str, list[dict[str, Any]]] = {
        "rc_lowpass": [
            _block_plan("excitation_input", "input source", "excitation", ["in", "0"], ["V(in)"]),
            _block_plan(
                "passive_filter_state",
                "RC low-pass state",
                "energy_storage",
                ["in", "out", "0"],
                ["V(out)", "I(C1)"],
                state_variables=["V(out)"],
                design_degrees_of_freedom=["R1", "C1", "target cutoff"],
            ),
            _block_plan("output_load_boundary", "output/load boundary", "output", ["out", "0"], ["V(out)"]),
        ],
        "rc_highpass": [
            _block_plan("excitation_input", "input source", "excitation", ["in", "0"], ["V(in)"]),
            _block_plan(
                "passive_filter_state",
                "RC high-pass state",
                "energy_storage",
                ["in", "out", "0"],
                ["V(out)", "I(C1)"],
                state_variables=["V(in,out)"],
                design_degrees_of_freedom=["R1", "C1", "target cutoff"],
            ),
            _block_plan("output_load_boundary", "output/load boundary", "output", ["out", "0"], ["V(out)"]),
        ],
        "voltage_divider": [
            _block_plan("excitation_input", "input source", "excitation", ["in", "0"], ["V(in)"]),
            _block_plan(
                "ratio_network",
                "resistive ratio network",
                "passive_ratio",
                ["in", "out", "0"],
                ["V(out)"],
                design_degrees_of_freedom=["R1", "R2", "target ratio"],
            ),
            _block_plan("output_load_boundary", "output/load boundary", "output", ["out", "0"], ["V(out)"]),
        ],
        "buck_converter": [
            _block_plan("excitation_input", "input supply", "excitation", ["vin", "0"], ["V(vin)", "I(VIN)"]),
            _block_plan("control_drive", "PWM gate drive", "control", ["gate", "0"], ["V(gate)"]),
            _block_plan("switching_power_core", "high-side switch path", "switching_core", ["vin", "sw", "gate", "0"], ["V(sw)", "I(SMAIN)"]),
            _block_plan("freewheel_rectification", "freewheel diode path", "rectification", ["sw", "0"], ["I(D1)", "V(sw)"]),
            _block_plan(
                "output_filter_load",
                "inductor/capacitor/load output stage",
                "energy_storage_output",
                ["sw", "out", "0"],
                ["I(L1)", "V(out)", "I(COUT)"],
                state_variables=["I(L1)", "V(out)"],
                design_degrees_of_freedom=["duty", "L1", "COUT", "fsw"],
            ),
        ],
        "boost_converter": [
            _block_plan("excitation_input", "input supply", "excitation", ["vin", "0"], ["V(vin)", "I(VIN)"]),
            _block_plan("control_drive", "soft-start PWM gate drive", "control", ["gate", "0"], ["V(gate)"]),
            _block_plan(
                "switching_energy_storage",
                "input inductor and switch charge interval",
                "energy_storage_switching",
                ["vin", "sw", "gate", "0"],
                ["I(L1)", "V(sw)", "I(SMAIN)"],
                state_variables=["I(L1)"],
                design_degrees_of_freedom=["duty", "L1", "fsw", "soft_start"],
            ),
            _block_plan("rectification_transfer", "diode transfer path", "rectification", ["sw", "out"], ["I(D1)", "V(out)"]),
            _block_plan(
                "output_filter_load",
                "output capacitor/load stage",
                "energy_storage_output",
                ["out", "0"],
                ["V(out)", "I(COUT)", "I(RLOAD)"],
                state_variables=["V(out)"],
                design_degrees_of_freedom=["COUT", "ESR", "load"],
            ),
        ],
    }
    return json.loads(json.dumps(plans.get(topology, [
        _block_plan("candidate_core", "unclassified candidate core", "unknown", ["in", "out", "0"], ["V(out)"]),
    ])))


def _topology_generation_contract(topology: str) -> dict[str, Any]:
    return {
        "source_layer": "specification -> operation_block_plan -> topology_template -> LTspice_netlist",
        "topology": topology,
        "requires_block_plan": True,
        "requires_static_netlist_check": True,
        "requires_operation_reading": True,
        "requires_raw_or_measure_validation_before_claim": True,
        "eda_handoff_allowed_after": [
            "static netlist check",
            "operation-block contract",
            "RAW/.measure evidence for the selected operating mode",
        ],
    }


def _validate_operation_block_plan(plan: Any) -> dict[str, Any]:
    warnings: list[str] = []
    if not isinstance(plan, list) or not plan:
        return {"ok": False, "warnings": ["operation_block_plan must be a non-empty list"]}
    seen_ids: set[str] = set()
    required_fields = {
        "id",
        "label",
        "role",
        "required_ports",
        "state_variables",
        "design_degrees_of_freedom",
        "validation_probes",
    }
    for index, block in enumerate(plan):
        if not isinstance(block, dict):
            warnings.append(f"operation_block_plan[{index}] must be an object")
            continue
        missing = sorted(required_fields - set(block))
        if missing:
            warnings.append(f"operation_block_plan[{index}] missing fields: {', '.join(missing)}")
        block_id = block.get("id")
        if type(block_id) is not str or not block_id.strip() or not re.match(r"^[a-z][a-z0-9_]*$", block_id):
            warnings.append(f"operation_block_plan[{index}].id must be a stable machine token")
        elif block_id in seen_ids:
            warnings.append(f"operation_block_plan id must be unique: {block_id}")
        else:
            seen_ids.add(block_id)
        for field in ["label", "role"]:
            value = block.get(field)
            if type(value) is not str or not value.strip():
                warnings.append(f"operation_block_plan[{index}].{field} must be a non-empty string")
        for field in ["required_ports", "state_variables", "design_degrees_of_freedom", "validation_probes"]:
            values = block.get(field)
            if not isinstance(values, list):
                warnings.append(f"operation_block_plan[{index}].{field} must be a list")
                continue
            bad_items = [
                item_i for item_i, item in enumerate(values)
                if type(item) is not str or not item.strip()
            ]
            if bad_items:
                warnings.append(
                    f"operation_block_plan[{index}].{field} entries must be non-empty strings: {bad_items}"
                )
        probes = block.get("validation_probes", [])
        if isinstance(probes, list) and not probes:
            warnings.append(f"operation_block_plan[{index}] needs at least one validation probe")
    return {"ok": not warnings, "warnings": warnings}


def _validate_generation_contract_against_schema(
    operation_block_plan: Any,
    schema: Any,
) -> dict[str, Any]:
    """Check that a topology-generation plan resolves to the generated schema."""
    plan_contract = _validate_operation_block_plan(operation_block_plan)
    warnings: list[str] = list(plan_contract.get("warnings", []))
    if not isinstance(schema, dict):
        warnings.append("structured_schema must be an object")
        return {"ok": False, "warnings": warnings}
    nets = schema.get("nets", [])
    components = schema.get("componentInstances", [])
    net_names = {
        str(row.get("name", "")).strip()
        for row in nets
        if isinstance(row, dict) and str(row.get("name", "")).strip()
    }
    component_names = {
        str(row.get("name", "")).strip()
        for row in components
        if isinstance(row, dict) and str(row.get("name", "")).strip()
    }
    if not net_names:
        warnings.append("structured_schema.nets must contain named nets")
    if not component_names:
        warnings.append("structured_schema.componentInstances must contain named components")
    if not isinstance(operation_block_plan, list):
        operation_block_plan = []
    for block_index, block in enumerate(operation_block_plan):
        if not isinstance(block, dict):
            continue
        block_id = str(block.get("id", f"block_{block_index}"))
        required_ports = block.get("required_ports", [])
        if isinstance(required_ports, list):
            for port in required_ports:
                if type(port) is str and port.strip() and port.strip() not in net_names:
                    warnings.append(
                        f"operation_block_plan[{block_index}] required port does not match generated net: {block_id}.{port.strip()}"
                    )
        validation_probes = block.get("validation_probes", [])
        if isinstance(validation_probes, list):
            for probe in validation_probes:
                if type(probe) is not str or not probe.strip():
                    continue
                _validate_generation_probe_reference(
                    probe.strip(),
                    block_index,
                    block_id,
                    net_names,
                    component_names,
                    warnings,
                )
    return {
        "ok": not warnings,
        "warnings": warnings,
        "net_count": len(net_names),
        "component_count": len(component_names),
        "checked_blocks": len(operation_block_plan),
    }


def _validate_generation_probe_reference(
    probe: str,
    block_index: int,
    block_id: str,
    net_names: set[str],
    component_names: set[str],
    warnings: list[str],
) -> None:
    match = re.fullmatch(r"([VI])\(([^()]+)\)", probe.strip())
    if not match:
        warnings.append(
            f"operation_block_plan[{block_index}] validation probe should be V(net) or I(component): {block_id}.{probe}"
        )
        return
    kind, ref_text = match.groups()
    refs = [part.strip() for part in ref_text.split(",") if part.strip()]
    if not refs:
        warnings.append(
            f"operation_block_plan[{block_index}] validation probe is empty: {block_id}.{probe}"
        )
        return
    if kind == "V":
        for node in refs:
            if node not in net_names:
                warnings.append(
                    f"operation_block_plan[{block_index}] voltage probe does not match generated net: {block_id}.{probe}"
                )
    elif kind == "I":
        if len(refs) != 1 or refs[0] not in component_names:
            warnings.append(
                f"operation_block_plan[{block_index}] current probe does not match generated component: {block_id}.{probe}"
            )
