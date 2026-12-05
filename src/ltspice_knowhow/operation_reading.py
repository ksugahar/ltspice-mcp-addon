"""Offline circuit operation reading and block decomposition."""

from __future__ import annotations

import ast
import json
import math
import re
from dataclasses import dataclass
from statistics import median
from typing import Any

from .conversion import asc_to_netlist


GROUND_NODES = {"0", "gnd", "ground"}


@dataclass(frozen=True)
class Component:
    name: str
    prefix: str
    kind: str
    nodes: tuple[str, ...]
    value: str = ""
    line: str = ""

    def as_dict(self) -> dict[str, Any]:
        parsed = _parse_numeric_value(self.value)
        data: dict[str, Any] = {
            "name": self.name,
            "kind": self.kind,
            "prefix": self.prefix,
            "nodes": list(self.nodes),
            "value": self.value,
        }
        if parsed is not None:
            data["numeric_value"] = parsed
        return data


@dataclass(frozen=True)
class SubcktDef:
    name: str
    pins: tuple[str, ...]
    defaults: dict[str, str]
    components: tuple[Component, ...]
    directives: tuple[str, ...] = ()


def circuit_explain_operation(
    netlist: str,
    focus: str = "",
    assumed_output_node: str = "",
) -> str:
    """Read a SPICE netlist and explain why the circuit works.

    Args:
        netlist: SPICE/LTspice netlist text.
        focus: Optional reading focus, for example ``startup``, ``small-signal``,
            ``power stage``, ``bias``, or ``failure mode``.
        assumed_output_node: Optional output node hint when the netlist does not
            use a conventional ``out`` node.

    Returns:
        JSON with parsed components, recognized topology, qualitative operating
        principle, first-order equations, state variables, and probes to verify
        the explanation.
    """
    components, directives = _parse_netlist(netlist)
    components = _apply_directive_initial_conditions(components, directives)
    node_map = _node_map(components)
    recognizers = [
        _recognize_boost,
        _recognize_buck,
        _recognize_supply_decoupling_load_step,
        _recognize_coupled_inductor_transformer,
        _recognize_vccs_transconductance_amp,
        _recognize_vcvs_voltage_gain_cell,
        _recognize_cccs_current_gain_cell,
        _recognize_ccvs_transresistance_cell,
        _recognize_current_source_capacitor_ramp,
        _recognize_capacitive_charge_sharing,
        _recognize_parallel_rlc_damped_tank,
        _recognize_lc_tank_oscillation,
        _recognize_parallel_rc_voltage_decay,
        _recognize_voltage_source_inductor_ramp,
        _recognize_series_rl_step_current,
        _recognize_sine_rl_lowpass_phase_lag,
        _recognize_sine_rl_highpass_phase_lead,
        _recognize_zener_clamped_inductor_flyback,
        _recognize_series_rc_snubber_inductor_absorb,
        _recognize_diode_clamped_inductor_freewheel,
        _recognize_parallel_rl_current_decay,
        lambda current_components, current_output: _recognize_switch_sample_and_hold(
            current_components,
            current_output,
            directives,
        ),
        lambda current_components, current_output: _recognize_voltage_controlled_switch_load_gate(
            current_components,
            current_output,
            directives,
        ),
        lambda current_components, current_output: _recognize_current_controlled_switch_load_gate(
            current_components,
            current_output,
            directives,
        ),
        _recognize_sallen_key_lowpass,
        _recognize_schmitt_trigger,
        _recognize_behavioral_smooth_comparator,
        _recognize_behavioral_comparator,
        _recognize_behavioral_one_sided_limiter,
        _recognize_opamp_output_limited_non_inverting_amp,
        _recognize_opamp_output_limited_inverting_amp,
        _recognize_behavioral_limiter,
        _recognize_opamp_comparator,
        _recognize_rc_lowpass_non_inverting_amp,
        _recognize_opamp_inverting_summing_amp,
        _recognize_opamp_difference_amp,
        _recognize_opamp_transimpedance_amp,
        _recognize_opamp_precision_rectifier,
        _recognize_opamp_inverting_active_lowpass,
        _recognize_opamp_inverting_integrator,
        _recognize_opamp_inverting_active_highpass,
        _recognize_opamp_inverting_differentiator,
        _recognize_opamp_feedback_compensation,
        _recognize_opamp,
        _recognize_bjt_differential_pair,
        _recognize_mos_differential_pair,
        _recognize_current_mirror,
        _recognize_zener_emitter_follower_regulator,
        _recognize_bjt_complementary_emitter_follower,
        _recognize_pnp_emitter_follower,
        _recognize_bjt_sziklai_emitter_follower,
        _recognize_pnp_common_emitter,
        _recognize_bjt_common_base,
        _recognize_bjt_darlington_emitter_follower,
        _recognize_bjt_emitter_follower,
        _recognize_bjt_cascode_common_emitter,
        _recognize_bjt_common_emitter_diode_load,
        _recognize_bjt_common_emitter,
        _recognize_mosfet_cascode_common_source,
        _recognize_jfet_common_gate,
        _recognize_mosfet_common_gate,
        _recognize_mos_complementary_source_follower,
        _recognize_pmos_source_follower,
        _recognize_pmos_common_source,
        _recognize_jfet_source_follower,
        _recognize_jfet_current_sink,
        _recognize_jfet_common_source,
        _recognize_mosfet_source_follower,
        _recognize_mosfet_common_source_diode_load,
        _recognize_mosfet_common_source,
        _recognize_loaded_rc_lowpass,
        _recognize_pwm_rc_lowpass_smoother,
        _recognize_pulse_rc_lowpass_edge_slew,
        _recognize_pwl_ramp_rc_lowpass,
        _recognize_sine_rc_lowpass_phase_lag,
        _recognize_rc_lowpass,
        _recognize_diode_clamper_dc_restorer,
        _recognize_pulse_rc_highpass_ac_coupler,
        _recognize_pulse_rc_highpass_edge_detector,
        _recognize_sine_rc_highpass_phase_lead,
        _recognize_pwl_ramp_rc_highpass,
        _recognize_rc_highpass,
        _recognize_bridge_rectifier,
        _recognize_center_tapped_full_wave_rectifier,
        _recognize_diode_capacitor_voltage_doubler,
        _recognize_diode_clipper_limiter,
        _recognize_zener_shunt_regulator,
        _recognize_series_lc_notch,
        _recognize_voltage_divider,
        _recognize_rectifier,
        _recognize_rlc_bandpass,
        _recognize_rlc_resonant_lowpass,
    ]
    recognized: dict[str, Any] | None = None
    for recognizer in recognizers:
        recognized = recognizer(components, assumed_output_node)
        if recognized:
            break
    if recognized is None:
        recognized = _generic_reading(components, assumed_output_node)
    waveform_expectations = recognized.get("expected_waveform_signatures")
    if not waveform_expectations:
        waveform_expectations = _default_waveform_expectations(recognized)

    result = {
        "ok": True,
        "focus": focus,
        "recognized_topology": recognized["topology"],
        "primary_output_node": recognized.get("primary_output_node", ""),
        "input_node": recognized.get("input_node", ""),
        "confidence": recognized["confidence"],
        "summary": recognized["summary"],
        "component_roles": recognized["component_roles"],
        "current_paths": recognized["current_paths"],
        "why_it_works": recognized["why_it_works"],
        "state_variables": recognized["state_variables"],
        "dominant_equations": recognized["dominant_equations"],
        "operating_regions": recognized["operating_regions"],
        "stage_interactions": recognized.get("stage_interactions", []),
        "expected_waveform_signatures": waveform_expectations,
        "simulation_probe_plan": recognized["simulation_probe_plan"],
        "design_risks": recognized["design_risks"],
        "reading_method": _reading_method(),
        "directives": directives,
        "nodes": _node_summary(node_map),
        "components": [component.as_dict() for component in components],
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


def circuit_explain_asc_operation(
    asc_text: str,
    focus: str = "",
    assumed_output_node: str = "",
    include_netlist: bool = False,
) -> str:
    """Convert an LTspice ASC schematic to CIR/netlist form and read operation.

    Args:
        asc_text: LTspice ``.asc`` text.
        focus: Optional reading focus.
        assumed_output_node: Optional output-node hint.
        include_netlist: Include converted CIR text in the response.

    Returns:
        JSON explanation with the converted netlist as the graph-reading layer.
    """
    try:
        netlist = asc_to_netlist(asc_text, use_ltspice=False)
        explanation = json.loads(circuit_explain_operation(
            netlist,
            focus=focus,
            assumed_output_node=assumed_output_node,
        ))
        result: dict[str, Any] = {
            "ok": True,
            "source_format": "asc",
            "reading_layer": "ASC -> CIR/netlist connectivity -> operation explanation",
            "explanation": explanation,
        }
        if include_netlist:
            result["netlist"] = netlist
        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as exc:
        return json.dumps({
            "ok": False,
            "source_format": "asc",
            "error": f"{type(exc).__name__}: {exc}",
        }, ensure_ascii=False, indent=2)


def circuit_explain_operation_blocks(
    netlist: str,
    focus: str = "",
    assumed_output_node: str = "",
) -> str:
    """Explain a circuit as ordered operation blocks.

    Args:
        netlist: SPICE/LTspice netlist text.
        focus: Optional reading focus, for example ``bias``, ``small-signal``,
            ``feedback``, ``power stage``, or ``failure mode``.
        assumed_output_node: Optional output-node hint.

    Returns:
        JSON with the normal operation reading plus a block-level view:
        excitation/input conditioning, bias/reference, active core, feedback,
        output/load, protection, and energy-storage blocks where applicable.
    """
    components, directives = _parse_netlist(netlist)
    components = _apply_directive_initial_conditions(components, directives)
    explanation = json.loads(circuit_explain_operation(
        netlist,
        focus=focus,
        assumed_output_node=assumed_output_node,
    ))
    blocks = _infer_operation_blocks(components, explanation)
    result = {
        "ok": bool(explanation.get("ok", True)),
        "focus": focus,
        "recognized_topology": explanation.get("recognized_topology", ""),
        "primary_output_node": explanation.get("primary_output_node", ""),
        "input_node": explanation.get("input_node", ""),
        "confidence": explanation.get("confidence", ""),
        "summary": explanation.get("summary", ""),
        "operation_blocks": blocks,
        "block_reading_sequence": [
            {
                "id": block["id"],
                "label": block["label"],
                "function": block["function"],
            }
            for block in blocks
        ],
        "block_interactions": _operation_block_interactions(blocks, explanation),
        "method": [
            "Read source, control-drive, and bias blocks before gain or switching blocks.",
            "Name each block by its local energy/current law, not only by component names.",
            "Tie every feedback block to the summing/control node it returns to.",
            "Use probes at block boundaries so RAW checks can verify each local claim.",
        ],
        "base_operation_reading": {
            "component_roles": explanation.get("component_roles", {}),
            "current_paths": explanation.get("current_paths", []),
            "dominant_equations": explanation.get("dominant_equations", []),
            "operating_regions": explanation.get("operating_regions", []),
            "simulation_probe_plan": explanation.get("simulation_probe_plan", []),
            "design_risks": explanation.get("design_risks", []),
        },
        "directives": directives,
        "components": [component.as_dict() for component in components],
    }
    return json.dumps(result, ensure_ascii=False, indent=2)


def circuit_explain_asc_operation_blocks(
    asc_text: str,
    focus: str = "",
    assumed_output_node: str = "",
    include_netlist: bool = False,
) -> str:
    """Convert an LTspice ASC schematic and explain it as operation blocks."""
    try:
        netlist = asc_to_netlist(asc_text, use_ltspice=False)
        block_reading = json.loads(circuit_explain_operation_blocks(
            netlist,
            focus=focus,
            assumed_output_node=assumed_output_node,
        ))
        result: dict[str, Any] = {
            "ok": True,
            "source_format": "asc",
            "reading_layer": "ASC -> CIR/netlist connectivity -> operation blocks",
            "block_reading": block_reading,
        }
        if include_netlist:
            result["netlist"] = netlist
        return json.dumps(result, ensure_ascii=False, indent=2)
    except Exception as exc:
        return json.dumps({
            "ok": False,
            "source_format": "asc",
            "error": f"{type(exc).__name__}: {exc}",
        }, ensure_ascii=False, indent=2)


def _parse_netlist(netlist: str) -> tuple[list[Component], list[str]]:
    components: list[Component] = []
    directives: list[str] = []
    subckts: dict[str, SubcktDef] = {}
    global_params: dict[str, str] = {}
    active_subckt: tuple[str, tuple[str, ...], dict[str, str]] | None = None
    subckt_components: list[Component] = []
    subckt_directives: list[str] = []
    for line in _logical_netlist_lines(netlist):
        lower = line.lower()
        if lower.startswith(".subckt"):
            directives.append(line)
            active_subckt = _parse_subckt_header(line)
            subckt_components = []
            subckt_directives = []
            continue
        if active_subckt is not None:
            if lower.startswith(".ends"):
                directives.append(line)
                name, pins, defaults = active_subckt
                subckts[name.lower()] = SubcktDef(
                    name=name,
                    pins=pins,
                    defaults=defaults,
                    components=tuple(subckt_components),
                    directives=tuple(subckt_directives),
                )
                active_subckt = None
                subckt_components = []
                subckt_directives = []
                continue
            if line.startswith("."):
                directives.append(line)
                subckt_directives.append(line)
                continue
            parsed = _parse_component_line(line)
            if parsed is not None:
                subckt_components.append(parsed)
            continue
        if line.startswith("."):
            directives.append(line)
            if _is_param_directive(line):
                global_params.update(_parse_param_directive(line))
            continue
        parsed = _parse_component_line(line)
        if parsed is not None:
            components.append(parsed)
    if global_params:
        components = [_substitute_component_params(component, global_params) for component in components]
        subckts = _substitute_subckt_defaults(subckts, global_params)
    if subckts:
        components = _expand_subcircuit_instances(components, subckts)
    return components, directives


def _apply_directive_initial_conditions(
    components: list[Component],
    directives: list[str],
) -> list[Component]:
    node_ics = _parse_node_initial_conditions(directives)
    if not node_ics:
        return components
    updated: list[Component] = []
    for component in components:
        if component.kind != "capacitor" or _initial_condition_value(component.value) is not None:
            updated.append(component)
            continue
        node = _non_ground_node(component)
        if not node:
            updated.append(component)
            continue
        initial_voltage = node_ics.get(node.lower())
        if initial_voltage is None:
            updated.append(component)
            continue
        oriented_initial = initial_voltage if component.nodes[0] == node else -initial_voltage
        updated.append(Component(
            name=component.name,
            prefix=component.prefix,
            kind=component.kind,
            nodes=component.nodes,
            value=f"{component.value} IC={oriented_initial:.12g}".strip(),
            line=component.line,
        ))
    return updated


def _parse_node_initial_conditions(directives: list[str]) -> dict[str, float]:
    node_ics: dict[str, float] = {}
    for directive in directives:
        if not directive.lower().startswith(".ic"):
            continue
        for match in re.finditer(
            r"V\s*\(\s*(?P<node>[^)]+?)\s*\)\s*=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?[A-Za-z]*)",
            directive,
            flags=re.IGNORECASE,
        ):
            value = _parse_numeric_value(match.group("value"))
            node = match.group("node").strip()
            if node and value is not None:
                node_ics[node.lower()] = value
    return node_ics


def _logical_netlist_lines(netlist: str) -> list[str]:
    from .parser.netlist_to_asc import without_title

    lines: list[str] = []
    current = ""
    for raw in without_title(netlist).splitlines():
        line = _clean_line(raw)
        if not line:
            continue
        if line.startswith("+"):
            continuation = line[1:].strip()
            if current:
                current = f"{current} {continuation}".strip()
            else:
                current = continuation
            continue
        if current:
            lines.append(current)
        current = line
    if current:
        lines.append(current)
    return lines


def _is_param_directive(line: str) -> bool:
    lower = line.lower()
    return lower == ".param" or lower == ".params" or lower.startswith(".param ") or lower.startswith(".params ")


def _parse_param_directive(line: str) -> dict[str, str]:
    tokens = line.split()
    if not tokens:
        return {}
    return _parse_param_assignments(tokens[1:])


def _parse_subckt_header(line: str) -> tuple[str, tuple[str, ...], dict[str, str]] | None:
    tokens = line.split()
    if len(tokens) < 2:
        return None
    name = tokens[1]
    rest = tokens[2:]
    param_start: int | None = None
    for index, token in enumerate(rest):
        lower = token.lower()
        if lower in {"param:", "params:"}:
            param_start = index
            break
        if "=" in token or (index + 1 < len(rest) and rest[index + 1] == "="):
            param_start = index
            break
    pins = rest if param_start is None else rest[:param_start]
    param_tokens = [] if param_start is None else rest[param_start:]
    return name, tuple(pins), _parse_param_assignments(param_tokens)


def _parse_param_assignments(tokens: list[str] | tuple[str, ...]) -> dict[str, str]:
    params: dict[str, str] = {}
    for token in _normalize_param_assignment_tokens(tokens):
        if token.lower() in {"param:", "params:"} or "=" not in token:
            continue
        name, value = token.split("=", 1)
        key = name.strip().strip("{}").lower()
        if key:
            params[key] = value.strip().rstrip(",")
    return params


def _normalize_param_assignment_tokens(tokens: list[str] | tuple[str, ...]) -> list[str]:
    normalized: list[str] = []
    index = 0
    while index < len(tokens):
        token = str(tokens[index]).strip()
        if not token:
            index += 1
            continue
        lower = token.lower()
        if lower in {"param:", "params:"}:
            normalized.append(token)
            index += 1
            continue
        if token == "=":
            if normalized and index + 1 < len(tokens):
                normalized[-1] = f"{normalized[-1]}={tokens[index + 1]}"
                index += 2
                continue
            index += 1
            continue
        if token.endswith("=") and index + 1 < len(tokens):
            normalized.append(f"{token}{tokens[index + 1]}")
            index += 2
            continue
        if "=" not in token and index + 1 < len(tokens) and str(tokens[index + 1]).strip() == "=":
            if index + 2 < len(tokens):
                normalized.append(f"{token}={tokens[index + 2]}")
                index += 3
                continue
        normalized.append(token)
        index += 1
    return normalized


def _expand_subcircuit_instances(
    components: list[Component],
    subckts: dict[str, SubcktDef],
) -> list[Component]:
    expanded = list(components)
    queue: list[tuple[Component, int]] = [
        (component, 0)
        for component in components
        if component.prefix == "X"
    ]
    while queue:
        component, depth = queue.pop(0)
        if depth >= 4:
            continue
        children = _expand_one_subcircuit_instance(component, subckts)
        expanded.extend(children)
        queue.extend((child, depth + 1) for child in children if child.prefix == "X")
    return expanded


def _substitute_component_params(component: Component, params: dict[str, str]) -> Component:
    value = _substitute_subckt_params(component.value, params)
    if value == component.value:
        return component
    return Component(
        name=component.name,
        prefix=component.prefix,
        kind=component.kind,
        nodes=component.nodes,
        value=value,
        line=component.line,
    )


def _substitute_subckt_defaults(
    subckts: dict[str, SubcktDef],
    params: dict[str, str],
) -> dict[str, SubcktDef]:
    return {
        key: SubcktDef(
            name=subckt.name,
            pins=subckt.pins,
            defaults={
                name: _substitute_subckt_params(value, params)
                for name, value in subckt.defaults.items()
            },
            components=subckt.components,
            directives=subckt.directives,
        )
        for key, subckt in subckts.items()
    }


def _expand_one_subcircuit_instance(
    component: Component,
    subckts: dict[str, SubcktDef],
) -> list[Component]:
    parsed = _parse_x_instance(component)
    if parsed is None:
        return []
    subckt_name, instance_params = parsed
    subckt = subckts.get(subckt_name.lower())
    if subckt is None or len(component.nodes) != len(subckt.pins):
        return []
    pin_map = {
        pin.lower(): node
        for pin, node in zip(subckt.pins, component.nodes, strict=False)
    }
    params = {**subckt.defaults, **instance_params}
    return [
        _expand_subckt_component(component, internal, subckt, pin_map, params)
        for internal in subckt.components
    ]


def _parse_x_instance(component: Component) -> tuple[str, dict[str, str]] | None:
    tokens = component.value.split()
    if not tokens:
        return None
    subckt_name = tokens[0]
    params = _parse_param_assignments(tokens[1:])
    return subckt_name, params


def _expand_subckt_component(
    instance: Component,
    internal: Component,
    subckt: SubcktDef,
    pin_map: dict[str, str],
    params: dict[str, str],
) -> Component:
    def map_node(node: str) -> str:
        if _is_ground(node):
            return "0"
        mapped = pin_map.get(node.lower())
        if mapped is not None:
            return mapped
        return f"{instance.name}${node}"

    value = _substitute_subckt_params(internal.value, params)
    return Component(
        name=f"{instance.name}.{internal.name}",
        prefix=internal.prefix,
        kind=internal.kind,
        nodes=tuple(map_node(node) for node in internal.nodes),
        value=value,
        line=f"{internal.line} ; expanded from {instance.name} ({subckt.name})",
    )


def _substitute_subckt_params(value: str, params: dict[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        expression = match.group(1).strip()
        key = expression.lower()
        if key in params:
            return params[key]
        evaluated = _evaluate_param_expression(expression, params)
        if evaluated is None:
            return match.group(0)
        return _format_param_number(evaluated)

    return re.sub(r"\{([^{}]+)\}", replace, value)


def _evaluate_param_expression(expression: str, params: dict[str, str]) -> float | None:
    expanded = expression
    for name, value in sorted(params.items(), key=lambda item: len(item[0]), reverse=True):
        numeric = _parse_numeric_value(value)
        if numeric is None:
            continue
        expanded = re.sub(
            r"\b" + re.escape(name) + r"\b",
            repr(numeric),
            expanded,
            flags=re.IGNORECASE,
        )
    try:
        tree = ast.parse(expanded, mode="eval")
    except SyntaxError:
        return None
    allowed = (
        ast.Expression,
        ast.BinOp,
        ast.UnaryOp,
        ast.Constant,
        ast.Add,
        ast.Sub,
        ast.Mult,
        ast.Div,
        ast.Pow,
        ast.Mod,
        ast.UAdd,
        ast.USub,
    )
    if any(not isinstance(node, allowed) for node in ast.walk(tree)):
        return None
    try:
        value = eval(compile(tree, "<ltspice-param>", "eval"), {"__builtins__": {}}, {})
    except Exception:
        return None
    if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
        return None
    return float(value)


def _format_param_number(value: float) -> str:
    return f"{value:.12g}"


def _clean_line(raw: str) -> str:
    line = raw.strip()
    if not line:
        return ""
    if line.startswith("*"):
        return ""
    if ";" in line:
        line = line.split(";", 1)[0].strip()
    return line


def _parse_component_line(line: str) -> Component | None:
    tokens = line.split()
    if not tokens:
        return None
    name = tokens[0]
    prefix = name[:1].upper()
    if prefix not in set("RCLKVIDQJMBESFGHXW"):
        return None
    kind = _kind_from_prefix(prefix, name)
    nodes: list[str]
    value_tokens: list[str]
    if prefix in {"R", "C", "L", "V", "I", "D", "B"}:
        nodes = tokens[1:3]
        value_tokens = tokens[3:]
    elif prefix == "K":
        nodes = tokens[1:3]
        value_tokens = tokens[3:]
    elif prefix in {"E", "G", "S"}:
        nodes = tokens[1:5]
        value_tokens = tokens[5:]
    elif prefix in {"F", "H", "W"}:
        nodes = tokens[1:3]
        value_tokens = tokens[3:]
    elif prefix == "Q":
        nodes = tokens[1:4]
        value_tokens = tokens[4:]
    elif prefix == "J":
        nodes = tokens[1:4]
        value_tokens = tokens[4:]
    elif prefix == "M":
        nodes = tokens[1:5]
        value_tokens = tokens[5:]
    elif prefix == "X":
        tail = tokens[1:]
        if not tail:
            return None
        first_param_index = _first_x_param_index(tail)
        subckt_index = first_param_index - 1 if first_param_index is not None else len(tail) - 1
        if subckt_index < 1:
            return None
        nodes = tail[:subckt_index]
        value_tokens = tail[subckt_index:]
    else:
        return None
    if len(nodes) < 2:
        return None
    return Component(
        name=name,
        prefix=prefix,
        kind=kind,
        nodes=tuple(nodes),
        value=" ".join(value_tokens),
        line=line,
    )


def _first_x_param_index(tokens: list[str]) -> int | None:
    for index, token in enumerate(tokens):
        lower = token.lower()
        if lower in {"param:", "params:"}:
            return index
        if token == "=" and index > 0:
            return index - 1
        if "=" in token:
            return index
    return None


def _kind_from_prefix(prefix: str, name: str) -> str:
    if prefix == "R":
        return "resistor"
    if prefix == "C":
        return "capacitor"
    if prefix == "L":
        return "inductor"
    if prefix == "K":
        return "magnetic_coupling"
    if prefix == "V":
        return "voltage_source"
    if prefix == "I":
        return "current_source"
    if prefix == "D":
        return "diode"
    if prefix == "Q":
        return "bjt"
    if prefix == "J":
        return "jfet"
    if prefix == "M":
        return "mosfet"
    if prefix == "B":
        return "behavioral_source"
    if prefix == "E":
        return "vcvs"
    if prefix == "G":
        return "vccs"
    if prefix == "S":
        return "voltage_controlled_switch"
    if prefix == "W":
        return "current_controlled_switch"
    if prefix == "F":
        return "cccs"
    if prefix == "H":
        return "ccvs"
    if prefix == "X":
        return "subcircuit"
    return f"unknown_{name}"


def _parse_numeric_value(value: str) -> float | None:
    if not value:
        return None
    match = re.search(r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)([A-Za-z]*)", value)
    if not match:
        return None
    number = float(match.group(1))
    suffix = match.group(2).lower()
    if suffix.startswith("meg"):
        return number * 1e6
    multipliers = {
        "f": 1e-15,
        "p": 1e-12,
        "n": 1e-9,
        "u": 1e-6,
        "m": 1e-3,
        "k": 1e3,
        "g": 1e9,
        "t": 1e12,
    }
    if suffix:
        return number * multipliers.get(suffix[0], 1.0)
    return number


def _parse_pwl_points(value: str) -> list[tuple[float, float]]:
    match = re.search(r"\bPWL\s*\((?P<body>[^)]*)\)", value, flags=re.IGNORECASE)
    if not match:
        return []
    tokens = [token for token in re.split(r"[\s,]+", match.group("body").strip()) if token]
    if len(tokens) < 4 or len(tokens) % 2:
        return []
    points: list[tuple[float, float]] = []
    for index in range(0, len(tokens), 2):
        time = _parse_numeric_value(tokens[index])
        voltage = _parse_numeric_value(tokens[index + 1])
        if time is None or voltage is None:
            return []
        points.append((time, voltage))
    return points


def _primary_pwl_linear_segment(points: list[tuple[float, float]]) -> tuple[float, float, float, float, float] | None:
    best: tuple[float, float, float, float, float] | None = None
    best_duration = 0.0
    for (t0, v0), (t1, v1) in zip(points, points[1:]):
        dt = t1 - t0
        if dt <= 0.0:
            continue
        slope = (v1 - v0) / dt
        if abs(slope) <= 1e-18:
            continue
        if dt > best_duration:
            best = (t0, v0, t1, v1, slope)
            best_duration = dt
    return best


def _parse_pulse_params(value: str) -> dict[str, float]:
    match = re.search(r"\bPULSE\s*\((?P<body>[^)]*)\)", value, flags=re.IGNORECASE)
    if not match:
        return {}
    tokens = [token for token in re.split(r"[\s,]+", match.group("body").strip()) if token]
    if len(tokens) < 7:
        return {}
    values: list[float] = []
    for token in tokens[:7]:
        parsed = _parse_numeric_value(token)
        if parsed is None:
            return {}
        values.append(parsed)
    low, high, delay, rise, fall, on_time, period = values
    if period <= 0.0 or on_time <= 0.0:
        return {}
    duty = max(0.0, min(1.0, on_time / period))
    average = low + duty * (high - low)
    return {
        "low": low,
        "high": high,
        "delay": delay,
        "rise": rise,
        "fall": fall,
        "on_time": on_time,
        "period": period,
        "duty": duty,
        "average": average,
    }


def _parse_sine_params(value: str) -> dict[str, float]:
    match = re.search(r"\bSINE\s*\((?P<body>[^)]*)\)", value, flags=re.IGNORECASE)
    if not match:
        return {}
    tokens = [token for token in re.split(r"[\s,]+", match.group("body").strip()) if token]
    if len(tokens) < 3:
        return {}
    values: list[float] = []
    for token in tokens[:3]:
        parsed = _parse_numeric_value(token)
        if parsed is None:
            return {}
        values.append(parsed)
    offset, amplitude, frequency = values
    if frequency <= 0.0 or abs(amplitude) <= 0.0:
        return {}
    return {
        "offset": offset,
        "amplitude": amplitude,
        "frequency": frequency,
    }


def _control_source_name_and_gain(value: str) -> tuple[str, float] | None:
    tokens = value.split()
    if len(tokens) < 2:
        return None
    gain = _parse_numeric_value(" ".join(tokens[1:]))
    if gain is None:
        return None
    return tokens[0], gain


def _switch_model_params(
    directives: list[str] | tuple[str, ...],
    model_name: str,
    model_kind: str = "sw",
) -> dict[str, float]:
    wanted = model_name.strip().lower()
    if not wanted:
        return {}
    wanted_kind = model_kind.strip().lower() or "sw"
    for directive in directives:
        match = re.match(
            r"\.model\s+(?P<name>\S+)\s+(?P<kind>[A-Za-z]\w*)\s*(?:\((?P<body>.*)\))?\s*$",
            directive.strip(),
            flags=re.IGNORECASE,
        )
        if not match or match.group("name").lower() != wanted or match.group("kind").lower() != wanted_kind:
            continue
        params: dict[str, float] = {}
        body = match.group("body") or ""
        for item in re.finditer(r"(?P<name>[A-Za-z]\w*)\s*=\s*(?P<value>[^,\s)]+)", body):
            value = _parse_numeric_value(item.group("value"))
            if value is not None:
                params[item.group("name").lower()] = value
        return params
    return {}


def _node_map(components: list[Component]) -> dict[str, list[str]]:
    nodes: dict[str, list[str]] = {}
    for component in components:
        for index, node in enumerate(component.nodes, start=1):
            nodes.setdefault(node, []).append(f"{component.name}:{index}")
    return nodes


def _node_summary(node_map: dict[str, list[str]]) -> dict[str, Any]:
    return {
        name: {
            "degree": len(entries),
            "connections": entries,
        }
        for name, entries in sorted(node_map.items())
    }


def _is_ground(node: str) -> bool:
    return node.lower() in GROUND_NODES


def _infer_operation_blocks(
    components: list[Component],
    explanation: dict[str, Any],
) -> list[dict[str, Any]]:
    roles = {
        str(name): str(role)
        for name, role in explanation.get("component_roles", {}).items()
    }
    probes = [str(item) for item in explanation.get("simulation_probe_plan", [])]
    equations = [str(item) for item in explanation.get("dominant_equations", [])]
    current_paths = [str(item) for item in explanation.get("current_paths", [])]
    output_node = str(explanation.get("primary_output_node", "") or "")
    input_node = str(explanation.get("input_node", "") or "")
    topology = str(explanation.get("recognized_topology", "") or "")
    used: set[str] = set()
    blocks: list[dict[str, Any]] = []

    def select(predicate) -> list[Component]:
        return [component for component in components if component.name not in used and predicate(component)]

    def add(
        block_id: str,
        label: str,
        kind: str,
        selected: list[Component],
        function: str,
        evidence: list[str] | None = None,
    ) -> None:
        if not selected and not evidence:
            return
        for component in selected:
            used.add(component.name)
        names = [component.name for component in selected]
        nodes = _operation_block_nodes(selected)
        keyword_text = " ".join([label, kind, function, *names, *nodes]).lower()
        blocks.append({
            "id": block_id,
            "label": label,
            "kind": kind,
            "components": names,
            "nodes": nodes,
            "function": function,
            "local_roles": {
                component.name: roles.get(component.name, "")
                for component in selected
                if roles.get(component.name)
            },
            "evidence": evidence or _matching_sentences(
                keyword_text,
                [*current_paths, *equations],
                limit=3,
            ),
            "probe_plan": _matching_sentences(keyword_text, probes, limit=3),
        })

    source_components = select(
        lambda component: component.kind in {"voltage_source", "current_source"}
        and not _is_control_drive_component(roles, component)
        and not _is_bias_source_component(roles, component)
    )
    add(
        "excitation",
        "excitation / input source",
        "source",
        source_components,
        "Defines the stimulus, supply, clock, or load-current command that drives the rest of the circuit.",
    )

    control_components = select(lambda component: _is_control_drive_component(roles, component))
    add(
        "control_drive",
        "control / timing drive",
        "control",
        control_components,
        "Provides the gate, switch, clock, or timing command that selects the circuit operating interval.",
    )

    bias_components = select(
        lambda component: not _is_active_load_block_candidate(roles, component)
        and not _is_current_mirror_core_candidate(roles, component, topology)
        and not _is_output_stage_core_candidate(roles, component, topology)
        and component.kind not in {"bjt", "mosfet", "jfet"}
        and not (
            topology == "opamp_difference_amp"
            and _role_has(roles, component, "plus/input", "minus/input", "input-divider")
        )
        and not _is_protection_rectification_candidate(roles, component, output_node)
        and not _is_output_load(component, output_node)
        and (
            _role_has(roles, component, "bias", "reference", "divider", "rail", "mirror")
            or _is_bias_name(component)
            or _is_bias_source_component(roles, component)
        )
    )
    add(
        "bias_reference",
        "bias / reference network",
        "bias",
        bias_components,
        "Sets the DC operating point or reference current/voltage before the signal path is interpreted.",
    )

    current_mirror_components = select(
        lambda component: _is_current_mirror_core_candidate(roles, component, topology)
    )
    add(
        "current_mirror_core",
        "current mirror device pair",
        "current_mirror_core",
        current_mirror_components,
        "Converts a reference-branch current into a copied high-impedance output current.",
    )

    input_components = select(
        lambda component: not _is_active_block_component(component)
        and not _is_feedback_block_candidate(roles, component, output_node)
        and not _is_energy_storage_block_candidate(roles, component)
        and (
            _role_has(roles, component, "input", "coupling", "high-pass", "dc-block", "summing")
            or _role_has(roles, component, "current-limiting", "series current", "current limiter")
            or (
                topology in {
                    "rc_lowpass",
                    "loaded_rc_lowpass",
                    "rc_lowpass_non_inverting_amp",
                    "rlc_resonant_lowpass",
                    "series_lc_notch_filter",
                }
                and _role_has(
                    roles,
                    component,
                    "source/series",
                    "filter series",
                    "damping/source",
                    "series impedance",
                )
            )
            or component.name.upper() in {"CIN", "RIN"}
        )
    )
    add(
        "input_conditioning",
        "input conditioning / summing path",
        "input",
        input_components,
        "Shapes the incoming signal and delivers it to the controlled or virtual-summing node.",
    )

    active_load_components = select(lambda component: _is_active_load_block_candidate(roles, component))
    add(
        "active_load",
        "active load / current-mirror load",
        "active_load",
        active_load_components,
        "Converts steered device current into a high-gain single-ended or differential output load path.",
    )

    active_components = select(
        lambda component: not _is_feedback_block_candidate(roles, component, output_node)
        and not _is_active_load_block_candidate(roles, component)
        and not _is_current_mirror_core_candidate(roles, component, topology)
        and not _is_output_load(component, output_node)
        and not _is_downstream_support_component(roles, component, topology, output_node)
        and (
            _is_output_stage_core_candidate(roles, component, topology)
            or component.kind in {
                "bjt",
                "mosfet",
                "jfet",
                "voltage_controlled_switch",
                "current_controlled_switch",
            }
            or _is_active_block_component(component)
            or _role_has(roles, component, "op-amp", "amplifier", "gain", "transconductance", "controlled")
        )
    )
    add(
        "active_core",
        "active gain / control core",
        "active_core",
        active_components,
        "Converts the conditioned input or control signal into output voltage/current or switching action.",
    )

    feedback_components = select(
        lambda component: not _is_active_block_component(component)
        and not _is_downstream_support_component(roles, component, topology, output_node)
        and _is_feedback_block_candidate(roles, component, output_node)
    )
    add(
        "feedback",
        "feedback / control return",
        "feedback",
        feedback_components,
        "Returns output information to the summing/control node, setting closed-loop gain, pole/zero, or stability behavior.",
    )

    energy_components = select(lambda component: _is_energy_storage_block_candidate(roles, component))
    add(
        "energy_storage",
        "energy storage / frequency shaping",
        "energy_storage",
        energy_components,
        "Stores energy or creates frequency-dependent impedance that defines timing, resonance, bypass, or filtering behavior.",
    )

    protection_components = select(
        lambda component: _is_protection_rectification_candidate(roles, component, output_node)
    )
    add(
        "protection_rectification",
        "rectification / clamp / protection",
        "nonlinear_path",
        protection_components,
        "Provides one-way, clamp, recovery, or protection current paths that change by operating region.",
    )

    load_components = select(
        lambda component: not _is_downstream_support_component(roles, component, topology, output_node)
        and (
            _is_output_load(component, output_node)
            or (bool(roles.get(component.name, "").strip()) and _role_has(roles, component, "load", "output"))
        )
    )
    add(
        "output_load",
        "output load / delivered variable",
        "output",
        load_components,
        "Defines the observable output node, load current, compliance, and delivered signal/power.",
    )

    remaining = [component for component in components if component.name not in used]
    add(
        "remaining_network",
        "remaining support network",
        "support",
        remaining,
        "Components not confidently assigned to a named block; inspect their local node roles before simplifying them away.",
        evidence=["Unassigned by heuristic block grouping; keep these visible during manual review."] if remaining else None,
    )

    if topology:
        for index, block in enumerate(blocks, start=1):
            block["order"] = index
            block["topology_context"] = topology
            block["interfaces"] = _operation_block_interfaces(block, input_node, output_node)
    return blocks


def _operation_block_nodes(components: list[Component]) -> list[str]:
    seen: list[str] = []
    for component in components:
        for node in component.nodes:
            if node not in seen:
                seen.append(node)
    return seen


def _operation_block_interfaces(
    block: dict[str, Any],
    input_node: str,
    output_node: str,
) -> dict[str, list[str]]:
    nodes = set(block.get("nodes", []))
    interfaces: dict[str, list[str]] = {}
    if input_node and input_node in nodes:
        interfaces["input"] = [input_node]
    if output_node and output_node in nodes:
        interfaces["output"] = [output_node]
    control_nodes = sorted(node for node in nodes if node.lower() in {"nsum", "nfb", "fb", "gate", "base", "ctrl"})
    if control_nodes:
        interfaces["control_or_summing"] = control_nodes
    if any(_is_ground(node) for node in nodes):
        interfaces["reference"] = ["0"]
    return interfaces


def _operation_block_interactions(
    blocks: list[dict[str, Any]],
    explanation: dict[str, Any],
) -> list[str]:
    explicit = [str(item) for item in explanation.get("stage_interactions", [])]
    if explicit:
        return explicit
    interactions: list[str] = []
    ordered = [block for block in blocks if block.get("components")]
    for left, right in zip(ordered, ordered[1:]):
        shared = sorted(
            node
            for node in set(left.get("nodes", [])) & set(right.get("nodes", []))
            if not _is_ground(str(node))
        )
        if shared:
            interactions.append(
                f"{left['label']} couples to {right['label']} through node(s) {', '.join(shared)}."
            )
    return interactions


def _role_has(
    roles: dict[str, str],
    component: Component,
    *needles: str,
) -> bool:
    text = " ".join([component.name, component.kind, roles.get(component.name, "")]).lower()
    return any(needle.lower() in text for needle in needles)


def _matching_sentences(
    keyword_text: str,
    candidates: list[str],
    limit: int = 3,
) -> list[str]:
    tokens = {
        token
        for token in re.findall(r"[A-Za-z][A-Za-z0-9_]+", keyword_text.lower())
        if len(token) >= 3
    }
    matches: list[str] = []
    for candidate in candidates:
        lower = candidate.lower()
        if any(token in lower for token in tokens):
            matches.append(candidate)
        if len(matches) >= limit:
            break
    return matches


def _is_bias_name(component: Component) -> bool:
    name = component.name.upper()
    return name in {"RB1", "RB2", "RBIAS", "VREF", "IREF", "ITAIL"} or "BIAS" in name


def _is_bias_source_component(
    roles: dict[str, str],
    component: Component,
) -> bool:
    if component.kind not in {"voltage_source", "current_source"}:
        return False
    text = " ".join([
        component.name,
        roles.get(component.name, ""),
        *component.nodes[:4],
    ]).lower()
    return any(token in text for token in ("vcc", "vee", "vdd", "vss", "tail", "bias", "iref", "vref", "rail", "vmid", "mid"))


def _is_protection_rectification_candidate(
    roles: dict[str, str],
    component: Component,
    output_node: str,
) -> bool:
    if _is_output_load(component, output_node):
        return False
    if component.kind == "diode":
        return True
    if component.kind in {"resistor", "capacitor", "inductor", "voltage_source", "current_source"}:
        return False
    return _role_has(
        roles,
        component,
        "clamp",
        "clip",
        "zener",
        "tvs",
        "freewheel",
        "rectifier",
        "protection",
    )


def _is_feedback_name(component: Component) -> bool:
    name = component.name.upper()
    return name in {"RF", "CF", "RG", "RFB", "CFB", "RLEAK"} or "FB" in name


def _is_control_drive_component(
    roles: dict[str, str],
    component: Component,
) -> bool:
    if component.kind not in {"voltage_source", "current_source"}:
        return False
    text = " ".join([
        component.name,
        roles.get(component.name, ""),
        *component.nodes[:4],
    ]).lower()
    if "cascode" in text and "dc bias" in text:
        return False
    if (
        ("gate bias" in text or "gate-bias" in text or "ac-ground" in text)
        and "input" not in text
        and "drive" not in text
        and "level-shift" not in text
    ):
        return False
    return (
        any(token in text for token in ("gate", "ctrl", "control", "drive", "clock", "clk", "pwm", "duty"))
        or any(phrase in text for phrase in (
            "base input",
            "input/bias source",
            "source input",
        ))
    )


def _is_active_load_block_candidate(
    roles: dict[str, str],
    component: Component,
) -> bool:
    if component.kind not in {"bjt", "mosfet", "jfet"}:
        return False
    return _role_has(
        roles,
        component,
        "active-load",
        "active load",
        "current-mirror active-load",
    )


def _is_current_mirror_core_candidate(
    roles: dict[str, str],
    component: Component,
    topology: str,
) -> bool:
    if topology != "current_mirror" or component.kind not in {"bjt", "mosfet", "jfet"}:
        return False
    return _role_has(
        roles,
        component,
        "diode-connected reference",
        "matched output",
        "copies reference",
        "current mirror",
    )


def _is_output_stage_core_candidate(
    roles: dict[str, str],
    component: Component,
    topology: str,
) -> bool:
    if topology not in {"bjt_complementary_emitter_follower", "mos_complementary_source_follower"}:
        return False
    if component.kind not in {"bjt", "mosfet"}:
        return False
    return _role_has(
        roles,
        component,
        "emitter follower sourcing",
        "emitter follower sinking",
        "source follower sourcing",
        "source follower sinking",
        "sourcing output current",
        "sinking output current",
    )


def _is_feedback_block_candidate(
    roles: dict[str, str],
    component: Component,
    output_node: str,
) -> bool:
    if _is_active_block_component(component):
        return False
    return (
        _role_has(roles, component, "feedback", "compensation")
        or _is_feedback_name(component)
        or _bridges_output_to_control_node(component, output_node)
    )


def _is_active_block_component(component: Component) -> bool:
    return component.kind in {
        "bjt",
        "mosfet",
        "jfet",
        "voltage_controlled_switch",
        "current_controlled_switch",
    } or component.prefix.upper() in {"E", "G", "F", "H", "B", "Q", "M", "J"}


def _is_energy_storage_block_candidate(
    roles: dict[str, str],
    component: Component,
) -> bool:
    if component.kind == "inductor":
        return True
    if component.kind != "capacitor":
        return _role_has(roles, component, "tank", "resonance", "snubber", "decoupling", "bypass", "storage")
    name = component.name.upper()
    role_text = roles.get(component.name, "").lower()
    if any(token in role_text for token in ("reservoir", "decoupling", "bypass")):
        return True
    if name in {"CIN"} or _role_has(roles, component, "coupling", "dc-block", "high-pass"):
        return False
    return True


def _bridges_output_to_control_node(component: Component, output_node: str) -> bool:
    if not output_node or len(component.nodes) < 2 or output_node not in component.nodes[:2]:
        return False
    control_nodes = {"nsum", "nfb", "fb", "inv", "minus", "ctrl"}
    return any(node.lower() in control_nodes for node in component.nodes[:2])


def _is_output_load(component: Component, output_node: str) -> bool:
    if not output_node or len(component.nodes) < 2 or output_node not in component.nodes[:2]:
        return False
    name = component.name.upper()
    return component.kind in {"resistor", "current_source"} and (
        any(_is_ground(node) for node in component.nodes[:2])
        or name in {"RL", "RLOAD", "ILOAD"}
        or "LOAD" in name
    )


def _is_downstream_support_component(
    roles: dict[str, str],
    component: Component,
    topology: str,
    output_node: str,
) -> bool:
    if topology not in {"rc_lowpass", "loaded_rc_lowpass", "rc_highpass"}:
        return False
    if roles.get(component.name, "").strip():
        return False
    if component.kind in {"vcvs", "vccs", "cccs", "ccvs", "behavioral", "subcircuit"}:
        return True
    if component.prefix.upper() in {"E", "G", "F", "H", "B", "X"}:
        return True
    if _is_feedback_name(component):
        return True
    if "LOAD" in component.name.upper() and not _is_output_load(component, output_node):
        return True
    return False


def _other_node(component: Component, node: str) -> str | None:
    if len(component.nodes) < 2 or node not in component.nodes[:2]:
        return None
    return component.nodes[1] if component.nodes[0] == node else component.nodes[0]


def _between(component: Component, node_a: str, node_b: str) -> bool:
    return len(component.nodes) >= 2 and {component.nodes[0], component.nodes[1]} == {node_a, node_b}


def _two_terminal(components: list[Component], kind: str | None = None) -> list[Component]:
    return [
        component for component in components
        if len(component.nodes) >= 2 and (kind is None or component.kind == kind)
    ]


def _source_positive_node(components: list[Component]) -> str | None:
    for source in _two_terminal(components, "voltage_source"):
        if _is_ground(source.nodes[1]):
            return source.nodes[0]
        if _is_ground(source.nodes[0]):
            return source.nodes[1]
    return None


def _resistor_between(components: list[Component], node_a: str, node_b: str) -> Component | None:
    for resistor in _two_terminal(components, "resistor"):
        if _between(resistor, node_a, node_b):
            return resistor
    return None


def _capacitor_between(components: list[Component], node_a: str, node_b: str) -> Component | None:
    for capacitor in _two_terminal(components, "capacitor"):
        if _between(capacitor, node_a, node_b):
            return capacitor
    return None


def _capacitor_to_ground(components: list[Component], node: str) -> Component | None:
    for capacitor in _two_terminal(components, "capacitor"):
        if node in capacitor.nodes[:2] and any(_is_ground(n) for n in capacitor.nodes[:2]):
            return capacitor
    return None


def _inductor_to_ground(components: list[Component], node: str) -> Component | None:
    for inductor in _two_terminal(components, "inductor"):
        if node in inductor.nodes[:2] and any(_is_ground(n) for n in inductor.nodes[:2]):
            return inductor
    return None


def _resistor_to_ground(components: list[Component], node: str) -> Component | None:
    for resistor in _two_terminal(components, "resistor"):
        if node in resistor.nodes[:2] and any(_is_ground(n) for n in resistor.nodes[:2]):
            return resistor
    return None


def _initial_condition_value(value: str) -> float | None:
    match = re.search(
        r"\bIC\s*=\s*(?P<value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?[A-Za-z]*)",
        value,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    return _parse_numeric_value(match.group("value"))


def _ground_side(component: Component) -> bool:
    return any(_is_ground(node) for node in component.nodes[:2])


def _non_ground_node(component: Component) -> str | None:
    for node in component.nodes[:2]:
        if not _is_ground(node):
            return node
    return None


def _output_candidates(components: list[Component], assumed_output_node: str = "") -> list[str]:
    if assumed_output_node:
        return [assumed_output_node]
    nodes: list[str] = []
    for component in components:
        for node in component.nodes[:2]:
            if _is_ground(node) or node in nodes:
                continue
            if _resistor_to_ground(components, node) or _capacitor_to_ground(components, node):
                nodes.append(node)
    if "out" in nodes:
        nodes.remove("out")
        nodes.insert(0, "out")
    return nodes


def _recognize_supply_decoupling_load_step(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    source_node = _source_positive_node(components)
    if source_node is None:
        return None
    for series in _two_terminal(components, "resistor"):
        if source_node not in series.nodes[:2] or _ground_side(series):
            continue
        rail = _other_node(series, source_node)
        if rail is None:
            continue
        if assumed_output_node and assumed_output_node != rail:
            continue
        cap = _capacitor_to_ground(components, rail)
        if cap is None:
            continue
        pulsed_load = None
        for current_source in _two_terminal(components, "current_source"):
            if rail in current_source.nodes[:2] and any(_is_ground(node) for node in current_source.nodes[:2]):
                if "pulse" in current_source.value.lower():
                    pulsed_load = current_source
                    break
        if pulsed_load is None:
            continue
        rs_v = _parse_numeric_value(series.value)
        c_v = _parse_numeric_value(cap.value)
        tau = rs_v * c_v if rs_v and c_v else None
        equations = [
            "Supply decoupling: Cdec supplies fast load-current changes locally",
            "Source impedance droop without capacitance: DeltaV ~= Rs * DeltaI",
            "Rail recovery time scale: tau ~= Rs*Cdec",
        ]
        if tau is not None:
            equations.append(f"decoupling_tau ~= {tau:.6g} s")
        return _reading(
            topology="supply_decoupling_load_step",
            confidence=0.88,
            summary=f"{cap.name} decouples rail {rail}; pulsed load {pulsed_load.name} draws transient current through source impedance {series.name}.",
            component_roles={
                series.name: "source impedance that turns load-current changes into rail droop",
                cap.name: "local decoupling capacitor storing charge at the load rail",
                pulsed_load.name: "pulsed load current sink/source creating a transient demand",
                source_node: "ideal upstream supply node",
                rail: "decoupled local supply rail and measured output node",
            },
            current_paths=[
                f"Before the load step, current mainly comes from the upstream supply through {series.name}.",
                f"At the fast edge, {cap.name} supplies part of the extra load current locally, limiting the immediate V({rail}) droop.",
                f"After the step, {series.name} recharges {cap.name} toward the upstream supply voltage.",
            ],
            why=[
                "A real source has impedance, so a sudden current increase would otherwise make an immediate rail drop.",
                "The capacitor voltage cannot change instantly, so it buffers fast load-current edges.",
                "The rail then recovers or settles with the source-impedance and capacitance time constant.",
            ],
            states=[f"v_{cap.name}: local decoupling capacitor / rail voltage"],
            equations=equations,
            regions=["pre-step light load", "load-step capacitor discharge", "post-step recharge/recovery"],
            probes=[
                f"Run .tran and measure minimum V({rail}) during the load pulse.",
                f"Probe I({cap.name}) and I({pulsed_load.name}) to see local capacitor current versus load current.",
            ],
            risks=[
                "ESR/ESL and capacitor placement dominate real high-frequency decoupling.",
                "A capacitor sized only for charge droop may still fail at very fast edges because of inductance.",
                "Long load pulses eventually deplete the capacitor and expose the DC source-impedance droop.",
            ],
            output_node=rail,
            input_node=source_node,
            stage_interactions=[
                "The upstream supply sees a filtered version of the fast load current.",
                "The downstream load sees a rail that is locally stiff only over the capacitor time scale.",
            ],
            waveform_expectations=[
                f"V({rail}) should dip during the load-current pulse but not jump instantly to the full Rs*DeltaI droop.",
                f"I({cap.name}) should source/sink current around load-current edges.",
                f"V({rail}) should recover toward its light-load level after the pulse ends.",
            ],
        )
    return None


def _recognize_current_source_capacitor_ramp(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "current_source"):
        if "pulse" in source.value.lower() or len(source.nodes) < 2:
            continue
        node1, node2 = source.nodes[:2]
        if _is_ground(node1) == _is_ground(node2):
            continue
        out = node2 if _is_ground(node1) else node1
        if assumed_output_node and assumed_output_node != out:
            continue
        cap = _capacitor_to_ground(components, out)
        if cap is None:
            continue
        if _resistor_to_ground(components, out) is not None:
            continue
        current = _parse_numeric_value(source.value)
        capacitance = _parse_numeric_value(cap.value)
        if current is None or capacitance is None or capacitance <= 0.0:
            continue
        signed_current = current if _is_ground(node1) else -current
        slope = signed_current / capacitance
        direction = "rises" if slope >= 0.0 else "falls"
        return _reading(
            topology="current_source_capacitor_ramp",
            confidence=0.9,
            summary=f"{source.name} drives capacitor {cap.name} at node {out}; with nearly constant current, V({out}) {direction} linearly.",
            component_roles={
                source.name: "constant current source setting capacitor charge rate",
                cap.name: "capacitor voltage state integrating the source current",
                out: "ramp output / capacitor voltage node",
            },
            current_paths=[
                f"Current from {source.name} flows into or out of capacitor {cap.name}.",
                "With no DC resistor path, the capacitor voltage must move so that I = C*dV/dt.",
            ],
            why=[
                "A capacitor integrates current: its voltage slope is current divided by capacitance.",
                "A constant current therefore creates a linear voltage ramp rather than an exponential RC transient.",
                "The ramp direction is set by the current-source orientation.",
            ],
            states=[f"v_{cap.name}: capacitor ramp voltage"],
            equations=[
                "Capacitor law: I = C*dV/dt",
                "Ramp: Vout(t) ~= Vout(0) + (I/C)*t",
                f"ramp_slope ~= {slope:.6g} V/s",
                f"ramp_current ~= {signed_current:.6g} A",
                f"ramp_capacitance ~= {capacitance:.6g} F",
            ],
            regions=["constant-current ramp", "limit/saturation when another path or clamp appears"],
            probes=[
                f"Run .tran and fit V({out}) versus time; slope should be about {slope:.6g} V/s.",
                f"Probe I({source.name}) and I({cap.name}) to verify charge balance.",
            ],
            risks=[
                "Without a reset, leak, or clamp, an ideal current-source capacitor ramp grows without bound.",
                "Real capacitors have leakage and voltage limits; real current sources have compliance limits.",
                "Initial condition controls the ramp intercept but not the ideal slope.",
            ],
            output_node=out,
            input_node=out,
            stage_interactions=[
                "Downstream comparators or switches often use this ramp as a timer or sawtooth state.",
                "Any load current changes the net current and therefore the ramp slope.",
            ],
            waveform_expectations=[
                f"V({out}) should be close to a straight line while the current source remains constant.",
                f"The fitted slope should be about {slope:.6g} V/s.",
                "Changing capacitance should inversely scale the ramp slope.",
            ],
        )
    return None


def _recognize_coupled_inductor_transformer(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    couplings = [component for component in components if component.kind == "magnetic_coupling"]
    if not couplings:
        return None
    inductors_by_name = {component.name.upper(): component for component in _two_terminal(components, "inductor")}
    for coupling in couplings:
        if len(coupling.nodes) < 2:
            continue
        primary = inductors_by_name.get(str(coupling.nodes[0]).upper())
        secondary = inductors_by_name.get(str(coupling.nodes[1]).upper())
        if primary is None or secondary is None:
            continue
        primary_node = _non_ground_node(primary)
        secondary_node = _non_ground_node(secondary)
        if not primary_node or not secondary_node:
            continue
        if assumed_output_node and assumed_output_node != secondary_node:
            continue
        lp = _parse_numeric_value(primary.value)
        ls = _parse_numeric_value(secondary.value)
        k = _parse_numeric_value(coupling.value)
        if lp is None or lp <= 0.0 or ls is None or ls <= 0.0:
            continue
        if k is None:
            k = 1.0
        turns_ratio = math.sqrt(ls / lp)
        coupled_voltage_ratio = abs(k) * turns_ratio
        primary_sense = 1.0 if primary.nodes[0] == primary_node else -1.0
        secondary_sense = 1.0 if secondary.nodes[0] == secondary_node else -1.0
        polarity_sign = primary_sense * secondary_sense * (1.0 if k >= 0.0 else -1.0)
        expected_phase = 0.0 if polarity_sign >= 0.0 else 180.0
        load = _resistor_to_ground(components, secondary_node)
        source_resistor = None
        source = next((item for item in _two_terminal(components, "voltage_source") if primary_node in item.nodes[:2]), None)
        if source is None:
            for item in _two_terminal(components, "voltage_source"):
                source_resistor = _resistor_between(components, item.nodes[0], primary_node)
                if source_resistor is None:
                    source_resistor = _resistor_between(components, item.nodes[1], primary_node)
                if source_resistor is not None:
                    source = item
                    break
        roles = {
            primary.name: "primary magnetizing inductance / driven winding",
            secondary.name: "secondary winding receiving coupled flux",
            coupling.name: "LTspice K-coupling coefficient linking the two inductors",
            primary_node: "primary winding voltage node",
            secondary_node: "secondary winding output node",
        }
        if load is not None:
            roles[load.name] = "secondary load setting reflected impedance and voltage droop"
        if source is not None:
            roles[source.name] = "primary-side AC drive source"
        if source_resistor is not None:
            roles[source_resistor.name] = "primary source resistance exposing reflected-load input current"
        equations = [
            "Coupled-inductor transformer: M = k*sqrt(Lp*Ls)",
            "Open/light-load voltage ratio magnitude: |Vs/Vp| ~= |k|*sqrt(Ls/Lp)",
            f"coupling_coefficient ~= {k:.6g}",
            f"turns_ratio_secondary_to_primary ~= {turns_ratio:.6g}",
            f"coupled_voltage_ratio ~= {coupled_voltage_ratio:.6g}",
            f"voltage_polarity_sign ~= {polarity_sign:.0f}",
            f"expected_voltage_phase_deg ~= {expected_phase:.6g}",
        ]
        if load is not None:
            load_r = _parse_numeric_value(load.value)
            if load_r is not None and load_r > 0.0:
                reflected = load_r * lp / ls
                equations.append(f"secondary_load ~= {load_r:.6g} ohm")
                equations.append(f"reflected_load_primary ~= {reflected:.6g} ohm")
        if source_resistor is not None:
            source_r = _parse_numeric_value(source_resistor.value)
            if source_r is not None and source_r > 0.0:
                equations.append(f"primary_source_resistance ~= {source_r:.6g} ohm")
        return _reading(
            topology="coupled_inductor_transformer",
            confidence=0.82,
            summary=f"{coupling.name} couples {primary.name} and {secondary.name}; the light-load secondary voltage magnitude should be about {coupled_voltage_ratio:.3g} of the primary winding voltage with {'same' if polarity_sign >= 0.0 else 'opposite'} sensed polarity.",
            component_roles=roles,
            current_paths=[
                f"AC drive on {primary.name} creates changing flux in the coupled inductor pair.",
                f"{coupling.name} transfers that changing flux to {secondary.name}.",
                f"The load at {secondary_node} draws secondary current and reflects impedance back to the primary.",
            ],
            why=[
                "LTspice K elements do not add electrical nodes; they magnetically couple named inductors.",
                "The inductance ratio acts like turns ratio squared, so voltage ratio follows sqrt(Ls/Lp).",
                "The first node of each inductor is the dotted end; reversing one winding reverses sensed voltage phase.",
                "The coupling coefficient reduces ideal transfer and leakage inductance appears when k is below 1.",
            ],
            states=[f"i_{primary.name}: primary winding current", f"i_{secondary.name}: secondary/load current"],
            equations=equations,
            regions=["primary magnetizing drive", "coupled secondary voltage", "load/reflected-impedance interaction"],
            probes=[
                f"Save V({primary_node}) and V({secondary_node}) and compare magnitude ratio with {coupled_voltage_ratio:.6g}.",
                f"Save I({primary.name}) and I({secondary.name}) to see magnetizing versus load current.",
            ],
            risks=[
                "An ideal voltage source directly in parallel with an inductor over-defines LTspice; add small source resistance.",
                "Dot orientation controls sign/phase, so magnitude is the robust first check.",
                "Heavy loads, winding resistance, leakage, and core models move behavior away from the light-load ratio.",
            ],
            output_node=secondary_node,
            input_node=primary_node,
            stage_interactions=[
                "Downstream rectifiers or loads reflect back into the primary through the turns ratio.",
                "Leakage inductance and coupling coefficient shape ringing and snubber requirements.",
            ],
            waveform_expectations=[
                f"|V({secondary_node})/V({primary_node})| should be near {coupled_voltage_ratio:.6g} under light load.",
                f"V({secondary_node})/V({primary_node}) phase should be near {expected_phase:.0f} deg for the sensed winding polarity.",
                f"I({secondary.name}) should depend strongly on the secondary load.",
                "Voltage phase may be inverting or non-inverting depending on winding/dot orientation.",
            ],
        )
    return None


def _recognize_vccs_transconductance_amp(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in components:
        if source.kind != "vccs" or len(source.nodes) < 4:
            continue
        out_p, out_n, ctrl_p, ctrl_n = source.nodes[:4]
        output_node = ""
        output_sense = 0.0
        if _is_ground(out_n) and not _is_ground(out_p):
            output_node = out_p
            output_sense = 1.0
        elif _is_ground(out_p) and not _is_ground(out_n):
            output_node = out_n
            output_sense = -1.0
        else:
            continue
        if assumed_output_node and assumed_output_node != output_node:
            continue
        input_node = ""
        control_sense = 0.0
        if _is_ground(ctrl_n) and not _is_ground(ctrl_p):
            input_node = ctrl_p
            control_sense = 1.0
        elif _is_ground(ctrl_p) and not _is_ground(ctrl_n):
            input_node = ctrl_n
            control_sense = -1.0
        else:
            continue
        load = _resistor_to_ground(components, output_node)
        if load is None:
            continue
        gm = _parse_numeric_value(source.value)
        resistance = _parse_numeric_value(load.value)
        if gm is None or resistance is None or resistance <= 0.0:
            continue
        gain = -output_sense * control_sense * gm * resistance
        phase = 0.0 if gain >= 0.0 else 180.0
        sign_word = "non-inverted" if gain >= 0.0 else "inverted"
        sign_article = "a" if gain >= 0.0 else "an"
        return _reading(
            topology="vccs_transconductance_amp",
            confidence=0.86,
            summary=f"{source.name} converts V({input_node}) into output current; {load.name} turns that current into {sign_article} {sign_word} voltage at {output_node}.",
            component_roles={
                source.name: "voltage-controlled current source / transconductance element",
                load.name: "load resistor converting controlled current into voltage",
                input_node: "VCCS control-voltage input node",
                output_node: "transconductance output/load node",
            },
            current_paths=[
                f"V({input_node}) controls {source.name} current with transconductance {gm:.6g} S.",
                f"That controlled current flows through {load.name}, creating V({output_node}).",
                "The output voltage polarity follows the G-source output-node order and control-node order.",
            ],
            why=[
                "An LTspice G source is a current source controlled by a voltage difference, not a voltage-gain block.",
                "With a grounded resistor load, KCL gives Vout/Vin = -gm*R for the common G out 0 in 0 orientation.",
                "Reversing either the output terminals or the control terminals flips the voltage phase.",
            ],
            states=[],
            equations=[
                "VCCS law: I(G) = gm*(Vctrl+ - Vctrl-)",
                "Grounded-load conversion: Vout/Vin ~= +/- gm*Rload",
                f"transconductance ~= {gm:.6g} S",
                f"load_resistance ~= {resistance:.6g} ohm",
                f"vccs_voltage_gain ~= {gain:.6g}",
                f"expected_voltage_phase_deg ~= {phase:.6g}",
            ],
            regions=["controlled current generation", "load-resistor voltage conversion"],
            probes=[
                f"Save V({input_node}) and V({output_node}); compare Vout/Vin with {gain:.6g}.",
                f"Save I({source.name}) or I({load.name}) to confirm current is proportional to V({input_node}).",
            ],
            risks=[
                "Output compliance is ideal unless explicit voltage limits or supply rails are modeled.",
                "The sign is easy to misread because G-source current direction is from output plus node to output minus node.",
                "Capacitive loads or finite output resistance add poles not present in this ideal transconductance cell.",
            ],
            output_node=output_node,
            input_node=input_node,
            stage_interactions=[
                "A following load sees a current-output stage converted into voltage by its impedance.",
                "This motif is the small-signal core of OTA/gm-C filters and many transistor transconductance stages.",
            ],
            waveform_expectations=[
                f"AC V({output_node})/V({input_node}) magnitude should be near {abs(gain):.6g}.",
                f"AC phase should be near {phase:.0f} deg for the sensed node orientation.",
            ],
        )
    return None


def _recognize_vcvs_voltage_gain_cell(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in components:
        if source.kind != "vcvs" or len(source.nodes) < 4:
            continue
        out_p, out_n, ctrl_p, ctrl_n = source.nodes[:4]
        output_node = ""
        output_sense = 0.0
        if _is_ground(out_n) and not _is_ground(out_p):
            output_node = out_p
            output_sense = 1.0
        elif _is_ground(out_p) and not _is_ground(out_n):
            output_node = out_n
            output_sense = -1.0
        else:
            continue
        if assumed_output_node and assumed_output_node != output_node:
            continue
        input_node = ""
        control_sense = 0.0
        if _is_ground(ctrl_n) and not _is_ground(ctrl_p):
            input_node = ctrl_p
            control_sense = 1.0
        elif _is_ground(ctrl_p) and not _is_ground(ctrl_n):
            input_node = ctrl_n
            control_sense = -1.0
        else:
            continue
        source_gain = _parse_numeric_value(source.value)
        if source_gain is None or abs(source_gain) >= 1.0e3:
            continue
        control_nodes = {node for node in (ctrl_p, ctrl_n) if not _is_ground(node)}
        has_feedback = any(
            component.name != source.name
            and len(component.nodes) >= 2
            and output_node in component.nodes
            and any(node in component.nodes for node in control_nodes)
            for component in components
        )
        if has_feedback:
            continue
        load = _resistor_to_ground(components, output_node)
        if load is None:
            continue
        resistance = _parse_numeric_value(load.value)
        if resistance is None or resistance <= 0.0:
            continue
        gain = output_sense * control_sense * source_gain
        phase = 0.0 if gain >= 0.0 else 180.0
        sign_word = "non-inverted" if gain >= 0.0 else "inverted"
        sign_article = "a" if gain >= 0.0 else "an"
        return _reading(
            topology="vcvs_voltage_gain_cell",
            confidence=0.86,
            summary=f"{source.name} forces V({output_node}) to be {sign_article} {sign_word} scaled copy of V({input_node}); {load.name} only draws the resulting load current.",
            component_roles={
                source.name: "voltage-controlled voltage source / ideal voltage-gain element",
                load.name: "load resistor drawing output current without setting the ideal voltage gain",
                input_node: "VCVS control-voltage input node",
                output_node: "voltage-gain output/load node",
            },
            current_paths=[
                f"V({input_node}) controls the ideal source voltage with gain {source_gain:.6g}.",
                f"{source.name} imposes V({output_node}) according to its terminal order.",
                f"{load.name} draws whatever current is needed from the ideal VCVS output.",
            ],
            why=[
                "An LTspice E source is a voltage source controlled by a voltage difference.",
                "Unlike a G-source cell, the load resistor does not convert current into voltage; the E source directly imposes output voltage.",
                "Reversing either the output terminals or the control terminals flips the voltage phase.",
            ],
            states=[],
            equations=[
                "VCVS law: V(out+)-V(out-) = A*(Vctrl+ - Vctrl-)",
                "Grounded-output voltage gain: Vout/Vin ~= +/- A",
                f"source_voltage_gain ~= {source_gain:.6g}",
                f"load_resistance ~= {resistance:.6g} ohm",
                f"vcvs_voltage_gain ~= {gain:.6g}",
                f"expected_voltage_phase_deg ~= {phase:.6g}",
            ],
            regions=["controlled voltage generation", "load-current draw from ideal source"],
            probes=[
                f"Save V({input_node}) and V({output_node}); compare Vout/Vin with {gain:.6g}.",
                f"Save I({load.name}) to confirm load current follows V({output_node})/{resistance:.6g}.",
            ],
            risks=[
                "The ideal E source has unlimited output current unless explicit resistance, rail limits, or a macromodel is added.",
                "It is easy to confuse E-source voltage gain with G-source transconductance; only the G-source gain depends on load resistance.",
                "Finite-bandwidth amplifier behavior requires an op-amp macromodel or added poles, not a bare ideal E source.",
            ],
            output_node=output_node,
            input_node=input_node,
            stage_interactions=[
                "A following load changes output current but not ideal voltage gain unless source resistance or limits are modeled.",
                "This motif is the ideal core behind many controlled-source op-amp teaching models before feedback is added.",
            ],
            waveform_expectations=[
                f"AC V({output_node})/V({input_node}) magnitude should be near {abs(gain):.6g}.",
                f"AC phase should be near {phase:.0f} deg for the sensed node orientation.",
            ],
        )
    return None


def _recognize_cccs_current_gain_cell(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    voltage_sources_by_name = {
        component.name.lower(): component
        for component in _two_terminal(components, "voltage_source")
    }
    for source in components:
        if source.kind != "cccs" or len(source.nodes) < 2:
            continue
        out_p, out_n = source.nodes[:2]
        output_node = ""
        output_sense = 0.0
        if _is_ground(out_n) and not _is_ground(out_p):
            output_node = out_p
            output_sense = 1.0
        elif _is_ground(out_p) and not _is_ground(out_n):
            output_node = out_n
            output_sense = -1.0
        else:
            continue
        if assumed_output_node and assumed_output_node != output_node:
            continue
        control = _control_source_name_and_gain(source.value)
        if control is None:
            continue
        control_source_name, current_gain = control
        sense_source = voltage_sources_by_name.get(control_source_name.lower())
        if sense_source is None or len(sense_source.nodes) < 2:
            continue
        sense_p, sense_n = sense_source.nodes[:2]
        sense_node = ""
        control_sense = 0.0
        if _is_ground(sense_n) and not _is_ground(sense_p):
            sense_node = sense_p
            control_sense = 1.0
        elif _is_ground(sense_p) and not _is_ground(sense_n):
            sense_node = sense_n
            control_sense = -1.0
        else:
            continue
        sense_resistor = next(
            (
                resistor for resistor in _two_terminal(components, "resistor")
                if sense_node in resistor.nodes[:2]
                and (drive_node := _other_node(resistor, sense_node)) is not None
                and not _is_ground(drive_node)
            ),
            None,
        )
        if sense_resistor is None:
            continue
        input_node = _other_node(sense_resistor, sense_node)
        if input_node is None or _is_ground(input_node):
            continue
        drive_source = next(
            (
                item for item in _two_terminal(components, "voltage_source")
                if item.name != sense_source.name
                and input_node in item.nodes[:2]
                and any(_is_ground(node) for node in item.nodes[:2])
            ),
            None,
        )
        if drive_source is None:
            continue
        load = _resistor_to_ground(components, output_node)
        if load is None:
            continue
        sense_resistance = _parse_numeric_value(sense_resistor.value)
        load_resistance = _parse_numeric_value(load.value)
        if sense_resistance is None or sense_resistance <= 0.0 or load_resistance is None or load_resistance <= 0.0:
            continue
        voltage_gain = -output_sense * control_sense * current_gain * load_resistance / sense_resistance
        phase = 0.0 if voltage_gain >= 0.0 else 180.0
        sign_word = "non-inverted" if voltage_gain >= 0.0 else "inverted"
        sign_article = "a" if voltage_gain >= 0.0 else "an"
        return _reading(
            topology="cccs_current_gain_cell",
            confidence=0.84,
            summary=f"{source.name} multiplies the current through {sense_source.name}; {load.name} converts that controlled current into {sign_article} {sign_word} voltage at {output_node}.",
            component_roles={
                source.name: "current-controlled current source / CCCS gain element",
                sense_source.name: "zero-volt sensing source that defines the controlling current sign",
                sense_resistor.name: "input resistor converting the input voltage into the sensed current",
                load.name: "load resistor converting controlled output current into voltage",
                input_node: "input voltage node that drives the sensing resistor",
                output_node: "CCCS output/load node",
            },
            current_paths=[
                f"V({input_node}) drives current through {sense_resistor.name} and {sense_source.name}.",
                f"LTspice measures the controlling current as I({sense_source.name}) through the named voltage source.",
                f"{source.name} outputs {current_gain:.6g} times that sensed current into {load.name}.",
            ],
            why=[
                "An LTspice F source is a current source controlled by the current through a named voltage source.",
                "The sensing voltage source is normally 0 V and exists to expose branch current to the controlled source.",
                "With a grounded resistor load, KCL gives Vout/Vin = -Fgain*Rload/Rsense for the common F out 0 Vsense orientation.",
            ],
            states=[],
            equations=[
                "CCCS law: I(F) = Ai * I(Vsense)",
                "Sense branch: I(Vsense) ~= Vin/Rsense for a zero-volt source to ground",
                "Grounded-load conversion: Vout/Vin ~= +/- Ai*Rload/Rsense",
                f"cccs_current_gain ~= {current_gain:.6g}",
                f"sense_resistance ~= {sense_resistance:.6g} ohm",
                f"load_resistance ~= {load_resistance:.6g} ohm",
                f"cccs_voltage_gain ~= {voltage_gain:.6g}",
                f"expected_voltage_phase_deg ~= {phase:.6g}",
            ],
            regions=["input current sensing", "controlled current multiplication", "load-resistor voltage conversion"],
            probes=[
                f"Save V({input_node}), I({sense_source.name}), and V({output_node}); compare Vout/Vin with {voltage_gain:.6g}.",
                f"Check I({source.name}) magnitude against {current_gain:.6g}*I({sense_source.name}) if the simulator reports F-source current.",
            ],
            risks=[
                "The sign follows both the sensing voltage-source pin order and the F-source output-node order.",
                "A nonzero sensing-source voltage or extra input loading changes the simple Vin/Rsense estimate.",
                "The ideal CCCS has unlimited output compliance unless rails, resistance, or a macromodel are added.",
            ],
            output_node=output_node,
            input_node=input_node,
            stage_interactions=[
                "This motif models current gain blocks and current mirrors when the controlling current is explicit.",
                "Downstream impedance converts the output current into voltage and sets compliance stress.",
            ],
            waveform_expectations=[
                f"AC V({output_node})/V({input_node}) magnitude should be near {abs(voltage_gain):.6g}.",
                f"AC phase should be near {phase:.0f} deg for the sensed branch and output orientation.",
                f"I({sense_source.name}) should be approximately V({input_node})/{sense_resistance:.6g}.",
            ],
        )
    return None


def _recognize_ccvs_transresistance_cell(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    voltage_sources_by_name = {
        component.name.lower(): component
        for component in _two_terminal(components, "voltage_source")
    }
    for source in components:
        if source.kind != "ccvs" or len(source.nodes) < 2:
            continue
        out_p, out_n = source.nodes[:2]
        output_node = ""
        output_sense = 0.0
        if _is_ground(out_n) and not _is_ground(out_p):
            output_node = out_p
            output_sense = 1.0
        elif _is_ground(out_p) and not _is_ground(out_n):
            output_node = out_n
            output_sense = -1.0
        else:
            continue
        if assumed_output_node and assumed_output_node != output_node:
            continue
        control = _control_source_name_and_gain(source.value)
        if control is None:
            continue
        control_source_name, transresistance = control
        sense_source = voltage_sources_by_name.get(control_source_name.lower())
        if sense_source is None or len(sense_source.nodes) < 2:
            continue
        sense_p, sense_n = sense_source.nodes[:2]
        sense_node = ""
        control_sense = 0.0
        if _is_ground(sense_n) and not _is_ground(sense_p):
            sense_node = sense_p
            control_sense = 1.0
        elif _is_ground(sense_p) and not _is_ground(sense_n):
            sense_node = sense_n
            control_sense = -1.0
        else:
            continue
        sense_resistor = next(
            (
                resistor for resistor in _two_terminal(components, "resistor")
                if sense_node in resistor.nodes[:2]
                and (drive_node := _other_node(resistor, sense_node)) is not None
                and not _is_ground(drive_node)
            ),
            None,
        )
        if sense_resistor is None:
            continue
        input_node = _other_node(sense_resistor, sense_node)
        if input_node is None or _is_ground(input_node):
            continue
        drive_source = next(
            (
                item for item in _two_terminal(components, "voltage_source")
                if item.name != sense_source.name
                and input_node in item.nodes[:2]
                and any(_is_ground(node) for node in item.nodes[:2])
            ),
            None,
        )
        if drive_source is None:
            continue
        load = _resistor_to_ground(components, output_node)
        if load is None:
            continue
        sense_resistance = _parse_numeric_value(sense_resistor.value)
        load_resistance = _parse_numeric_value(load.value)
        if sense_resistance is None or sense_resistance <= 0.0 or load_resistance is None or load_resistance <= 0.0:
            continue
        voltage_gain = output_sense * control_sense * transresistance / sense_resistance
        phase = 0.0 if voltage_gain >= 0.0 else 180.0
        sign_word = "non-inverted" if voltage_gain >= 0.0 else "inverted"
        sign_article = "a" if voltage_gain >= 0.0 else "an"
        return _reading(
            topology="ccvs_transresistance_cell",
            confidence=0.84,
            summary=f"{source.name} converts current through {sense_source.name} into {sign_article} {sign_word} output voltage at {output_node}; {load.name} only draws the resulting load current.",
            component_roles={
                source.name: "current-controlled voltage source / transresistance element",
                sense_source.name: "zero-volt sensing source that defines the controlling current sign",
                sense_resistor.name: "input resistor converting the input voltage into the sensed current",
                load.name: "load resistor drawing current from the ideal CCVS output",
                input_node: "input voltage node that drives the sensing resistor",
                output_node: "CCVS voltage output/load node",
            },
            current_paths=[
                f"V({input_node}) drives current through {sense_resistor.name} and {sense_source.name}.",
                f"LTspice measures the controlling current as I({sense_source.name}) through the named voltage source.",
                f"{source.name} imposes output voltage equal to {transresistance:.6g} ohm times that sensed current.",
            ],
            why=[
                "An LTspice H source is a voltage source controlled by current through a named voltage source.",
                "The zero-volt sensing source exposes branch current without adding intended voltage drop.",
                "Unlike an F-source with a load resistor, an H-source directly imposes output voltage by transresistance.",
            ],
            states=[],
            equations=[
                "CCVS law: V(H) = Rm * I(Vsense)",
                "Sense branch: I(Vsense) ~= Vin/Rsense for a zero-volt source to ground",
                "Grounded-output voltage gain: Vout/Vin ~= +/- Rm/Rsense",
                f"transresistance ~= {transresistance:.6g} ohm",
                f"sense_resistance ~= {sense_resistance:.6g} ohm",
                f"load_resistance ~= {load_resistance:.6g} ohm",
                f"ccvs_voltage_gain ~= {voltage_gain:.6g}",
                f"expected_voltage_phase_deg ~= {phase:.6g}",
            ],
            regions=["input current sensing", "transresistance voltage generation", "load-current draw from ideal source"],
            probes=[
                f"Save V({input_node}), I({sense_source.name}), and V({output_node}); compare Vout/Vin with {voltage_gain:.6g}.",
                f"Check V({output_node})/I({sense_source.name}) against {transresistance:.6g} ohm.",
            ],
            risks=[
                "The sign follows both the sensing voltage-source pin order and the H-source output-node order.",
                "The ideal CCVS has unlimited output current unless explicit resistance, rails, or a macromodel is added.",
                "Extra input loading changes I(Vsense), while output loading changes current demand but not ideal voltage gain.",
            ],
            output_node=output_node,
            input_node=input_node,
            stage_interactions=[
                "This motif is an ideal transresistance block; downstream loads set compliance current.",
                "It is the controlled-source analogue of transimpedance behavior without op-amp feedback dynamics.",
            ],
            waveform_expectations=[
                f"AC V({output_node})/V({input_node}) magnitude should be near {abs(voltage_gain):.6g}.",
                f"AC phase should be near {phase:.0f} deg for the sensed branch and output orientation.",
                f"V({output_node})/I({sense_source.name}) should be near {transresistance:.6g} ohm.",
            ],
        )
    return None


def _recognize_parallel_rc_voltage_decay(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    if any(component.kind in {"voltage_source", "current_source"} for component in components):
        return None
    for cap in _two_terminal(components, "capacitor"):
        node = _non_ground_node(cap)
        if not node:
            continue
        if assumed_output_node and assumed_output_node != node:
            continue
        resistor = _resistor_to_ground(components, node)
        if resistor is None:
            continue
        if _inductor_to_ground(components, node) is not None:
            continue
        resistance = _parse_numeric_value(resistor.value)
        capacitance = _parse_numeric_value(cap.value)
        initial_voltage = _initial_condition_value(cap.value)
        if (
            resistance is None
            or capacitance is None
            or initial_voltage is None
            or resistance <= 0.0
            or capacitance <= 0.0
            or abs(initial_voltage) <= 0.0
        ):
            continue
        if cap.nodes[0] != node:
            initial_voltage = -initial_voltage
        tau = resistance * capacitance
        direction = "decays from positive voltage" if initial_voltage >= 0.0 else "decays from negative voltage"
        return _reading(
            topology="parallel_rc_voltage_decay",
            confidence=0.86,
            summary=f"{cap.name} releases its initial voltage through {resistor.name}; V({node}) {direction} with tau=R*C.",
            component_roles={
                cap.name: "stored electric-energy/voltage state",
                resistor.name: "dissipative discharge path for capacitor energy",
                node: "capacitor/resistor voltage node during decay",
            },
            current_paths=[
                f"The initial voltage on {cap.name} drives current through {resistor.name}.",
                "The resistor dissipates stored electric energy, so capacitor voltage decays toward zero.",
            ],
            why=[
                "With no source, KCL makes resistor current equal the capacitor discharge current.",
                "As voltage falls, resistor current falls, so the discharge rate slows.",
                "The natural response is exponential voltage decay with tau = R*C.",
            ],
            states=[f"v_{cap.name}: initial capacitor voltage / electric energy state"],
            equations=[
                "Natural R-C response: R*C*dV/dt + V = 0",
                "Decay: V_C(t) ~= V_initial*exp(-t/tau)",
                f"rc_tau ~= {tau:.6g} s",
                f"initial_voltage ~= {initial_voltage:.6g} V",
                "final_voltage ~= 0 V",
            ],
            regions=["initial stored-energy discharge", "exponential voltage decay", "near-zero residual voltage"],
            probes=[
                f"Run .tran with UIC and fit V({node}); the decay tau should be about {tau:.6g} s.",
                f"At one tau after the initial-voltage peak, V({node}) should be about 36.8% of its initial value.",
                f"Probe I({resistor.name}) and I({cap.name}) to verify resistor dissipation of capacitor energy.",
            ],
            risks=[
                "The first saved LTspice sample can show initialization before the capacitor IC is applied; fit from the early voltage peak.",
                "Any hidden source, leakage, or clamp changes the natural response and may limit the discharge.",
                "Real capacitors add leakage, ESR, and voltage coefficients that bend the ideal single-exponential decay.",
            ],
            output_node=node,
            input_node=node,
            stage_interactions=[
                "Reset, sample-hold, and timing circuits often rely on this same stored-voltage decay.",
                "The resistor gives an otherwise floating capacitor a defined DC return and memory-loss time scale.",
            ],
            waveform_expectations=[
                f"V({node}) should exponentially decay from about {initial_voltage:.6g} V toward zero.",
                "The absolute voltage at one tau should be about 36.8% of the initial voltage.",
                f"I({resistor.name}) should have the same exponential envelope as V({node})/R.",
            ],
        )
    return None


def _recognize_capacitive_charge_sharing(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    if any(component.kind in {"voltage_source", "current_source"} for component in components):
        return None
    grounded_caps: list[tuple[Component, str, float, float]] = []
    for cap in _two_terminal(components, "capacitor"):
        node = _non_ground_node(cap)
        if not node:
            continue
        capacitance = _parse_numeric_value(cap.value)
        initial_voltage = _initial_condition_value(cap.value)
        if capacitance is None or capacitance <= 0.0 or initial_voltage is None:
            continue
        oriented_initial = initial_voltage if cap.nodes[0] == node else -initial_voltage
        grounded_caps.append((cap, node, capacitance, oriented_initial))
    for index, left in enumerate(grounded_caps):
        cap_a, node_a, c_a, v_a0 = left
        for cap_b, node_b, c_b, v_b0 in grounded_caps[index + 1:]:
            if node_a == node_b:
                continue
            if assumed_output_node and assumed_output_node not in {node_a, node_b}:
                continue
            resistor = _resistor_between(components, node_a, node_b)
            if resistor is None:
                continue
            resistance = _parse_numeric_value(resistor.value)
            if resistance is None or resistance <= 0.0:
                continue
            if abs(v_a0 - v_b0) <= 0.0:
                continue
            output_node = assumed_output_node or node_a
            input_node = node_b if output_node == node_a else node_a
            total_c = c_a + c_b
            final_v = (c_a * v_a0 + c_b * v_b0) / total_c
            c_eq = c_a * c_b / total_c
            tau = resistance * c_eq
            energy_lost = 0.5 * c_eq * (v_a0 - v_b0) * (v_a0 - v_b0)
            return _reading(
                topology="capacitive_charge_sharing",
                confidence=0.86,
                summary=f"{cap_a.name} and {cap_b.name} share charge through {resistor.name}; both nodes settle toward {final_v:.6g} V by charge conservation.",
                component_roles={
                    cap_a.name: f"precharged capacitor at {node_a}",
                    cap_b.name: f"precharged capacitor at {node_b}",
                    resistor.name: "charge-sharing/equalization resistor dissipating the voltage difference energy",
                    node_a: "first capacitor voltage state node",
                    node_b: "second capacitor voltage state node",
                },
                current_paths=[
                    f"Initial voltage difference V({node_a})-V({node_b}) drives current through {resistor.name}.",
                    f"Charge moves between {cap_a.name} and {cap_b.name} until both capacitor voltages become equal.",
                    "The total capacitor charge is conserved, while resistor loss removes the excess differential-mode energy.",
                ],
                why=[
                    "Capacitor voltage is a state variable, but charge can redistribute when a resistive path connects the nodes.",
                    "The final common voltage is not zero unless total initial charge is zero.",
                    "Only the differential voltage decays through the resistor; the charge-weighted common voltage remains fixed.",
                ],
                states=[
                    f"v_{cap_a.name}: first precharged capacitor voltage",
                    f"v_{cap_b.name}: second precharged capacitor voltage",
                ],
                equations=[
                    "Charge conservation: C1*V1 + C2*V2 = (C1+C2)*Vfinal",
                    "Differential decay: V1(t)-V2(t) ~= (V1_0-V2_0)*exp(-t/tau)",
                    "tau = R*(C1*C2)/(C1+C2)",
                    f"capacitance_1 ~= {c_a:.6g} F",
                    f"capacitance_2 ~= {c_b:.6g} F",
                    f"initial_voltage_1 ~= {v_a0:.6g} V",
                    f"initial_voltage_2 ~= {v_b0:.6g} V",
                    f"charge_sharing_final_voltage ~= {final_v:.6g} V",
                    f"charge_sharing_tau ~= {tau:.6g} s",
                    f"initial_delta_voltage ~= {v_a0 - v_b0:.6g} V",
                    f"differential_energy_lost ~= {energy_lost:.6g} J",
                ],
                regions=["initial charge imbalance", "resistive charge-transfer transient", "final common-voltage state"],
                probes=[
                    f"Save V({node_a}), V({node_b}), and I({resistor.name}).",
                    f"Verify both nodes settle near {final_v:.6g} V rather than ground.",
                    f"Fit V({node_a})-V({node_b}) and compare tau with {tau:.6g} s.",
                ],
                risks=[
                    "Floating capacitor networks need an intentional leakage or reference path in real hardware.",
                    "ESR, switch resistance, dielectric absorption, and leakage perturb the ideal final voltage and tau.",
                    "If one capacitor is much larger, the final voltage stays close to the larger capacitor initial voltage.",
                ],
                output_node=output_node,
                input_node=input_node,
                stage_interactions=[
                    "Switched-capacitor circuits repeatedly use this charge-sharing rule.",
                    "Sample-and-hold input kickback and charge redistribution errors are charge-sharing effects.",
                ],
                waveform_expectations=[
                    f"V({node_a}) and V({node_b}) should converge to about {final_v:.6g} V.",
                    f"The voltage difference V({node_a})-V({node_b}) should decay exponentially with tau about {tau:.6g} s.",
                    f"I({resistor.name}) should decay as the capacitor voltage difference disappears.",
                ],
            )
    return None


def _recognize_voltage_source_inductor_ramp(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if "pulse" in source.value.lower() or len(source.nodes) < 2:
            continue
        node1, node2 = source.nodes[:2]
        if _is_ground(node1) == _is_ground(node2):
            continue
        out = node1 if _is_ground(node2) else node2
        if assumed_output_node and assumed_output_node != out:
            continue
        inductor = _inductor_to_ground(components, out)
        if inductor is None:
            continue
        if _resistor_to_ground(components, out) is not None or _capacitor_to_ground(components, out) is not None:
            continue
        voltage = _parse_numeric_value(source.value)
        inductance = _parse_numeric_value(inductor.value)
        if voltage is None or inductance is None or inductance <= 0.0:
            continue
        node_voltage = voltage if _is_ground(node2) else -voltage
        oriented_inductor_voltage = node_voltage if inductor.nodes[0] == out else -node_voltage
        slope = oriented_inductor_voltage / inductance
        direction = "rises" if slope >= 0.0 else "falls"
        return _reading(
            topology="voltage_source_inductor_ramp",
            confidence=0.9,
            summary=f"{source.name} applies nearly constant voltage across {inductor.name}; I({inductor.name}) {direction} linearly.",
            component_roles={
                source.name: "constant voltage source setting inductor volt-second rate",
                inductor.name: "inductor current state integrating applied voltage",
                out: "driven inductor voltage node",
            },
            current_paths=[
                f"{source.name} forces V({out}) while {inductor.name} current changes gradually.",
                "The ideal voltage source supplies whatever current is needed to maintain the node voltage.",
            ],
            why=[
                "An inductor integrates voltage: its current slope is voltage divided by inductance.",
                "A constant applied voltage therefore creates a linear current ramp rather than an exponential RC transient.",
                "The current-ramp sign follows the inductor pin orientation used by I(L).",
            ],
            states=[f"i_{inductor.name}: inductor ramp current"],
            equations=[
                "Inductor law: V = L*dI/dt",
                "Ramp: I_L(t) ~= I_L(0) + (V/L)*t",
                f"current_ramp_slope ~= {slope:.6g} A/s",
                f"ramp_voltage ~= {oriented_inductor_voltage:.6g} V",
                f"ramp_inductance ~= {inductance:.6g} H",
            ],
            regions=["constant-voltage current ramp", "limit/saturation when resistance, switching, or source compliance appears"],
            probes=[
                f"Run .tran and fit I({inductor.name}) versus time; slope should be about {slope:.6g} A/s.",
                f"Probe V({out}) to verify the applied inductor voltage is nearly constant.",
            ],
            risks=[
                "Without resistance, switching, or a current limit, an ideal inductor current ramp grows without bound.",
                "Real inductors have winding resistance and saturation current limits.",
                "Initial current controls the ramp intercept but not the ideal slope.",
            ],
            output_node=out,
            input_node=out,
            stage_interactions=[
                "Switching power stages are built from this same volt-second ramp, but with alternating positive and negative slopes.",
                "Any series resistance bends the ideal straight-line ramp toward an RL exponential.",
            ],
            waveform_expectations=[
                f"I({inductor.name}) should be close to a straight line while the applied voltage is constant.",
                f"The fitted current slope should be about {slope:.6g} A/s.",
                "Changing inductance should inversely scale the current-ramp slope.",
            ],
        )
    return None


def _recognize_series_rl_step_current(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if len(source.nodes) < 2 or _is_ground(source.nodes[0]) == _is_ground(source.nodes[1]):
            continue
        source_node = source.nodes[0] if _is_ground(source.nodes[1]) else source.nodes[1]
        if _parse_sine_params(source.value):
            continue
        source_voltage = _parse_numeric_value(source.value)
        if source_voltage is None:
            continue
        node_voltage = source_voltage if source.nodes[0] == source_node else -source_voltage
        for resistor in _two_terminal(components, "resistor"):
            if source_node not in resistor.nodes[:2]:
                continue
            out = _other_node(resistor, source_node)
            if not out or _is_ground(out):
                continue
            if assumed_output_node and assumed_output_node != out:
                continue
            inductor = _inductor_to_ground(components, out)
            if inductor is None:
                continue
            if _capacitor_to_ground(components, out) is not None:
                continue
            resistance = _parse_numeric_value(resistor.value)
            inductance = _parse_numeric_value(inductor.value)
            if resistance is None or inductance is None or resistance <= 0.0 or inductance <= 0.0:
                continue
            tau = inductance / resistance
            final_current = node_voltage / resistance
            if inductor.nodes[0] != out:
                final_current = -final_current
            initial_slope = final_current / tau
            direction = "rises" if final_current >= 0.0 else "falls"
            return _reading(
                topology="series_rl_step_current",
                confidence=0.88,
                summary=f"{resistor.name}-{inductor.name} form a first-order R-L current step; I({inductor.name}) {direction} exponentially toward V/R.",
                component_roles={
                    source.name: "step/DC source applying voltage to the R-L branch",
                    resistor.name: "series resistance setting final current and damping",
                    inductor.name: "current state that cannot change instantly",
                    out: "inductor voltage node / current-state node",
                },
                current_paths=[
                    f"Current flows from {source.name} through {resistor.name}, then through {inductor.name} to ground.",
                    f"At the instant of the step, {inductor.name} initially opposes current change; later it approaches a short and current tends toward V/R.",
                ],
                why=[
                    "The inductor voltage is the applied source voltage minus the resistor drop.",
                    "As current grows, the resistor drop increases and the inductor voltage falls.",
                    "This feedback gives a first-order exponential current rise with tau = L/R, not a constant-slope ramp.",
                ],
                states=[f"i_{inductor.name}: inductor current"],
                equations=[
                    "Inductor law with series resistance: L*dI/dt + R*I = Vstep",
                    "Step current: I_L(t) ~= I_final*(1-exp(-t/tau)) + I_initial*exp(-t/tau)",
                    f"rl_tau ~= {tau:.6g} s",
                    f"final_current ~= {final_current:.6g} A",
                    f"initial_current_slope ~= {initial_slope:.6g} A/s",
                ],
                regions=["initial current-blocking interval", "exponential current rise", "DC final-current limit"],
                probes=[
                    f"Run .tran with an initial current and fit I({inductor.name}); the time constant should be about {tau:.6g} s.",
                    f"Check I({inductor.name}) near one tau; it should be about 63% of the final current change.",
                    f"Probe V({out}) to see inductor voltage decay as resistor voltage drop grows.",
                ],
                risks=[
                    "Inductor winding resistance adds to the explicit series resistance and shortens the time constant.",
                    "Saturation changes inductance and bends the current waveform away from a single exponential.",
                    "Without UIC or an explicit initial current, LTspice operating-point initialization may start at the final DC current.",
                ],
                output_node=out,
                input_node=source_node,
                stage_interactions=[
                    "Switching converters alternate between this R-L-like current-rise interval and a discharge/freewheel interval.",
                    "A current-sense resistor or winding DCR makes the ideal V/L ramp bend toward an exponential.",
                ],
                waveform_expectations=[
                    f"I({inductor.name}) should move monotonically toward about {final_current:.6g} A.",
                    f"The one-tau current change should be about 63% of the final current change.",
                    f"V({out}) should decay as the inductor current approaches its DC limit.",
                ],
            )
    return None


def _recognize_sine_rl_lowpass_phase_lag(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if len(source.nodes) < 2 or not any(_is_ground(node) for node in source.nodes[:2]):
            continue
        sine = _parse_sine_params(source.value)
        if not sine:
            continue
        vin = source.nodes[0] if _is_ground(source.nodes[1]) else source.nodes[1]
        for inductor in _two_terminal(components, "inductor"):
            if vin not in inductor.nodes[:2]:
                continue
            out = _other_node(inductor, vin)
            if out is None or _is_ground(out):
                continue
            if assumed_output_node and out != assumed_output_node:
                continue
            resistor = _resistor_to_ground(components, out)
            if resistor is None:
                continue
            r = _parse_numeric_value(resistor.value)
            l = _parse_numeric_value(inductor.value)
            tau = l / r if r and l else None
            if tau is None or tau <= 0.0:
                continue
            omega_tau = 2.0 * math.pi * sine["frequency"] * tau
            gain = 1.0 / math.sqrt(1.0 + omega_tau * omega_tau)
            phase_deg = -math.degrees(math.atan(omega_tau))
            output_amplitude = abs(sine["amplitude"]) * gain
            output_current_amplitude = output_amplitude / r
            equations = [
                "SINE through first-order RL low-pass: resistor voltage amplitude is attenuated and phase lags the input",
                "Transfer function across R: Vout/Vin = R/(R+j*omega*L) = 1/(1+j*omega*L/R)",
                f"rl_tau ~= {tau:.6g} s",
                f"sine_frequency ~= {sine['frequency']:.6g} Hz",
                f"sine_input_offset ~= {sine['offset']:.6g} V",
                f"sine_input_amplitude ~= {abs(sine['amplitude']):.6g} V",
                f"sine_rl_lowpass_gain ~= {gain:.6g}",
                f"sine_output_amplitude ~= {output_amplitude:.6g} V",
                f"sine_output_current_amplitude ~= {output_current_amplitude:.6g} A",
                f"sine_output_dc_offset ~= {sine['offset']:.6g} V",
                f"sine_phase_lag_deg ~= {phase_deg:.6g}",
            ]
            return _reading(
                topology="sine_rl_lowpass_phase_lag",
                confidence=0.88,
                summary=f"{source.name} drives {inductor.name}-{resistor.name} as a sinusoidal RL low-pass; V({out}) should be attenuated by {gain:.6g}, lag by {abs(phase_deg):.3g} deg, and carry the DC offset near {sine['offset']:.6g} V.",
                component_roles={
                    source.name: "LTspice SINE source defining offset, amplitude, and frequency",
                    inductor.name: "series inductor whose reactance rises with frequency",
                    resistor.name: "shunt resistor whose voltage is the low-pass output",
                    vin: "sinusoidal input node",
                    out: "resistor voltage output / inductor current state node",
                },
                current_paths=[
                    f"Current flows from {source.name} through {inductor.name} and {resistor.name}.",
                    f"The resistor voltage V({out}) follows the branch current, while {inductor.name} increasingly opposes high-frequency current.",
                ],
                why=[
                    "An inductor resists current change, so the branch current and resistor voltage cannot follow a fast sinusoid instantly.",
                    "For a first-order RL low-pass, magnitude and phase are tied by omega*L/R.",
                    "The DC part passes because an ideal inductor is a short at steady state.",
                ],
                states=[f"i_{inductor.name}: inductor current / resistor-output state"],
                equations=equations,
                regions=["startup transient", "steady sinusoidal forced response"],
                probes=[
                    f"Run .tran for several cycles and fit V({vin}) and V({out}) at {sine['frequency']:.6g} Hz.",
                    "Compare fitted amplitude ratio and phase shift against R/(R+j*omega*L).",
                    f"Save I({inductor.name}) to verify the resistor voltage follows R*I({inductor.name}).",
                ],
                risks=[
                    "Inductor winding resistance adds to the explicit resistance and changes the pole.",
                    "Downstream loading appears in parallel with the shunt resistor.",
                    "Large signals can hit magnetic saturation, invalidating the constant-L assumption.",
                ],
                output_node=out,
                input_node=vin,
                waveform_expectations=[
                    f"V({out}) amplitude should be about {output_amplitude:.6g} V for a {abs(sine['amplitude']):.6g} V input amplitude.",
                    f"V({out}) phase should lag V({vin}) by about {abs(phase_deg):.3g} deg.",
                    f"The sinusoidal current amplitude should be about {output_current_amplitude:.6g} A.",
                ],
            )
    return None


def _recognize_sine_rl_highpass_phase_lead(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if len(source.nodes) < 2 or not any(_is_ground(node) for node in source.nodes[:2]):
            continue
        sine = _parse_sine_params(source.value)
        if not sine:
            continue
        vin = source.nodes[0] if _is_ground(source.nodes[1]) else source.nodes[1]
        for resistor in _two_terminal(components, "resistor"):
            if vin not in resistor.nodes[:2]:
                continue
            out = _other_node(resistor, vin)
            if out is None or _is_ground(out):
                continue
            if assumed_output_node and out != assumed_output_node:
                continue
            inductor = _inductor_to_ground(components, out)
            if inductor is None:
                continue
            if _capacitor_to_ground(components, out) is not None:
                continue
            r = _parse_numeric_value(resistor.value)
            l = _parse_numeric_value(inductor.value)
            tau = l / r if r and l else None
            if tau is None or tau <= 0.0:
                continue
            omega_tau = 2.0 * math.pi * sine["frequency"] * tau
            gain = omega_tau / math.sqrt(1.0 + omega_tau * omega_tau)
            phase_deg = math.degrees(math.atan2(1.0, omega_tau))
            output_amplitude = abs(sine["amplitude"]) * gain
            output_current_amplitude = output_amplitude / (2.0 * math.pi * sine["frequency"] * l)
            equations = [
                "SINE through first-order RL high-pass: inductor voltage amplitude is attenuated and phase leads the input",
                "Transfer function across L: Vout/Vin = j*omega*L/(R+j*omega*L)",
                f"rl_tau ~= {tau:.6g} s",
                f"sine_frequency ~= {sine['frequency']:.6g} Hz",
                f"sine_input_offset ~= {sine['offset']:.6g} V",
                f"sine_input_amplitude ~= {abs(sine['amplitude']):.6g} V",
                f"sine_rl_highpass_gain ~= {gain:.6g}",
                f"sine_output_amplitude ~= {output_amplitude:.6g} V",
                f"sine_output_current_amplitude ~= {output_current_amplitude:.6g} A",
                "sine_output_dc_offset ~= 0 V",
                f"sine_phase_lead_deg ~= {phase_deg:.6g}",
            ]
            return _reading(
                topology="sine_rl_highpass_phase_lead",
                confidence=0.88,
                summary=f"{source.name} drives {resistor.name}-{inductor.name} as a sinusoidal RL high-pass; V({out}) should be attenuated by {gain:.6g}, lead by {phase_deg:.3g} deg, and reject DC offset.",
                component_roles={
                    source.name: "LTspice SINE source defining offset, amplitude, and frequency",
                    resistor.name: "series resistance setting the high-pass pole with the inductor",
                    inductor.name: "shunt inductor whose voltage is the high-pass output",
                    vin: "sinusoidal input node",
                    out: "inductor voltage high-pass output node",
                },
                current_paths=[
                    f"Current flows through {resistor.name} and {inductor.name}; V({out}) is the inductor voltage.",
                    "At low frequency, the inductor is a near short, so output voltage is small.",
                    "At higher frequency, inductive reactance rises and more input appears at the output node.",
                ],
                why=[
                    "The inductor voltage is L*di/dt, so it emphasizes changing current rather than DC current.",
                    "For a first-order RL high-pass, magnitude and phase are tied by omega*L/R.",
                    "The DC part is rejected because an ideal inductor shorts the output node to ground at steady state.",
                ],
                states=[f"i_{inductor.name}: inductor current"],
                equations=equations,
                regions=["startup transient", "steady sinusoidal forced response"],
                probes=[
                    f"Run .tran for several cycles and fit V({vin}) and V({out}) at {sine['frequency']:.6g} Hz.",
                    "Compare fitted amplitude ratio and phase shift against j*omega*L/(R+j*omega*L).",
                    f"Save I({inductor.name}) to verify V({out}) follows L*dI/dt.",
                ],
                risks=[
                    "Inductor winding resistance limits the low-frequency short and changes the pole.",
                    "Downstream loading appears in parallel with the inductor.",
                    "Magnetic saturation changes L and therefore the expected gain/phase.",
                ],
                output_node=out,
                input_node=vin,
                waveform_expectations=[
                    f"V({out}) amplitude should be about {output_amplitude:.6g} V for a {abs(sine['amplitude']):.6g} V input amplitude.",
                    f"V({out}) phase should lead V({vin}) by about {phase_deg:.3g} deg.",
                    f"The sinusoidal inductor current amplitude should be about {output_current_amplitude:.6g} A.",
                ],
            )
    return None


def _recognize_zener_clamped_inductor_flyback(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    if any(component.kind in {"voltage_source", "current_source"} for component in components):
        return None
    for inductor in _two_terminal(components, "inductor"):
        node = _non_ground_node(inductor)
        if not node:
            continue
        if assumed_output_node and assumed_output_node != node:
            continue
        initial_current = _initial_condition_value(inductor.value)
        inductance = _parse_numeric_value(inductor.value)
        if (
            initial_current is None
            or inductance is None
            or inductance <= 0.0
            or initial_current <= 0.0
            or inductor.nodes[0] != node
        ):
            continue
        for zener in _two_terminal(components, "diode"):
            if len(zener.nodes) < 2:
                continue
            looks_zener = "z" in zener.name.lower() or "z" in zener.value.lower() or "tvs" in zener.value.lower()
            if not looks_zener:
                continue
            clamp, cathode = zener.nodes[:2]
            if _is_ground(clamp) or not _is_ground(cathode):
                continue
            series = _resistor_between(components, clamp, node)
            if series is None and clamp != node:
                continue
            resistance = _parse_numeric_value(series.value) if series is not None else None
            equations = [
                "High-voltage flyback clamp: inductor current remains continuous through reverse-biased Zener/TVS breakdown",
                "Zener clamp while conducting: V(clamp) ~= -BV",
                "Higher clamp voltage makes |V_L| larger, so stored current decays faster than a plain diode clamp",
                "Approximate decay while clamped: L*dI/dt + Rpath*I + BV ~= 0",
                f"initial_current ~= {initial_current:.6g} A",
            ]
            if resistance is not None:
                equations.append(f"freewheel_resistance ~= {resistance:.6g} ohm")
                equations.append(f"resistive_tau_without_clamp ~= {inductance / resistance:.6g} s")
            return _reading(
                topology="zener_clamped_inductor_flyback",
                confidence=0.84,
                summary=f"{inductor.name} releases its initial current through reverse-breakdown clamp {zener.name}; the clamp node {clamp} is driven to a larger negative voltage so current decays quickly.",
                component_roles={
                    inductor.name: "stored magnetic-energy/current state that cannot stop instantly",
                    zener.name: "reverse-breakdown Zener/TVS clamp path for fast demagnetization",
                    clamp: "high-voltage flyback clamp node below ground during breakdown",
                    node: "inductor current node / switching-node remnant",
                } | ({series.name: "series resistance in the flyback decay path"} if series is not None else {}),
                current_paths=[
                    f"Initial positive I({inductor.name}) forces current from ground through reverse breakdown of {zener.name}"
                    + (f", through {series.name}," if series is not None else "")
                    + f" into {node}, then through {inductor.name} back to ground.",
                    f"{zener.name} conducts in reverse breakdown while the inductor drives {clamp} far below ground.",
                    "The larger clamp voltage removes magnetic energy faster, at the cost of higher voltage stress.",
                ],
                why=[
                    "Inductor current continuity demands an alternate path after the previous drive path opens.",
                    "A plain diode clamp gives only about one diode drop of opposing voltage; a Zener/TVS clamp gives many volts.",
                    "Because dI/dt = V_L/L, a higher-magnitude clamp voltage shortens the flyback current tail.",
                ],
                states=[f"i_{inductor.name}: flyback inductor current"],
                equations=equations,
                regions=["Zener/TVS breakdown clamp conduction", "fast current decay", "clamp release after current tail"],
                probes=[
                    f"Save I({inductor.name}), I({zener.name}), V({clamp}), and V({node}).",
                    f"During breakdown, -I({zener.name}) should carry most of I({inductor.name}).",
                    f"V({clamp}) should sit far below ground, not merely near a diode drop.",
                ],
                risks=[
                    "TVS/Zener power rating and avalanche energy must handle the stored inductor energy.",
                    "Higher clamp voltage speeds release but raises switch-node and insulation stress.",
                    "Real clamps have dynamic resistance and capacitance; add damping or parasitics for LTspice convergence.",
                ],
                output_node=node,
                input_node=clamp,
                stage_interactions=[
                    "Relay flyback, solenoid drivers, and fast current turn-off circuits trade voltage stress for release speed.",
                    "A snubber capacitor or parasitic capacitance can dominate the first few nanoseconds of the clamp waveform.",
                ],
                waveform_expectations=[
                    f"I({inductor.name}) should decay much faster than the plain diode-clamped freewheel case.",
                    f"-I({zener.name}) should conduct during breakdown and track the inductor current envelope.",
                    f"V({clamp}) should be several volts below ground while the flyback clamp conducts.",
                ],
            )
    return None


def _recognize_series_rc_snubber_inductor_absorb(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    if any(component.kind in {"voltage_source", "current_source"} for component in components):
        return None
    for inductor in _two_terminal(components, "inductor"):
        node = _non_ground_node(inductor)
        if not node:
            continue
        if assumed_output_node and assumed_output_node != node:
            continue
        initial_current = _initial_condition_value(inductor.value)
        inductance = _parse_numeric_value(inductor.value)
        if (
            initial_current is None
            or inductance is None
            or inductance <= 0.0
            or abs(initial_current) <= 0.0
        ):
            continue
        for resistor in _two_terminal(components, "resistor"):
            if node not in resistor.nodes[:2] or _ground_side(resistor):
                continue
            snub = _other_node(resistor, node)
            if not snub or _is_ground(snub):
                continue
            capacitor = _capacitor_to_ground(components, snub)
            if capacitor is None:
                continue
            resistance = _parse_numeric_value(resistor.value)
            capacitance = _parse_numeric_value(capacitor.value)
            equations = [
                "Series R-C snubber interval: inductor current charges the snubber capacitor through a damping resistor",
                "Capacitor energy storage: E_C = 0.5*C*Vsnub^2",
                "Resistor loss: P_R = I_R^2*R",
                f"initial_current ~= {initial_current:.6g} A",
            ]
            if resistance is not None:
                equations.append(f"snubber_resistance ~= {resistance:.6g} ohm")
            if capacitance is not None:
                equations.append(f"snubber_capacitance ~= {capacitance:.6g} F")
            if resistance is not None and capacitance is not None:
                equations.append(f"snubber_rc_tau ~= {resistance * capacitance:.6g} s")
            if capacitance is not None and initial_current is not None and inductance is not None:
                energy_v = abs(initial_current) * math.sqrt(inductance / capacitance)
                equations.append(f"energy_equivalent_cap_voltage ~= {energy_v:.6g} V")
            return _reading(
                topology="series_rc_snubber_inductor_absorb",
                confidence=0.82,
                summary=f"{resistor.name}-{capacitor.name} form a series R-C snubber from {node}; the inductor's stored current is diverted into capacitor voltage and resistor heat.",
                component_roles={
                    inductor.name: "stored magnetic-energy/current state",
                    resistor.name: "snubber damping resistor converting part of the pulse energy into heat",
                    capacitor.name: "snubber capacitor accepting the fast voltage/current pulse",
                    node: "inductor/switching-node remnant",
                    snub: "snubber capacitor node",
                },
                current_paths=[
                    f"Initial I({inductor.name}) cannot stop, so current flows through {resistor.name} into {capacitor.name}.",
                    f"{capacitor.name} voltage moves quickly as it absorbs charge from the inductor current.",
                    f"{resistor.name} damps the exchange so energy is dissipated instead of ringing indefinitely.",
                ],
                why=[
                    "A series RC snubber blocks DC but gives fast current edges a temporary path.",
                    "The capacitor reduces abrupt voltage stress by taking charge; the resistor prevents a high-Q L-C ring.",
                    "Unlike a diode or Zener clamp, the snubber voltage is set by energy exchange and damping, not a fixed threshold.",
                ],
                states=[f"i_{inductor.name}: inductor current", f"v_{capacitor.name}: snubber capacitor voltage"],
                equations=equations,
                regions=["initial current diversion into snubber", "snubber capacitor voltage swing", "resistive damping / tail settling"],
                probes=[
                    f"Save I({inductor.name}), I({resistor.name}), V({node}), and V({snub}).",
                    f"Verify |I({resistor.name})| initially approaches I({inductor.name}).",
                    f"Verify V({snub}) shows a snubber capacitor voltage excursion and later settles.",
                ],
                risks=[
                    "Snubber values trade voltage overshoot, loss, and settling time.",
                    "Too little resistance makes an L-C ring; too much resistance leaves voltage stress high.",
                    "Capacitor voltage rating and resistor pulse energy must cover the stored inductor energy.",
                ],
                output_node=node,
                input_node=snub,
                stage_interactions=[
                    "This is the passive damping counterpart to diode/Zener clamps: it shapes energy flow instead of pinning a fixed voltage.",
                    "In switching converters and relay drivers, parasitic inductance and capacitance often decide the required snubber values.",
                ],
                waveform_expectations=[
                    f"I({inductor.name}) should decay from its initial value as snubber current flows.",
                    f"|I({resistor.name})| should be large early, showing the snubber path is carrying the pulse.",
                    f"V({snub}) should show a substantial capacitor voltage excursion before settling.",
                ],
            )
    return None


def _recognize_lc_tank_oscillation(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    if any(component.kind in {"voltage_source", "current_source"} for component in components):
        return None
    for capacitor in _two_terminal(components, "capacitor"):
        node = _non_ground_node(capacitor)
        if not node:
            continue
        if assumed_output_node and assumed_output_node != node:
            continue
        inductor = _inductor_to_ground(components, node)
        if inductor is None:
            continue
        capacitance = _parse_numeric_value(capacitor.value)
        inductance = _parse_numeric_value(inductor.value)
        if capacitance is None or capacitance <= 0.0 or inductance is None or inductance <= 0.0:
            continue
        initial_voltage = _initial_condition_value(capacitor.value) or 0.0
        initial_current = _initial_condition_value(inductor.value) or 0.0
        if abs(initial_voltage) <= 0.0 and abs(initial_current) <= 0.0:
            continue
        f0 = 1.0 / (2.0 * math.pi * math.sqrt(inductance * capacitance))
        energy = 0.5 * capacitance * initial_voltage * initial_voltage + 0.5 * inductance * initial_current * initial_current
        equations = [
            "Parallel LC tank natural response: capacitor voltage and inductor current exchange stored energy",
            "omega0 = 1/sqrt(L*C)",
            f"f0 ~= {f0:.6g} Hz",
            f"quarter_period ~= {0.25 / f0:.6g} s",
            f"initial_voltage ~= {initial_voltage:.6g} V",
            f"initial_current ~= {initial_current:.6g} A",
        ]
        if energy > 0.0:
            equations.append(f"stored_energy ~= {energy:.6g} J")
            equations.append(f"expected_voltage_peak ~= {math.sqrt(2.0 * energy / capacitance):.6g} V")
            equations.append(f"expected_current_peak ~= {math.sqrt(2.0 * energy / inductance):.6g} A")
        return _reading(
            topology="lc_tank_oscillation",
            confidence=0.86,
            summary=f"{capacitor.name} and {inductor.name} form a source-free LC tank at {node}; initial stored energy moves between capacitor voltage and inductor current.",
            component_roles={
                capacitor.name: "electric-field energy store / tank voltage state",
                inductor.name: "magnetic-field energy store / tank current state",
                node: "LC tank voltage node",
            },
            current_paths=[
                f"Initial V({node}) pushes current into {inductor.name}.",
                f"As {capacitor.name} discharges, energy moves into magnetic field current in {inductor.name}.",
                f"The inductor current then recharges {capacitor.name} with opposite polarity, producing an oscillation.",
            ],
            why=[
                "A capacitor resists voltage change while an inductor resists current change, so neither state can jump instantly.",
                "With little damping, energy alternates between 0.5*C*V^2 and 0.5*L*I^2 instead of settling monotonically.",
                "Voltage extrema and current extrema are separated by about one quarter of the LC period.",
            ],
            states=[f"v_{capacitor.name}: tank capacitor voltage", f"i_{inductor.name}: tank inductor current"],
            equations=equations,
            regions=["capacitor-dominated voltage extreme", "inductor-current maximum near voltage zero crossing", "opposite-polarity capacitor recharge"],
            probes=[
                f"Save V({node}) and I({inductor.name}).",
                f"Check oscillation period against 1/f0 ~= {1.0 / f0:.6g} s.",
                f"Verify |I({inductor.name})| peaks near the V({node}) zero crossing.",
            ],
            risks=[
                "Any resistance, inductor DCR, capacitor ESR, or numerical damping reduces amplitude over time.",
                "Probe current sign follows LTspice element orientation, so phase checks should use magnitude or known pin order.",
                "Without UIC or an explicit initial condition, the natural response can start at the zero-energy equilibrium.",
            ],
            output_node=node,
            stage_interactions=[
                "This is the time-domain counterpart of RLC resonance: the same f0 appears as a frequency-response peak or notch when driven.",
                "Snubbers and damping resistors deliberately remove this tank energy to prevent ringing.",
            ],
            waveform_expectations=[
                f"V({node}) should oscillate around zero rather than settle monotonically.",
                f"|I({inductor.name})| should peak near V({node}) zero crossings.",
                f"The first voltage zero crossing should occur near one quarter period, about {0.25 / f0:.6g} s.",
            ],
        )
    return None


def _recognize_parallel_rlc_damped_tank(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    if any(component.kind in {"voltage_source", "current_source"} for component in components):
        return None
    for capacitor in _two_terminal(components, "capacitor"):
        node = _non_ground_node(capacitor)
        if not node:
            continue
        if assumed_output_node and assumed_output_node != node:
            continue
        inductor = _inductor_to_ground(components, node)
        resistor = _resistor_to_ground(components, node)
        if inductor is None or resistor is None:
            continue
        capacitance = _parse_numeric_value(capacitor.value)
        inductance = _parse_numeric_value(inductor.value)
        resistance = _parse_numeric_value(resistor.value)
        if (
            capacitance is None or capacitance <= 0.0
            or inductance is None or inductance <= 0.0
            or resistance is None or resistance <= 0.0
        ):
            continue
        initial_voltage = _initial_condition_value(capacitor.value) or 0.0
        initial_current = _initial_condition_value(inductor.value) or 0.0
        if abs(initial_voltage) <= 0.0 and abs(initial_current) <= 0.0:
            continue
        omega0 = 1.0 / math.sqrt(inductance * capacitance)
        f0 = omega0 / (2.0 * math.pi)
        alpha = 1.0 / (2.0 * resistance * capacitance)
        zeta = alpha / omega0
        equations = [
            "Parallel RLC natural response: LC energy exchange with resistor damping",
            "omega0 = 1/sqrt(L*C)",
            "alpha = 1/(2*R*C)",
            f"f0 ~= {f0:.6g} Hz",
            f"damping_alpha ~= {alpha:.6g} 1/s",
            f"damping_ratio ~= {zeta:.6g}",
            f"initial_voltage ~= {initial_voltage:.6g} V",
            f"initial_current ~= {initial_current:.6g} A",
        ]
        regions = ["initial capacitor-voltage state", "damped current/voltage exchange", "resistor-loss envelope decay"]
        waveform_expectations = [
            f"V({node}) should oscillate with a decaying envelope.",
            f"|I({inductor.name})| should grow near the first V({node}) zero crossing.",
            f"Later voltage peaks should be smaller because {resistor.name} dissipates energy.",
        ]
        if zeta < 1.0:
            omega_d = math.sqrt(max(omega0 * omega0 - alpha * alpha, 0.0))
            fd = omega_d / (2.0 * math.pi)
            equations.append(f"damped_frequency ~= {fd:.6g} Hz")
            if abs(initial_voltage) > 0.0 and omega_d > 0.0:
                initial_dvdt = -(initial_voltage / resistance + initial_current) / capacitance
                b_over_a = (initial_dvdt + alpha * initial_voltage) / (omega_d * initial_voltage)
                angle = math.atan2(-1.0, b_over_a)
                if angle <= 0.0:
                    angle += math.pi
                first_zero = angle / omega_d
                equations.append(f"first_voltage_zero_estimate ~= {first_zero:.6g} s")
        else:
            waveform_expectations[0] = f"V({node}) should decay without sustained ringing if damping is critical or overdamped."
            regions = ["initial capacitor-voltage state", "non-oscillatory damping", "resistor energy loss"]
        energy = 0.5 * capacitance * initial_voltage * initial_voltage + 0.5 * inductance * initial_current * initial_current
        if energy > 0.0:
            equations.append(f"stored_energy ~= {energy:.6g} J")
        return _reading(
            topology="parallel_rlc_damped_tank",
            confidence=0.86,
            summary=f"{capacitor.name}, {inductor.name}, and {resistor.name} form a parallel RLC tank at {node}; stored LC energy rings while {resistor.name} damps the envelope.",
            component_roles={
                capacitor.name: "electric-field energy store / tank voltage state",
                inductor.name: "magnetic-field energy store / tank current state",
                resistor.name: "parallel loss path setting damping",
                node: "damped RLC tank voltage node",
            },
            current_paths=[
                f"Initial V({node}) drives both {resistor.name} loss current and changing current in {inductor.name}.",
                f"{capacitor.name} and {inductor.name} exchange energy, but {resistor.name} removes part of it each cycle.",
                "If damping is light enough, polarity reverses; if damping is high enough, the response becomes non-oscillatory.",
            ],
            why=[
                "The LC pair sets the natural frequency, while the parallel resistor sets the damping coefficient.",
                "A finite resistor converts stored energy into heat, so later voltage/current peaks shrink.",
                "The same topology can be underdamped, critically damped, or overdamped depending on alpha/omega0.",
            ],
            states=[f"v_{capacitor.name}: tank capacitor voltage", f"i_{inductor.name}: tank inductor current"],
            equations=equations,
            regions=regions,
            probes=[
                f"Save V({node}), I({inductor.name}), and I({resistor.name}).",
                f"Check whether damping_ratio ~= {zeta:.6g} predicts ringing or monotonic decay.",
                f"Verify later |V({node})| peaks shrink because {resistor.name} dissipates energy.",
            ],
            risks=[
                "Numerical method and timestep can add artificial damping in high-Q tanks.",
                "Inductor DCR and capacitor ESR may dominate the intended parallel loss resistor.",
                "Initial voltage and initial current change the first zero-crossing phase.",
            ],
            output_node=node,
            stage_interactions=[
                "This is the damped version of an LC tank and the time-domain counterpart of finite-Q resonance.",
                "Snubbers intentionally add this kind of damping to reduce switch-node ringing.",
            ],
            waveform_expectations=waveform_expectations,
        )
    return None


def _recognize_diode_clamped_inductor_freewheel(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    if any(component.kind in {"voltage_source", "current_source"} for component in components):
        return None
    for inductor in _two_terminal(components, "inductor"):
        node = _non_ground_node(inductor)
        if not node:
            continue
        if assumed_output_node and assumed_output_node != node:
            continue
        initial_current = _initial_condition_value(inductor.value)
        inductance = _parse_numeric_value(inductor.value)
        if (
            initial_current is None
            or inductance is None
            or inductance <= 0.0
            or initial_current <= 0.0
            or inductor.nodes[0] != node
        ):
            continue
        for diode in _two_terminal(components, "diode"):
            if len(diode.nodes) < 2 or not _is_ground(diode.nodes[0]) or _is_ground(diode.nodes[1]):
                continue
            clamp = diode.nodes[1]
            series = _resistor_between(components, clamp, node)
            if series is None and clamp != node:
                continue
            resistance = _parse_numeric_value(series.value) if series is not None else None
            equations = [
                "Freewheel interval: inductor current remains continuous through the diode path",
                "Diode clamp while conducting: V(clamp) ~= -Vf",
                "Approximate decay while diode conducts: L*dI/dt + Rfreewheel*I + Vf ~= 0",
                f"initial_current ~= {initial_current:.6g} A",
            ]
            if resistance is not None:
                equations.append(f"freewheel_resistance ~= {resistance:.6g} ohm")
                equations.append(f"freewheel_rl_tau ~= {inductance / resistance:.6g} s")
            return _reading(
                topology="diode_clamped_inductor_freewheel",
                confidence=0.84,
                summary=f"{inductor.name} releases its initial current through freewheel diode {diode.name}; the clamp node {clamp} is pulled below ground while current decays.",
                component_roles={
                    inductor.name: "stored magnetic-energy/current state that cannot stop instantly",
                    diode.name: "freewheel/clamp diode that conducts when the inductor drives the node below ground",
                    clamp: "diode-clamped return node near -Vf during conduction",
                    node: "inductor current node / switching-node remnant",
                } | ({series.name: "series resistance in the freewheel decay path"} if series is not None else {}),
                current_paths=[
                    f"Initial positive I({inductor.name}) continues from ground through {diode.name}"
                    + (f", through {series.name}," if series is not None else "")
                    + f" into {node}, then through {inductor.name} back to ground.",
                    f"{diode.name} conducts only while the inductor current forces {clamp} below ground by about a diode drop.",
                    "As stored magnetic energy is dissipated, diode current falls and the clamp releases.",
                ],
                why=[
                    "Inductor current is continuous, so opening the previous drive path does not make current vanish.",
                    "The diode supplies an alternate loop and limits the switching-node excursion.",
                    "The diode drop adds a nearly fixed opposing voltage, so the decay is not the same as a pure source-free R-L exponential.",
                ],
                states=[f"i_{inductor.name}: freewheeling inductor current"],
                equations=equations,
                regions=["diode freewheel/clamp conduction", "current decay toward zero", "diode-off residual state"],
                probes=[
                    f"Save I({inductor.name}), I({diode.name}), V({clamp}), and V({node}).",
                    f"During conduction, I({diode.name}) should closely track I({inductor.name}).",
                    f"V({clamp}) should sit below ground near a diode drop while {diode.name} conducts.",
                ],
                risks=[
                    "Real freewheel paths include diode reverse recovery, winding resistance, leakage inductance, and layout spikes.",
                    "A missing freewheel path lets the inductor create large voltage stress elsewhere.",
                    "The diode model and series resistance set the actual decay rate and clamp voltage.",
                ],
                output_node=node,
                input_node=clamp,
                stage_interactions=[
                    "Buck off-time, relay flyback, and low-side switch turn-off all use this same current-continuity rule.",
                    "A Zener, TVS, or active clamp changes the clamp voltage and therefore the current decay speed.",
                ],
                waveform_expectations=[
                    f"I({inductor.name}) should decay monotonically from about {initial_current:.6g} A toward zero.",
                    f"I({diode.name}) should conduct early and track the inductor current during the freewheel interval.",
                    f"V({clamp}) should be negative and diode-clamped while current is flowing.",
                ],
            )
    return None


def _recognize_parallel_rl_current_decay(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    if any(component.kind in {"voltage_source", "current_source"} for component in components):
        return None
    for inductor in _two_terminal(components, "inductor"):
        node = _non_ground_node(inductor)
        if not node:
            continue
        if assumed_output_node and assumed_output_node != node:
            continue
        resistor = _resistor_to_ground(components, node)
        if resistor is None:
            continue
        if _capacitor_to_ground(components, node) is not None:
            continue
        resistance = _parse_numeric_value(resistor.value)
        inductance = _parse_numeric_value(inductor.value)
        initial_current = _initial_condition_value(inductor.value)
        if (
            resistance is None
            or inductance is None
            or initial_current is None
            or resistance <= 0.0
            or inductance <= 0.0
            or abs(initial_current) <= 0.0
        ):
            continue
        tau = inductance / resistance
        direction = "decays from positive current" if initial_current >= 0.0 else "decays from negative current"
        return _reading(
            topology="parallel_rl_current_decay",
            confidence=0.86,
            summary=f"{inductor.name} releases its initial current through {resistor.name}; I({inductor.name}) {direction} with tau=L/R.",
            component_roles={
                inductor.name: "stored magnetic-energy/current state",
                resistor.name: "dissipative discharge path for inductor energy",
                node: "inductor/resistor voltage node during decay",
            },
            current_paths=[
                f"The initial current in {inductor.name} forces current through {resistor.name}.",
                "The resistor dissipates magnetic energy, so inductor current decays toward zero.",
            ],
            why=[
                "With no source, KCL makes resistor current balance inductor current.",
                "The resistor voltage opposes the inductor current and reduces stored magnetic energy.",
                "The natural response is exponential decay with tau = L/R.",
            ],
            states=[f"i_{inductor.name}: initial inductor current / magnetic energy state"],
            equations=[
                "Natural R-L response: L*dI/dt + R*I = 0",
                "Decay: I_L(t) ~= I_initial*exp(-t/tau)",
                f"rl_tau ~= {tau:.6g} s",
                f"initial_current ~= {initial_current:.6g} A",
                "final_current ~= 0 A",
            ],
            regions=["initial stored-energy discharge", "exponential current decay", "near-zero residual current"],
            probes=[
                f"Run .tran with UIC and fit I({inductor.name}); the decay tau should be about {tau:.6g} s.",
                f"At one tau after the initial-current peak, I({inductor.name}) should be about 36.8% of its initial value.",
                f"Probe V({node}) and I({resistor.name}) to verify resistor dissipation of inductor energy.",
            ],
            risks=[
                "The first saved LTspice sample can show initialization before the inductor IC is applied; fit from the early current peak.",
                "Any hidden source or clamp changes the natural response and may limit the node voltage.",
                "Real inductors add winding resistance and saturation, changing both tau and energy loss.",
            ],
            output_node=node,
            input_node=node,
            stage_interactions=[
                "Freewheel and snubber intervals in switching converters are variations of this stored-energy decay.",
                "The sign of the node voltage follows the current orientation needed to keep inductor current continuous.",
            ],
            waveform_expectations=[
                f"I({inductor.name}) should exponentially decay from about {initial_current:.6g} A toward zero.",
                "The absolute current at one tau should be about 36.8% of the initial current.",
                f"V({node}) should have polarity opposing the initial current and shrink with the same time constant.",
            ],
        )
    return None


def _recognize_voltage_controlled_switch_load_gate(
    components: list[Component],
    assumed_output_node: str = "",
    directives: list[str] | tuple[str, ...] = (),
) -> dict[str, Any] | None:
    for switch in components:
        if switch.kind != "voltage_controlled_switch" or len(switch.nodes) < 4:
            continue
        left, right, ctrl_p, ctrl_n = switch.nodes[:4]
        control_node = ""
        control_sense = ""
        if _is_ground(ctrl_n) and not _is_ground(ctrl_p):
            control_node = ctrl_p
            control_sense = "positive"
        elif _is_ground(ctrl_p) and not _is_ground(ctrl_n):
            control_node = ctrl_n
            control_sense = "negative"
        else:
            continue
        control_source = next(
            (
                item for item in _two_terminal(components, "voltage_source")
                if control_node in item.nodes[:2]
                and any(_is_ground(node) for node in item.nodes[:2])
            ),
            None,
        )
        if control_source is None:
            continue
        for output_node, input_node in ((left, right), (right, left)):
            if assumed_output_node and output_node != assumed_output_node:
                continue
            load = _resistor_to_ground(components, output_node)
            if load is None:
                continue
            input_source = next(
                (
                    item for item in _two_terminal(components, "voltage_source")
                    if input_node in item.nodes[:2]
                    and any(_is_ground(node) for node in item.nodes[:2])
                ),
                None,
            )
            if input_source is None:
                continue
            load_resistance = _parse_numeric_value(load.value)
            model_name = switch.value.split()[0] if switch.value.split() else "switch_model"
            model_params = _switch_model_params(directives, model_name)
            ron = model_params.get("ron")
            roff = model_params.get("roff")
            vt = model_params.get("vt")
            vh = model_params.get("vh")
            equations = [
                "Switch law: path resistance changes between Ron and Roff as V(ctrl+)-V(ctrl-) crosses the model threshold",
                "On state: Vout ~= Vin * Rload/(Ron + Rload)",
                "Off state: Vout ~= Vin * Rload/(Roff + Rload) when the only feedthrough is switch leakage",
                f"control_sense ~= {control_sense}",
                f"load_resistance ~= {load_resistance:.6g} ohm" if load_resistance is not None else "load_resistance ~= unknown",
            ]
            if ron is not None:
                equations.append(f"switch_ron ~= {ron:.6g} ohm")
            if roff is not None:
                equations.append(f"switch_roff ~= {roff:.6g} ohm")
            if vt is not None:
                equations.append(f"switch_vt ~= {vt:.6g} V")
            if vh is not None:
                equations.append(f"switch_vh ~= {vh:.6g} V")
            if load_resistance is not None and load_resistance > 0.0 and ron is not None and ron >= 0.0:
                equations.append(f"switch_expected_on_ratio ~= {load_resistance / (ron + load_resistance):.6g}")
            if load_resistance is not None and load_resistance > 0.0 and roff is not None and roff > 0.0:
                equations.append(f"switch_expected_off_ratio ~= {load_resistance / (roff + load_resistance):.6g}")
            if vt is not None and vh is not None:
                equations.append(f"switch_control_on_threshold_estimate ~= {vt + abs(vh):.6g} V")
                equations.append(f"switch_control_off_threshold_estimate ~= {vt - abs(vh):.6g} V")
            model_detail = ""
            if model_params:
                details = []
                if ron is not None:
                    details.append(f"Ron={ron:.6g} ohm")
                if roff is not None:
                    details.append(f"Roff={roff:.6g} ohm")
                if vt is not None:
                    details.append(f"Vt={vt:.6g} V")
                if vh is not None:
                    details.append(f"Vh={vh:.6g} V")
                model_detail = " (" + ", ".join(details) + ")"
            return _reading(
                topology="voltage_controlled_switch_load_gate",
                confidence=0.82,
                summary=f"{switch.name} connects input node {input_node} to load node {output_node} when control node {control_node} drives its {model_name} model on{model_detail}; {load.name} pulls the output toward ground when off.",
                component_roles={
                    switch.name: "LTspice voltage-controlled switch between input and load",
                    input_source.name: "input source feeding the switched path",
                    control_source.name: "control source that opens and closes the switch",
                    load.name: "load/pull-down resistor defining the off-state output",
                    input_node: "switched input node",
                    output_node: "switch output/load node",
                    control_node: "switch control node",
                },
                current_paths=[
                    f"Switch on: current flows from {input_node} through {switch.name} into {load.name}.",
                    f"Switch off: {switch.name} is high resistance, so {load.name} pulls {output_node} close to ground.",
                    f"The control voltage at {control_node} selects the on/off resistance in the LTspice switch model.",
                ],
                why=[
                    "An LTspice S element is a four-terminal voltage-controlled resistor/switch.",
                    "The first two nodes are the switched conduction path; the next two nodes define the control voltage.",
                    "The .model SW parameters set Ron, Roff, threshold, and optional hysteresis; the netlist connectivity still tells which path opens and closes.",
                ],
                states=[],
                equations=equations,
                regions=["control below threshold/off", "control above threshold/on", "threshold/hysteresis transition"],
                probes=[
                    f"Save V({control_node}), V({input_node}), and V({output_node}) to verify output follows input only in the on interval.",
                    f"Save I({switch.name}) or I({load.name}) to see switched load current pulses.",
                ],
                risks=[
                    "The threshold and hysteresis are in the .model directive, so waveform validation should confirm the actual switching levels.",
                    "Large Roff still allows tiny leakage; small Ron forms a divider with the load.",
                    "Abrupt ideal switching can cause timestep stress unless edge rates and parasitics are realistic.",
                ],
                output_node=output_node,
                input_node=input_node,
                stage_interactions=[
                    "The switch turns a continuous source into a gated load waveform.",
                    "Downstream capacitance would add hold, droop, or charge-injection behavior not present in the resistive load case.",
                ],
                waveform_expectations=[
                    f"When V({control_node}) is high/on, V({output_node}) should closely follow V({input_node}).",
                    f"When V({control_node}) is low/off, V({output_node}) should be much closer to ground than V({input_node}).",
                    f"I({switch.name}) and I({load.name}) should be large mainly in the on interval.",
                ],
            )
    return None


def _recognize_switch_sample_and_hold(
    components: list[Component],
    assumed_output_node: str = "",
    directives: list[str] | tuple[str, ...] = (),
) -> dict[str, Any] | None:
    for switch in components:
        if switch.kind != "voltage_controlled_switch" or len(switch.nodes) < 4:
            continue
        left, right, ctrl_p, ctrl_n = switch.nodes[:4]
        control_node = ""
        if _is_ground(ctrl_n) and not _is_ground(ctrl_p):
            control_node = ctrl_p
        elif _is_ground(ctrl_p) and not _is_ground(ctrl_n):
            control_node = ctrl_n
        else:
            continue
        control_source = next(
            (
                item for item in _two_terminal(components, "voltage_source")
                if control_node in item.nodes[:2]
                and any(_is_ground(node) for node in item.nodes[:2])
            ),
            None,
        )
        if control_source is None:
            continue
        for hold_node, input_node in ((left, right), (right, left)):
            if assumed_output_node and hold_node != assumed_output_node:
                continue
            hold_cap = _capacitor_to_ground(components, hold_node)
            if hold_cap is None:
                continue
            input_source = next(
                (
                    item for item in _two_terminal(components, "voltage_source")
                    if input_node in item.nodes[:2]
                    and any(_is_ground(node) for node in item.nodes[:2])
                ),
                None,
            )
            if input_source is None:
                continue
            leak = _resistor_to_ground(components, hold_node)
            capacitance = _parse_numeric_value(hold_cap.value)
            leak_resistance = _parse_numeric_value(leak.value) if leak is not None else None
            model_name = switch.value.split()[0] if switch.value.split() else "switch_model"
            model_params = _switch_model_params(directives, model_name)
            ron = model_params.get("ron")
            roff = model_params.get("roff")
            vt = model_params.get("vt")
            vh = model_params.get("vh")
            equations = [
                "Sample phase: switch on, hold capacitor charges toward Vin through Ron",
                "Hold phase: switch off, capacitor voltage is the state variable and changes mainly by leakage/load current",
                f"hold_capacitance ~= {capacitance:.6g} F" if capacitance is not None else "hold_capacitance ~= unknown",
            ]
            if ron is not None:
                equations.append(f"switch_ron ~= {ron:.6g} ohm")
            if roff is not None:
                equations.append(f"switch_roff ~= {roff:.6g} ohm")
            if vt is not None:
                equations.append(f"switch_vt ~= {vt:.6g} V")
            if vh is not None:
                equations.append(f"switch_vh ~= {vh:.6g} V")
            if capacitance is not None and capacitance > 0.0 and ron is not None and ron >= 0.0:
                equations.append(f"sample_acquisition_tau ~= {ron * capacitance:.6g} s")
            if capacitance is not None and capacitance > 0.0 and leak_resistance is not None and leak_resistance > 0.0:
                equations.append(f"hold_leak_tau ~= {leak_resistance * capacitance:.6g} s")
                equations.append(f"leak_resistance ~= {leak_resistance:.6g} ohm")
            if vt is not None and vh is not None:
                equations.append(f"switch_control_on_threshold_estimate ~= {vt + abs(vh):.6g} V")
                equations.append(f"switch_control_off_threshold_estimate ~= {vt - abs(vh):.6g} V")
            model_detail = ""
            if model_params:
                details = []
                if ron is not None:
                    details.append(f"Ron={ron:.6g} ohm")
                if roff is not None:
                    details.append(f"Roff={roff:.6g} ohm")
                if vt is not None:
                    details.append(f"Vt={vt:.6g} V")
                if vh is not None:
                    details.append(f"Vh={vh:.6g} V")
                model_detail = " (" + ", ".join(details) + ")"
            roles = {
                switch.name: "sampling switch between input and hold capacitor",
                input_source.name: "analog input source to be sampled",
                control_source.name: "sample/hold control source",
                hold_cap.name: "hold capacitor storing the sampled voltage",
                input_node: "sampled analog input node",
                hold_node: "sample-and-hold output / capacitor state node",
                control_node: "sample-control node",
            }
            if leak is not None:
                roles[leak.name] = "leak/load path causing slow hold droop"
            return _reading(
                topology="switch_sample_and_hold",
                confidence=0.84,
                summary=f"{switch.name} samples input node {input_node} onto {hold_cap.name} at {hold_node} when control node {control_node} turns {model_name} on{model_detail}; when off, the capacitor holds the sampled voltage.",
                component_roles=roles,
                current_paths=[
                    f"Sample/on: current flows from {input_node} through {switch.name} into {hold_cap.name} until V({hold_node}) approaches V({input_node}).",
                    f"Hold/off: {switch.name} becomes high resistance, so {hold_cap.name} preserves V({hold_node}).",
                    f"Leakage/load current through {leak.name} slowly changes the held voltage." if leak is not None else "With no explicit load, only switch leakage and simulator/device parasitics change the held voltage.",
                ],
                why=[
                    "The capacitor voltage is a state variable, so once isolated it cannot change abruptly.",
                    "Ron and capacitance set acquisition speed during the sample window.",
                    "Roff, leakage, and any load set hold droop while the switch is off.",
                    "This is different from a resistive switch load gate because the output has memory.",
                ],
                states=[f"v_{hold_cap.name}: sampled/held capacitor voltage"],
                equations=equations,
                regions=["sample/acquire interval", "hold/isolate interval", "leakage droop interval"],
                probes=[
                    f"Save V({input_node}), V({hold_node}), V({control_node}), and I({hold_cap.name}).",
                    f"During sample, V({hold_node}) should move toward V({input_node}) with tau set by Ron*C.",
                    f"During hold, V({hold_node}) should change much more slowly than V({input_node}).",
                ],
                risks=[
                    "Too short a sample window leaves acquisition error on the hold capacitor.",
                    "Leakage, load current, dielectric absorption, and switch charge injection create droop or pedestal error.",
                    "The switch threshold and hysteresis are in the .model directive, so RAW data should confirm sample/hold timing.",
                ],
                output_node=hold_node,
                input_node=input_node,
                stage_interactions=[
                    "A downstream ADC or comparator reads the capacitor state rather than the instantaneous input.",
                    "The control clock, Ron*C acquisition time, and load/leakage determine usable sampling accuracy.",
                ],
                waveform_expectations=[
                    f"During high/on control, V({hold_node}) should move toward and closely track V({input_node}).",
                    f"During low/off control, V({hold_node}) should be nearly flat compared with the changing V({input_node}).",
                    f"I({hold_cap.name}) should pulse mainly during acquisition and fall during hold.",
                ],
            )
    return None


def _recognize_current_controlled_switch_load_gate(
    components: list[Component],
    assumed_output_node: str = "",
    directives: list[str] | tuple[str, ...] = (),
) -> dict[str, Any] | None:
    voltage_sources_by_name = {
        component.name.lower(): component
        for component in _two_terminal(components, "voltage_source")
    }
    for switch in components:
        if switch.kind != "current_controlled_switch" or len(switch.nodes) < 2:
            continue
        tokens = switch.value.split()
        if len(tokens) < 2:
            continue
        control_source_name, model_name = tokens[:2]
        sense_source = voltage_sources_by_name.get(control_source_name.lower())
        if sense_source is None or len(sense_source.nodes) < 2:
            continue
        sense_p, sense_n = sense_source.nodes[:2]
        sense_node = ""
        control_sense = ""
        if _is_ground(sense_n) and not _is_ground(sense_p):
            sense_node = sense_p
            control_sense = "positive"
        elif _is_ground(sense_p) and not _is_ground(sense_n):
            sense_node = sense_n
            control_sense = "negative"
        else:
            continue
        control_resistor = next(
            (
                resistor for resistor in _two_terminal(components, "resistor")
                if sense_node in resistor.nodes[:2]
                and (drive_node := _other_node(resistor, sense_node)) is not None
                and not _is_ground(drive_node)
            ),
            None,
        )
        if control_resistor is None:
            continue
        control_node = _other_node(control_resistor, sense_node)
        if control_node is None or _is_ground(control_node):
            continue
        control_source = next(
            (
                item for item in _two_terminal(components, "voltage_source")
                if item.name != sense_source.name
                and control_node in item.nodes[:2]
                and any(_is_ground(node) for node in item.nodes[:2])
            ),
            None,
        )
        if control_source is None:
            continue
        left, right = switch.nodes[:2]
        for output_node, input_node in ((left, right), (right, left)):
            if assumed_output_node and output_node != assumed_output_node:
                continue
            load = _resistor_to_ground(components, output_node)
            if load is None:
                continue
            input_source = next(
                (
                    item for item in _two_terminal(components, "voltage_source")
                    if input_node in item.nodes[:2]
                    and any(_is_ground(node) for node in item.nodes[:2])
                ),
                None,
            )
            if input_source is None:
                continue
            load_resistance = _parse_numeric_value(load.value)
            control_resistance = _parse_numeric_value(control_resistor.value)
            model_params = _switch_model_params(directives, model_name, model_kind="csw")
            ron = model_params.get("ron")
            roff = model_params.get("roff")
            it = model_params.get("it")
            ih = model_params.get("ih")
            equations = [
                "Current-controlled switch law: path resistance changes between Ron and Roff as I(Vsense) crosses the CSW model threshold",
                "On state: Vout ~= Vin * Rload/(Ron + Rload)",
                "Off state: Vout ~= Vin * Rload/(Roff + Rload) when the only feedthrough is switch leakage",
                f"control_current_sense ~= {control_sense}",
                f"load_resistance ~= {load_resistance:.6g} ohm" if load_resistance is not None else "load_resistance ~= unknown",
                f"control_resistance ~= {control_resistance:.6g} ohm" if control_resistance is not None else "control_resistance ~= unknown",
            ]
            if ron is not None:
                equations.append(f"current_switch_ron ~= {ron:.6g} ohm")
            if roff is not None:
                equations.append(f"current_switch_roff ~= {roff:.6g} ohm")
            if it is not None:
                equations.append(f"current_switch_it ~= {it:.6g} A")
            if ih is not None:
                equations.append(f"current_switch_ih ~= {ih:.6g} A")
            if load_resistance is not None and load_resistance > 0.0 and ron is not None and ron >= 0.0:
                equations.append(f"current_switch_expected_on_ratio ~= {load_resistance / (ron + load_resistance):.6g}")
            if load_resistance is not None and load_resistance > 0.0 and roff is not None and roff > 0.0:
                equations.append(f"current_switch_expected_off_ratio ~= {load_resistance / (roff + load_resistance):.6g}")
            if it is not None and ih is not None:
                equations.append(f"current_switch_on_threshold_estimate ~= {it + abs(ih):.6g} A")
                equations.append(f"current_switch_off_threshold_estimate ~= {it - abs(ih):.6g} A")
            model_detail = ""
            if model_params:
                details = []
                if ron is not None:
                    details.append(f"Ron={ron:.6g} ohm")
                if roff is not None:
                    details.append(f"Roff={roff:.6g} ohm")
                if it is not None:
                    details.append(f"It={it:.6g} A")
                if ih is not None:
                    details.append(f"Ih={ih:.6g} A")
                model_detail = " (" + ", ".join(details) + ")"
            return _reading(
                topology="current_controlled_switch_load_gate",
                confidence=0.82,
                summary=f"{switch.name} connects input node {input_node} to load node {output_node} when current through {sense_source.name} drives its {model_name} model on{model_detail}; {load.name} pulls the output toward ground when off.",
                component_roles={
                    switch.name: "LTspice current-controlled switch between input and load",
                    input_source.name: "input source feeding the switched path",
                    sense_source.name: "zero-volt sensing source whose branch current controls the switch",
                    control_source.name: "control drive source that creates the sensed current",
                    control_resistor.name: "control resistor converting drive voltage into switch-control current",
                    load.name: "load/pull-down resistor defining the off-state output",
                    input_node: "switched input node",
                    output_node: "switch output/load node",
                    control_node: "control-drive voltage node",
                },
                current_paths=[
                    f"Control path: V({control_node}) drives current through {control_resistor.name} and {sense_source.name}.",
                    f"Switch on: current flows from {input_node} through {switch.name} into {load.name}.",
                    f"Switch off: {switch.name} is high resistance, so {load.name} pulls {output_node} close to ground.",
                ],
                why=[
                    "An LTspice W element is a current-controlled resistor/switch.",
                    "The first two nodes are the switched conduction path; the value names a voltage source whose branch current controls the switch.",
                    "The .model CSW parameters set Ron, Roff, current threshold, and optional current hysteresis.",
                ],
                states=[],
                equations=equations,
                regions=["control current below threshold/off", "control current above threshold/on", "current-threshold/hysteresis transition"],
                probes=[
                    f"Save I({sense_source.name}), V({input_node}), and V({output_node}) to verify output follows input only when sensed current is high.",
                    f"Save V({control_node}) to confirm the control resistor is creating the expected I({sense_source.name}).",
                    f"Save I({switch.name}) or I({load.name}) to see switched load current pulses.",
                ],
                risks=[
                    "The controlling current sign follows the named voltage-source pin order, so reversed sensing flips the decision.",
                    "The current threshold and hysteresis are in the .model CSW directive and should be checked against RAW data.",
                    "Large Roff still allows tiny leakage; small Ron forms a divider with the load.",
                ],
                output_node=output_node,
                input_node=input_node,
                stage_interactions=[
                    "The W switch turns a sensed current decision into a gated load waveform.",
                    "A real current detector or comparator would add delay and finite impedance beyond this ideal switch.",
                ],
                waveform_expectations=[
                    f"When I({sense_source.name}) is high/on, V({output_node}) should closely follow V({input_node}).",
                    f"When I({sense_source.name}) is low/off, V({output_node}) should be much closer to ground than V({input_node}).",
                    f"I({switch.name}) and I({load.name}) should be large mainly in the on interval.",
                ],
            )
    return None


def _recognize_sallen_key_lowpass(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        out = amp.nodes[0]
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        if minus != out:
            continue
        if assumed_output_node and out != assumed_output_node:
            continue
        c2 = _capacitor_to_ground(components, plus)
        if c2 is None:
            continue
        for r2 in _two_terminal(components, "resistor"):
            if plus not in r2.nodes[:2]:
                continue
            mid = _other_node(r2, plus)
            if mid is None or _is_ground(mid) or mid == vin:
                continue
            r1 = _resistor_between(components, vin, mid)
            c1 = _capacitor_between(components, mid, out)
            if r1 is None or c1 is None:
                continue
            r1_v = _parse_numeric_value(r1.value)
            r2_v = _parse_numeric_value(r2.value)
            c1_v = _parse_numeric_value(c1.value)
            c2_v = _parse_numeric_value(c2.value)
            f0 = None
            if r1_v and r2_v and c1_v and c2_v and r1_v * r2_v * c1_v * c2_v > 0:
                f0 = 1.0 / (2.0 * math.pi * math.sqrt(r1_v * r2_v * c1_v * c2_v))
            equations = [
                "Unity-gain Sallen-Key low-pass: op-amp buffers the second RC node.",
                "Natural frequency: f0 ~= 1/(2*pi*sqrt(R1*R2*C1*C2))",
            ]
            if f0 is not None:
                equations.append(f"detected_f0 ~= {f0:.6g} Hz")
            return _reading(
                topology="sallen_key_lowpass",
                confidence=0.87,
                summary=f"{r1.name}/{r2.name} with {c1.name}/{c2.name} and follower {amp.name} form a second-order Sallen-Key low-pass; {out} is the buffered output.",
                component_roles={
                    r1.name: "first input/filter series resistor from source into the filter network",
                    r2.name: "second series resistor feeding the op-amp follower input",
                    c1.name: "feedback capacitor from buffered output to the intermediate RC node",
                    c2.name: "shunt capacitor from follower input/output sense node to ground",
                    amp.name: "unity-gain buffer isolating the filter output from load",
                    mid: "intermediate RC node with positive-feedback capacitor connection",
                    plus: "second filter node and op-amp non-inverting input",
                    out: "buffered second-order low-pass output",
                },
                current_paths=[
                    f"Low-frequency signal passes through {r1.name} and {r2.name} into the follower input {plus}.",
                    f"At high frequency, {c2.name} shunts the follower input and {c1.name} feeds output motion back to the intermediate node, producing a second-order rolloff.",
                    f"The follower output {out} drives load without directly loading the RC ladder.",
                ],
                why=[
                    "This is not two isolated RC sections: the op-amp follower and feedback capacitor set the damping/Q of a second-order pole pair.",
                    "The buffer keeps the output low impedance while the RC network defines the frequency response.",
                    "Experience rule: a capacitor from op-amp output back into the RC ladder is part of the Sallen-Key feedback path.",
                ],
                states=[f"v_{mid}: intermediate capacitor/feedback node", f"v_{plus}: follower-input capacitor node"],
                equations=equations,
                regions=["low-frequency passband", "second-order corner/Q region", "high-frequency -40 dB/dec rolloff"],
                probes=[
                    f"Run .ac and verify V({out}) has low-pass response with about second-order high-frequency rolloff.",
                    f"Probe V({mid}) and V({plus}) to see the two energy-storage states.",
                ],
                risks=[
                    "Op-amp bandwidth and output drive can change Q or cause peaking/instability.",
                    "Component tolerance shifts f0 and damping.",
                    "Loading the RC nodes directly breaks the intended Sallen-Key response.",
                ],
                output_node=out,
                input_node=vin,
                stage_interactions=[
                    "The op-amp is part of the filter loop; replacing it with an ideal wire changes damping and load isolation.",
                    "A following load should be driven by the buffer output, not by the internal RC nodes.",
                ],
            )
    return None


def _recognize_rc_lowpass_non_inverting_amp(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        out = assumed_output_node or amp.nodes[0]
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        rf = _resistor_between(components, out, minus)
        rg = _resistor_to_ground(components, minus)
        filt_r = _resistor_between(components, vin, plus)
        filt_c = _capacitor_to_ground(components, plus)
        if not (rf and rg and filt_r and filt_c):
            continue
        rf_v = _parse_numeric_value(rf.value)
        rg_v = _parse_numeric_value(rg.value)
        r_v = _parse_numeric_value(filt_r.value)
        c_v = _parse_numeric_value(filt_c.value)
        gain = 1.0 + rf_v / rg_v if rf_v and rg_v else None
        tau = r_v * c_v if r_v and c_v else None
        fc = 1.0 / (2.0 * math.pi * tau) if tau and tau > 0 else None
        equations = [
            "Filter stage: H1(s) = 1 / (1 + s*R*C)",
            "Amplifier stage: Vout ~= Vfilter * (1 + Rf/Rg)",
            "Overall: Vout/Vin ~= (1 + Rf/Rg) / (1 + s*R*C)",
        ]
        if fc is not None:
            equations.append(f"filter_fc ~= {fc:.6g} Hz")
        if gain is not None:
            equations.append(f"closed_loop_gain ~= {gain:.6g}")
        return _reading(
            topology="rc_lowpass_non_inverting_amp",
            confidence=0.91,
            summary=f"{filt_r.name}/{filt_c.name} first low-pass filter {vin} at node {plus}; {amp.name} then buffers/amplifies it to {out}.",
            component_roles={
                filt_r.name: "filter series resistor",
                filt_c.name: "filter shunt capacitor and first-stage voltage state",
                amp.name: "high-gain element closed by negative feedback",
                rf.name: "upper feedback resistor setting non-inverting gain",
                rg.name: "lower feedback resistor setting non-inverting gain",
                plus: "interstage filtered node and op-amp non-inverting input",
                out: "final amplified output node",
            },
            current_paths=[
                f"Input changes charge/discharge {filt_c.name} through {filt_r.name}, creating a filtered interstage voltage at {plus}.",
                f"Feedback current flows {out} -> {rf.name} -> {minus} -> {rg.name} -> ground, forcing V({minus}) ~= V({plus}).",
            ],
            why=[
                "The first stage removes fast input content because the capacitor impedance falls with frequency.",
                "The second stage has high input impedance, so it should not heavily load the RC pole.",
                "Negative feedback makes the final output a resistor-scaled copy of the filtered node.",
            ],
            states=[f"v_{plus}: RC filter capacitor voltage"],
            equations=equations,
            regions=["first-order filtering before the amplifier", "linear op-amp feedback if not saturated"],
            probes=[
                f"Run .ac and compare V({plus}) to V({out}); V({out}) should equal filtered V({plus}) times closed-loop gain.",
                f"Run .op and verify V({minus}) ~= V({plus}).",
            ],
            risks=[
                "If the amplifier input bias/load is not high impedance, it shifts the RC pole.",
                "A real op amp adds bandwidth, slew-rate, noise, common-mode, and rail limits.",
            ],
            output_node=out,
            input_node=vin,
            stage_interactions=[
                "The filter output is the amplifier input, so final behavior is a cascade, not a standalone RC response.",
                "The op-amp input impedance is an assumption that protects the RC pole from loading.",
            ],
        )
    return None


def _recognize_loaded_rc_lowpass(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for out in _output_candidates(components, assumed_output_node):
        series_r = _resistor_between(components, vin, out)
        cap = _capacitor_to_ground(components, out)
        load = _resistor_to_ground(components, out)
        if not (series_r and cap and load):
            continue
        r_s = _parse_numeric_value(series_r.value)
        r_l = _parse_numeric_value(load.value)
        c_v = _parse_numeric_value(cap.value)
        dc_gain = r_l / (r_s + r_l) if r_s and r_l and r_s + r_l else None
        r_th = (r_s * r_l) / (r_s + r_l) if r_s and r_l and r_s + r_l else None
        loaded_tau = r_th * c_v if r_th and c_v else None
        fc = 1.0 / (2.0 * math.pi * r_th * c_v) if r_th and c_v and r_th * c_v > 0 else None
        equations = [
            "DC gain: Vout/Vin = Rload / (Rseries + Rload)",
            "AC pole uses Thevenin resistance seen by C: Rth = Rseries || Rload",
            "Loaded pole: fc = 1 / (2*pi*Rth*C)",
        ]
        if dc_gain is not None:
            equations.append(f"dc_gain ~= {dc_gain:.6g}")
        if loaded_tau is not None:
            equations.append(f"loaded_tau ~= {loaded_tau:.6g} s")
        if fc is not None:
            equations.append(f"loaded_fc ~= {fc:.6g} Hz")
        return _reading(
            topology="loaded_rc_lowpass",
            confidence=0.9,
            summary=f"{series_r.name}, {load.name}, and {cap.name} are a loaded low-pass: the output node {out} is both a divider tap and a capacitor node.",
            component_roles={
                series_r.name: "source/series resistor",
                load.name: "load or lower divider resistor that sets DC gain",
                cap.name: "shunt capacitor that adds a frequency-dependent pole",
                out: "loaded filtered output node",
            },
            current_paths=[
                f"At DC, current flows {vin} -> {series_r.name} -> {out} -> {load.name} -> ground.",
                f"At high frequency, additional current flows through {cap.name}, pulling {out} toward AC ground.",
            ],
            why=[
                "This is not a pure unloaded RC filter: the load resistor changes both the DC gain and the pole.",
                "The capacitor sees the Thevenin resistance of the divider, so the time constant is (Rseries || Rload)*C.",
            ],
            states=[f"v_{out}: loaded capacitor/output voltage"],
            equations=equations,
            regions=["DC divider behavior", "first-order low-pass behavior around the loaded pole"],
            probes=[f"Run .op for divider DC gain and .ac for loaded pole at V({out})."],
            risks=["If a following stage has finite input resistance, include it in Rload.", "Calling this an unloaded RC low-pass overestimates DC gain and misplaces the pole."],
            output_node=out,
            input_node=vin,
            stage_interactions=[
                "The load is part of the filter, not an external afterthought.",
                "The selected output node matters: measuring before the load/capacitor would describe a different function.",
            ],
        )
    return None


def _recognize_voltage_divider(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for out in _output_candidates(components, assumed_output_node):
        top = _resistor_between(components, vin, out)
        bottom = _resistor_to_ground(components, out)
        if top and bottom:
            rt = _parse_numeric_value(top.value)
            rb = _parse_numeric_value(bottom.value)
            ratio = rb / (rt + rb) if rt and rb and (rt + rb) else None
            equations = ["Vout = Vin * Rbottom / (Rtop + Rbottom)"]
            if ratio is not None:
                equations.append(f"Detected ratio ~= {ratio:.6g}")
            return _reading(
                topology="voltage_divider",
                confidence=0.92,
                summary=f"{top.name} and {bottom.name} form a resistive divider from {vin} to ground; {out} is the tap.",
                component_roles={
                    top.name: "upper resistor: converts input voltage into divider current",
                    bottom.name: "lower resistor: sets tap voltage and output stiffness",
                    out: "output tap",
                },
                current_paths=[
                    f"DC current flows {vin} -> {top.name} -> {out} -> {bottom.name} -> ground.",
                ],
                why=[
                    "The same current flows through both series resistors, so the voltage drop splits in proportion to resistance.",
                    "The output is valid only when the load current is small relative to the divider current.",
                ],
                states=[],
                equations=equations,
                regions=["linear resistive DC operation"],
                probes=[f"Run .op and verify V({out}) against the divider equation."],
                risks=["Load resistance in parallel with the lower resistor changes the ratio.", "High resistor values increase noise and ADC sampling error."],
                output_node=out,
                input_node=vin,
        )
    return None


def _recognize_pwm_rc_lowpass_smoother(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if len(source.nodes) < 2 or not any(_is_ground(node) for node in source.nodes[:2]):
            continue
        pulse = _parse_pulse_params(source.value)
        if not pulse:
            continue
        vin = source.nodes[0] if _is_ground(source.nodes[1]) else source.nodes[1]
        for out in _output_candidates(components, assumed_output_node):
            resistor = _resistor_between(components, vin, out)
            capacitor = _capacitor_to_ground(components, out)
            if resistor is None or capacitor is None:
                continue
            r = _parse_numeric_value(resistor.value)
            c = _parse_numeric_value(capacitor.value)
            tau = r * c if r and c else None
            if tau is None or tau <= 0.0:
                continue
            period = pulse["period"]
            if period <= 0.0 or tau / period < 5.0:
                continue
            duty = pulse["duty"]
            average = pulse["average"]
            source_pp = abs(pulse["high"] - pulse["low"])
            ripple_estimate = source_pp * duty * (1.0 - duty) * period / tau
            equations = [
                "PWM RC smoothing: output follows the pulse average when tau >> period",
                "Duty fraction: D = Ton / Tperiod",
                "Average input: Vavg ~= Vlow + D*(Vhigh - Vlow)",
                f"rc_tau ~= {tau:.6g} s",
                f"pwm_period ~= {period:.6g} s",
                f"pwm_on_time ~= {pulse['on_time']:.6g} s",
                f"pwm_duty_fraction ~= {duty:.6g}",
                f"pwm_average_voltage ~= {average:.6g} V",
                f"pwm_tau_to_period_ratio ~= {tau / period:.6g}",
                f"estimated_pwm_ripple_pp ~= {ripple_estimate:.6g} V",
            ]
            return _reading(
                topology="pwm_rc_lowpass_smoother",
                confidence=0.9,
                summary=f"{source.name} drives {resistor.name}-{capacitor.name} as a PWM RC smoother; V({out}) should settle near the duty-weighted average {average:.6g} V.",
                component_roles={
                    source.name: "LTspice PULSE/PWM source defining high, low, on-time, and period",
                    resistor.name: "series resistance limiting PWM charge/discharge current",
                    capacitor.name: "smoothing capacitor storing the pulse-average voltage",
                    vin: "PWM input node",
                    out: "smoothed analog output / capacitor state node",
                },
                current_paths=[
                    f"During each high pulse, current flows through {resistor.name} into {capacitor.name}.",
                    f"During each low interval, {capacitor.name} discharges back through {resistor.name}.",
                    "When tau is much longer than the PWM period, individual pulses average into a slow analog level.",
                ],
                why=[
                    "The capacitor voltage changes only a little within one PWM period when tau >> period.",
                    "The long-term DC value is the pulse duty-weighted average, not the high or low level alone.",
                    "Residual ripple is set by source swing, duty, period, and tau.",
                ],
                states=[f"v_{out}: smoothed PWM capacitor voltage"],
                equations=equations,
                regions=["startup toward PWM average", "steady PWM ripple around average", "duty-change transient"],
                probes=[
                    f"Run .tran for several tau and average V({out}) over many PWM periods.",
                    f"Measure ripple on V({out}) and compare it with the PWM period/tau ratio.",
                ],
                risks=[
                    "If tau is not much larger than the PWM period, ripple is large and the output is not a clean average.",
                    "Loads in parallel with the capacitor change both average and ripple.",
                    "Startup can be slow because the same large tau that suppresses ripple also slows duty changes.",
                ],
                output_node=out,
                input_node=vin,
                waveform_expectations=[
                    f"V({out}) should settle near the duty-weighted average {average:.6g} V.",
                    "The residual V(out) ripple should be much smaller than the PWM source swing.",
                    f"The measured high-state fraction of V({vin}) should be about {duty:.6g}.",
                ],
            )
    return None


def _recognize_pulse_rc_lowpass_edge_slew(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if len(source.nodes) < 2 or not any(_is_ground(node) for node in source.nodes[:2]):
            continue
        pulse = _parse_pulse_params(source.value)
        if not pulse or pulse["delay"] <= 0.0:
            continue
        vin = source.nodes[0] if _is_ground(source.nodes[1]) else source.nodes[1]
        for out in _output_candidates(components, assumed_output_node):
            resistor = _resistor_between(components, vin, out)
            capacitor = _capacitor_to_ground(components, out)
            if resistor is None or capacitor is None:
                continue
            r = _parse_numeric_value(resistor.value)
            c = _parse_numeric_value(capacitor.value)
            tau = r * c if r and c else None
            if tau is None or tau <= 0.0:
                continue
            off_time = max(0.0, pulse["period"] - pulse["on_time"])
            shortest_dwell = min(pulse["on_time"], off_time) if off_time > 0.0 else pulse["on_time"]
            if shortest_dwell <= 0.0 or tau / shortest_dwell > 0.35:
                continue
            delta_v = pulse["high"] - pulse["low"]
            equations = [
                "PULSE through RC low-pass with short tau: output is a first-order edge-slewed version of the pulse",
                "First PULSE edge slews toward the pulsed level; return edge slews back toward the initial level",
                "At one tau after an edge, the output should have moved about 63.2% toward the new level",
                f"rc_tau ~= {tau:.6g} s",
                f"pulse_period ~= {pulse['period']:.6g} s",
                f"pulse_on_time ~= {pulse['on_time']:.6g} s",
                f"pulse_lowpass_low_level ~= {pulse['low']:.6g} V",
                f"pulse_lowpass_high_level ~= {pulse['high']:.6g} V",
                f"pulse_edge_delta_voltage ~= {delta_v:.6g} V",
                f"pulse_tau_to_shortest_dwell ~= {tau / shortest_dwell:.6g}",
            ]
            if delta_v < 0.0:
                equations.append("negative-going PULSE: the first edge slews downward toward the pulsed level, then returns upward")
            return _reading(
                topology="pulse_rc_lowpass_edge_slew",
                confidence=0.9,
                summary=f"{source.name} drives {resistor.name}-{capacitor.name} as a first-order PULSE edge shaper; V({out}) should round the pulse edges and settle near each level.",
                component_roles={
                    source.name: "LTspice PULSE source defining high, low, on-time, and period",
                    resistor.name: "series resistance limiting capacitor charge/discharge current",
                    capacitor.name: "capacitor state that slews toward each pulse level",
                    vin: "pulse input node",
                    out: "edge-slewed low-pass output / capacitor state node",
                },
                current_paths=[
                    f"At the rising edge, current flows through {resistor.name} into {capacitor.name}.",
                    f"At the falling edge, {capacitor.name} discharges back through {resistor.name}.",
                    "Because tau is shorter than the dwell times, each edge is rounded but each plateau nearly settles.",
                ],
                why=[
                    "The capacitor voltage cannot jump, so the pulse edges become exponential transitions.",
                    "Unlike PWM smoothing, the output is not an average when tau is much shorter than the period.",
                    "The one-tau point is a direct falsifiable signature of first-order low-pass behavior.",
                ],
                states=[f"v_{out}: capacitor voltage slewing between pulse levels"],
                equations=equations,
                regions=["rising-edge charge", "high-level settling", "falling-edge discharge", "low-level settling"],
                probes=[
                    f"Run .tran and measure V({out}) one tau after the rising and falling edges.",
                    f"Check that V({out}) reaches the high and low plateaus before the next edge.",
                ],
                risks=[
                    "If tau is too long relative to pulse width, the circuit becomes a PWM averager rather than an edge shaper.",
                    "A load in parallel with the capacitor changes the final plateau and effective tau.",
                    "Finite source rise/fall time slightly shifts the apparent one-tau sample.",
                ],
                output_node=out,
                input_node=vin,
                waveform_expectations=[
                    f"V({out}) should move about 63.2% of the edge by one tau after each transition.",
                    f"V({out}) should settle near {pulse['high']:.6g} V during the high dwell and near {pulse['low']:.6g} V during the low dwell.",
                ],
            )
    return None


def _recognize_pwl_ramp_rc_lowpass(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if len(source.nodes) < 2 or not any(_is_ground(node) for node in source.nodes[:2]):
            continue
        points = _parse_pwl_points(source.value)
        segment = _primary_pwl_linear_segment(points)
        if segment is None:
            continue
        t0, v0, t1, v1, slope = segment
        vin = source.nodes[0] if _is_ground(source.nodes[1]) else source.nodes[1]
        for out in _output_candidates(components, assumed_output_node):
            resistor = _resistor_between(components, vin, out)
            capacitor = _capacitor_to_ground(components, out)
            if resistor is None or capacitor is None:
                continue
            r = _parse_numeric_value(resistor.value)
            c = _parse_numeric_value(capacitor.value)
            tau = r * c if r and c else None
            if tau is None or tau <= 0.0:
                continue
            lag = slope * tau
            equations = [
                "PWL ramp through first-order low-pass: dVout/dt approaches dVin/dt after startup",
                "For a constant-slope ramp, Vout ~= Vin - slope*tau",
                f"rc_tau ~= {tau:.6g} s",
                f"pwl_ramp_slope ~= {slope:.6g} V/s",
                f"pwl_ramp_lag_voltage ~= {lag:.6g} V",
                f"pwl_segment_start ~= {t0:.6g} s at {v0:.6g} V",
                f"pwl_segment_end ~= {t1:.6g} s at {v1:.6g} V",
            ]
            return _reading(
                topology="pwl_ramp_rc_lowpass",
                confidence=0.91,
                summary=f"{source.name} applies a linear PWL ramp through {resistor.name}; {capacitor.name} makes V({out}) follow with an RC lag of about {lag:.6g} V.",
                component_roles={
                    source.name: "LTspice PWL source defining the input ramp segment",
                    resistor.name: "series resistance converting the input-output error into capacitor current",
                    capacitor.name: "state capacitor whose voltage follows the ramp with first-order lag",
                    vin: "PWL ramp input node",
                    out: "lagging low-pass output / capacitor state node",
                },
                current_paths=[
                    f"During the PWL ramp, {resistor.name} carries current proportional to V({vin}) - V({out}).",
                    f"{capacitor.name} charges so that its slope approaches the input ramp slope.",
                ],
                why=[
                    "The capacitor cannot jump to the ramp input, so early response is exponential toward the moving target.",
                    "Once the transient term decays, the particular solution is a ramp with nearly the same slope but delayed by one RC time constant.",
                    "In voltage terms, the steady ramp error is approximately slope*tau.",
                ],
                states=[f"v_{out}: PWL-driven capacitor voltage"],
                equations=equations,
                regions=["startup curvature", "steady ramp tracking with RC lag", "post-ramp settling if the PWL segment ends"],
                probes=[
                    f"Run .tran and fit V({vin}) and V({out}) over the ramp segment.",
                    f"Check that the steady ramp lag V({vin})-V({out}) approaches {lag:.6g} V.",
                ],
                risks=[
                    "If the ramp segment is shorter than several tau, the output never reaches the steady lag rule.",
                    "PWL corners create ordinary exponential settling toward the new segment after each slope change.",
                    "Load resistance at the output changes the effective time constant and ramp lag.",
                ],
                output_node=out,
                input_node=vin,
                waveform_expectations=[
                    f"V({out}) should become nearly linear with the same slope as V({vin}) during the main PWL ramp.",
                    f"During the steady ramp portion, V({vin}) - V({out}) should be about {lag:.6g} V.",
                    "When the ramp ends, V(out) should settle exponentially toward the final input voltage.",
                ],
            )
    return None


def _recognize_sine_rc_lowpass_phase_lag(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if len(source.nodes) < 2 or not any(_is_ground(node) for node in source.nodes[:2]):
            continue
        sine = _parse_sine_params(source.value)
        if not sine:
            continue
        vin = source.nodes[0] if _is_ground(source.nodes[1]) else source.nodes[1]
        for out in _output_candidates(components, assumed_output_node):
            resistor = _resistor_between(components, vin, out)
            capacitor = _capacitor_to_ground(components, out)
            if resistor is None or capacitor is None:
                continue
            r = _parse_numeric_value(resistor.value)
            c = _parse_numeric_value(capacitor.value)
            tau = r * c if r and c else None
            if tau is None or tau <= 0.0:
                continue
            omega_tau = 2.0 * math.pi * sine["frequency"] * tau
            gain = 1.0 / math.sqrt(1.0 + omega_tau * omega_tau)
            phase_deg = -math.degrees(math.atan(omega_tau))
            output_amplitude = abs(sine["amplitude"]) * gain
            equations = [
                "SINE through first-order RC low-pass: output amplitude is attenuated and phase lags the input",
                "Transfer function: Vout/Vin = 1/(1+j*omega*R*C)",
                f"rc_tau ~= {tau:.6g} s",
                f"sine_frequency ~= {sine['frequency']:.6g} Hz",
                f"sine_input_offset ~= {sine['offset']:.6g} V",
                f"sine_input_amplitude ~= {abs(sine['amplitude']):.6g} V",
                f"sine_rc_gain ~= {gain:.6g}",
                f"sine_output_amplitude ~= {output_amplitude:.6g} V",
                f"sine_output_dc_offset ~= {sine['offset']:.6g} V",
                f"sine_phase_lag_deg ~= {phase_deg:.6g}",
            ]
            return _reading(
                topology="sine_rc_lowpass_phase_lag",
                confidence=0.9,
                summary=f"{source.name} drives {resistor.name}-{capacitor.name} as a sinusoidal RC low-pass; V({out}) should be attenuated by {gain:.6g}, lag by {abs(phase_deg):.3g} deg, and carry the DC offset near {sine['offset']:.6g} V.",
                component_roles={
                    source.name: "LTspice SINE source defining offset, amplitude, and frequency",
                    resistor.name: "series resistance setting the low-pass pole with the capacitor",
                    capacitor.name: "shunt capacitor whose voltage is the filtered sinusoid",
                    vin: "sinusoidal input node",
                    out: "filtered output / capacitor state node",
                },
                current_paths=[
                    f"The AC current through {resistor.name} charges and discharges {capacitor.name}.",
                    "At this frequency, capacitive current is no longer negligible, so output magnitude falls and phase lags.",
                ],
                why=[
                    "The capacitor voltage cannot follow the sinusoid instantaneously.",
                    "For a first-order low-pass, magnitude and phase are tied by omega*R*C.",
                    "A transient RAW waveform should match the same gain and phase after startup dies away.",
                ],
                states=[f"v_{out}: sinusoidal capacitor voltage state"],
                equations=equations,
                regions=["startup transient", "steady sinusoidal forced response"],
                probes=[
                    f"Run .tran for several cycles and fit V({vin}) and V({out}) at {sine['frequency']:.6g} Hz.",
                    "Compare fitted amplitude ratio and phase shift against 1/(1+j*omega*tau).",
                ],
                risks=[
                    "Use the late steady-state window; the first few cycles can include natural RC transient.",
                    "Loads in parallel with the capacitor change the effective pole and gain.",
                ],
                output_node=out,
                input_node=vin,
                waveform_expectations=[
                    f"V({out}) amplitude should be about {output_amplitude:.6g} V for a {abs(sine['amplitude']):.6g} V input amplitude.",
                    f"V({out}) phase should lag V({vin}) by about {abs(phase_deg):.3g} deg.",
                ],
            )
    return None


def _recognize_rc_lowpass(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for out in _output_candidates(components, assumed_output_node):
        resistor = _resistor_between(components, vin, out)
        capacitor = _capacitor_to_ground(components, out)
        if resistor and capacitor:
            r = _parse_numeric_value(resistor.value)
            c = _parse_numeric_value(capacitor.value)
            tau = r * c if r and c else None
            fc = 1.0 / (2.0 * math.pi * tau) if tau and tau > 0 else None
            equations = ["H(s) = 1 / (1 + s*R*C)", "tau = R*C"]
            if tau is not None:
                equations.append(f"rc_tau ~= {tau:.6g} s")
            if fc is not None:
                equations.append(f"fc ~= {fc:.6g} Hz")
            return _reading(
                topology="rc_lowpass",
                confidence=0.94,
                summary=f"{resistor.name} feeds output node {out}; {capacitor.name} shunts high-frequency current to ground.",
                component_roles={
                    resistor.name: "series impedance that limits capacitor charge/discharge current",
                    capacitor.name: "energy-storage element; holds output voltage and bypasses fast changes",
                    out: "filtered output node",
                },
                current_paths=[
                    f"At low frequency, little current flows in {capacitor.name}, so {out} follows the input.",
                    f"At high frequency, {capacitor.name} has low impedance and pulls ripple/noise toward ground.",
                ],
                why=[
                    "The capacitor voltage cannot change instantly; the resistor turns input steps into exponential charging.",
                    "The impedance of C falls as frequency rises, so the output node is increasingly shorted to AC ground.",
                ],
                states=[f"v_{out}: capacitor voltage"],
                equations=equations,
                regions=["transient exponential settling", "small-signal first-order low-pass"],
                probes=[f"Run .ac and find -3 dB near fc; run .tran step and fit tau at V({out})."],
                risks=["Load resistance appears in parallel with the capacitor path and shifts the pole.", "Source impedance adds to the series resistance."],
                output_node=out,
                input_node=vin,
            )
    return None


def _recognize_pulse_rc_highpass_ac_coupler(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if len(source.nodes) < 2 or not any(_is_ground(node) for node in source.nodes[:2]):
            continue
        pulse = _parse_pulse_params(source.value)
        if not pulse or pulse["delay"] <= 0.0:
            continue
        vin = source.nodes[0] if _is_ground(source.nodes[1]) else source.nodes[1]
        for capacitor in _two_terminal(components, "capacitor"):
            if vin not in capacitor.nodes[:2]:
                continue
            out = _other_node(capacitor, vin)
            if out is None:
                continue
            if assumed_output_node and out != assumed_output_node:
                continue
            resistor = _resistor_to_ground(components, out)
            if resistor is None:
                continue
            r = _parse_numeric_value(resistor.value)
            c = _parse_numeric_value(capacitor.value)
            tau = r * c if r and c else None
            if tau is None or tau <= 0.0 or pulse["on_time"] <= 0.0:
                continue
            tau_to_on = tau / pulse["on_time"]
            if tau_to_on < 5.0:
                continue
            delta_v = pulse["high"] - pulse["low"]
            end_level = delta_v * math.exp(-pulse["on_time"] / tau)
            return_step_level = end_level - delta_v
            droop_fraction = 1.0 - math.exp(-pulse["on_time"] / tau)
            equations = [
                "PULSE through long-tau RC high-pass: output is an AC-coupled pulse with droop, not a separated edge detector",
                "First edge jumps by DeltaV, then decays toward reference with tau=R*C during the pulse dwell",
                "Return edge produces an opposite-polarity undershoot set by the residual droop",
                f"rc_tau ~= {tau:.6g} s",
                f"pulse_period ~= {pulse['period']:.6g} s",
                f"pulse_on_time ~= {pulse['on_time']:.6g} s",
                f"pulse_edge_delta_voltage ~= {delta_v:.6g} V",
                f"pulse_tau_to_on_time_ratio ~= {tau_to_on:.6g}",
                f"pulse_highpass_end_level ~= {end_level:.6g} V",
                f"pulse_highpass_return_step_level ~= {return_step_level:.6g} V",
                f"pulse_highpass_droop_fraction ~= {droop_fraction:.6g}",
            ]
            return _reading(
                topology="pulse_rc_highpass_ac_coupler",
                confidence=0.88,
                summary=f"{capacitor.name}-{resistor.name} AC-couples {source.name}; V({out}) should pass the pulse with droop and a smaller opposite undershoot.",
                component_roles={
                    source.name: "LTspice PULSE source defining the coupled pulse amplitude and width",
                    capacitor.name: "series coupling capacitor blocking DC while passing the pulse edge",
                    resistor.name: "return resistor setting droop and baseline recovery with tau=R*C",
                    vin: "pulse input node",
                    out: "AC-coupled pulse output node",
                },
                current_paths=[
                    f"At the first edge, {capacitor.name} pushes current through {resistor.name}, creating a pulse of the same polarity as DeltaV.",
                    f"During the dwell, {resistor.name} discharges the coupling state, so V({out}) droops exponentially.",
                    "At the return edge, the residual coupling voltage creates a smaller opposite-polarity undershoot.",
                ],
                why=[
                    "A long tau compared with pulse width keeps most of the pulse amplitude, so this is not a clean differentiator.",
                    "The same high-pass topology changes role with time-scale: short tau separates edge lobes; long tau AC-couples a pulse with droop.",
                    "The dwell-end level and return undershoot are quantitative signatures of exp(-Ton/tau).",
                ],
                states=[f"v_{out}: AC-coupled pulse / coupling capacitor return state"],
                equations=equations,
                regions=["first-edge jump", "pulse droop during dwell", "opposite return undershoot", "slow baseline recovery"],
                probes=[
                    f"Run .tran and measure peak V({out}), dwell-end V({out}), and return undershoot.",
                    f"Compare dwell-end V({out}) against DeltaV*exp(-Ton/tau).",
                ],
                risks=[
                    "If tau is too short, the output becomes separated edge lobes instead of a coupled pulse.",
                    "A DC restoration diode or extra load changes baseline recovery and the undershoot.",
                ],
                output_node=out,
                input_node=vin,
                waveform_expectations=[
                    f"V({out}) first peak should be close to {delta_v:.6g} V.",
                    f"V({out}) near the end of the pulse should be about {end_level:.6g} V.",
                    f"The return undershoot should be about {return_step_level:.6g} V.",
                ],
            )
    return None


def _recognize_pulse_rc_highpass_edge_detector(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if len(source.nodes) < 2 or not any(_is_ground(node) for node in source.nodes[:2]):
            continue
        pulse = _parse_pulse_params(source.value)
        if not pulse:
            continue
        vin = source.nodes[0] if _is_ground(source.nodes[1]) else source.nodes[1]
        for capacitor in _two_terminal(components, "capacitor"):
            if vin not in capacitor.nodes[:2]:
                continue
            out = _other_node(capacitor, vin)
            if out is None:
                continue
            if assumed_output_node and out != assumed_output_node:
                continue
            resistor = _resistor_to_ground(components, out)
            if resistor is None:
                continue
            r = _parse_numeric_value(resistor.value)
            c = _parse_numeric_value(capacitor.value)
            tau = r * c if r and c else None
            if tau is None or tau <= 0.0:
                continue
            off_time = max(0.0, pulse["period"] - pulse["on_time"])
            shortest_dwell = min(pulse["on_time"], off_time) if off_time > 0.0 else pulse["on_time"]
            if shortest_dwell <= 0.0 or tau / shortest_dwell > 0.35:
                continue
            delta_v = pulse["high"] - pulse["low"]
            equations = [
                "PULSE through RC high-pass: output responds to edges and returns to the DC reference between edges",
                "First PULSE edge lobe polarity follows DeltaV; return-edge lobe has opposite polarity",
                f"rc_tau ~= {tau:.6g} s",
                f"pulse_period ~= {pulse['period']:.6g} s",
                f"pulse_on_time ~= {pulse['on_time']:.6g} s",
                f"pulse_duty_fraction ~= {pulse['duty']:.6g}",
                f"pulse_edge_delta_voltage ~= {delta_v:.6g} V",
                f"pulse_tau_to_shortest_dwell ~= {tau / shortest_dwell:.6g}",
            ]
            if delta_v < 0.0:
                equations.append("negative-going PULSE: the first high-pass lobe is negative and the return lobe is positive")
            return _reading(
                topology="pulse_rc_highpass_edge_detector",
                confidence=0.9,
                summary=f"{capacitor.name}-{resistor.name} high-passes {source.name}; V({out}) should make opposite-polarity lobes at the PULSE first and return edges.",
                component_roles={
                    source.name: "LTspice PULSE source defining repeated rising/falling edges",
                    capacitor.name: "series coupling capacitor passing edge current but blocking DC",
                    resistor.name: "return resistor discharging the edge lobe with tau=R*C",
                    vin: "pulse input node",
                    out: "edge-detector output node",
                },
                current_paths=[
                    f"At a rising edge, {capacitor.name} drives current into {resistor.name}, creating a positive lobe if DeltaV is positive.",
                    f"At a falling edge, the stored capacitor voltage drives the opposite current, creating an opposite-polarity lobe.",
                    "Between edges, the resistor returns the output toward the DC reference.",
                ],
                why=[
                    "A series capacitor blocks the pulse's DC level and passes only rapid changes.",
                    "The resistor gives the coupling capacitor a discharge path, so each edge lobe decays with tau=R*C.",
                    "When tau is shorter than the pulse dwell times, the lobes separate instead of forming an averaged waveform.",
                ],
                states=[f"v_{out}: edge lobe / coupling capacitor return state"],
                equations=equations,
                regions=["rising-edge lobe", "return to reference during high dwell", "falling-edge opposite lobe", "return during low dwell"],
                probes=[
                    f"Run .tran and measure max/min V({out}) around rising/falling PULSE edges.",
                    f"Check that V({out}) is near zero before the next edge.",
                ],
                risks=[
                    "If tau is too long relative to pulse width, lobes overlap and the circuit is no longer a clean edge detector.",
                    "Downstream clamps or bias paths can clip or shift the edge lobes.",
                    "Finite PULSE rise/fall times reduce peak lobe amplitude if they approach tau.",
                ],
                output_node=out,
                input_node=vin,
                waveform_expectations=[
                    f"V({out}) should show a lobe with the same sign as a {delta_v:.6g} V rising edge.",
                    "The falling edge should create an opposite-polarity lobe.",
                    "Between edges, V(out) should decay back near the DC reference.",
                ],
            )
    return None


def _recognize_pwl_ramp_rc_highpass(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if len(source.nodes) < 2 or not any(_is_ground(node) for node in source.nodes[:2]):
            continue
        points = _parse_pwl_points(source.value)
        segment = _primary_pwl_linear_segment(points)
        if segment is None:
            continue
        t0, v0, t1, v1, slope = segment
        vin = source.nodes[0] if _is_ground(source.nodes[1]) else source.nodes[1]
        for capacitor in _two_terminal(components, "capacitor"):
            if vin not in capacitor.nodes[:2]:
                continue
            out = _other_node(capacitor, vin)
            if out is None:
                continue
            if assumed_output_node and out != assumed_output_node:
                continue
            resistor = _resistor_to_ground(components, out)
            if resistor is None:
                continue
            r = _parse_numeric_value(resistor.value)
            c = _parse_numeric_value(capacitor.value)
            tau = r * c if r and c else None
            if tau is None or tau <= 0.0:
                continue
            level = slope * tau
            equations = [
                "PWL ramp through first-order high-pass: output approaches R*C*dVin/dt during a constant-slope segment",
                "For a constant-slope ramp, Vout ~= slope*tau until the ramp slope changes",
                f"rc_tau ~= {tau:.6g} s",
                f"pwl_ramp_slope ~= {slope:.6g} V/s",
                f"pwl_ramp_highpass_level ~= {level:.6g} V",
                f"pwl_segment_start ~= {t0:.6g} s at {v0:.6g} V",
                f"pwl_segment_end ~= {t1:.6g} s at {v1:.6g} V",
            ]
            return _reading(
                topology="pwl_ramp_rc_highpass",
                confidence=0.9,
                summary=f"{capacitor.name}-{resistor.name} high-pass differentiates the PWL ramp from {source.name}; V({out}) should sit near {level:.6g} V during the ramp.",
                component_roles={
                    source.name: "LTspice PWL source defining the input ramp segment",
                    capacitor.name: "series coupling capacitor converting ramp slope into displacement current",
                    resistor.name: "return resistor converting capacitor current into output voltage",
                    vin: "PWL ramp input node",
                    out: "high-pass ramp-slope output node",
                },
                current_paths=[
                    f"The ramp slope drives current through {capacitor.name} proportional to C*dV({vin})/dt.",
                    f"{resistor.name} converts that current into a nearly constant V({out}) level during the ramp.",
                ],
                why=[
                    "A high-pass responds to changes, not final DC value.",
                    "A constant input slope means nearly constant capacitor current after startup.",
                    "When the PWL ramp becomes flat, the high-pass output decays back toward the DC reference.",
                ],
                states=[f"v_{out}: return-resistor/high-pass output state"],
                equations=equations,
                regions=["startup edge transient", "constant ramp-slope plateau", "post-ramp decay to reference"],
                probes=[
                    f"Run .tran and average V({out}) in the middle of the PWL ramp.",
                    f"Check that V({out}) returns toward zero after the input ramp stops.",
                ],
                risks=[
                    "A short ramp segment may not leave enough time for the plateau to settle.",
                    "Downstream loading changes the return resistance and therefore the plateau level.",
                    "Very sharp PWL corners can create large edge spikes that should be separated from the ramp plateau.",
                ],
                output_node=out,
                input_node=vin,
                waveform_expectations=[
                    f"V({out}) should settle near {level:.6g} V during the constant-slope part of V({vin}).",
                    f"The fitted slope of V({out}) should be near zero while V({vin}) keeps ramping.",
                    "After the ramp ends, V(out) should decay back toward its DC reference.",
                ],
            )
    return None


def _recognize_sine_rc_highpass_phase_lead(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for source in _two_terminal(components, "voltage_source"):
        if len(source.nodes) < 2 or not any(_is_ground(node) for node in source.nodes[:2]):
            continue
        sine = _parse_sine_params(source.value)
        if not sine:
            continue
        vin = source.nodes[0] if _is_ground(source.nodes[1]) else source.nodes[1]
        for capacitor in _two_terminal(components, "capacitor"):
            if vin not in capacitor.nodes[:2]:
                continue
            out = _other_node(capacitor, vin)
            if out is None:
                continue
            if assumed_output_node and out != assumed_output_node:
                continue
            resistor = _resistor_to_ground(components, out)
            if resistor is None:
                continue
            r = _parse_numeric_value(resistor.value)
            c = _parse_numeric_value(capacitor.value)
            tau = r * c if r and c else None
            if tau is None or tau <= 0.0:
                continue
            omega_tau = 2.0 * math.pi * sine["frequency"] * tau
            gain = omega_tau / math.sqrt(1.0 + omega_tau * omega_tau)
            phase_deg = math.degrees(math.atan2(1.0, omega_tau))
            output_amplitude = abs(sine["amplitude"]) * gain
            equations = [
                "SINE through first-order RC high-pass: output amplitude is attenuated and phase leads the input",
                "Transfer function: Vout/Vin = j*omega*R*C/(1+j*omega*R*C)",
                f"rc_tau ~= {tau:.6g} s",
                f"sine_frequency ~= {sine['frequency']:.6g} Hz",
                f"sine_input_offset ~= {sine['offset']:.6g} V",
                f"sine_input_amplitude ~= {abs(sine['amplitude']):.6g} V",
                f"sine_rc_highpass_gain ~= {gain:.6g}",
                f"sine_output_amplitude ~= {output_amplitude:.6g} V",
                "sine_output_dc_offset ~= 0 V",
                f"sine_phase_lead_deg ~= {phase_deg:.6g}",
            ]
            return _reading(
                topology="sine_rc_highpass_phase_lead",
                confidence=0.9,
                summary=f"{source.name} drives {capacitor.name}-{resistor.name} as a sinusoidal RC high-pass; V({out}) should be attenuated by {gain:.6g} and lead by {phase_deg:.3g} deg.",
                component_roles={
                    source.name: "LTspice SINE source defining offset, amplitude, and frequency",
                    capacitor.name: "series coupling capacitor setting the high-pass pole with the return resistor",
                    resistor.name: "DC return resistance whose voltage is the filtered sinusoid",
                    vin: "sinusoidal input node",
                    out: "AC-coupled high-pass output node",
                },
                current_paths=[
                    f"The AC current through {capacitor.name} develops the output voltage across {resistor.name}.",
                    "At this frequency, the capacitor still attenuates low-frequency content, so the output leads the input.",
                ],
                why=[
                    "The capacitor current is proportional to dv/dt, so the output emphasizes the part of the sine that is changing fastest.",
                    "For a first-order high-pass, magnitude and phase are tied by omega*R*C.",
                    "A transient RAW waveform should match the same gain and positive phase lead after startup dies away.",
                ],
                states=[f"v_{out}: resistor voltage / coupled capacitor state"],
                equations=equations,
                regions=["startup transient", "steady sinusoidal forced response"],
                probes=[
                    f"Run .tran for several cycles and fit V({vin}) and V({out}) at {sine['frequency']:.6g} Hz.",
                    "Compare fitted amplitude ratio and phase shift against j*omega*tau/(1+j*omega*tau).",
                ],
                risks=[
                    "Use the late steady-state window; startup can include the natural high-pass decay.",
                    "The next-stage input resistance appears in parallel with the return resistor and changes the pole.",
                    "A source with nonzero DC offset is blocked at the output after the coupling transient settles.",
                ],
                output_node=out,
                input_node=vin,
                waveform_expectations=[
                    f"V({out}) amplitude should be about {output_amplitude:.6g} V for a {abs(sine['amplitude']):.6g} V input amplitude.",
                    f"V({out}) phase should lead V({vin}) by about {phase_deg:.3g} deg.",
                ],
            )
    return None


def _recognize_rc_highpass(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for capacitor in _two_terminal(components, "capacitor"):
        if vin not in capacitor.nodes[:2]:
            continue
        out = _other_node(capacitor, vin)
        if out is None:
            continue
        if assumed_output_node and out != assumed_output_node:
            continue
        resistor = _resistor_to_ground(components, out)
        if resistor:
            r = _parse_numeric_value(resistor.value)
            c = _parse_numeric_value(capacitor.value)
            tau = r * c if r and c else None
            fc = 1.0 / (2.0 * math.pi * tau) if tau and tau > 0 else None
            equations = ["H(s) = s*R*C / (1 + s*R*C)", "tau = R*C"]
            if tau is not None:
                equations.append(f"rc_tau ~= {tau:.6g} s")
            if fc is not None:
                equations.append(f"fc ~= {fc:.6g} Hz")
            return _reading(
                topology="rc_highpass",
                confidence=0.93,
                summary=f"{capacitor.name} AC-couples {vin} into {out}; {resistor.name} provides the DC return.",
                component_roles={
                    capacitor.name: "series energy-storage element that blocks DC and passes fast changes",
                    resistor.name: "bias/return path that sets the output reference",
                    out: "AC-coupled output node",
                },
                current_paths=[
                    f"Fast input changes drive displacement current through {capacitor.name} into {resistor.name}.",
                    f"At DC, {capacitor.name} opens and {resistor.name} pulls {out} to ground.",
                ],
                why=[
                    "A capacitor blocks steady-state DC but supports current proportional to dv/dt.",
                    "The resistor gives the stored charge a discharge path, creating a first-order high-pass response.",
                ],
                states=[f"v_{out}: resistor/capacitor node voltage"],
                equations=equations,
                regions=["AC coupling", "transient differentiation near fast edges"],
                probes=[f"Run .ac and verify gain rises above fc at V({out})."],
                risks=["The next-stage input resistance is part of R.", "Large steps can saturate downstream bias points."],
                output_node=out,
                input_node=vin,
            )
    return None


def _recognize_diode_clamper_dc_restorer(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for capacitor in _two_terminal(components, "capacitor"):
        if vin not in capacitor.nodes[:2]:
            continue
        out = _other_node(capacitor, vin)
        if out is None:
            continue
        if assumed_output_node and out != assumed_output_node:
            continue
        leak = _resistor_to_ground(components, out)
        if leak is None:
            continue
        clamp = None
        clamp_polarity = ""
        for diode in _two_terminal(components, "diode"):
            anode, cathode = diode.nodes[:2]
            looks_zener = "z" in diode.name.lower() or "z" in diode.value.lower()
            if looks_zener:
                continue
            if _is_ground(anode) and cathode == out:
                clamp = diode
                clamp_polarity = "negative peaks clamped near -Vf, shifting the waveform positive"
                break
            if anode == out and _is_ground(cathode):
                clamp = diode
                clamp_polarity = "positive peaks clamped near +Vf, shifting the waveform negative"
                break
        if clamp is None:
            continue
        r = _parse_numeric_value(leak.value)
        c = _parse_numeric_value(capacitor.value)
        tau = r * c if r and c else None
        equations = [
            "Capacitor charge stores the DC restoration offset",
            "During clamp conduction: Vout ~= clamp reference +/- Vf",
            "Between peaks: Vout ~= Vin plus the stored capacitor voltage",
            "Leak time constant: tau = Rleak * Ccouple",
        ]
        if tau is not None:
            equations.append(f"detected_leak_time_constant ~= {tau:.6g} s")
        return _reading(
            topology="diode_clamper_dc_restorer",
            confidence=0.86,
            summary=f"{capacitor.name} AC-couples the input, {clamp.name} clamps one polarity of {out}, and {leak.name} slowly leaks charge, so the waveform is DC-restored rather than simply high-pass filtered.",
            component_roles={
                capacitor.name: "series coupling/storage capacitor that holds the DC shift",
                clamp.name: f"clamp diode: {clamp_polarity}",
                leak.name: "leak/load resistor setting clamp recovery time constant",
                out: "DC-restored/clamped output node",
                vin: "AC input node",
            },
            current_paths=[
                f"On the clamped peak, {clamp.name} conducts and charges {capacitor.name}.",
                f"Between peaks, {clamp.name} turns off and {capacitor.name} adds its stored voltage to the input waveform.",
                f"{leak.name} slowly discharges the stored offset, setting droop between clamp events.",
            ],
            why=[
                "The diode establishes a peak reference for one polarity.",
                "The coupling capacitor then carries the waveform on top of the stored DC offset.",
                "A plain RC high-pass returns to zero average; a clamper intentionally shifts the waveform baseline.",
            ],
            states=[f"v_{capacitor.name}: stored clamp offset"],
            equations=equations,
            regions=["clamp conduction near one peak", "hold/droop interval", "startup charging transient", "small-signal no-clamp region"],
            probes=[
                f"Run a sine transient and verify one extreme of V({out}) is pinned near the diode drop.",
                f"Compare mean V({out}) against mean V({vin}) to confirm DC restoration/baseline shift.",
            ],
            risks=[
                "The clamp level depends on diode current and temperature.",
                "If R*C is too small relative to period, the restored baseline droops.",
                "The first cycles can differ from steady state while the capacitor charges.",
            ],
            output_node=out,
            input_node=vin,
            stage_interactions=[
                "The clamper changes the DC baseline presented to the next stage while preserving much of the AC swing.",
                "The next-stage input resistance is part of the leak path and changes droop.",
            ],
            waveform_expectations=[
                f"One extreme of V({out}) should be pinned near a diode drop while the opposite extreme shifts away from zero.",
                f"Mean V({out}) should be shifted relative to V({vin}) after startup.",
                f"The peak-to-peak swing should remain comparable to V({vin}) if the RC time constant is long enough.",
            ],
        )
    return None


def _recognize_schmitt_trigger(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        if amp.kind == "vcvs":
            gain = _parse_numeric_value(amp.value)
            if gain is None or abs(gain) < 1e3:
                continue
        if assumed_output_node and assumed_output_node != amp.nodes[0]:
            continue
        out = amp.nodes[0]
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        if _is_ground(plus):
            continue
        positive_fb = _resistor_between(components, out, plus)
        reference = _resistor_to_ground(components, plus)
        if not (positive_fb and reference):
            continue
        if plus == minus:
            continue
        rf = _parse_numeric_value(positive_fb.value)
        rg = _parse_numeric_value(reference.value)
        beta = rg / (rf + rg) if rf and rg and (rf + rg) else None
        equations = [
            "Inverting Schmitt trigger: output switches when Vin crosses the feedback-defined V+ threshold.",
            "Positive feedback threshold fraction: beta = Rref/(Rfb + Rref)",
            "Thresholds: VTH+ ~= beta*VOH, VTH- ~= beta*VOL",
        ]
        if beta is not None:
            equations.append(f"detected_beta ~= {beta:.6g}")
        return _reading(
            topology="schmitt_trigger",
            confidence=0.86,
            summary=f"{amp.name} uses positive feedback through {positive_fb.name}/{reference.name}; input at {minus} is compared against a moving threshold at {plus}.",
            component_roles={
                amp.name: "high-gain comparator element",
                positive_fb.name: "positive-feedback resistor that moves the switching threshold with output state",
                reference.name: "reference resistor setting feedback fraction/hysteresis width",
                plus: "hysteretic threshold node",
                minus: "signal input node for inverting Schmitt action",
                out: "bistable comparator output",
            },
            current_paths=[
                f"Output voltage feeds back through {positive_fb.name} to threshold node {plus}.",
                f"{reference.name} returns {plus} to the reference/ground, creating a divider whose threshold changes with output state.",
                f"When input {minus} crosses the present threshold, the high-gain element flips {out}, which moves the threshold the other way.",
            ],
            why=[
                "Positive feedback intentionally creates two switching thresholds instead of one linear operating point.",
                "The circuit rejects small input noise around a threshold because the output must cross the opposite threshold to switch back.",
                "Experience rule: resistor feedback to the non-inverting comparator input is hysteresis, not closed-loop linear gain.",
            ],
            states=[],
            equations=equations,
            regions=["output-high stable state", "output-low stable state", "transition when input crosses upper/lower threshold"],
            probes=[
                f"Run a slow triangular/ramp input and plot V({minus}) versus V({out}) to measure separate rising/falling thresholds.",
                f"Probe V({plus}) to verify the threshold moves with output state.",
            ],
            risks=[
                "Input slew rate, comparator delay, output saturation, and noise shift real switching thresholds.",
                "Too little hysteresis allows chatter; too much hysteresis hides small signals.",
                "Using an op amp as a comparator can be slow or recover poorly from saturation.",
            ],
            output_node=out,
            input_node=minus,
            stage_interactions=[
                "The output state feeds back into the input decision, so the previous state matters.",
                "Downstream digital/load levels should be checked against the actual output swing.",
            ],
            waveform_expectations=[
                f"V({out}) should switch between two output levels as V({minus}) crosses two different thresholds.",
                f"The switching input value on a rising input should differ from the switching input value on a falling input.",
                f"V({plus}) should jump with V({out}), showing threshold movement from positive feedback.",
            ],
        )
    return None


def _recognize_behavioral_smooth_comparator(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    number = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?[A-Za-z]*"
    pattern = re.compile(
        rf"v\s*=\s*(?P<center>{number})\s*"
        rf"(?P<sign>[+-])\s*(?P<scale>{number})\s*\*\s*tanh\(\s*"
        rf"\(?\s*v\((?P<signal>[^)]+)\)\s*-\s*v\((?P<reference>[^)]+)\)\s*\)?"
        rf"\s*/\s*(?P<band>{number})\s*\)",
        re.IGNORECASE,
    )
    for source in components:
        if source.kind != "behavioral_source" or len(source.nodes) < 2:
            continue
        out = source.nodes[0]
        if assumed_output_node and assumed_output_node != out:
            continue
        match = pattern.search(source.value)
        if not match:
            continue
        center = _parse_numeric_value(match.group("center"))
        scale = _parse_numeric_value(match.group("scale"))
        band = _parse_numeric_value(match.group("band"))
        if center is None or scale is None or band is None or band <= 0 or scale <= 0:
            continue
        signal = match.group("signal").strip()
        reference = match.group("reference").strip()
        non_inverting = match.group("sign") == "+"
        output_sense = "high when input exceeds reference" if non_inverting else "low when input exceeds reference"
        low_level = center - scale
        high_level = center + scale
        component_roles = {
            source.name: "LTspice behavioral tanh-smoothed comparator source",
            signal: "signal input being compared",
            reference: "threshold/reference input",
            out: "smooth behavioral comparator output node",
        }
        return _reading(
            topology="behavioral_smooth_comparator",
            confidence=0.84,
            summary=f"{source.name} is a tanh-smoothed behavioral comparator: {out} transitions smoothly {output_sense} between {signal} and reference {reference}.",
            component_roles=component_roles,
            current_paths=[
                f"{source.name} drives {out} from a continuous tanh() expression rather than a discontinuous if() branch.",
                "The transition band sets the voltage scale over which the output moves between its two dwell levels.",
            ],
            why=[
                "The sign of V(signal)-V(reference) still makes the comparator decision.",
                "tanh() replaces a hard Boolean step with a continuous slope, which is usually friendlier to transient convergence.",
                "The center and scale terms define the low and high output levels.",
            ],
            states=[],
            equations=[
                f"Smooth decision: compare V({signal}) - V({reference})",
                f"Output center ~= {center:.6g}",
                f"Output scale ~= {scale:.6g}",
                f"Output low/high ~= {low_level:.6g}/{high_level:.6g}",
                f"transition_band ~= {band:.6g}",
                f"Polarity: {output_sense}",
                "Continuous tanh transition instead of hard if() discontinuity",
            ],
            regions=["input below transition band", "smooth threshold-transition region", "input above transition band"],
            probes=[
                f"Save V({signal}), V({reference}), and V({out}); verify monotonic transition versus V(signal)-V(reference).",
                "Check output low/high dwell levels and confirm samples near the threshold pass through the midpoint.",
            ],
            risks=[
                "Too narrow a tanh band behaves like a hard switch and may still cause timestep stress.",
                "Too wide a tanh band makes the logic threshold soft and can disturb downstream noise margins.",
                "The behavioral source is ideal unless propagation delay, output impedance, or rail limits are modeled explicitly.",
            ],
            output_node=out,
            input_node=signal,
            stage_interactions=[
                "Downstream stages receive logic-like levels with finite transition slope set by the tanh band.",
            ],
            waveform_expectations=[
                f"V({out}) should move monotonically through its midpoint as V({signal}) crosses V({reference}).",
                f"The transition should occur over a decision band of about {band:.6g} V rather than as an instantaneous jump.",
                f"Output dwell levels should approach about {low_level:.6g} V and {high_level:.6g} V.",
            ],
        )
    return None


def _recognize_behavioral_comparator(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    pattern = re.compile(
        r"v\s*=\s*if\(\s*"
        r"v\((?P<left>[^)]+)\)\s*(?P<op>>=|<=|>|<)\s*"
        r"(?:(?:v\((?P<right_node>[^)]+)\))|(?P<right_value>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?))"
        r"\s*,\s*(?P<true>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)"
        r"\s*,\s*(?P<false>[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*\)",
        re.IGNORECASE,
    )
    for source in components:
        if source.kind != "behavioral_source" or len(source.nodes) < 2:
            continue
        out = source.nodes[0]
        if assumed_output_node and assumed_output_node != out:
            continue
        match = pattern.search(source.value)
        if not match:
            continue
        left = match.group("left").strip()
        operator = match.group("op")
        right = (match.group("right_node") or match.group("right_value") or "0").strip()
        if operator in {"<", "<="}:
            signal = right
            reference = left
        else:
            signal = left
            reference = right
        if not signal or signal == reference:
            continue
        true_level = float(match.group("true"))
        false_level = float(match.group("false"))
        true_selects_signal_above_reference = operator in {">", ">="}
        if operator in {"<", "<="}:
            true_selects_signal_above_reference = True
        true_is_high = true_level >= false_level
        high_when_above = true_is_high if true_selects_signal_above_reference else not true_is_high
        output_sense = "high when input exceeds reference" if high_when_above else "low when input exceeds reference"
        component_roles = {
            source.name: "LTspice behavioral if() comparator source",
            signal: "signal input being compared",
            reference: "threshold/reference input",
            out: "behavioral comparator output node",
        }
        return _reading(
            topology="behavioral_comparator",
            confidence=0.86,
            summary=f"{source.name} is a behavioral comparator: {out} switches {output_sense} between {signal} and reference {reference}.",
            component_roles=component_roles,
            current_paths=[
                f"{source.name} drives {out} directly from an LTspice if() expression rather than from a passive current path.",
                "Read the expression as a decision boundary first, then check output levels and load separately.",
            ],
            why=[
                "The LTspice behavioral source evaluates a Boolean voltage comparison at every timestep.",
                "The two expression branches define the output low/high dwell levels.",
                "There is no hysteresis unless the expression or surrounding circuit feeds output state back into the decision.",
            ],
            states=[],
            equations=[
                f"Behavioral decision: compare V({signal}) - V({reference})",
                f"Branches: true_level={true_level:.6g}, false_level={false_level:.6g}",
                f"Polarity: {output_sense}",
                "No hysteresis unless explicit state/output feedback is present",
            ],
            regions=["input below threshold", "input above threshold", "instantaneous behavioral transition"],
            probes=[
                f"Save V({signal}), V({reference}), and V({out}); verify switching against V(signal)-V(reference).",
                "Check .log/.measure output high and low levels because B-source rails are expression-defined.",
            ],
            risks=[
                "Hard if() branches can create discontinuities and convergence stress in analog loops.",
                "A behavioral comparator is ideal and has no propagation delay unless modeled explicitly.",
                "If chatter matters, add hysteresis or smooth the transition with tanh/limit behavior.",
            ],
            output_node=out,
            input_node=signal,
            stage_interactions=[
                "Downstream stages see expression-defined logic-like levels, not op-amp rail limits.",
            ],
            waveform_expectations=[
                f"V({out}) should switch {output_sense} as V({signal}) crosses V({reference}).",
                "The switching threshold should be single-valued unless the expression adds memory or feedback.",
                "Output levels should match the two branches of the if() expression.",
            ],
        )
    return None


def _recognize_behavioral_one_sided_limiter(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    number = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?[A-Za-z]*"
    signal_expr = (
        rf"(?:(?P<gain_left>{number})\s*\*\s*)?"
        rf"v\((?P<signal>[^)]+)\)"
        rf"(?:\s*\*\s*(?P<gain_right>{number}))?"
    )
    patterns = [
        ("lower", re.compile(
            rf"v\s*=\s*max\(\s*{signal_expr}\s*,\s*(?P<rail>{number})\s*\)",
            re.IGNORECASE,
        )),
        ("lower", re.compile(
            rf"v\s*=\s*max\(\s*(?P<rail>{number})\s*,\s*{signal_expr}\s*\)",
            re.IGNORECASE,
        )),
        ("upper", re.compile(
            rf"v\s*=\s*min\(\s*{signal_expr}\s*,\s*(?P<rail>{number})\s*\)",
            re.IGNORECASE,
        )),
        ("upper", re.compile(
            rf"v\s*=\s*min\(\s*(?P<rail>{number})\s*,\s*{signal_expr}\s*\)",
            re.IGNORECASE,
        )),
    ]
    for source in components:
        if source.kind != "behavioral_source" or len(source.nodes) < 2:
            continue
        out = source.nodes[0]
        if assumed_output_node and assumed_output_node != out:
            continue
        matched: tuple[str, re.Match[str]] | None = None
        for kind, pattern in patterns:
            match = pattern.search(source.value)
            if match:
                matched = (kind, match)
                break
        if matched is None:
            continue
        limit_kind, match = matched
        gain_text = match.groupdict().get("gain_left") or match.groupdict().get("gain_right") or "1"
        signal = (match.groupdict().get("signal") or "").strip()
        gain = _parse_numeric_value(gain_text)
        rail = _parse_numeric_value(match.group("rail"))
        if not signal or gain is None or rail is None:
            continue
        role = "lower clamp rail" if limit_kind == "lower" else "upper clamp rail"
        operation = "max" if limit_kind == "lower" else "min"
        component_roles = {
            source.name: f"LTspice behavioral {operation}() one-sided limiter source",
            signal: "limited input signal",
            out: "one-sided behavioral limiter output node",
        }
        return _reading(
            topology="behavioral_one_sided_limiter",
            confidence=0.83,
            summary=f"{source.name} applies a {limit_kind} one-sided limit: V({out}) ~= {operation}({gain:.6g}*V({signal}), {rail:.6g}).",
            component_roles=component_roles,
            current_paths=[
                f"{source.name} drives {out} from an algebraic LTspice {operation}() expression.",
                f"Only the {role} is enforced; the other side continues to follow the scaled input.",
            ],
            why=[
                f"{operation}(x, rail) is a one-sided behavioral saturation nonlinearity.",
                f"Inside the unconstrained region the output follows the scaled input; the input gain is about {gain:.6g}.",
                f"Once the scaled input crosses the {role}, the output dwells at {rail:.6g} V.",
            ],
            states=[],
            equations=[
                f"One-sided limiter: V({out}) ~= {operation}({gain:.6g}*V({signal}), {rail:.6g})",
                f"input_gain ~= {gain:.6g}",
                f"one_sided_limit_kind ~= {limit_kind}",
                f"one_sided_limit_rail ~= {rail:.6g}",
            ],
            regions=[
                "clamped region" if limit_kind == "lower" else "unconstrained lower region",
                "linear pass-through region",
                "unconstrained upper region" if limit_kind == "lower" else "clamped region",
            ],
            probes=[
                f"Save V({signal}) and V({out}); verify only the {limit_kind} side is clamped.",
                "Check output min/max .measure values so the one-sided rail and the unconstrained side are both visible.",
            ],
            risks=[
                "One-sided clamps can leave the opposite polarity overdrive untouched.",
                "The max/min corner has a slope discontinuity that can still stress analog feedback loops.",
                "Downstream interpretation must distinguish lower-only, upper-only, and two-sided limiters.",
            ],
            output_node=out,
            input_node=signal,
            stage_interactions=[
                f"Downstream stages see a {limit_kind}-bounded signal, while the opposite polarity can still grow with the upstream input.",
            ],
            waveform_expectations=[
                f"V({out}) should dwell near {rail:.6g} V only on the {limit_kind} side.",
                f"On the unconstrained side, V({out}) should keep following about {gain:.6g}*V({signal}).",
                "The unclamped extreme should not be mistaken for a missing limiter; it is the intended one-sided behavior.",
            ],
        )
    return None


def _recognize_opamp_output_limited_non_inverting_amp(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for limiter in components:
        if limiter.kind != "behavioral_source" or len(limiter.nodes) < 2:
            continue
        out = limiter.nodes[0]
        if assumed_output_node and assumed_output_node != out:
            continue
        clamp = _parse_two_sided_behavioral_clamp(limiter.value)
        if clamp is None:
            continue
        raw_node, clamp_gain, clamp_low, clamp_high, clamp_kind = clamp
        if abs(clamp_gain - 1.0) > 1e-9:
            continue
        for amp in components:
            if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
                continue
            if amp.kind == "subcircuit" and "op" not in amp.value.lower():
                continue
            if amp.nodes[0] != raw_node:
                continue
            plus = amp.nodes[2]
            minus = amp.nodes[3]
            if _is_ground(plus):
                continue
            rf = _resistor_between(components, raw_node, minus)
            rg = None if _is_ground(minus) else _resistor_to_ground(components, minus)
            if rf is None or rg is None or rg is rf:
                continue
            rf_v = _parse_numeric_value(rf.value)
            rg_v = _parse_numeric_value(rg.value)
            gain = 1.0 + rf_v / rg_v if rf_v and rg_v else None
            equations = [
                "Internal linear stage: V(raw) ~= Vin * (1 + Rf/Rg)",
                f"Output limiter: V({out}) ~= clamp(V({raw_node}), {clamp_low:.6g}, {clamp_high:.6g})",
                f"limit_low ~= {clamp_low:.6g}",
                f"limit_high ~= {clamp_high:.6g}",
                f"limited_internal_node ~= {raw_node}",
                f"limiter_expression ~= {clamp_kind}",
            ]
            if gain is not None:
                equations.append(f"internal_closed_loop_gain ~= {gain:.6g}")
            return _reading(
                topology="opamp_non_inverting_amp_output_limiter",
                confidence=0.88,
                summary=f"{amp.name} makes an internal non-inverting output {raw_node}, then {limiter.name} clamps the external output {out} between {clamp_low:.6g} V and {clamp_high:.6g} V.",
                component_roles={
                    amp.name: "high-gain error amplifier for internal non-inverting stage",
                    rf.name: "feedback resistor from internal output to inverting node",
                    rg.name: "lower feedback resistor setting the internal gain",
                    limiter.name: "behavioral output headroom/clamp limiter",
                    plus: "non-inverting signal input",
                    minus: "feedback divider node",
                    raw_node: "internal linear output before clamp",
                    out: "external headroom-limited output",
                },
                current_paths=[
                    f"Feedback current flows {raw_node} -> {rf.name} -> {minus} -> {rg.name} -> ground to set the internal non-inverting gain.",
                    f"{limiter.name} algebraically limits V({raw_node}) before presenting V({out}) to the load.",
                    "The external output stops following the closed-loop gain once the internal output exceeds the clamp rails.",
                ],
                why=[
                    "The feedback divider still explains the internal raw node as a non-inverting amplifier.",
                    "The B-source clamp represents output headroom or intentional clipping after the linear stage.",
                    "A gain check on the external output should be expected to compress during clipping; compare the raw node for linear gain and the output node for clamp behavior.",
                ],
                states=[],
                equations=equations,
                regions=["linear pass-through before clamp", "positive output headroom clamp", "negative output headroom clamp"],
                probes=[
                    f"Save V({plus}), V({raw_node}), and V({out}); verify internal gain separately from the external clamp.",
                    f"Check MAX/MIN of V({out}) against {clamp_low:.6g} V and {clamp_high:.6g} V.",
                ],
                risks=[
                    "Reading only the external output as an ideal non-inverting gain overclaims linear behavior.",
                    "The internal node can be overdriven even when the output is bounded.",
                    "Real output stages also have recovery time and slew limits that an algebraic clamp omits.",
                ],
                output_node=out,
                input_node=plus,
                stage_interactions=[
                    "Downstream stages see the clipped/headroom-limited output, not the internal linear prediction.",
                ],
                waveform_expectations=[
                    f"V({raw_node}) should follow the internal non-inverting gain while V({out}) is bounded by the clamp rails.",
                    f"V({out}) should flatten near {clamp_low:.6g} V and {clamp_high:.6g} V under overdrive.",
                    "External closed-loop gain estimates should be smaller than the ideal internal gain once clipping occurs.",
                ],
            )
    return None


def _recognize_opamp_output_limited_inverting_amp(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for limiter in components:
        if limiter.kind != "behavioral_source" or len(limiter.nodes) < 2:
            continue
        out = limiter.nodes[0]
        if assumed_output_node and assumed_output_node != out:
            continue
        clamp = _parse_two_sided_behavioral_clamp(limiter.value)
        if clamp is None:
            continue
        raw_node, clamp_gain, clamp_low, clamp_high, clamp_kind = clamp
        if abs(clamp_gain - 1.0) > 1e-9:
            continue
        for amp in components:
            if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
                continue
            if amp.kind == "subcircuit" and "op" not in amp.value.lower():
                continue
            if amp.nodes[0] != raw_node:
                continue
            plus = amp.nodes[2]
            minus = amp.nodes[3]
            if not _is_ground(plus):
                continue
            rf = _resistor_between(components, raw_node, minus)
            if rf is None:
                continue
            rin_candidates = [
                resistor for resistor in _two_terminal(components, "resistor")
                if minus in resistor.nodes[:2] and resistor is not rf and not _ground_side(resistor)
            ]
            if not rin_candidates:
                continue
            rin = rin_candidates[0]
            inp = _other_node(rin, minus) or "input"
            rf_v = _parse_numeric_value(rf.value)
            rin_v = _parse_numeric_value(rin.value)
            gain = -rf_v / rin_v if rf_v and rin_v else None
            equations = [
                "Internal linear stage: V(raw) ~= -Vin * Rf/Rin",
                f"Output limiter: V({out}) ~= clamp(V({raw_node}), {clamp_low:.6g}, {clamp_high:.6g})",
                f"limit_low ~= {clamp_low:.6g}",
                f"limit_high ~= {clamp_high:.6g}",
                f"limited_internal_node ~= {raw_node}",
                f"limiter_expression ~= {clamp_kind}",
            ]
            if gain is not None:
                equations.append(f"internal_closed_loop_gain ~= {gain:.6g}")
            return _reading(
                topology="opamp_inverting_amp_output_limiter",
                confidence=0.88,
                summary=f"{amp.name} makes an internal inverting output {raw_node}, then {limiter.name} clamps the external output {out} between {clamp_low:.6g} V and {clamp_high:.6g} V.",
                component_roles={
                    amp.name: "high-gain error amplifier for internal inverting stage",
                    rin.name: "input resistor converting input voltage to summing-node current",
                    rf.name: "feedback resistor setting the internal linear gain",
                    limiter.name: "behavioral output headroom/clamp limiter",
                    minus: "virtual-ground summing node",
                    raw_node: "internal linear output before clamp",
                    out: "external headroom-limited output",
                },
                current_paths=[
                    f"Signal current flows {inp} -> {rin.name} -> {minus}; feedback through {rf.name} creates the internal linear output {raw_node}.",
                    f"{limiter.name} algebraically limits V({raw_node}) before presenting V({out}) to the load.",
                    "The external output no longer obeys the closed-loop gain once the internal stage exceeds the clamp rails.",
                ],
                why=[
                    "The feedback loop still explains the internal raw node as an inverting amplifier.",
                    "The B-source clamp represents output headroom or intentional clipping after the linear stage.",
                    "A gain check on the external output should be expected to fail during clipping; compare the raw node for linear gain and the output node for clamp behavior.",
                ],
                states=[],
                equations=equations,
                regions=["linear pass-through before clamp", "positive output headroom clamp", "negative output headroom clamp"],
                probes=[
                    f"Save V({inp}), V({raw_node}), and V({out}); verify internal gain separately from the external clamp.",
                    f"Check MAX/MIN of V({out}) against {clamp_low:.6g} V and {clamp_high:.6g} V.",
                ],
                risks=[
                    "Reading only the external output as an ideal op-amp gain overclaims linear behavior.",
                    "The internal node can be overdriven even when the output is bounded.",
                    "Real output stages also have recovery time and slew limits that an algebraic clamp omits.",
                ],
                output_node=out,
                input_node=inp,
                stage_interactions=[
                    "Downstream stages see the clipped/headroom-limited output, not the internal linear prediction.",
                ],
                waveform_expectations=[
                    f"V({raw_node}) should follow the internal inverting gain while V({out}) is bounded by the clamp rails.",
                    f"V({out}) should flatten near {clamp_low:.6g} V and {clamp_high:.6g} V under overdrive.",
                    "External closed-loop gain estimates should be smaller than the ideal internal gain once clipping occurs.",
                ],
            )
    return None


def _recognize_behavioral_limiter(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    number = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?[A-Za-z]*"
    signal_expr = (
        rf"(?:(?P<gain_left>{number})\s*\*\s*)?"
        rf"v\((?P<signal>[^)]+)\)"
        rf"(?:\s*\*\s*(?P<gain_right>{number}))?"
    )
    nested_patterns = [
        re.compile(
            rf"v\s*=\s*max\(\s*min\(\s*{signal_expr}\s*,\s*(?P<high>{number})\s*\)\s*,\s*(?P<low>{number})\s*\)",
            re.IGNORECASE,
        ),
        re.compile(
            rf"v\s*=\s*max\(\s*(?P<low>{number})\s*,\s*min\(\s*{signal_expr}\s*,\s*(?P<high>{number})\s*\)\s*\)",
            re.IGNORECASE,
        ),
        re.compile(
            rf"v\s*=\s*min\(\s*max\(\s*{signal_expr}\s*,\s*(?P<low>{number})\s*\)\s*,\s*(?P<high>{number})\s*\)",
            re.IGNORECASE,
        ),
        re.compile(
            rf"v\s*=\s*min\(\s*(?P<high>{number})\s*,\s*max\(\s*{signal_expr}\s*,\s*(?P<low>{number})\s*\)\s*\)",
            re.IGNORECASE,
        ),
    ]
    pattern = re.compile(
        rf"v\s*=\s*limit\(\s*"
        rf"{signal_expr}"
        rf"\s*,\s*(?P<low>{number})\s*,\s*(?P<high>{number})\s*\)",
        re.IGNORECASE,
    )
    for source in components:
        if source.kind != "behavioral_source" or len(source.nodes) < 2:
            continue
        out = source.nodes[0]
        if assumed_output_node and assumed_output_node != out:
            continue
        for nested_pattern in nested_patterns:
            nested_match = nested_pattern.search(source.value)
            if not nested_match:
                continue
            gain_text = nested_match.groupdict().get("gain_left") or nested_match.groupdict().get("gain_right") or "1"
            gain = _parse_numeric_value(gain_text)
            low = _parse_numeric_value(nested_match.group("low"))
            high = _parse_numeric_value(nested_match.group("high"))
            if gain is None or low is None or high is None:
                continue
            clamp_low = min(low, high)
            clamp_high = max(low, high)
            signal = nested_match.group("signal").strip()
            component_roles = {
                source.name: "LTspice behavioral nested max/min clamp source",
                signal: "limited input signal",
                out: "behavioral limiter output node",
            }
            return _reading(
                topology="behavioral_limiter",
                confidence=0.85,
                summary=f"{source.name} is a nested max/min two-sided clamp: V({out}) ~= clamp({gain:.6g}*V({signal}), {clamp_low:.6g}, {clamp_high:.6g}).",
                component_roles=component_roles,
                current_paths=[
                    f"{source.name} drives {out} from nested LTspice max()/min() algebra.",
                    "The inner function enforces one rail and the outer function enforces the other, making a two-sided limiter.",
                ],
                why=[
                    "Nested max(min(x, high), low) and min(max(x, low), high) are algebraic forms of clamp(x, low, high).",
                    f"Inside the unclipped range the output follows the scaled input expression; the input gain is about {gain:.6g}.",
                    "Outside the range the output dwells at the lower or upper clamp rail.",
                ],
                states=[],
                equations=[
                    f"Behavioral limiter: V({out}) ~= clamp({gain:.6g}*V({signal}), {clamp_low:.6g}, {clamp_high:.6g})",
                    f"input_gain ~= {gain:.6g}",
                    f"limit_low ~= {clamp_low:.6g}",
                    f"limit_high ~= {clamp_high:.6g}",
                    "nested_max_min_clamp ~= true",
                ],
                regions=["lower saturation", "linear pass-through region", "upper saturation"],
                probes=[
                    f"Save V({signal}) and V({out}); verify both nested clamp rails and the middle linear region.",
                    "Check MAX/MIN .measure values because max/min nesting often hides the limiter in expression syntax.",
                ],
                risks=[
                    "Nested max/min clamp expressions are easy to misread as one-sided limiters if only the outer function is inspected.",
                    "The two clamp corners have slope discontinuities and can still affect convergence in feedback loops.",
                    "Downstream stages see the bounded signal, not the upstream overdrive.",
                ],
                output_node=out,
                input_node=signal,
                stage_interactions=[
                    "Downstream stages see a two-sided bounded signal even though no explicit limit() call is present.",
                ],
                waveform_expectations=[
                    f"V({out}) should remain between about {clamp_low:.6g} V and {clamp_high:.6g} V.",
                    f"In the middle region V({out}) should follow about {gain:.6g}*V({signal}).",
                    "The waveform should show flat dwell near both nested clamp rails under overdrive.",
                ],
            )
        match = pattern.search(source.value)
        if not match:
            continue
        gain_text = match.group("gain_left") or match.group("gain_right") or "1"
        gain = _parse_numeric_value(gain_text)
        low = _parse_numeric_value(match.group("low"))
        high = _parse_numeric_value(match.group("high"))
        if gain is None or low is None or high is None:
            continue
        clamp_low = min(low, high)
        clamp_high = max(low, high)
        signal = match.group("signal").strip()
        component_roles = {
            source.name: "LTspice behavioral limit() clamp source",
            signal: "limited input signal",
            out: "behavioral limiter output node",
        }
        return _reading(
            topology="behavioral_limiter",
            confidence=0.84,
            summary=f"{source.name} limits {gain:.6g}*V({signal}) into V({out}) between {clamp_low:.6g} V and {clamp_high:.6g} V.",
            component_roles=component_roles,
            current_paths=[
                f"{source.name} drives {out} from an algebraic LTspice limit() expression.",
                "Below the lower clamp and above the upper clamp, the source saturates instead of following the input linearly.",
            ],
            why=[
                "limit(x, low, high) is an explicit behavioral saturation nonlinearity.",
                f"Inside the unclipped range the output follows the scaled input expression; the input gain is about {gain:.6g}.",
                "Outside the range the output dwells at the clamp rails, so output amplitude no longer tracks input amplitude.",
            ],
            states=[],
            equations=[
                f"Behavioral limiter: V({out}) ~= clamp({gain:.6g}*V({signal}), {clamp_low:.6g}, {clamp_high:.6g})",
                f"input_gain ~= {gain:.6g}",
                f"limit_low ~= {clamp_low:.6g}",
                f"limit_high ~= {clamp_high:.6g}",
            ],
            regions=["lower saturation", "linear pass-through region", "upper saturation"],
            probes=[
                f"Save V({signal}) and V({out}); verify the output follows the scaled input only between the clamp rails.",
                "Check MAX/MIN .measure values to confirm both clamp rails are reached when the input overdrives.",
            ],
            risks=[
                "Hard behavioral clamps are continuous but have slope discontinuities at the rails.",
                "A clamp can hide downstream overdrive by silently limiting amplitude.",
                "Real limiters may need output impedance, bandwidth, or recovery behavior that a pure B-source omits.",
            ],
            output_node=out,
            input_node=signal,
            stage_interactions=[
                "Downstream stages see a bounded signal even when the upstream input keeps increasing.",
            ],
            waveform_expectations=[
                f"V({out}) should remain between about {clamp_low:.6g} V and {clamp_high:.6g} V.",
                f"In the middle region V({out}) should follow about {gain:.6g}*V({signal}).",
                "The waveform should show flat dwell near the clamp rails under overdrive.",
            ],
        )
    return None


def _parse_two_sided_behavioral_clamp(value: str) -> tuple[str, float, float, float, str] | None:
    number = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?[A-Za-z]*"
    signal_expr = (
        rf"(?:(?P<gain_left>{number})\s*\*\s*)?"
        rf"v\((?P<signal>[^)]+)\)"
        rf"(?:\s*\*\s*(?P<gain_right>{number}))?"
    )
    patterns: list[tuple[str, re.Pattern[str]]] = [
        ("limit", re.compile(
            rf"v\s*=\s*limit\(\s*{signal_expr}\s*,\s*(?P<low>{number})\s*,\s*(?P<high>{number})\s*\)",
            re.IGNORECASE,
        )),
        ("nested_max_min", re.compile(
            rf"v\s*=\s*max\(\s*min\(\s*{signal_expr}\s*,\s*(?P<high>{number})\s*\)\s*,\s*(?P<low>{number})\s*\)",
            re.IGNORECASE,
        )),
        ("nested_max_min", re.compile(
            rf"v\s*=\s*max\(\s*(?P<low>{number})\s*,\s*min\(\s*{signal_expr}\s*,\s*(?P<high>{number})\s*\)\s*\)",
            re.IGNORECASE,
        )),
        ("nested_min_max", re.compile(
            rf"v\s*=\s*min\(\s*max\(\s*{signal_expr}\s*,\s*(?P<low>{number})\s*\)\s*,\s*(?P<high>{number})\s*\)",
            re.IGNORECASE,
        )),
        ("nested_min_max", re.compile(
            rf"v\s*=\s*min\(\s*(?P<high>{number})\s*,\s*max\(\s*{signal_expr}\s*,\s*(?P<low>{number})\s*\)\s*\)",
            re.IGNORECASE,
        )),
    ]
    for kind, pattern in patterns:
        match = pattern.search(value)
        if not match:
            continue
        gain_text = match.groupdict().get("gain_left") or match.groupdict().get("gain_right") or "1"
        gain = _parse_numeric_value(gain_text)
        low = _parse_numeric_value(match.group("low"))
        high = _parse_numeric_value(match.group("high"))
        signal = (match.groupdict().get("signal") or "").strip()
        if not signal or gain is None or low is None or high is None:
            continue
        return signal, gain, min(low, high), max(low, high), kind
    return None


def _recognize_opamp_comparator(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    def dc_reference_node(node: str) -> bool:
        if _is_ground(node):
            return True
        for source in _two_terminal(components, "voltage_source"):
            if node not in source.nodes[:2] or not any(_is_ground(item) for item in source.nodes[:2]):
                continue
            value = source.value.strip().lower()
            if value.startswith("dc ") or re.match(r"^[-+]?(?:\d+(?:\.\d*)?|\.\d+)", value):
                return True
        return False

    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        if amp.kind == "vcvs":
            gain = _parse_numeric_value(amp.value)
            if gain is None or abs(gain) < 1e3:
                continue
        if assumed_output_node and assumed_output_node != amp.nodes[0]:
            continue
        out = amp.nodes[0]
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        if plus == minus:
            continue
        feedback_inputs = [node for node in (plus, minus) if not _is_ground(node)]
        has_feedback = any(
            any(_between(component, out, node) for node in feedback_inputs)
            for component in _two_terminal(components)
            if component.name != amp.name
        )
        if has_feedback:
            continue
        if _is_ground(plus) and _is_ground(minus):
            continue
        plus_is_reference = dc_reference_node(plus)
        minus_is_reference = dc_reference_node(minus)
        if plus_is_reference and not minus_is_reference:
            signal = minus
            reference = plus
        elif minus_is_reference and not plus_is_reference:
            signal = plus
            reference = minus
        else:
            signal = plus
            reference = minus
        non_inverting = signal == plus
        output_sense = "high when input exceeds reference" if non_inverting else "low when input exceeds reference"
        load = _resistor_to_ground(components, out)
        component_roles = {
            amp.name: "open-loop high-gain comparator element",
            signal: "signal input being compared",
            reference: "threshold/reference input",
            out: "comparator output node",
        }
        if load is not None:
            component_roles[load.name] = "output load / observation path"
        return _reading(
            topology="opamp_comparator",
            confidence=0.82,
            summary=f"{amp.name} is used open-loop as a comparator: {out} switches {output_sense} between {signal} and reference {reference}.",
            component_roles=component_roles,
            current_paths=[
                "Comparator input current is ideally tiny; the circuit is read by voltage comparison, not by feedback current balance.",
                f"With no negative or positive feedback path from {out} to the inputs, {amp.name} runs open-loop and saturates toward an output state.",
            ],
            why=[
                "Open-loop gain turns the sign of V+ - V- into a large output transition.",
                "Unlike a Schmitt trigger, there is no feedback-created hysteresis; the switching threshold is the reference input.",
                "Unlike a linear op-amp amplifier, there is no resistor network setting a closed-loop gain.",
            ],
            states=[],
            equations=[
                "Comparator decision: sign(V+ - V-) selects output state",
                f"Polarity: {output_sense}",
                "No hysteresis unless explicit positive feedback is present",
            ],
            regions=["input below threshold", "input above threshold", "transition/metastable region near threshold"],
            probes=[
                f"Run a slow ramp or sine and verify V({out}) switches as V({signal}) crosses V({reference}).",
                "Compare rising and falling thresholds; without positive feedback they should be nearly the same in the ideal model.",
            ],
            risks=[
                "A real op amp used as a comparator can recover slowly from saturation.",
                "Noise near the threshold causes chatter without hysteresis.",
                "Input common-mode range and output swing limits still matter.",
            ],
            output_node=out,
            input_node=signal,
            stage_interactions=[
                "The comparator turns an analog crossing into a logic-like signal for downstream stages.",
                "If downstream logic needs clean edges, add hysteresis or a proper comparator output stage.",
            ],
            waveform_expectations=[
                f"V({out}) should switch {output_sense} as V({signal}) crosses V({reference}).",
                "The switching threshold should be single-valued rather than hysteretic unless feedback is added.",
                "Output dwell levels should be separated clearly compared with input noise.",
            ],
        )
    return None


def _recognize_opamp_inverting_active_lowpass(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        out = amp.nodes[0]
        if assumed_output_node and assumed_output_node != out:
            continue
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        if not _is_ground(plus):
            continue
        rf = _resistor_between(components, out, minus)
        cf = _capacitor_between(components, out, minus)
        if rf is None or cf is None:
            continue
        rin_candidates = [
            resistor for resistor in _two_terminal(components, "resistor")
            if minus in resistor.nodes[:2] and resistor is not rf and not _ground_side(resistor)
        ]
        if not rin_candidates:
            continue
        rin = rin_candidates[0]
        inp = _other_node(rin, minus)
        if inp is None:
            continue
        rf_v = _parse_numeric_value(rf.value)
        rin_v = _parse_numeric_value(rin.value)
        cf_v = _parse_numeric_value(cf.value)
        gain = -rf_v / rin_v if rf_v and rin_v else None
        if gain is not None and abs(gain) > 100.0:
            continue
        pole = 1.0 / (2.0 * math.pi * rf_v * cf_v) if rf_v and cf_v and rf_v * cf_v > 0 else None
        equations = [
            "Feedback network: Rf||Cf",
            "Inverting active low-pass: Zf(s) = Rf || 1/(s*Cf)",
            "Transfer: Vout/Vin ~= -Zf(s)/Rin",
            "Low-frequency gain: Vout/Vin ~= -Rf/Rin",
            "Virtual ground: op amp drives output so the inverting node stays near 0 V",
        ]
        if gain is not None:
            equations.append(f"low_frequency_gain ~= {gain:.6g}")
            equations.append(f"closed_loop_gain ~= {gain:.6g}")
        if pole is not None:
            equations.append(f"pole_frequency ~= {pole:.6g} Hz")
        return _reading(
            topology="opamp_inverting_active_lowpass",
            confidence=0.91,
            summary=f"{rin.name} feeds virtual-ground node {minus}; {rf.name} in parallel with {cf.name} makes the feedback impedance frequency dependent, so {out} is an inverting first-order active low-pass.",
            component_roles={
                amp.name: "high-gain op-amp forcing the summing node toward virtual ground",
                rin.name: "input resistor converting input voltage to summing-node current",
                rf.name: "low-frequency feedback resistor setting passband gain",
                cf.name: "feedback capacitor that lowers feedback impedance at high frequency",
                minus: "virtual-ground summing node",
                plus: "grounded non-inverting reference",
                inp: "signal input",
                out: "inverted low-pass output",
            },
            current_paths=[
                f"At low frequency, input current from {inp} through {rin.name} is balanced mainly by feedback current through {rf.name}.",
                f"At high frequency, {cf.name} carries more feedback current, reducing |Zf| and therefore reducing closed-loop gain.",
                f"The op amp output moves with inverted polarity to keep {minus} near virtual ground.",
            ],
            why=[
                "The capacitor is in the feedback path, so it changes the feedback impedance rather than shunting the input directly.",
                "Because Zf falls as frequency rises, the magnitude of -Zf/Rin rolls off at about 20 dB/dec above the pole.",
                "The low-frequency sign remains inverted because current entering the summing node must be balanced by opposite output motion.",
            ],
            states=[f"v_{cf.name}: feedback capacitor voltage", f"v_{minus}: virtual-ground error voltage"],
            equations=equations,
            regions=["low-frequency inverting passband", "corner near 1/(2*pi*Rf*Cf)", "high-frequency -20 dB/dec rolloff"],
            probes=[
                f"Run .ac and verify V({out})/V({inp}) is inverted in the passband.",
                f"Check gain near the pole against 1/sqrt(2) of the low-frequency magnitude.",
                f"Probe V({minus}) to verify the summing node remains small while the op amp is linear.",
            ],
            risks=[
                "Finite op-amp gain-bandwidth adds extra poles and phase lag beyond the ideal first-order model.",
                "Input source resistance adds to Rin and shifts the gain.",
                "Large signals can hit slew-rate or output-swing limits even when the small-signal AC shape is correct.",
            ],
            output_node=out,
            input_node=inp,
            stage_interactions=[
                "The previous stage sees a resistive input at low frequency, while the next stage sees an inverted bandwidth-limited signal.",
                "The feedback capacitor should be interpreted with the loop, not as a standalone shunt capacitor.",
            ],
            waveform_expectations=[
                f"Low-frequency V({out})/V({inp}) should be negative with magnitude set by Rf/Rin.",
                f"Gain should be about 3 dB down near the detected pole and then fall with frequency.",
                f"V({minus}) should remain near virtual ground compared with V({inp}) and V({out}).",
            ],
        )
    return None


def _recognize_opamp_feedback_compensation(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        out = amp.nodes[0] if not assumed_output_node else assumed_output_node
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        rf = _resistor_between(components, out, minus)
        cf = _capacitor_between(components, out, minus)
        if not (rf and cf):
            continue
        rg = _resistor_to_ground(components, minus)
        rin_candidates = [
            resistor for resistor in _two_terminal(components, "resistor")
            if minus in resistor.nodes[:2] and resistor is not rf and not _ground_side(resistor)
        ]
        rf_v = _parse_numeric_value(rf.value)
        cf_v = _parse_numeric_value(cf.value)
        fp = 1.0 / (2.0 * math.pi * rf_v * cf_v) if rf_v and cf_v and rf_v * cf_v > 0 else None
        equations = [
            "Feedback capacitor forms a loop-compensation pole/zero in the feedback path, not a standalone input RC filter.",
            "Feedback impedance: Zf(s) = Rf || 1/(s*Cf)",
        ]
        if rg and not _is_ground(plus):
            rg_v = _parse_numeric_value(rg.value)
            gain = 1.0 + rf_v / rg_v if rf_v and rg_v else None
            equations.append("Low-frequency non-inverting gain: Vout/Vin ~= 1 + Rf/Rg")
            if gain is not None:
                equations.append(f"low_frequency_gain ~= {gain:.6g}")
        elif rin_candidates and _is_ground(plus):
            rin = rin_candidates[0]
            rin_v = _parse_numeric_value(rin.value)
            gain = -rf_v / rin_v if rf_v and rin_v else None
            equations.append("Low-frequency inverting gain: Vout/Vin ~= -Rf/Rin")
            if gain is not None:
                equations.append(f"low_frequency_gain ~= {gain:.6g}")
        if fp is not None:
            equations.append(f"feedback_pole ~= {fp:.6g} Hz")
        return _reading(
            topology="opamp_feedback_compensation",
            confidence=0.9,
            summary=f"{cf.name} is in parallel with feedback resistor {rf.name}; it shapes loop gain/closed-loop bandwidth rather than acting as an input signal filter.",
            component_roles={
                amp.name: "high-gain error amplifier",
                rf.name: "low-frequency feedback path",
                cf.name: "frequency-dependent feedback/compensation path",
                minus: "summing or inverting feedback node",
                plus: "non-inverting reference/input node",
                out: "feedback-controlled output node",
            },
            current_paths=[
                f"At low frequency feedback current mainly flows through {rf.name}.",
                f"At high frequency {cf.name} provides a lower-impedance feedback path from {out} to {minus}.",
            ],
            why=[
                "The capacitor is connected around the amplifier, so it changes loop gain and phase margin instead of merely shunting an input node.",
                "Experience rule: classify an RC by its terminals. RC from output to summing node is compensation; RC from signal node to ground is a signal filter.",
                "More high-frequency feedback usually lowers closed-loop bandwidth and can improve stability or reduce noise gain.",
            ],
            states=[f"v_{minus}: summing-node error voltage", f"v_{cf.name}: feedback capacitor voltage"],
            equations=equations,
            regions=["low-frequency resistor-defined gain", "transition around feedback pole", "high-frequency capacitive feedback region"],
            probes=[
                f"Run .ac and compare V({out}) gain/phase with and without {cf.name}.",
                f"Probe V({minus}) to verify the summing node remains small in the linear region.",
            ],
            risks=[
                "Too much compensation can slow response and create large phase lag with load capacitance.",
                "A compensation capacitor across RF is not interchangeable with an input low-pass capacitor.",
            ],
            output_node=out,
            input_node=plus,
            stage_interactions=[
                "The feedback network is part of the amplifier loop, so its effect depends on op-amp gain bandwidth and load.",
                "The same physical capacitor value means different things depending on whether it is in the feedback path or at a signal node.",
            ],
            )
    return None


def _recognize_opamp_inverting_integrator(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        out = amp.nodes[0] if not assumed_output_node else assumed_output_node
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        if not _is_ground(plus):
            continue
        cf = _capacitor_between(components, out, minus)
        if cf is None:
            continue
        input_resistors = []
        for resistor in _two_terminal(components, "resistor"):
            if minus not in resistor.nodes[:2]:
                continue
            if _between(resistor, out, minus) or _ground_side(resistor):
                continue
            input_node = _other_node(resistor, minus)
            if input_node:
                input_resistors.append((resistor, input_node))
        if not input_resistors:
            continue
        rin, inp = input_resistors[0]
        leak = _resistor_between(components, out, minus)
        rin_v = _parse_numeric_value(rin.value)
        cf_v = _parse_numeric_value(cf.value)
        ti = rin_v * cf_v if rin_v and cf_v else None
        equations = [
            "Inverting integrator transfer: Vout/Vin ~= -1/(s*Rin*Cf)",
            "Time-domain relation: dVout/dt ~= -Vin/(Rin*Cf)",
            "The summing node is held near virtual ground by feedback while input current charges Cf.",
        ]
        if ti is not None:
            equations.append(f"detected_integration_time_constant ~= {ti:.6g} s")
        if leak is not None:
            equations.append("Leak resistor limits DC gain: Zf(s) = Rleak || 1/(s*Cf)")
        roles = {
            amp.name: "high-gain op-amp forcing the summing node near virtual ground",
            rin.name: "input resistor converting input voltage into summing-node current",
            cf.name: "feedback capacitor integrating the input current",
            minus: "inverting summing node / virtual ground",
            plus: "ground/reference input",
            out: "integrated output node",
        }
        if leak is not None:
            roles[leak.name] = "DC leak/stabilization resistor preventing unlimited offset integration"
        return _reading(
            topology="opamp_inverting_integrator",
            confidence=0.89,
            summary=f"{rin.name} drives current into summing node {minus}; feedback capacitor {cf.name} integrates that current, producing inverted integrated output {out}.",
            component_roles=roles,
            current_paths=[
                f"Input current flows through {rin.name} into summing node {minus}.",
                f"The op amp moves {out} so nearly the same current flows through feedback capacitor {cf.name}.",
                f"Because capacitor current is C*dV/dt, output slope is proportional to negative input voltage.",
            ] + ([f"{leak.name} carries DC/leak current so offsets do not integrate without bound."] if leak is not None else []),
            why=[
                "The inverting input is a virtual ground, so input voltage mainly sets resistor current.",
                "That current has nowhere to go except the feedback capacitor, forcing output voltage ramp/slope.",
                "The circuit is an integrator because output depends on accumulated capacitor charge, not instantaneous resistor ratio.",
            ],
            states=[f"v_{cf.name}: feedback capacitor/integrator state"],
            equations=equations,
            regions=["integration band", "low-frequency leak/DC limit", "op-amp output saturation if integrated too far", "finite-gain/bandwidth limit"],
            probes=[
                f"Run .ac and verify |V({out})/V({inp})| falls at about 20 dB/dec in the integration band.",
                f"Run .tran with a square/step input and verify V({out}) ramps with slope set by Rin*Cf.",
            ],
            risks=[
                "Input offset and bias current integrate unless a leak path or reset path is provided.",
                "The output saturates when the accumulated integral exceeds headroom.",
                "Finite op-amp gain-bandwidth and capacitor leakage limit the ideal 1/s behavior.",
            ],
            output_node=out,
            input_node=inp,
            stage_interactions=[
                "The previous stage sees Rin as the input load.",
                "The next stage must tolerate the integrator's DC drift and output swing limits.",
            ],
            waveform_expectations=[
                f"AC magnitude at V({out}) should fall with frequency in the integration band.",
                f"V({minus}) should remain near virtual ground while V({out}) changes.",
                "A constant input should create an output ramp until leak or saturation limits intervene.",
            ],
        )
    return None


def _recognize_opamp_inverting_summing_amp(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        out = amp.nodes[0] if not assumed_output_node else assumed_output_node
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        if not _is_ground(plus):
            continue
        rf = _resistor_between(components, out, minus)
        if rf is None:
            continue
        inputs: list[tuple[Component, str, float | None]] = []
        rf_v = _parse_numeric_value(rf.value)
        for resistor in _two_terminal(components, "resistor"):
            if resistor is rf or minus not in resistor.nodes[:2] or _ground_side(resistor):
                continue
            node = _other_node(resistor, minus)
            if not node:
                continue
            r_v = _parse_numeric_value(resistor.value)
            weight = rf_v / r_v if rf_v and r_v else None
            inputs.append((resistor, node, weight))
        if len(inputs) < 2:
            continue
        roles = {
            amp.name: "high-gain op-amp holding the summing node near virtual ground",
            rf.name: "feedback resistor converting total summing current into output voltage",
            minus: "virtual-ground summing node where input currents add",
            plus: "ground/reference input",
            out: "weighted inverted sum output",
        }
        equations = [
            "Virtual ground: V- ~= 0",
            "KCL at summing node: sum(Vi/Ri) + Vout/Rf ~= 0",
            "Weighted inverting sum: Vout ~= -sum(Vi * Rf/Ri)",
        ]
        current_paths = []
        for resistor, node, weight in inputs:
            roles[resistor.name] = f"input resistor converting V({node}) into summing current"
            roles[node] = f"summing input through {resistor.name}"
            current_paths.append(f"Input current flows from {node} through {resistor.name} into summing node {minus}.")
            if weight is not None:
                equations.append(f"weight_{node}_via_{resistor.name} ~= {weight:.6g}")
        current_paths.append(f"Feedback current flows between {out} and {minus} through {rf.name} to balance the sum of input currents.")
        return _reading(
            topology="opamp_inverting_summing_amp",
            confidence=0.9,
            summary=f"{amp.name} holds {minus} near virtual ground; {len(inputs)} input currents sum through separate resistors and {rf.name} converts the total into inverted output {out}.",
            component_roles=roles,
            current_paths=current_paths,
            why=[
                "Each input resistor turns its input voltage into a current into the same virtual-ground node.",
                "Kirchhoff current law at the summing node adds those currents algebraically.",
                "The feedback resistor forces the output to be the negative weighted sum, with weights set by Rf/Ri.",
            ],
            states=[],
            equations=equations,
            regions=["linear summing operation if output swing and op-amp bandwidth are valid", "clipping if the weighted sum exceeds output headroom"],
            probes=[
                f"Probe V({minus}) to verify virtual ground.",
                f"Compare V({out}) against -sum(Vi*Rf/Ri) for the input nodes.",
            ],
            risks=[
                "Each input source sees its own Rin as input impedance.",
                "Input offsets and bias currents create output error through the feedback resistor.",
                "Large weighted sums clip even if each input is individually small.",
            ],
            output_node=out,
            input_node=inputs[0][1],
            stage_interactions=[
                "The previous stages are isolated from each other by their input resistors but share the summing node current balance.",
                "The next stage sees a single combined waveform whose frequency content is the weighted sum of all inputs.",
            ],
            waveform_expectations=[
                f"V({out}) should match the negative weighted sum of the input nodes.",
                f"V({minus}) should remain near virtual ground while the summed output moves.",
                "Changing one input changes only its weighted contribution to the output.",
            ],
        )
    return None


def _recognize_opamp_difference_amp(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        out = amp.nodes[0] if not assumed_output_node else assumed_output_node
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        if _is_ground(plus):
            continue
        rf = _resistor_between(components, out, minus)
        if rf is None:
            continue
        minus_inputs = [
            resistor for resistor in _two_terminal(components, "resistor")
            if resistor is not rf and minus in resistor.nodes[:2] and not _ground_side(resistor)
        ]
        plus_inputs = [
            resistor for resistor in _two_terminal(components, "resistor")
            if plus in resistor.nodes[:2] and not _ground_side(resistor)
        ]
        plus_return = _resistor_to_ground(components, plus)
        if not minus_inputs or not plus_inputs or plus_return is None:
            continue
        rin_m = minus_inputs[0]
        rin_p = plus_inputs[0]
        vm = _other_node(rin_m, minus)
        vp = _other_node(rin_p, plus)
        if not vm or not vp:
            continue
        rf_v = _parse_numeric_value(rf.value)
        rin_m_v = _parse_numeric_value(rin_m.value)
        rin_p_v = _parse_numeric_value(rin_p.value)
        rret_v = _parse_numeric_value(plus_return.value)
        gain_m = rf_v / rin_m_v if rf_v and rin_m_v else None
        gain_p = rret_v / rin_p_v if rret_v and rin_p_v else None
        equations = [
            "Difference amplifier balances both op-amp inputs through matched resistor ratios.",
            "If Rf/Rin_minus = Rreturn/Rin_plus = k, then Vout ~= k*(Vplus_in - Vminus_in)",
            "The inverting side subtracts Vminus_in; the non-inverting divider scales Vplus_in to the same closed-loop ratio.",
        ]
        if gain_m is not None:
            equations.append(f"minus_side_gain ~= {gain_m:.6g}")
        if gain_p is not None:
            equations.append(f"plus_side_ratio ~= {gain_p:.6g}")
        if gain_m is not None and gain_p is not None:
            equations.append(f"gain_ratio_mismatch ~= {abs(gain_m - gain_p) / max(abs(gain_m), abs(gain_p), 1e-24):.6g}")
        return _reading(
            topology="opamp_difference_amp",
            confidence=0.86,
            summary=f"{amp.name} uses matched resistor networks around {plus}/{minus}; output {out} amplifies the difference between {vp} and {vm} rather than either input alone.",
            component_roles={
                amp.name: "high-gain op-amp forcing the two input nodes together through feedback",
                rf.name: "feedback resistor setting the inverting-side gain",
                rin_m.name: "minus/input resistor feeding the subtracting input",
                rin_p.name: "plus/input resistor feeding the non-inverting divider",
                plus_return.name: "plus/input-divider return resistor matching the minus-side gain ratio",
                plus: "non-inverting divider node",
                minus: "inverting feedback node",
                vp: "positive input signal for subtraction",
                vm: "negative input signal for subtraction",
                out: "difference-amplifier output node",
            },
            current_paths=[
                f"{vm} drives current through {rin_m.name} into the inverting node; {rf.name} provides feedback current from {out}.",
                f"{vp} is divided by {rin_p.name}/{plus_return.name} into the non-inverting node {plus}.",
                "The op amp moves the output until the inverting node follows the scaled non-inverting node.",
            ],
            why=[
                "Matched resistor ratios make the plus-side scaling and minus-side feedback gain cancel into a clean subtraction.",
                "Common-mode signals cancel only as well as the resistor ratios match.",
                "The circuit reads a voltage difference, so interpreting either input alone overclaims the topology.",
            ],
            states=[],
            equations=equations,
            regions=["linear differential amplification", "common-mode rejection limited by resistor matching", "output clipping if differential or common-mode range is too large"],
            probes=[
                f"Save V({vp}), V({vm}), and V({out}); verify Vout follows the weighted difference.",
                f"Drive both inputs together to estimate common-mode feedthrough from resistor mismatch.",
            ],
            risks=[
                "CMRR depends strongly on resistor matching.",
                "Input common-mode range and output swing still limit real op-amp behavior.",
                "Source impedances add to the nominal input resistors and upset the ratios.",
            ],
            output_node=out,
            input_node=vp,
            stage_interactions=[
                "The previous stages see finite input resistances on both signal paths.",
                "The following stage receives a differential measurement with common-mode residue set by resistor ratio error.",
            ],
            waveform_expectations=[
                f"V({out}) should follow a scaled V({vp}) - V({vm}) waveform.",
                f"V({plus}) and V({minus}) should track each other during linear feedback operation.",
                "Equal inputs should largely cancel if the resistor ratios are matched.",
            ],
        )
    return None


def _recognize_opamp_transimpedance_amp(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        out = amp.nodes[0] if not assumed_output_node else assumed_output_node
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        if not _is_ground(plus):
            continue
        rf = _resistor_between(components, out, minus)
        if rf is None:
            continue
        input_source = None
        source_direction = ""
        for source in _two_terminal(components, "current_source"):
            if minus not in source.nodes[:2]:
                continue
            other = _other_node(source, minus)
            if other is None or not _is_ground(other):
                continue
            input_source = source
            source_direction = "into_summing_node" if _is_ground(source.nodes[0]) else "out_of_summing_node"
            break
        if input_source is None:
            continue
        cf = _capacitor_between(components, out, minus)
        rf_v = _parse_numeric_value(rf.value)
        equations = [
            "Transimpedance relation: Vout ~= -Iin*Rf for current injected into the summing node",
            "The op amp holds the input node near virtual ground so input current flows through feedback.",
            "Feedback resistor converts current to voltage; feedback capacitor, if present, limits bandwidth/noise gain.",
        ]
        if rf_v is not None:
            equations.append(f"transimpedance_gain_ohm ~= {rf_v:.6g}")
        roles = {
            amp.name: "high-gain op-amp holding the current-input node near virtual ground",
            input_source.name: "input current source / photodiode-like signal current",
            rf.name: "feedback resistor converting input current into output voltage",
            minus: "current-input summing node / virtual ground",
            plus: "ground/reference input",
            out: "transimpedance output node",
        }
        if cf is not None:
            roles[cf.name] = "feedback capacitor for bandwidth/noise/stability compensation"
        current_paths = [
            f"Signal current from {input_source.name} enters or leaves summing node {minus}.",
            f"The op amp drives {out} so feedback current through {rf.name} balances that input current.",
        ]
        if cf is not None:
            current_paths.append(f"At higher frequency, {cf.name} shares feedback current and rolls off the transimpedance.")
        return _reading(
            topology="opamp_transimpedance_amp",
            confidence=0.88,
            summary=f"{amp.name} keeps current-input node {minus} near virtual ground; {rf.name} converts input current from {input_source.name} into output voltage at {out}.",
            component_roles=roles,
            current_paths=current_paths,
            why=[
                "The input signal is current, not voltage, so the useful gain has units of ohms.",
                "Virtual ground keeps the current-source node nearly fixed, making the current flow through the feedback impedance.",
                "The output voltage is whatever is required to balance input current through the feedback path.",
            ],
            states=[] if cf is None else [f"v_{cf.name}: feedback compensation capacitor voltage"],
            equations=equations + [f"input_current_orientation = {source_direction}"],
            regions=["linear transimpedance operation", "bandwidth/noise rolloff if feedback capacitance is present", "output saturation if input current exceeds headroom/Rf"],
            probes=[
                f"Save I({input_source.name}) and V({out}); verify Vout follows the expected transimpedance sign and magnitude.",
                f"Probe V({minus}) to confirm the current-input node stays near virtual ground.",
            ],
            risks=[
                "Input capacitance and feedback capacitance set stability and bandwidth.",
                "Large photocurrent/input current saturates the output at Iin*Rf.",
                "Bias current and resistor noise become output voltage errors.",
            ],
            output_node=out,
            input_node=minus,
            stage_interactions=[
                "The previous stage is a current source or sensor; the summing node should not be treated as a voltage input.",
                "The next stage receives a voltage proportional to sensor current.",
            ],
            waveform_expectations=[
                f"V({out}) should match the signed transimpedance conversion of I({input_source.name}).",
                f"V({minus}) should remain near virtual ground while the output moves.",
                "With feedback capacitance, high-frequency transimpedance should roll off.",
            ],
        )
    return None


def _recognize_opamp_precision_rectifier(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        drive = amp.nodes[0]
        plus = amp.nodes[2]
        out = amp.nodes[3]
        if _is_ground(plus) or _is_ground(out) or drive == out:
            continue
        if assumed_output_node and out != assumed_output_node:
            continue
        load = _resistor_to_ground(components, out)
        if load is None:
            continue
        rectifier_diode = None
        for diode in _two_terminal(components, "diode"):
            anode, cathode = diode.nodes[:2]
            if anode == drive and cathode == out:
                rectifier_diode = diode
                break
        if rectifier_diode is None:
            continue
        return _reading(
            topology="opamp_precision_rectifier",
            confidence=0.86,
            summary=f"{amp.name} drives diode {rectifier_diode.name} inside the feedback loop, so output {out} follows positive input {plus} without losing an external diode drop.",
            component_roles={
                amp.name: "high-gain error amplifier that supplies diode forward voltage inside feedback",
                rectifier_diode.name: "unidirectional feedback/output path for positive half-cycles",
                load.name: "load/discharge path holding output near zero when diode is off",
                drive: "internal op-amp drive node that swings by a diode drop beyond the real output",
                plus: "signal input for positive precision rectification",
                out: "precision half-wave rectified output and feedback node",
            },
            current_paths=[
                f"Positive input: {amp.name} drives {drive} high enough to forward-bias {rectifier_diode.name}, closing feedback from {out} to the inverting input.",
                f"With feedback closed, {out} follows {plus} even for signals smaller than a normal diode drop.",
                f"Negative input: {rectifier_diode.name} is reverse-biased and {load.name} pulls {out} back toward ground.",
            ],
            why=[
                "The diode is inside the feedback loop, so the op amp output supplies the diode drop instead of subtracting it from the external output.",
                "The circuit is nonlinear: feedback exists only while the diode conducts.",
                "Experience rule: a diode between op-amp internal output and feedback output is an active rectifier/super-diode motif, not a passive rectifier.",
            ],
            states=[],
            equations=["Positive half-cycle: Vout ~= Vin", "Negative half-cycle: Vout ~= 0", "Op-amp drive node ~= Vout + Vd while diode conducts"],
            regions=["positive conducting closed-loop region", "negative diode-off open-loop recovery region", "slew/recovery limit in real op amps"],
            probes=[
                f"Drive a small sine and verify V({out}) follows only the positive half-cycle of V({plus}).",
                f"Probe V({drive}) to see the op amp output move by about a diode drop beyond V({out}) while conducting.",
            ],
            risks=[
                "Real op-amps can recover slowly from the diode-off open-loop interval.",
                "Input frequency is limited by slew rate, diode charge, and op-amp bandwidth.",
                "A load or following stage that pulls the output can disturb the off-state clamp.",
            ],
            output_node=out,
            input_node=plus,
            stage_interactions=[
                "The op amp/diode pair turns a small bipolar signal into a unipolar signal for later filtering or measurement.",
                "The load and any following capacitance affect off-state discharge and recovery.",
            ],
            waveform_expectations=[
                f"V({out}) should track the positive half of V({plus}) with little diode-drop loss.",
                f"V({out}) should remain near zero on negative input half-cycles.",
                f"V({drive}) should exceed V({out}) by a diode drop while {rectifier_diode.name} conducts.",
            ],
        )
    return None


def _recognize_opamp_inverting_active_highpass(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        out = amp.nodes[0]
        if assumed_output_node and assumed_output_node != out:
            continue
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        if not _is_ground(plus):
            continue
        rf = _resistor_between(components, out, minus)
        if rf is None:
            continue
        for rin in _two_terminal(components, "resistor"):
            if rin is rf or minus not in rin.nodes[:2] or _ground_side(rin):
                continue
            coupling_node = _other_node(rin, minus)
            if coupling_node is None:
                continue
            for cin in _two_terminal(components, "capacitor"):
                if coupling_node not in cin.nodes[:2]:
                    continue
                if minus in cin.nodes[:2] or out in cin.nodes[:2] or _ground_side(cin):
                    continue
                inp = _other_node(cin, coupling_node)
                if inp is None:
                    continue
                rf_v = _parse_numeric_value(rf.value)
                rin_v = _parse_numeric_value(rin.value)
                cin_v = _parse_numeric_value(cin.value)
                gain = -rf_v / rin_v if rf_v and rin_v else None
                pole = 1.0 / (2.0 * math.pi * rin_v * cin_v) if rin_v and cin_v and rin_v * cin_v > 0 else None
                equations = [
                    "Inverting active high-pass: input impedance is Rin + 1/(s*Cin)",
                    "Transfer: Vout/Vin ~= -Rf / (Rin + 1/(s*Cin))",
                    "High-frequency gain: Vout/Vin ~= -Rf/Rin",
                    "Virtual ground: op amp drives output so the inverting node stays near 0 V",
                ]
                if gain is not None:
                    equations.append(f"high_frequency_gain ~= {gain:.6g}")
                if pole is not None:
                    equations.append(f"pole_frequency ~= {pole:.6g} Hz")
                return _reading(
                    topology="opamp_inverting_active_highpass",
                    confidence=0.88,
                    summary=f"{cin.name} AC-couples {inp} into {rin.name}; with feedback resistor {rf.name}, {amp.name} forms an inverting first-order active high-pass at {out}.",
                    component_roles={
                        amp.name: "high-gain op-amp forcing the summing node toward virtual ground",
                        cin.name: "series input capacitor blocking DC and low-frequency current",
                        rin.name: "input resistor setting high-frequency input current",
                        rf.name: "feedback resistor setting high-frequency inverting gain",
                        coupling_node: "AC-coupled input node before the input resistor",
                        minus: "virtual-ground summing node",
                        plus: "grounded non-inverting reference",
                        inp: "signal input",
                        out: "inverted high-pass output",
                    },
                    current_paths=[
                        f"At low frequency, {cin.name} impedance is high, so little current reaches {rin.name} and the output is small.",
                        f"At high frequency, {cin.name} is nearly a short and input current through {rin.name} is balanced by feedback current through {rf.name}.",
                        f"The op amp output moves with inverted polarity to keep {minus} near virtual ground.",
                    ],
                    why=[
                        "The input capacitor is in series with the signal path, so it blocks DC rather than integrating at the output.",
                        "Once capacitor impedance is small compared with Rin, the circuit becomes an ordinary inverting amplifier.",
                        "The passband sign remains inverted because summing-node current must be balanced by opposite output motion.",
                    ],
                    states=[f"v_{cin.name}: input coupling capacitor voltage", f"v_{minus}: virtual-ground error voltage"],
                    equations=equations,
                    regions=["low-frequency blocked/DC rejection", "corner near 1/(2*pi*Rin*Cin)", "high-frequency inverting passband"],
                    probes=[
                        f"Run .ac and verify V({out})/V({inp}) rises toward the high-frequency inverting gain.",
                        f"Check gain near the pole against 1/sqrt(2) of the high-frequency magnitude.",
                        f"Probe V({minus}) to verify the summing node remains small in the passband.",
                    ],
                    risks=[
                        "Source impedance adds to Rin and shifts the high-pass pole.",
                        "Bias currents need a DC path in hardware even when the small-signal AC model looks valid.",
                        "Finite op-amp bandwidth eventually adds high-frequency rolloff after the passband.",
                    ],
                    output_node=out,
                    input_node=inp,
                    stage_interactions=[
                        "The previous stage sees a capacitive coupling load at low frequency and a resistive load in the passband.",
                        "The next stage receives an inverted signal with DC and slow drift removed.",
                    ],
                    waveform_expectations=[
                        f"Low-frequency V({out}) should be much smaller than passband output.",
                        f"High-frequency V({out})/V({inp}) should approach negative Rf/Rin.",
                        f"Gain should be about 3 dB below passband near the detected pole.",
                    ],
                )
    return None


def _recognize_opamp_inverting_differentiator(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        out = amp.nodes[0] if not assumed_output_node else assumed_output_node
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        if not _is_ground(plus):
            continue
        rf = _resistor_between(components, out, minus)
        if rf is None:
            continue
        input_caps = []
        for capacitor in _two_terminal(components, "capacitor"):
            if minus not in capacitor.nodes[:2]:
                continue
            if _between(capacitor, out, minus) or _ground_side(capacitor):
                continue
            input_node = _other_node(capacitor, minus)
            if input_node:
                input_caps.append((capacitor, input_node))
        if not input_caps:
            continue
        cin, inp = input_caps[0]
        rf_v = _parse_numeric_value(rf.value)
        cin_v = _parse_numeric_value(cin.value)
        td = rf_v * cin_v if rf_v and cin_v else None
        equations = [
            "Inverting differentiator transfer: Vout/Vin ~= -s*Rf*Cin",
            "Input capacitor current: Icin = Cin*dVin/dt",
            "Feedback resistor converts capacitor current to output voltage: Vout ~= -Rf*Icin",
        ]
        if td is not None:
            equations.append(f"detected_differentiation_time_constant ~= {td:.6g} s")
        return _reading(
            topology="opamp_inverting_differentiator",
            confidence=0.86,
            summary=f"{cin.name} converts input slope at {inp} into summing-node current; feedback resistor {rf.name} converts that current into inverted differentiator output {out}.",
            component_roles={
                amp.name: "high-gain op-amp holding the summing node near virtual ground",
                cin.name: "input capacitor producing current proportional to dVin/dt",
                rf.name: "feedback resistor converting capacitor current into output voltage",
                minus: "inverting summing node / virtual ground",
                plus: "ground/reference input",
                out: "differentiated output node",
            },
            current_paths=[
                f"Changing input voltage drives displacement current through {cin.name} into summing node {minus}.",
                f"The op amp drives {out} so that feedback current through {rf.name} balances the capacitor current.",
                "Faster input changes make larger capacitor current and therefore larger output magnitude.",
            ],
            why=[
                "The capacitor is in the input path, so it responds to input slope rather than storing the output integral.",
                "The summing node is a virtual ground, making capacitor current approximately Cin*dVin/dt.",
                "The feedback resistor turns that current into an inverted voltage proportional to derivative.",
            ],
            states=[f"i_{cin.name}: input displacement current"],
            equations=equations,
            regions=["differentiation band", "low-frequency attenuation", "high-frequency noise/gain limit"],
            probes=[
                f"Run .ac and verify |V({out})/V({inp})| rises with frequency in the differentiation band.",
                f"Run .tran with a triangle input and verify V({out}) is approximately a square wave proportional to slope.",
            ],
            risks=[
                "An ideal differentiator amplifies high-frequency noise and usually needs practical band limiting.",
                "Input source impedance and op-amp bandwidth limit high-frequency accuracy.",
                "Large edges can saturate the op-amp output.",
            ],
            output_node=out,
            input_node=inp,
            stage_interactions=[
                "The previous stage drives a capacitive input whose current grows with frequency.",
                "The next stage receives edge-emphasized/high-frequency content.",
            ],
            waveform_expectations=[
                f"AC magnitude at V({out}) should rise with frequency in the differentiation band.",
                f"V({minus}) should remain near virtual ground while {cin.name} current changes with input slope.",
                "Triangle input should produce near-constant positive/negative output levels between corners.",
            ],
        )
    return None


def _recognize_opamp(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for amp in components:
        if amp.kind not in {"vcvs", "subcircuit"} or len(amp.nodes) < 4:
            continue
        if amp.kind == "subcircuit" and "op" not in amp.value.lower():
            continue
        out = amp.nodes[0] if not assumed_output_node else assumed_output_node
        plus = amp.nodes[2]
        minus = amp.nodes[3]
        rf = _resistor_between(components, out, minus)
        rg = None if _is_ground(minus) else _resistor_to_ground(components, minus)
        if rf and rg and rg is not rf and not _is_ground(plus):
            rf_v = _parse_numeric_value(rf.value)
            rg_v = _parse_numeric_value(rg.value)
            gain = 1.0 + rf_v / rg_v if rf_v and rg_v else None
            equations = ["Negative feedback drives V- ~= V+", "Vout ~= Vin * (1 + Rf/Rg)"]
            if gain is not None:
                equations.append(f"closed_loop_gain ~= {gain:.6g}")
            return _reading(
                topology="non_inverting_amp",
                confidence=0.9,
                summary=f"{amp.name} uses negative feedback through {rf.name}/{rg.name}; {plus} is the signal input.",
                component_roles={
                    amp.name: "high-gain error amplifier",
                    rf.name: "feedback resistor from output to inverting node",
                    rg.name: "lower feedback resistor setting closed-loop gain",
                    plus: "non-inverting input",
                    out: "amplifier output",
                },
                current_paths=[
                    f"Feedback current flows {out} -> {rf.name} -> {minus} -> {rg.name} -> ground.",
                    "The op-amp output moves until the inverting input nearly equals the non-inverting input.",
                ],
                why=[
                    "Open-loop gain makes even a small input error drive the output strongly.",
                    "Negative feedback converts that high gain into a resistor-defined closed-loop gain.",
                ],
                states=[],
                equations=equations,
                regions=["linear feedback operation if output swing and input common-mode range are valid"],
                probes=[f"Run .op and .ac: check V({minus}) ~= V({plus}) and gain at V({out})."],
                risks=["Ideal VCVS hides bandwidth, slew-rate, common-mode, and rail limits.", "Capacitive load can destabilize a real op amp."],
                output_node=out,
                input_node=plus,
            )
        if rf and _is_ground(plus):
            rin_candidates = [
                resistor for resistor in _two_terminal(components, "resistor")
                if minus in resistor.nodes[:2] and resistor is not rf and not _ground_side(resistor)
            ]
            if rin_candidates:
                rin = rin_candidates[0]
                input_node = _other_node(rin, minus) or "input"
                rf_v = _parse_numeric_value(rf.value)
                rin_v = _parse_numeric_value(rin.value)
                gain = -rf_v / rin_v if rf_v and rin_v else None
                equations = ["Virtual ground: V- ~= 0", "Vout ~= -Vin * Rf/Rin"]
                if gain is not None:
                    equations.append(f"closed_loop_gain ~= {gain:.6g}")
                return _reading(
                    topology="inverting_amp",
                    confidence=0.9,
                    summary=f"{amp.name} holds summing node {minus} near virtual ground through feedback {rf.name}.",
                    component_roles={
                        amp.name: "high-gain error amplifier",
                        rin.name: "input resistor converting input voltage to summing-node current",
                        rf.name: "feedback resistor converting that current back to output voltage",
                        minus: "virtual-ground summing node",
                    },
                    current_paths=[
                        f"Signal current flows {input_node} -> {rin.name} -> {minus}; feedback current flows {out} -> {rf.name} -> {minus}.",
                    ],
                    why=[
                        "The op amp output moves so the inverting node remains near the grounded non-inverting input.",
                        "Kirchhoff current balance at the virtual ground produces the resistor ratio gain.",
                    ],
                    states=[],
                    equations=equations,
                    regions=["linear feedback operation if output swing and bandwidth are valid"],
                    probes=[f"Run .op/.ac and verify V({minus}) is near 0 while V({out}) has the expected inverted gain."],
                    risks=["Input impedance equals Rin.", "Ideal op amp model hides slew-rate, bandwidth, rail, and noise limits."],
                    output_node=out,
                    input_node=input_node,
                )
    return None


def _recognize_bridge_rectifier(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for out in _output_candidates(components, assumed_output_node):
        cap = _capacitor_to_ground(components, out)
        load = _resistor_to_ground(components, out)
        if cap is None or load is None:
            continue
        high_side: dict[str, Component] = {}
        low_side: dict[str, Component] = {}
        for diode in _two_terminal(components, "diode"):
            anode, cathode = diode.nodes[:2]
            if cathode == out and not _is_ground(anode):
                high_side[anode] = diode
            if _is_ground(anode) and not _is_ground(cathode):
                low_side[cathode] = diode
        ac_nodes = sorted(set(high_side) & set(low_side))
        if len(ac_nodes) < 2:
            continue
        a, b = ac_nodes[:2]
        d_high_a = high_side[a]
        d_high_b = high_side[b]
        d_low_a = low_side[a]
        d_low_b = low_side[b]
        return _reading(
            topology="bridge_rectifier",
            confidence=0.9,
            summary=f"{d_high_a.name}/{d_low_b.name} conduct on one AC half-cycle and {d_high_b.name}/{d_low_a.name} conduct on the opposite half-cycle, charging {cap.name} at output {out}.",
            component_roles={
                d_high_a.name: f"positive-half path from AC node {a} to output",
                d_low_b.name: f"return path from ground/load back to AC node {b}",
                d_high_b.name: f"opposite-half path from AC node {b} to output",
                d_low_a.name: f"opposite return path from ground/load back to AC node {a}",
                cap.name: "reservoir capacitor charged on both half-cycles",
                load.name: "DC load and reservoir discharge path",
                out: "full-wave rectified output node",
            },
            current_paths=[
                f"When {a} is positive relative to {b}, current flows {a} -> {d_high_a.name} -> {out} -> load/cap -> ground -> {d_low_b.name} -> {b}.",
                f"When {b} is positive relative to {a}, current flows {b} -> {d_high_b.name} -> {out} -> load/cap -> ground -> {d_low_a.name} -> {a}.",
                f"{cap.name} stores charge between peaks, so ripple occurs at twice the AC line frequency.",
            ],
            why=[
                "The bridge flips the negative half-cycle so load current keeps the same polarity.",
                "Two diodes conduct in series on each half-cycle, so the peak output loses roughly two diode drops.",
                "Because both half-cycles charge the reservoir, ripple frequency doubles compared with a half-wave rectifier.",
            ],
            states=[f"v_{out}: reservoir capacitor voltage"],
            equations=[
                "Vdc ~= Vpk - 2*Vdiode - ripple/2",
                "Full-wave ripple approximation: DeltaV ~= Iload / (2*fline*C)",
            ],
            regions=["positive half-cycle conduction", "negative half-cycle conduction", "capacitor discharge between peaks"],
            probes=[
                f"Run .tran and verify V({out}) ripple frequency is twice the source frequency.",
                f"Probe diode currents to see alternating diagonal conduction pairs: {d_high_a.name}/{d_low_b.name} and {d_high_b.name}/{d_low_a.name}.",
            ],
            risks=[
                "Two diode drops reduce low-voltage efficiency.",
                "Peak charging current can be large with a big reservoir capacitor.",
                "Transformer/source impedance and diode recovery affect real ripple and losses.",
            ],
            output_node=out,
            input_node=a,
            stage_interactions=[
                "The bridge presents pulsed current demand to the AC source.",
                "The reservoir capacitor and load set downstream DC ripple.",
            ],
        )
    return None


def _recognize_center_tapped_full_wave_rectifier(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    for out in _output_candidates(components, assumed_output_node):
        reservoir = _capacitor_to_ground(components, out)
        load = _resistor_to_ground(components, out)
        if reservoir is None or load is None:
            continue
        charging_diodes = []
        for diode in _two_terminal(components, "diode"):
            anode, cathode = diode.nodes[:2]
            if cathode == out and not _is_ground(anode):
                charging_diodes.append(diode)
        if len(charging_diodes) < 2:
            continue
        d1, d2 = charging_diodes[:2]
        ac1 = d1.nodes[0]
        ac2 = d2.nodes[0]
        if ac1 == ac2:
            continue
        return _reading(
            topology="center_tapped_full_wave_rectifier",
            confidence=0.86,
            summary=f"{d1.name} and {d2.name} alternately conduct from center-tapped secondary nodes {ac1}/{ac2} into reservoir {reservoir.name}, producing full-wave rectified output {out}.",
            component_roles={
                d1.name: "charging diode for one half-secondary polarity",
                d2.name: "charging diode for the opposite half-secondary polarity",
                reservoir.name: "reservoir capacitor storing rectified peaks",
                load.name: "load/discharge path setting ripple",
                ac1: "one end of center-tapped AC winding/source",
                ac2: "opposite end of center-tapped AC winding/source",
                out: "full-wave rectified output node",
            },
            current_paths=[
                f"When {ac1} is positive relative to the center tap, {d1.name} charges {reservoir.name}.",
                f"When {ac2} is positive relative to the center tap, {d2.name} charges {reservoir.name}.",
                f"Between peaks, {reservoir.name} supplies {load.name}.",
            ],
            why=[
                "The center tap supplies the return path, so only one diode drop is in the charging path per half-cycle.",
                "The two secondary ends alternate polarity, giving full-wave charging without a four-diode bridge.",
                "Reservoir ripple occurs at twice the AC line frequency, as in a bridge rectifier.",
            ],
            states=[f"v_{reservoir.name}: reservoir capacitor voltage"],
            equations=["Vout,peak ~= Vhalf_secondary_peak - Vd", "Ripple frequency ~= 2*fline", "Ripple roughly increases with Iload/(2*fline*Cout)"],
            regions=["first half-cycle diode conduction", "opposite half-cycle diode conduction", "reservoir hold/ripple interval"],
            probes=[
                f"Probe I({d1.name}) and I({d2.name}) to verify alternating half-cycle charging.",
                f"Measure V({out}) ripple frequency and compare it with twice the AC source frequency.",
            ],
            risks=[
                "Each half-secondary must carry alternating charging pulses.",
                "Peak inverse voltage stress is higher than a simple half-wave diode.",
                "Transformer imbalance or diode mismatch creates unequal charging currents.",
            ],
            output_node=out,
            input_node=ac1,
            stage_interactions=[
                "The source/transformer sees pulsed current in alternating half-windings.",
                "The downstream load and reservoir capacitor set ripple and diode peak current.",
            ],
            waveform_expectations=[
                f"V({out}) should charge on both half-cycles and discharge between peaks.",
                f"I({d1.name}) and I({d2.name}) should conduct on alternating half-cycles.",
                "Reservoir ripple should occur at twice the AC source frequency.",
            ],
        )
    return None


def _recognize_zener_shunt_regulator(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for out in _output_candidates(components, assumed_output_node):
        series = _resistor_between(components, vin, out)
        load = _resistor_to_ground(components, out)
        if series is None or load is None:
            continue
        zener = None
        for diode in _two_terminal(components, "diode"):
            anode, cathode = diode.nodes[:2]
            looks_zener = "z" in diode.name.lower() or "z" in diode.value.lower()
            if looks_zener and _is_ground(anode) and cathode == out:
                zener = diode
                break
        if zener is None:
            continue
        r_value = _parse_numeric_value(series.value)
        equations = [
            "Series resistor current: Iseries ~= (Vin - Vz) / Rseries",
            "Load current: Iload ~= Vz / Rload",
            "Zener current: Iz ~= Iseries - Iload",
        ]
        if r_value:
            equations.append(f"detected_series_resistance ~= {r_value:.6g} ohm")
        return _reading(
            topology="zener_shunt_regulator",
            confidence=0.87,
            summary=f"{series.name} limits current from {vin}; reverse-biased {zener.name} shunts output {out} to hold it near the Zener voltage while {load.name} draws load current.",
            component_roles={
                series.name: "series current-limiting resistor",
                zener.name: "reverse-biased Zener shunt clamp/regulator element",
                load.name: "load consuming regulated current",
                out: "regulated/clamped output node",
                vin: "unregulated input rail",
            },
            current_paths=[
                f"Current flows from {vin} through {series.name} into output node {out}.",
                f"{load.name} takes load current from {out} to ground.",
                f"When enough current remains, reverse-biased {zener.name} conducts excess current to hold {out} near its breakdown voltage.",
            ],
            why=[
                "The series resistor converts input-voltage excess into current-limited headroom.",
                "The Zener conducts in reverse breakdown only after the output reaches its clamp voltage.",
                "Regulation holds only while Zener current stays between knee current and power/current limits.",
            ],
            states=[],
            equations=equations,
            regions=["below-breakdown no regulation", "Zener regulation region", "dropout/overload when load steals Zener current", "power dissipation limit"],
            probes=[
                f"Run .op or .tran input sweep and verify V({out}) stays near the Zener voltage while Iz remains positive.",
                f"Probe I({zener.name}) and I({series.name}) or compute series/load current balance.",
            ],
            risks=[
                "Too little input headroom or too much load current turns off the Zener and loses regulation.",
                "Too much input voltage overheats the Zener or series resistor.",
                "Dynamic resistance and temperature coefficient shift the actual clamp voltage.",
            ],
            output_node=out,
            input_node=vin,
            stage_interactions=[
                "The regulator is a shunt stage: it wastes excess current to stabilize the downstream voltage.",
                "Downstream load changes directly subtract from available Zener current.",
            ],
            waveform_expectations=[
                f"V({out}) should rise with input until Zener breakdown, then clamp near the Zener voltage.",
                f"I({zener.name}) should increase when input headroom increases and decrease as load current increases.",
            ],
        )
    return None


def _recognize_diode_clipper_limiter(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for out in _output_candidates(components, assumed_output_node):
        series = _resistor_between(components, vin, out)
        load = _resistor_to_ground(components, out)
        if series is None or load is None:
            continue
        positive_clamp = None
        negative_clamp = None
        for diode in _two_terminal(components, "diode"):
            anode, cathode = diode.nodes[:2]
            looks_zener = "z" in diode.name.lower() or "z" in diode.value.lower()
            if looks_zener:
                continue
            if anode == out and _is_ground(cathode):
                positive_clamp = diode
            elif _is_ground(anode) and cathode == out:
                negative_clamp = diode
        if positive_clamp is None or negative_clamp is None:
            continue
        return _reading(
            topology="diode_clipper_limiter",
            confidence=0.88,
            summary=f"{series.name} limits input current into node {out}; antiparallel diodes {positive_clamp.name}/{negative_clamp.name} clip the output near the diode drop in each polarity.",
            component_roles={
                series.name: "series current-limiting/input resistor",
                positive_clamp.name: "positive half-cycle clamp diode from output to reference",
                negative_clamp.name: "negative half-cycle clamp diode from reference to output",
                load.name: "load/high-impedance observation path",
                out: "clipped/limited output node",
                vin: "large-signal input node",
            },
            current_paths=[
                f"For small |V({vin})|, both diodes are off and {out} follows the resistor/load divider.",
                f"When {out} rises above about one diode drop, {positive_clamp.name} conducts and shunts excess current to ground.",
                f"When {out} falls below about minus one diode drop, {negative_clamp.name} conducts from ground into the output node.",
            ],
            why=[
                "The series resistor limits current so the clamp diodes can safely absorb overdrive.",
                "Antiparallel diode conduction is nonlinear: it leaves small signals mostly unchanged but clips large positive and negative peaks.",
                "The output is a waveform shaper, not a linear voltage divider, once either diode conducts.",
            ],
            states=[],
            equations=[
                "Small-signal region: Vout ~= Vin * Rload / (Rseries + Rload)",
                "Positive limit: Vout ~= +Vf when the upper clamp conducts",
                "Negative limit: Vout ~= -Vf when the lower clamp conducts",
                "Clamp current ~= (|Vin| - Vf) / Rseries during overdrive",
            ],
            regions=["linear small-signal region", "positive clipping", "negative clipping", "diode-current/power limit"],
            probes=[
                f"Drive a large sine and verify V({out}) peak-to-peak is much smaller than V({vin}) peak-to-peak.",
                f"Probe I({positive_clamp.name}) and I({negative_clamp.name}) to see alternating clamp currents.",
            ],
            risks=[
                "The clipping level depends on diode current, temperature, and source/load impedance.",
                "Without enough series resistance, clamp current can exceed diode or source ratings.",
                "Unequal diode types or bias references make asymmetric clipping.",
            ],
            output_node=out,
            input_node=vin,
            stage_interactions=[
                "A following high-impedance stage sees the clipped voltage, while the input source sees pulsed clamp current.",
                "Changing load resistance changes the small-signal divider region before clipping begins.",
            ],
            waveform_expectations=[
                f"V({out}) should preserve input polarity around zero but flatten near positive and negative diode drops.",
                f"I({positive_clamp.name}) and I({negative_clamp.name}) should conduct on opposite half-cycles.",
                f"Peak-to-peak V({out}) should be far smaller than peak-to-peak V({vin}) for large input drive.",
            ],
        )
    return None


def _recognize_diode_capacitor_voltage_doubler(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    outputs = _output_candidates(components, assumed_output_node)
    for flying in _two_terminal(components, "capacitor"):
        if vin not in flying.nodes[:2]:
            continue
        pump = _other_node(flying, vin)
        if pump is None:
            continue
        clamp = None
        for diode in _two_terminal(components, "diode"):
            anode, cathode = diode.nodes[:2]
            if _is_ground(anode) and cathode == pump:
                clamp = diode
                break
        if clamp is None:
            continue
        for transfer in _two_terminal(components, "diode"):
            if transfer is clamp:
                continue
            anode, cathode = transfer.nodes[:2]
            if anode != pump or cathode not in outputs:
                continue
            out = cathode
            reservoir = _capacitor_to_ground(components, out)
            load = _resistor_to_ground(components, out)
            if reservoir is None or load is None:
                continue
            return _reading(
                topology="diode_capacitor_voltage_doubler",
                confidence=0.87,
                summary=f"{flying.name} is a flying capacitor charged by clamp diode {clamp.name}; on the opposite half-cycle it lifts pump node {pump} and transfer diode {transfer.name} charges reservoir {reservoir.name} toward roughly twice the input peak.",
                component_roles={
                    flying.name: "flying/charge-pump capacitor storing input peak voltage",
                    clamp.name: "clamp diode that charges the flying capacitor on one half-cycle",
                    transfer.name: "transfer diode that charges the output reservoir on the boosted half-cycle",
                    reservoir.name: "output reservoir capacitor holding doubled DC voltage",
                    load.name: "load/discharge path setting ripple",
                    pump: "pumped intermediate node that rides on input plus stored capacitor voltage",
                    out: "doubled DC output node",
                    vin: "AC input node",
                },
                current_paths=[
                    f"One half-cycle: {clamp.name} conducts and charges {flying.name} to approximately the input peak.",
                    f"Opposite half-cycle: the stored voltage on {flying.name} stacks with the input, raising {pump}.",
                    f"When {pump} exceeds {out} plus a diode drop, {transfer.name} charges {reservoir.name}; {load.name} discharges it between peaks.",
                ],
                why=[
                    "The flying capacitor stores a peak voltage and then rides on top of the next input half-cycle.",
                    "The two diodes steer charge so the reservoir sees a boosted pump voltage instead of the raw input peak.",
                    "The ideal no-load output is roughly 2*Vpeak minus two diode drops; load current and capacitance set ripple.",
                ],
                states=[f"v_{flying.name}: flying capacitor voltage", f"v_{reservoir.name}: output reservoir voltage"],
                equations=["Vout,no_load ~= 2*Vpk - 2*Vd", "Ripple roughly increases with Iload/(f*Cout)", "Flying-cap charge balance sets startup and load sag"],
                regions=["flying-cap charge half-cycle", "boost/transfer half-cycle", "reservoir hold/ripple interval", "startup charging"],
                probes=[
                    f"Plot V({pump}) to verify it rises above the raw input peak.",
                    f"Compare average V({out}) against input peak; it should exceed a simple peak rectifier under light load.",
                ],
                risks=[
                    "Output voltage sags quickly with load because charge is moved in pulses.",
                    "Diode drops, capacitor ESR, and source resistance reduce the ideal doubling.",
                    "Startup and inrush currents can be high.",
                ],
                output_node=out,
                input_node=vin,
                stage_interactions=[
                    "The source sees pulsed charging currents into both the flying and reservoir capacitors.",
                    "A downstream load directly trades output ripple and sag against capacitor size and frequency.",
                ],
                waveform_expectations=[
                    f"V({pump}) should swing above the input peak after the flying capacitor charges.",
                    f"Average V({out}) should exceed the input peak and approach a doubled peak under light load.",
                    f"V({out}) should show reservoir ripple between transfer pulses.",
                ],
            )
    return None


def _recognize_zener_emitter_follower_regulator(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for transistor in components:
        if transistor.kind != "bjt" or len(transistor.nodes) < 3:
            continue
        collector, base, emitter = transistor.nodes[:3]
        output = assumed_output_node or emitter
        if output != emitter or collector != vin:
            continue
        load = _resistor_to_ground(components, emitter)
        reference_feed = _resistor_between(components, vin, base)
        if load is None or reference_feed is None:
            continue
        zener = None
        for diode in _two_terminal(components, "diode"):
            anode, cathode = diode.nodes[:2]
            looks_zener = "z" in diode.name.lower() or "z" in diode.value.lower()
            if looks_zener and _is_ground(anode) and cathode == base:
                zener = diode
                break
        if zener is None:
            continue
        output_cap = _capacitor_to_ground(components, emitter)
        roles = {
            reference_feed.name: "base-reference feed resistor that biases the Zener reference",
            zener.name: "reverse-biased Zener reference clamp at the transistor base",
            transistor.name: "series pass emitter follower that supplies load current gain",
            load.name: "regulated load current path",
            base: "Zener reference/base node",
            emitter: "regulated emitter output node",
            collector: "unregulated input rail feeding the pass transistor",
        }
        if output_cap is not None:
            roles[output_cap.name] = "output reservoir/decoupling capacitor reducing load transients"
        equations = [
            "Base reference: Vbase ~= Vz while the Zener has bias current",
            "Emitter follower output: Vout ~= Vbase - Vbe",
            "Series pass current: Iload flows mainly through collector-emitter path, not through the Zener",
            "Reference resistor current: Iref ~= (Vin - Vz) / Rref",
        ]
        r_value = _parse_numeric_value(reference_feed.value)
        if r_value:
            equations.append(f"detected_reference_feed_resistance ~= {r_value:.6g} ohm")
        return _reading(
            topology="zener_emitter_follower_regulator",
            confidence=0.86,
            summary=f"{zener.name} creates a Zener reference at base node {base}; {transistor.name} is a series pass emitter follower, so output {emitter} follows at about one Vbe drop below the reference while supplying load current.",
            component_roles=roles,
            current_paths=[
                f"Reference current flows from {vin} through {reference_feed.name} into {zener.name} and the transistor base.",
                f"Load current flows from {vin} through {transistor.name} collector-emitter path into {load.name}.",
                f"The Zener only has to furnish reference/base current, while the pass transistor furnishes most load current.",
            ],
            why=[
                "The Zener branch makes a relatively stiff base voltage reference.",
                "The BJT emitter follower applies local negative feedback: if output falls, Vbe rises and pass current increases.",
                "The series pass device improves load-current capability compared with a bare shunt regulator.",
                "The unavoidable Vbe drop makes the regulated output lower than the Zener reference.",
            ],
            states=(["output capacitor voltage"] if output_cap is not None else []),
            equations=equations,
            regions=["dropout when Vin is too low", "Zener-reference regulation", "pass-transistor current/power limit", "base-current loading of the reference"],
            probes=[
                f"Run an input ramp and verify V({emitter}) clamps below V({base}) by roughly one Vbe.",
                f"Probe I({zener.name}) and Ic({transistor.name}) to see reference current separate from load current.",
            ],
            risks=[
                "Output is not exactly the Zener voltage; it is reduced by Vbe and temperature drift.",
                "High load current or low beta steals base current and can pull the Zener reference down.",
                "The pass transistor dissipates (Vin - Vout) * Iload and may need thermal design.",
            ],
            output_node=emitter,
            input_node=vin,
            stage_interactions=[
                "The Zener stage is a reference generator, not the main load-current path.",
                "The BJT follower buffers that reference and isolates it from load changes until beta/headroom limits are reached.",
            ],
            waveform_expectations=[
                f"V({emitter}) should clamp as input headroom rises, but remain below V({base}) by a Vbe-like offset.",
                f"V({base}) should be the Zener reference; V({emitter}) should move with it in phase.",
                f"Ic({transistor.name}) should carry load current while I({zener.name}) remains reference/shunt current.",
            ],
        )
    return None


def _recognize_rectifier(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    outputs = _output_candidates(components, assumed_output_node)
    for diode in _two_terminal(components, "diode"):
        anode, cathode = diode.nodes[:2]
        if cathode in outputs and _capacitor_to_ground(components, cathode) and _resistor_to_ground(components, cathode):
            cap = _capacitor_to_ground(components, cathode)
            load = _resistor_to_ground(components, cathode)
            assert cap is not None and load is not None
            return _reading(
                topology="diode_rectifier",
                confidence=0.9,
                summary=f"{diode.name} charges reservoir capacitor {cap.name}; {load.name} discharges it between input peaks.",
                component_roles={
                    diode.name: "unidirectional charging path",
                    cap.name: "reservoir capacitor storing peak energy",
                    load.name: "load and discharge path",
                    cathode: "rectified output node",
                },
                current_paths=[
                    f"When {anode} is above {cathode} plus diode drop, current flows through {diode.name} into {cap.name}/{load.name}.",
                    f"When input falls, {diode.name} is reverse-biased and {cap.name} supplies {load.name}.",
                ],
                why=[
                    "The diode enforces one-way current, turning alternating input peaks into charging pulses.",
                    "The capacitor holds charge between peaks, reducing ripple at the load.",
                ],
                states=[f"v_{cathode}: reservoir capacitor voltage"],
                equations=["Approx ripple for half-wave: DeltaV ~= Iload / (f*C)", "Vdc is roughly Vpk - diode_drop - ripple/2"],
                regions=["diode conduction near peaks", "capacitor discharge between peaks"],
                probes=[f"Run .tran and check diode current pulses plus V({cathode}) ripple."],
                risks=["Inrush current can be high.", "Diode reverse recovery and transformer/source impedance matter in hardware."],
                output_node=cathode,
                input_node=anode,
            )
    return None


def _recognize_rlc_bandpass(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for capacitor in _two_terminal(components, "capacitor"):
        if vin not in capacitor.nodes[:2]:
            continue
        n1 = _other_node(capacitor, vin)
        if n1 is None:
            continue
        for inductor in _two_terminal(components, "inductor"):
            if n1 not in inductor.nodes[:2]:
                continue
            out = _other_node(inductor, n1)
            if out is None:
                continue
            if assumed_output_node and out != assumed_output_node:
                continue
            load = _resistor_to_ground(components, out)
            if load:
                l = _parse_numeric_value(inductor.value)
                c = _parse_numeric_value(capacitor.value)
                f0 = 1.0 / (2.0 * math.pi * math.sqrt(l * c)) if l and c and l * c > 0 else None
                equations = [
                    "f0 = 1 / (2*pi*sqrt(L*C))",
                    "Q is set by effective series/source/load resistance",
                    "Resistor-output phase: leads below resonance, is near 0 deg at resonance, and lags above resonance",
                ]
                if f0 is not None:
                    equations.append(f"f0 ~= {f0:.6g} Hz")
                return _reading(
                    topology="rlc_bandpass",
                    confidence=0.9,
                    summary=f"{capacitor.name}-{inductor.name}-{load.name} form a series RLC band-pass observed across {load.name} at {out}.",
                    component_roles={
                        capacitor.name: "series capacitive reactance that blocks low frequency and stores electric energy",
                        inductor.name: "magnetic energy storage",
                        load.name: "damping/load resistor; output is measured across it",
                        out: "band-pass output node across the damping resistor",
                    },
                    current_paths=[
                        "Below resonance, the series capacitor impedance is large and little load current flows.",
                        "Near resonance, L and C reactances cancel, maximizing current through the load resistor.",
                        "Above resonance, the series inductor impedance is large and load current falls.",
                    ],
                    why=[
                        "Resonance occurs when omega*L equals 1/(omega*C).",
                        "Because the output is across the resistor, voltage is largest when series current is largest.",
                        "The resistor dissipates energy each cycle and therefore sets bandwidth/Q.",
                    ],
                    states=[f"i_{inductor.name}: series resonant current", f"v_{out}: load/output voltage"],
                    equations=equations,
                    regions=["below resonance capacitor-blocked", "near resonance maximum current", "above resonance inductor-blocked"],
                    probes=[
                        f"Run .ac and verify the peak near f0 at V({out}).",
                        f"Check phase of V({out})/V({vin}): positive below f0, near zero at f0, negative above f0.",
                    ],
                    risks=["Moving the output probe to the capacitor or inductor changes the filter type.", "Source/load resistance changes Q and center gain.", "Inductor DCR and parasitic capacitance shift high-frequency behavior."],
                    output_node=out,
                    input_node=vin,
                    waveform_expectations=[
                        f"V({out}) magnitude should peak near the LC resonance.",
                        f"V({out})/V({vin}) phase should lead below resonance, pass through about 0 deg near resonance, and lag above resonance.",
                    ],
                )
    return None


def _recognize_series_lc_notch(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for out in _output_candidates(components, assumed_output_node):
        series_r = _resistor_between(components, vin, out)
        load = _resistor_to_ground(components, out)
        if series_r is None or load is None:
            continue
        branch: tuple[Component, Component, str] | None = None
        for inductor in _two_terminal(components, "inductor"):
            if out not in inductor.nodes[:2]:
                continue
            mid = _other_node(inductor, out)
            if mid is None:
                continue
            capacitor = _capacitor_to_ground(components, mid)
            if capacitor is not None:
                branch = (inductor, capacitor, mid)
                break
        if branch is None:
            for capacitor in _two_terminal(components, "capacitor"):
                if out not in capacitor.nodes[:2]:
                    continue
                mid = _other_node(capacitor, out)
                if mid is None:
                    continue
                inductor = None
                for candidate in _two_terminal(components, "inductor"):
                    if mid in candidate.nodes[:2] and any(_is_ground(n) for n in candidate.nodes[:2]):
                        inductor = candidate
                        break
                if inductor is not None:
                    branch = (inductor, capacitor, mid)
                    break
        if branch is None:
            continue
        inductor, capacitor, mid = branch
        l_value = _parse_numeric_value(inductor.value)
        c_value = _parse_numeric_value(capacitor.value)
        f0 = 1.0 / (2.0 * math.pi * math.sqrt(l_value * c_value)) if l_value and c_value and l_value * c_value > 0 else None
        equations = [
            "Series LC shunt impedance: Zlc = sL + 1/(sC)",
            "At resonance, |Zlc| is minimum, so the output node is shunted toward ground.",
            "Away from resonance, the LC branch impedance rises and the output recovers.",
        ]
        if f0 is not None:
            equations.append(f"f0 ~= {f0:.6g} Hz")
        return _reading(
            topology="series_lc_notch_filter",
            confidence=0.86,
            summary=f"{series_r.name} feeds output {out}; series branch {inductor.name}/{capacitor.name} shunts {out} near resonance, creating a notch rather than a pass peak.",
            component_roles={
                series_r.name: "source/series resistor feeding the notch node",
                inductor.name: "series-L part of the resonant shunt branch",
                capacitor.name: "series-C part of the resonant shunt branch",
                load.name: "load/high-impedance observation path",
                mid: "internal LC branch node",
                out: "notch-filter output node",
                vin: "AC input node",
            },
            current_paths=[
                f"Off resonance, little current flows through the {inductor.name}/{capacitor.name} shunt branch, so {out} follows the input through {series_r.name}.",
                f"At resonance, the series LC branch impedance is low and diverts signal current from {out} to ground.",
                f"{load.name} observes the remaining output voltage and also damps the notch depth.",
            ],
            why=[
                "The inductor and capacitor reactances cancel in the series branch at resonance.",
                "Because that branch is connected from output to ground, resonance removes output instead of boosting it.",
                "Output-node choice matters: the same L/C energy exchange can be a peak or a notch depending on where voltage is observed.",
            ],
            states=[f"i_{inductor.name}: resonant branch current", f"v_{capacitor.name}: capacitor voltage"],
            equations=equations,
            regions=["low-frequency pass region", "series-resonant notch", "high-frequency pass/recovery region"],
            probes=[
                f"Run .ac and verify V({out}) has a dip near the detected LC resonance.",
                f"Probe I({inductor.name}) to see branch current peak where V({out}) is minimized.",
            ],
            risks=[
                "Series resistance and load damping make the notch shallower.",
                "Parasitic capacitance/inductance shifts notch frequency.",
                "A low-impedance source can reduce visible notch depth unless series resistance is intentional.",
            ],
            output_node=out,
            input_node=vin,
            waveform_expectations=[
                f"V({out}) should dip near the LC resonance instead of peaking there.",
                f"I({inductor.name}) should peak around the notch frequency.",
                "Passband output should recover below and above the notch if damping is moderate.",
            ],
        )
    return None


def _recognize_rlc_resonant_lowpass(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    for resistor in _two_terminal(components, "resistor"):
        if vin not in resistor.nodes[:2]:
            continue
        n1 = _other_node(resistor, vin)
        if n1 is None:
            continue
        for inductor in _two_terminal(components, "inductor"):
            if n1 not in inductor.nodes[:2]:
                continue
            out = _other_node(inductor, n1)
            if out is None:
                continue
            if assumed_output_node and out != assumed_output_node:
                continue
            capacitor = _capacitor_to_ground(components, out)
            if capacitor:
                l = _parse_numeric_value(inductor.value)
                c = _parse_numeric_value(capacitor.value)
                f0 = 1.0 / (2.0 * math.pi * math.sqrt(l * c)) if l and c and l * c > 0 else None
                equations = [
                    "f0 = 1 / (2*pi*sqrt(L*C))",
                    "Output across C gives a second-order low-pass with possible resonant peaking",
                    "Q is set by effective series/source/load resistance",
                    "Capacitor-output phase: near 0 deg below resonance, about -90 deg near resonance, and inverted at high frequency",
                ]
                if f0 is not None:
                    equations.append(f"f0 ~= {f0:.6g} Hz")
                return _reading(
                    topology="rlc_resonant_lowpass",
                    confidence=0.89,
                    summary=f"{resistor.name}-{inductor.name} feed shunt {capacitor.name}; because V({out}) is across the capacitor, this is a resonant low-pass, not a true band-pass.",
                    component_roles={
                        resistor.name: "damping/source resistance controlling Q",
                        inductor.name: "series magnetic energy storage",
                        capacitor.name: "shunt electric energy storage and output voltage state",
                        out: "capacitor/output node",
                    },
                    current_paths=[
                        "At low frequency, the capacitor is nearly open and V(out) follows the input.",
                        "Near resonance, L and C exchange energy, so the capacitor voltage can peak above the low-frequency gain.",
                        "At high frequency, the capacitor impedance becomes small and shunts V(out) toward AC ground.",
                    ],
                    why=[
                        "The LC resonance still occurs when omega*L equals 1/(omega*C).",
                        "The measured output is across the capacitor, so the low-frequency response is pass-through and the high-frequency response rolls off.",
                        "Damping resistance limits the resonant peak and bandwidth.",
                    ],
                    states=[f"i_{inductor.name}: inductor current", f"v_{out}: capacitor/output voltage"],
                    equations=equations,
                    regions=["below resonance low-pass passband", "near resonance capacitor-voltage peaking", "above resonance capacitive shunting"],
                    probes=[
                        f"Run .ac and verify low-frequency pass-through, a possible peak near f0, and high-frequency rolloff at V({out}).",
                        f"Check phase of V({out})/V({vin}): near 0 deg below f0, near -90 deg around f0, and near 180 deg at high frequency.",
                    ],
                    risks=["Calling this band-pass overclaims the topology; output-node selection changes the filter class.", "Source/load resistance changes Q and center gain.", "Inductor DCR and parasitic capacitance shift high-frequency behavior."],
                    output_node=out,
                    input_node=vin,
                    waveform_expectations=[
                        f"V({out}) should pass low frequency, may peak near resonance, and should roll off at high frequency.",
                        f"V({out})/V({vin}) phase should move from near 0 deg through about -90 deg near resonance toward inversion at high frequency.",
                    ],
                )
    return None


def _recognize_current_mirror(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    bjt_reading = _recognize_bjt_current_mirror(components, assumed_output_node)
    if bjt_reading is not None:
        return bjt_reading
    return _recognize_mos_current_mirror(components, assumed_output_node)


def _recognize_bjt_differential_pair(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    devices = [
        component for component in components
        if component.kind == "bjt" and len(component.nodes) >= 3
    ]
    for index, left in enumerate(devices):
        left_collector, left_base, tail = left.nodes[:3]
        for right in devices[index + 1:]:
            right_collector, right_base, right_emitter = right.nodes[:3]
            if right_emitter != tail or right_base == left_base or right_collector == left_collector:
                continue
            left_load = _resistor_between(components, supply, left_collector)
            right_load = _resistor_between(components, supply, right_collector)
            active_load = None
            if left_load is None or right_load is None:
                active_load = _bjt_current_mirror_collector_load(
                    components,
                    supply,
                    left_collector,
                    right_collector,
                    {left.name, right.name},
                )
                if active_load is not None:
                    left_load, right_load, active_output = active_load
                else:
                    active_output = ""
            else:
                active_output = ""
            tail_element = _tail_current_element(components, tail)
            if left_load is None or right_load is None or tail_element is None:
                continue
            output = assumed_output_node or active_output or left_collector
            if output not in {left_collector, right_collector}:
                continue
            active_load_present = active_load is not None
            roles = {
                left.name: "left transconductance device in the differential pair",
                right.name: "right transconductance device in the differential pair",
                tail_element.name: "tail-current element that sets total emitter current",
                left_base: "non-inverting/differential input side",
                right_base: "inverting/differential input side",
                tail: "shared emitter tail node",
                left_collector: "left collector output node",
                right_collector: "right collector output node",
            }
            if active_load_present:
                roles[left_load.name] = "diode-connected PNP active-load device / current-mirror reference side"
                roles[right_load.name] = "PNP current-mirror active-load output device"
            else:
                roles[left_load.name] = "left collector load converting collector-current change to voltage"
                roles[right_load.name] = "right collector load converting collector-current change to voltage"
            load_summary = (
                f"current-mirror active load {left_load.name}/{right_load.name}"
                if active_load_present else
                f"collector loads {left_load.name}/{right_load.name}"
            )
            conversion_why = (
                "The current-mirror active load copies one collector current into the other side, converting differential current into a larger single-ended output swing."
                if active_load_present else
                "Collector resistors convert the steered currents into opposite-polarity voltage outputs."
            )
            equations = [
                "vdiff = V(left_base) - V(right_base)",
                "small-signal: delta(Ic_left - Ic_right) ~= gm * vdiff",
            ]
            equations.append(
                "active-load single-ended gain is boosted by current-mirror load resistance"
                if active_load_present else
                "single-ended gain per side ~= -gm*Rc/2 for a symmetric pair"
            )
            return _reading(
                topology="bjt_differential_pair",
                confidence=0.88 if active_load_present else 0.86,
                summary=f"{left.name} and {right.name} share tail node {tail}; differential input voltage steers the tail current into {load_summary}.",
                component_roles=roles,
                current_paths=[
                    f"Tail current set by {tail_element.name} splits between {left.name} and {right.name}.",
                    f"When {left_base} rises relative to {right_base}, {left.name} takes more tail current and {left_collector} is pulled downward through {left_load.name}.",
                    f"The opposite collector node {right_collector} moves in the complementary direction.",
                ],
                why=[
                    "The shared emitter node makes the two base-emitter voltages compete for a nearly fixed tail current.",
                    "A differential input changes current split; a common-mode input ideally changes both sides together and is rejected by the tail current source.",
                    conversion_why,
                ],
                states=[],
                equations=equations,
                regions=["balanced bias point", "small-signal differential steering", "large-signal current takeover", "common-mode input range/headroom"],
                probes=[
                    f"Run .op and verify Ic({left.name}) ~= Ic({right.name}) at zero differential input.",
                    f"Drive {left_base}/{right_base} differentially and compare opposite swings at V({left_collector}) and V({right_collector}).",
                ],
                risks=[
                    "Tail-current source output resistance limits common-mode rejection.",
                    "Input common-mode range and collector headroom can push one transistor toward saturation or cutoff.",
                    "Mismatch creates input offset and unequal collector currents.",
                ],
                output_node=output,
                input_node=left_base,
                stage_interactions=[
                    "The pair translates input voltage difference into two anti-phase collector currents.",
                    "Current-mirror active loads can convert the collector currents into a single-ended high-gain output." if active_load_present else "Loads or current mirrors at the collectors determine whether the next stage sees single-ended or differential output.",
                ],
                waveform_expectations=[
                    f"V({left_collector}) and V({right_collector}) should move in opposite directions for differential drive.",
                    f"Ic({left.name}) + Ic({right.name}) should remain close to the tail current in the linear region.",
                    "Common-mode drive should produce much smaller differential output than differential drive.",
                ],
            )
    return None


def _bjt_current_mirror_collector_load(
    components: list[Component],
    supply: str,
    left_collector: str,
    right_collector: str,
    excluded_names: set[str],
) -> tuple[Component, Component, str] | None:
    load_devices = [
        component for component in components
        if (
            component.kind == "bjt"
            and len(component.nodes) >= 3
            and component.name not in excluded_names
        )
    ]
    collector_nodes = {left_collector, right_collector}
    for reference in load_devices:
        ref_collector, ref_base, ref_emitter = reference.nodes[:3]
        if ref_emitter != supply or ref_collector != ref_base or ref_collector not in collector_nodes:
            continue
        output_collector = right_collector if ref_collector == left_collector else left_collector
        for output_device in load_devices:
            if output_device is reference:
                continue
            out_collector, out_base, out_emitter = output_device.nodes[:3]
            if out_emitter == ref_emitter and out_base == ref_base and out_collector == output_collector:
                return reference, output_device, output_collector
    return None


def _tail_current_element(components: list[Component], tail_node: str) -> Component | None:
    for component in _two_terminal(components, "current_source"):
        if tail_node in component.nodes[:2]:
            return component
    return _resistor_to_ground(components, tail_node)


def _recognize_mos_differential_pair(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    devices = [
        component for component in components
        if component.kind == "mosfet" and len(component.nodes) >= 4
    ]
    for index, left in enumerate(devices):
        left_drain, left_gate, tail, _left_body = left.nodes[:4]
        for right in devices[index + 1:]:
            right_drain, right_gate, right_source, _right_body = right.nodes[:4]
            if right_source != tail or right_gate == left_gate or right_drain == left_drain:
                continue
            left_load = _resistor_between(components, supply, left_drain)
            right_load = _resistor_between(components, supply, right_drain)
            active_load = None
            if left_load is None or right_load is None:
                active_load = _mos_current_mirror_drain_load(
                    components,
                    supply,
                    left_drain,
                    right_drain,
                    {left.name, right.name},
                )
                if active_load is not None:
                    left_load, right_load, active_output = active_load
                else:
                    active_output = ""
            else:
                active_output = ""
            tail_element = _tail_current_element(components, tail)
            if left_load is None or right_load is None or tail_element is None:
                continue
            output = assumed_output_node or active_output or left_drain
            if output not in {left_drain, right_drain}:
                continue
            active_load_present = active_load is not None
            roles = {
                left.name: "left MOS transconductance device in the differential pair",
                right.name: "right MOS transconductance device in the differential pair",
                tail_element.name: "tail-current element setting total source current",
                left_gate: "left high-impedance differential input gate",
                right_gate: "right high-impedance differential input gate",
                tail: "shared source/tail node",
                left_drain: "left drain output node",
                right_drain: "right drain output node",
            }
            if active_load_present:
                roles[left_load.name] = "diode-connected PMOS active-load device / current-mirror reference side"
                roles[right_load.name] = "PMOS current-mirror active-load output device"
            else:
                roles[left_load.name] = "left drain load converting current steering to voltage"
                roles[right_load.name] = "right drain load converting current steering to voltage"
            load_summary = (
                f"PMOS current-mirror active load {left_load.name}/{right_load.name}"
                if active_load_present else
                f"drain loads {left_load.name}/{right_load.name}"
            )
            conversion_why = (
                "The PMOS current-mirror active load copies one drain current into the other side, converting differential current into a larger single-ended output swing."
                if active_load_present else
                "Drain loads convert steered currents into opposite-polarity voltage outputs."
            )
            return _reading(
                topology="mos_differential_pair",
                confidence=0.87 if active_load_present else 0.84,
                summary=f"{left.name} and {right.name} share source/tail node {tail}; differential gate voltage steers tail current into {load_summary}.",
                component_roles=roles,
                current_paths=[
                    f"Tail current set by {tail_element.name} splits between {left.name} and {right.name}.",
                    f"When {left_gate} rises relative to {right_gate}, {left.name} takes more drain current and {left_drain} is pulled downward through {left_load.name}.",
                    f"The opposite drain node {right_drain} moves in the complementary direction.",
                ],
                why=[
                    "The gates draw negligible DC current, but their Vgs values compete for a nearly fixed source/tail current.",
                    "Differential gate voltage changes current split; ideal common-mode motion is rejected while both devices and the tail source stay in saturation.",
                    conversion_why,
                ],
                states=[],
                equations=[
                    "vdiff = V(left_gate) - V(right_gate)",
                    "small-signal: delta(Id_left - Id_right) ~= gm * vdiff",
                    "active-load single-ended gain is boosted by current-mirror load resistance" if active_load_present else "single-ended gain per side ~= -gm*Rd/2 for a symmetric MOS pair",
                ],
                regions=["balanced bias point", "small-signal differential steering", "large-signal current takeover", "input common-mode and saturation headroom"],
                probes=[
                    f"Run .op and verify Id({left.name}) ~= Id({right.name}) at zero differential input.",
                    f"Drive {left_gate}/{right_gate} differentially and compare opposite swings at V({left_drain}) and V({right_drain}).",
                ],
                risks=[
                    "Input common-mode range must keep the input devices and tail current source in saturation.",
                    "Threshold mismatch creates input offset and unequal drain currents.",
                    "Gate capacitance and Miller loading can slow the input node even though DC gate current is negligible.",
                ],
                output_node=output,
                input_node=left_gate,
                stage_interactions=[
                    "The pair translates input voltage difference into two anti-phase drain currents.",
                    "Current-mirror active loads can convert the drain currents into a single-ended high-gain output." if active_load_present else "Loads or current mirrors at the drains determine single-ended versus differential output and gain.",
                ],
                waveform_expectations=[
                    f"V({left_drain}) and V({right_drain}) should move in opposite directions for differential drive.",
                    f"Id({left.name}) + Id({right.name}) should remain close to the tail current in the linear region.",
                    "Common-mode drive should produce much smaller differential output than differential drive.",
                ],
            )
    return None


def _mos_current_mirror_drain_load(
    components: list[Component],
    supply: str,
    left_drain: str,
    right_drain: str,
    excluded_names: set[str],
) -> tuple[Component, Component, str] | None:
    load_devices = [
        component for component in components
        if (
            component.kind == "mosfet"
            and len(component.nodes) >= 4
            and component.name not in excluded_names
        )
    ]
    drain_nodes = {left_drain, right_drain}
    for reference in load_devices:
        ref_drain, ref_gate, ref_source, _ref_body = reference.nodes[:4]
        if ref_source != supply or ref_drain != ref_gate or ref_drain not in drain_nodes:
            continue
        output_drain = right_drain if ref_drain == left_drain else left_drain
        for output_device in load_devices:
            if output_device is reference:
                continue
            out_drain, out_gate, out_source, _out_body = output_device.nodes[:4]
            if out_source == ref_source and out_gate == ref_gate and out_drain == output_drain:
                return reference, output_device, output_drain
    return None


def _recognize_bjt_current_mirror(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    devices = [
        component for component in components
        if component.kind == "bjt" and len(component.nodes) >= 3
    ]
    for reference in devices:
        ref_collector, ref_base, ref_emitter = reference.nodes[:3]
        if ref_collector != ref_base:
            continue
        for output_device in devices:
            if output_device is reference:
                continue
            out_collector, out_base, out_emitter = output_device.nodes[:3]
            if out_base != ref_base or out_emitter != ref_emitter:
                continue
            output = assumed_output_node or out_collector
            if output != out_collector:
                continue
            reference_setter = _reference_current_setter(components, ref_base, supply)
            load = _mirror_output_load(components, output, supply)
            roles = {
                reference.name: "diode-connected reference BJT: collector tied to base to establish Vbe",
                output_device.name: "matched output BJT: copies reference Vbe into collector current",
                ref_base: "shared base/reference-voltage node",
                ref_emitter: "common emitter/current-return node",
                output: "high-impedance mirrored-current output node",
            }
            if reference_setter is not None:
                roles[reference_setter.name] = "reference-current setting element"
            if load is not None:
                roles[load.name] = "output compliance/load element"
            equations = [
                "Matched devices: Iout ~= Iref * area_ratio",
                "Reference device forces Vbe by diode connection; output device sees the same Vbe.",
            ]
            if reference_setter is not None and supply:
                equations.append(f"Iref is set by the path from {supply} through {reference_setter.name} into the diode-connected transistor.")
            return _reading(
                topology="current_mirror",
                confidence=0.88,
                summary=f"{reference.name} and {output_device.name} form a BJT current mirror; {output} is the mirrored-current output node.",
                component_roles=roles,
                current_paths=[
                    f"Reference current flows into diode-connected {reference.name}, setting Vbe at node {ref_base}.",
                    f"{output_device.name} shares base/emitter voltage with {reference.name}, so it conducts a similar collector current at {output}.",
                    "The output collector voltage can move as long as the output device stays out of saturation.",
                ],
                why=[
                    "A diode-connected BJT converts the reference current into a base-emitter voltage.",
                    "A matched BJT with the same Vbe conducts nearly the same collector current.",
                    "Experience rule: equal control voltage plus matched geometry gives current copying; finite Early voltage and beta error limit accuracy.",
                ],
                states=[],
                equations=equations,
                regions=["reference-current setting", "active-region current copying", "compliance/saturation limit at the output"],
                probes=[
                    f"Run .op and compare Ic({reference.name}) with Ic({output_device.name}).",
                    f"Sweep load/output voltage at {output} to find current-mirror compliance.",
                ],
                risks=[
                    "Output transistor saturation breaks mirroring.",
                    "Mismatch, beta current, and Early effect create systematic current error.",
                    "Thermal coupling matters when the devices dissipate different power.",
                ],
                output_node=output,
                input_node=ref_base,
                stage_interactions=[
                    "The load must leave enough voltage across the output transistor for active-region operation.",
                    "Downstream circuits see a high output resistance current source, not a stiff voltage source.",
                ],
            )
    return None


def _recognize_mos_current_mirror(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    devices = [
        component for component in components
        if component.kind == "mosfet" and len(component.nodes) >= 4
    ]
    for reference in devices:
        ref_drain, ref_gate, ref_source, _ref_body = reference.nodes[:4]
        if ref_drain != ref_gate:
            continue
        for output_device in devices:
            if output_device is reference:
                continue
            out_drain, out_gate, out_source, _out_body = output_device.nodes[:4]
            if out_gate != ref_gate or out_source != ref_source:
                continue
            output = assumed_output_node or out_drain
            if output != out_drain:
                continue
            reference_setter = _reference_current_setter(components, ref_gate, supply)
            load = _mirror_output_load(components, output, supply)
            roles = {
                reference.name: "diode-connected reference MOSFET: drain tied to gate to establish Vgs",
                output_device.name: "matched output MOSFET: copies reference Vgs into drain current",
                ref_gate: "shared gate/reference-voltage node",
                ref_source: "common source/current-return node",
                output: "high-impedance mirrored-current output node",
            }
            if reference_setter is not None:
                roles[reference_setter.name] = "reference-current setting element"
            if load is not None:
                roles[load.name] = "output compliance/load element"
            return _reading(
                topology="current_mirror",
                confidence=0.88,
                summary=f"{reference.name} and {output_device.name} form a MOS current mirror; {output} is the mirrored-current output node.",
                component_roles=roles,
                current_paths=[
                    f"Reference current flows into diode-connected {reference.name}, setting Vgs at node {ref_gate}.",
                    f"{output_device.name} shares gate/source voltage with {reference.name}, so it conducts a similar drain current at {output}.",
                    "The output drain voltage can move while the output device remains in saturation.",
                ],
                why=[
                    "A diode-connected MOSFET converts reference current into a gate-source voltage.",
                    "A matched MOSFET with the same Vgs copies the drain current, scaled by geometry if sizes differ.",
                    "Experience rule: a current mirror is read from the shared control node and matched device pair, not from a voltage-gain perspective.",
                ],
                states=[],
                equations=[
                    "Matched devices in saturation: Iout ~= Iref * (W/L out)/(W/L ref)",
                    "Saturation compliance: Vout must stay above roughly Vov for an NMOS sink mirror.",
                ],
                regions=["reference-current setting", "saturation-region current copying", "compliance/triode limit at the output"],
                probes=[
                    f"Run .op and compare Id({reference.name}) with Id({output_device.name}).",
                    f"Sweep load/output voltage at {output} to find the compliance knee.",
                ],
                risks=[
                    "If the output device enters triode, the mirror no longer behaves as a current source.",
                    "Threshold mismatch, channel-length modulation, and body effect create current error.",
                    "Gate capacitance makes the mirror slow when the reference current changes abruptly.",
                ],
                output_node=output,
                input_node=ref_gate,
                stage_interactions=[
                    "The mirror biases later stages by current, so voltage headroom determines whether that bias is valid.",
                    "A cascode or longer channel can increase output resistance when accuracy matters.",
                ],
            )
    return None


def _reference_current_setter(
    components: list[Component],
    reference_node: str,
    supply: str | None,
) -> Component | None:
    candidates = [
        component for component in _two_terminal(components)
        if component.kind in {"resistor", "current_source"} and reference_node in component.nodes[:2]
    ]
    if supply:
        for component in candidates:
            if supply in component.nodes[:2]:
                return component
    return candidates[0] if candidates else None


def _mirror_output_load(
    components: list[Component],
    output_node: str,
    supply: str | None,
) -> Component | None:
    if not supply:
        return None
    return _resistor_between(components, supply, output_node)


def _recognize_buck(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    outputs = _output_candidates(components, assumed_output_node)
    for inductor in _two_terminal(components, "inductor"):
        for sw in inductor.nodes[:2]:
            out_side = _other_node(inductor, sw)
            if out_side is None:
                continue
            output = _resolve_output_node_after_series_resistor(components, out_side, outputs)
            if output is None:
                continue
            diode_to_ground = [
                diode for diode in _two_terminal(components, "diode")
                if sw in diode.nodes[:2] and _ground_side(diode)
            ]
            if not diode_to_ground:
                continue
            has_load = _resistor_to_ground(components, output) is not None
            cap_info = _cap_after_optional_series_resistor(components, output)
            has_cap = cap_info is not None
            if not (has_load and has_cap):
                continue
            dcr_resistor = _resistor_between(components, out_side, output) if out_side != output else None
            cap_resistor = cap_info[0] if cap_info else None
            duty_hint = _extract_duty_hint(components)
            equations = ["Ideal CCM buck: Vout ~= D * Vin", "Inductor volt-second balance: D*(Vin-Vout) + (1-D)*(-Vout) ~= 0"]
            if duty_hint is not None:
                equations.append(f"detected_duty_hint ~= {duty_hint:.6g}")
            roles = {
                vin: "input rail",
                sw: "switching node",
                inductor.name: "current-smoothing energy-storage element",
                output: "regulated/output rail candidate",
                diode_to_ground[0].name: "freewheel diode path for off-time inductor current",
            }
            if dcr_resistor is not None:
                roles[dcr_resistor.name] = "inductor DCR/current-path loss between the winding and output node"
            if cap_resistor is not None:
                roles[cap_resistor.name] = "output capacitor ESR/current-sharing series loss"
            return _reading(
                topology="buck_converter",
                confidence=0.86,
                summary=f"{inductor.name} and the output capacitor average the switch node {sw}; diode path provides inductor current when the switch is off.",
                component_roles=roles,
                current_paths=[
                    f"Switch on: current flows {vin} -> switch -> {sw} -> {inductor.name} -> {output} -> load.",
                    f"Switch off: {inductor.name} keeps current flowing through {diode_to_ground[0].name} and the load.",
                    "Series DCR/ESR elements preserve the buck motif: they sit in the same current paths and add conduction loss, damping, and ripple voltage.",
                ],
                why=[
                    "The inductor resists abrupt current changes, so the pulsed switch voltage becomes a smoother load current.",
                    "The capacitor absorbs the remaining ripple current, so output voltage is the averaged energy flow.",
                    "In steady state the average inductor voltage must be near zero, giving the buck conversion ratio.",
                ],
                states=[f"i_{inductor.name}: inductor current", f"v_{output}: output capacitor voltage"],
                equations=equations,
                regions=["switch on interval", "freewheel/off interval", "startup transient before capacitor reaches target"],
                probes=[f"Plot V({sw}), I({inductor.name}), and V({output}); verify triangular inductor current and averaged output."],
                risks=["Open-loop duty cannot reject load/input changes.", "Diode recovery, switch loss, ESR, compensation, and current limit are not proven by topology alone.", "DCR and ESR alter efficiency, ripple, and startup damping."],
                output_node=output,
                input_node=vin,
            )
    return None


def _recognize_boost(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    vin = _source_positive_node(components)
    if vin is None:
        return None
    outputs = _output_candidates(components, assumed_output_node)
    for inductor in _two_terminal(components, "inductor"):
        if vin not in inductor.nodes[:2]:
            continue
        raw_sw = _other_node(inductor, vin)
        if raw_sw is None:
            continue
        for sw in _series_resistor_neighbors(components, raw_sw):
            for diode in _two_terminal(components, "diode"):
                if sw not in diode.nodes[:2]:
                    continue
                out = _other_node(diode, sw)
                if out is None or (outputs and out not in outputs):
                    continue
                has_load = _resistor_to_ground(components, out) is not None
                cap_info = _cap_after_optional_series_resistor(components, out)
                has_cap = cap_info is not None
                if not (has_load and has_cap):
                    continue
                if not _has_switch_to_ground(components, sw):
                    continue
                path_resistor = _resistor_between(components, raw_sw, sw) if raw_sw != sw else None
                cap_resistor = cap_info[0] if cap_info else None
                duty_hint = _extract_duty_hint(components)
                equations = ["Ideal CCM boost: Vout ~= Vin / (1-D)", "Switch on: vL ~= Vin", "Switch off: vL ~= Vin - Vout"]
                if duty_hint is not None:
                    equations.append(f"detected_duty_hint ~= {duty_hint:.6g}")
                roles = {
                    vin: "input rail",
                    sw: "switching node",
                    inductor.name: "input energy-storage element",
                    diode.name: "one-way transfer path to the output",
                    out: "boosted output rail",
                }
                if path_resistor is not None:
                    roles[path_resistor.name] = "inductor DCR/current-sense-like series loss in the power path"
                if cap_resistor is not None:
                    roles[cap_resistor.name] = "output capacitor ESR/current-sharing series loss"
                return _reading(
                    topology="boost_converter",
                    confidence=0.9,
                    summary=f"{inductor.name} stores energy from {vin}; the switch at {sw} releases that energy through {diode.name} into output {out}.",
                    component_roles=roles,
                    current_paths=[
                        f"Switch on: {vin} drives rising current in {inductor.name}; {diode.name} is reverse-biased and the output capacitor feeds the load.",
                        f"Switch off: inductor current forces {sw} above {out}, forward-biasing {diode.name} and charging the output capacitor.",
                        "Series DCR/ESR elements do not change the motif; they add loss, damping, and ripple terms to the same current paths.",
                    ],
                    why=[
                        "The inductor converts input voltage-time into stored magnetic energy during on-time.",
                        "When the switch opens, the inductor raises the switch-node voltage until current can continue into the higher output rail.",
                        "The diode prevents the output capacitor from discharging back into the switch node.",
                    ],
                    states=[f"i_{inductor.name}: inductor current", f"v_{out}: output capacitor voltage"],
                    equations=equations,
                    regions=["switch on energy-storage interval", "switch off energy-transfer interval", "startup capacitor charging"],
                    probes=[f"Plot V({sw}), I({inductor.name}), I({diode.name}), and V({out}); check on/off current paths."],
                    risks=["Open-loop boost is sensitive to duty, load, and startup overshoot.", "Switch/diode voltage stress approaches output voltage plus spikes.", "Right-half-plane zero appears in CCM voltage feedback.", "DCR and ESR heat the power path and shift the ideal duty estimate."],
                    output_node=out,
                    input_node=vin,
                )
    return None


def _series_resistor_neighbors(components: list[Component], node: str) -> list[str]:
    nodes = [node]
    for resistor in _two_terminal(components, "resistor"):
        if node in resistor.nodes[:2]:
            other = _other_node(resistor, node)
            if other and other not in nodes:
                nodes.append(other)
    return nodes


def _cap_after_optional_series_resistor(
    components: list[Component],
    node: str,
) -> tuple[Component | None, Component] | None:
    direct = _capacitor_to_ground(components, node)
    if direct is not None:
        return None, direct
    for resistor in _two_terminal(components, "resistor"):
        if node not in resistor.nodes[:2]:
            continue
        other = _other_node(resistor, node)
        if other is None:
            continue
        cap = _capacitor_to_ground(components, other)
        if cap is not None:
            return resistor, cap
    return None


def _resolve_output_node_after_series_resistor(
    components: list[Component],
    node: str,
    outputs: list[str],
) -> str | None:
    if node in outputs:
        return node
    for resistor in _two_terminal(components, "resistor"):
        if node in resistor.nodes[:2]:
            other = _other_node(resistor, node)
            if other in outputs:
                return other
    return None


def _has_switch_to_ground(components: list[Component], node: str) -> bool:
    for component in components:
        if component.kind in {"voltage_controlled_switch", "mosfet", "behavioral_source"}:
            if node in component.nodes[:2] and any(_is_ground(n) for n in component.nodes[:2]):
                return True
    return False


def _extract_duty_hint(components: list[Component]) -> float | None:
    for component in components:
        for text_source in (component.value, component.line):
            pulse = _parse_pulse_params(str(text_source))
            if pulse:
                return pulse["duty"]
    text = "\n".join(component.line for component in components)
    for pattern in [
        r"duty\s*[= ]\s*([0-9]*\.?[0-9]+)",
        r"<\s*([0-9]*\.?[0-9]+)\s*,\s*10\s*,\s*0",
        r"PULSE\([^)]*?\s+([0-9.eE+-]+)\s+([0-9.eE+-]+)\)",
    ]:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue
        try:
            if pattern.startswith("PULSE"):
                ton = _parse_numeric_value(match.group(1))
                period = _parse_numeric_value(match.group(2))
                if ton is None or period is None:
                    continue
                if period > 0:
                    return max(0.0, min(1.0, ton / period))
            return max(0.0, min(1.0, float(match.group(1))))
        except ValueError:
            continue
    return None


def _recognize_mosfet_source_follower(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for device in components:
        if device.kind not in {"mosfet", "jfet"} or len(device.nodes) < 3:
            continue
        drain, gate, source = device.nodes[:3]
        if drain != supply:
            continue
        source_load = _resistor_to_ground(components, source)
        if source_load is None:
            continue
        output = assumed_output_node or source
        if output != source:
            continue
        gate_bias = _resistor_to_ground(components, gate)
        return _reading(
            topology="mosfet_source_follower",
            confidence=0.84,
            summary=f"{device.name} is a source follower: the output is source node {source}, which follows gate node {gate} with a threshold/transconductance offset.",
            component_roles={
                device.name: "voltage-controlled current device used as a buffer",
                gate: "high-impedance control/input node",
                source: "low-impedance follower output node",
                drain: "supply-side current source/rail connection",
                source_load.name: "source/load resistor that sets bias current",
            } | ({gate_bias.name: "gate-bias return path"} if gate_bias is not None else {}),
            current_paths=[
                f"DC/signal current flows from {supply} through {device.name} into {source_load.name} and ground.",
                f"The source voltage moves until the device current through {source_load.name} matches the gate-controlled channel current.",
            ],
            why=[
                "The gate controls channel current while drawing almost no DC current.",
                "Negative local feedback at the source makes the output follow the gate instead of inverting it.",
                "Experience rule: output at source implies follower/buffer behavior; output at drain implies common-source gain.",
            ],
            states=[],
            equations=["Small signal follower gain ~= gm*Rs / (1 + gm*Rs)", "Vsource ~= Vgate - Vgs_bias for NMOS/JFET source follower"],
            regions=["DC bias/current setting", "small-signal buffer operation", "headroom limit when source approaches supply or ground"],
            probes=[f"Run .op for source bias current; run .ac and compare V({source})/V({gate}) close to +1 below bandwidth limits."],
            risks=["Follower output cannot swing all the way to the rail without headroom.", "Body effect and finite gm reduce gain below unity.", "Gate bias must define the operating point."],
            output_node=source,
            input_node=gate,
            stage_interactions=[
                "A source follower is often a loading-isolation stage between a high-impedance previous node and a low-impedance load.",
                "The next-stage load appears in the source resistance and changes gain and bias current.",
            ],
        )
    return None


def _recognize_mos_complementary_source_follower(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    upper_devices = [
        component for component in components
        if component.kind in {"mosfet", "jfet"} and not _is_pmos_device(component) and len(component.nodes) >= 3
    ]
    lower_devices = [
        component for component in components
        if _is_pmos_device(component) and len(component.nodes) >= 3
    ]
    for upper in upper_devices:
        upper_drain, upper_gate, upper_source = upper.nodes[:3]
        if upper_drain != supply:
            continue
        for lower in lower_devices:
            lower_drain, lower_gate, lower_source = lower.nodes[:3]
            if not _is_ground(lower_drain) or lower_source != upper_source:
                continue
            output = assumed_output_node or upper_source
            if output != upper_source:
                continue
            load = next(
                (
                    resistor for resistor in _two_terminal(components, "resistor")
                    if output in resistor.nodes[:2]
                    and upper_drain not in resistor.nodes[:2]
                    and lower_drain not in resistor.nodes[:2]
                    and upper_gate not in resistor.nodes[:2]
                    and lower_gate not in resistor.nodes[:2]
                ),
                None,
            )
            if load is None:
                continue
            drive_node, drive_parts = _find_common_drive_for_bjt_pair(
                components,
                upper_gate,
                lower_gate,
            )
            roles = {
                upper.name: "upper NMOS source follower sourcing output current from the positive rail",
                lower.name: "lower PMOS source follower sinking output current to the low-side rail",
                output: "shared source/output node driven by the complementary MOS pair",
                upper_gate: "upper gate drive, usually biased above the signal node",
                lower_gate: "lower gate drive, usually biased below the signal node",
                upper_drain: "positive supply drain rail for the sourcing NMOS",
                lower_drain: "low-side drain rail for the sinking PMOS",
                load.name: "output load/reference path that receives the push-pull current",
            }
            if drive_node:
                roles[drive_node] = "signal drive node between complementary gate-bias offsets"
            for part in drive_parts:
                roles[part.name] = "gate-bias/level-shift element that keeps both source followers near conduction"
            return _reading(
                topology="mos_complementary_source_follower",
                confidence=0.85,
                summary=f"{upper.name}/{lower.name} form a complementary MOS source-follower output stage: shared source node {output} follows drive node {drive_node} while the NMOS sources current and the PMOS sinks current.",
                component_roles=roles,
                current_paths=[
                    f"On positive output excursions, current is sourced from {supply} through {upper.name} into {load.name}.",
                    f"On negative output excursions or load-current reversal, current is sunk from {load.name} through {lower.name} to ground.",
                    "Both devices use local source feedback, so the shared output follows the input instead of acting as a voltage-gain inverter.",
                ],
                why=[
                    "The output is taken from sources, not drains, so the stage is a buffer/output-current booster.",
                    "Complementary MOS devices split load-current polarity: upper NMOS for sourcing, lower PMOS for sinking.",
                    "Gate-bias offsets reduce the dead band where neither source follower has enough |Vgs| to conduct.",
                ],
                states=[],
                equations=[
                    "Small-signal follower gain ~= close to +1 when either side is conducting",
                    "Upper NMOS current increases when drive/output rises above the load reference",
                    "Lower PMOS current increases when drive/output falls below the load reference",
                    "Crossover distortion appears if the gate-bias spread leaves a dead zone near zero load current",
                ],
                regions=["upper-device sourcing half-cycle", "lower-device sinking half-cycle", "crossover region", "rail/headroom limits"],
                probes=[
                    f"Save V({drive_node}), V({output}), Id({upper.name}), and Id({lower.name}).",
                    f"Verify V({output}) follows V({drive_node}) in phase while abs(Id({upper.name})) and abs(Id({lower.name})) steer on opposite half-cycles.",
                ],
                risks=[
                    "A single-source-follower reading misses the complementary sinking/sourcing role split.",
                    "Insufficient gate-bias spread causes crossover distortion around the handoff point.",
                    "Body effect and finite gm make the MOS follower gain lower than unity.",
                ],
                output_node=output,
                input_node=drive_node,
                stage_interactions=[
                    "This is usually an output buffer after a voltage-gain stage.",
                    "The load reference determines which half-cycle asks the upper or lower MOSFET to conduct.",
                ],
                waveform_expectations=[
                    f"V({output}) should be in phase with V({drive_node}) with gain near unity.",
                    f"abs(Id({upper.name})) should rise on the high-output half-cycle.",
                    f"abs(Id({lower.name})) should rise on the low-output half-cycle.",
                ],
            )
    return None


def _recognize_jfet_source_follower(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for device in components:
        if device.kind != "jfet" or len(device.nodes) < 3:
            continue
        drain, gate, source = device.nodes[:3]
        if drain != supply:
            continue
        source_load = _resistor_to_ground(components, source)
        if source_load is None:
            continue
        output = assumed_output_node or source
        if output != source:
            continue
        gate_bias = _resistor_to_ground(components, gate)
        return _reading(
            topology="jfet_source_follower",
            confidence=0.84,
            summary=f"{device.name} is a JFET source follower: source node {source} follows gate node {gate} while the source resistor self-biases Vgs negative.",
            component_roles={
                device.name: "depletion-mode JFET used as a high-input-impedance source follower",
                gate: "reverse-biased high-impedance input/control node",
                source: "source follower output and self-bias feedback node",
                drain: "positive drain supply rail",
                source_load.name: "source/load resistor that creates self-bias and output current",
            } | ({gate_bias.name: "gate return path that fixes the DC input reference"} if gate_bias is not None else {}),
            current_paths=[
                f"Drain/source current flows from {supply} through {device.name} into {source_load.name}.",
                f"The source rises until V({gate}) - V({source}) is negative enough to set the JFET current.",
                "Gate current should remain very small because the JFET gate junction is reverse-biased in normal operation.",
            ],
            why=[
                "The source resistor gives local negative feedback, so the output follows the gate instead of inverting it.",
                "Unlike an enhancement MOSFET follower, an N-channel JFET can self-bias with the gate near 0 V and the source positive.",
                "The operating point is set by the JFET transfer curve and source resistor, not by a positive threshold voltage.",
            ],
            states=[],
            equations=[
                "Small-signal follower gain ~= gm*Rs / (1 + gm*Rs)",
                "Vgs = Vgate - Vsource is negative for an N-channel self-biased JFET follower",
                "Id ~= Beta*(Vgs - Vto)^2 in the simple LTspice NJF model's active region",
            ],
            regions=["self-biased DC operation", "small-signal source-follower operation", "pinch-off/current-limit behavior", "headroom limits near rails"],
            probes=[
                f"Save V({gate}), V({source}), Id({device.name}), and optionally Ig({device.name}).",
                f"Verify V({source}) follows V({gate}) in phase, while V({gate})-V({source}) remains negative.",
                f"Check gate current is much smaller than drain current when Ig({device.name}) is available.",
            ],
            risks=[
                "Treating this as an enhancement MOS source follower hides the depletion-mode self-bias mechanism.",
                "Too small a source resistor can over-bias current; too large a resistor can pinch the device near cutoff.",
                "The source output still needs drain-source headroom and finite gm keeps gain below unity.",
            ],
            output_node=source,
            input_node=gate,
            stage_interactions=[
                "JFET source followers are useful as very high input-impedance buffers.",
                "The following load is effectively in parallel with the source resistor and changes bias and gain.",
            ],
            waveform_expectations=[
                f"V({source}) should follow V({gate}) in phase with gain below unity.",
                f"V({gate}) - V({source}) should stay negative for N-channel self-bias operation.",
                f"Id({device.name}) should set the source-resistor DC voltage, while Ig({device.name}) should be near zero if saved.",
            ],
        )
    return None


def _component_looks_like_signal_drive(component: Component) -> bool:
    text = f"{component.value} {component.line}".lower()
    if re.search(r"\b(sine|pulse|pwl|exp|sffm)\s*\(", text):
        return True
    if re.search(r"\bac\b", text):
        return True
    return False


def _recognize_jfet_current_sink(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for device in components:
        if device.kind != "jfet" or len(device.nodes) < 3:
            continue
        drain, gate, source = device.nodes[:3]
        if _is_ground(source):
            continue
        drain_load = _resistor_between(components, supply, drain)
        source_resistor = _resistor_to_ground(components, source)
        gate_reference = _component_between_node_and_ground(components, gate)
        if drain_load is None or source_resistor is None or gate_reference is None:
            continue
        if _component_looks_like_signal_drive(gate_reference):
            continue
        output = assumed_output_node or drain
        if output != drain:
            continue
        return _reading(
            topology="jfet_current_sink",
            confidence=0.82,
            summary=f"{device.name} is a self-biased JFET current sink: source resistor {source_resistor.name} sets negative Vgs, and drain node {drain} is the compliance/output node.",
            component_roles={
                device.name: "depletion-mode JFET used as a two-terminal-like current-limiting sink",
                drain_load.name: "load/compliance resistor that lets drain voltage move while current is regulated",
                source_resistor.name: "source self-bias resistor that turns drain current into negative Vgs feedback",
                gate_reference.name: "quiet gate reference rather than a signal input",
                gate: "reverse-biased gate reference node",
                source: "self-bias node; Vsource ~= Id*Rs",
                drain: "current-sink compliance/output node",
            },
            current_paths=[
                f"DC current flows from {supply} through {drain_load.name}, {device.name}, and {source_resistor.name} to ground.",
                f"If current rises, {source_resistor.name} raises V({source}), making V({gate})-V({source}) more negative and pushing JFET current back down.",
                "The drain voltage may move over its compliance range while the drain current changes much less than a resistor load would.",
            ],
            why=[
                "An N-channel JFET is normally on at Vgs=0, so a source resistor can create local negative feedback without a positive gate bias.",
                "The gate is a quiet reference, not the signal input of a common-source amplifier.",
                "The useful output variable is current flatness over drain voltage, limited by JFET pinch-off and drain-source headroom.",
            ],
            states=[],
            equations=[
                "Vgs = Vgate - Vsource ~= -Id*Rs for a grounded gate reference",
                "Id ~= Beta*(Vgs - Vto)^2 in the simple LTspice NJF active region",
                "Current-source compliance requires Vdrain - Vsource large enough to keep the JFET out of the ohmic region",
            ],
            regions=["self-biased current regulation", "drain-voltage compliance range", "low-Vds ohmic dropout", "pinch-off/cutoff at excessive source bias"],
            probes=[
                f"Save V({drain}), V({gate}), V({source}), Id({device.name}), and optionally Ig({device.name}).",
                f"Sweep or step V({drain}) and verify abs(Id({device.name})) stays nearly flat while V({gate})-V({source}) remains negative.",
                f"Check gate current is much smaller than drain current when Ig({device.name}) is available.",
            ],
            risks=[
                "Treating the quiet gate reference as a signal input mislabels the circuit as common-source gain.",
                "JFET parameter spread changes the regulated current substantially.",
                "If the drain voltage falls too close to the source, the current sink leaves compliance and behaves resistively.",
            ],
            output_node=drain,
            input_node=drain,
            stage_interactions=[
                "Downstream or upstream circuitry sees a high-output-resistance current sink, not a voltage-gain stage.",
                "The load resistor converts the nearly constant sink current into a drain compliance voltage.",
            ],
            waveform_expectations=[
                f"abs(Id({device.name})) should change only weakly while V({drain}) moves over the compliance range.",
                f"V({gate}) should stay quiet and V({gate})-V({source}) should remain negative.",
                f"V({source}) should move much less than V({drain}) because source self-bias current is nearly constant.",
            ],
        )
    return None


def _recognize_jfet_common_source(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for device in components:
        if device.kind != "jfet" or len(device.nodes) < 3:
            continue
        drain, gate, source = device.nodes[:3]
        drain_load = _resistor_between(components, supply, drain)
        if drain_load is None:
            continue
        source_resistor = None if _is_ground(source) else _resistor_to_ground(components, source)
        if not _is_ground(source) and source_resistor is None:
            continue
        source_bypass = None if _is_ground(source) else _capacitor_to_ground(components, source)
        output = assumed_output_node or drain
        if output != drain:
            continue
        gate_bias = _resistor_to_ground(components, gate)
        roles = {
            device.name: "depletion-mode JFET common-source transconductance device",
            drain_load.name: "drain load converting JFET drain-current changes into inverted voltage",
            gate: "reverse-biased high-impedance input/bias node",
            drain: "inverting drain output node",
        }
        if source_resistor is not None:
            roles[source_resistor.name] = "source self-bias / degeneration resistor that makes Vgs negative"
        if source_bypass is not None:
            roles[source_bypass.name] = "source bypass capacitor that raises AC gain above its pole"
        if gate_bias is not None:
            roles[gate_bias.name] = "gate return path fixing the DC input reference"
        equations = [
            "Small signal: Av ~= -gm * Rd_eff / (1 + gm*Rs_unbypassed)",
            "For an N-channel self-biased JFET, Vgs = Vgate - Vsource is negative",
            "Gate current is approximately zero while the gate junction is reverse-biased",
        ]
        if source_bypass is not None:
            equations.append("Above the source-bypass pole, AC source degeneration is reduced and gain rises.")
        return _reading(
            topology="jfet_common_source",
            confidence=0.84,
            summary=f"{device.name} is a JFET common-source gain stage: drain node {drain} is the inverted output and source node {source} sets negative self-bias.",
            component_roles=roles,
            current_paths=[
                f"Drain current flows {supply} -> {drain_load.name} -> {device.name} -> source path -> ground.",
                f"A positive gate change makes Vgs less negative, increasing JFET current and pulling {drain} downward.",
                "The source resistor raises the source voltage to establish the DC operating point without gate current.",
            ],
            why=[
                "Output at the drain means common-source voltage gain, so the output is inverted relative to the gate.",
                "The JFET is normally-on at Vgs=0 and is biased by making the source positive relative to the gate.",
                "Source degeneration stabilizes current and reduces gain unless bypassed.",
            ],
            states=[],
            equations=equations,
            regions=[
                "self-biased DC operation",
                "midband small-signal inverting gain",
                "source-bypass gain lift" if source_bypass is not None else "source-degenerated gain",
                "cutoff/ohmic limits if overdriven or if drain headroom collapses",
            ],
            probes=[
                f"Save V({gate}), V({source}), V({drain}), Id({device.name}), and optionally Ig({device.name}).",
                f"Verify V({drain}) is inverted relative to V({gate}).",
                f"Verify V({gate})-V({source}) is negative while Id({device.name}) sets the source-resistor voltage.",
            ],
            risks=[
                "Treating this as an enhancement MOSFET common-source stage hides the self-bias mechanism.",
                "The drain output can clip near ground if the drain resistor or bias current is too large.",
                "JFET parameter spread strongly shifts the operating point.",
            ],
            output_node=drain,
            input_node=gate,
            stage_interactions=[
                "The drain load and source degeneration jointly set gain and output headroom.",
                "A following load reduces effective drain resistance and gain.",
            ],
            waveform_expectations=[
                f"V({drain}) should be inverted relative to V({gate}).",
                f"V({gate}) - V({source}) should stay negative in normal self-biased operation.",
                f"Id({device.name}) should increase when V({gate}) rises and Ig({device.name}) should remain near zero if saved.",
            ],
        )
    return None


def _recognize_mosfet_common_source_diode_load(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for device in components:
        if device.kind != "mosfet" or _is_pmos_device(device) or len(device.nodes) < 3:
            continue
        drain, gate, source = device.nodes[:3]
        if not _is_ground(source):
            continue
        load = next(
            (
                item for item in components
                if item.kind == "mosfet"
                and _is_pmos_device(item)
                and len(item.nodes) >= 3
                and item.nodes[0] == drain
                and item.nodes[1] == drain
                and item.nodes[2] == supply
            ),
            None,
        )
        if load is None:
            continue
        input_ref = _component_between_node_and_ground(components, gate)
        if input_ref is None:
            continue
        output = assumed_output_node or drain
        if output != drain:
            continue
        return _reading(
            topology="mosfet_common_source_diode_load",
            confidence=0.84,
            summary=f"{device.name} is an NMOS common-source gain device loaded by diode-connected PMOS {load.name}; drain node {drain} is the inverted output.",
            component_roles={
                device.name: "NMOS common-source transconductance device",
                load.name: "diode-connected PMOS active load; gate tied to drain creates nonlinear small-signal load resistance",
                input_ref.name: "gate input/bias source for the NMOS device",
                gate: "high-impedance NMOS gate input",
                drain: "inverting output and PMOS gate/drain diode-connected node",
                supply: "PMOS source supply rail",
                source: "common source reference",
            },
            current_paths=[
                f"DC current flows from {supply} through diode-connected {load.name}, into {device.name}, and to ground.",
                f"A positive V({gate}) change increases {device.name} drain current and pulls {drain} downward.",
                f"When {drain} falls, diode-connected {load.name} gets larger |Vsg| and supplies more current, acting as an active load rather than a fixed resistor.",
            ],
            why=[
                "The input device is common-source because its source is the AC reference and its drain is the output.",
                "The PMOS gate-drain short makes the load current a function of output voltage, giving a nonlinear load resistance roughly 1/gm.",
                "Stack current continuity means NMOS and PMOS drain-current magnitudes should match while the output remains inside headroom.",
            ],
            states=[],
            equations=[
                "Small signal: Av ~= -gm_n / (gm_load + gds_n + gds_load)",
                "Diode-connected PMOS: Vgate = Vdrain = Vout, source = VDD, so |Vsg| = VDD - Vout",
                "Stack current: abs(Id(input NMOS)) ~= abs(Id(diode-connected PMOS))",
            ],
            regions=["DC bias point", "midband inverting gain with active load", "low-output/high-output headroom limits", "large-signal nonlinear load region"],
            probes=[
                f"Save V({gate}), V({drain}), V({supply}), Id({device.name}), and Id({load.name}).",
                f"Verify V({drain}) is inverted relative to V({gate}) while abs(Id({device.name})) and abs(Id({load.name})) nearly match.",
                f"Check V({supply})-V({drain}) keeps the PMOS diode-connected load biased on.",
            ],
            risks=[
                "Reading the diode-connected PMOS as a resistor hides the nonlinear load resistance and bias shift.",
                "The output swing is limited by both the NMOS low-side headroom and the PMOS diode-connected overdrive.",
                "Device mismatch and body effect change the bias current and small-signal gain.",
            ],
            output_node=drain,
            input_node=gate,
            stage_interactions=[
                "The previous stage drives a high-impedance MOS gate.",
                "The next stage sees a high-impedance but nonlinear output node rather than a fixed resistor divider.",
            ],
            waveform_expectations=[
                f"V({drain}) should be inverted relative to V({gate}).",
                f"abs(Id({device.name})) should increase when V({gate}) rises.",
                f"abs(Id({load.name})) should nearly equal abs(Id({device.name})) because the devices are stacked.",
            ],
        )
    return None


def _recognize_mosfet_common_source(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for device in components:
        if device.kind not in {"mosfet", "jfet"} or len(device.nodes) < 3:
            continue
        drain, gate, source = device.nodes[:3]
        drain_load = _resistor_between(components, supply, drain)
        if drain_load is None:
            continue
        source_resistor = None if _is_ground(source) else _resistor_to_ground(components, source)
        if not _is_ground(source) and source_resistor is None:
            continue
        source_bypass = None if _is_ground(source) else _capacitor_to_ground(components, source)
        miller_capacitor = _capacitor_between(components, drain, gate)
        output = assumed_output_node or drain
        if output != drain:
            continue
        roles = {
            device.name: "voltage-controlled current device",
            drain_load.name: "drain load converting current changes into voltage gain",
            gate: "high-impedance input/bias node",
            drain: "inverting output node",
        }
        if source_resistor is not None:
            roles[source_resistor.name] = "source degeneration resistor: local feedback and bias stabilization"
        if source_bypass is not None:
            roles[source_bypass.name] = "source bypass capacitor: increases AC gain above its pole"
        if miller_capacitor is not None:
            roles[miller_capacitor.name] = "Miller capacitance / drain-gate feedback capacitor: creates high-frequency gain rolloff and multiplies effective input capacitance"
        equations = ["Small signal: Av ~= -gm * Rd_eff", "Input current at gate is approximately zero at low frequency"]
        if source_resistor is not None:
            equations.append("With unbypassed source degeneration: Av ~= -gm*Rd_eff / (1 + gm*Rs)")
        if miller_capacitor is not None:
            equations.append("Miller input capacitance: Cin_eff ~= Cgd * (1 - Av)")
        return _reading(
            topology="mosfet_common_source",
            confidence=0.84,
            summary=f"{device.name} is a common-source gain stage; drain node {drain} is the inverted output.",
            component_roles=roles,
            current_paths=[
                f"Drain current flows {supply} -> {drain_load.name} -> {device.name} -> source path -> ground.",
                f"A positive gate change increases channel current, increasing the drop across {drain_load.name} and pulling {drain} down.",
            ],
            why=[
                "The gate voltage modulates channel current with high input impedance.",
                "The drain resistor converts that current variation into an inverted output voltage.",
                "Source degeneration is local feedback: it trades gain for bias stability and linearity.",
            ],
            states=[],
            equations=equations,
            regions=[
                "DC bias point",
                "midband small-signal inverting gain",
                "high-frequency Miller-capacitance rolloff" if miller_capacitor is not None else "parasitic-capacitance high-frequency limit",
                "triode/cutoff limits if overdriven",
            ],
            probes=[f"Run .op for Id and gm; run .ac and verify V({drain}) is inverted relative to V({gate}) and rolls off if drain-gate capacitance is present."],
            risks=["Gate bias and threshold spread dominate DC operating point.", "Drain swing clips near cutoff or triode region.", "Capacitances create high-frequency poles/Miller effect."],
            output_node=drain,
            input_node=gate,
            stage_interactions=[
                "Bias network and source degeneration set the usable operating point before gain can be trusted.",
                "Miller capacitance can make the previous stage see a much larger effective input capacitance.",
            ],
        )
    return None


def _recognize_jfet_common_gate(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for device in components:
        if device.kind != "jfet" or len(device.nodes) < 3:
            continue
        drain, gate, source = device.nodes[:3]
        drain_load = _resistor_between(components, supply, drain)
        if drain_load is None or _is_ground(source):
            continue
        gate_bias = _component_between_node_and_ground(components, gate)
        source_drive = _component_between_node_and_ground(components, source)
        if gate_bias is None or source_drive is None:
            continue
        if source_drive.kind not in {"voltage_source", "current_source"}:
            continue
        output = assumed_output_node or drain
        if output != drain:
            continue
        roles = {
            device.name: "depletion-mode JFET common-gate device: source voltage modulates reverse-biased Vgs",
            drain_load.name: "drain load converting JFET drain-current changes into non-inverted voltage",
            source_drive.name: "low-impedance source input drive/bias path",
            gate_bias.name: "gate bias / AC-ground reference that keeps the gate quiet",
            source: "low-impedance source input node",
            gate: "fixed reverse-biased gate reference",
            drain: "non-inverting drain output node",
        }
        return _reading(
            topology="jfet_common_gate",
            confidence=0.84,
            summary=f"{device.name} is a JFET common-gate gain stage: source node {source} is the low-impedance input, gate {gate} is quiet, and drain node {drain} is the non-inverted output.",
            component_roles=roles,
            current_paths=[
                f"Drain current flows {supply} -> {drain_load.name} -> {device.name} -> source input/bias path.",
                f"A positive source change makes Vgs more negative, reduces JFET current, reduces the drop across {drain_load.name}, and raises {drain}.",
                f"The gate node {gate} should stay nearly fixed while the source input controls drain current.",
            ],
            why=[
                "The stage is common-gate because the JFET gate is the AC reference while the signal enters the source.",
                "Source input variation changes Vgs with opposite sign, so drain current is anti-correlated with source voltage.",
                "The drain resistor converts that current change into a non-inverted output voltage.",
                "The JFET gate remains reverse-biased, giving very small gate current compared with drain current.",
            ],
            states=[],
            equations=[
                "Small signal: Av ~= +gm * Rd_eff for source-voltage input",
                "Vgs = Vgate - Vsource stays negative for an N-channel JFET",
                "Positive vsource -> smaller id -> smaller Rd drop -> higher vout",
                "Input resistance at source ~= 1/gm",
            ],
            regions=["self-biased/common-gate DC operation", "midband non-inverting gain", "cutoff/ohmic limits if source or drain headroom is overdriven"],
            probes=[
                f"Save V({source}), V({gate}), V({drain}), Id({device.name}), and optionally Ig({device.name}).",
                f"Verify V({drain}) is in phase with V({source}) while Id({device.name}) is anti-correlated with V({source}).",
                f"Verify V({gate}) is AC-quiet and V({gate})-V({source}) remains negative.",
            ],
            risks=[
                "A moving gate node breaks the common-gate assumption and mixes in source-follower/common-source behavior.",
                "The source input source must tolerate low input impedance.",
                "JFET parameter spread shifts the bias current and drain headroom.",
            ],
            output_node=drain,
            input_node=source,
            stage_interactions=[
                "The previous stage sees the low source input resistance.",
                "The drain node gives non-inverted voltage gain while the gate reference isolates input and output.",
            ],
            waveform_expectations=[
                f"V({drain}) should be in phase with source input V({source}).",
                f"Id({device.name}) should decrease when V({source}) increases.",
                f"V({gate}) should have much smaller AC swing than V({source}) and V({gate})-V({source}) should stay negative.",
            ],
        )
    return None


def _recognize_mosfet_common_gate(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for device in components:
        if device.kind not in {"mosfet", "jfet"} or len(device.nodes) < 3:
            continue
        drain, gate, source = device.nodes[:3]
        drain_load = _resistor_between(components, supply, drain)
        if drain_load is None or _is_ground(source):
            continue
        gate_bias = _component_between_node_and_ground(components, gate)
        source_drive = _component_between_node_and_ground(components, source)
        if gate_bias is None or source_drive is None:
            continue
        if source_drive.kind not in {"voltage_source", "current_source"}:
            continue
        output = assumed_output_node or drain
        if output != drain:
            continue
        roles = {
            device.name: "common-gate input device: source voltage modulates gate-source voltage and drain current",
            drain_load.name: "drain load converting drain-current variation into output voltage",
            source_drive.name: "low-impedance source input drive/bias path",
            gate_bias.name: "gate bias / AC-ground-like reference",
            source: "low-impedance signal input at the source",
            gate: "fixed gate bias node, ideally quiet for AC",
            drain: "non-inverting high-impedance output node",
        }
        return _reading(
            topology="mosfet_common_gate",
            confidence=0.83,
            summary=f"{device.name} is a common-gate gain stage: the signal enters source node {source}, gate {gate} is biased/AC-grounded, and drain node {drain} is the non-inverted output.",
            component_roles=roles,
            current_paths=[
                f"Drain current flows {supply} -> {drain_load.name} -> {device.name} -> source input/bias path.",
                f"A positive source change reduces Vgs, reduces drain current, reduces the drop across {drain_load.name}, and raises {drain}.",
                f"The gate node {gate} should stay nearly quiet while the source input controls current.",
            ],
            why=[
                "The stage is common-gate because the gate is the AC reference, not the signal input or output.",
                "Source input variation changes Vgs with opposite sign, so drain current is anti-correlated with source voltage.",
                "The drain resistor converts that current change into a non-inverted output voltage.",
                "The source input is low impedance, so the stage is useful for current/voltage transfer and cascode-like isolation.",
            ],
            states=[],
            equations=[
                "Small signal: Av ~= +gm * Rd_eff for source-voltage input",
                "Vgs = Vgate - Vsource",
                "Positive vsource -> smaller id -> smaller Rd drop -> higher vout",
                "Input resistance at source ~= 1/gm",
            ],
            regions=["DC bias/headroom", "midband non-inverting common-gate gain", "triode/cutoff limits if the source or drain is overdriven"],
            probes=[
                f"Save V({source}), V({gate}), V({drain}), and Id({device.name}).",
                f"Verify V({drain}) is in phase with V({source}) while Id({device.name}) is anti-correlated with V({source}).",
            ],
            risks=[
                "The gate must be low impedance for AC; a moving gate turns the stage into another mixed topology.",
                "The source input source must tolerate low input impedance.",
                "Drain output needs headroom away from both rails and enough Vds to avoid triode operation.",
            ],
            output_node=drain,
            input_node=source,
            stage_interactions=[
                "The previous stage sees the low source input resistance.",
                "The drain node provides non-inverted voltage gain while the gate reference isolates the input from the output.",
            ],
            waveform_expectations=[
                f"V({drain}) should be in phase with source input V({source}).",
                f"Id({device.name}) should decrease when V({source}) increases.",
                f"V({gate}) should have much smaller AC swing than V({source}) when the gate is properly AC-grounded.",
            ],
        )
    return None


def _is_pmos_device(component: Component) -> bool:
    return component.kind == "mosfet" and "pmos" in f"{component.value} {component.line}".lower()


def _recognize_pmos_source_follower(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for device in components:
        if not _is_pmos_device(device) or len(device.nodes) < 3:
            continue
        drain, gate, source = device.nodes[:3]
        if not _is_ground(drain) or source == gate:
            continue
        source_pullup = _resistor_between(components, source, supply)
        if source_pullup is None:
            continue
        gate_drive = _component_between_node_and_ground(components, gate)
        if gate_drive is None:
            continue
        output = assumed_output_node or source
        if output != source:
            continue
        roles = {
            device.name: "high-side PMOS common-drain buffer: gate voltage controls a source follower output",
            gate_drive.name: "gate input/bias drive path",
            gate: "high-impedance gate input node",
            source: "PMOS source follower output node",
            drain: "low-side common drain rail",
            source_pullup.name: "pull-up/load resistor setting source current and output headroom",
        }
        return _reading(
            topology="pmos_source_follower",
            confidence=0.83,
            summary=f"{device.name} is a high-side PMOS source follower: output source node {source} follows gate node {gate} in phase, about one |Vgs| above it, through pull-up/load {source_pullup.name}.",
            component_roles=roles,
            current_paths=[
                f"Current flows from {supply} through {source_pullup.name} into source node {source}, then through {device.name} to the low-side drain rail.",
                f"The source voltage moves until the pull-up current through {source_pullup.name} matches the PMOS gate-controlled channel current.",
                f"If {source} rises too far above {gate}, |Vgs| rises, {device.name} sinks more current, and the output is pulled back down.",
                f"If {source} falls toward {gate}, |Vgs| shrinks, {device.name} turns off, and {source_pullup.name} pulls the output back up.",
            ],
            why=[
                "The source is the output node, so local source feedback makes the stage follow the gate instead of invert it.",
                "For a PMOS follower the DC level is shifted upward: the source sits about one |Vgs| above the gate.",
                "Because output current is supplied by the pull-up resistor, current magnitude decreases as the gate and source rise toward the positive rail.",
            ],
            states=[],
            equations=[
                "Small-signal follower gain ~= gm*Rpullup / (1 + gm*Rpullup)",
                "Vout ~= Vgate + |Vgs_bias|",
                f"|Id({device.name})| ~= ({supply} - Vout) / {source_pullup.name}",
            ],
            regions=["DC bias/current setting", "small-signal buffer operation", "cutoff when gate is too high", "headroom limit near either rail"],
            probes=[
                f"Run .tran and verify V({source}) is in phase with V({gate}) with gain near but below 1.",
                f"Check V({source}) - V({gate}) for the PMOS |Vgs| offset.",
                f"Save Id({device.name}) and compare abs(Id) against V({gate}); it should decrease as gate voltage rises.",
            ],
            risks=[
                "The output cannot swing all the way to the positive rail because the pull-up resistor still needs voltage headroom.",
                "Body effect changes the required |Vgs| when the PMOS bulk is not tied to the moving source.",
                "This PMOS follower sinks current; a source-only load may need an NMOS or push-pull partner.",
            ],
            output_node=source,
            input_node=gate,
            stage_interactions=[
                "A PMOS source follower is the complementary high-side buffer to an NMOS source follower.",
                "The following load and pull-up network directly set source current and available swing.",
            ],
            waveform_expectations=[
                f"V({source}) should be non-inverted relative to V({gate}) with gain near unity.",
                f"V({source}) - V({gate}) should stay near the PMOS |Vgs| bias in the active region.",
                f"abs(Id({device.name})) should decrease when V({gate}) and V({source}) rise toward {supply}.",
            ],
        )
    return None


def _recognize_pmos_common_source(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for device in components:
        if not _is_pmos_device(device) or len(device.nodes) < 3:
            continue
        drain, gate, source = device.nodes[:3]
        if source != supply:
            continue
        drain_load = _resistor_to_ground(components, drain)
        if drain_load is None:
            continue
        gate_drive = _component_between_node_and_ground(components, gate)
        if gate_drive is None:
            continue
        output = assumed_output_node or drain
        if output != drain:
            continue
        roles = {
            device.name: "high-side PMOS common-source device: gate voltage controls source-to-drain current",
            drain_load.name: "low-side drain load converting PMOS current variation into output voltage",
            gate_drive.name: "gate input/bias drive path",
            gate: "high-impedance gate input node",
            source: "positive source rail for the high-side PMOS",
            drain: "inverting drain output node pulled by the low-side load",
        }
        return _reading(
            topology="pmos_common_source",
            confidence=0.83,
            summary=f"{device.name} is a high-side PMOS common-source gain stage; drain node {drain} is the inverted output through low-side load {drain_load.name}.",
            component_roles=roles,
            current_paths=[
                f"Signal-controlled current flows {source} -> {device.name} -> {drain_load.name} -> ground.",
                f"A positive gate change makes Vgs less negative, reducing PMOS current and pulling {drain} downward through {drain_load.name}.",
                f"A negative gate change increases source-to-drain current and raises {drain}.",
            ],
            why=[
                "The PMOS source is the common high-side rail, so the gate modulates current while the drain is the output.",
                "Because the drain load returns to ground, less PMOS current lowers the drain/output voltage.",
                "The voltage gain is still inverting with respect to the gate, but the valid headroom is measured between drain and the positive source rail.",
            ],
            states=[],
            equations=[
                "Small signal: Av ~= -gm_p * Rd_eff",
                "Vsg = Vsource - Vgate",
                "Positive vgate -> smaller |Id| -> lower vout",
                "PMOS saturation/headroom: Vsd must stay above the overdrive margin",
            ],
            regions=["DC high-side bias/headroom", "midband inverting common-source gain", "triode/cutoff limits if the gate or drain is overdriven"],
            probes=[
                f"Save V({gate}), V({drain}), V({source}), and Id({device.name}).",
                f"Verify V({drain}) is inverted relative to V({gate}) while abs(Id({device.name})) decreases when V({gate}) increases.",
            ],
            risks=[
                "PMOS current sign in LTspice can be opposite the intuitive source-to-drain current, so compare current magnitude for operation checks.",
                "The drain output must remain below the source rail by enough Vsd headroom.",
                "A low-side load makes the output fall when the PMOS turns off.",
            ],
            output_node=drain,
            input_node=gate,
            stage_interactions=[
                "The gate remains a high-impedance input, but the signal is referenced to a high-side source rail.",
                "The low-side load converts high-side PMOS current into output voltage.",
            ],
            waveform_expectations=[
                f"V({drain}) should be inverted relative to gate voltage V({gate}).",
                f"abs(Id({device.name})) should decrease when V({gate}) increases.",
                f"V({drain}) should retain headroom below the source rail V({source}).",
            ],
        )
    return None


def _recognize_mosfet_cascode_common_source(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    devices = [
        component for component in components
        if component.kind in {"mosfet", "jfet"} and len(component.nodes) >= 3
    ]
    for lower in devices:
        lower_drain, lower_gate, lower_source = lower.nodes[:3]
        source_resistor = None if _is_ground(lower_source) else _resistor_to_ground(components, lower_source)
        if not _is_ground(lower_source) and source_resistor is None:
            continue
        for upper in devices:
            if upper is lower:
                continue
            upper_drain, upper_gate, upper_source = upper.nodes[:3]
            if upper_source != lower_drain:
                continue
            if upper_gate in {lower_gate, upper_drain, upper_source}:
                continue
            drain_load = _resistor_between(components, supply, upper_drain)
            if drain_load is None:
                continue
            output = assumed_output_node or upper_drain
            if output != upper_drain:
                continue
            gate_bias_component = _component_between_node_and_ground(components, upper_gate)
            roles = {
                lower.name: "lower common-source input device: gate voltage controls stack current",
                upper.name: "upper common-gate cascode device: holds lower drain nearly fixed and routes current to the output",
                drain_load.name: "drain load converting cascode stack current into output voltage",
                lower_gate: "high-impedance signal input gate",
                upper_gate: "cascode bias gate / AC-ground-like control node",
                lower_drain: "low-swing intermediate cascode node shielding the input device drain",
                upper_drain: "inverting high-impedance output node",
            }
            if source_resistor is not None:
                roles[source_resistor.name] = "lower source degeneration resistor: bias/local feedback for the input device"
            if gate_bias_component is not None:
                roles[gate_bias_component.name] = "cascode-gate DC bias source/path"
            return _reading(
                topology="mosfet_cascode_common_source",
                confidence=0.88,
                summary=f"{lower.name}/{upper.name} form an NMOS cascode common-source stage: {lower.name} senses the input, {upper.name} holds node {lower_drain} low-swing, and {upper_drain} is the inverted output.",
                component_roles=roles,
                current_paths=[
                    f"Signal-controlled drain current flows {supply} -> {drain_load.name} -> {upper.name} -> {lower.name} -> source return.",
                    f"A positive gate change on {lower_gate} increases stack current, increasing the drop across {drain_load.name} and pulling {upper_drain} downward.",
                    f"The cascode gate bias at {upper_gate} makes {upper.name} act like a common-gate device, so {lower_drain} moves much less than {upper_drain}.",
                ],
                why=[
                    "The lower MOSFET is still the transconductance device, so the output is inverted like a common-source stage.",
                    "The upper common-gate device keeps the lower drain nearly constant, reducing Miller feedback and increasing output resistance.",
                    "Both devices carry the same stack current, so current equality is a key sanity check.",
                ],
                states=[],
                equations=[
                    "Small signal: Av ~= -gm_lower * Rout_eff",
                    "Cascode shield: |v_mid| << |v_out|",
                    "Stack current: Id(lower) ~= Id(cascode)",
                    "Reduced Miller: lower drain is not the large-swing output node",
                ],
                regions=["DC stack bias/headroom", "midband inverting cascode gain", "cascode compliance/headroom limits", "high-frequency reduced-Miller behavior"],
                probes=[
                    f"Save V({lower_gate}), V({lower_drain}), V({upper_drain}), Id({lower.name}), and Id({upper.name}).",
                    f"Verify V({lower_drain}) swing is much smaller than V({upper_drain}) while Id({lower.name}) ~= Id({upper.name}).",
                ],
                risks=[
                    "The cascode needs enough voltage headroom across both MOSFETs and the drain load.",
                    "Wrong cascode bias can push the upper device or lower device out of saturation.",
                    "The intermediate node is not the output; treating it as an ordinary common-source drain misses the cascode shield.",
                ],
                output_node=upper_drain,
                input_node=lower_gate,
                stage_interactions=[
                    "The input device behaves as a common-source transconductor.",
                    "The cascode device isolates the input device drain from the large output swing seen by the next stage/load.",
                ],
                waveform_expectations=[
                    f"V({upper_drain}) should be inverted relative to V({lower_gate}).",
                    f"V({lower_drain}) should have much smaller AC swing than V({upper_drain}).",
                    f"Id({lower.name}) and Id({upper.name}) should match because the devices are stacked.",
                ],
            )
    return None


def _component_between_node_and_ground(components: list[Component], node: str) -> Component | None:
    for component in components:
        if len(component.nodes) >= 2 and node in component.nodes[:2] and _ground_side(component):
            return component
    return None


def _is_pnp_device(component: Component) -> bool:
    return component.kind == "bjt" and "pnp" in f"{component.value} {component.line}".lower()


def _find_common_drive_for_bjt_pair(
    components: list[Component],
    base_a: str,
    base_b: str,
) -> tuple[str, list[Component]]:
    if base_a == base_b:
        return base_a, []
    candidates_a: dict[str, Component] = {}
    candidates_b: dict[str, Component] = {}
    for component in _two_terminal(components):
        if component.kind not in {"voltage_source", "resistor", "capacitor"}:
            continue
        if base_a in component.nodes[:2]:
            other = _other_node(component, base_a)
            if other and other not in {base_a, base_b}:
                candidates_a[other] = component
        if base_b in component.nodes[:2]:
            other = _other_node(component, base_b)
            if other and other not in {base_a, base_b}:
                candidates_b[other] = component
    shared = sorted(set(candidates_a) & set(candidates_b))
    if shared:
        node = shared[0]
        return node, [candidates_a[node], candidates_b[node]]
    return base_a, []


def _recognize_bjt_complementary_emitter_follower(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    npn_devices = [
        component for component in components
        if component.kind == "bjt" and not _is_pnp_device(component) and len(component.nodes) >= 3
    ]
    pnp_devices = [
        component for component in components
        if _is_pnp_device(component) and len(component.nodes) >= 3
    ]
    for upper in npn_devices:
        upper_collector, upper_base, upper_emitter = upper.nodes[:3]
        if upper_collector != supply:
            continue
        for lower in pnp_devices:
            lower_collector, lower_base, lower_emitter = lower.nodes[:3]
            if not _is_ground(lower_collector) or lower_emitter != upper_emitter:
                continue
            output = assumed_output_node or upper_emitter
            if output != upper_emitter:
                continue
            load = next(
                (
                    resistor for resistor in _two_terminal(components, "resistor")
                    if output in resistor.nodes[:2]
                    and upper_collector not in resistor.nodes[:2]
                    and lower_collector not in resistor.nodes[:2]
                    and upper_base not in resistor.nodes[:2]
                    and lower_base not in resistor.nodes[:2]
                ),
                None,
            )
            if load is None:
                continue
            drive_node, drive_parts = _find_common_drive_for_bjt_pair(
                components,
                upper_base,
                lower_base,
            )
            roles = {
                upper.name: "upper NPN emitter follower sourcing output current from the positive rail",
                lower.name: "lower PNP emitter follower sinking output current to the low-side rail",
                output: "shared emitter/output node driven by the complementary pair",
                upper_base: "upper base drive, usually biased above the signal node",
                lower_base: "lower base drive, usually biased below the signal node",
                upper_collector: "positive supply collector rail for the sourcing device",
                lower_collector: "low-side collector rail for the sinking device",
                load.name: "output load/reference path that receives the push-pull current",
            }
            if drive_node:
                roles[drive_node] = "signal drive node between the complementary base-bias offsets"
            for part in drive_parts:
                roles[part.name] = "base-bias/level-shift element that reduces crossover dead zone"
            return _reading(
                topology="bjt_complementary_emitter_follower",
                confidence=0.86,
                summary=f"{upper.name}/{lower.name} form a complementary push-pull emitter follower: shared emitter node {output} follows drive node {drive_node} while the NPN sources current and the PNP sinks current.",
                component_roles=roles,
                current_paths=[
                    f"On positive output excursions, current is sourced from {supply} through {upper.name} into {load.name}.",
                    f"On negative output excursions or load-current reversal, current is sunk from {load.name} through {lower.name} to ground.",
                    "Both devices use local emitter feedback, so the shared output follows the input instead of acting as a voltage-gain inverter.",
                ],
                why=[
                    "The output is taken from emitters, not collectors, so the stage is a buffer/output-current booster.",
                    "Complementary devices split the load current polarity: upper NPN for sourcing, lower PNP for sinking.",
                    "Base-bias offsets or diode/Vbe spreaders reduce the dead band where neither device conducts.",
                ],
                states=[],
                equations=[
                    "Small-signal follower gain ~= close to +1 when either side is conducting",
                    "Upper current increases when the drive/output rises above the load reference",
                    "Lower current increases when the drive/output falls below the load reference",
                    "Crossover distortion appears if the base bias leaves a dead zone near zero load current",
                ],
                regions=["upper-device sourcing half-cycle", "lower-device sinking half-cycle", "crossover region", "rail/headroom limits"],
                probes=[
                    f"Save V({drive_node}), V({output}), Ic({upper.name}), and Ic({lower.name}).",
                    f"Verify V({output}) follows V({drive_node}) in phase while abs(Ic({upper.name})) and abs(Ic({lower.name})) steer on opposite half-cycles.",
                ],
                risks=[
                    "A single-follower reading misses the complementary sinking/sourcing role split.",
                    "Insufficient base-bias offset causes crossover distortion around the handoff point.",
                    "Thermal runaway and shoot-through are practical risks in real class-AB output stages.",
                ],
                output_node=output,
                input_node=drive_node,
                stage_interactions=[
                    "This is usually an output buffer after a voltage-gain stage.",
                    "The load reference determines which half-cycle asks the upper or lower transistor to conduct.",
                ],
                waveform_expectations=[
                    f"V({output}) should be in phase with V({drive_node}) with gain near unity.",
                    f"abs(Ic({upper.name})) should rise on the high-output half-cycle.",
                    f"abs(Ic({lower.name})) should rise on the low-output half-cycle.",
                ],
            )
    return None


def _recognize_pnp_emitter_follower(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for transistor in components:
        if not _is_pnp_device(transistor) or len(transistor.nodes) < 3:
            continue
        collector, base, emitter = transistor.nodes[:3]
        if not _is_ground(collector) or collector == base or emitter == base:
            continue
        emitter_pullup = _resistor_between(components, emitter, supply)
        if emitter_pullup is None:
            continue
        output = assumed_output_node or emitter
        if output != emitter:
            continue
        base_bias = _resistor_to_ground(components, base)
        roles = {
            transistor.name: "PNP common-collector buffer: base voltage controls a high-side emitter output",
            base: "input/base control node",
            emitter: "PNP emitter follower output node",
            collector: "low-side common collector rail",
            emitter_pullup.name: "pull-up/load resistor setting emitter current and output headroom",
        }
        if base_bias is not None:
            roles[base_bias.name] = "base-bias return path"
        return _reading(
            topology="pnp_emitter_follower",
            confidence=0.84,
            summary=f"{transistor.name} is a high-side PNP common-collector emitter follower: output {emitter} follows base node {base} in phase, about one Vbe above it, while {emitter_pullup.name} supplies the emitter current.",
            component_roles=roles,
            current_paths=[
                f"Current flows from {supply} through {emitter_pullup.name} into emitter node {emitter}, then through {transistor.name} to the low-side collector rail.",
                "Base current is small compared with emitter/load current, so the stage buffers the previous node while sinking load current.",
                f"If {emitter} rises too far above {base}, Veb rises, {transistor.name} sinks more current, and the output is pulled back down.",
                f"If {emitter} falls toward {base}, Veb shrinks, {transistor.name} turns off, and {emitter_pullup.name} pulls the output back up.",
            ],
            why=[
                "Emitter feedback makes the output follow the input instead of invert it.",
                "For a PNP follower the DC level is shifted upward: the emitter sits about one Vbe above the base.",
                "Because the output current comes through the pull-up resistor, current magnitude decreases as the base and emitter rise toward the positive rail.",
            ],
            states=[],
            equations=[
                "Small-signal follower gain ~= Re_pullup / (Re_pullup + re)",
                "Vout ~= Vbase + Veb",
                f"|Ic({transistor.name})| ~= ({supply} - Vout) / {emitter_pullup.name}",
            ],
            regions=["DC bias", "small-signal buffer operation", "cutoff when base is too high", "headroom limit near either rail"],
            probes=[
                f"Run .tran and verify V({emitter}) is in phase with V({base}) with gain near but below 1.",
                f"Check V({emitter}) - V({base}) for the PNP Veb offset.",
                f"Save Ic({transistor.name}) and compare abs(Ic) against V({base}); it should decrease as base voltage rises.",
            ],
            risks=[
                "The output cannot swing all the way to the positive rail because the pull-up resistor still needs voltage headroom.",
                "The Veb drop shifts the DC level and changes with temperature/current.",
                "This complementary follower sinks current; a source-only load may need an NPN or push-pull partner.",
            ],
            output_node=emitter,
            input_node=base,
            stage_interactions=[
                "A PNP emitter follower is the complementary common-collector buffer to the NPN emitter follower.",
                "The following load and pull-up network directly set the emitter current and available swing.",
            ],
            waveform_expectations=[
                f"V({emitter}) should be non-inverted relative to V({base}) with gain near unity.",
                f"V({emitter}) - V({base}) should stay near one PNP Veb in the active region.",
                f"abs(Ic({transistor.name})) should decrease when V({base}) and V({emitter}) rise toward {supply}.",
            ],
            )
    return None


def _recognize_bjt_sziklai_emitter_follower(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    npn_devices = [
        component for component in components
        if component.kind == "bjt" and not _is_pnp_device(component) and len(component.nodes) >= 3
    ]
    pnp_devices = [
        component for component in components
        if _is_pnp_device(component) and len(component.nodes) >= 3
    ]
    for driver in npn_devices:
        driver_collector, driver_base, driver_emitter = driver.nodes[:3]
        if driver_collector in {driver_base, driver_emitter} or driver_base == driver_emitter:
            continue
        for pass_device in pnp_devices:
            pass_collector, pass_base, pass_emitter = pass_device.nodes[:3]
            if pass_emitter != supply:
                continue
            if pass_base != driver_collector or pass_collector != driver_emitter:
                continue
            emitter_load = _resistor_to_ground(components, pass_collector)
            if emitter_load is None:
                continue
            output = assumed_output_node or pass_collector
            if output != pass_collector:
                continue
            pullup = _resistor_between(components, supply, pass_base)
            roles = {
                driver.name: "Sziklai/CFP input NPN: senses output error at its emitter and controls the PNP pass base",
                pass_device.name: "Sziklai/CFP high-side PNP pass device: supplies most load current into the output",
                driver_base: "external input/base control node",
                pass_base: "feedback control node / PNP base driven by the NPN collector",
                pass_collector: "compound emitter-follower output node and NPN emitter feedback node",
                pass_emitter: "positive supply rail feeding the PNP pass device",
                emitter_load.name: "output load/current-setting resistor",
            }
            if pullup is not None:
                roles[pullup.name] = "PNP base pull-up/off-bias path that the NPN driver pulls against"
            return _reading(
                topology="bjt_sziklai_emitter_follower",
                confidence=0.84,
                summary=f"{driver.name}/{pass_device.name} form a Sziklai complementary-feedback emitter follower: output {output} follows input {driver_base} with about one Vbe drop while {pass_device.name} supplies most load current.",
                component_roles=roles,
                current_paths=[
                    f"When V({driver_base}) rises above V({output}) by about Vbe, {driver.name} pulls {pass_base} lower.",
                    f"Pulling {pass_base} below {supply} turns on {pass_device.name}, sourcing load current from {supply} into {emitter_load.name}.",
                    f"The shared output/emitter feedback node {output} rises until {driver.name}'s Vbe error is reduced.",
                ],
                why=[
                    "Although the PNP pass transistor's collector is the output, the NPN emitter feedback loop makes the compound pair non-inverting.",
                    "Only the NPN driver base-emitter junction sits directly between input and output, so the DC offset is about one Vbe instead of a Darlington two-Vbe drop.",
                    "The pass transistor carries load current while the input transistor mainly supplies base-control current.",
                ],
                states=[],
                equations=[
                    "Small-signal follower gain ~= close to +1 when the feedback pair is biased active",
                    "Vout ~= Vin - Vbe(driver)",
                    f"abs(Ic({pass_device.name})) >> abs(Ic({driver.name})) in normal current-buffer operation",
                    f"V({pass_base}) moves only enough to set the PNP pass current",
                ],
                regions=["DC bias", "small-signal feedback-follower operation", "cutoff when input is below about one Vbe", "high-side pass-device headroom limit"],
                probes=[
                    f"Save V({driver_base}), V({pass_base}), V({output}), Ic({driver.name}), and Ic({pass_device.name}).",
                    f"Verify V({output}) follows V({driver_base}) in phase with about one Vbe of DC offset.",
                    f"Check abs(Ic({pass_device.name})) is much larger than abs(Ic({driver.name})) while V({pass_base}) has small feedback motion.",
                ],
                risks=[
                    "A PNP common-emitter-only reading misses the local negative feedback that makes the compound stage a follower.",
                    "The feedback pair can oscillate with capacitive loads unless compensated.",
                    "The output still needs pass-device headroom and can saturate near the rail or under heavy load.",
                ],
                output_node=output,
                input_node=driver_base,
                stage_interactions=[
                    "A Sziklai pair is often used as a lower-offset alternative to a Darlington current buffer.",
                    "The PNP base/control node is an internal feedback node, not the signal output.",
                ],
                waveform_expectations=[
                    f"V({output}) should follow V({driver_base}) in phase with gain near unity.",
                    f"V({driver_base}) - V({output}) should be roughly one Vbe drop, not two.",
                    f"abs(Ic({pass_device.name})) should be much larger than abs(Ic({driver.name})).",
                ],
            )
    return None


def _recognize_pnp_common_emitter(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for transistor in components:
        if not _is_pnp_device(transistor) or len(transistor.nodes) < 3:
            continue
        collector, base, emitter = transistor.nodes[:3]
        if emitter != supply or collector == base:
            continue
        collector_load = _resistor_to_ground(components, collector)
        if collector_load is None:
            continue
        base_drive = _component_between_node_and_ground(components, base)
        if base_drive is None:
            continue
        output = assumed_output_node or collector
        if output != collector:
            continue
        roles = {
            transistor.name: "high-side PNP common-emitter device: base voltage controls emitter-to-collector current",
            collector_load.name: "low-side collector load converting PNP current variation into output voltage",
            base_drive.name: "base input/bias drive path",
            base: "base input node referenced below the emitter rail",
            emitter: "positive emitter rail for the high-side PNP",
            collector: "inverting collector output node pulled by the low-side load",
        }
        return _reading(
            topology="pnp_common_emitter",
            confidence=0.83,
            summary=f"{transistor.name} is a high-side PNP common-emitter gain stage; collector node {collector} is the inverted output through low-side load {collector_load.name}.",
            component_roles=roles,
            current_paths=[
                f"Signal-controlled current flows {emitter} -> {transistor.name} -> {collector_load.name} -> ground.",
                f"A positive base change reduces emitter-base forward bias, reducing PNP current and pulling {collector} downward through {collector_load.name}.",
                f"A negative base change increases emitter-to-collector current and raises {collector}.",
            ],
            why=[
                "The PNP emitter is the common high-side rail, so the base modulates current while the collector is the output.",
                "Because the collector load returns to ground, less PNP current lowers the collector/output voltage.",
                "The voltage gain is still inverting with respect to the base, but valid headroom is measured between collector and the positive emitter rail.",
            ],
            states=[],
            equations=[
                "Small signal: Av ~= -gm_pnp * Rc_eff",
                "Veb = Vemitter - Vbase",
                "Positive vbase -> smaller |Ic| -> lower vout",
                "PNP active/headroom: Vec must stay above the saturation margin",
            ],
            regions=["DC high-side bias/headroom", "midband inverting common-emitter gain", "saturation/cutoff limits if the base or collector is overdriven"],
            probes=[
                f"Save V({base}), V({collector}), V({emitter}), and Ic({transistor.name}).",
                f"Verify V({collector}) is inverted relative to V({base}) while abs(Ic({transistor.name})) decreases when V({base}) increases.",
            ],
            risks=[
                "PNP current sign in LTspice can be opposite the intuitive emitter-to-collector current, so compare current magnitude for operation checks.",
                "The collector output must remain below the emitter rail by enough headroom.",
                "A low-side collector load makes the output fall when the PNP turns off.",
            ],
            output_node=collector,
            input_node=base,
            stage_interactions=[
                "The base remains a current-controlled input around the high-side emitter rail.",
                "The low-side load converts high-side PNP collector current into output voltage.",
            ],
            waveform_expectations=[
                f"V({collector}) should be inverted relative to base voltage V({base}).",
                f"abs(Ic({transistor.name})) should decrease when V({base}) increases.",
                f"V({collector}) should retain headroom below the emitter rail V({emitter}).",
            ],
        )
    return None


def _recognize_bjt_common_base(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for transistor in components:
        if transistor.kind != "bjt" or len(transistor.nodes) < 3:
            continue
        collector, base, emitter = transistor.nodes[:3]
        collector_load = _resistor_between(components, supply, collector)
        if collector_load is None:
            continue
        if _is_ground(emitter):
            continue
        base_bias = _component_between_node_and_ground(components, base)
        emitter_drive = _component_between_node_and_ground(components, emitter)
        if base_bias is None or emitter_drive is None:
            continue
        if emitter_drive.kind not in {"voltage_source", "current_source"}:
            continue
        output = assumed_output_node or collector
        if output != collector:
            continue
        roles = {
            transistor.name: "common-base BJT gain device: emitter voltage modulates base-emitter voltage and collector current",
            collector_load.name: "collector load converting collector-current variation into output voltage",
            emitter_drive.name: "low-impedance emitter input drive/bias path",
            base_bias.name: "base bias / AC-ground-like reference",
            emitter: "low-impedance signal input at the emitter",
            base: "fixed base bias node, ideally quiet for AC",
            collector: "non-inverting high-impedance output node",
        }
        return _reading(
            topology="bjt_common_base",
            confidence=0.83,
            summary=f"{transistor.name} is a common-base gain stage: the signal enters the emitter node {emitter}, the base {base} is biased/AC-grounded, and collector node {collector} is the non-inverted output.",
            component_roles=roles,
            current_paths=[
                f"Collector current flows {supply} -> {collector_load.name} -> {transistor.name} -> emitter input/bias path.",
                f"A positive emitter change reduces Vbe, reduces collector current, reduces the drop across {collector_load.name}, and raises {collector}.",
                f"The base node {base} should stay nearly quiet while the emitter input controls current.",
            ],
            why=[
                "The stage is common-base because the base is the AC reference, not the signal input or output.",
                "Emitter input variation changes Vbe with opposite sign, so collector current is anti-correlated with emitter voltage.",
                "The collector resistor converts that current change into a non-inverted output voltage.",
                "The emitter input is low impedance, so the stage is useful for current/voltage transfer and cascode-like isolation.",
            ],
            states=[],
            equations=[
                "Small signal: Av ~= +gm * Rc_eff for emitter-voltage input",
                "Vbe = Vbase - Vemitter",
                "Positive vemitter -> smaller ic -> smaller Rc drop -> higher vout",
                "Input resistance at emitter ~= 1/gm",
            ],
            regions=["DC bias/headroom", "midband non-inverting common-base gain", "cutoff/saturation if the emitter or collector is overdriven"],
            probes=[
                f"Save V({emitter}), V({base}), V({collector}), and Ic({transistor.name}).",
                f"Verify V({collector}) is in phase with V({emitter}) while Ic({transistor.name}) is anti-correlated with V({emitter}).",
            ],
            risks=[
                "The base must be low impedance for AC; a moving base turns the stage into another mixed topology.",
                "The emitter input source must tolerate low input impedance.",
                "Collector output needs headroom away from both rails.",
            ],
            output_node=collector,
            input_node=emitter,
            stage_interactions=[
                "The previous stage sees the low emitter input resistance.",
                "The collector node provides non-inverted voltage gain while the base reference isolates the input from the output.",
            ],
            waveform_expectations=[
                f"V({collector}) should be in phase with emitter input V({emitter}).",
                f"Ic({transistor.name}) should decrease when V({emitter}) increases.",
                f"V({base}) should have much smaller AC swing than V({emitter}) when the base is properly AC-grounded.",
            ],
            )
    return None


def _recognize_bjt_darlington_emitter_follower(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    bjts = [
        component for component in components
        if component.kind == "bjt" and not _is_pnp_device(component) and len(component.nodes) >= 3
    ]
    for driver in bjts:
        driver_collector, driver_base, driver_emitter = driver.nodes[:3]
        if driver_collector != supply:
            continue
        for output_device in bjts:
            if output_device is driver:
                continue
            out_collector, out_base, out_emitter = output_device.nodes[:3]
            if out_collector != supply or out_base != driver_emitter:
                continue
            emitter_load = _resistor_to_ground(components, out_emitter)
            if emitter_load is None:
                continue
            output = assumed_output_node or out_emitter
            if output != out_emitter:
                continue
            base_drive = _component_between_node_and_ground(components, driver_base)
            roles = {
                driver.name: "Darlington input BJT: buffers base drive and supplies the output transistor base current",
                output_device.name: "Darlington output BJT: emitter follower that supplies most load current",
                driver_base: "external input/base control node",
                driver_emitter: "intermediate emitter / second-base drive node",
                out_emitter: "compound emitter-follower output node",
                driver_collector: "common positive collector rail",
                emitter_load.name: "emitter/load resistor setting output current",
            }
            if base_drive is not None:
                roles[base_drive.name] = "input/base drive or return path"
            return _reading(
                topology="bjt_darlington_emitter_follower",
                confidence=0.86,
                summary=f"{driver.name}/{output_device.name} form a Darlington emitter follower: output {out_emitter} follows input {driver_base} in phase but about two Vbe drops lower, with high compound current gain.",
                component_roles=roles,
                current_paths=[
                    f"Input base current into {driver.name} is amplified into base current for {output_device.name}.",
                    f"Load current flows from {supply} through {output_device.name} into {emitter_load.name}.",
                    f"If {out_emitter} falls relative to {driver_base}, the two Vbe drops increase and the compound pair pulls {out_emitter} back up.",
                ],
                why=[
                    "The output is still taken from an emitter, so the stage is a non-inverting buffer rather than a voltage-gain inverter.",
                    "Two base-emitter junctions sit between input and output, so the DC output is roughly two Vbe drops below the input.",
                    "The current gain is approximately beta_driver times beta_output, so the input node supplies only a small fraction of load current.",
                ],
                states=[],
                equations=[
                    "Small-signal follower gain ~= close to +1 when biased in active region",
                    "Vout ~= Vin - Vbe(driver) - Vbe(output)",
                    f"Ic({output_device.name}) >> Ic({driver.name}) for a healthy Darlington current buffer",
                    "Compound beta ~= beta_driver * beta_output",
                ],
                regions=["DC bias", "small-signal buffer operation", "cutoff when input is below about two Vbe", "headroom limit near the positive rail"],
                probes=[
                    f"Save V({driver_base}), V({driver_emitter}), V({out_emitter}), Ic({driver.name}), and Ic({output_device.name}).",
                    f"Verify V({out_emitter}) follows V({driver_base}) in phase with about two Vbe of DC offset.",
                    f"Check Ic({output_device.name}) is much larger than Ic({driver.name}).",
                ],
                risks=[
                    "A generic emitter-follower reading misses the extra Vbe drop and compound beta.",
                    "The larger input-output DC offset reduces low-voltage headroom.",
                    "Darlington pairs turn off more slowly because stored charge exists in both BJTs.",
                ],
                output_node=out_emitter,
                input_node=driver_base,
                stage_interactions=[
                    "A Darlington pair is often used when a high-impedance control node must drive a heavier emitter load.",
                    "The intermediate node is not an external output; it is the second transistor base drive.",
                ],
                waveform_expectations=[
                    f"V({out_emitter}) should follow V({driver_base}) in phase with gain near unity.",
                    f"V({driver_base}) - V({out_emitter}) should be roughly two Vbe drops.",
                    f"Ic({output_device.name}) should be much larger than Ic({driver.name}) in normal buffer operation.",
                ],
            )
    return None


def _recognize_bjt_cascode_common_emitter(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    devices = [
        component for component in components
        if component.kind == "bjt" and len(component.nodes) >= 3
    ]
    for lower in devices:
        lower_collector, lower_base, lower_emitter = lower.nodes[:3]
        emitter_resistor = None if _is_ground(lower_emitter) else _resistor_to_ground(components, lower_emitter)
        if not _is_ground(lower_emitter) and emitter_resistor is None:
            continue
        for upper in devices:
            if upper is lower:
                continue
            upper_collector, upper_base, upper_emitter = upper.nodes[:3]
            if upper_emitter != lower_collector:
                continue
            if upper_base in {lower_base, upper_collector, upper_emitter}:
                continue
            collector_load = _resistor_between(components, supply, upper_collector)
            if collector_load is None:
                continue
            output = assumed_output_node or upper_collector
            if output != upper_collector:
                continue
            cascode_bias_component = _component_between_node_and_ground(components, upper_base)
            input_drive_component = _component_between_node_and_ground(components, lower_base)
            roles = {
                lower.name: "lower common-emitter input device: base-emitter voltage controls stack current",
                upper.name: "upper common-base cascode device: holds the lower collector nearly fixed and routes current to the output",
                collector_load.name: "collector load converting cascode stack current into output voltage",
                lower_base: "signal input base for the lower transconductance device",
                upper_base: "cascode bias base / AC-ground-like control node",
                lower_collector: "low-swing intermediate cascode node shielding the lower collector",
                upper_collector: "inverting high-impedance output node",
            }
            if emitter_resistor is not None:
                roles[emitter_resistor.name] = "lower emitter degeneration resistor: bias/local feedback for the input device"
            if input_drive_component is not None:
                roles[input_drive_component.name] = "input/bias source or return for the lower base"
            if cascode_bias_component is not None:
                roles[cascode_bias_component.name] = "cascode-base DC bias source/path"
            return _reading(
                topology="bjt_cascode_common_emitter",
                confidence=0.88,
                summary=f"{lower.name}/{upper.name} form a BJT cascode common-emitter stage: {lower.name} senses the input, {upper.name} holds node {lower_collector} low-swing, and {upper_collector} is the inverted output.",
                component_roles=roles,
                current_paths=[
                    f"Signal-controlled collector current flows {supply} -> {collector_load.name} -> {upper.name} -> {lower.name} -> emitter return.",
                    f"A positive base change on {lower_base} increases stack current, increasing the drop across {collector_load.name} and pulling {upper_collector} downward.",
                    f"The cascode base bias at {upper_base} makes {upper.name} act like a common-base device, so {lower_collector} moves much less than {upper_collector}.",
                ],
                why=[
                    "The lower BJT is still the transconductance device, so the output is inverted like a common-emitter stage.",
                    "The upper common-base device keeps the lower collector nearly constant, reducing Miller feedback and increasing output resistance.",
                    "Both BJTs carry nearly the same stack current, apart from base-current error, so collector-current equality is a key sanity check.",
                ],
                states=[],
                equations=[
                    "Small signal: Av ~= -gm_lower * Rout_eff",
                    "Cascode shield: |v_mid| << |v_out|",
                    "Stack current: Ic(lower) ~= Ic(cascode)",
                    "Common-base clamp: Vmid ~= Vbias - Vbe(cascode)",
                    "Reduced Miller: lower collector is not the large-swing output node",
                ],
                regions=["DC stack bias/headroom", "midband inverting cascode gain", "cascode compliance/headroom limits", "high-frequency reduced-Miller behavior"],
                probes=[
                    f"Save V({lower_base}), V({lower_collector}), V({upper_collector}), Ic({lower.name}), and Ic({upper.name}).",
                    f"Verify V({lower_collector}) swing is much smaller than V({upper_collector}) while Ic({lower.name}) ~= Ic({upper.name}).",
                ],
                risks=[
                    "The cascode needs enough voltage headroom across both BJTs and the collector load.",
                    "Wrong cascode bias can saturate the upper device or pull the lower collector too low.",
                    "The intermediate node is not the output; treating it as an ordinary common-emitter collector misses the cascode shield.",
                ],
                output_node=upper_collector,
                input_node=lower_base,
                stage_interactions=[
                    "The lower device behaves as a common-emitter transconductor.",
                    "The cascode device isolates the lower collector from the large output swing seen by the next stage/load.",
                ],
                waveform_expectations=[
                    f"V({upper_collector}) should be inverted relative to V({lower_base}).",
                    f"V({lower_collector}) should have much smaller AC swing than V({upper_collector}).",
                    f"Ic({lower.name}) and Ic({upper.name}) should nearly match because the devices are stacked.",
                ],
            )
    return None


def _recognize_bjt_common_emitter(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    for transistor in components:
        if transistor.kind != "bjt" or len(transistor.nodes) < 3:
            continue
        collector, base, emitter = transistor.nodes[:3]
        emitter_resistor = None if _is_ground(emitter) else _resistor_to_ground(components, emitter)
        emitter_capacitor = None if _is_ground(emitter) else _capacitor_to_ground(components, emitter)
        if not _is_ground(emitter) and emitter_resistor is None:
            continue
        collector_load = [
            resistor for resistor in _two_terminal(components, "resistor")
            if collector in resistor.nodes[:2] and not _ground_side(resistor)
        ]
        base_path = [
            resistor for resistor in _two_terminal(components, "resistor")
            if base in resistor.nodes[:2] and resistor not in collector_load
        ]
        if collector_load and base_path:
            output = assumed_output_node or collector
            base_upper = [
                resistor for resistor in _two_terminal(components, "resistor")
                if supply and _between(resistor, supply, base)
            ]
            base_lower = _resistor_to_ground(components, base)
            input_coupling = None
            coupled_input = None
            for capacitor in _two_terminal(components, "capacitor"):
                if base not in capacitor.nodes[:2] or _ground_side(capacitor):
                    continue
                other = _other_node(capacitor, base)
                if other and other not in {collector, emitter}:
                    input_coupling = capacitor
                    coupled_input = other
                    break
            roles = {
                transistor.name: "transconductance element: base-emitter voltage controls collector current",
                collector_load[0].name: "collector load converting current change into voltage swing",
                base: "input/bias node",
                output: "inverting output node",
            }
            if emitter_resistor is not None:
                roles[emitter_resistor.name] = "emitter degeneration resistor: stabilizes bias and adds local negative feedback"
            if emitter_capacitor is not None:
                roles[emitter_capacitor.name] = "emitter bypass capacitor: restores AC gain above its pole by reducing emitter feedback"
            if base_upper and base_lower:
                roles[base_upper[0].name] = "upper base-bias divider resistor"
                roles[base_lower.name] = "lower base-bias divider resistor"
            if input_coupling is not None and coupled_input is not None:
                roles[input_coupling.name] = "input coupling capacitor: blocks DC and passes AC into the biased base node"
                roles[coupled_input] = "external AC signal source before the coupling capacitor"
                roles[base] = "base bias node and AC signal node after the coupling capacitor"
            equations = ["Small signal: Av ~= -gm * Rc_eff", "gm ~= Ic / Vt"]
            if emitter_resistor is not None:
                equations.append("With unbypassed emitter degeneration: Av ~= -gm*Rc_eff / (1 + gm*Re)")
            if base_upper and base_lower:
                equations.append("Bias divider: Vb ~= Vcc * Rlower / (Rupper + Rlower)")
            if input_coupling is not None:
                equations.append("Input coupling high-pass: Vbase/Vin rises as the series capacitor impedance falls")
            regions = ["bias point", "small-signal amplification", "cutoff/saturation if overdriven"]
            if emitter_capacitor is not None:
                regions.append("emitter-bypass transition where CE changes AC gain")
            if input_coupling is not None:
                regions.insert(1, "input-coupling high-pass transition")
            current_paths = [
                "The base-bias network establishes a DC operating point before any signal gain is meaningful.",
                "Collector current flows from the supply through the collector load, the transistor, and the emitter path to ground.",
                "A positive base signal increases collector current, increasing drop across the collector load and pulling output down.",
            ]
            why = [
                "The exponential BJT base-emitter relation turns small Vbe changes into collector-current changes.",
                "The collector resistor converts those current changes into an inverted voltage gain.",
                "Emitter degeneration is local negative feedback: it stabilizes bias and reduces gain unless bypassed for AC.",
            ]
            probes = [f"Run .op to get Ic and gm; run .ac or .tran at V({output}) to confirm inversion."]
            risks = ["Bias stability depends on temperature and beta.", "Emitter bypass capacitors create low-frequency gain changes.", "Large signals clip at cutoff or saturation."]
            stage_interactions = [
                "The bias divider is a DC stage that sets the transistor operating point.",
                "The transistor gain stage only works linearly around that bias point.",
            ]
            waveform_expectations = [
                f"V({output}) should be inverted relative to the base small-signal voltage.",
                "Collector-current variation should increase with base-emitter voltage variation when the device remains active.",
            ]
            if input_coupling is not None and coupled_input is not None:
                current_paths.insert(1, f"AC signal current passes through {input_coupling.name} into the biased base node; DC from the previous stage is blocked.")
                why.insert(0, "The coupling capacitor lets the base keep its DC bias while the external source injects AC.")
                probes.append(f"Save V({coupled_input}) and V({base}); verify the coupling high-pass before judging transistor gain.")
                risks.append("The input coupling pole can remove low-frequency signal even when the transistor midband gain is high.")
                stage_interactions.insert(0, "The previous stage is DC-isolated by the input coupling capacitor.")
                waveform_expectations.insert(0, f"V({base})/V({coupled_input}) should be small below the input-coupling pole and approach pass-through above it.")
            return _reading(
                topology="bjt_common_emitter",
                confidence=0.84 if emitter_resistor is not None else 0.78,
                summary=f"{transistor.name} is a common-emitter gain stage; output is taken at collector node {output}.",
                component_roles=roles,
                current_paths=current_paths,
                why=why,
                states=[],
                equations=equations,
                regions=regions,
                probes=probes,
                risks=risks,
                output_node=output,
                input_node=coupled_input or base,
                stage_interactions=stage_interactions,
                waveform_expectations=waveform_expectations,
            )
    return None


def _recognize_bjt_common_emitter_diode_load(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for transistor in components:
        if transistor.kind != "bjt" or _is_pnp_device(transistor) or len(transistor.nodes) < 3:
            continue
        collector, base, emitter = transistor.nodes[:3]
        if not _is_ground(emitter):
            continue
        load = next(
            (
                item for item in components
                if item.kind == "bjt"
                and _is_pnp_device(item)
                and len(item.nodes) >= 3
                and item.nodes[0] == collector
                and item.nodes[1] == collector
                and item.nodes[2] == supply
            ),
            None,
        )
        if load is None:
            continue
        input_ref = _component_between_node_and_ground(components, base)
        if input_ref is None:
            continue
        output = assumed_output_node or collector
        if output != collector:
            continue
        return _reading(
            topology="bjt_common_emitter_diode_load",
            confidence=0.84,
            summary=f"{transistor.name} is an NPN common-emitter gain device loaded by diode-connected PNP {load.name}; collector node {collector} is the inverted output.",
            component_roles={
                transistor.name: "NPN common-emitter transconductance device",
                load.name: "diode-connected PNP active load; collector tied to base creates nonlinear small-signal load resistance",
                input_ref.name: "base input/bias source for the NPN device",
                base: "NPN base input node",
                collector: "inverting output and PNP collector/base diode-connected node",
                supply: "PNP emitter supply rail",
                emitter: "common emitter reference",
            },
            current_paths=[
                f"DC current flows from {supply} through diode-connected {load.name}, into {transistor.name}, and to ground.",
                f"A positive V({base}) change increases {transistor.name} collector current and pulls {collector} downward.",
                f"When {collector} falls, diode-connected {load.name} gets larger Veb and supplies more current, acting as an active load rather than a fixed resistor.",
            ],
            why=[
                "The input device is common-emitter because its emitter is the AC reference and its collector is the output.",
                "The PNP collector-base short makes load current a function of output voltage, giving a nonlinear load resistance roughly 1/gm.",
                "Stack current continuity means NPN and PNP collector-current magnitudes should nearly match while the output remains inside headroom.",
            ],
            states=[],
            equations=[
                "Small signal: Av ~= -gm_npn / (gm_load + go_npn + go_load)",
                "Diode-connected PNP: Vbase = Vcollector = Vout, emitter = VCC, so Veb = VCC - Vout",
                "Stack current: abs(Ic(input NPN)) ~= abs(Ic(diode-connected PNP)) plus small base-current differences",
            ],
            regions=["DC bias point", "midband inverting gain with active load", "low-output/high-output headroom limits", "large-signal nonlinear load region"],
            probes=[
                f"Save V({base}), V({collector}), V({supply}), Ic({transistor.name}), and Ic({load.name}).",
                f"Verify V({collector}) is inverted relative to V({base}) while abs(Ic({transistor.name})) and abs(Ic({load.name})) nearly match.",
                f"Check V({supply})-V({collector}) keeps the PNP diode-connected load biased on.",
            ],
            risks=[
                "Reading the diode-connected PNP as a resistor hides the nonlinear load resistance and bias shift.",
                "The output swing is limited by both NPN saturation/headroom and the PNP diode-connected Veb.",
                "Finite beta means NPN and PNP collector currents are close but not exactly identical.",
            ],
            output_node=collector,
            input_node=base,
            stage_interactions=[
                "The previous stage drives a BJT base and must supply base current.",
                "The next stage sees a high-impedance but nonlinear output node rather than a fixed resistor load.",
            ],
            waveform_expectations=[
                f"V({collector}) should be inverted relative to V({base}).",
                f"abs(Ic({transistor.name})) should increase when V({base}) rises.",
                f"abs(Ic({load.name})) should nearly equal abs(Ic({transistor.name})) because the devices are stacked.",
            ],
        )
    return None


def _recognize_bjt_emitter_follower(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any] | None:
    supply = _source_positive_node(components)
    if supply is None:
        return None
    for transistor in components:
        if transistor.kind != "bjt" or len(transistor.nodes) < 3:
            continue
        collector, base, emitter = transistor.nodes[:3]
        if collector != supply:
            continue
        emitter_load = _resistor_to_ground(components, emitter)
        if emitter_load is None:
            continue
        output = assumed_output_node or emitter
        if output != emitter:
            continue
        base_bias = _resistor_to_ground(components, base)
        roles = {
            transistor.name: "common-collector BJT buffer: base voltage controls emitter current",
            base: "input/base control node",
            emitter: "emitter follower output node",
            collector: "supply-side collector rail",
            emitter_load.name: "emitter/load resistor setting bias and output current",
        }
        if base_bias is not None:
            roles[base_bias.name] = "base-bias return path"
        return _reading(
            topology="bjt_emitter_follower",
            confidence=0.85,
            summary=f"{transistor.name} is a common-collector emitter follower: output {emitter} follows base node {base} in phase, about one Vbe below it, with current gain into {emitter_load.name}.",
            component_roles=roles,
            current_paths=[
                f"Collector/load current flows from {supply} through {transistor.name} into {emitter_load.name}.",
                f"Base current is small compared with emitter/load current, so the stage buffers the previous node.",
                f"If {emitter} falls relative to {base}, Vbe rises and transistor current increases, pulling {emitter} back up.",
            ],
            why=[
                "Emitter degeneration is local negative feedback, making the output follow the input instead of invert it.",
                "The common-collector stage provides current gain and lower output impedance, not voltage gain above unity.",
                "The Vbe drop and headroom limit keep the emitter below the base/input and below the collector rail.",
            ],
            states=[],
            equations=["Small-signal follower gain ~= Re / (Re + re)", "Vout ~= Vbase - Vbe", "Emitter current ~= (Vbase - Vbe) / Re"],
            regions=["DC bias", "small-signal buffer operation", "cutoff when base is too low", "saturation/headroom limit near the supply"],
            probes=[f"Run .tran or .ac and verify V({emitter}) is in phase with V({base}) with gain near but below 1."],
            risks=[
                "Output cannot swing to the positive rail; collector-emitter headroom is required.",
                "The Vbe drop shifts DC level and changes with temperature/current.",
                "A heavy load increases base current demand and can load the previous stage.",
            ],
            output_node=emitter,
            input_node=base,
            stage_interactions=[
                "A common-collector stage is a buffer between a high-impedance signal source and a lower-impedance load.",
                "The following load appears directly in the emitter resistance and changes bias current.",
            ],
        )


def _generic_reading(
    components: list[Component],
    assumed_output_node: str = "",
) -> dict[str, Any]:
    output = assumed_output_node or ("out" if any("out" in c.nodes for c in components) else "")
    energy = [
        component.name for component in components
        if component.kind in {"capacitor", "inductor"}
    ]
    nonlinear = [
        component.name for component in components
        if component.kind in {"diode", "bjt", "mosfet", "voltage_controlled_switch"}
    ]
    return _reading(
        topology="unclassified",
        confidence=0.35,
        summary="No single known motif matched; read it as a graph of sources, impedances, energy-storage elements, and nonlinear control elements.",
        component_roles=_generic_roles(components),
        current_paths=["Trace each independent source through low-impedance paths; then mark which paths open/close with diode/switch states."],
        why=[
            "The operation is governed by KCL at every node plus element constitutive laws.",
            "Classify capacitors as voltage states and inductors as current states before trusting a waveform.",
        ],
        states=[f"{name}: energy-storage state" for name in energy],
        equations=["KCL at unknown nodes", "capacitor: i = C dv/dt", "inductor: v = L di/dt"],
        regions=["linearized small-signal around an operating point", "piecewise regions set by switches/diodes"],
        probes=[f"Run .op and plot candidate output V({output})." if output else "Run .op, then probe each energy-storage element and controlled switch state."],
        risks=[
            "Topology not recognized yet; ask for output node and intended function.",
            "Nonlinear/switching elements require operating-region assumptions.",
            f"Nonlinear elements detected: {', '.join(nonlinear) if nonlinear else 'none'}",
        ],
        output_node=output,
    )


def _generic_roles(components: list[Component]) -> dict[str, str]:
    roles = {}
    for component in components:
        if component.kind == "voltage_source":
            roles[component.name] = "sets an input/bias voltage constraint"
        elif component.kind == "current_source":
            roles[component.name] = "injects/sinks a specified current"
        elif component.kind == "resistor":
            roles[component.name] = "dissipative path; sets bias, gain, damping, or load"
        elif component.kind == "capacitor":
            roles[component.name] = "voltage state; blocks DC and stores electric energy"
        elif component.kind == "inductor":
            roles[component.name] = "current state; stores magnetic energy"
        elif component.kind == "diode":
            roles[component.name] = "unidirectional nonlinear current path"
        else:
            roles[component.name] = component.kind
    return roles


def _reading(
    topology: str,
    confidence: float,
    summary: str,
    component_roles: dict[str, str],
    current_paths: list[str],
    why: list[str],
    states: list[str],
    equations: list[str],
    regions: list[str],
    probes: list[str],
    risks: list[str],
    output_node: str = "",
    input_node: str = "",
    stage_interactions: list[str] | None = None,
    waveform_expectations: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "topology": topology,
        "primary_output_node": output_node,
        "input_node": input_node,
        "confidence": confidence,
        "summary": summary,
        "component_roles": component_roles,
        "current_paths": current_paths,
        "why_it_works": why,
        "state_variables": states,
        "dominant_equations": equations,
        "operating_regions": regions,
        "stage_interactions": stage_interactions or [],
        "expected_waveform_signatures": waveform_expectations or [],
        "simulation_probe_plan": probes,
        "design_risks": risks,
    }


def _default_waveform_expectations(reading: dict[str, Any]) -> list[str]:
    topology = str(reading.get("topology", ""))
    out = str(reading.get("primary_output_node", "out") or "out")
    inp = str(reading.get("input_node", "in") or "in")
    states = [str(item) for item in reading.get("state_variables", [])]
    if topology == "boost_converter":
        return [
            "V(sw) should switch between near ground and above V(out) during energy-transfer intervals.",
            "I(inductor) should be a ramp/triangular state variable, rising during switch-on and falling during diode conduction.",
            f"V({out}) should rise from initial condition/startup and then settle with capacitor ripple.",
            "Diode current pulses should occur mainly during switch-off intervals.",
        ]
    if topology == "buck_converter":
        return [
            "V(sw) should pulse between input rail and freewheel/diode clamp levels.",
            "I(inductor) should be triangular around the load current.",
            f"V({out}) should be the averaged switch-node energy with smaller capacitor ripple.",
            "Freewheel diode or synchronous path current should appear during switch-off intervals.",
        ]
    if topology == "supply_decoupling_load_step":
        return [
            f"V({out}) should droop during the load-current step and recover afterward.",
            "The decoupling capacitor current should be largest at load-current edges.",
            "Longer load pulses should expose the source-impedance droop after the capacitor discharges.",
        ]
    if topology == "current_source_capacitor_ramp":
        return [
            f"V({out}) should be a nearly linear ramp while the current source is constant.",
            "The ramp slope should match I/C.",
            "Changing the initial condition should shift the intercept, not the ideal slope.",
        ]
    if topology == "lc_tank_oscillation":
        return [
            f"V({out}) should oscillate around zero instead of settling monotonically.",
            "The inductor current should peak near capacitor-voltage zero crossings.",
            "The oscillation period should match 2*pi*sqrt(L*C) within the expected damping/parasitic tolerance.",
        ]
    if topology == "parallel_rc_voltage_decay":
        return [
            f"V({out}) should decay exponentially from its initial capacitor voltage toward zero.",
            "At one time constant tau=R*C, the remaining voltage should be about 36.8%.",
            "The resistor and capacitor currents should share the same exponential envelope with opposite signs.",
        ]
    if topology == "voltage_source_inductor_ramp":
        return [
            "I(inductor) should be a nearly linear ramp while the applied voltage is constant.",
            "The current slope should match V/L.",
            "Changing the initial current should shift the intercept, not the ideal slope.",
        ]
    if topology == "series_rl_step_current":
        return [
            "I(inductor) should rise or fall monotonically toward the V/R final current.",
            "At one time constant tau=L/R, the current change should be about 63% complete.",
            "The inductor voltage should decay as the resistor voltage drop grows.",
        ]
    if topology == "diode_clamped_inductor_freewheel":
        return [
            "I(inductor) should remain continuous and decay while the diode conducts.",
            "The freewheel diode current should track the inductor current during the clamp interval.",
            "The clamp node should sit below ground by roughly a diode drop while current is flowing.",
        ]
    if topology == "zener_clamped_inductor_flyback":
        return [
            "I(inductor) should decay faster than in a plain diode freewheel path.",
            "Reverse Zener/TVS current should carry the inductor current during breakdown.",
            "The clamp node should sit several volts below ground while stored energy is removed.",
        ]
    if topology == "series_rc_snubber_inductor_absorb":
        return [
            "I(inductor) should decay as the series R-C snubber absorbs the pulse.",
            "The snubber resistor current should be large early and then settle.",
            "The snubber capacitor node should show a voltage excursion before returning toward its reference.",
        ]
    if topology == "parallel_rl_current_decay":
        return [
            "I(inductor) should decay exponentially from its initial current toward zero.",
            "At one time constant tau=L/R, the remaining current should be about 36.8%.",
            "The resistor current should oppose the inductor current while energy is dissipated.",
        ]
    if topology in {"rc_lowpass", "loaded_rc_lowpass"}:
        return [
            f"A step at {inp} should produce exponential settling at V({out}).",
            f"AC gain at V({out}) should fall above the detected pole.",
            "The capacitor current should be largest during fast input changes.",
        ]
    if topology == "rc_highpass":
        return [
            f"V({out}) should return to its DC reference after a step at {inp}.",
            "AC gain should be small at low frequency and larger above the high-pass corner.",
            "Capacitor current should be proportional to input edge speed.",
        ]
    if topology == "diode_clamper_dc_restorer":
        return [
            f"One extreme of V({out}) should be pinned near the clamp diode drop.",
            f"Mean V({out}) should shift relative to mean V({inp}) after the coupling capacitor charges.",
            "The coupling capacitor voltage should settle to a stored DC offset rather than returning to zero every cycle.",
            "The clamp diode current should occur as short recharge pulses near the pinned extreme.",
            "Peak-to-peak output swing should remain comparable to input swing if the leak time constant is long.",
        ]
    if topology == "rc_lowpass_non_inverting_amp":
        return [
            "The interstage filter node should show low-pass behavior before the amplifier output.",
            f"V({out}) should be an in-phase amplified copy of the filtered node while the op amp remains linear.",
            "The inverting input should track the non-inverting input through feedback.",
        ]
    if topology == "opamp_feedback_compensation":
        return [
            f"V({out}) closed-loop gain should roll off or phase-shift around the feedback compensation frequency.",
            "The summing node error voltage should remain small in the linear region.",
            "Feedback capacitor current should increase with frequency.",
        ]
    if topology == "opamp_inverting_active_lowpass":
        return [
            f"Low-frequency V({out}) should be inverted relative to V({inp}) with gain set by Rf/Rin.",
            "Gain should be about 3 dB down near the feedback-pole frequency.",
            "High-frequency gain should fall because the feedback capacitor lowers feedback impedance.",
        ]
    if topology == "opamp_inverting_active_highpass":
        return [
            f"Low-frequency V({out}) should be attenuated because the input capacitor blocks slow current.",
            f"High-frequency V({out}) should approach inverted gain set by Rf/Rin.",
            "Gain should be about 3 dB below passband near the input high-pass pole.",
        ]
    if topology == "opamp_inverting_summing_amp":
        return [
            f"V({out}) should equal the negative weighted sum of all input voltages.",
            "The summing node should stay near virtual ground while all input currents add.",
            "Each input contribution should scale by its own Rf/Rin weight.",
        ]
    if topology == "opamp_difference_amp":
        return [
            f"V({out}) should follow a scaled difference between the positive and negative input signals.",
            "The op-amp input nodes should track each other through feedback in the linear region.",
            "A common-mode input should mostly cancel if the resistor ratios are matched.",
        ]
    if topology == "opamp_transimpedance_amp":
        return [
            f"V({out}) should follow the signed input current multiplied by the feedback impedance.",
            "The current-input summing node should stay near virtual ground while the output moves.",
            "Feedback capacitance, if present, should roll off high-frequency transimpedance.",
        ]
    if topology == "opamp_precision_rectifier":
        return [
            f"V({out}) should follow positive half-cycles of V({inp}) with little diode-drop loss.",
            f"V({out}) should stay near zero on negative half-cycles.",
            "The internal op-amp drive node should swing beyond the output by the diode drop while conducting.",
        ]
    if topology in {"opamp_comparator", "behavioral_comparator", "behavioral_smooth_comparator"}:
        return [
            f"V({out}) should switch state as V({inp}) crosses the reference input.",
            "Without positive feedback, the ideal threshold should be single-valued rather than hysteretic.",
            "Output high/low dwell levels should be clearly separated from input noise.",
        ]
    if topology == "behavioral_limiter":
        return [
            f"V({out}) should remain bounded by the limit() rails while V({inp}) overdrives.",
            f"In the unclipped middle region, V({out}) should follow the scaled V({inp}) expression.",
            "The output waveform should have flat dwell near the lower and upper clamp rails.",
        ]
    if topology in {"opamp_inverting_amp_output_limiter", "opamp_non_inverting_amp_output_limiter"}:
        return [
            f"The internal op-amp output should follow the closed-loop gain while V({out}) is bounded by the clamp rails.",
            f"V({out}) should flatten at the behavioral headroom rails during overdrive.",
            "External closed-loop gain should be lower than the ideal internal gain once clipping occurs.",
        ]
    if topology == "behavioral_one_sided_limiter":
        return [
            f"V({out}) should dwell at one clamp rail while the opposite polarity follows scaled V({inp}).",
            "Only one output extreme should be bounded by the max()/min() expression.",
            "The unclamped side should continue to show input-proportional amplitude under overdrive.",
        ]
    if topology == "opamp_inverting_integrator":
        return [
            f"|V({out})/V({inp})| should fall with frequency in the integration band.",
            "The summing node should stay near virtual ground while feedback capacitor current balances input current.",
            "A constant input should produce an output ramp until leak or saturation limits intervene.",
        ]
    if topology == "opamp_inverting_differentiator":
        return [
            f"|V({out})/V({inp})| should rise with frequency in the differentiation band.",
            "The summing node should stay near virtual ground while input capacitor current is balanced by feedback current.",
            "A triangle input should produce output levels proportional to positive and negative slopes.",
        ]
    if topology in {"non_inverting_amp", "inverting_amp"}:
        sign = "in phase" if topology == "non_inverting_amp" else "inverted"
        return [
            f"V({out}) should be {sign} relative to V({inp}) by the resistor-defined closed-loop gain.",
            "The op-amp input error should be small while unsaturated.",
            "Output clipping or phase lag indicates model limits beyond the ideal feedback equation.",
        ]
    if topology == "bjt_common_emitter":
        return [
            f"V({out}) should be inverted relative to the base/input small signal.",
            "Collector current should increase when base-emitter voltage increases.",
            "Emitter bypass capacitance, if present, should raise AC gain above its corner frequency.",
        ]
    if topology == "bjt_common_emitter_diode_load":
        return [
            f"V({out}) should be inverted relative to NPN base voltage V({inp}).",
            "NPN collector-current magnitude should increase when the base rises.",
            "The diode-connected PNP load current should nearly match the NPN collector current because both devices are stacked.",
            "VCC - V(out) should keep the PNP diode-connected load forward biased while output headroom remains valid.",
        ]
    if topology == "pnp_common_emitter":
        return [
            f"V({out}) should be inverted relative to high-side PNP base voltage V({inp}).",
            "The magnitude of PNP collector current should decrease when base voltage increases toward the emitter rail.",
            "The output should keep headroom below the PNP emitter rail instead of clipping at either rail.",
            "Current sign may follow LTspice pin orientation, so operation checks should compare abs(Ic).",
        ]
    if topology == "bjt_common_base":
        return [
            f"V({out}) should be in phase with the emitter/input small signal V({inp}).",
            "Collector current should decrease when emitter voltage increases because Vbe is reduced.",
            "The base-bias node should stay nearly AC-quiet compared with the emitter input.",
            "The stage should show low input impedance at the emitter and voltage gain at the collector.",
        ]
    if topology == "bjt_cascode_common_emitter":
        return [
            f"V({out}) should be inverted relative to lower-base voltage V({inp}).",
            "The intermediate lower-collector/cascode-emitter node should swing much less than the output.",
            "Lower-device collector current and cascode-device collector current should nearly match because the BJTs are stacked.",
            "Reduced lower-collector swing is the waveform evidence for reduced Miller feedback.",
        ]
    if topology == "bjt_emitter_follower":
        return [
            f"V({out}) should follow V({inp}) in phase with gain near but below unity.",
            "The emitter/output DC level should sit about one Vbe below the base/input.",
            "Emitter/load current should increase when base-emitter voltage increases.",
        ]
    if topology == "bjt_darlington_emitter_follower":
        return [
            f"V({out}) should follow V({inp}) in phase with gain near but below unity.",
            "The output DC level should sit about two Vbe drops below the input/base node.",
            "The intermediate emitter node should sit about one Vbe below input and one Vbe above output.",
            "The output transistor current should be much larger than the input/driver transistor current.",
        ]
    if topology == "bjt_sziklai_emitter_follower":
        return [
            f"V({out}) should follow V({inp}) in phase with gain near but below unity.",
            "The output DC level should sit about one Vbe drop below the input/base node, not two.",
            "The PNP pass-base/control node should move only enough to set pass current.",
            "The pass transistor current should be much larger than the input/driver transistor current.",
        ]
    if topology == "pnp_emitter_follower":
        return [
            f"V({out}) should follow V({inp}) in phase with gain near but below unity.",
            "The emitter/output DC level should sit about one Vbe above the base/input.",
            "The magnitude of PNP collector current should decrease as the base and emitter rise toward the pull-up rail.",
            "Current sign may follow LTspice pin orientation, so operation checks should compare abs(Ic).",
        ]
    if topology == "bjt_complementary_emitter_follower":
        return [
            f"V({out}) should follow V({inp}) in phase with gain near unity.",
            "The upper NPN collector-current magnitude should increase on high-output half-cycles.",
            "The lower PNP collector-current magnitude should increase on low-output half-cycles.",
            "Around the handoff region, insufficient base bias appears as crossover distortion or reduced slope.",
        ]
    if topology == "mos_complementary_source_follower":
        return [
            f"V({out}) should follow V({inp}) in phase with gain near unity.",
            "The upper NMOS drain-current magnitude should increase on high-output half-cycles.",
            "The lower PMOS drain-current magnitude should increase on low-output half-cycles.",
            "Around the handoff region, insufficient gate-bias spread appears as crossover distortion or reduced slope.",
        ]
    if topology == "mosfet_common_source":
        expectations = [
            f"V({out}) should be inverted relative to gate voltage V({inp}).",
            "Drain current should increase when gate-source voltage increases.",
            "Source degeneration should reduce gain unless bypassed at the measured frequency.",
        ]
        roles = reading.get("component_roles", {})
        if isinstance(roles, dict) and any("miller capacitance" in str(role).lower() for role in roles.values()):
            expectations.append("Drain-gate Miller capacitance should reduce high-frequency gain and add phase lag.")
        return expectations
    if topology == "mosfet_common_source_diode_load":
        return [
            f"V({out}) should be inverted relative to NMOS gate voltage V({inp}).",
            "NMOS drain-current magnitude should increase when the gate rises.",
            "The diode-connected PMOS load current should nearly match the NMOS current because both devices are stacked.",
            "VDD - V(out) should keep the PMOS diode-connected load biased on while output headroom remains valid.",
        ]
    if topology == "jfet_common_source":
        return [
            f"V({out}) should be inverted relative to JFET gate voltage V({inp}).",
            "For an N-channel self-biased JFET stage, V(gate)-V(source) should remain negative.",
            "Drain current should increase when the gate rises because Vgs becomes less negative.",
            "Gate current should remain much smaller than drain current if the gate-current trace is saved.",
        ]
    if topology == "pmos_common_source":
        return [
            f"V({out}) should be inverted relative to high-side PMOS gate voltage V({inp}).",
            "The magnitude of PMOS drain current should decrease when gate voltage increases toward the source rail.",
            "The output should keep headroom below the PMOS source rail instead of clipping at either rail.",
            "Current sign may follow LTspice pin orientation, so operation checks should compare abs(Id).",
        ]
    if topology == "pmos_source_follower":
        return [
            f"V({out}) should follow V({inp}) in phase with gain near but below unity.",
            "The source/output DC level should sit about one |Vgs| above the gate/input.",
            "The magnitude of PMOS drain current should decrease as the gate and source rise toward the pull-up rail.",
            "Current sign may follow LTspice pin orientation, so operation checks should compare abs(Id).",
        ]
    if topology == "mosfet_common_gate":
        return [
            f"V({out}) should be in phase with the source/input small signal V({inp}).",
            "Drain current should decrease when source voltage increases because Vgs is reduced.",
            "The gate-bias node should stay nearly AC-quiet compared with the source input.",
            "The stage should show low input impedance at the source and voltage gain at the drain.",
        ]
    if topology == "jfet_common_gate":
        return [
            f"V({out}) should be in phase with the source/input small signal V({inp}).",
            "Drain current should decrease when source voltage increases because JFET Vgs becomes more negative.",
            "The gate-bias node should stay nearly AC-quiet compared with the source input.",
            "V(gate)-V(source) should remain negative and gate current should stay much smaller than drain current if saved.",
        ]
    if topology == "jfet_current_sink":
        return [
            f"abs(Id) should stay nearly flat while the compliance node V({out}) changes.",
            "The gate reference should remain quiet and V(gate)-V(source) should stay negative.",
            "The source voltage should change much less than the drain/compliance voltage because source self-bias current is nearly constant.",
            "Current regulation should fail only when drain-source headroom becomes too small.",
        ]
    if topology == "mosfet_cascode_common_source":
        return [
            f"V({out}) should be inverted relative to lower gate voltage V({inp}).",
            "The intermediate lower-drain/cascode-source node should swing much less than the output.",
            "Lower device current and cascode-device current should match because the MOSFETs are stacked.",
            "Reduced lower-drain swing is the waveform evidence for lower Miller feedback.",
        ]
    if topology == "mosfet_source_follower":
        return [
            f"V({out}) should follow V({inp}) in phase with gain below unity.",
            "Source current should vary with gate-source voltage and load resistance.",
            "Output swing should show headroom loss relative to the gate drive.",
        ]
    if topology == "jfet_source_follower":
        return [
            f"V({out}) should follow V({inp}) in phase with gain below unity.",
            "For an N-channel self-biased JFET follower, V(gate)-V(source) should remain negative.",
            "Drain current should set the source-resistor DC voltage while gate current remains near zero if saved.",
            "The source/output DC level is a self-bias state, not an enhancement threshold drop.",
        ]
    if topology == "current_mirror":
        return [
            "Reference-device current and output-device current should match or follow the intended area ratio in the valid operating region.",
            f"A sweep of V({out}) should show nearly flat mirrored current until the compliance knee.",
            f"V({inp}) is a shared Vbe/Vgs reference node, not a voltage-gain signal input.",
        ]
    if topology == "diode_rectifier":
        return [
            f"V({out}) should charge near input peaks and discharge between peaks.",
            "Diode current should appear as narrow charging pulses.",
            "Ripple should increase with load current and decrease with capacitance.",
        ]
    if topology == "bridge_rectifier":
        return [
            f"V({out}) should charge on both AC half-cycles and discharge between peaks.",
            "Diagonal diode pairs should conduct on alternating half-cycles.",
            "Reservoir ripple should occur at twice the AC source frequency.",
        ]
    if topology == "diode_capacitor_voltage_doubler":
        return [
            f"Average V({out}) should exceed the input peak under light load.",
            "The pump node should swing above the raw input peak after the flying capacitor charges.",
            "The flying capacitor voltage should remain near a stored peak value while riding on the input.",
            "The output reservoir should show charge-pulse ripple between transfer intervals.",
        ]
    if topology == "diode_clipper_limiter":
        return [
            f"V({out}) should preserve input polarity near zero but flatten at both diode-drop limits.",
            "The two antiparallel clamp diodes should conduct on opposite half-cycles.",
            f"Peak-to-peak V({out}) should be much smaller than peak-to-peak V({inp}) for large drive.",
        ]
    if topology == "zener_emitter_follower_regulator":
        return [
            f"V({out}) should clamp as input headroom rises, but below the Zener reference by roughly one Vbe.",
            "The base/Zener reference node should stay stiffer than the emitter load node.",
            "Pass transistor current should carry load current while Zener current remains reference current.",
        ]
    if topology == "rlc_bandpass":
        return [
            f"V({out}) should peak near the LC resonant frequency.",
            "Inductor current and capacitor voltage should exchange energy around resonance.",
            "Bandwidth should widen as damping resistance increases.",
        ]
    if topology == "series_lc_notch_filter":
        return [
            f"V({out}) should dip near the LC resonant frequency.",
            "Current in the series LC shunt branch should peak where output voltage is minimized.",
            "Output should recover below and above the notch if damping is moderate.",
        ]
    if topology == "rlc_resonant_lowpass":
        return [
            f"V({out}) should pass low frequency, peak near the LC resonant frequency if Q is high enough, and roll off at high frequency.",
            "Inductor current and capacitor voltage should exchange energy around resonance.",
            "The output-node choice makes this a resonant low-pass rather than a true band-pass.",
        ]
    if states:
        return [f"Probe {state} and verify it behaves as the named state variable." for state in states]
    return ["Run .op first, then probe the declared output and every nonlinear/energy-storage element."]


def _reading_method() -> list[str]:
    return [
        "Identify reference node, input sources, and likely output/load node.",
        "Reduce passive subgraphs into known motifs before looking at waveforms.",
        "Name capacitors as voltage states and inductors as current states.",
        "For switches/diodes, split the circuit into operating regions and trace current paths in each region.",
        "Write the first-order equation or balance law, then use simulation only to verify the predicted behavior.",
    ]


def circuit_check_operation_probe_coverage(
    netlist: str,
    available_traces: str = "",
    assumed_output_node: str = "",
) -> str:
    """Check whether waveform data covers the traces implied by operation reading.

    Args:
        netlist: SPICE/LTspice netlist text.
        available_traces: Optional comma/newline-separated trace names or JSON
            from a learning record/raw summary.  If empty, returns the required
            and optional trace plan without marking missing traces.
        assumed_output_node: Optional output-node hint.

    Returns:
        JSON probe coverage checklist linking static operation reading to
        simulation/RAW trace inspection.
    """
    explanation = json.loads(circuit_explain_operation(
        netlist,
        assumed_output_node=assumed_output_node,
    ))
    components, directives = _parse_netlist(netlist)
    components = _apply_directive_initial_conditions(components, directives)
    blocks = _infer_operation_blocks(components, explanation)
    required, optional = _required_trace_hints(explanation)
    available = _extract_available_trace_names(available_traces)
    available_keys = {trace.casefold() for trace in available}
    coverage_checked = bool(available_traces.strip())
    missing = sorted(trace for trace in required if trace.casefold() not in available_keys) if coverage_checked else []
    present = sorted(trace for trace in required if trace.casefold() in available_keys) if coverage_checked else []
    block_probe_coverage = _operation_block_probe_coverage(
        blocks=blocks,
        components=components,
        available=available_keys,
        coverage_checked=coverage_checked,
        input_node=str(explanation.get("input_node", "") or ""),
        output_node=str(explanation.get("primary_output_node", "") or ""),
    )
    missing_block_required = sorted({
        trace
        for row in block_probe_coverage
        for trace in row.get("missing_required_traces", [])
    })
    return json.dumps({
        "ok": (not missing and not missing_block_required) if coverage_checked else True,
        "coverage_checked": coverage_checked,
        "recognized_topology": explanation.get("recognized_topology"),
        "primary_output_node": explanation.get("primary_output_node"),
        "required_traces": sorted(required),
        "optional_traces": sorted(optional),
        "available_traces": sorted(available),
        "present_required_traces": present,
        "missing_required_traces": missing,
        "block_probe_coverage": block_probe_coverage,
        "missing_block_required_traces": missing_block_required,
        "expected_waveform_signatures": explanation.get("expected_waveform_signatures", []),
        "next_action": (
            "Run/inspect LTspice RAW with the missing required traces saved."
            if missing or missing_block_required else
            "Required operation-reading traces are covered; compare waveform shapes against expected signatures."
        ),
    }, ensure_ascii=False, indent=2)


def circuit_compare_operation_blocks_to_known_families(
    netlist: str,
    assumed_output_node: str = "",
    top_k: int = 5,
) -> str:
    """Compare an input circuit's operation-block signature to known reference families.

    This is a first novelty filter, not a patentability decision.  It asks
    whether the recognized topology and block interaction pattern are already
    close to a verified operation-reading reference family.
    """
    report = json.loads(circuit_explain_operation_blocks(
        netlist,
        assumed_output_node=assumed_output_node,
    ))
    components = [
        Component(
            name=str(item.get("name", "")),
            prefix=str(item.get("prefix", "")),
            kind=str(item.get("kind", "")),
            nodes=tuple(str(node) for node in item.get("nodes", [])),
            value=str(item.get("value", "")),
        )
        for item in report.get("components", [])
        if isinstance(item, dict)
    ]
    target_signature = _operation_block_signature(
        name="input",
        topology=str(report.get("recognized_topology", "") or ""),
        blocks=report.get("operation_blocks", []),
        components=components,
    )
    known_signatures = _known_operation_block_family_signatures()
    matches = [
        _score_operation_block_family_match(target_signature, candidate)
        for candidate in known_signatures
    ]
    matches.sort(key=lambda item: item["score"], reverse=True)
    limit = max(1, min(int(top_k), 12))
    top_matches = matches[:limit]
    best = top_matches[0] if top_matches else {}
    verdict = _known_operation_block_verdict(best)
    return json.dumps({
        "ok": True,
        "catalog": "operation_block_drill_cases",
        "recognized_topology": report.get("recognized_topology", ""),
        "primary_output_node": report.get("primary_output_node", ""),
        "verdict": verdict,
        "best_match": best,
        "top_matches": top_matches,
        "target_signature": target_signature,
        "operation_blocks": report.get("operation_blocks", []),
        "block_interactions": report.get("block_interactions", []),
        "novelty_note": (
            "A weak or unmatched block signature is only a candidate for deeper review. "
            "Run block-local probe coverage, RAW/.measure validation, and prior-art search before claiming a new operating mode."
        ),
    }, ensure_ascii=False, indent=2)


def _operation_block_signature(
    name: str,
    topology: str,
    blocks: list[dict[str, Any]],
    components: list[Component],
) -> dict[str, Any]:
    component_by_name = {component.name: component for component in components}
    kind_counts: dict[str, int] = {}
    for component in components:
        kind_counts[component.kind] = kind_counts.get(component.kind, 0) + 1
    block_ids = [str(block.get("id", "") or "") for block in blocks]
    block_component_kinds: list[dict[str, Any]] = []
    for block in blocks:
        block_id = str(block.get("id", "") or "")
        names = [str(item) for item in block.get("components", [])]
        kinds = sorted({
            component_by_name[item].kind
            for item in names
            if item in component_by_name
        })
        block_component_kinds.append({
            "id": block_id,
            "component_count": len(names),
            "component_kinds": kinds,
        })
    return {
        "name": name,
        "topology": topology,
        "block_ids": block_ids,
        "block_id_set": sorted(set(block_ids)),
        "transition_signature": "->".join(block_ids),
        "component_kind_counts": dict(sorted(kind_counts.items())),
        "block_component_kinds": block_component_kinds,
    }


def _score_operation_block_family_match(
    target: dict[str, Any],
    candidate: dict[str, Any],
) -> dict[str, Any]:
    target_topology = str(target.get("topology", "") or "")
    candidate_topology = str(candidate.get("topology", "") or "")
    topology_score = 1.0 if target_topology == candidate_topology and target_topology else 0.0
    target_blocks = [str(item) for item in target.get("block_ids", [])]
    candidate_blocks = [str(item) for item in candidate.get("block_ids", [])]
    block_set_score = _set_similarity(target_blocks, candidate_blocks)
    block_order_score = _ordered_subsequence_score(target_blocks, candidate_blocks)
    component_kind_score = _count_similarity(
        target.get("component_kind_counts", {}),
        candidate.get("component_kind_counts", {}),
    )
    score = (
        0.45 * topology_score
        + 0.30 * block_set_score
        + 0.20 * block_order_score
        + 0.05 * component_kind_score
    )
    return {
        "name": candidate.get("name", ""),
        "topology": candidate_topology,
        "score": round(score, 6),
        "topology_exact": bool(topology_score == 1.0),
        "block_set_score": round(block_set_score, 6),
        "block_order_score": round(block_order_score, 6),
        "component_kind_score": round(component_kind_score, 6),
        "transition_signature": candidate.get("transition_signature", ""),
    }


def _known_operation_block_verdict(best: dict[str, Any]) -> str:
    score = float(best.get("score", 0.0) or 0.0)
    if best.get("topology_exact") and best.get("block_order_score") == 1.0 and score >= 0.97:
        return "exact_known_family"
    if best.get("topology_exact") or score >= 0.72:
        return "known_family_variant"
    if score >= 0.45:
        return "weak_known_similarity"
    return "structurally_unmatched_candidate"


def _set_similarity(left: list[str], right: list[str]) -> float:
    left_set = set(left)
    right_set = set(right)
    if not left_set and not right_set:
        return 1.0
    union = left_set | right_set
    if not union:
        return 0.0
    return len(left_set & right_set) / len(union)


def _ordered_subsequence_score(left: list[str], right: list[str]) -> float:
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    rows = len(left) + 1
    cols = len(right) + 1
    dp = [[0] * cols for _ in range(rows)]
    for i in range(1, rows):
        for j in range(1, cols):
            if left[i - 1] == right[j - 1]:
                dp[i][j] = dp[i - 1][j - 1] + 1
            else:
                dp[i][j] = max(dp[i - 1][j], dp[i][j - 1])
    return dp[-1][-1] / max(len(left), len(right), 1)


def _count_similarity(left: dict[str, Any], right: dict[str, Any]) -> float:
    left_counts = {str(key): int(value) for key, value in left.items()}
    right_counts = {str(key): int(value) for key, value in right.items()}
    left_total = sum(left_counts.values())
    right_total = sum(right_counts.values())
    if left_total == 0 and right_total == 0:
        return 1.0
    overlap = sum(
        min(left_counts.get(key, 0), right_counts.get(key, 0))
        for key in set(left_counts) | set(right_counts)
    )
    return overlap / max(left_total, right_total, 1)


def _required_trace_hints(explanation: dict[str, Any]) -> tuple[set[str], set[str]]:
    topology = str(explanation.get("recognized_topology", ""))
    out = str(explanation.get("primary_output_node", "out") or "out")
    inp = str(explanation.get("input_node", "in") or "in")
    components = explanation.get("components", [])
    inductors = [item.get("name") for item in components if item.get("kind") == "inductor"]
    resistors = [item.get("name") for item in components if item.get("kind") == "resistor"]
    diodes = [item.get("name") for item in components if item.get("kind") == "diode"]
    capacitors = [item.get("name") for item in components if item.get("kind") == "capacitor"]
    voltage_sources = [item.get("name") for item in components if item.get("kind") == "voltage_source"]
    currents = [item.get("name") for item in components if item.get("kind") == "current_source"]
    current_controlled_sources = [item.get("name") for item in components if item.get("kind") in {"cccs", "ccvs"}]
    switches = [item.get("name") for item in components if item.get("kind") == "voltage_controlled_switch"]
    current_switches = [item.get("name") for item in components if item.get("kind") == "current_controlled_switch"]
    transistors = [
        item.get("name") for item in components
        if item.get("kind") in {"bjt", "mosfet", "jfet"}
    ]
    required = {f"V({out})"}
    optional = {f"V({inp})"} if inp else set()
    if topology == "boost_converter":
        required.add("V(sw)")
        required.update(f"I({name})" for name in voltage_sources[:1] if name)
        required.update(f"I({name})" for name in inductors[:1] if name)
        required.update(f"I({name})" for name in diodes[:1] if name)
        required.update(f"I({name})" for name in capacitors[:1] if name)
        optional.update(f"I({name})" for name in resistors[:1] if name)
        optional.update(f"I({name})" for name in switches[:1] if name)
    elif topology == "buck_converter":
        required.add("V(sw)")
        required.update(f"I({name})" for name in voltage_sources[:1] if name)
        required.update(f"I({name})" for name in inductors[:1] if name)
        required.update(f"I({name})" for name in capacitors[:1] if name)
        optional.update(f"I({name})" for name in diodes[:1] if name)
        optional.update(f"I({name})" for name in resistors[:1] if name)
    elif topology == "supply_decoupling_load_step":
        required.update(f"I({name})" for name in currents[:1] if name)
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "coupled_inductor_transformer":
        required.add(f"V({inp})")
        required.update(f"I({name})" for name in inductors[:1] if name)
        optional.update(f"I({name})" for name in inductors[1:2] if name)
    elif topology == "vccs_transconductance_amp":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in resistors[:1] if name)
    elif topology == "vcvs_voltage_gain_cell":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in resistors[:1] if name)
    elif topology == "cccs_current_gain_cell":
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"I({name})"
                for name, role in roles.items()
                if "zero-volt sensing source" in str(role).lower()
            )
        optional.update(f"I({name})" for name in current_controlled_sources[:1] if name)
    elif topology == "ccvs_transresistance_cell":
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"I({name})"
                for name, role in roles.items()
                if "zero-volt sensing source" in str(role).lower()
            )
        optional.update(f"I({name})" for name in current_controlled_sources[:1] if name)
    elif topology == "voltage_controlled_switch_load_gate":
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "switch control node" in str(role).lower()
            )
        optional.update(f"I({name})" for name in switches[:1] if name)
    elif topology == "switch_sample_and_hold":
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "sample-control node" in str(role).lower()
            )
        optional.update(f"I({name})" for name in capacitors[:1] if name)
        optional.update(f"I({name})" for name in switches[:1] if name)
    elif topology == "current_controlled_switch_load_gate":
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"I({name})"
                for name, role in roles.items()
                if "zero-volt sensing source" in str(role).lower()
            )
            optional.update(
                f"V({node})"
                for node, role in roles.items()
                if "control-drive voltage node" in str(role).lower()
            )
        optional.update(f"I({name})" for name in current_switches[:1] if name)
    elif topology == "current_source_capacitor_ramp":
        required.update(f"I({name})" for name in currents[:1] if name)
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "capacitive_charge_sharing":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in resistors[:1] if name)
    elif topology == "parallel_rlc_damped_tank":
        required.update(f"I({name})" for name in inductors[:1] if name)
        optional.update(f"I({name})" for name in capacitors[:1] if name)
        optional.update(f"I({name})" for name in resistors[:1] if name)
    elif topology == "lc_tank_oscillation":
        required.update(f"I({name})" for name in inductors[:1] if name)
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "parallel_rc_voltage_decay":
        optional.update(f"I({name})" for name in capacitors[:1] if name)
        optional.update(f"I({name})" for name in resistors[:1] if name)
    elif topology == "voltage_source_inductor_ramp":
        required.update(f"I({name})" for name in inductors[:1] if name)
    elif topology == "series_rl_step_current":
        required.update(f"I({name})" for name in inductors[:1] if name)
        optional.add(f"V({inp})")
    elif topology == "sine_rl_lowpass_phase_lag":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in inductors[:1] if name)
    elif topology == "sine_rl_highpass_phase_lead":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in inductors[:1] if name)
    elif topology == "diode_clamped_inductor_freewheel":
        required.update(f"I({name})" for name in inductors[:1] if name)
        required.update(f"I({name})" for name in diodes[:1] if name)
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "diode-clamped return node" in str(role).lower()
            )
        optional.add(f"V({out})")
    elif topology == "zener_clamped_inductor_flyback":
        required.update(f"I({name})" for name in inductors[:1] if name)
        required.update(f"I({name})" for name in diodes[:1] if name)
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "high-voltage flyback clamp node" in str(role).lower()
            )
        optional.add(f"V({out})")
    elif topology == "series_rc_snubber_inductor_absorb":
        required.update(f"I({name})" for name in inductors[:1] if name)
        required.update(f"I({name})" for name in resistors[:1] if name)
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "snubber capacitor node" in str(role).lower()
            )
        optional.add(f"V({out})")
    elif topology == "parallel_rl_current_decay":
        required.update(f"I({name})" for name in inductors[:1] if name)
        optional.update(f"I({name})" for name in resistors[:1] if name)
        optional.add(f"V({out})")
    elif topology == "pwl_ramp_rc_lowpass":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "pwl_ramp_rc_highpass":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "sine_rc_lowpass_phase_lag":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "pwm_rc_lowpass_smoother":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "pulse_rc_lowpass_edge_slew":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "pulse_rc_highpass_ac_coupler":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "pulse_rc_highpass_edge_detector":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "sine_rc_highpass_phase_lead":
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology in {"rc_lowpass", "loaded_rc_lowpass", "rc_highpass"}:
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "diode_clamper_dc_restorer":
        required.add(f"V({inp})")
        required.update(f"I({name})" for name in diodes[:1] if name)
        required.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "rc_lowpass_non_inverting_amp":
        required.add(f"V({inp})")
        optional.add("V(nfb)")
    elif topology == "opamp_feedback_compensation":
        required.add("V(nfb)")
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "opamp_inverting_active_lowpass":
        required.add("V(nfb)")
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "opamp_inverting_active_highpass":
        required.add("V(nfb)")
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "opamp_inverting_summing_amp":
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "summing input" in str(role).lower()
            )
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "summing node" in str(role).lower()
            )
    elif topology == "opamp_difference_amp":
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "positive input signal" in str(role).lower()
                or "negative input signal" in str(role).lower()
            )
            optional.update(
                f"V({node})"
                for node, role in roles.items()
                if "divider node" in str(role).lower()
                or "feedback node" in str(role).lower()
            )
    elif topology == "opamp_transimpedance_amp":
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"I({name})"
                for name, role in roles.items()
                if "input current source" in str(role).lower()
            )
            optional.update(
                f"V({node})"
                for node, role in roles.items()
                if "summing node" in str(role).lower()
            )
    elif topology == "opamp_precision_rectifier":
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "internal op-amp drive node" in str(role).lower()
            )
            required.update(
                f"I({name})"
                for name, role in roles.items()
                if "unidirectional feedback/output path" in str(role).lower()
            )
    elif topology in {"opamp_comparator", "behavioral_comparator", "behavioral_smooth_comparator"}:
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "threshold/reference input" in str(role).lower()
                and not _is_ground(str(node))
            )
    elif topology == "behavioral_limiter":
        required.add(f"V({inp})")
    elif topology in {"opamp_inverting_amp_output_limiter", "opamp_non_inverting_amp_output_limiter"}:
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "internal linear output before clamp" in str(role).lower()
            )
    elif topology == "behavioral_one_sided_limiter":
        required.add(f"V({inp})")
    elif topology == "opamp_inverting_integrator":
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "summing node" in str(role).lower()
                and (
                    str(role).lower().startswith("inverting")
                    or str(role).lower().startswith("virtual")
                    or " / virtual ground" in str(role).lower()
                )
            )
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "opamp_inverting_differentiator":
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "summing node" in str(role).lower()
                and (
                    str(role).lower().startswith("inverting")
                    or str(role).lower().startswith("virtual")
                    or " / virtual ground" in str(role).lower()
                )
            )
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology in {"non_inverting_amp", "inverting_amp"}:
        required.add(f"V({inp})")
        optional.add("V(nfb)")
    elif topology == "schmitt_trigger":
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            required.update(
                f"V({node})"
                for node, role in roles.items()
                if "threshold node" in str(role).lower()
            )
    elif topology == "bjt_cascode_common_emitter":
        required.add(f"V({inp})")
        cascode_devices = [
            item for item in components
            if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3
        ]
        if len(cascode_devices) >= 2:
            lower = None
            upper = None
            for candidate_lower in cascode_devices:
                lower_nodes = candidate_lower.get("nodes", [])
                if not isinstance(lower_nodes, list) or len(lower_nodes) < 3:
                    continue
                for candidate_upper in cascode_devices:
                    if candidate_upper is candidate_lower:
                        continue
                    upper_nodes = candidate_upper.get("nodes", [])
                    if isinstance(upper_nodes, list) and len(upper_nodes) >= 3 and str(upper_nodes[2]) == str(lower_nodes[0]):
                        lower = candidate_lower
                        upper = candidate_upper
                        break
                if lower is not None and upper is not None:
                    break
            if lower is not None and upper is not None:
                lower_nodes = lower.get("nodes", [])
                upper_nodes = upper.get("nodes", [])
                required.update({
                    f"V({lower_nodes[0]})",
                    f"V({upper_nodes[0]})",
                    f"Ic({lower.get('name')})",
                    f"Ic({upper.get('name')})",
                })
                optional.update({
                    f"I({lower.get('name')})",
                    f"I({upper.get('name')})",
                })
    elif topology == "mosfet_cascode_common_source":
        required.add(f"V({inp})")
        cascode_devices = [
            item for item in components
            if item.get("kind") in {"mosfet", "jfet"} and len(item.get("nodes", [])) >= 3
        ]
        if len(cascode_devices) >= 2:
            lower = None
            upper = None
            for candidate_lower in cascode_devices:
                lower_nodes = candidate_lower.get("nodes", [])
                if not isinstance(lower_nodes, list) or len(lower_nodes) < 3:
                    continue
                for candidate_upper in cascode_devices:
                    if candidate_upper is candidate_lower:
                        continue
                    upper_nodes = candidate_upper.get("nodes", [])
                    if isinstance(upper_nodes, list) and len(upper_nodes) >= 3 and str(upper_nodes[2]) == str(lower_nodes[0]):
                        lower = candidate_lower
                        upper = candidate_upper
                        break
                if lower is not None and upper is not None:
                    break
            if lower is not None and upper is not None:
                lower_nodes = lower.get("nodes", [])
                upper_nodes = upper.get("nodes", [])
                required.update({
                    f"V({lower_nodes[0]})",
                    f"V({upper_nodes[0]})",
                    f"Id({lower.get('name')})",
                    f"Id({upper.get('name')})",
                })
                optional.update({
                    f"I({lower.get('name')})",
                    f"I({upper.get('name')})",
                })
    elif topology == "bjt_common_base":
        required.add(f"V({inp})")
        bjt = next(
            (
                item for item in components
                if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3
            ),
            None,
        )
        if bjt is not None:
            nodes = bjt.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.update({
                    f"V({nodes[1]})",
                    f"Ic({bjt.get('name')})",
                })
                optional.add(f"I({bjt.get('name')})")
    elif topology == "pnp_common_emitter":
        required.add(f"V({inp})")
        pnp = next(
            (
                item for item in components
                if item.get("kind") == "bjt"
                and "pnp" in f"{item.get('value', '')} {item.get('line', '')}".lower()
                and len(item.get("nodes", [])) >= 3
            ),
            None,
        )
        if pnp is not None:
            nodes = pnp.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.update({
                    f"V({nodes[2]})",
                    f"Ic({pnp.get('name')})",
                })
                optional.add(f"I({pnp.get('name')})")
    elif topology == "bjt_common_emitter_diode_load":
        required.add(f"V({inp})")
        bjts = [
            item for item in components
            if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3
        ]
        output = str(explanation.get("primary_output_node", "") or out)
        npn = next(
            (
                item for item in bjts
                if "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
                and str(item.get("nodes", ["", "", ""])[0]) == output
            ),
            None,
        )
        pnp_load = next(
            (
                item for item in bjts
                if "pnp" in f"{item.get('value', '')} {item.get('line', '')}".lower()
                and str(item.get("nodes", ["", "", ""])[0]) == output
                and str(item.get("nodes", ["", "", ""])[1]) == output
            ),
            None,
        )
        required.add(f"V({output})")
        if npn is not None:
            required.add(f"Ic({npn.get('name')})")
            optional.add(f"I({npn.get('name')})")
        if pnp_load is not None:
            nodes = pnp_load.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.add(f"V({nodes[2]})")
            required.add(f"Ic({pnp_load.get('name')})")
            optional.add(f"I({pnp_load.get('name')})")
    elif topology == "mosfet_common_gate":
        required.add(f"V({inp})")
        mosfet = next(
            (
                item for item in components
                if item.get("kind") in {"mosfet", "jfet"} and len(item.get("nodes", [])) >= 3
            ),
            None,
        )
        if mosfet is not None:
            nodes = mosfet.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.update({
                    f"V({nodes[1]})",
                    f"Id({mosfet.get('name')})",
                })
                optional.add(f"I({mosfet.get('name')})")
    elif topology == "jfet_common_gate":
        required.add(f"V({inp})")
        jfet = next(
            (
                item for item in components
                if item.get("kind") == "jfet" and len(item.get("nodes", [])) >= 3
            ),
            None,
        )
        if jfet is not None:
            nodes = jfet.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.update({
                    f"V({nodes[0]})",
                    f"V({nodes[1]})",
                    f"V({nodes[2]})",
                    f"Id({jfet.get('name')})",
                })
                optional.update({
                    f"I({jfet.get('name')})",
                    f"Ig({jfet.get('name')})",
                    f"Is({jfet.get('name')})",
                })
    elif topology == "jfet_current_sink":
        jfet = next(
            (
                item for item in components
                if item.get("kind") == "jfet" and len(item.get("nodes", [])) >= 3
            ),
            None,
        )
        if jfet is not None:
            nodes = jfet.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.update({
                    f"V({nodes[0]})",
                    f"V({nodes[1]})",
                    f"V({nodes[2]})",
                    f"Id({jfet.get('name')})",
                })
                optional.update({
                    f"I({jfet.get('name')})",
                    f"Ig({jfet.get('name')})",
                    f"Is({jfet.get('name')})",
                })
    elif topology == "pmos_common_source":
        required.add(f"V({inp})")
        pmos = next(
            (
                item for item in components
                if item.get("kind") == "mosfet"
                and "pmos" in f"{item.get('value', '')} {item.get('line', '')}".lower()
                and len(item.get("nodes", [])) >= 3
            ),
            None,
        )
        if pmos is not None:
            nodes = pmos.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.update({
                    f"V({nodes[2]})",
                    f"Id({pmos.get('name')})",
                })
                optional.add(f"I({pmos.get('name')})")
    elif topology == "pmos_source_follower":
        required.add(f"V({inp})")
        pmos = next(
            (
                item for item in components
                if item.get("kind") == "mosfet"
                and "pmos" in f"{item.get('value', '')} {item.get('line', '')}".lower()
                and len(item.get("nodes", [])) >= 3
            ),
            None,
        )
        if pmos is not None:
            nodes = pmos.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.update({
                    f"V({nodes[2]})",
                    f"Id({pmos.get('name')})",
                })
                optional.add(f"I({pmos.get('name')})")
                for component in components:
                    if component.get("kind") != "voltage_source":
                        continue
                    source_nodes = component.get("nodes", [])
                    if not isinstance(source_nodes, list) or len(source_nodes) < 2:
                        continue
                    if _is_ground(str(source_nodes[1])):
                        required.add(f"V({source_nodes[0]})")
                        break
                    if _is_ground(str(source_nodes[0])):
                        required.add(f"V({source_nodes[1]})")
                        break
    elif topology == "bjt_complementary_emitter_follower":
        required.add(f"V({inp})")
        bjt_devices = [
            item for item in components
            if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3
        ]
        shared_output = str(explanation.get("primary_output_node", "") or out)
        upper = next(
            (
                item for item in bjt_devices
                if "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
                and str(item.get("nodes", ["", "", ""])[2]) == shared_output
            ),
            None,
        )
        lower = next(
            (
                item for item in bjt_devices
                if "pnp" in f"{item.get('value', '')} {item.get('line', '')}".lower()
                and str(item.get("nodes", ["", "", ""])[2]) == shared_output
            ),
            None,
        )
        required.add(f"V({shared_output})")
        if upper is not None:
            upper_nodes = upper.get("nodes", [])
            if isinstance(upper_nodes, list) and len(upper_nodes) >= 2:
                required.add(f"V({upper_nodes[1]})")
            required.add(f"Ic({upper.get('name')})")
            optional.add(f"I({upper.get('name')})")
        if lower is not None:
            lower_nodes = lower.get("nodes", [])
            if isinstance(lower_nodes, list) and len(lower_nodes) >= 2:
                required.add(f"V({lower_nodes[1]})")
            required.add(f"Ic({lower.get('name')})")
            optional.add(f"I({lower.get('name')})")
    elif topology == "bjt_darlington_emitter_follower":
        required.add(f"V({inp})")
        bjts = [
            item for item in components
            if item.get("kind") == "bjt"
            and "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
            and len(item.get("nodes", [])) >= 3
        ]
        for driver in bjts:
            driver_nodes = driver.get("nodes", [])
            if not isinstance(driver_nodes, list) or len(driver_nodes) < 3:
                continue
            for output_device in bjts:
                if output_device is driver:
                    continue
                out_nodes = output_device.get("nodes", [])
                if (
                    isinstance(out_nodes, list)
                    and len(out_nodes) >= 3
                    and str(out_nodes[1]) == str(driver_nodes[2])
                ):
                    required.update({
                        f"V({driver_nodes[2]})",
                        f"V({out_nodes[2]})",
                        f"Ic({driver.get('name')})",
                        f"Ic({output_device.get('name')})",
                    })
                    optional.update({
                        f"I({driver.get('name')})",
                        f"I({output_device.get('name')})",
                    })
                    break
    elif topology == "bjt_sziklai_emitter_follower":
        required.add(f"V({inp})")
        bjt_devices = [
            item for item in components
            if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3
        ]
        npns = [
            item for item in bjt_devices
            if "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
        ]
        pnps = [
            item for item in bjt_devices
            if "pnp" in f"{item.get('value', '')} {item.get('line', '')}".lower()
        ]
        for driver in npns:
            driver_nodes = driver.get("nodes", [])
            if not isinstance(driver_nodes, list) or len(driver_nodes) < 3:
                continue
            for pass_device in pnps:
                pass_nodes = pass_device.get("nodes", [])
                if (
                    isinstance(pass_nodes, list)
                    and len(pass_nodes) >= 3
                    and str(pass_nodes[1]) == str(driver_nodes[0])
                    and str(pass_nodes[0]) == str(driver_nodes[2])
                ):
                    required.update({
                        f"V({driver_nodes[0]})",
                        f"V({driver_nodes[2]})",
                        f"V({pass_nodes[2]})",
                        f"Ic({driver.get('name')})",
                        f"Ic({pass_device.get('name')})",
                    })
                    optional.update({
                        f"I({driver.get('name')})",
                        f"I({pass_device.get('name')})",
                    })
                    break
    elif topology == "mos_complementary_source_follower":
        required.add(f"V({inp})")
        mos_devices = [
            item for item in components
            if item.get("kind") in {"mosfet", "jfet"} and len(item.get("nodes", [])) >= 3
        ]
        shared_output = str(explanation.get("primary_output_node", "") or out)
        upper = next(
            (
                item for item in mos_devices
                if "pmos" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
                and str(item.get("nodes", ["", "", ""])[2]) == shared_output
            ),
            None,
        )
        lower = next(
            (
                item for item in mos_devices
                if "pmos" in f"{item.get('value', '')} {item.get('line', '')}".lower()
                and str(item.get("nodes", ["", "", ""])[2]) == shared_output
            ),
            None,
        )
        required.add(f"V({shared_output})")
        if upper is not None:
            upper_nodes = upper.get("nodes", [])
            if isinstance(upper_nodes, list) and len(upper_nodes) >= 2:
                required.add(f"V({upper_nodes[1]})")
            required.add(f"Id({upper.get('name')})")
            optional.add(f"I({upper.get('name')})")
        if lower is not None:
            lower_nodes = lower.get("nodes", [])
            if isinstance(lower_nodes, list) and len(lower_nodes) >= 2:
                required.add(f"V({lower_nodes[1]})")
            required.add(f"Id({lower.get('name')})")
            optional.add(f"I({lower.get('name')})")
    elif topology == "pnp_emitter_follower":
        required.add(f"V({inp})")
        pnp = next(
            (
                item for item in components
                if item.get("kind") == "bjt"
                and "pnp" in f"{item.get('value', '')} {item.get('line', '')}".lower()
                and len(item.get("nodes", [])) >= 3
            ),
            None,
        )
        if pnp is not None:
            nodes = pnp.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.update({
                    f"V({nodes[2]})",
                    f"Ic({pnp.get('name')})",
                })
                optional.add(f"I({pnp.get('name')})")
                for component in components:
                    if component.get("kind") != "voltage_source":
                        continue
                    source_nodes = component.get("nodes", [])
                    if not isinstance(source_nodes, list) or len(source_nodes) < 2:
                        continue
                    if _is_ground(str(source_nodes[1])):
                        required.add(f"V({source_nodes[0]})")
                        break
                    if _is_ground(str(source_nodes[0])):
                        required.add(f"V({source_nodes[1]})")
                        break
    elif topology == "jfet_source_follower":
        required.add(f"V({inp})")
        jfet = next(
            (
                item for item in components
                if item.get("kind") == "jfet" and len(item.get("nodes", [])) >= 3
            ),
            None,
        )
        if jfet is not None:
            nodes = jfet.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.update({
                    f"V({nodes[2]})",
                    f"Id({jfet.get('name')})",
                })
                optional.update({
                    f"I({jfet.get('name')})",
                    f"Ig({jfet.get('name')})",
                    f"Is({jfet.get('name')})",
                })
    elif topology == "jfet_common_source":
        required.add(f"V({inp})")
        jfet = next(
            (
                item for item in components
                if item.get("kind") == "jfet" and len(item.get("nodes", [])) >= 3
            ),
            None,
        )
        if jfet is not None:
            nodes = jfet.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.update({
                    f"V({nodes[0]})",
                    f"V({nodes[2]})",
                    f"Id({jfet.get('name')})",
                })
                optional.update({
                    f"I({jfet.get('name')})",
                    f"Ig({jfet.get('name')})",
                    f"Is({jfet.get('name')})",
                })
    elif topology == "mosfet_common_source_diode_load":
        required.add(f"V({inp})")
        mos_devices = [
            item for item in components
            if item.get("kind") == "mosfet" and len(item.get("nodes", [])) >= 3
        ]
        nmos = next(
            (
                item for item in mos_devices
                if "pmos" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
            ),
            None,
        )
        output = str(explanation.get("primary_output_node", "") or out)
        pmos_load = next(
            (
                item for item in mos_devices
                if "pmos" in f"{item.get('value', '')} {item.get('line', '')}".lower()
                and str(item.get("nodes", ["", "", ""])[0]) == output
                and str(item.get("nodes", ["", "", ""])[1]) == output
            ),
            None,
        )
        required.add(f"V({output})")
        if nmos is not None:
            required.add(f"Id({nmos.get('name')})")
            optional.add(f"I({nmos.get('name')})")
        if pmos_load is not None:
            nodes = pmos_load.get("nodes", [])
            if isinstance(nodes, list) and len(nodes) >= 3:
                required.add(f"V({nodes[2]})")
            required.add(f"Id({pmos_load.get('name')})")
            optional.add(f"I({pmos_load.get('name')})")
    elif topology in {"bjt_common_emitter", "bjt_emitter_follower", "mosfet_common_source", "mosfet_source_follower"}:
        required.add(f"V({inp})")
        optional.update(f"I({name})" for name in transistors[:1] if name)
        if topology == "bjt_common_emitter":
            bjt = next(
                (
                    item for item in components
                    if item.get("kind") == "bjt"
                    and "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
                    and len(item.get("nodes", [])) >= 3
                ),
                None,
            )
            if bjt is not None:
                nodes = bjt.get("nodes", [])
                if isinstance(nodes, list) and len(nodes) >= 3:
                    required.add(f"V({nodes[0]})")
                    if not _is_ground(str(nodes[2])):
                        required.add(f"V({nodes[2]})")
                    required.add(f"Ic({bjt.get('name')})")
                    optional.add(f"I({bjt.get('name')})")
        if topology == "bjt_emitter_follower":
            bjt = next(
                (
                    item for item in components
                    if item.get("kind") == "bjt"
                    and "pnp" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
                    and len(item.get("nodes", [])) >= 3
                ),
                None,
            )
            if bjt is not None:
                nodes = bjt.get("nodes", [])
                if isinstance(nodes, list) and len(nodes) >= 3:
                    if not _is_ground(str(nodes[0])):
                        required.add(f"V({nodes[0]})")
                    required.add(f"V({nodes[2]})")
                    required.add(f"Ic({bjt.get('name')})")
                    optional.add(f"I({bjt.get('name')})")
        if topology == "mosfet_common_source":
            mosfet = next(
                (
                    item for item in components
                    if item.get("kind") == "mosfet"
                    and "pmos" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
                    and len(item.get("nodes", [])) >= 3
                ),
                None,
            )
            if mosfet is not None:
                nodes = mosfet.get("nodes", [])
                if isinstance(nodes, list) and len(nodes) >= 3:
                    required.add(f"V({nodes[0]})")
                    if not _is_ground(str(nodes[2])):
                        required.add(f"V({nodes[2]})")
                    required.add(f"Id({mosfet.get('name')})")
                    optional.add(f"I({mosfet.get('name')})")
        if topology == "mosfet_source_follower":
            mosfet = next(
                (
                    item for item in components
                    if item.get("kind") == "mosfet"
                    and "pmos" not in f"{item.get('value', '')} {item.get('line', '')}".lower()
                    and len(item.get("nodes", [])) >= 3
                ),
                None,
            )
            if mosfet is not None:
                nodes = mosfet.get("nodes", [])
                if isinstance(nodes, list) and len(nodes) >= 3:
                    if not _is_ground(str(nodes[0])):
                        required.add(f"V({nodes[0]})")
                    required.add(f"V({nodes[2]})")
                    required.add(f"Id({mosfet.get('name')})")
                    optional.add(f"I({mosfet.get('name')})")
    elif topology in {"bjt_differential_pair", "mos_differential_pair"}:
        pair_devices = [
            item for item in components
            if item.get("kind") in {"bjt", "mosfet"} and len(item.get("nodes", [])) >= 3
        ]
        if len(pair_devices) >= 2:
            prefix = "Ic" if pair_devices[0].get("kind") == "bjt" else "Id"
            left_nodes = pair_devices[0].get("nodes", [])
            right_nodes = pair_devices[1].get("nodes", [])
            required.update({
                f"V({left_nodes[0]})",
                f"V({right_nodes[0]})",
                f"V({left_nodes[1]})",
                f"V({right_nodes[1]})",
                f"{prefix}({pair_devices[0].get('name')})",
                f"{prefix}({pair_devices[1].get('name')})",
            })
            optional.update({
                f"I({pair_devices[0].get('name')})",
                f"I({pair_devices[1].get('name')})",
            })
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            active_load_names = [
                str(name)
                for name, role in roles.items()
                if "active-load" in str(role).lower()
                and not str(name).startswith("V(")
            ]
            if active_load_names:
                active_prefix = "Ic" if topology == "bjt_differential_pair" else "Id"
                required.update(f"{active_prefix}({name})" for name in active_load_names)
                optional.update(f"I({name})" for name in active_load_names)
    elif topology == "current_mirror":
        mirror_devices = [
            item for item in components
            if item.get("kind") in {"bjt", "mosfet"}
        ]
        required.add(f"V({inp})")
        if mirror_devices:
            prefix = "Ic" if mirror_devices[0].get("kind") == "bjt" else "Id"
            required.update(
                f"{prefix}({item.get('name')})"
                for item in mirror_devices[:2]
                if item.get("name")
            )
            optional.update(
                f"I({item.get('name')})"
                for item in mirror_devices[:2]
                if item.get("name")
            )
    elif topology in {"diode_rectifier", "bridge_rectifier", "center_tapped_full_wave_rectifier"}:
        if topology == "bridge_rectifier":
            required.update(f"I({name})" for name in diodes[:4] if name)
            required.update(f"I({name})" for name in capacitors[:1] if name)
        elif topology == "center_tapped_full_wave_rectifier":
            required.update(f"I({name})" for name in diodes[:2] if name)
            required.update(f"I({name})" for name in capacitors[:1] if name)
        else:
            required.update(f"I({name})" for name in diodes[:1] if name)
            required.update(f"I({name})" for name in capacitors[:1] if name)
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    elif topology == "diode_capacitor_voltage_doubler":
        required.add(f"V({inp})")
        roles = explanation.get("component_roles", {})
        if isinstance(roles, dict):
            for name, role in roles.items():
                if "pumped intermediate node" in str(role).lower():
                    required.add(f"V({name})")
        required.update(f"I({name})" for name in diodes[:2] if name)
        optional.update(f"I({name})" for name in capacitors[:2] if name)
    elif topology == "diode_clipper_limiter":
        required.add(f"V({inp})")
        required.update(f"I({name})" for name in diodes[:2] if name)
    elif topology == "zener_emitter_follower_regulator":
        required.add(f"V({inp})")
        pass_devices = [
            item for item in components
            if item.get("kind") == "bjt" and len(item.get("nodes", [])) >= 3
        ]
        if pass_devices:
            nodes = pass_devices[0].get("nodes", [])
            if len(nodes) >= 3:
                required.add(f"V({nodes[1]})")
                required.add(f"Ic({pass_devices[0].get('name')})")
        required.update(f"I({name})" for name in diodes[:1] if name)
    elif topology == "zener_shunt_regulator":
        required.add(f"V({inp})")
        required.update(f"I({name})" for name in diodes[:1] if name)
    elif topology in {"rlc_bandpass", "rlc_resonant_lowpass", "series_lc_notch_filter"}:
        required.update(f"I({name})" for name in inductors[:1] if name)
        optional.update(f"I({name})" for name in capacitors[:1] if name)
    return required, optional


def _operation_block_probe_coverage(
    blocks: list[dict[str, Any]],
    components: list[Component],
    available: set[str],
    coverage_checked: bool,
    input_node: str,
    output_node: str,
) -> list[dict[str, Any]]:
    component_by_name = {component.name: component for component in components}
    rows: list[dict[str, Any]] = []

    def current_trace_names(component: Component) -> list[str]:
        if component.kind == "bjt":
            return [f"Ic({component.name})"]
        if component.kind in {"mosfet", "jfet"}:
            return [f"Id({component.name})"]
        return [f"I({component.name})"]

    for block in blocks:
        block_id = str(block.get("id", "") or "")
        component_names = [str(name) for name in block.get("components", [])]
        nodes = [str(node) for node in block.get("nodes", [])]
        non_ground_nodes = [node for node in nodes if not _is_ground(node)]
        required: set[str] = set()
        optional: set[str] = set()

        def require_node(node: str) -> None:
            if node and node in nodes and not _is_ground(node):
                required.add(f"V({node})")

        def require_first_nodes(limit: int = 2) -> None:
            for node in non_ground_nodes[:limit]:
                required.add(f"V({node})")

        def add_branch_currents(target: set[str], storage_only: bool = False) -> None:
            for name in component_names:
                component = component_by_name.get(name)
                if not component or component.kind == "subcircuit":
                    continue
                if storage_only and component.kind not in {"capacitor", "inductor"}:
                    continue
                target.update(current_trace_names(component))

        def add_controlled_device_currents(target: set[str]) -> None:
            for name in component_names:
                component = component_by_name.get(name)
                if component and component.kind in {"bjt", "mosfet", "jfet"}:
                    target.update(current_trace_names(component))

        if block_id == "excitation":
            require_node(input_node)
            if not required:
                require_first_nodes(1)
            add_branch_currents(optional)
        elif block_id == "input_conditioning":
            require_node(input_node)
            require_node(output_node)
            if len(required) < 2:
                require_first_nodes(2)
            add_branch_currents(optional)
        elif block_id == "energy_storage":
            require_node(output_node)
            if not required:
                require_first_nodes(2)
            add_branch_currents(required, storage_only=True)
        elif block_id == "protection_rectification":
            require_node(output_node)
            if not required:
                require_first_nodes(2)
            add_branch_currents(required)
        elif block_id == "feedback":
            require_node(output_node)
            require_first_nodes(3)
            add_branch_currents(required, storage_only=True)
            add_branch_currents(optional)
        elif block_id == "control_drive":
            require_first_nodes(2)
            add_branch_currents(optional)
        elif block_id in {"active_core", "current_mirror_core", "active_load"}:
            has_switch = any(
                (component_by_name.get(name) and component_by_name[name].kind in {
                    "voltage_controlled_switch",
                    "current_controlled_switch",
                })
                for name in component_names
            )
            if has_switch:
                require_first_nodes(4)
            else:
                require_node(output_node)
            if not required:
                require_first_nodes(2)
            add_controlled_device_currents(required)
            add_branch_currents(optional)
        elif block_id == "output_load":
            require_node(output_node)
            if not required:
                require_first_nodes(1)
            add_branch_currents(optional)
        else:
            for node in non_ground_nodes[:4]:
                optional.add(f"V({node})")
            add_branch_currents(optional)

        optional.difference_update(required)
        missing = sorted(trace for trace in required if trace.casefold() not in available) if coverage_checked else []
        present = sorted(trace for trace in required if trace.casefold() in available) if coverage_checked else []
        rows.append({
            "id": block_id,
            "components": component_names,
            "required_traces": sorted(required),
            "optional_traces": sorted(optional),
            "present_required_traces": present,
            "missing_required_traces": missing,
        })
    return rows


def _extract_available_trace_names(available_traces: str) -> set[str]:
    text = available_traces.strip()
    if not text:
        return set()
    names: set[str] = set()
    try:
        data = json.loads(text)
        _collect_trace_names(data, names)
        if names:
            return names
    except Exception:
        pass
    for item in re.split(r"[\s,;]+", text):
        cleaned = item.strip().strip('"').strip("'")
        if cleaned:
            names.add(cleaned)
    return names


def _collect_trace_names(data: Any, names: set[str]) -> None:
    if isinstance(data, dict):
        if isinstance(data.get("name"), str):
            names.add(data["name"])
        if isinstance(data.get("traces"), list):
            for item in data["traces"]:
                if isinstance(item, str):
                    names.add(item)
        for key in ("stats", "signals", "raw_summary", "cases"):
            if key in data:
                _collect_trace_names(data[key], names)
        for value in data.values():
            if isinstance(value, (dict, list)):
                _collect_trace_names(value, names)
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, str):
                names.add(item)
            else:
                _collect_trace_names(item, names)


def _known_operation_block_family_signatures() -> list[dict[str, Any]]:
    """Return the reference catalog: every operation-block drill case.

    The fixed loaded-RC entry is kept only if the drill catalog has no
    loaded-RC family, so both entry points score against one catalog.
    """
    from .operation_drills import _drill_family_signatures

    signatures = _drill_family_signatures()
    if any(item.get("topology") == "loaded_rc_lowpass" for item in signatures):
        return signatures
    return signatures + _fixed_loaded_rc_family_signature()


def _fixed_loaded_rc_family_signature() -> list[dict[str, Any]]:
    # Fixed reference from the synthetic loaded-RC block case.
    blocks = ["excitation", "input_conditioning", "energy_storage", "output_load"]
    return [{
        "name": "loaded_rc_lowpass",
        "topology": "loaded_rc_lowpass",
        "block_ids": blocks,
        "transition_signature": "->".join(blocks),
        "component_kind_counts": {
            "voltage_source": 1,
            "resistor": 2,
            "capacitor": 1,
        },
    }]


def circuit_check_operation_waveform_shape(
    netlist: str,
    waveform_json: str = "",
    assumed_output_node: str = "",
    raw_file: str = "",
) -> str:
    """Check operation-reading expectations against sampled waveforms.

    RC filters with a frequency-axis payload use the strict AC band-ratio
    check below: supply a positive, increasing frequency axis and the output
    magnitude trace. Every other case (RC step responses, amplifiers,
    rectifiers, clamps, comparators, switching converters and the other
    families) dispatches to :mod:`ltspice_knowhow.operation_waveforms`, which
    also reads an LTspice binary ``raw_file``. Unsupported evidence returns
    a failed check.
    """
    explanation = json.loads(circuit_explain_operation(
        netlist, assumed_output_node=assumed_output_node,
    ))
    topology = explanation["recognized_topology"]
    output = explanation["primary_output_node"]
    trace = f"V({output})"
    rc_topologies = {"rc_lowpass", "loaded_rc_lowpass", "rc_highpass"}
    try:
        payload = json.loads(waveform_json) if waveform_json.strip() else None
    except ValueError:
        payload = None
    time_domain = isinstance(payload, dict) and "frequency" not in payload
    if topology not in rc_topologies or raw_file or time_domain:
        from .operation_waveforms import _json_default, operation_waveform_shape_report

        report = operation_waveform_shape_report(
            explanation, raw_file=raw_file, waveform_json=waveform_json,
        )
        return json.dumps(report, ensure_ascii=False, indent=2, default=_json_default)
    try:
        data = json.loads(waveform_json)
        axis = data["frequency"]
        traces = {name.casefold(): values for name, values in data["traces"].items()}
        values = traces[trace.casefold()]
        if not isinstance(axis, list) or not isinstance(values, list):
            raise ValueError("frequency and output trace must be arrays")
        if len(axis) != len(values) or len(axis) < 8:
            raise ValueError("frequency and trace must have the same length and at least eight points")
        if not all(type(value) in (int, float) and math.isfinite(value)
                   for value in [*axis, *values]):
            raise ValueError("frequency and magnitude samples must be finite numbers")
        if axis[0] <= 0 or any(a >= b for a, b in zip(axis, axis[1:])):
            raise ValueError("frequency must be positive and strictly increasing")
        if any(value < 0 for value in values):
            raise ValueError("output magnitude samples must be nonnegative")
        band = max(2, int(0.15 * len(values)))
        low = median(values[:band])
        high = median(values[-band:])
        if max(low, high) <= 1e-18:
            raise ValueError("output magnitude is too small in both bands")
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError) as exc:
        check = {"name": "ac_shape", "ok": False, "reason": str(exc)}
    else:
        ratio = high / max(low, 1e-18)
        highpass = topology == "rc_highpass"
        check = {
            "name": "highpass_rise" if highpass else "lowpass_or_compensation_rolloff",
            "ok": ratio >= 1.25 if highpass else ratio <= 0.8,
            "trace": trace,
            "low_band_median": low,
            "high_band_median": high,
            "high_to_low_ratio": ratio,
        }
    return json.dumps({
        "ok": check["ok"],
        "recognized_topology": topology,
        "primary_output_node": output,
        "input_node": explanation["input_node"],
        "source": "waveform_json",
        "checks": [check],
        "failed_checks": [] if check["ok"] else [check],
        "expected_waveform_signatures": explanation["expected_waveform_signatures"],
    }, ensure_ascii=False, indent=2)
