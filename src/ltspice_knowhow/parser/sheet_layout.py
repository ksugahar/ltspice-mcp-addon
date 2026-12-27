"""Place, wire and letter the parts of a schematic sheet.

``draw_sheet`` takes parts whose symbol, nodes and text are known and returns
where each part stands, the wires, the flags and the text windows. It works in
three steps: parts go onto a coarse grid by simulated annealing, in columns
that follow the signal from the sources (``signal_layers``), each net is
routed on LTspice's 16-unit grid, and each net gets one name label where
nothing else is drawn. It uses no random state but its own seeds, so one input
always gives one drawing.

A result is returned only when its wires, read back as LTspice joins them, give
exactly the nodes asked for.
"""
from __future__ import annotations

import copy
import heapq
import re
import math
import random
from collections import deque
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple

Point = Tuple[int, int]
Box = Tuple[int, int, int, int]

_SPLIT_PENALTY = 1_000_000

GRID = 16
# Rows keep this much less room between them than columns do.
ROW_TIGHTER = 32
TEXT_HEIGHT = 28
# A value wider than this is written below its part, not beside it.
LONG_VALUE = 160
# Sheets up to this many parts are drawn in bands, grounded parts at the foot.
BANDED_PARTS = 20
# A crossing is worth this many grid steps of wire: a plain crossing reads
# better than a long way round it.
CROSSING_STEPS = 40
# Sheets up to this many parts try swapping parts of a row after routing.
SWAP_PARTS = 10
# Sheets up to this many parts that still cross are mended by moving the
# parts on the crossing nets, wiring at most REPAIR_WIRINGS times.
REPAIR_PARTS = 14
REPAIR_WIRINGS = 20
# How many layouts are tried, and how long each is annealed: steps for each part.
SEEDS = 6
ANNEAL_STEPS = 600
# The least room a tightened layout keeps between rows and columns.
MIN_GAP = 16
_ASCENT = 18

_TURN = {
    'R0': lambda x, y: (x, y),
    'R90': lambda x, y: (-y, x),
    'R180': lambda x, y: (-x, -y),
    'R270': lambda x, y: (y, -x),
    'M0': lambda x, y: (-x, y),
}
_BACK = {'R0': 'R0', 'R90': 'R270', 'R180': 'R180', 'R270': 'R90', 'M0': 'M0'}
# The justification that makes upright text start, or end, at its point.
_STARTS = {'R0': 'Left', 'R90': 'VLeft', 'R180': 'Right', 'R270': 'VRight', 'M0': 'Right'}
_MIRROR_TURN = {'R0': 'M0', 'M0': 'R0', 'R90': 'R270', 'R270': 'R90', 'R180': 'R0'}

_TWO = ('R0', 'R90', 'R180', 'R270')
_SIDED = ('R0', 'M0')


@dataclass(frozen=True)
class Shape:
    """A symbol at R0: its pins in netlist order, the side each faces, the box
    it draws in, and the placements the layout may use."""

    pins: Tuple[Point, ...]
    faces: str
    box: Box
    turns: Tuple[str, ...] = _TWO
    # Points no wire may stand on: pins the part leaves open.
    closed: Tuple[Point, ...] = ()


_RES = Shape(((16, 16), (16, 96)), 'UD', (0, 16, 32, 96))
_CAP = Shape(((16, 0), (16, 64)), 'UD', (0, 0, 32, 64))
_VOLT = Shape(((0, 16), (0, 96)), 'UD', (-32, 16, 32, 96))
_CURR = Shape(((0, 0), (0, 80)), 'UD', (-32, 0, 32, 80))
_BJT = Shape(((64, 0), (0, 48), (64, 96)), 'ULD', (0, 0, 64, 96), _SIDED)
_MOS = Shape(((48, 0), (0, 80), (48, 96)), 'ULD', (0, 0, 48, 96), _SIDED)
_MOS4 = Shape(((48, 0), (0, 80), (48, 96), (48, 48)), 'ULDR', (0, 0, 48, 96), _SIDED)
_JFET = Shape(((48, 0), (0, 64), (48, 96)), 'ULD', (0, 0, 48, 96), _SIDED)
_LINE = Shape(
    ((-48, -16), (-48, 16), (48, -16), (48, 16)), 'LLRR', (-48, -16, 48, 16), ('R0',)
)
_CTRL = (-48, 16, 32, 96)
_UOPAMP = Shape(
    ((-32, 16), (-32, -16), (0, -32), (0, 32), (32, 0)), 'LLUDR', (-32, -32, 32, 32), ('R0',)
)
_LTOPAMP = Shape(
    ((-32, 80), (-32, 48), (0, 32), (0, 96), (32, 64)), 'LLUDR', (-32, 32, 32, 96), ('R0',)
)

SHAPES: Dict[str, Shape] = {
    'res': _RES, 'ind': _RES, 'ind2': _RES,
    'cap': _CAP, 'polcap': _CAP,
    'diode': _CAP, 'schottky': _CAP, 'zener': _CAP,
    'voltage': _VOLT, 'h': _VOLT, 'bv': _VOLT,
    'current': _CURR, 'f': _CURR, 'bi': _CURR,
    'npn': _BJT, 'pnp': _BJT, 'nmos': _MOS, 'pmos': _MOS, 'njf': _JFET, 'pjf': _JFET,
    'e': Shape(((0, 16), (0, 96), (-48, 32), (-48, 80)), 'UDLL', _CTRL, _SIDED),
    'g': Shape(((0, 96), (0, 16), (-48, 32), (-48, 80)), 'DULL', _CTRL, _SIDED),
    'sw': Shape(((0, 16), (0, 96), (-48, 80), (-48, 32)), 'UDLL', _CTRL, _SIDED),
    'tline': _LINE, 'ltline': _LINE, 'nmos4': _MOS4, 'pmos4': _MOS4,
    'opamp': Shape(((-32, 48), (-32, 80), (32, 64)), 'LLR', (-32, 32, 32, 96), ('R0',)),
    'universalopamp2': _UOPAMP, 'lt1001': _LTOPAMP,
}

_STEP = {'U': (0, -1), 'D': (0, 1), 'L': (-1, 0), 'R': (1, 0)}
# The router's four ways, each beside its opposite (way ^ 1), and none yet.
_GRID_STEPS = [(dx * GRID, dy * GRID) for dx, dy in _STEP.values()]
_NO_WAY = 4


@dataclass(frozen=True)
class Part:
    """One part to draw. ``nodes`` follow the shape's pins; ground is ``0``."""

    shape: Shape
    nodes: Tuple[str, ...]
    name: str
    value: str
    source: bool = False


@dataclass
class Placed:
    x: int = 0
    y: int = 0
    turn: str = 'R0'
    windows: List[str] = field(default_factory=list)


@dataclass
class Drawing:
    parts: List[Placed]
    wires: List[Tuple[int, int, int, int]]
    flags: List[Tuple[int, int, str]]
    bounds: Box
    labelled: int = 0
    crossings: int = 0


def text_width(text: str) -> int:
    """A little more than the widest LTspice draws ``text`` at its usual size."""
    wide = sum(1 for c in text if c in 'WM%@mw')
    thin = sum(1 for c in text if c in " .,:;'!|iljI()[]{}f")
    return 27 * wide + 11 * thin + 18 * (len(text) - wide - thin)


def _turned(point: Point, turn: str) -> Point:
    return _TURN[turn](*point)


def _turned_box(box: Box, turn: str) -> Box:
    (ax, ay), (bx, by) = _turned(box[:2], turn), _turned(box[2:], turn)
    return min(ax, bx), min(ay, by), max(ax, bx), max(ay, by)


def _facing(part: Part, pin: int, turn: str) -> Point:
    return _turned(_STEP[part.shape.faces[pin]], turn)


def _join(boxes: Sequence[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes))


def _meet(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _moved(box: Box, x: int, y: int) -> Box:
    return box[0] + x, box[1] + y, box[2] + x, box[3] + y


# --- one part ---------------------------------------------------------------


def _texts(part: Part, turn: str) -> List[Tuple[int, str, int, int]]:
    """``(window, text, start x, middle y)`` for the name and the value, from
    the part's origin."""
    box = _turned_box(part.shape.box, turn)
    flat = all(_facing(part, i, turn)[1] == 0 for i in range(len(part.nodes)))
    out = []
    rows = [(0, part.name), (3, part.value)]
    if flat:
        middle = (box[0] + box[2]) // 2
        # A four-pin part may have grounds beside its corners.
        off = 18 if len(part.nodes) == 2 else 44
        for (number, text), y in zip(rows, (box[1] - off, box[3] + off)):
            if text:
                out.append((number, text, middle - text_width(text) // 2, y))
        return out
    if len(part.nodes) == 5:
        # Beside the output, clear of the supply pins.
        x = box[2] - 8
        for (number, text), y in zip(rows, (box[1] - 16, box[3] + 16)):
            if text:
                out.append((number, text, x, y))
        return out
    if 'R' in part.shape.faces:
        # Above and below, clear of a pin there and of its ground symbol.
        for (number, text), y, side in zip(rows, (box[1] - 18, box[3] + 18), 'UD'):
            if text:
                taken = [_turned(p, turn)[0] for p, face in zip(part.shape.pins, part.shape.faces)
                         if face == side]
                middle = (box[0] + box[2]) // 2
                out.append((number, text,
                            max(taken) + 28 if taken else middle - text_width(text) // 2, y))
        return out
    centre = (box[1] + box[3]) // 2
    if value_on_left(part, turn):
        # A long value goes on the part's left, the name on its right: a
        # source stands on the left of the sheet, where there is room, and
        # the column to its right stays close.
        out.append((3, part.value, box[0] - 10 - text_width(part.value), centre))
        rows = rows[:1]
        centre += 14
    for (number, text), y in zip(rows, (centre - 14, centre + 14)):
        if not text:
            continue
        # A mirrored part has its control pins on the right.
        x = box[0] - 10 - text_width(text) if turn == 'M0' else box[2] + 10
        out.append((number, text, x, y))
    return out


def _text_box(x: int, y: int, text: str) -> Box:
    return x, y - TEXT_HEIGHT // 2, x + text_width(text), y + TEXT_HEIGHT // 2


def value_on_left(part: Part, turn: str) -> bool:
    """Whether the part's value is written on its left, ending at its body:
    a long value of an upright part with no pins on its left or right."""
    flat = all(_facing(part, i, turn)[1] == 0 for i in range(len(part.nodes)))
    return (not flat and len(part.nodes) != 5 and 'R' not in part.shape.faces
            and text_width(part.value) > LONG_VALUE)


def _windows(part: Part, turn: str) -> List[str]:
    out = []
    for number, text, x, y in _texts(part, turn):
        start = _STARTS[turn]
        if number == 3 and value_on_left(part, turn):
            # Set by its right end, so that it ends at the part whatever
            # the font makes of its width.
            x, start = x + text_width(text), _STARTS[_MIRROR_TURN[turn]]
        # Left text is set a line's middle on its point.
        lx, ly = _turned((x, y), _BACK[turn])
        out.append(f'WINDOW {number} {lx} {ly} {start} 2')
    return out


def _anchor(part: Part, turn: str) -> Point:
    """The grid point a part is centred on."""
    box = _turned_box(part.shape.box, turn)
    ends = [_turned(p, turn) for p in part.shape.pins]
    x = ends[0][0] if ends[0][0] == ends[-1][0] else (box[0] + box[2]) // 2
    if len(ends) > 2 and ends[0][0] == ends[1][0]:
        x = ends[0][0]
    y = ends[0][1] if ends[0][1] == ends[-1][1] else (box[1] + box[3]) // 2
    return GRID * round(x / GRID), GRID * round(y / GRID)


def _pieces(part: Part, turn: str) -> List[Box]:
    """What a part draws, from its anchor: first its body with its ground
    triangles and the first step of its wires, then each of its texts."""
    boxes = [_turned_box(part.shape.box, turn)]
    for i, node in enumerate(part.nodes):
        px, py = _turned(part.shape.pins[i], turn)
        dx, dy = _facing(part, i, turn)
        reach = 48 if node == '0' else GRID
        boxes.append((min(px, px + dx * reach), min(py, py + dy * reach),
                      max(px, px + dx * reach), max(py, py + dy * reach)))
    ax, ay = _anchor(part, turn)
    texts = [_text_box(x, y, text) for _n, text, x, y in _texts(part, turn)]
    return [_moved(box, -ax, -ay) for box in [_join(boxes)] + texts]


def _extent(part: Part, turn: str) -> Box:
    """What a part draws, from its anchor, its ground triangles included."""
    return _join(_pieces(part, turn))


# --- placement --------------------------------------------------------------


_SIGNAL = re.compile(r'\b(SINE|SIN|PULSE|PWL|EXP|SFFM|AC)\b', re.I)


def signal_layers(parts: Sequence[Part]) -> Dict[int, int]:
    """How many parts each part stands from a source, along the nets.

    Sources are layer 0. A net that touches a source and four parts or more
    is a supply rail and leads nowhere, or every part would stand next to
    the supply. Ground leads nowhere either. Where a source with a waveform
    (SINE, PULSE, AC, ...) drives the sheet, a steady supply that feeds two
    parts or more is a bias rail, not a start: it has no layer and its net
    leads nowhere. A part no source reaches has no layer."""
    nets: Dict[str, Set[int]] = {}
    for i, part in enumerate(parts):
        for node in set(part.nodes):
            if node != '0':
                nets.setdefault(node, set()).add(i)
    rails = {net for net, members in nets.items()
             if len(members) >= 4 and any(parts[i].source for i in members)}
    # Where a signal source drives the sheet, a supply feeding two parts or
    # more (a bias rail) is not where the signal starts.
    supplies = set()
    if any(part.source and _SIGNAL.search(part.value) for part in parts):
        for i, part in enumerate(parts):
            if part.source and not _SIGNAL.search(part.value):
                fed = {node for node in part.nodes if node != '0'}
                if all(len(nets[node]) >= 3 for node in fed) and fed:
                    supplies.add(i)
                    rails |= fed
    depth = {i: 0 for i, part in enumerate(parts) if part.source and i not in supplies}
    queue = deque(sorted(depth))
    while queue:
        i = queue.popleft()
        for node in sorted(set(parts[i].nodes)):
            if node == '0' or node in rails:
                continue
            for j in sorted(nets[node]):
                if j not in depth:
                    depth[j] = depth[i] + 1
                    queue.append(j)
    return depth


def _bands(parts: Sequence[Part]) -> List[int]:
    """The band of rows each part belongs to: 0 on top for the parts the
    signal passes through, 2 at the foot for grounded parts, so that every
    ground symbol stands on one line. (Band 1, between them, is kept free.)"""
    if len(parts) > BANDED_PARTS:
        # Too many grounded parts for one row: leave the rows to the annealing.
        return [0] * len(parts)
    return [2 if '0' in part.nodes else 0 for part in parts]


class _Placer:
    """Simulated annealing of parts on a grid of cells."""

    # The cost of a cell's distance from the column of the part's layer.
    FLOW = 0.4
    # The cost, per row, of a grounded part standing above the rest of its net.
    HANG = 0.5

    # The cost of a two-pin part lying across its band: upright in the top
    # band, where parts sit in series on the signal's way, level in the middle.
    SERIES = 0.4
    # The cost, per column, of a part driven by a source standing left of it.
    AFTER = 1.0
    # The cost of a pin facing away from the rest of its net.
    FACE = 0.5

    def __init__(self, parts: Sequence[Part], seed: int):
        self.parts = parts
        self.rng = random.Random(seed)
        n = len(parts)
        # Rows come in three bands, as drawn by hand: parts in series on top,
        # branches hanging towards ground in the middle, grounded parts at
        # the foot so that every ground symbol stands on one line.
        self.band = _bands(parts)
        count = [self.band.count(b) for b in range(3)]
        self.cols = max(2, math.ceil(math.sqrt(n * 1.7)), min(count[2], 10))
        rows_of = []
        for b in range(3):
            if not count[b]:
                rows_of.append(0)
                continue
            spare = 1 if b == 0 and n > 3 else 0
            rows_of.append(math.ceil(count[b] / self.cols) + spare)
        self.rows = max(1, sum(rows_of))
        self.band_cells: List[List[Tuple[int, int]]] = []
        first = 0
        for b in range(3):
            rows = range(first, first + rows_of[b])
            self.band_cells.append([(c, r) for r in rows for c in range(self.cols)])
            first += rows_of[b]
        self.nets: Dict[str, List[Tuple[int, int]]] = {}
        for i, part in enumerate(parts):
            for pin, node in enumerate(part.nodes):
                if node != '0':
                    self.nets.setdefault(node, []).append((i, pin))
        self.touching = [sorted({n for n in p.nodes if n != '0'}) for p in parts]
        self.grounded = [[k for k, n in enumerate(p.nodes) if n == '0'] for p in parts]
        self.offsets = [
            {t: self._pin_offsets(p, t) for t in p.shape.turns} for p in parts
        ]
        self.net_sourced = {net: [i for i, _p in m if parts[i].source]
                            for net, m in self.nets.items()}
        self.net_driven = {net: [i for i, _p in m if not parts[i].source]
                           for net, m in self.nets.items()}
        self.net_grounded = {net: [k for k, (i, _p) in enumerate(m) if '0' in parts[i].nodes]
                             for net, m in self.nets.items()}
        self.facing = [
            {t: [_facing(p, k, t) for k in range(len(p.shape.pins))] for t in p.shape.turns}
            for p in parts
        ]
        self.own = [
            {t: self._preference(p, t) for t in p.shape.turns} for p in parts
        ]
        for i, part in enumerate(parts):
            if self.band[i] == 2 and len(part.nodes) == 2:
                # At the foot a ground hangs down, whatever its net would like.
                for turn in part.shape.turns:
                    if _facing(part, part.nodes.index('0'), turn) != (0, 1):
                        self.own[i][turn] += 5.0
            if len(part.nodes) == 2 and not part.source and '0' not in part.nodes:
                for turn in part.shape.turns:
                    a, b = (_turned(pin, turn) for pin in part.shape.pins)
                    if (a[0] == b[0]) == (self.band[i] == 0):
                        self.own[i][turn] += self.SERIES
        # The column each part's layer asks for, spread over the columns.
        depth = signal_layers(parts)
        deepest = max(depth.values(), default=0)
        scale = 1.0 if deepest <= self.cols - 1 else (self.cols - 1) / deepest
        self.column = {i: d * scale for i, d in depth.items()}
        # Annealing returns to the same cells and turns again and again: a
        # net's cost depends on where its own parts stand and nothing else.
        self.net_parts = {net: sorted({i for i, _p in m}) for net, m in self.nets.items()}
        self.net_seen: Dict[str, Dict[tuple, float]] = {net: {} for net in self.nets}
        self.part_seen: Dict[tuple, float] = {}

    @staticmethod
    def _pin_offsets(part: Part, turn: str) -> List[Tuple[float, float]]:
        box = _turned_box(part.shape.box, turn)
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        out = []
        for i, pin in enumerate(part.shape.pins):
            px, py = _turned(pin, turn)
            dx, dy = _facing(part, i, turn)
            out.append(((px - cx) / 224 + dx * 0.15, (py - cy) / 192 + dy * 0.15))
        return out

    @staticmethod
    def _preference(part: Part, turn: str) -> float:
        cost = 0.0
        for i, node in enumerate(part.nodes):
            if node == '0':
                # Ground belongs below.
                cost += {1: 0.0, 0: 0.5, -1: 1.2}[_facing(part, i, turn)[1]]
        if part.source and '0' in part.nodes and _facing(part, 0, turn) != (0, -1):
            cost += 1.5
        if len(part.nodes) == 2 and '0' in part.nodes and turn in ('R90', 'R270'):
            cost += 0.8
        if turn == 'M0':
            cost += 0.1
        return cost

    def _net_cost(self, net: str) -> float:
        stand = self.stand
        key = tuple([stand[i] for i in self.net_parts[net]])
        seen = self.net_seen[net]
        cost = seen.get(key)
        if cost is None:
            cost = seen[key] = self._net_cost_now(net)
        return cost

    def _net_cost_now(self, net: str) -> float:
        # The hottest loop of the placer: written for speed, the same sums
        # in the same order as the plain version.
        members = self.nets[net]
        if len(members) < 2:
            return 0.0
        cell, turn, offsets = self.cell, self.turn, self.offsets
        xs, ys = [], []
        for i, pin in members:
            ox, oy = offsets[i][turn[i]][pin]
            c = cell[i]
            xs.append(c[0] + ox)
            ys.append(c[1] + oy)
        x_span = max(xs) - min(xs)
        y_span = max(ys) - min(ys)
        # A net that is only just not straight costs a bend.
        bend = 0.15 if min(x_span, y_span) > 0.05 else 0.0
        # A pin turned away from the rest of its net sends its wire round
        # its own part.
        away = 0.0
        facing = self.facing
        sx, sy = sum(xs), sum(ys)
        others = len(xs) - 1
        for k, (i, pin) in enumerate(members):
            x, y = xs[k], ys[k]
            cx = (sx - x) / others - x
            cy = (sy - y) / others - y
            size = math.hypot(cx, cy)
            if size > 1e-9:
                fx, fy = facing[i][turn[i]][pin]
                away += min(1.0, max(0.0, -(fx * cx + fy * cy) / size))
        # What a source drives stands right of it, not over it.
        behind = 0
        sourced, grounded = self.net_sourced[net], self.net_grounded[net]
        if sourced:
            first = min(cell[i][0] for i in sourced)
            behind = sum(max(0, first + 1 - cell[i][0]) for i in self.net_driven[net])
        # A grounded part hangs from its net: a row above every other part
        # on the net leaves its ground symbol floating over the net's wire.
        hang = 0
        for k in grounded:
            i = members[k][0]
            row = cell[i][1]
            below = [cell[j][1] for j, _p in members if j != i]
            if below:
                hang += max(0, min(below) - row)
        return (x_span + y_span + bend + self.HANG * hang
                + self.AFTER * behind + self.FACE * away)

    def _part_cost(self, i: int) -> float:
        key = (i, self.stand[i])
        cost = self.part_seen.get(key)
        if cost is None:
            cost = self.part_seen[key] = self._part_cost_now(i)
        return cost

    def _part_cost_now(self, i: int) -> float:
        cost = self.own[i][self.turn[i]]
        x, y = self.cell[i]
        if self.parts[i].source:
            cost += 0.3 * x
        if i in self.column:
            cost += self.FLOW * abs(x - self.column[i])
        if '0' in self.parts[i].nodes:
            cost += 0.05 * (self.rows - 1 - y)
        return cost

    def place(self) -> Tuple[List[Tuple[int, int]], List[str]]:
        n = len(self.parts)
        rng = self.rng
        # Start each part in its band, in its layer's column or the nearest
        # one with room.
        free = [list(cells) for cells in self.band_cells]
        self.cell = [(0, 0)] * n
        for i in sorted(range(n), key=lambda k: (self.column.get(k, self.cols), k)):
            want = self.column.get(i, self.cols - 1)
            room = free[self.band[i]]
            best = min(room, key=lambda c: (abs(c[0] - want), c[1], c[0]))
            room.remove(best)
            self.cell[i] = best
        self.turn = [min(p.shape.turns, key=lambda t, i=i: self.own[i][t])
                     for i, p in enumerate(self.parts)]
        # Each part's cell and turn together, the key of the remembered costs.
        self.stand = list(zip(self.cell, self.turn))
        stand = self.stand
        touched: Dict[Tuple[int, Optional[int]], List[str]] = {}
        at: Dict[Tuple[int, int], int] = {c: i for i, c in enumerate(self.cell)}
        net_costs = {k: self._net_cost(k) for k in self.nets}
        part_costs = {k: self._part_cost(k) for k in range(n)}
        steps = min(20 * ANNEAL_STEPS, ANNEAL_STEPS * n)
        for step in range(steps):
            heat = 2.5 * (0.004 ** (step / steps))
            i = rng.randrange(n)
            old_cell, old_turn = self.cell[i], self.turn[i]
            if rng.random() < 0.35 and len(self.parts[i].shape.turns) > 1:
                j = None
                cell, turn = old_cell, rng.choice(self.parts[i].shape.turns)
            else:
                cell, turn = rng.choice(self.band_cells[self.band[i]]), old_turn
                j = at.get(cell)
                if j == i:
                    continue
            ordered = touched.get((i, j))
            if ordered is None:
                ordered = touched[i, j] = sorted(
                    {*self.touching[i], *(self.touching[j] if j is not None else ())})
            moved = [i] if j is None else [i, j]
            before = sum([net_costs[k] for k in ordered]) + sum([part_costs[k] for k in moved])
            self.cell[i], self.turn[i] = cell, turn
            stand[i] = (cell, turn)
            if j is not None:
                self.cell[j] = old_cell
                stand[j] = (old_cell, self.turn[j])
            new_nets = [self._net_cost(k) for k in ordered]
            new_parts = [self._part_cost(k) for k in moved]
            after = sum(new_nets) + sum(new_parts)
            if after <= before or rng.random() < math.exp((before - after) / heat):
                net_costs.update(zip(ordered, new_nets))
                part_costs.update(zip(moved, new_parts))
                if cell != old_cell:
                    at.pop(old_cell, None)
                    at[cell] = i
                    if j is not None:
                        at[old_cell] = j
            else:
                self.cell[i], self.turn[i] = old_cell, old_turn
                stand[i] = (old_cell, old_turn)
                if j is not None:
                    self.cell[j] = cell
                    stand[j] = (cell, self.turn[j])
        return self.cell, self.turn


def _coordinates(parts: Sequence[Part], cells: Sequence[Tuple[int, int]],
                 turns: Sequence[str], gap: int) -> List[Placed]:
    extents = [_extent(p, t) for p, t in zip(parts, turns)]

    def centres(axis: int) -> Dict[int, int]:
        lines = sorted({c[axis] for c in cells})
        out: Dict[int, int] = {}
        edge = 0
        for line in lines:
            mine = [e for e, c in zip(extents, cells) if c[axis] == line]
            low = max(-e[axis] for e in mine)
            high = max(e[axis + 2] for e in mine)
            out[line] = GRID * math.ceil((edge + low) / GRID)
            edge = out[line] + high + gap - ROW_TIGHTER
        return out

    ys = centres(1)
    xs = _columns(cells, [_pieces(p, t) for p, t in zip(parts, turns)], ys, gap)
    placed = []
    for part, (c, r), turn in zip(parts, cells, turns):
        ax, ay = _anchor(part, turn)
        placed.append(Placed(xs[c] - ax, ys[r] - ay, turn, _windows(part, turn)))
    return placed


def _columns(cells: Sequence[Tuple[int, int]], pieces: Sequence[Sequence[Box]],
             ys: Dict[int, int], gap: int) -> Dict[int, int]:
    """The x of each column's centre, from the left.

    A column keeps ``gap`` from what earlier columns draw beside what it
    draws, and only from that: a part's body, its name and its value each
    count in their own rows, so a long value pushes the next column aside
    only where it is written. Two texts need only half a grid step between
    their lines; a text box already holds the line's spacing. Columns stay
    at least four grid steps apart."""
    out: Dict[int, int] = {}
    # The right edge, top and bottom of each piece already placed, and
    # whether it is a text (every piece after a part's first).
    done: List[Tuple[int, int, int, bool]] = []
    previous: Optional[int] = None
    for line in sorted({c[0] for c in cells}):
        mine = [(box, ys[r], k > 0) for boxes, (c, r) in zip(pieces, cells) if c == line
                for k, box in enumerate(boxes)]
        want = max(-box[0] for box, _y, _t in mine)
        for box, y, text in mine:
            top, bottom = y + box[1], y + box[3]
            for right, other_top, other_bottom, other_text in done:
                margin = GRID // 2 if text and other_text else GRID
                if other_top < bottom + margin and top < other_bottom + margin:
                    want = max(want, right + gap - box[0])
        if previous is not None:
            want = max(want, previous + 4 * GRID)
        out[line] = previous = GRID * math.ceil(want / GRID)
        done += [(previous + box[2], y + box[1], y + box[3], text) for box, y, text in mine]
    return out


# --- routing ----------------------------------------------------------------


# Whether a sheet with at least so many split groups, crossings and so much
# wire cannot be chosen any more.
Hopeless = Callable[[int, int, int], bool]


class _Router:
    """Wires nets one at a time on the grid, keeping clear of what is drawn."""

    CROSSING = 12
    RECROSSING = 60
    BEND = 3

    def __init__(self, parts: Sequence[Part], placed: Sequence[Placed]):
        self.bodies: List[Box] = []
        self.letters: List[Box] = []
        self.pin_net: Dict[Point, str] = {}
        self.exit: Dict[Point, Set[Point]] = {}
        self.nets: Dict[str, List[Point]] = {}
        self.wires: List[Tuple[int, int, int, int]] = []
        self.flags: List[Tuple[int, int, str]] = []
        self.clash = False
        self.crossing = self.CROSSING
        grounds: List[Tuple[Point, Point]] = []
        closed: Set[Point] = set()
        for part, at in zip(parts, placed):
            self.bodies.append(_moved(_turned_box(part.shape.box, at.turn), at.x, at.y))
            for _n, text, x, y in _texts(part, at.turn):
                self.letters.append(_text_box(at.x + x, at.y + y, text))
            for point in part.shape.closed:
                px, py = _turned(point, at.turn)
                closed.add((at.x + px, at.y + py))
            for i, node in enumerate(part.nodes):
                px, py = _turned(part.shape.pins[i], at.turn)
                pin = (at.x + px, at.y + py)
                face = _facing(part, i, at.turn)
                if self.pin_net.setdefault(pin, node) != node:
                    self.clash = True
                self.exit.setdefault(pin, set()).add((pin[0] + face[0] * GRID,
                                                      pin[1] + face[1] * GRID))
                if node == '0':
                    grounds.append((pin, face))
                elif pin not in self.nets.setdefault(node, []):
                    self.nets[node].append(pin)
        everything = self.bodies + self.letters
        low = _join(everything)
        self.area = (GRID * ((low[0] - 160) // GRID), GRID * ((low[1] - 160) // GRID),
                     GRID * ((low[2] + 160) // GRID), GRID * ((low[3] + 160) // GRID))
        self.blocked: Set[Point] = set(closed)
        for box in self.bodies:
            self._block(box, 0)
        for box in self.letters:
            self._block(box, 7)
        # Which nets stand on a point: net -> the ways its wires leave it.
        self.used: Dict[Point, Dict[str, Set[Point]]] = {}
        for (px, py), (dx, dy) in sorted(set(grounds)):
            path = [(px, py), (px + dx * GRID, py + dy * GRID)]
            if dy == 0:
                # LTspice turns the symbol along the last wire: step down too,
                # one to three steps out from the part.
                for reach in (1, 2, 3):
                    out = [(px + dx * GRID * k, py) for k in range(1, reach + 1)]
                    down = (out[-1][0], py + GRID)
                    if self._ground_room(out + [down]):
                        path = [(px, py)] + out + [down]
                        dx, dy = 0, 1
                        break
            end = path[-1]
            # One wire out, one down: no break where nothing meets.
            corners = [path[0]] + [q for k, q in enumerate(path[1:-1], 1)
                                   if (path[k - 1][0] == q[0]) != (q[0] == path[k + 1][0])] + [end]
            for a, b in zip(corners, corners[1:]):
                self.wires.append((*a, *b))
            self.flags.append((*end, '0'))
            self._occupy('0', path)
            triangle = _join([(end[0] - 18 * abs(dy), end[1] - 18 * abs(dx),
                               end[0] + 18 * abs(dy), end[1] + 18 * abs(dx)),
                              (min(end[0], end[0] + 18 * dx), min(end[1], end[1] + 18 * dy),
                               max(end[0], end[0] + 18 * dx), max(end[1], end[1] + 18 * dy))])
            self.letters.append(triangle)
            self._block(triangle, 4)
        self.segments: Dict[str, Set[Tuple[Point, Point]]] = {}
        # Where each net comes from: the pin of its part nearest a source.
        depth = signal_layers(parts)
        self.driver: Dict[str, Point] = {}
        ranked: Dict[str, Tuple[int, int]] = {}
        for k, (part, at) in enumerate(zip(parts, placed)):
            for i, node in enumerate(part.nodes):
                rank = (depth.get(k, len(parts) + 1), k)
                if node not in ranked or rank < ranked[node]:
                    px, py = _turned(part.shape.pins[i], at.turn)
                    ranked[node] = rank
                    self.driver[node] = (at.x + px, at.y + py)
        # Keep the point in front of every pin for its own net.
        self.kept: Dict[Point, str] = {}
        for pin, outs in self.exit.items():
            for out in outs:
                self.kept.setdefault(out, self.pin_net[pin])

    def copy(self) -> _Router:
        """A router to label and finish, leaving this one as it is."""
        other = copy.copy(self)
        other.letters, other.wires, other.flags = list(self.letters), list(self.wires), list(self.flags)
        other.blocked = set(self.blocked)
        other.used = {p: {net: set(ways) for net, ways in nets.items()} for p, nets in self.used.items()}
        other.segments = {net: set(steps) for net, steps in self.segments.items()}
        return other

    def _ground_room(self, path: Sequence[Point]) -> bool:
        """Whether a ground stub may run over ``path`` and hang a symbol below it."""
        if any(p in self.blocked or p in self.pin_net or p in self.used for p in path):
            return False
        x, y = path[-1]
        symbol = (x - 18, y, x + 18, y + 18)
        if any(_meet(symbol, b) for b in self.bodies + self.letters):
            return False
        # Nor in front of another pin: that pin's wire must get out.
        return not any(symbol[0] - 4 <= ox <= symbol[2] + 4 and symbol[1] - 4 <= oy <= symbol[3] + 4
                       for pin, outs in self.exit.items() if self.pin_net.get(pin) != '0'
                       for ox, oy in outs)

    def _block(self, box: Box, margin: int) -> None:
        x0, y0, x1, y1 = (box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin)
        for x in range(GRID * math.ceil(x0 / GRID), x1 + 1, GRID):
            for y in range(GRID * math.ceil(y0 / GRID), y1 + 1, GRID):
                self.blocked.add((x, y))

    def _occupy(self, net: str, path: Sequence[Point]) -> None:
        for a, b in zip(path, path[1:]):
            step = (b[0] - a[0], b[1] - a[1])
            self.used.setdefault(a, {}).setdefault(net, set()).add(step)
            self.used.setdefault(b, {}).setdefault(net, set()).add((-step[0], -step[1]))

    def _free(self, net: str, point: Point, step: Point) -> Optional[int]:
        """Cost of arriving at ``point`` by ``step``, or None when it may not."""
        pin = self.pin_net.get(point)
        if pin is not None:
            if pin != net:
                return None
            came = (point[0] - step[0], point[1] - step[1])
            return 0 if came in self.exit[point] else None
        if point in self.blocked:
            return None
        if not (self.area[0] <= point[0] <= self.area[2]
                and self.area[1] <= point[1] <= self.area[3]):
            return None
        if self.kept.get(point, net) != net:
            return None
        cost = 0
        for other, ways in self.used.get(point, {}).items():
            if other == net:
                continue
            # A straight run may be crossed squarely, and nothing else.
            if len(ways) != 2 or sum(w[0] for w in ways) or sum(w[1] for w in ways):
                return None
            if step in ways:
                return None
            cost += self.crossing
        return cost

    def _reach(self, net: str, tree: Set[Point], goals: Set[Point]) -> Optional[List[Point]]:
        # The cheapest way first; of equals, the one found last, which is the
        # nearest to the goal. A state is a
        # point and the way into it, numbered: ``where`` gives its point.
        heap: List[Tuple[int, int, int, int, int]] = []
        best: Dict[int, int] = {}
        back: Dict[int, int] = {}
        where: Dict[int, Point] = {}
        count = 0
        # The way still to go is at least the distance to the goals' box, and
        # the bends it takes to get there from the way one is going.
        left, right = min(g[0] for g in goals), max(g[0] for g in goals)
        top, bottom = min(g[1] for g in goals), max(g[1] for g in goals)
        x0, y0, x1, y1 = self.area
        used, blocked, kept, pin_net = self.used, self.blocked, self.kept, self.pin_net

        def ahead(p: Point, way: int) -> int:
            across = left - p[0] if p[0] < left else right - p[0] if p[0] > right else 0
            down = top - p[1] if p[1] < top else bottom - p[1] if p[1] > bottom else 0
            far = (abs(across) + abs(down)) // GRID
            if way == _NO_WAY or not far:
                return far
            dx, dy = _GRID_STEPS[way]
            if dx * across + dy * down <= 0:
                # Square to the only way left takes one bend, going away two.
                bends = 2 if across and down or dx * across + dy * down else 1
            else:
                bends = 1 if across and down else 0
            return far + self.BEND * bends

        def look(point: Point) -> Tuple[bool, List[Tuple[int, int, int, int]]]:
            """Whether another net crosses at ``point``, and the steps open from
            it: way, state, cost, distance to go."""
            exits = self.exit.get(point)
            out = []
            for way, (dx, dy) in enumerate(_GRID_STEPS):
                to = x, y = (point[0] + dx, point[1] + dy)
                if exits is not None and to not in exits:
                    continue
                if to in tree and to not in goals:
                    continue
                if to in pin_net or to in used or to in kept:
                    extra = self._free(net, to, (dx, dy))
                    if extra is None:
                        continue
                elif to in blocked or not (x0 <= x <= x1 and y0 <= y <= y1):
                    continue  # as _free has it, where nothing else stands
                else:
                    extra = 0
                state = ((x << 24) + y) * 8 + way
                where[state] = to
                out.append((way, state, 1 + extra, ahead(to, way)))
            return any(o != net for o in used.get(point, ())), out

        for start in sorted(tree):
            if any(o != net for o in used.get(start, ())):
                continue  # joining at a crossing would join both nets
            state = ((start[0] << 24) + start[1]) * 8 + _NO_WAY
            where[state] = start
            heapq.heappush(heap, (ahead(start, _NO_WAY), count, state, _NO_WAY, 0))
            best[state] = 0
            count -= 1
        # A point is left up to once per way into it, but what lies around it
        # does not change during one search: look once.
        around: Dict[Point, Tuple[bool, List[Tuple[int, int, int, int]]]] = {}
        push, pop, bend, unseen = heapq.heappush, heapq.heappop, self.BEND, 1 << 30
        while heap:
            _guess, _c, state, way, cost = pop(heap)
            if cost > best[state]:
                continue
            point = where[state]
            if point in goals:
                path = [point]
                while state in back:
                    state = back[state]
                    path.append(where[state])
                return path[::-1]
            if point in pin_net and point not in tree:
                continue
            seen = around.get(point)
            if seen is None:
                seen = around[point] = look(point)
            crossed, steps = seen
            for step, to, extra, to_go in steps:
                total = cost + extra
                if step != way and way != _NO_WAY:
                    # Straight on over a crossing, and never back.
                    if crossed or step == way ^ 1:
                        continue
                    total += bend
                if total < best.get(to, unseen):
                    best[to] = total
                    back[to] = state
                    push(heap, (total + to_go, count, to, step, total))
                    count -= 1
        return None

    def route(self, hopeless: Optional[Hopeless] = None) -> Optional[Dict[str, List[Set[Point]]]]:
        """Wire every net; each net's pins by the group its wires joined.

        None when ``hopeless``, asked before each net, gives the sheet up. It
        is told what the sheet has at least when done: groups to label beyond
        one per net, crossings, and length of wire."""
        def span(net: str) -> int:
            pins = self.nets[net]
            return (max(p[0] for p in pins) - min(p[0] for p in pins)
                    + max(p[1] for p in pins) - min(p[1] for p in pins))

        groups: Dict[str, List[Set[Point]]] = {}
        order = sorted(self.nets, key=lambda n: (span(n), n))
        # A net wired whole is at least as long as its pins lie apart.
        remaining = {net: min(span(net), _SPLIT_PENALTY) for net in order}
        to_come = sum(remaining.values())
        split = 0
        for net in order:
            if hopeless is not None and hopeless(
                    split, self.crossings(), GRID * sum(map(len, self.segments.values())) + to_come):
                return None
            groups[net] = self._wire(net)
            split += len(groups[net]) - 1
            to_come -= remaining[net]
        return groups

    def rewire(self, groups: Dict[str, List[Set[Point]]]) -> None:
        """Take crossings away: a net wired early did not know of the ones
        wired after it."""
        self.crossing = self.RECROSSING
        for _ in range(4):
            before = self.crossings()
            for net in reversed(groups):
                if not any(net in nets and len(nets) > 1 for nets in self.used.values()):
                    continue
                self._rewire(net, groups)
            if self.crossings() in (0, before):
                break

    def crossings(self) -> int:
        return sum(1 for nets in self.used.values() if len(nets) > 1)

    def _rewire(self, net: str, groups: Dict[str, List[Set[Point]]]) -> None:
        """Wire ``net`` again around the others; keep it when it is no worse."""
        def cost() -> Tuple[int, int, int]:
            return (len(groups[net]), self.crossings(), len(self.segments.get(net, ())))

        was = cost()
        kept_used = {p: set(nets[net]) for p, nets in self.used.items() if net in nets}
        kept_steps = self.segments.pop(net, None)
        kept_groups = groups[net]
        self._unwire(net)
        groups[net] = self._wire(net)
        if cost() <= was:
            return
        self._unwire(net)
        groups[net] = kept_groups
        for point, ways in kept_used.items():
            self.used.setdefault(point, {})[net] = ways
        if kept_steps is not None:
            self.segments[net] = kept_steps
        else:
            self.segments.pop(net, None)

    def _unwire(self, net: str) -> None:
        for point in [p for p, nets in self.used.items() if net in nets]:
            del self.used[point][net]
            if not self.used[point]:
                del self.used[point]

    def _wire(self, net: str) -> List[Set[Point]]:
        """Wire the pins of one net."""
        left = [{p} for p in sorted(self.nets[net])]
        done: List[Set[Point]] = []
        while left:
            tree = left.pop(0)
            while left:
                goals = set().union(*left)
                path = self._reach(net, tree, goals)
                if path is None:
                    break
                self._occupy(net, path)
                for a, b in zip(path, path[1:]):
                    self.segments.setdefault(net, set()).add((min(a, b), max(a, b)))
                for group in [g for g in left if path[-1] in g]:
                    left.remove(group)
                    tree |= group
                tree |= set(path)
            done.append(tree)
        return done

    # --- labels -------------------------------------------------------------

    def _label_box(self, x: int, y: int, step: Point, text: str) -> Box:
        wide, high = text_width(text), TEXT_HEIGHT // 2
        if step == (1, 0):
            return x, y - high, x + wide, y + high
        if step == (-1, 0):
            return x - wide, y - high, x, y + high
        if step == (0, -1):
            return x - high, y - wide, x + high, y
        return x - high, y, x + high, y + wide

    def _clear(self, box: Box, net: str, own: Set[Point]) -> bool:
        if any(_meet(box, b) for b in self.bodies) or any(_meet(box, b) for b in self.letters):
            return False
        for x in range(GRID * math.ceil((box[0] - 4) / GRID), box[2] + 5, GRID):
            for y in range(GRID * math.ceil((box[1] - 4) / GRID), box[3] + 5, GRID):
                point = (x, y)
                if point in own:
                    continue
                if point in self.used or point in self.pin_net:
                    return False
        return True

    def _over_box(self, x: int, y: int, text: str) -> Box:
        """Where LTspice writes a label standing on a horizontal wire: above it."""
        wide = text_width(text)
        return x - wide // 2, y - TEXT_HEIGHT - 6, x + wide - wide // 2, y - 6

    def _on_wire(self, net: str, group: Set[Point]) -> bool:
        """Label a point inside a horizontal run, nearest where the net comes from.

        LTspice writes such a label level and above the line, with no extra
        wire: the way Simulink names a signal on its line near the source.
        """
        across = {(GRID, 0), (-GRID, 0)}
        source = self.driver.get(net, min(group))
        for x, y in sorted(group, key=lambda q: (abs(q[0] - source[0]) + abs(q[1] - source[1]), q)):
            point = (x, y)
            if point in self.pin_net or set(self.used.get(point, {})) != {net}:
                continue
            if self.used[point][net] != across:
                continue
            box = self._over_box(x, y, net)
            if not self._clear(box, net, {point}):
                continue
            self.letters.append(box)
            self.flags.append((x, y, net))
            self._block(box, 4)
            return True
        return False

    def label(self, net: str, group: Set[Point]) -> bool:
        """Name one wired group of ``net``: on its wire if it can, else on a short stub."""
        if self._on_wire(net, group):
            return True
        source = self.driver.get(net, min(group))
        nearest = sorted(group, key=lambda q: (abs(q[0] - source[0]) + abs(q[1] - source[1]), q))
        lone = len(group) == 1
        # Level stubs first, then a step out of a pin and a level run (both
        # written level), and upright stubs, which LTspice writes sideways, last.
        level = [(1, 0), (-1, 0)]
        shapes = [((), u, r) for u in level for r in (1, 2, 3, 4)]
        shapes += [((o,), u, r) for o in [(0, -1), (0, 1)] for u in level for r in (1, 2, 3)]
        shapes += [((), u, r) for r in (1, 2, 3, 4) for u in [(0, -1), (0, 1)]]
        for bend, unit, reach in shapes:
            for point in nearest:
                path = self._stub(net, point, list(bend) + [unit] * reach, lone)
                if path is None:
                    continue
                box = self._label_box(*path[-1], unit, net)
                if not self._clear(box, net, set(path)):
                    continue
                self._occupy(net, path)
                for a, b in zip(path, path[1:]):
                    self.segments.setdefault(net, set()).add((min(a, b), max(a, b)))
                self.letters.append(box)
                self.flags.append((*path[-1], net))
                self._block(box, 4)
                return True
        return False

    def _stub(self, net: str, point: Point, units: Sequence[Point],
              lone: bool) -> Optional[List[Point]]:
        """The free path of ``units`` steps out of ``point``, or None."""
        if any(o != net for o in self.used.get(point, {})):
            return None
        first = (units[0][0] * GRID, units[0][1] * GRID)
        if first in self.used.get(point, {}).get(net, set()):
            return None
        path = [point]
        for unit in units:
            step = (unit[0] * GRID, unit[1] * GRID)
            nxt = (path[-1][0] + step[0], path[-1][1] + step[1])
            if nxt in self.used or nxt in self.pin_net or self._free(net, nxt, step) is None:
                return None
            path.append(nxt)
        if point in self.exit and path[1] not in self.exit[point]:
            return None
        if point in self.pin_net and not lone and len(self.exit[point]) == 1:
            return None
        return path

    def straight_wires(self) -> None:
        """The routed steps as whole wires, broken where three or more meet."""
        for net in sorted(self.segments):
            steps = self.segments[net]
            degree: Dict[Point, List[Point]] = {}
            for a, b in steps:
                degree.setdefault(a, []).append(b)
                degree.setdefault(b, []).append(a)

            def passes(p: Point) -> bool:
                near = degree[p]
                return (len(near) == 2 and p not in self.pin_net
                        and near[0][0] + near[1][0] == 2 * p[0]
                        and near[0][1] + near[1][1] == 2 * p[1])

            seen: Set[Tuple[Point, Point]] = set()
            for p in sorted(degree):
                if passes(p):
                    continue
                for q in sorted(degree[p]):
                    if (min(p, q), max(p, q)) in seen:
                        continue
                    last, now = p, q
                    seen.add((min(p, q), max(p, q)))
                    while passes(now):
                        onward = next(n for n in degree[now] if n != last)
                        last, now = now, onward
                        seen.add((min(last, now), max(last, now)))
                    self.wires.append((*p, *now))


# --- checking ---------------------------------------------------------------


def _on(p: Point, wire: Tuple[int, int, int, int]) -> bool:
    x0, y0, x1, y1 = wire
    if x0 == x1 == p[0]:
        return min(y0, y1) <= p[1] <= max(y0, y1)
    return y0 == y1 == p[1] and min(x0, x1) <= p[0] <= max(x0, x1)


def same_nodes(pins: Dict[Point, str], wires: Sequence[Tuple[int, int, int, int]],
               flags: Sequence[Tuple[int, int, str]],
               parts: Sequence[Sequence[Point]] = ()) -> bool:
    """Whether the sheet joins its pins into exactly the nodes asked for."""
    points = set(pins) | {(x, y) for x, y, _n in flags}
    for x0, y0, x1, y1 in wires:
        points |= {(x0, y0), (x1, y1)}
    root: Dict[object, object] = {p: p for p in points}
    root.update({('name', n): ('name', n) for _x, _y, n in flags})

    def find(a: object) -> object:
        while root[a] != a:
            root[a] = root[root[a]]
            a = root[a]
        return a

    for wire in wires:
        # LTspice leaves out a wire straight between two pins of one part.
        for ends in parts:
            if wire[:2] in ends and wire[2:] in ends:
                return False
        first: Optional[Point] = None
        for p in points:
            if _on(p, wire):
                if first is None:
                    first = p
                else:
                    root[find(p)] = find(first)
    for x, y, name in flags:
        root[find((x, y))] = find(('name', name))
    nets: Dict[object, Set[str]] = {}
    groups: Dict[str, Set[object]] = {}
    for p, node in pins.items():
        nets.setdefault(find(p), set()).add(node)
        groups.setdefault(node, set()).add(find(p))
    if any(len(n) > 1 for n in nets.values()) or any(len(g) > 1 for g in groups.values()):
        return False
    return all(find(('name', name)) in groups.get(name, set()) for _x, _y, name in flags)


# --- the whole sheet --------------------------------------------------------


@dataclass
class _Draft:
    """A sheet whose nets are wired and not yet labelled."""

    placed: List[Placed]
    router: _Router
    groups: Dict[str, List[Set[Point]]]

    cells: List[Tuple[int, int]] = field(default_factory=list)
    turns: List[str] = field(default_factory=list)
    gap: int = 48

    def copy(self) -> _Draft:
        """A draft to finish: finishing changes only the router."""
        return replace(self, router=self.router.copy())

    def score(self) -> Tuple[int, int, int]:
        return (sum(len(g) - 1 for g in self.groups.values()), self.router.crossings(),
                sum(map(len, self.router.segments.values())))


def _draft(parts: Sequence[Part], seed: int, gap: int) -> Optional[_Draft]:
    cells, turns = _Placer(parts, seed).place()
    return _wired(parts, cells, turns, gap)


def _wired(parts: Sequence[Part], cells: Sequence[Tuple[int, int]],
           turns: Sequence[str], gap: int, hopeless: Optional[Hopeless] = None) -> Optional[_Draft]:
    placed = _coordinates(parts, cells, turns, gap)
    router = _Router(parts, placed)
    if router.clash:
        return None
    groups = router.route(hopeless)
    if groups is None:
        return None
    draft = _Draft(placed, router, groups)
    draft.cells, draft.turns, draft.gap = list(cells), list(turns), gap
    return draft


def _finish(parts: Sequence[Part], draft: _Draft) -> Optional[Drawing]:
    placed, router, groups = draft.placed, draft.router, draft.groups
    labelled = 0
    for net in sorted(groups, key=lambda n: (len(groups[n]) == 1, n)):
        for group in groups[net]:
            if not router.label(net, group):
                return None
        labelled += len(groups[net]) - 1
    router.straight_wires()
    crossings = sum(1 for nets in router.used.values() if len(nets) > 1)
    part_pins = []
    for part, at in zip(parts, placed):
        part_pins.append([(at.x + x, at.y + y) for x, y in
                          (_turned(p, at.turn) for p in part.shape.pins)])
    if not same_nodes(router.pin_net, router.wires, router.flags, part_pins):
        return None
    bounds = _join(router.bodies + router.letters
                   + [(min(w[0], w[2]), min(w[1], w[3]), max(w[0], w[2]), max(w[1], w[3]))
                      for w in router.wires])
    return Drawing(placed, router.wires, router.flags, bounds, labelled, crossings)


def draw_sheet(parts: Sequence[Part]) -> Optional[Drawing]:
    """The best of several drawings of ``parts``, or None when none came out."""
    return _draw(tuple(parts))


@lru_cache(maxsize=64)
def _draw(parts: Tuple[Part, ...]) -> Optional[Drawing]:
    best: Optional[Drawing] = None
    best_score = 0.0

    layout: Optional[Tuple[List[Tuple[int, int]], List[str], int]] = None

    def worth(labelled: int, crossings: int, length: int) -> float:
        return _SPLIT_PENALTY * labelled + CROSSING_STEPS * GRID * crossings + length

    def beaten(labelled: int, crossings: int, length: int) -> bool:
        # Labels and stubs only add to these, so the finished sheet is no better.
        return best is not None and worth(labelled, crossings, length) >= best_score

    def consider(drawing: Optional[Drawing], draft: Optional[_Draft] = None) -> bool:
        nonlocal best, best_score, layout
        if drawing is None:
            return False
        length = sum(abs(w[0] - w[2]) + abs(w[1] - w[3]) for w in drawing.wires)
        score = worth(drawing.labelled, drawing.crossings, length)
        if best is None or score < best_score:
            best, best_score = drawing, score
            if draft is not None:
                layout = (list(draft.cells), list(draft.turns), draft.gap)
            return True
        return False

    drafts: List[_Draft] = []
    for seed in range(SEEDS if len(parts) <= 40 else 2):
        if seed >= 3 and best is not None and not best.labelled and not best.crossings:
            break
        draft = _draft(parts, seed, gap=48 + 16 * (seed % 3))
        if draft is None:
            continue
        if draft.router.crossings():
            # Keep the crossing wiring as a candidate too: a plain crossing
            # reads better than a long way round.
            drafts.append(draft)
            consider(_finish(parts, draft.copy()), draft)
            continue
        consider(_finish(parts, draft.copy()), draft)
    # Rewire the most promising crossing drafts around each other.
    drafts.sort(key=_Draft.score)
    for rank, draft in enumerate(drafts):
        # Rewiring a sheet of many parts takes seconds.
        if rank >= (2 if len(parts) <= 14 or len(parts) > 40 else 1) and best is not None:
            break
        draft.router.rewire(draft.groups)
        consider(_finish(parts, draft))
    # On a small sheet, wire the best layout again with two grounded parts at
    # the foot swapped: placement cannot see which order lets the wires pass
    # each other, routing can. Sources keep their place on the left.
    if layout is not None and len(parts) <= SWAP_PARTS:
        cells, turns, gap = layout
        bands = _bands(parts)
        foot = [k for k in range(len(parts)) if bands[k] == 2 and not parts[k].source]
        for a in foot:
            for b in foot:
                if b <= a or cells[a][1] != cells[b][1]:
                    continue
                tried = list(cells)
                tried[a], tried[b] = tried[b], tried[a]
                draft = _wired(parts, tried, turns, gap, beaten)
                if draft is not None:
                    consider(_finish(parts, draft.copy()), draft)
    if best is not None and best.crossings and layout is not None and len(parts) <= REPAIR_PARTS:
        _mend(parts, layout, consider, lambda: best, beaten)
    if best is not None and layout is not None:
        _tighten(parts, layout, consider, lambda: best, beaten)
    return best


def _tighten(parts: Sequence[Part], layout: Tuple[List[Tuple[int, int]], List[str], int],
             consider: Callable[..., bool], best: Callable[[], Drawing], beaten: Hopeless) -> None:
    """Draw the chosen layout again with less room between its rows and
    columns, while that shortens the wires and crosses and labels no more.

    The search spreads parts for the router's sake; once a layout is
    chosen, the room it did not use only lengthens the wires."""
    cells, turns, gap = list(layout[0]), list(layout[1]), layout[2]
    for tighter in range(gap - GRID, MIN_GAP - 1, -GRID):
        draft = _wired(parts, cells, turns, tighter, beaten)
        if draft is None:
            return
        drawing = _finish(parts, draft.copy())
        if (drawing is None or drawing.crossings > best().crossings
                or drawing.labelled > best().labelled or not consider(drawing, draft)):
            return


_MIRROR = {'R0': 'M0', 'R90': 'M90', 'R180': 'M180', 'R270': 'M270'}
_MIRROR.update({v: k for k, v in _MIRROR.items()})


def _mend(parts: Sequence[Part], layout: Tuple[List[Tuple[int, int]], List[str], int],
          consider: Callable[..., bool], best: Callable[[], Drawing], beaten: Hopeless) -> None:
    """Move the parts on crossing nets until the crossings stop going down.

    A placement sees each net's spread and the way its pins face, not where
    two nets will cross; routing does. So the parts on the nets that cross
    are moved one at a time and the sheet wired again: a multi-pin part is
    mirrored, a part goes to a free cell of its band, or two parts of a band
    trade cells. A move is kept when the drawing scores better and crosses
    no more. A steady supply never moves left of a waveform source."""
    bands = _bands(parts)
    band_cells = _Placer(parts, 0).band_cells
    steady = [i for i, p in enumerate(parts) if p.source and not _SIGNAL.search(p.value)]
    wave = [i for i, p in enumerate(parts) if p.source and _SIGNAL.search(p.value)]

    sources = steady + wave
    rest = [i for i, p in enumerate(parts) if not p.source]

    def behind(cells: Sequence[Tuple[int, int]]) -> int:
        # Steady supplies left of a waveform source, and sources with a
        # part in or left of their column.
        first = min((cells[i][0] for i in rest), default=0)
        return (sum(1 for s in steady for w in wave if cells[s][0] < cells[w][0])
                + sum(1 for s in sources if cells[s][0] >= first))

    def hopeless(labelled: int, crossings: int, length: int) -> bool:
        return crossings > best().crossings or beaten(labelled, crossings, length)

    cells, turns, gap = list(layout[0]), list(layout[1]), layout[2]
    draft = _wired(parts, cells, turns, gap)
    wirings = 1
    while draft is not None and wirings < REPAIR_WIRINGS and best().crossings:
        crossing = {net for nets in draft.router.used.values() if len(nets) > 1 for net in nets}
        on = [i for i, p in enumerate(parts) if crossing & set(p.nodes)]
        tries: List[Tuple[List[Tuple[int, int]], List[str]]] = []
        for i in on:
            mirror = _MIRROR.get(turns[i])
            if len(parts[i].nodes) >= 3 and mirror in parts[i].shape.turns:
                tries.append((cells, turns[:i] + [mirror] + turns[i + 1:]))
        taken = set(cells)
        for i in on:
            for cell in band_cells[bands[i]]:
                if cell not in taken:
                    moved = list(cells)
                    moved[i] = cell
                    tries.append((moved, turns))
        for i in on:
            for j in range(len(parts)):
                if j != i and bands[j] == bands[i] and (j not in on or j > i):
                    swapped = list(cells)
                    swapped[i], swapped[j] = swapped[j], swapped[i]
                    tries.append((swapped, turns))
        before = behind(cells)
        better = None
        for tried_cells, tried_turns in tries:
            if wirings >= REPAIR_WIRINGS:
                break
            if behind(tried_cells) > before:
                continue
            wirings += 1
            tried = _wired(parts, tried_cells, tried_turns, gap, hopeless)
            if tried is None:
                continue
            drawing = _finish(parts, tried.copy())
            if drawing is not None and drawing.crossings <= best().crossings and consider(drawing, tried):
                better = (tried_cells, tried_turns, tried)
                break
        if better is None:
            return
        cells, turns, draft = list(better[0]), list(better[1]), better[2]
