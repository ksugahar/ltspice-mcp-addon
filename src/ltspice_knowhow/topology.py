"""Pin-aware connectivity comparison for SPICE netlists."""
from __future__ import annotations

import hashlib
from collections import Counter, defaultdict
from time import monotonic
from typing import Dict, List, Tuple

from .parser.netlist_to_asc import AscGenerator, NetlistParser, ComponentType, Component

# Element classes whose two terminals are electrically interchangeable.
# A flipped resistor/capacitor/inductor is the same circuit, so we treat
# their pins as an unordered set during refinement.
_SYMMETRIC_TYPES = {
    ComponentType.RESISTOR,
    ComponentType.CAPACITOR,
    ComponentType.INDUCTOR,
}


def _is_ground(node: str) -> bool:
    return node == "0" or node.lower() == "gnd"


def _stable_hash(obj) -> str:
    """Process-independent short hash (builtin hash() is salted per run)."""
    return hashlib.sha1(repr(obj).encode("utf-8")).hexdigest()[:16]


def component_pins(comp: Component) -> List[str]:
    """Ordered pin -> node list for one parsed :class:`Component`.

    Mirrors the field layout the parser fills: positive, negative, then
    the optional control / output terminals, then any extra subcircuit
    pins.  Blank fields (unused terminals) are dropped.
    """
    if comp.comp_type in (ComponentType.BJT, ComponentType.MOSFET, ComponentType.JFET):
        return [comp.node_pos, comp.node_ctrl, comp.node_neg, *comp.extra_nodes]
    nodes = [comp.node_pos, comp.node_neg]
    for n in (comp.node_ctrl, comp.node_ctrl2, comp.node_out):
        if n:
            nodes.append(n)
    nodes.extend(comp.extra_nodes)
    return [n for n in nodes if n]


def _graph(netlist: str):
    parser = NetlistParser().parse_string(netlist)
    models = AscGenerator._local_model_types(parser)
    devices = []
    unsupported = []
    for comp in parser.components:
        kind = comp.raw_line[0].upper() if comp.raw_line else comp.name[0].upper()
        controller = comp.value.split()[0] if kind in 'FH' and comp.value else ''
        if (kind in 'EG' and not comp.node_ctrl) or kind == 'B':
            # Expressions can contain node and device references whose roles
            # cannot be inferred from the output terminals.
            unsupported.append(comp.name)
        pins = component_pins(comp)
        words = comp.raw_line.split()
        if kind in 'QJ' and len(words) >= 6 and not comp.extra_nodes:
            candidate = words[5]
            if candidate.casefold() in models and words[4].casefold() not in models:
                pins.append(words[4])
            elif (words[4].casefold() not in models and candidate[0].isalpha()
                  and candidate.casefold() != 'off' and '=' not in candidate):
                unsupported.append(comp.name)
        if kind == 'M' and len(words) == 5:
            if models.get(words[4].casefold(), '').startswith('vdmos'):
                pins = pins[:3]
            elif not comp.symbol_hint:
                unsupported.append(comp.name)
        devices.append((comp.name, kind, pins, controller,
                        comp.comp_type in _SYMMETRIC_TYPES))
    for directive in parser.directives:
        words = directive.text.split()
        if not words:
            continue
        name = words[0]
        kind = name[0].upper()
        if kind == 'W' and len(words) >= 5:
            devices.append((name, kind, words[1:3], words[3], False))
        elif kind == 'A' and len(words) >= 10:
            devices.append((name, kind, words[1:9], '', False))
        elif not name.startswith('.') or name.lower() == '.if':
            unsupported.append(name)

    colors = []
    adjacency = []

    def vertex(color):
        colors.append(color)
        adjacency.append(defaultdict(list))
        return len(colors) - 1

    def edge(a, b, role):
        adjacency[a][b].append(role)
        adjacency[b][a].append(role)

    nodes = {}
    names = {}
    pin_count = 0
    for name, kind, pins, _, symmetric in devices:
        index = vertex(('device', kind))
        key = name.casefold()
        if key in names:
            unsupported.append(name)
        names[key] = index
        for position, pin in enumerate(pins):
            net = '0' if _is_ground(pin) else pin.casefold()
            if net not in nodes:
                nodes[net] = vertex(('net', net == '0'))
            edge(index, nodes[net], 'pin' if symmetric else f'pin:{position}')
            pin_count += 1

    for index, (name, _, _, controller, _) in enumerate(devices):
        if controller:
            target = names.get(controller.casefold())
            if target is None:
                unsupported.append(name)
            else:
                link = vertex(('control',))
                edge(index, link, 'controlled')
                edge(target, link, 'controller')

    adjacency = [{n: tuple(sorted(roles)) for n, roles in edges.items()}
                 for edges in adjacency]
    return colors, adjacency, len(devices), pin_count, unsupported


def _refine(colors, adjacency, rounds):
    colors = [_stable_hash(color) for color in colors]
    for _ in range(rounds):
        colors = [_stable_hash((color, sorted((roles, colors[n])
                                              for n, roles in edges.items())))
                  for color, edges in zip(colors, adjacency)]
    return colors


def topology_signature(netlist: str, rounds: int = 8) -> str:
    """Return an invariant connectivity hash for quick rejection."""
    colors, adjacency, *_ = _graph(netlist)
    return _stable_hash(sorted(_refine(colors, adjacency, rounds)))


def topology_equivalent(netlist_a: str, netlist_b: str) -> Tuple[bool, dict]:
    """Decide pin-aware isomorphism within a bounded search."""
    deadline = monotonic() + 2
    ca, a, na, pa, ua = _graph(netlist_a)
    cb, b, nb, pb, ub = _graph(netlist_b)
    info = {"components_a": na, "components_b": nb,
            "pin_incidences_a": pa, "pin_incidences_b": pb}
    if ua or ub:
        info["reason"] = "Unsupported topology: " + ", ".join(dict.fromkeys(ua + ub))
        return False, info
    if Counter(ca) != Counter(cb):
        return False, info
    if len(a) >= 850:
        info["reason"] = "Exact comparison exceeded the vertex limit"
        return False, info
    ra, rb = _refine(ca, a, 8), _refine(cb, b, 8)
    if Counter(ra) != Counter(rb):
        return False, info

    groups = defaultdict(list)
    for index, color in enumerate(rb):
        groups[color].append(index)
    order = sorted(range(len(a)), key=lambda index: (len(groups[ra[index]]), -len(a[index])))
    mapping = {}
    used = set()

    def match(depth):
        if monotonic() > deadline:
            raise TimeoutError
        if depth == len(order):
            return True
        i = order[depth]
        for j in groups[ra[i]]:
            if j in used or ca[i] != cb[j] or len(a[i]) != len(b[j]):
                continue
            if any(a[i].get(k) != b[j].get(v) for k, v in mapping.items()):
                continue
            mapping[i] = j
            used.add(j)
            if match(depth + 1):
                return True
            del mapping[i]
            used.remove(j)
        return False

    try:
        return match(0), info
    except TimeoutError:
        info["reason"] = "Exact comparison exceeded the time limit"
        return False, info
