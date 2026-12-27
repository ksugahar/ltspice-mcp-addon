"""schemdraw code for a sheet that sheet_layout drew.

The parts stand where the LTspice sheet puts them: the same places, turns
and wires, so the picture shows the same circuit as the ``.asc``. Stock
symbols become schemdraw parts; any other symbol becomes a box whose pins
are numbered in netlist order and stand where the sheet's pins are.
Nothing here imports schemdraw: the code is text, run by whoever draws it.
"""
from __future__ import annotations

import math
import re
from typing import Collection, Dict, List, Mapping, Sequence, Tuple

from . import sheet_layout as sl

# LTspice units per schemdraw unit, and the y axis turned upwards.
_SCALE = 1 / 32

_TWO_PIN = {
    'res': 'Resistor', 'cap': 'Capacitor', 'polcap': 'Capacitor',
    'ind': 'Inductor2', 'ind2': 'Inductor2',
    'diode': 'Diode', 'schottky': 'Schottky', 'zener': 'Zener',
    'current': 'SourceI', 'bi': 'SourceI',
    'voltage': 'SourceV', 'bv': 'SourceV',
}
# Three-pin parts: the schemdraw class and its anchors in netlist order.
_THREE_PIN = {
    'npn': ('BjtNpn', ('collector', 'base', 'emitter')),
    'pnp': ('BjtPnp', ('collector', 'base', 'emitter')),
    'nmos': ('NFet', ('drain', 'gate', 'source')),
    'pmos': ('PFet', ('drain', 'gate', 'source')),
}
_WAVE = {'SINE': 'SourceSin', 'SIN': 'SourceSin', 'PULSE': 'SourcePulse'}


def _point(x: float, y: float) -> Tuple[float, float]:
    return (round(x * _SCALE, 4), round(-y * _SCALE, 4))


def _text(text: str) -> str:
    # A bare $ starts matplotlib's math text.
    return repr(text.replace('$', r'\$'))


def _labels(part: sl.Part, at: sl.Placed, loc: str, origin: Tuple[float, float],
            theta: float = 0.0, mirrored: bool = False) -> str:
    """The name and the value where the LTspice sheet writes them.

    schemdraw sets a label at ``loc`` plus ``ofst`` turned with the part
    (and its x flipped, with the alignment, when the part is reversed); the
    sheet's place is turned back into that frame here. The name comes
    first: readers take a part's name from its first label."""
    out = []
    c, s = math.cos(math.radians(theta)), math.sin(math.radians(theta))
    for number, text, x, y in sorted(sl._texts(part, at.turn)):
        right = number == 3 and sl.value_on_left(part, at.turn)
        if right:
            # Set by its right end: it ends at the part in any font.
            x += sl.text_width(text)
        tx, ty = _point(at.x + x, at.y + y)
        dx, dy = tx - origin[0], ty - origin[1]
        dx, dy = c * dx + s * dy, -s * dx + c * dy
        halign = 'right' if right else 'left'
        if mirrored:
            dx, halign = -dx, 'left' if right else 'right'
        out.append(f'.label({_text(text)}, loc={loc!r}, ofst=({round(dx, 4)}, {round(dy, 4)}),'
                   f" halign={halign!r}, valign='center')")
    return ''.join(out)


def body(kinds: Sequence[str], parts: Sequence[sl.Part], sheet: sl.Drawing,
         numbers: Mapping[str, Sequence[int]] = {}, coupled: Collection[str] = (),
         notes: Sequence[str] = ()) -> List[str]:
    """The drawing's lines, indented for the ``with schemdraw.Drawing`` block.

    ``kinds`` names each part's LTspice symbol (``res``, ``npn``, ...).
    ``numbers`` gives the pin numbers of a part (by name in lower case) with
    unused pins, ``coupled`` the windings that get a dot at their first pin,
    ``notes`` what the wires cannot show, written below the circuit."""
    out = ['    d.config(fontsize=11)']
    boxes = 0
    ends: Dict[Tuple[int, int], int] = {}

    def touch(p: Tuple[int, int]) -> None:
        ends[p] = ends.get(p, 0) + 1

    for k, (kind, part, at) in enumerate(zip(kinds, parts, sheet.parts)):
        pins = [(at.x + sl._turned(p, at.turn)[0], at.y + sl._turned(p, at.turn)[1])
                for p in part.shape.pins]
        for p in pins:
            touch(p)
        if kind in _TWO_PIN and len(pins) == 2:
            cls = _TWO_PIN[kind]
            first, second = pins
            if cls == 'SourceV':
                wave = re.match(r'\s*([A-Za-z]+)\s*\(', part.value)
                cls = _WAVE.get(wave.group(1).upper(), cls) if wave else cls
                # schemdraw draws + at the end: the netlist's first pin.
                first, second = second, first
            polar = '(polar=True)' if kind == 'polcap' else '()'
            a, b = _point(*first), _point(*second)
            theta = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
            middle = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
            # schemdraw marks no polarity on a waveform source: a + beside
            # the lead of its + pin, outside the circle (after the name, which
            # readers take from the first label).
            plus = (".label('+', loc='center', ofst=(0.75, 0.3), halign='center', valign='center', fontsize=14)"
                    if cls in _WAVE.values() else '')
            out.append(f'    elm.{cls}{polar}.endpoints({a}, {b})'
                       + _labels(part, at, 'center', middle, theta) + plus)
            if part.name.casefold() in coupled:
                out[-1] += (".label('\u2022', loc='center', ofst=(-0.75, 0.3),"
                            " halign='center', valign='center', fontsize=14)")
        elif kind in _THREE_PIN and len(pins) == 3 and at.turn in ('R0', 'M0'):
            cls, anchors = _THREE_PIN[kind]
            var = f'p{k}'
            flip = '.reverse()' if at.turn == 'M0' else ''
            middle = anchors[1]
            out.append(f'    {var} = elm.{cls}().theta(0){flip}.anchor({middle!r})'
                       f'.at({_point(*pins[1])})'
                       + _labels(part, at, middle, _point(*pins[1]), mirrored=bool(flip)))
            for anchor, pin in ((anchors[0], pins[0]), (anchors[2], pins[2])):
                out.append(f'    elm.Line().at({var}.{anchor}).to({_point(*pin)})')
        else:
            if not boxes:
                out[1:1] = _PIN_BOX
            boxes += 1
            out += _box(k, part, at, pins, numbers.get(part.name.casefold()))
    for a, b, c, e in sheet.wires:
        out.append(f'    elm.Line().at({_point(a, b)}).to({_point(c, e)})')
        touch((a, b))
        touch((c, e))
    # A wire ending on the middle of another meets it there.
    for a, b, c, e in sheet.wires:
        for p in ends:
            if (a == c == p[0] and min(b, e) < p[1] < max(b, e)) or \
               (b == e == p[1] and min(a, c) < p[0] < max(a, c)):
                ends[p] += 2
    for p, count in sorted(ends.items()):
        if count >= 3:
            out.append(f'    elm.Dot().at({_point(*p)})')
    for x, y, name in sheet.flags:
        if name == '0':
            out.append(f'    elm.Ground().at({_point(x, y)})')
        else:
            out.append(f'    elm.Label().theta(0).at({_point(x, y)}).label({_text(name)},'
                       " loc='center', ofst=(0.1, 0.05), halign='left', valign='bottom')")
    if notes:
        left, _top, _right, bottom = sheet.bounds
        out.append(f'    elm.Label().theta(0).at({_point(left, bottom + 32)})'
                   f".label({_text(chr(10).join(['Not drawn:', *('- ' + n for n in notes)]))},"
                   " loc='center', ofst=(0, 0), halign='left', valign='top')")
    return out


# Defined in the script before the first box: a part drawn as a box, its
# pins numbered in netlist order and standing where the sheet puts them.
_PIN_BOX = [
    '    from schemdraw.segments import Segment, SegmentText',
    '',
    '    class PinBox(elm.Element):',
    '        """A part drawn as a box; pin n is anchor str(n)."""',
    '        def __init__(self, corners, pins, **kwargs):',
    '            super().__init__(**kwargs)',
    '            (x0, y0), (x1, y1) = corners',
    '            self.segments.append(Segment([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]))',
    '            for n, pin, edge, mark in pins:',
    '                if pin != edge:',
    '                    self.segments.append(Segment([edge, pin]))',
    '                self.segments.append(SegmentText(mark, str(n), fontsize=11))',
    '                self.anchors[str(n)] = pin',
    '',
]


def _box(k: int, part: sl.Part, at: sl.Placed, pins: Sequence[Tuple[int, int]],
         numbers: Sequence[int] = None) -> List[str]:
    """A box over the symbol's body, a lead from its edge to each pin."""
    x0, y0, x1, y1 = sl._moved(sl._turned_box(part.shape.box, at.turn), at.x, at.y)
    x0, y0 = min([x0] + [p[0] for p in pins]), min([y0] + [p[1] for p in pins])
    x1, y1 = max([x1] + [p[0] for p in pins]), max([y1] + [p[1] for p in pins])
    if x1 - x0 < 32:
        x0, x1 = x0 - 16, x1 + 16
    if y1 - y0 < 32:
        y0, y1 = y0 - 8, y1 + 16  # the name stands close above
    leads = []
    numbers = numbers or range(1, len(pins) + 1)
    for n, (x, y) in zip(numbers, pins):
        # The nearest edge; the pin's number just inside it.
        gaps = [(x - x0, (x0, y), (14, 0)), (x1 - x, (x1, y), (-14, 0)),
                (y - y0, (x, y0), (0, 14)), (y1 - y, (x, y1), (0, -14))]
        _gap, edge, (dx, dy) = min(gaps, key=lambda g: abs(g[0]))
        edge = (min(max(edge[0], x0), x1), min(max(edge[1], y0), y1))
        mark = (edge[0] + dx, edge[1] + dy)
        leads.append(f'({n}, {_point(x, y)}, {_point(*edge)}, {_point(*mark)})')
    return [f'    PinBox(({_point(x0, y0)}, {_point(x1, y1)}), [{", ".join(leads)}])'
            f'.theta(0).at((0, 0))' + _labels(part, at, str(numbers[0]), _point(*pins[0]))]
