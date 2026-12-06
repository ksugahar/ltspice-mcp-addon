"""Read a schemdraw script's circuit from what it draws, not from what it hides.

``netlist_to_schemdraw`` also writes the netlist into the drawing as hidden
text, so that ``schemdraw_to_netlist`` gets it back exactly. That says
nothing about the picture. This reader runs the script and joins only the
visible geometry: each part's terminals, wire ends, wires passing through a
point, ground symbols. Parts are known by their class and by the first line
of their label (the part name).
"""
from __future__ import annotations

import os
import re
from typing import Dict, List, Tuple

Point = Tuple[float, float]


def _terminals(element) -> List[str]:
    """The anchors that stand for the netlist pins, in netlist order."""
    import schemdraw.elements as elm

    anchors = element.absanchors
    if isinstance(element, (elm.SourceV, elm.SourceSin, elm.SourcePulse, elm.SourceSquare)):
        return ['end', 'start']  # + is drawn at the end
    if isinstance(element, (elm.BjtNpn, elm.BjtPnp)):
        return ['collector', 'base', 'emitter']
    if isinstance(element, (elm.NFet, elm.PFet)):
        return ['drain', 'gate', 'source']
    if isinstance(element, elm.Ic) or type(element).__name__ == 'PinBox':
        pins = sorted((k for k in anchors if re.fullmatch(r'\d+', k)), key=int)
        return pins
    if isinstance(element, (elm.Resistor, elm.Capacitor, elm.Inductor2, elm.Inductor,
                            elm.Diode, elm.SourceI)):
        return ['start', 'end']
    raise ValueError(f'no terminals known for {type(element).__name__}')


def visible_netlist(script: str, netlist: str, workdir: str) -> str:
    """The netlist the picture shows, with the original lines' values."""
    import schemdraw
    import schemdraw.elements as elm

    here = os.getcwd()
    os.chdir(workdir)
    try:
        space: Dict[str, object] = {}
        exec(compile(script, 'schemdraw_script', 'exec'), space)
    finally:
        os.chdir(here)
    drawing = next(v for v in space.values() if isinstance(v, schemdraw.Drawing))

    def key(p) -> Point:
        return (round(float(p[0]), 3), round(float(p[1]), 3))

    parent: Dict[Point, Point] = {}

    def find(p: Point) -> Point:
        parent.setdefault(p, p)
        while parent[p] != p:
            parent[p] = parent[parent[p]]
            p = parent[p]
        return p

    def join(a: Point, b: Point) -> None:
        parent[find(a)] = find(b)

    lines: List[Tuple[Point, Point]] = []
    grounds: List[Point] = []
    parts: List[Tuple[str, List[Point]]] = []
    for e in drawing.elements:
        if isinstance(e, (elm.Annotate, elm.Label, elm.Dot)):
            continue
        if isinstance(e, elm.Ground):
            grounds.append(key(e.absanchors['start']))
            find(grounds[-1])
            continue
        if type(e) is elm.Line:
            a, b = key(e.absanchors['start']), key(e.absanchors['end'])
            join(a, b)
            lines.append((a, b))
            continue
        label = e._userlabels[0].label if e._userlabels else ''
        name = str(label).split('\n')[0].split()[0] if label else ''
        pins = [key(e.absanchors[a]) for a in _terminals(e)]
        for p in pins:
            find(p)
        parts.append((name, pins))
    # A point on the middle of a wire is on that wire.
    for a, b in lines:
        for p in list(parent):
            if (min(a[0], b[0]) <= p[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= p[1] <= max(a[1], b[1])
                    and (a[0] == b[0] == p[0] or a[1] == b[1] == p[1])):
                join(p, a)
    ground = {find(g) for g in grounds}
    names: Dict[Point, str] = {}

    def net(p: Point) -> str:
        root = find(p)
        if root in ground:
            return '0'
        return names.setdefault(root, f'v{len(names) + 1}')

    # Top-level parts by name; dot lines and whole subcircuits kept as they are.
    original: Dict[str, List[str]] = {}
    kept: List[str] = []
    inside = False
    for line in netlist.splitlines():
        words = line.split()
        if not words or words[0].startswith('*'):
            continue
        head = words[0].lower()
        if head == '.subckt':
            inside = True
        if inside or head.startswith('.'):
            kept.append(line)
        elif words[0][0].isalpha():
            original.setdefault(words[0].upper(), words)
        if head == '.ends':
            inside = False
    out = []
    for name, pins in parts:
        words = original[name.upper()]
        out.append(' '.join([words[0], *[net(p) for p in pins], *words[1 + len(pins):]]))
    missing = set(original) - {name.upper() for name, _pins in parts}
    if missing:
        raise ValueError(f'not drawn: {sorted(missing)}')
    return '\n'.join(out + kept) + '\n'
