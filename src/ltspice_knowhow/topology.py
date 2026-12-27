"""Pin-aware connectivity comparison for SPICE netlists."""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from time import monotonic
from typing import Dict, List, Tuple

from ._shared import plain_warnings
from .parser.asc_parser import _decode_directive
from .parser.netlist_to_asc import AscGenerator, NetlistParser, ComponentType, Component, directive_keyword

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


def _spice_words(line):
    """Split on whitespace outside quoted SPICE arguments."""
    return re.findall(r"""(?:[^\s"']|"[^"]*"|'[^']*')+""", line)


def _graph(netlist: str):
    netlist = plain_warnings(netlist)
    parser = NetlistParser().parse_string(netlist)
    models = AscGenerator._local_model_types(parser)
    devices = []
    unsupported = [line for _, line in parser.unparsed_lines if line[:1].upper() != 'W']
    if parser.discarded_device_title:
        unsupported.append('ambiguous title')
    unsupported.extend(line.strip() for line in netlist.splitlines()
                       if line.lstrip().startswith('* WARNING:')
                       and 'one net carries several labels' not in line)
    # An included file can name any net and any device of this deck.
    # (.lib takes only models and subcircuits from a file.)
    include = any(directive_keyword(d.text) in {'.inc', '.include'} for d in parser.directives)
    definitions = []
    for comp in parser.components:
        kind = comp.name[0].upper()
        controller = comp.value.split()[0] if kind in 'FH' and comp.value else ''
        payload = ' '.join(comp.raw_line.split()[3:])
        if ((kind in 'EG' and not comp.node_ctrl) or kind == 'B'
                or re.search(r'\b[vi]\s*\(', payload, re.I)
                or (kind in 'RCL' and re.match(r'(?:r|c|l|q|flux)\s*=', payload, re.I))):
            unsupported.append(comp.name)
        pins = component_pins(comp)
        words = _spice_words(comp.raw_line)
        if kind == 'Q' and len(words) >= 6:
            fifth, sixth = words[4:6]
            model_types = {'npn', 'pnp', 'lateralnpn', 'lateralpnp'}
            fifth_is_model = models.get(fifth.casefold(), '') in model_types
            sixth_is_model = models.get(sixth.casefold(), '') in model_types
            numeric_area = re.fullmatch(
                r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+|meg|mil|[tgkmunpf])?',
                sixth, re.I,
            )
            area_or_option = (sixth.casefold() == 'off' or '=' in sixth
                              or (fifth_is_model and numeric_area))
            if sixth_is_model and not fifth_is_model:
                pins = pins[:3] + [fifth]
            elif area_or_option and not sixth_is_model:
                pins = pins[:3]
            else:
                unsupported.append(f'{comp.name}: ambiguous BJT model or substrate')
        if kind == 'Q' and len(pins) == 3:
            pins.append('0')
        if kind == 'Q':  # LTspice writes the substrate node as [node]
            pins[3] = re.sub(r'^\[(.*)\]$', r'\1', pins[3])
        if kind == 'J' and len(words) >= 6:
            fifth, sixth = words[4:6]
            if fifth.casefold() in models or sixth.casefold() == 'off' or '=' in sixth:
                pins = pins[:3]
            elif sixth.casefold() in models:
                pins = pins[:3] + [fifth]
            else:
                unsupported.append(comp.name)
        if kind == 'M':
            if len(words) >= 5 and models.get(words[4].casefold(), '').startswith('vdmos'):
                if len(words) >= 6 and models.get(words[5].casefold()) in {'nmos', 'pmos'}:
                    unsupported.append(f'{comp.name}: ambiguous MOSFET model or bulk node')
                pins = pins[:3]
            elif (len(words) >= 6 and models.get(words[5].casefold(), '').startswith('vdmos')
                  and words[4].casefold() not in models
                  and words[3].casefold() == words[4].casefold()):
                pins = pins[:3]  # LTspice writes the source as the bulk
            elif len(words) < 6 or '=' in words[5] or words[5].casefold() == 'off':
                unsupported.append(comp.name)
        # A different model or override may change the wiring inside an X call.
        role = kind
        if kind == 'X':
            tail = comp.raw_line.split(maxsplit=1 + len(pins))[-1]
            segments = re.split(r"""("[^"]*"|'[^']*')""", tail)
            for i in range(0, len(segments), 2):
                segments[i] = re.sub(r'\s*=\s*', '=', segments[i]).casefold()
            role = (kind, tuple(_spice_words(''.join(segments))))
        devices.append((comp.name, role, pins, controller,
                        comp.comp_type in _SYMMETRIC_TYPES))
    for directive in parser.directives:
        words = directive.text.split()
        if not words:
            continue
        name = words[0]
        kind = name[0].upper()
        if kind == 'W' and len(words) >= 5:
            devices.append((name, kind, words[1:3], words[3], False))
        elif kind == 'K' and len(words) >= 4:
            unsupported.append(name)
        elif kind == 'A' and len(words) >= 10:
            devices.append((name, kind, words[1:9], '', False))
        elif directive_keyword(directive.text) in {'.inc', '.include', '.lib'}:
            definitions.append(('external library', directive.text))
        elif directive_keyword(directive.text) == '.subckt':
            if any(directive_keyword(line) == '.if' for line in _decode_directive(directive.text).splitlines()):
                unsupported.append(f'{directive.text.split()[1]}: unresolved nested condition')
            for line in _decode_directive(directive.text).splitlines()[1:]:
                if re.match(r'^Q\S*\s', line, re.I) and len(_spice_words(line)) == 5:
                    unsupported.append(f'{_spice_words(line)[0]}: implicit BJT substrate in subcircuit')
            definitions.append(tuple(tuple(_spice_words(line)) for line in _decode_directive(directive.text).splitlines()
                                     if line and not line.startswith('*')))
        elif (not name.startswith('.') or directive_keyword(directive.text) in {'.if', '.global', '.connect', '.alias'}
              or directive.scoped):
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
        index = vertex(('device', kind, name.casefold() if include else ''))
        key = name.casefold()
        if key in names:
            unsupported.append(name)
        names[key] = index
        for position, pin in enumerate(pins):
            net = '0' if _is_ground(pin) else pin.casefold()
            if net not in nodes:
                # A global net is also reached from inside subcircuits.
                fixed = include or net.startswith('$g_')
                nodes[net] = vertex(('net', net == '0', net if fixed else ''))
            # A file can couple windings or read a current, which have a direction.
            edge(index, nodes[net],
                 'pin' if symmetric and not include else f'pin:{position}')
            pin_count += 1

    for name, _, _, controller, _ in devices:
        if controller:
            target = names.get(controller.casefold())
            if target is None:
                unsupported.append(name)
            else:
                link = vertex(('control',))
                edge(names[name.casefold()], link, 'controlled')
                edge(target, link, 'controller')

    adjacency = [{n: tuple(sorted(roles)) for n, roles in edges.items()}
                 for edges in adjacency]
    return colors, adjacency, len(devices), pin_count, unsupported, definitions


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


def _component_sizes(adjacency):
    unseen = set(range(len(adjacency)))
    sizes = []
    while unseen:
        stack = [unseen.pop()]
        size = 0
        while stack:
            at = stack.pop()
            size += 1
            neighbors = unseen.intersection(adjacency[at])
            unseen.difference_update(neighbors)
            stack.extend(neighbors)
        sizes.append(size)
    return sorted(sizes)


NET_NAMES = ("Net names matter here ($G_ net, or .include whose file is not read; "
             "there also device names), and the circuits do not match name by name")


def topology_equivalent(netlist_a: str, netlist_b: str) -> Tuple[bool, dict]:
    """Decide pin-aware isomorphism within a bounded search."""
    deadline = monotonic() + 2
    ca, a, na, pa, ua, da = _graph(netlist_a)
    cb, b, nb, pb, ub, db = _graph(netlist_b)
    info = {"components_a": na, "components_b": nb,
            "pin_incidences_a": pa, "pin_incidences_b": pb}
    if da != db:
        info["reason"] = "Subcircuit definitions or external library directives differ"
        return False, info
    if ua or ub:
        info["reason"] = "Unsupported topology: " + ", ".join(dict.fromkeys(ua + ub))
        return False, info
    if Counter(ca) != Counter(cb):
        if Counter(c[:2] for c in ca) == Counter(c[:2] for c in cb):
            info["reason"] = NET_NAMES
        return False, info
    if any(c[0] in ('net', 'device') and c[2] for c in ca):
        info["reason"] = NET_NAMES  # cleared when the circuits match
    if _component_sizes(a) != _component_sizes(b):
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
        same = match(0)
        if same:
            info.pop("reason", None)
        return same, info
    except TimeoutError:
        info["reason"] = "Exact comparison exceeded the time limit"
        return False, info
