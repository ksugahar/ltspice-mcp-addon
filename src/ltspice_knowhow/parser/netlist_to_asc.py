#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SPICE Netlist (.cir) to LTSpice ASC (.asc) Converter

SPICEネットリストを解析し、自動レイアウトを行い、
LTSpice .ascスキーマティックファイルを生成する。

参考: dominc8/netlist_converter (C++/OGDF)
"""

from dataclasses import dataclass, field
from typing import List, Dict, Tuple, Optional, Set
from enum import Enum
import re
import math


# =============================================================================
# 1. NetlistParser - ネットリスト解析
# =============================================================================

class ComponentType(Enum):
    """コンポーネント種別"""
    RESISTOR = 'R'
    CAPACITOR = 'C'
    INDUCTOR = 'L'
    VOLTAGE = 'V'
    CURRENT = 'I'
    DIODE = 'D'
    BJT = 'Q'
    MOSFET = 'M'
    JFET = 'J'
    SUBCIRCUIT = 'X'
    VCVS = 'E'
    CCCS = 'F'
    VCCS = 'G'
    CCVS = 'H'
    BEHAVIORAL = 'B'
    SWITCH = 'S'
    COUPLED = 'K'
    TLINE = 'T'
    OPAMP = 'U'
    GROUND = 'GND'
    NET_NODE = 'NET'


@dataclass
class Component:
    """パースされたコンポーネント"""
    name: str                    # R1, C1, V1 etc.
    comp_type: ComponentType
    node_pos: str                # 正端子ノード名 (C/D/out+)
    node_neg: str                # 負端子ノード名 (E/S/out-)
    value: str                   # 値（文字列のまま保持）
    node_ctrl: str = ''          # 制御端子+ (B/G/ctrl+) — 3/4端子素子用
    node_ctrl2: str = ''         # 制御端子- (ctrl-) — 4端子素子用
    node_out: str = ''           # 出力端子 — 5端子opamp用
    raw_line: str = ''           # 元のネットリスト行
    symbol_hint: str = ''        # 元の LTspice SYMBOL kind (ind2, schottky, pnp, ...)
    extra_nodes: List[str] = field(default_factory=list)  # Additional ordered pins
    line_index: int = 0


@dataclass
class SpiceDirective:
    """SPICEディレクティブ（.tran, .ac, .param 等）"""
    text: str
    line_index: int = 0
    scoped: bool = False


def _looks_like_pure_node_token(tok: str) -> bool:
    """Conservative substrate-vs-model disambiguation for BJT/JFET 4-term parse.

    LTspice's canonical netlist always emits the 4-terminal form for
    BJT/JFET, with substrate=0 (gnd) when the substrate is connected to
    ground:
        Q1 N001 N002 0 0 2N2222    → 4-term, substrate=0, model=2N2222
        Q1 N001 N002 0 2N2222      → 3-term, model=2N2222 (no substrate)

    Returning True means the token is *unambiguously* a node and not a
    model — so the parser should treat it as substrate when present
    between emitter/source and the model token.

    We only treat **pure-integer** tokens (e.g. `0`, `12`, `99`) as
    unambiguous nodes here. Named nodes like `N004` or `OUT` overlap
    too much with model-name conventions to safely auto-detect; for
    those we default to 3-terminal parsing. (Manually-written netlists
    almost never use a non-ground substrate; LTspice's canonical
    output uses substrate=0 for the cases where it matters.)
    """
    if not tok:
        return False
    try:
        int(tok)
        return True
    except ValueError:
        return False


_VALUE = re.compile(r'[-+.]?[\d.]|\{|.*=')


def _without_comment(line: str) -> str:
    quote = None
    for index, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
        elif char in ('"', "'"):
            quote = char
        elif char == ';':
            return line[:index]
    return line


def _is_title(lines: List[str]) -> bool:
    """Whether the first of ``lines`` is a title.

    LTspice reads every first line as one. A netlist given here may lack it,
    so a first line that can be a part of the circuit is kept as a part.
    """
    line = _without_comment(lines[0]).split()
    if not line or line[0][0] in '.*+':
        return False
    name = line[0]
    kind = name[0].upper()
    fields = len(line)
    if kind in NetlistParser.TEXT_ELEMENTS + 'A':
        return fields < 4
    if kind in 'RCLVI':
        if fields < 4:
            return True
        value = line[3]
        return not (_VALUE.match(value) or (
            kind in 'VI' and (
                '(' in ' '.join(line[3:])
                or value.lower() in {'ac', 'dc', 'wavefile', 'pulse', 'sin', 'sine',
                                     'exp', 'sffm', 'pwl', 'am'}
            )
        ))
    if kind in 'EG':
        return fields < 4 or (fields < 6 and not _behavioral_source(line[3]))
    if kind == 'B':
        return fields < 4 or not re.match(r'[vipr]\s*=', ' '.join(line[3:]), re.I)
    if kind == 'D':
        return fields < 4 or (
            fields > 4 and not _VALUE.match(line[4]) and line[4].lower() != 'off'
        )
    if kind == 'K':
        return fields < 4 or not _VALUE.match(line[-1])
    minimum = {'F': 5, 'H': 5, 'J': 5, 'M': 5, 'O': 6, 'Q': 5,
               'S': 6, 'T': 6, 'X': 3}.get(kind)
    if minimum is None:
        return True
    instance_like = any(c.isdigit() for c in name)
    if kind == 'X' and fields == 3 and '-' in name and not instance_like:
        return True
    return fields < minimum and not (instance_like and fields >= 3)


def _encode_directive(text: str) -> str:
    return text.replace('\\', '\\\\').replace('\n', r'\n')


def directive_keyword(line: str) -> str:
    words = re.split(r'[\s(]+', line.strip(), maxsplit=1)
    return words[0].casefold()


def without_title(netlist: str) -> str:
    """``netlist`` with its title, if it has one, emptied."""
    lines = (netlist or '').strip().splitlines()
    if lines and _is_title(lines):
        lines[0] = '*'
    return '\n'.join(lines)


def _behavioral_source(value: str) -> bool:
    return bool(re.match(r'(?:value|table|laplace|freq|poly)\b|[={]', value, re.I))


class NetlistParser:
    """SPICEネットリスト (.cir) パーサー"""

    # コンポーネントの先頭文字 → ComponentType
    TYPE_MAP = {
        'R': ComponentType.RESISTOR,
        'C': ComponentType.CAPACITOR,
        'L': ComponentType.INDUCTOR,
        'V': ComponentType.VOLTAGE,
        'I': ComponentType.CURRENT,
        'D': ComponentType.DIODE,
        'Q': ComponentType.BJT,
        'M': ComponentType.MOSFET,
        'J': ComponentType.JFET,
        'X': ComponentType.SUBCIRCUIT,
        'E': ComponentType.VCVS,
        'F': ComponentType.CCCS,
        'G': ComponentType.VCCS,
        'H': ComponentType.CCVS,
        'B': ComponentType.BEHAVIORAL,
        'S': ComponentType.SWITCH,
        'K': ComponentType.COUPLED,
        'T': ComponentType.TLINE,
        'O': ComponentType.TLINE,
    }
    # Elements LTspice has and no symbol here draws; their lines stay text.
    TEXT_ELEMENTS = 'NPUWYZ'

    def __init__(self, title_mode: str = 'guess'):
        if title_mode not in ('deck', 'fragment', 'guess'):
            raise ValueError("title_mode must be deck, fragment or guess")
        self.title_mode = title_mode
        self.ambiguous_title = False
        self.components: List[Component] = []
        self.directives: List[SpiceDirective] = []
        self.title: str = ''

    def parse_file(self, filepath: str) -> 'NetlistParser':
        """ファイルからネットリストをパース"""
        with open(filepath, 'r', encoding='utf-8') as f:
            lines = f.readlines()
        return self.parse_lines(lines)

    def parse_string(self, text: str) -> 'NetlistParser':
        """文字列からネットリストをパース"""
        lines = text.splitlines()
        if self.title_mode != 'deck':
            while lines and not lines[0].strip():
                lines.pop(0)
        return self.parse_lines(lines)

    @staticmethod
    def _joined(lines: List[str]) -> List[str]:
        """``lines`` with every ``+`` line added to the line it continues.

        The emptied lines stay, so the line numbers do too. A comment may
        stand between a line and its continuation.
        """
        joined = list(lines)
        last = None
        for i, line in enumerate(joined):
            text = line.strip()
            if text.startswith('+') and last is not None:
                joined[last] = _without_comment(
                    _without_comment(joined[last]).rstrip() + ' ' + text[1:].strip()
                )
                joined[i] = ''
            elif text and text[0] not in '*;':
                last = i
        return joined

    def parse_lines(self, lines: List[str]) -> 'NetlistParser':
        """行リストからネットリストをパース"""
        lines = self._joined(lines)
        self.components = []
        self.directives = []
        self.warning_comments = []
        self.title = ''
        # Lines the parser could not classify (unknown prefix or malformed).
        # Kept as (1-based line number, original text) for B4 lint reporting.
        self.unparsed_lines: List[Tuple[int, str]] = []

        # `* @sym=<kind>` hint preceding a component restores the original
        # LTspice SYMBOL kind (ind2, schottky, pnp, polcap, ...).
        pending_symbol_hint = ''

        block: List[str] = []
        block_start = 0
        closing: List[str] = []
        self.ambiguous_title = False
        self.discarded_device_title = False
        scopes = {'.subckt': '.ends', '.if': '.endif'}
        for line in lines:
            key = directive_keyword(line)
            if key.startswith('.end') and key != '.ends' and len(key) > 4:
                scopes.setdefault('.' + key[4:], key)
        for i, line in enumerate(lines):
            line = line.strip()
            if line.startswith('* WARNING:') and not closing:
                self.warning_comments.append((i, line))
                continue
            if i == 0:
                if self.title_mode == 'deck' or (
                    self.title_mode == 'guess' and _is_title(lines)
                ):
                    self.title = line
                    words = line.split()
                    self.discarded_device_title = (
                        len(words) >= 3
                        and words[0][0].upper() in self.TYPE_MAP.keys() | set(self.TEXT_ELEMENTS + 'A')
                    )
                    continue
                self.ambiguous_title = (
                    self.title_mode == 'guess' and line and line[0] not in '.*+;'
                )

            if not line.startswith('*'):
                line = _without_comment(line).strip()
            if not line:
                continue
            keyword = directive_keyword(line)
            if keyword in scopes:
                if not closing:
                    block_start = i
                closing.append(scopes[keyword])
                block.append(line)
                pending_symbol_hint = ''
                continue
            if closing:
                block.append(line)
                if keyword == closing[-1]:
                    closing.pop()
                    if not closing:
                        self.directives.append(SpiceDirective(text=_encode_directive('\n'.join(block)), line_index=block_start, scoped=True))
                        block.clear()
                continue

            # コメント行 (@sym=... hint だけ拾う)
            if line.startswith('*'):
                if '@sym=' in line:
                    pending_symbol_hint = line.split('@sym=', 1)[1].strip()
                continue

            # ディレクティブ行
            if line.startswith('.'):
                directive = line.lower()
                if directive == '.end':
                    break
                self.directives.append(SpiceDirective(text=line, line_index=i))
                continue

            # K文（結合定数）/ A文（デジタル素子）はディレクティブとして扱う
            if line[0].upper() in ('K', 'A'):
                self.directives.append(SpiceDirective(text=line, line_index=i))
                continue

            # U文（opamp/サブサーキット）→ コンポーネントとしてパース
            if line[0].upper() == 'U':
                comp = self._parse_u_statement(line)
                if comp:
                    if pending_symbol_hint:
                        comp.symbol_hint = pending_symbol_hint
                    comp.line_index = i
                    self.components.append(comp)
                else:
                    self.directives.append(SpiceDirective(text=line, line_index=i))
                pending_symbol_hint = ''
                continue

            # J文が3パーツ = ジャンパー（2端子短絡）→ ゼロ抵抗として扱う
            # (JFET は J name D G S model = 5パーツ以上)
            parts_check = line.split()
            if line[0].upper() == 'J' and len(parts_check) == 3:
                # J2 nodeA nodeB → R_J2 nodeA nodeB 0 (短絡)
                jname = parts_check[0]
                comp = Component(
                    name=f'R_{jname}', comp_type=ComponentType.RESISTOR,
                    node_pos=parts_check[1], node_neg=parts_check[2],
                    value='0', raw_line=line,
                )
                comp.line_index = i
                self.components.append(comp)
                pending_symbol_hint = ''
                continue
            # J文が4パーツ以下で3以外 = ディレクティブとして扱う
            if line[0].upper() == 'J' and len(parts_check) < 5:
                self.directives.append(SpiceDirective(text=line, line_index=i))
                pending_symbol_hint = ''
                continue

            if line[0].upper() in self.TEXT_ELEMENTS and len(parts_check) >= 4:
                self.directives.append(SpiceDirective(text=line, line_index=i))
                # Not understood all the same: the CLI says so.
                self.unparsed_lines.append((i + 1, line))
                pending_symbol_hint = ''
                continue

            # コンポーネント行をパース
            comp = self._parse_component_line(line)
            if comp:
                if pending_symbol_hint:
                    comp.symbol_hint = pending_symbol_hint
                comp.line_index = i
                self.components.append(comp)
            else:
                # Line did not match any known SPICE element class.
                # Remember it so the CLI can surface "what got skipped"
                # to the user instead of silently dropping it.
                self.unparsed_lines.append((i + 1, line))
                self.directives.append(SpiceDirective(text=line, line_index=i))
            pending_symbol_hint = ''

        self._normalize_nodes()
        if block:
            self.directives.append(SpiceDirective(text=_encode_directive('\n'.join(block)), line_index=block_start, scoped=True))
            self.unparsed_lines.append((len(lines), f'unterminated block: {block[0]}'))
        return self

    def _normalize_nodes(self) -> None:
        spellings = {'0': '0', 'gnd': '0'}

        def spelling(node):
            return spellings.setdefault(node.casefold(), node)

        for comp in self.components:
            for attr in ('node_pos', 'node_neg', 'node_ctrl', 'node_ctrl2', 'node_out'):
                setattr(comp, attr, spelling(getattr(comp, attr)))
            comp.extra_nodes = [spelling(node) for node in comp.extra_nodes]

    def _parse_component_line(self, line: str) -> Optional[Component]:
        """コンポーネント行をパース"""
        parts = line.split()
        if len(parts) < 3:
            return None

        name = parts[0]
        first_char = name[0].upper()

        if first_char not in self.TYPE_MAP:
            return None

        comp_type = self.TYPE_MAP[first_char]

        # 3端子素子: Q C B E model / M D G S B model / J D G S model
        node_ctrl = ''
        node_ctrl2 = ''
        extra_nodes: List[str] = []
        if comp_type in (ComponentType.BJT, ComponentType.JFET):
            if len(parts) >= 5:
                # SPICE BJT: Q<name> <C> <B> <E> [<sub>] <model> [<params>]
                # SPICE JFET: J<name> <D> <G> <S> [<sub>] <model> [<params>]
                # Substrate is optional. LTspice's canonical netlist always
                # includes it (`Q1 N001 N002 0 0 2N2222` has sub=0 before
                # model). Detect by token count: if there's an extra token
                # before what looks like a model name, treat it as substrate.
                node_pos = parts[1]  # Collector / Drain
                node_ctrl = parts[2] # Base / Gate
                node_neg = parts[3]  # Emitter / Source
                if len(parts) >= 6 and _looks_like_pure_node_token(parts[4]):
                    # 4-terminal form with substrate.
                    # parts[4] = substrate, parts[5..] = model + params
                    extra_nodes = [parts[4]]
                    value = ' '.join(parts[5:])
                else:
                    # 3-terminal form (no substrate).
                    value = ' '.join(parts[4:])
            elif len(parts) == 4:
                # Modelless form: Q/J <name> <n1> <n2> <n3>. LTspice's npn/pnp/
                # njf/pjf symbols allow omitting SYMATTR Value, in which case the
                # extracted netlist has no trailing model token. Accept and keep
                # value empty; AscGenerator will round-trip without SYMATTR Value.
                node_pos = parts[1]
                node_ctrl = parts[2]
                node_neg = parts[3]
                value = ''
            else:
                return None
        elif comp_type == ComponentType.MOSFET:
            if len(parts) >= 6:
                # M name D G S B model
                node_pos = parts[1]  # Drain
                node_ctrl = parts[2]  # Gate
                node_neg = parts[3]  # Source
                extra_nodes = [parts[4]]
                value = ' '.join(parts[5:])
            elif len(parts) == 5:
                # Modelless form: M <name> <D> <G> <S> <B>. Same rationale as
                # the BJT/JFET modelless branch above.
                node_pos = parts[1]
                node_ctrl = parts[2]
                node_neg = parts[3]
                extra_nodes = [parts[4]]
                value = ''
            else:
                return None
        elif comp_type == ComponentType.COUPLED:
            # K文はコンポーネントではなくディレクティブとして扱う
            return None
        elif comp_type == ComponentType.SUBCIRCUIT:
            # X<name> <node>... <subckt_name> [param=value ...]
            # Inline parameters (LTspice opamps emit e.g.
            #   X1 in out V+ V- o level2 Avol=1Meg GBW=10Meg Rin=500Meg)
            # are NOT pins. The subckt name is the last bare token before
            # the first `key=value` token; everything before that is nodes,
            # everything from it on is parameters. The old code took the
            # very last token as the subckt name, mis-reading every
            # parameter as a node (inflating pin count and topology).
            body = parts[1:]
            assignment = re.search(r'(?<!\S)(?:params:\s*|\w+\s*=)', ' '.join(body), re.I)
            bare = (' '.join(body)[:assignment.start()].split() if assignment else body)
            if len(bare) < 2:
                return None
            nodes, value = bare[:-1], bare[-1]
            node_pos = nodes[0]
            node_neg = nodes[1] if len(nodes) > 1 else ''
            extra_nodes = nodes[2:]
        elif comp_type in (ComponentType.VCVS, ComponentType.VCCS):
            # E/G: 4端子 (out+ out- ctrl+ ctrl- gain/Laplace)
            node_pos = parts[1]
            node_neg = parts[2]
            rest = ' '.join(parts[3:])
            if _behavioral_source(rest):
                value = rest
            elif 'laplace' in rest.lower() and len(parts) >= 6:
                # Laplace with control terminals: E out+ out- ctrl+ ctrl- Laplace=...
                node_ctrl = parts[3]
                node_ctrl2 = parts[4]
                value = ' '.join(parts[5:])
            elif 'laplace' in rest.lower():
                # Laplace without control: E out+ out- Laplace=...
                value = rest
            elif len(parts) >= 6:
                # 通常型: E name out+ out- ctrl+ ctrl- gain
                node_ctrl = parts[3]
                node_ctrl2 = parts[4]
                value = ' '.join(parts[5:])
            else:
                value = rest
        elif comp_type == ComponentType.SWITCH:
            # S name n+ n- ctrl+ ctrl- [model]
            if len(parts) >= 5:
                node_pos = parts[1]
                node_neg = parts[2]
                node_ctrl = parts[3]
                node_ctrl2 = parts[4]
                value = ' '.join(parts[5:]) if len(parts) > 5 else ''
            else:
                # 簡略形: S name n+ n- (制御なし)
                node_pos = parts[1]
                node_neg = parts[2]
                value = ' '.join(parts[3:])
        elif comp_type == ComponentType.TLINE:
            # T name port1+ port1- port2+ port2- params
            if len(parts) >= 5:
                node_pos = parts[1]
                node_neg = parts[2]
                node_ctrl = parts[3]
                node_ctrl2 = parts[4]
                value = ' '.join(parts[5:]) if len(parts) > 5 else ''
            else:
                node_pos = parts[1]
                node_neg = parts[2] if len(parts) > 2 else '0'
                value = ' '.join(parts[3:]) if len(parts) > 3 else ''
        else:
            # 2端子素子: name node+ node- value
            node_pos = parts[1]
            node_neg = parts[2]
            if len(parts) >= 4:
                value = ' '.join(parts[3:])
            else:
                value = ''

        return Component(
            name=name,
            comp_type=comp_type,
            node_pos=node_pos,
            node_neg=node_neg,
            value=value,
            node_ctrl=node_ctrl,
            node_ctrl2=node_ctrl2,
            raw_line=line,
            extra_nodes=extra_nodes,
        )

    def _parse_u_statement(self, line: str) -> Optional[Component]:
        """U文（opamp）をパース

        3-pin opamp.sub: U1 inv noninv out
        5-pin UniversalOpAmp: U1 in+ in- V+ V- out model
        """
        parts = line.split()
        if len(parts) < 4:
            return None

        name = parts[0]

        if len(parts) == 4:
            # 3-pin: U1 inv noninv out (no model name)
            return Component(
                name=name,
                comp_type=ComponentType.OPAMP,
                node_pos=parts[1],   # inverting input (SpiceOrder 1)
                node_neg=parts[2],   # non-inverting input (SpiceOrder 2)
                node_ctrl=parts[3],  # output (SpiceOrder 3)
                value='opamp',
                raw_line=line,
            )
        elif len(parts) >= 7:
            # 5-pin: U1 in+ in- V+ V- out model
            return Component(
                name=name,
                comp_type=ComponentType.OPAMP,
                node_pos=parts[1],    # In+ (SpiceOrder 1)
                node_neg=parts[2],    # In- (SpiceOrder 2)
                node_ctrl=parts[3],   # V+ (SpiceOrder 3)
                node_ctrl2=parts[4],  # V- (SpiceOrder 4)
                node_out=parts[5],    # OUT (SpiceOrder 5)
                value=parts[6],       # model name
                raw_line=line,
            )
        else:
            return None

    def get_all_nodes(self) -> Set[str]:
        """全ユニークノード名を取得"""
        nodes = set()
        for comp in self.components:
            nodes.add(comp.node_pos)
            nodes.add(comp.node_neg)
            if comp.node_ctrl:
                nodes.add(comp.node_ctrl)
            if comp.node_ctrl2:
                nodes.add(comp.node_ctrl2)
            if comp.node_out:
                nodes.add(comp.node_out)
        return nodes

    def get_ground_nodes(self) -> Set[str]:
        """グランドノード（'0' or 'gnd'）を取得"""
        nodes = self.get_all_nodes()
        return {n for n in nodes if n == '0' or n.lower() == 'gnd'}

    def get_signal_nodes(self) -> Set[str]:
        """信号ノード（グランド以外）を取得"""
        return self.get_all_nodes() - self.get_ground_nodes()


# =============================================================================
# 2. CircuitLayouter - グラフベースの自動レイアウト
# =============================================================================

@dataclass
class NodePosition:
    """ノードの座標"""
    x: int = 0
    y: int = 0


@dataclass
class PlacedComponent:
    """配置済みコンポーネント"""
    component: Component
    x: int = 0              # LTSpiceシンボル座標
    y: int = 0              # LTSpiceシンボル座標
    rotation: str = 'R0'    # R0, R90, R180, R270
    terminal1: Tuple[int, int] = (0, 0)  # 正端子座標 (C/D)
    terminal2: Tuple[int, int] = (0, 0)  # 負端子座標 (E/S)
    terminal3: Optional[Tuple[int, int]] = None  # 制御端子+ (B/G/ctrl+)
    terminal4: Optional[Tuple[int, int]] = None  # 制御端子- (ctrl-)
    terminal5: Optional[Tuple[int, int]] = None  # 出力端子 (opamp out)


# アンカーポイントオフセット（シンボル座標→端子座標）
# asc_parser.py の正規テーブルを使用（.asy実測値ベース）
from . import sheet_layout
from .asc_parser import TERMINAL_OFFSETS as _ASC_OFFSETS
from .asc_parser import TERMINAL_OFFSETS_3 as _ASC_OFFSETS_3
from .asc_parser import TERMINAL_OFFSETS_4 as _ASC_OFFSETS_4
from .asc_parser import TERMINAL_OFFSETS_5 as _ASC_OFFSETS_5

# ComponentType → asc_parser シンボル名のマッピング (2端子)
_TYPE_TO_SYM = {
    ComponentType.RESISTOR: 'res',
    ComponentType.CAPACITOR: 'cap',
    ComponentType.INDUCTOR: 'ind',
    ComponentType.VOLTAGE: 'voltage',
    ComponentType.CURRENT: 'current',
    ComponentType.DIODE: 'diode',
    ComponentType.VCVS: 'e',
    ComponentType.VCCS: 'g',
    ComponentType.CCCS: 'f',
    ComponentType.CCVS: 'h',
    ComponentType.BEHAVIORAL: 'bv',
    ComponentType.SWITCH: 'sw',
}

# 3端子素子のマッピング
_TYPE_TO_SYM_3 = {
    ComponentType.BJT: 'npn',     # デフォルト、PNPは配置時にモデル名で判定
    ComponentType.MOSFET: 'nmos',
    ComponentType.JFET: 'njf',
}

ANCHOR_OFFSETS = {}
for ct, sym_name in _TYPE_TO_SYM.items():
    if sym_name in _ASC_OFFSETS:
        ANCHOR_OFFSETS[ct] = _ASC_OFFSETS[sym_name]

# 3端子素子のオフセット（pin1=C/D, pin2=B/G, pin3=E/S）
ANCHOR_OFFSETS_3 = {}
for ct, sym_name in _TYPE_TO_SYM_3.items():
    if sym_name in _ASC_OFFSETS_3:
        ANCHOR_OFFSETS_3[ct] = _ASC_OFFSETS_3[sym_name]

# 端子間距離（pin1-pin2 の距離、R0方向）
COMPONENT_SPAN = {}
for ct, sym_name in _TYPE_TO_SYM.items():
    offs = _ASC_OFFSETS.get(sym_name, {}).get('R0')
    if offs:
        p1, p2 = offs
        COMPONENT_SPAN[ct] = abs(p2[1] - p1[1])
for ct, sym_name in _TYPE_TO_SYM_3.items():
    if sym_name in _ASC_OFFSETS_3:
        offs = _ASC_OFFSETS_3[sym_name].get('R0')
        if offs:
            COMPONENT_SPAN[ct] = abs(offs[2][1] - offs[0][1])  # C/D to E/S

GRID = 16  # LTSpiceグリッド


def snap(val: float) -> int:
    """グリッドスナップ"""
    return int(round(val / GRID) * GRID)


def calc_symbol_placement(comp_type: ComponentType, rotation: str,
                           t1: Tuple[int, int], t2: Tuple[int, int]):
    """端子座標からシンボル配置位置を逆算（2端子）"""
    offsets = ANCHOR_OFFSETS.get(comp_type, {}).get(rotation)
    if offsets is None:
        return (t1[0], t1[1], t1, t2)

    off1, off2 = offsets
    sym_x = snap(t1[0] - off1[0])
    sym_y = snap(t1[1] - off1[1])

    actual_t1 = (sym_x + off1[0], sym_y + off1[1])
    actual_t2 = (sym_x + off2[0], sym_y + off2[1])

    return (sym_x, sym_y, actual_t1, actual_t2)


def calc_symbol_placement_3t(comp_type: ComponentType, rotation: str,
                              t1: Tuple[int, int]):
    """3端子素子の配置位置を逆算

    t1 = node_pos (C/D) の目標座標。
    3端子オフセット: (off_cd, off_bg, off_es)
    Returns: (sym_x, sym_y, actual_cd, actual_bg, actual_es)
    """
    offsets = ANCHOR_OFFSETS_3.get(comp_type, {}).get(rotation)
    if offsets is None:
        return (t1[0], t1[1], t1, (t1[0], t1[1] + 48), (t1[0], t1[1] + 96))

    off_cd, off_bg, off_es = offsets
    sym_x = snap(t1[0] - off_cd[0])
    sym_y = snap(t1[1] - off_cd[1])

    actual_cd = (sym_x + off_cd[0], sym_y + off_cd[1])
    actual_bg = (sym_x + off_bg[0], sym_y + off_bg[1])
    actual_es = (sym_x + off_es[0], sym_y + off_es[1])

    return (sym_x, sym_y, actual_cd, actual_bg, actual_es)


def calc_symbol_placement_4t(comp_type: ComponentType, rotation: str,
                              t1: Tuple[int, int]):
    """4端子素子の配置位置を逆算

    t1 = 第1ピンの目標座標。
    Returns: (sym_x, sym_y, pin1, pin2, pin3, pin4)
    """
    sym_map = {
        ComponentType.VCVS: 'e', ComponentType.VCCS: 'g',
        ComponentType.SWITCH: 'sw', ComponentType.TLINE: 'tline',
    }
    sym_name = sym_map.get(comp_type)
    offsets = _ASC_OFFSETS_4.get(sym_name, {}).get(rotation) if sym_name else None
    if offsets is None:
        return (t1[0], t1[1], t1, (t1[0], t1[1]+96),
                (t1[0]-48, t1[1]+32), (t1[0]-48, t1[1]+80))

    off1, off2, off3, off4 = offsets
    sym_x = snap(t1[0] - off1[0])
    sym_y = snap(t1[1] - off1[1])

    return (sym_x, sym_y,
            (sym_x + off1[0], sym_y + off1[1]),
            (sym_x + off2[0], sym_y + off2[1]),
            (sym_x + off3[0], sym_y + off3[1]),
            (sym_x + off4[0], sym_y + off4[1]))


def calc_symbol_placement_5t(sym_name: str, rotation: str,
                              t1: Tuple[int, int]):
    """5端子素子（opamp）の配置位置を逆算

    t1 = 第1ピン(In+)の目標座標。
    Returns: (sym_x, sym_y, pin1, pin2, pin3, pin4, pin5)
    """
    offsets = _ASC_OFFSETS_5.get(sym_name, {}).get(rotation)
    if offsets is None:
        # フォールバック: UniversalOpAmp デフォルト
        offsets = _ASC_OFFSETS_5.get('universalopamp2', {}).get(rotation)
    if offsets is None:
        return (t1[0], t1[1], t1, (t1[0], t1[1]-32),
                (t1[0]+32, t1[1]-48), (t1[0]+32, t1[1]+16),
                (t1[0]+64, t1[1]-16))

    off1, off2, off3, off4, off5 = offsets
    sym_x = snap(t1[0] - off1[0])
    sym_y = snap(t1[1] - off1[1])

    return (sym_x, sym_y,
            (sym_x + off1[0], sym_y + off1[1]),
            (sym_x + off2[0], sym_y + off2[1]),
            (sym_x + off3[0], sym_y + off3[1]),
            (sym_x + off4[0], sym_y + off4[1]),
            (sym_x + off5[0], sym_y + off5[1]))


def calc_symbol_placement_3t_opamp(rotation: str, t1: Tuple[int, int]):
    """3端子opamp（opamp.sub）の配置位置を逆算

    t1 = 第1ピン(inv)の目標座標。
    Returns: (sym_x, sym_y, pin_inv, pin_noninv, pin_out)
    """
    offsets = _ASC_OFFSETS_3.get('opamp', {}).get(rotation)
    if offsets is None:
        return (t1[0], t1[1], t1, (t1[0], t1[1]+32), (t1[0]+64, t1[1]+16))

    off1, off2, off3 = offsets
    sym_x = snap(t1[0] - off1[0])
    sym_y = snap(t1[1] - off1[1])

    return (sym_x, sym_y,
            (sym_x + off1[0], sym_y + off1[1]),
            (sym_x + off2[0], sym_y + off2[1]),
            (sym_x + off3[0], sym_y + off3[1]))


class CircuitLayouter:
    """回路の自動レイアウト

    実際のLTSpice回路パターンに基づく配置:
    - ソース(V/I)は左側に縦配置（上が正端子）
    - 直列素子は上段を右へ水平配置
    - 分路素子は上段ノードから下のGNDへ縦配置
    - GNDは最下段
    """

    # ノード間隔
    H_SPACING = 192   # 水平ノード間隔
    TOP_Y = 192       # 上段のY座標
    GND_Y = 384       # GND段のY座標

    def __init__(self):
        self.node_positions: Dict[str, NodePosition] = {}
        self.placed_components: List[PlacedComponent] = []
        self._subckt_iso_idx = 0  # multi-pin SUBCIRCUIT isolation slots

    def layout(self, parser: NetlistParser) -> 'CircuitLayouter':
        """レイアウトを実行"""
        self.node_positions = {}
        self.placed_components = []

        ground_nodes = parser.get_ground_nodes()
        if not parser.components:
            return self

        # Step 1: コンポーネントを分類
        sources = []         # V/Iソース
        series_comps = []    # 直列素子（両端がシグナルノード）
        shunt_comps = []     # 分路素子（一端がGND）

        for comp in parser.components:
            is_source = comp.comp_type in (ComponentType.VOLTAGE,
                                            ComponentType.CURRENT)
            pos_is_gnd = comp.node_pos in ground_nodes
            neg_is_gnd = comp.node_neg in ground_nodes

            if is_source:
                sources.append(comp)
            elif pos_is_gnd or neg_is_gnd:
                shunt_comps.append(comp)
            else:
                series_comps.append(comp)

        # Step 2: ノード座標を決定
        self._assign_positions(parser, sources, series_comps, shunt_comps,
                               ground_nodes)

        # Step 3: 並列コンポーネントの水平オフセット計算
        # 同じ2ノード間に複数のコンポーネントがある場合、横にずらす
        parallel_offsets = self._calc_parallel_offsets(
            parser, sources, series_comps, shunt_comps, ground_nodes)

        # Step 4: コンポーネントを配置
        for comp in parser.components:
            offset = parallel_offsets.get(comp.name, 0)
            placed = self._place_component(comp, ground_nodes, offset)
            self.placed_components.append(placed)

        # Step 5: 重複解消 — 同一座標の部品を水平にずらす
        self._resolve_overlaps()

        return self

    def _resolve_overlaps(self):
        """部品重複と端子衝突を解消

        1. 同一座標のシンボルを水平にずらす
        2. 異なるノードの端子が同一座標にならないよう調整
        """
        for _ in range(20):
            # Phase 1: シンボル位置の重複
            occupied: Dict[Tuple[int, int], List[int]] = {}
            for i, pc in enumerate(self.placed_components):
                key = (pc.x, pc.y)
                occupied.setdefault(key, []).append(i)

            has_overlap = False
            for key, indices in occupied.items():
                if len(indices) <= 1:
                    continue
                has_overlap = True
                for rank, idx in enumerate(indices[1:], 1):
                    shift = rank * self.H_SPACING
                    self._shift_component(idx, shift)

            # Phase 2: 端子座標の衝突（異なるノードが同一座標）
            term_owner: Dict[Tuple[int, int], Tuple[str, int]] = {}  # coord -> (node, comp_idx)
            shift_set: Set[int] = set()
            for i, pc in enumerate(self.placed_components):
                if i in shift_set:
                    continue
                comp = pc.component
                term_list = [(pc.terminal1, comp.node_pos),
                             (pc.terminal2, comp.node_neg)]
                if pc.terminal3 is not None and comp.node_ctrl:
                    term_list.append((pc.terminal3, comp.node_ctrl))
                if pc.terminal4 is not None and comp.node_ctrl2:
                    term_list.append((pc.terminal4, comp.node_ctrl2))
                for term, node in term_list:
                    if term in term_owner:
                        existing_node, _ = term_owner[term]
                        if existing_node != node:
                            has_overlap = True
                            shift_set.add(i)
                            break
                    else:
                        term_owner[term] = (node, i)

            # 衝突する部品を既存の全端子座標から離れた位置にシフト
            all_terms = set(term_owner.keys())
            for idx in sorted(shift_set):
                pc = self.placed_components[idx]
                # 右方向に空き位置を探す
                shift = self.H_SPACING
                while True:
                    new_t1 = (pc.terminal1[0] + shift, pc.terminal1[1])
                    new_t2 = (pc.terminal2[0] + shift, pc.terminal2[1])
                    ok = new_t1 not in all_terms and new_t2 not in all_terms
                    if ok and pc.terminal3 is not None:
                        ok = (pc.terminal3[0] + shift, pc.terminal3[1]) not in all_terms
                    if ok and pc.terminal4 is not None:
                        ok = (pc.terminal4[0] + shift, pc.terminal4[1]) not in all_terms
                    if ok:
                        break
                    shift += self.H_SPACING
                self._shift_component(idx, shift)
                # 新端子を登録
                pc2 = self.placed_components[idx]
                all_terms.add(pc2.terminal1)
                all_terms.add(pc2.terminal2)
                if pc2.terminal3 is not None:
                    all_terms.add(pc2.terminal3)
                if pc2.terminal4 is not None:
                    all_terms.add(pc2.terminal4)
                if pc2.terminal5 is not None:
                    all_terms.add(pc2.terminal5)

            if not has_overlap:
                break

    def _shift_component(self, idx: int, shift: int):
        """部品を水平にシフト"""
        pc = self.placed_components[idx]
        t3 = (pc.terminal3[0] + shift, pc.terminal3[1]) if pc.terminal3 else None
        t4 = (pc.terminal4[0] + shift, pc.terminal4[1]) if pc.terminal4 else None
        t5 = (pc.terminal5[0] + shift, pc.terminal5[1]) if pc.terminal5 else None
        self.placed_components[idx] = PlacedComponent(
            component=pc.component,
            x=pc.x + shift,
            y=pc.y,
            rotation=pc.rotation,
            terminal1=(pc.terminal1[0] + shift, pc.terminal1[1]),
            terminal2=(pc.terminal2[0] + shift, pc.terminal2[1]),
            terminal3=t3,
            terminal4=t4,
            terminal5=t5,
        )

    def _assign_positions(self, parser, sources, series_comps, shunt_comps,
                           ground_nodes):
        """ノード位置を割り当て"""
        # ソースの信号ノードを集める
        source_signal_nodes = set()
        for src in sources:
            if src.node_pos not in ground_nodes:
                source_signal_nodes.add(src.node_pos)
            if src.node_neg not in ground_nodes:
                source_signal_nodes.add(src.node_neg)

        # 直列チェーンを構築（ソースの信号ノードから右へ）
        # まず全信号ノードの順序を決める
        ordered_nodes = self._order_signal_nodes(
            parser, sources, series_comps, ground_nodes)

        # 信号ノードを上段に水平配置
        x = 0
        for node in ordered_nodes:
            self.node_positions[node] = NodePosition(x=x, y=self.TOP_Y)
            x += self.H_SPACING

        # GNDノード：接続されている信号ノードのX座標の最小値
        for gnd in ground_nodes:
            # GNDに直接繋がっている信号ノードのX座標を集める
            connected_x = []
            for comp in parser.components:
                other_node = None
                if comp.node_neg == gnd and comp.node_pos in self.node_positions:
                    other_node = comp.node_pos
                elif comp.node_pos == gnd and comp.node_neg in self.node_positions:
                    other_node = comp.node_neg

                if other_node:
                    connected_x.append(self.node_positions[other_node].x)

            if connected_x:
                gnd_x = min(connected_x)
            else:
                gnd_x = 0

            self.node_positions[gnd] = NodePosition(x=gnd_x, y=self.GND_Y)

    def _order_signal_nodes(self, parser, sources, series_comps,
                             ground_nodes) -> List[str]:
        """信号ノードを左から右の順序で並べる

        ソースの正端子から始めて、直列接続を辿る。
        """
        ordered = []
        visited = set()

        # ソースの信号側ノードを開始点にする
        start_nodes = []
        for src in sources:
            if src.node_pos not in ground_nodes:
                start_nodes.append(src.node_pos)
            elif src.node_neg not in ground_nodes:
                start_nodes.append(src.node_neg)

        if not start_nodes:
            # ソースがない場合、最初のコンポーネントのノードから
            if parser.components:
                comp = parser.components[0]
                if comp.node_pos not in ground_nodes:
                    start_nodes.append(comp.node_pos)
                if comp.node_neg not in ground_nodes:
                    start_nodes.append(comp.node_neg)

        # BFSで信号ノードを辿る
        queue = list(start_nodes)
        for node in queue:
            if node in visited or node in ground_nodes:
                continue
            visited.add(node)
            ordered.append(node)

            # このノードに接続された他の信号ノードを探す
            for comp in parser.components:
                neighbors = []
                all_nodes = [comp.node_pos, comp.node_neg]
                if comp.node_ctrl:
                    all_nodes.append(comp.node_ctrl)
                if comp.node_ctrl2:
                    all_nodes.append(comp.node_ctrl2)
                for n in all_nodes:
                    if n == node:
                        continue
                    if n not in ground_nodes and n not in visited:
                        neighbors.append(n)
                queue.extend(neighbors)

        # 残りの信号ノード（到達できなかったもの）
        all_signal = parser.get_signal_nodes()
        for node in sorted(all_signal):
            if node not in visited and node not in ground_nodes:
                ordered.append(node)

        return ordered

    def _calc_parallel_offsets(self, parser, sources, series_comps,
                                shunt_comps, ground_nodes) -> Dict[str, int]:
        """並列コンポーネントの水平オフセットを計算"""
        offsets: Dict[str, int] = {}

        # 同じノードペアを共有するコンポーネントをグループ化
        node_pair_groups: Dict[Tuple[str, str], List[Component]] = {}
        for comp in parser.components:
            # ソートしたノードペア（順序無関係に同じペアを検出）
            pair = tuple(sorted([comp.node_pos, comp.node_neg]))
            node_pair_groups.setdefault(pair, []).append(comp)

        for pair, comps in node_pair_groups.items():
            if len(comps) <= 1:
                continue

            # 並列: ソースを除いた素子にオフセットを付ける
            non_source = [c for c in comps
                         if c.comp_type not in (ComponentType.VOLTAGE,
                                                 ComponentType.CURRENT)]
            source = [c for c in comps
                     if c.comp_type in (ComponentType.VOLTAGE,
                                         ComponentType.CURRENT)]

            # ソースはオフセットなし
            all_to_offset = source + non_source
            n = len(all_to_offset)
            for i, comp in enumerate(all_to_offset):
                offsets[comp.name] = i * self.H_SPACING

        # Dense input rails such as boost/buck fronts often put a source,
        # a series inductor/switch path, and one or more input capacitors on
        # the same signal node.  Without a local escape offset the series
        # symbol can be placed almost on top of the source symbol.  Keep the
        # electrical connection via FLAGs, but move the series branch right.
        source_signal_nodes: Set[str] = set()
        for src in sources:
            if src.node_pos not in ground_nodes:
                source_signal_nodes.add(src.node_pos)
            if src.node_neg not in ground_nodes:
                source_signal_nodes.add(src.node_neg)

        shunt_nodes: Set[str] = set()
        for comp in shunt_comps:
            if comp.node_pos not in ground_nodes:
                shunt_nodes.add(comp.node_pos)
            if comp.node_neg not in ground_nodes:
                shunt_nodes.add(comp.node_neg)

        dense_source_nodes = source_signal_nodes & shunt_nodes
        if dense_source_nodes:
            escape = max(96, self.H_SPACING // 2)
            for comp in series_comps:
                if (
                    comp.node_pos in dense_source_nodes
                    or comp.node_neg in dense_source_nodes
                ):
                    offsets[comp.name] = max(offsets.get(comp.name, 0), escape)

        return offsets

    def _place_component(self, comp: Component,
                          ground_nodes: Set[str],
                          h_offset: int = 0) -> PlacedComponent:
        """コンポーネントを端子ノード間に配置"""
        # C2 (isolation zone): multi-pin SUBCIRCUITs go to a dedicated
        # vertical band far from regular components so the round-trip
        # `_estimate_terminals` only picks up our own FLAG positions
        # (and not adjacent components' WIRE endpoints).
        if (comp.comp_type == ComponentType.SUBCIRCUIT
                and len(comp.extra_nodes) > 0):
            idx = self._subckt_iso_idx
            self._subckt_iso_idx += 1
            ISO_X_BASE = 4096   # far right of any normal layout
            ISO_X_STEP = 384    # per-SUBCIRCUIT horizontal spacing
            ISO_Y = 0           # above the regular schematic
            iso_x = ISO_X_BASE + idx * ISO_X_STEP
            iso_y = ISO_Y
            # terminal1/terminal2 are nominal — AscGenerator._write_symbol
            # emits its own FLAG+WIRE grid around (iso_x, iso_y) for every
            # pin (including extras), and `_generate_wires` is suppressed
            # for this PlacedComponent (see flag below).
            pc = PlacedComponent(
                component=comp,
                x=iso_x, y=iso_y, rotation='R0',
                terminal1=(iso_x, iso_y),
                terminal2=(iso_x + 32, iso_y),
            )
            return pc

        pos_node = self.node_positions.get(comp.node_pos, NodePosition(0, 0))
        neg_node = self.node_positions.get(comp.node_neg, NodePosition(0, 0))

        is_source = comp.comp_type in (ComponentType.VOLTAGE,
                                        ComponentType.CURRENT)
        pos_is_gnd = comp.node_pos in ground_nodes
        neg_is_gnd = comp.node_neg in ground_nodes

        # 並列オフセット適用
        ox = h_offset

        # G(VCCS)素子はpin1(out+)が下(R0時)。通常のvoltage/resはpin1が上。
        # t1=node_pos→pin1, t2=node_neg→pin2 なので、
        # G素子でpos=GND → pin1(下)=GND → 自然にR0配置で正しい。
        # G素子でneg=GND → pin2(上)=GND → 信号が下、GNDが上 → t1/t2入替で対応。
        is_g_type = comp.comp_type in (ComponentType.VCCS,)

        # 分路素子: GND側の座標を信号側ノードの真下に調整
        if neg_is_gnd and not is_source:
            if is_g_type:
                # G neg=GND: pin2(上)=GND → swap t1/t2 so pin1(下)=signal
                t1 = (pos_node.x + ox, self.GND_Y)
                t2 = (pos_node.x + ox, pos_node.y)
            else:
                t1 = (pos_node.x + ox, pos_node.y)
                t2 = (pos_node.x + ox, self.GND_Y)
        elif pos_is_gnd and not is_source:
            if is_g_type:
                # G pos=GND(out+): pin1(下)=GND → R0 natural
                t1 = (neg_node.x + ox, self.GND_Y)  # pin1(out+)=GND=下
                t2 = (neg_node.x + ox, neg_node.y)   # pin2(out-)=signal=上
            else:
                t1 = (neg_node.x + ox, self.GND_Y)
                t2 = (neg_node.x + ox, neg_node.y)
        elif is_source:
            # ソース: 信号ノードを上、GNDを下に固定
            if neg_is_gnd:
                signal_node = pos_node
                t1 = (signal_node.x + ox, self.TOP_Y)
                t2 = (signal_node.x + ox, self.GND_Y)
            elif pos_is_gnd:
                signal_node = neg_node
                t1 = (signal_node.x + ox, self.GND_Y)
                t2 = (signal_node.x, self.TOP_Y)
            else:
                t1 = (pos_node.x, pos_node.y)
                t2 = (neg_node.x, neg_node.y)
        else:
            t1 = (pos_node.x + ox, pos_node.y)
            t2 = (neg_node.x + ox, neg_node.y)

        # 方向と回転を決定
        dx = t2[0] - t1[0]
        dy = t2[1] - t1[1]

        if is_source:
            # ソースは常に垂直配置
            if comp.comp_type == ComponentType.VOLTAGE:
                rotation = 'R0'
            else:
                rotation = 'R180'
        elif is_g_type:
            # G素子: pin1(out+)=下(R0), t1=pin1位置
            # t1が下(GND_Y)ならR0, t1が上ならR180
            rotation = 'R0' if t1[1] >= t2[1] else 'R180'
        elif abs(dx) > abs(dy):
            # 水平配置
            rotation = 'R90' if dx > 0 else 'R270'
        elif abs(dy) > 0:
            # 垂直配置
            rotation = 'R0' if dy > 0 else 'R180'
        else:
            rotation = 'R0'

        # 4端子素子の処理 (E, G, SW, T with control terminals)
        is_4t = (comp.comp_type in (ComponentType.VCVS, ComponentType.VCCS,
                                     ComponentType.SWITCH, ComponentType.TLINE)
                 and comp.node_ctrl != '')
        if is_4t:
            t1_pos = (pos_node.x + ox, pos_node.y)
            if pos_is_gnd:
                t1_pos = (neg_node.x + ox, self.GND_Y)
            rotation = 'R0'

            sym_x, sym_y, p1, p2, p3, p4 = \
                calc_symbol_placement_4t(comp.comp_type, rotation, t1_pos)

            return PlacedComponent(
                component=comp,
                x=sym_x, y=sym_y, rotation=rotation,
                terminal1=p1, terminal2=p2,
                terminal3=p3, terminal4=p4,
            )

        # Opamp素子の処理
        if comp.comp_type == ComponentType.OPAMP:
            rotation = 'R0'
            # In+の目標座標（node_pos）
            t1_pos = (pos_node.x + ox, pos_node.y)

            if comp.node_out:
                # 5-pin opamp: In+ In- V+ V- OUT model
                sym_name = comp.value.lower() if comp.value else 'universalopamp2'
                result = calc_symbol_placement_5t(sym_name, rotation, t1_pos)
                sym_x, sym_y, p1, p2, p3, p4, p5 = result
                return PlacedComponent(
                    component=comp,
                    x=sym_x, y=sym_y, rotation=rotation,
                    terminal1=p1, terminal2=p2,
                    terminal3=p3, terminal4=p4,
                    terminal5=p5,
                )
            else:
                # 3-pin opamp: inv noninv out
                result = calc_symbol_placement_3t_opamp(rotation, t1_pos)
                sym_x, sym_y, p_inv, p_noninv, p_out = result
                return PlacedComponent(
                    component=comp,
                    x=sym_x, y=sym_y, rotation=rotation,
                    terminal1=p_inv, terminal2=p_noninv,
                    terminal3=p_out,
                )

        # 3端子素子の処理
        is_3t = comp.comp_type in (ComponentType.BJT, ComponentType.MOSFET,
                                    ComponentType.JFET)
        if is_3t:
            # 3端子: C/D を上（pos_node）、E/S を下（GND or neg_node）に配置
            # B/G は左に出る（R0配置の場合）

            # C/D 端子の目標座標
            t1_cd = (pos_node.x + ox, pos_node.y)
            if pos_is_gnd:
                t1_cd = (neg_node.x + ox, self.GND_Y)

            # R0 固定（縦配置）
            rotation = 'R0'

            sym_x, sym_y, actual_cd, actual_bg, actual_es = \
                calc_symbol_placement_3t(comp.comp_type, rotation, t1_cd)

            return PlacedComponent(
                component=comp,
                x=sym_x,
                y=sym_y,
                rotation=rotation,
                terminal1=actual_cd,
                terminal2=actual_es,
                terminal3=actual_bg,
            )

        # 2端子: シンボル位置を計算
        sym_x, sym_y, actual_t1, actual_t2 = calc_symbol_placement(
            comp.comp_type, rotation, t1, t2)

        return PlacedComponent(
            component=comp,
            x=sym_x,
            y=sym_y,
            rotation=rotation,
            terminal1=actual_t1,
            terminal2=actual_t2,
        )


# =============================================================================
# 3. AscGenerator - .ascファイル生成
# =============================================================================

class AscGenerator:
    """LTSpice .ascファイルジェネレータ"""

    # コンポーネント種別 → LTSpiceシンボル名
    SYMBOL_MAP = {
        ComponentType.RESISTOR: 'res',
        ComponentType.CAPACITOR: 'cap',
        ComponentType.INDUCTOR: 'ind',
        ComponentType.VOLTAGE: 'voltage',
        ComponentType.CURRENT: 'current',
        ComponentType.DIODE: 'diode',
        ComponentType.BJT: 'npn',
        ComponentType.MOSFET: 'nmos',
        ComponentType.JFET: 'njf',
        ComponentType.VCVS: 'e',
        ComponentType.VCCS: 'g',
        ComponentType.CCCS: 'f',
        ComponentType.CCVS: 'h',
        ComponentType.BEHAVIORAL: 'bv',
        ComponentType.SWITCH: 'sw',
        ComponentType.TLINE: 'tline',
        ComponentType.OPAMP: 'Opamps\\\\opamp',
    }

    # 回転別WINDOW設定
    WINDOW_CONFIGS = {
        'res': {
            'R90':  [('WINDOW 0 0 56 VBottom 2',), ('WINDOW 3 32 56 VTop 2',)],
            'R270': [('WINDOW 0 32 56 VTop 2',), ('WINDOW 3 0 56 VBottom 2',)],
        },
        'cap': {
            'R90':  [('WINDOW 0 0 32 VBottom 2',), ('WINDOW 3 32 32 VTop 2',)],
            'R270': [('WINDOW 0 0 32 VBottom 2',), ('WINDOW 3 32 32 VTop 2',)],
        },
        'ind': {
            'R270': [('WINDOW 0 32 56 VTop 2',), ('WINDOW 3 5 56 VBottom 2',)],
        },
        'current': {
            'R180': [('WINDOW 0 24 80 Left 2',), ('WINDOW 3 24 0 Left 2',)],
        },
    }

    def __init__(self):
        self.lines: List[str] = []
        # Optional .asy search dirs (set by NetlistToAsc.__init__).
        self.asy_search_dirs: List = []

    def generate(self, layouter: CircuitLayouter, parser: NetlistParser,
                 sheet_width: int = 0, sheet_height: int = 0) -> str:
        """ASCファイル内容を生成"""
        import tempfile
        from pathlib import Path
        from .asc_parser import AscParser, NetlistExtractor
        from ..topology import component_pins

        expected = [(c.raw_line, len(component_pins(c)), id(c)) for c in parser.components if c.raw_line]
        pin_counts = {'A': 8, 'W': 2}
        expected += [(d.text, pin_counts.get(d.text[0].upper(), 0), id(d))
                     for d in parser.directives if d.text[:1].isalpha()]
        raw_ids = set()

        def tokens(card, pins):
            words = re.findall(r'"[^"]*"|[^\s"]+', card)
            return (words[0], tuple("0" if w.casefold() == "gnd" else w.casefold() for w in words[1:pins + 1]),
                    tuple(words[pins + 1:]))

        models = self._local_model_types(parser)

        def forms(card, pins):
            # LTspice writes "M1 d g s MX" of a VDMOS as "M1 d g s s MX".
            yield tokens(card, pins)
            words = card.split()
            if (words[0][0] in 'Mm' and len(words) > 4
                    and models.get(words[4].casefold(), '').startswith('vdmos')):
                yield tokens(' '.join(words[:4] + words[3:]), 4)

        for attempt in range(3):
            if self.own_symbols is not None:
                self.own_symbols.clear()
            asc = self._generate(layouter, parser, sheet_width, sheet_height, raw_ids)
            dirs = self.asy_search_dirs
            if self.own_symbols:
                with tempfile.TemporaryDirectory() as folder:
                    for name, body in self.own_symbols.items():
                        (Path(folder) / name).write_text(body, encoding='utf-8', newline='\n')
                    parsed = AscParser(asy_search_dirs=[Path(folder), *dirs]).parse_string(asc)
                    extracted = NetlistExtractor(parsed).extract()
            else:
                parsed = AscParser(asy_search_dirs=dirs).parse_string(asc)
                extracted = NetlistExtractor(parsed).extract()
            recovered = NetlistParser('fragment').parse_string(extracted)
            cards = {}
            top_cards = [c.raw_line for c in recovered.components]
            top_cards += [d.text for d in recovered.directives if d.text[:1].isalpha()]
            for line in top_cards:
                cards.setdefault(line.split()[0], []).append(line)
            failed = set()
            for card, pins, ident in expected:
                candidates = cards.get(card.split()[0], [])
                match = next((line for line in candidates if any(form == tokens(line, len(form[1])) for form in forms(card, pins))), None)
                if match is None:
                    failed.add(ident)
                else:
                    candidates.remove(match)
            scoped_input = [d.text for d in parser.directives if d.scoped]
            recovered_directives = {d.text for d in recovered.directives}
            if any(block not in recovered_directives for block in scoped_input):
                raise ValueError('ASC readback changed a scoped SPICE directive')
            if not failed:
                return asc
            if attempt == 1:
                failed.update(ident for _, _, ident in expected)
            raw_ids.update(failed)
        raise ValueError('ASC readback changed a device card even after text fallback')

    def _generate(self, layouter, parser, sheet_width, sheet_height, raw_ids):
        self.lines = []

        placed = layouter.placed_components
        node_positions = layouter.node_positions
        model_types = self._local_model_types(parser)
        self._local_symbols: Dict[int, Tuple[str, str]] = {}
        self._universal_opamps: Dict[int, Tuple[str, str]] = {}
        self._own_subcircuits: Dict[int, Tuple[str, sheet_layout.Shape, str]] = {}
        # The body node of a MOSFET drawn with a fourth pin.
        self._bodies: Dict[int, str] = {}
        self._raw_directive_component_ids = {
            id(pc.component)
            for pc in placed
            if id(pc.component) in raw_ids
            or self._should_emit_as_raw_directive(pc, model_types, parser.directives)
        }

        self._forced_text = raw_ids
        drawn_sheet = self._readable_sheet(placed, parser)
        if drawn_sheet is None and (self._own_subcircuits or self._bodies):
            # The other layout does not place these.
            self._raw_directive_component_ids |= set(self._own_subcircuits) | set(self._bodies)
            self._own_subcircuits, self._bodies = {}, {}
            if self.own_symbols is not None:
                self.own_symbols.clear()
            drawn_sheet = self._readable_sheet(placed, parser)
        if drawn_sheet is not None:
            return drawn_sheet

        # シートサイズの自動計算
        if sheet_width == 0 or sheet_height == 0:
            sw, sh = self._calc_sheet_size(placed, node_positions)
            if sheet_width == 0:
                sheet_width = sw
            if sheet_height == 0:
                sheet_height = sh

        # ヘッダ
        self.lines.append('Version 4')
        self.lines.append(f'SHEET 1 {sheet_width} {sheet_height}')

        pins, pin_groups = self._fallback_pins(placed)
        wires = self._generate_wires(pins)
        flags = [(x, y, node) for node, points in self._flag_positions.items()
                 for x, y in points]
        if not sheet_layout.same_nodes(pins, wires, flags, pin_groups):
            # The stub layout could not isolate the intended nets.
            self._raw_directive_component_ids.update(id(pc.component) for pc in placed)
            wires, flags = [], []
        self.lines.extend(f'WIRE {a} {b} {c} {d}' for a, b, c, d in wires)
        self.lines.extend(f'FLAG {x} {y} {name}' for x, y, name in flags)
        placed_flags = set(flags)

        # シンボル（コンポーネント）
        for pc in placed:
            self._write_symbol(pc)

        directive_y = sheet_height - 100
        for i, text in enumerate(self._directive_texts(placed, parser)):
            self.lines.append(f'TEXT 0 {directive_y + i * 32} Left 2 {text}')

        # A文ディレクティブのノード名にFLAGを追加
        # (A文はコンポーネントとして配置されないため、ノードが未登録の場合がある)
        existing_flags = {f for _, _, f in placed_flags}
        flag_x = sheet_width - 200
        flag_y_start = directive_y - 100
        a_flag_count = 0
        for directive in parser.directives:
            text = directive.text
            if text and text[0].upper() == 'A':
                parts = text.split()
                if len(parts) >= 10:
                    # A-element: name pin1..pin8 model [params]
                    for node in parts[1:9]:
                        if (node != '0' and node.lower() != 'gnd'
                                and node not in existing_flags
                                and not node.startswith('NC_')):
                            y = flag_y_start - a_flag_count * 32
                            self.lines.append(f'FLAG {flag_x} {y} {node}')
                            existing_flags.add(node)
                            a_flag_count += 1

        return '\n'.join(self.lines)

    @staticmethod
    def _split_value_ac(comp: Component) -> tuple:
        """Split AC stimulus from value for voltage/current sources.

        LTspice .asc uses SYMATTR Value for DC/waveform and SYMATTR Value2
        for AC stimulus. In SPICE netlist they appear together:
            V1 n1 n2 SINE(0 1 1k) AC 1
        This splits them back:
            Value  = SINE(0 1 1k)   or  ""  (if DC=0)
            Value2 = AC 1
        """
        if comp.comp_type not in (ComponentType.VOLTAGE, ComponentType.CURRENT):
            return comp.value, ''

        val = comp.value
        if not val:
            return val, ''

        # Find " AC " (case-insensitive) not inside parentheses
        val_upper = val.upper()
        # Check for AC at various positions
        import re
        # Match AC followed by value, but not inside SINE/PULSE/etc parentheses
        m = re.search(r'\s+AC\s+', val_upper)
        if m:
            # Check we're not inside parentheses
            before = val[:m.start()]
            paren_depth = before.count('(') - before.count(')')
            if paren_depth == 0:
                dc_part = val[:m.start()].strip()
                ac_part = val[m.start():].strip()
                return dc_part, ac_part

        # Also handle standalone "AC" at the beginning: "AC 1"
        if val_upper.startswith('AC ') or val_upper == 'AC':
            return '', val

        return val, ''

    @staticmethod
    def _subckt_pins(comp: Component) -> List[str]:
        """Return positional pins for an X-subcircuit invocation."""
        return [
            p for p in [comp.node_pos, comp.node_neg] + list(comp.extra_nodes)
            if p
        ]

    def _subckt_terminal_offsets(self, comp: Component, rotation: str):
        """Look up .asy terminal offsets for a subcircuit symbol, if present."""
        if comp.comp_type != ComponentType.SUBCIRCUIT:
            return None
        sym_name = self._symbol_name(comp) if comp.value else ''
        pins = self._subckt_pins(comp)
        if not sym_name or not pins:
            return None
        from .asc_parser import AsyParser as _AsyParser  # noqa: E402
        if _AsyParser.get_symbol_attr(sym_name, 'Prefix', self.asy_search_dirs or None).upper() != 'X':
            return None
        # A gap in the pin numbers is a pin only the netlist has.
        orders = [pin.spice_order for pin in _AsyParser.find_and_parse(
            sym_name, self.asy_search_dirs or None) or []]
        if any(orders) and sorted(orders) != list(range(1, len(orders) + 1)):
            return None
        return _AsyParser.get_terminal_offsets(
            sym_name,
            rotation,
            search_dirs=self.asy_search_dirs or None,
        )

    def _universal_opamp(
        self, comp: Component, directives: List[SpiceDirective]
    ) -> Optional[Tuple[str, str]]:
        """``(symbol, parameters)`` of an X line that calls LTspice's own
        universal op-amp, whose symbols are not named as their subcircuits.

        None when the sheet would not say what the line says: the model must
        come from LTspice's file, and the symbol must be there.
        """
        from .asc_parser import AsyParser
        name = self._UNIVERSAL_OPAMPS.get((comp.value or '').lower())
        line = re.split(r'\s+', comp.raw_line.strip(), maxsplit=7)
        if (name is None or ';' in comp.raw_line or '"' in comp.raw_line
                or len(line) < 7 or line[6].lower() != comp.value.lower()
                or len(self._subckt_pins(comp)) != 5):
            return None
        texts = [d.text.strip().lower() for d in directives]
        own = {f'.{verb} {file}' for verb in ('lib', 'inc', 'include')
               for file in ('universalopamp.lib', f'{name.lower()}.lib')}
        if not any(' '.join(t.split()) in own for t in texts):
            return None
        # The call must be read from that file and no other.
        if any(re.search(rf'\.subckt\s+{re.escape(comp.value.lower())}\b', t) for t in texts):
            return None
        dirs = self.asy_search_dirs or None
        if (AsyParser.get_symbol_attr(name, 'SpiceModel', dirs) or '').lower() != comp.value.lower():
            return None
        return name, line[7] if len(line) > 7 else ''

    @staticmethod
    def _reads_inside(comp: Component, directives: List[SpiceDirective]) -> bool:
        """Whether a directive names something inside ``comp``: LTspice
        gives a drawn part's netlist line another name than its own."""
        inside = re.compile(rf'\b{re.escape(comp.name)}[:.]', re.IGNORECASE)
        return any(inside.search(d.text) for d in directives)

    def _own_subcircuit(
        self, comp: Component, directives: List[SpiceDirective]
    ) -> Optional[Tuple[str, sheet_layout.Shape, str]]:
        """``(symbol, shape, parameters)`` of an X line that calls a
        subcircuit of this netlist, when the caller takes symbol files."""
        if self.own_symbols is None:
            return None
        line = comp.raw_line.split()
        pins = self._subckt_pins(comp)
        at = 1 + len(pins)
        # A name LTspice may read as a path, or a file cannot have, stays text.
        if (any(c in comp.raw_line for c in '";') or len(line) <= at
                or not re.fullmatch(r'\w+', comp.value, re.ASCII) or line[at] != comp.value):
            return None
        heads = [
            d.text.split('\\n')[0].split() for d in directives
            if re.match(rf'\.subckt\s+{re.escape(comp.value)}(\s|$)', d.text.strip(),
                        re.IGNORECASE)
        ]
        if len(heads) != 1:
            return None
        ports = []
        for token in heads[0][2:]:
            if '=' in token or token.lower() == 'params:':
                break
            ports.append(token)
        if len(ports) != len(pins) or not ports:
            return None
        symbol = f'sub_{comp.value.lower()}'
        left = (len(ports) + 1) // 2
        sides = (ports[:left], ports[left:])
        letters = sum(max((sheet_layout.text_width(p) for p in side), default=0) for side in sides)
        half = 32 * math.ceil(max(128, letters + 64) / 64)
        tall = 32 * max(len(side) for side in sides)
        places = [(-half, 32 * i) for i in range(len(sides[0]))]
        places += [(half, 32 * i) for i in range(len(sides[1]))]
        box = (-half, -32, half, tall)
        text = ['Version 4', 'SymbolType BLOCK',
                f'RECTANGLE Normal {box[0]} {box[1]} {box[2]} {box[3]}',
                f'WINDOW 0 0 {box[1]} Bottom 2', f'WINDOW 3 0 {box[3]} Top 2',
                'SYMATTR Prefix X', f'SYMATTR Value {comp.value}']
        for order, ((px, py), port) in enumerate(zip(places, ports), 1):
            text += [f'PIN {px} {py} {"LEFT" if px < 0 else "RIGHT"} 8',
                     f'PINATTR PinName {port}', f'PINATTR SpiceOrder {order}']
        self.own_symbols[f'{symbol}.asy'] = '\n'.join(text) + '\n'
        shape = sheet_layout.Shape(
            tuple(places), 'L' * len(sides[0]) + 'R' * len(sides[1]), box, ('R0',)
        )
        return symbol, shape, ' '.join(line[at + 1:])

    # LTspice's symbols of its A devices, the plainest first.
    _A_SYMBOLS = {
        'and': ('and',), 'or': ('or',), 'xor': ('xor',), 'buf': ('buf1', 'inv', 'buf'),
        'schmitt': ('schmtbuf', 'schmtinv', 'diffschmtbuf', 'diffschmtinv', 'schmitt',
                    'diffschmitt'),
        'dflop': ('dflop',), 'srflop': ('srflop',), 'counter': ('counter',),
        'phasedet': ('phidet',), 'samplehold': ('sample',),
        'modulator': ('modulate', 'modulate2'), 'ota': ('ota', 'MOTA', 'MOTA3', 'MOTA8'),
    }

    def _a_device(self, text: str) -> Optional[Tuple[str, sheet_layout.Part, List[str]]]:
        """``(symbol, part, attribute lines)`` that draw an A line. Pins at
        node 0 are left open, which LTspice writes as node 0."""
        from .asc_parser import AsyParser
        line = text.split()
        if len(line) < 10 or any(c in text for c in '";') or '\n' in text:
            return None
        nodes = {i: n for i, n in enumerate(line[1:9], 1) if n != '0' and n.lower() != 'gnd'}
        dirs = self.asy_search_dirs or None
        for symbol in self._A_SYMBOLS.get(line[9].lower(), ()):
            found = AsyParser.find_and_parse(symbol, dirs) or []
            pins = {p.spice_order: (p.x, p.y) for p in found}
            if (not nodes or len(pins) != len(found) or not set(nodes) <= set(pins)
                    or AsyParser.get_symbol_attr(symbol, 'SpiceModel', dirs).lower()
                    != line[9].lower()):
                continue
            shape = self._open_shape(pins, sorted(nodes))
            if shape is None:
                continue
            extra = ' '.join(line[10:])
            attributes = [f'SYMATTR InstName {line[0]}']
            if extra:
                attributes.append(f'SYMATTR Value {extra}')
            part = sheet_layout.Part(
                shape, tuple(nodes[i] for i in sorted(nodes)), line[0], extra
            )
            return symbol, part, attributes
        return None

    @staticmethod
    def _open_shape(
        pins: Dict[int, Tuple[int, int]], used: List[int]
    ) -> Optional[sheet_layout.Shape]:
        """A symbol of which only the ``used`` pins are wired."""
        if any(x % 16 or y % 16 for x, y in pins.values()):
            return None
        xs, ys = [x for x, _ in pins.values()], [y for _, y in pins.values()]
        left, top, right, bottom = min(xs), min(ys), max(xs), max(ys)
        faces = {}
        for i in used:
            x, y = pins[i]
            faces[i] = min((x - left, 0, 'L'), (right - x, 1, 'R'),
                           (y - top, 2, 'U'), (bottom - y, 3, 'D'))[2]
        # A pin may stand short of its side; nothing is drawn beyond it there.
        box = (
            max([pins[i][0] for i in used if faces[i] == 'L'], default=left),
            max([pins[i][1] for i in used if faces[i] == 'U'], default=top),
            min([pins[i][0] for i in used if faces[i] == 'R'], default=right),
            min([pins[i][1] for i in used if faces[i] == 'D'], default=bottom),
        )
        if box[0] >= box[2] or box[1] >= box[3]:
            return None
        return sheet_layout.Shape(
            tuple(pins[i] for i in used), ''.join(faces[i] for i in used), box, ('R0',),
            tuple(p for i, p in pins.items() if i not in used),
        )

    def _should_emit_subckt_as_raw_directive(
        self, pc: PlacedComponent, directives: List[SpiceDirective]
    ) -> bool:
        """Prefer lossless raw X-lines when a matching .asy is unavailable.

        A generic unknown SYMBOL plus estimated pins can corrupt the X-line by
        inventing extra nodes. When we do not have the symbol definition, the
        simulation-correct representation is an LTspice SPICE directive.
        """
        comp = pc.component
        if comp.comp_type != ComponentType.SUBCIRCUIT or not comp.raw_line:
            return False
        if self._reads_inside(comp, directives):
            return True
        own = self._own_subcircuit(comp, directives)
        if own is not None:
            self._own_subcircuits[id(comp)] = own
            return False
        found = self._universal_opamp(comp, directives)
        if found is not None:
            self._universal_opamps[id(comp)] = found
        pins = self._subckt_pins(comp)
        offsets = self._subckt_terminal_offsets(comp, pc.rotation)
        return not offsets or len(offsets) != len(pins)

    # LTspice's universal op-amps: subcircuit -> symbol.
    _UNIVERSAL_OPAMPS = {
        'level1': 'UniversalOpAmp1', 'level2': 'UniversalOpAmp2',
        'level3a': 'UniversalOpAmp3a', 'level3b': 'UniversalOpAmp3b',
        'level4': 'UniversalOpAmp4', 'level5': 'UniversalOpAmp5',
    }

    own_symbols: Optional[Dict[str, str]] = None

    # Parts a sheet may have and still be drawn by sheet_layout.
    READABLE_LIMIT = 80

    def _symbol_attr(self, comp: Component, attr: str) -> str:
        from .asc_parser import AsyParser
        return AsyParser.get_symbol_attr(self._symbol_name(comp), attr, self.asy_search_dirs or None)

    def _subckt_shape(self, comp: Component) -> Optional[sheet_layout.Shape]:
        """The library symbol of an X part, as the sheet layout places it."""
        from .asc_parser import AsyParser
        pins = self._subckt_terminal_offsets(comp, 'R0')
        if not pins or len(pins) != len(self._subckt_pins(comp)):
            return None
        if any(x % 16 or y % 16 for x, y in pins):
            return None
        xs, ys = [x for x, _ in pins], [y for _, y in pins]
        box = (min(xs), min(ys), max(xs), max(ys))
        # Pins stand on the body or outside it; the body may reach past them.
        for x0, y0, x1, y1 in AsyParser.get_symbol_rectangles(
            self._symbol_name(comp), self.asy_search_dirs or None
        ):
            box = (min(box[0], x0), min(box[1], y0), max(box[2], x1), max(box[3], y1))
        faces = ''
        for x, y in pins:
            side = min(((x - box[0], 0, 'L'), (box[2] - x, 1, 'R'),
                        (y - box[1], 2, 'U'), (box[3] - y, 3, 'D')))
            faces += side[2]
        return sheet_layout.Shape(tuple(pins), faces, box, ('R0',))

    def _pin_nodes(self, comp: Component) -> Tuple[str, ...]:
        if comp.comp_type == ComponentType.SUBCIRCUIT:
            return tuple(self._subckt_pins(comp))
        if comp.comp_type in (ComponentType.BJT, ComponentType.MOSFET, ComponentType.JFET):
            nodes = (comp.node_pos, comp.node_ctrl, comp.node_neg)
            if id(comp) in self._bodies:
                nodes += (self._bodies[id(comp)],)
            return nodes
        return tuple(n for n in (comp.node_pos, comp.node_neg, comp.node_ctrl,
                                 comp.node_ctrl2, comp.node_out) if n)

    def _symbol_pins(self, symbol: str, x: int, y: int, turn: str):
        from .asc_parser import AscParser, AscSymbol
        kind = symbol.replace(chr(92), '/').split('/')[-1].lower()
        parser = AscParser(asy_search_dirs=self.asy_search_dirs)
        return parser.get_component_terminals(
            AscSymbol(kind, x, y, turn, symbol_path=symbol)) or ()

    def _fallback_pins(self, placed):
        pins = {}
        owners = {}
        pin_groups = {}
        for pc in placed:
            comp = pc.component
            if self._is_raw_directive_component(comp):
                continue
            nodes = self._pin_nodes(comp)
            points = self._symbol_pins(self._symbol_name(comp), pc.x, pc.y, pc.rotation)
            if len(points) != len(nodes):
                self._raw_directive_component_ids.add(id(comp))
                continue
            pin_groups[id(comp)] = points
            for point, node in zip(points, nodes):
                if point in pins and pins[point] != node:
                    self._raw_directive_component_ids.update((owners[point], id(comp)))
                pins[point] = node
                owners[point] = id(comp)
        active = {point: node for point, node in pins.items()
                  if owners[point] not in self._raw_directive_component_ids}
        groups = [points for owner, points in pin_groups.items()
                  if owner not in self._raw_directive_component_ids]
        return active, groups

    def _sheet_part(self, pc: PlacedComponent) -> Optional[sheet_layout.Part]:
        """``pc`` for the sheet layout, or None when its symbol is not known there."""
        comp = pc.component
        name = self._symbol_name(comp).replace('\\', '/').split('/')[-1].lower()
        if name.startswith('universalopamp'):
            name = 'universalopamp2'
        elif name.startswith(('lt1001', 'lt1028')):
            name = 'lt1001'
        shape = sheet_layout.SHAPES.get(name)
        if comp.comp_type == ComponentType.SUBCIRCUIT:
            own = self._own_subcircuits.get(id(comp))
            shape = own[1] if own is not None else self._subckt_shape(comp)
            if shape is None:
                return None
        elif shape is None:
            return None
        nodes = self._pin_nodes(comp)
        if len(nodes) != len(shape.pins):
            return None
        drawn = self._local_symbols.get(id(comp))
        value = drawn[1] if drawn is not None else comp.value
        if comp.comp_type == ComponentType.OPAMP:
            value = ''
        return sheet_layout.Part(
            shape=shape,
            nodes=tuple('0' if n == '0' or n.lower() == 'gnd' else n for n in nodes),
            name=comp.name,
            value=value,
            source=comp.comp_type in (ComponentType.VOLTAGE, ComponentType.CURRENT),
        )

    def _directive_texts(self, placed, parser, excluded=()):
        texts = [(pc.component.line_index, _encode_directive(pc.component.raw_line)) for pc in placed
                 if self._is_raw_directive_component(pc.component)]
        texts += [(d.line_index, d.text if d.scoped else _encode_directive(d.text)) for d in parser.directives
                  if d.text and id(d) not in excluded]
        texts = [(index, '!' + text) for index, text in texts]
        texts.extend((index, ';' + _encode_directive(text)) for index, text in parser.warning_comments)
        return [text for _, text in sorted(texts)]

    def _readable_sheet(self, placed: List[PlacedComponent],
                        parser: NetlistParser) -> Optional[str]:
        """The sheet with its parts wired, or None when it cannot be drawn so."""
        self.last_sheet = None
        drawn = [pc for pc in placed if not self._is_raw_directive_component(pc.component)]
        devices, gates = [], set()
        for d in parser.directives:
            device = self._a_device(d.text) if d.text[:1].upper() == 'A' and id(d) not in self._forced_text else None
            if device is not None:
                devices.append(device)
                gates.add(id(d))
        if not drawn or len(drawn) + len(devices) > self.READABLE_LIMIT:
            return None
        parts = []
        for pc in drawn:
            part = self._sheet_part(pc)
            if part is None:
                return None
            parts.append(part)
        parts += [part for _symbol, part, _lines in devices]
        # LTspice reads node names without case; one net cannot have two labels.
        names = {n for part in parts for n in part.nodes}
        if len({n.lower() for n in names}) != len(names):
            return None
        sheet = sheet_layout.draw_sheet(parts)
        if sheet is None:
            return None
        actual = {}
        pin_groups = []
        for index, (part, at) in enumerate(zip(parts, sheet.parts)):
            if index < len(drawn):
                comp = drawn[index].component
                symbol = self._symbol_name(comp)
                if id(comp) in self._own_subcircuits:
                    points = tuple((at.x + x, at.y + y) for x, y in
                                   (sheet_layout._turned(p, at.turn) for p in part.shape.pins))
                else:
                    points = self._symbol_pins(symbol, at.x, at.y, at.turn)
            else:
                symbol = devices[index - len(drawn)][0]
                all_points = set(self._symbol_pins(symbol, at.x, at.y, at.turn))
                points = tuple((at.x + x, at.y + y) for x, y in
                               (sheet_layout._turned(p, at.turn) for p in part.shape.pins))
                if not set(points) <= all_points:
                    return None
                if any(sheet_layout._on(pin, wire)
                       for pin in all_points - set(points) for wire in sheet.wires):
                    return None
            pin_groups.append(points)
            if len(points) != len(part.nodes):
                return None
            for point, node in zip(points, part.nodes):
                if point in actual and actual[point] != node:
                    return None
                actual[point] = node
        if not sheet_layout.same_nodes(actual, sheet.wires, sheet.flags, pin_groups):
            return None
        # What was drawn, for netlist_to_schemdraw: each part's symbol kind.
        kinds = [self._symbol_name(pc.component).replace('\\', '/').split('/')[-1].lower()
                 for pc in drawn]
        kinds += [symbol.lower() for symbol, _part, _lines in devices]
        self.last_sheet = (kinds, parts, sheet)

        lines = [f'WIRE {a} {b} {c} {d}' for a, b, c, d in sheet.wires]
        lines += [f'FLAG {x} {y} {name}' for x, y, name in sheet.flags]
        for pc, at in zip(drawn, sheet.parts):
            lines.append(f'SYMBOL {self._symbol_name(pc.component)} {at.x} {at.y} {at.turn}')
            lines += at.windows
            self.lines = []
            self._write_attributes(pc.component)
            lines += self.lines
        for (symbol, _part, attributes), at in zip(devices, sheet.parts[len(drawn):]):
            lines.append(f'SYMBOL {symbol} {at.x} {at.y} {at.turn}')
            lines += at.windows + attributes
        left, _top, right, bottom = sheet.bounds
        texts = self._directive_texts(placed, parser, gates)
        for pc in drawn:
            own = self._own_subcircuits.get(id(pc.component))
            found = self._universal_opamps.get(id(pc.component)) or (
                own if own is None or not own[2] else (own[0], own[2]))
            if found is not None and len(found) == 2:
                note = ' '.join([pc.component.name, pc.component.value, found[1]]).strip()
                texts.insert(0, ';' + note)
        y = snap(bottom + 64)
        for text in texts:
            lines.append(f'TEXT {snap(left)} {y} Left 2 {text}')
            y += 32 * (text.count('\\n') + 1)
        width = max(880, snap(right + 100))
        height = max(680, snap(y + 100))
        return '\n'.join(['Version 4', f'SHEET 1 {width} {height}', *lines])

    @staticmethod
    def _local_model_types(parser: NetlistParser) -> Dict[str, str]:
        """Each local ``.model`` name with its type, both in lower case.

        VDMOS takes its polarity from the ``pchan`` flag, so a p-channel one is
        given as ``vdmos_p``. An ``ako:`` model names another model where the
        type stands, so its type names no symbol.
        """
        types: Dict[str, str] = {}
        for directive in parser.directives:
            match = re.match(
                r"\s*\.model\s+([^\s(]+)\s*\(?\s*([^\s()]*)(.*)",
                directive.text, re.IGNORECASE | re.DOTALL,
            )
            if not match:
                continue
            kind = match.group(2).lower()
            if kind == 'vdmos' and re.search(r'\bpchan\b', match.group(3), re.IGNORECASE):
                kind = 'vdmos_p'
            types[match.group(1).lower()] = kind
        return types

    # Symbol that stands for a device with a local model, by model type. Each
    # has the pins of the generic symbol the layout placed.
    _LOCAL_MODEL_SYMBOLS = {
        ComponentType.DIODE: {'d': 'diode'},
        ComponentType.BJT: {'npn': 'npn', 'pnp': 'pnp'},
        ComponentType.JFET: {'njf': 'njf', 'pjf': 'pjf'},
        ComponentType.MOSFET: {
            'nmos': 'nmos', 'pmos': 'pmos', 'vdmos': 'nmos', 'vdmos_p': 'pmos',
        },
    }
    _DIODE_SYMBOLS = {'diode', 'schottky', 'zener'}
    # LTspice writes these models itself beside such a symbol.
    _BUILT_IN_MODELS = {'d', 'npn', 'pnp', 'nmos', 'pmos', 'njf', 'pjf'}

    def _local_model_symbol(
        self, comp: Component, model_types: Dict[str, str]
    ) -> Optional[Tuple[str, str]]:
        """``(symbol, value)`` drawing ``comp`` without losing anything.

        None when no symbol says what the line says: LTspice ties the body of
        its three-pin MOSFET to the source and the substrate of its three-pin
        BJT to ground. A MOSFET with its body elsewhere takes the four-pin
        symbol; a BJT with its substrate elsewhere stays text.

        Beside such a symbol LTspice also loads its library of parts, and it
        refuses to run when a local model has a part's name. Every part in the
        library has a digit in its name (2565 of 2565 in LTspice 26.1.1), so a
        model whose name has one stays text, on every machine alike.
        """
        if ';' in comp.raw_line:
            return None
        parts = comp.raw_line.split()
        first = 3 if comp.comp_type == ComponentType.DIODE else 4
        model_at = next(
            (i for i in (first, first + 1)
             if i < len(parts) and parts[i].lower() in model_types),
            None,
        )
        if model_at is None:
            return None
        model_name = parts[model_at].lower()
        if model_name in self._BUILT_IN_MODELS or re.search(r'\d', model_name):
            return None
        kind = model_types[model_name]
        extra = parts[first:model_at]
        if comp.comp_type == ComponentType.MOSFET:
            # LTspice writes the source as the body; a VDMOS may leave it out.
            kept = extra == [parts[3]] or (not extra and kind.startswith('vdmos'))
            if not kept and len(extra) == 1 and kind in ('nmos', 'pmos') and not comp.symbol_hint:
                self._bodies[id(comp)] = comp.extra_nodes[0]
                return f'{kind}4', ' '.join(parts[model_at:])
        elif comp.comp_type == ComponentType.BJT:
            kept = not extra
        else:
            kept = not extra
        symbol = self._LOCAL_MODEL_SYMBOLS[comp.comp_type].get(kind)
        if not kept or symbol is None:
            return None
        hint = comp.symbol_hint.lower()
        if hint and hint != symbol:
            if comp.comp_type != ComponentType.DIODE or hint not in self._DIODE_SYMBOLS:
                return None
            symbol = hint
        return symbol, ' '.join(parts[model_at:])

    def _should_emit_as_raw_directive(
        self,
        pc: PlacedComponent,
        model_types: Dict[str, str],
        directives: List[SpiceDirective],
    ) -> bool:
        comp = pc.component
        if self._should_emit_subckt_as_raw_directive(pc, directives):
            return True
        if (comp.comp_type == ComponentType.SUBCIRCUIT
                and id(comp) not in self._own_subcircuits
                and id(comp) not in self._universal_opamps
                and any('=' in token for token in comp.raw_line.split())):
            return True
        if not comp.raw_line:
            return False
        if comp.comp_type in (ComponentType.VCVS, ComponentType.VCCS) and (
            not comp.node_ctrl or _behavioral_source(' '.join(comp.raw_line.split()[3:]))
        ):
            return True
        if comp.comp_type not in {
            ComponentType.BJT,
            ComponentType.MOSFET,
            ComponentType.JFET,
            ComponentType.DIODE,
        }:
            return False
        if not {t.lower() for t in comp.raw_line.split()[3:]} & model_types.keys():
            if comp.comp_type == ComponentType.MOSFET:
                return bool(comp.extra_nodes and (
                    comp.extra_nodes[0].casefold() != comp.node_neg.casefold()
                    or (comp.value and not comp.symbol_hint)
                ))
            if comp.comp_type == ComponentType.BJT:
                return bool(comp.extra_nodes or len(comp.raw_line.split()) > 5)
            return bool(comp.extra_nodes)
        drawn = self._local_model_symbol(comp, model_types)
        if drawn is None:
            return True
        self._local_symbols[id(comp)] = drawn
        return False

    def _is_raw_directive_component(self, comp: Component) -> bool:
        return id(comp) in getattr(self, '_raw_directive_component_ids', set())

    # Opampモデル名 → LTSpiceシンボルパス
    OPAMP_SYMBOL_MAP = {
        'opamp':            'Opamps\\\\opamp',
        'universalopamp':   'Opamps\\\\UniversalOpamp',
        'universalopamp1':  'Opamps\\\\UniversalOpamp1',
        'universalopamp2':  'Opamps\\\\UniversalOpamp2',
        'universalopamp3':  'Opamps\\\\UniversalOpamp3',
        'universalopamp3a': 'Opamps\\\\UniversalOpamp3a',
        'universalopamp3b': 'Opamps\\\\UniversalOpamp3b',
        'universalopamp4':  'Opamps\\\\UniversalOpamp4',
        'universalopamp5':  'Opamps\\\\UniversalOpamp5',
        'lt1001':           'Opamps\\\\LT1001',
        'lt1001a':          'Opamps\\\\LT1001A',
        'lt1028':           'Opamps\\\\LT1028',
        'lt1028a':          'Opamps\\\\LT1028A',
    }

    def _symbol_name(self, comp: Component) -> str:
        """The LTspice symbol ``comp`` is drawn with."""
        if comp.comp_type == ComponentType.SUBCIRCUIT:
            own = getattr(self, '_own_subcircuits', {}).get(id(comp))
            if own is not None:
                return own[0]
            found = getattr(self, '_universal_opamps', {}).get(id(comp))
            return found[0] if found is not None else comp.value or 'res'
        sym_name = self.SYMBOL_MAP.get(comp.comp_type, 'res')

        # `* @sym=<kind>` hint takes priority for any class — restores
        # variants like ind2, schottky, polcap, pnp, npn3, etc.
        if comp.symbol_hint:
            sym_name = comp.symbol_hint
        elif comp.comp_type == ComponentType.TLINE and comp.name[:1].upper() == 'O':
            sym_name = 'ltline'
        elif comp.comp_type == ComponentType.BEHAVIORAL and re.match(r'I\s*=', comp.value, re.I):
            sym_name = 'bi'

        # PNP/PMOS/PJF 判定: モデル名に "pnp"/"pmos"/"pjf" が含まれるか、
        # または名前のプレフィックスから推定
        # NOTE: when symbol_hint is set, trust it and skip the model-name
        # heuristic (which is lossy by definition).
        if comp.comp_type == ComponentType.BJT and not comp.symbol_hint:
            val_lower = (comp.value or '').lower()
            if 'pnp' in val_lower or comp.name.upper().startswith('QP'):
                sym_name = 'pnp'
        elif comp.comp_type == ComponentType.MOSFET and not comp.symbol_hint:
            val_lower = (comp.value or '').lower()
            if 'pmos' in val_lower or 'pch' in val_lower:
                sym_name = 'pmos'
        elif comp.comp_type == ComponentType.JFET and not comp.symbol_hint:
            val_lower = (comp.value or '').lower()
            if 'pjf' in val_lower:
                sym_name = 'pjf'
        elif comp.comp_type == ComponentType.OPAMP and not comp.symbol_hint:
            val_lower = (comp.value or '').lower()
            sym_name = self.OPAMP_SYMBOL_MAP.get(
                val_lower, 'Opamps\\\\UniversalOpamp2')
        elif (comp.comp_type in (ComponentType.VCVS, ComponentType.VCCS)
                and not comp.symbol_hint):
            # E/G without control terminals → use bv/bi (2-pin behavioral)
            # to avoid floating nc_ pins on the 4-pin g/e symbol
            if not comp.node_ctrl:
                if comp.comp_type == ComponentType.VCVS:
                    sym_name = 'bv'
                else:
                    sym_name = 'bi'

        drawn = getattr(self, '_local_symbols', {}).get(id(comp))
        if drawn is not None:
            return drawn[0]
        return sym_name

    def _write_symbol(self, pc: PlacedComponent):
        """コンポーネントシンボルを書き出す"""
        comp = pc.component
        if self._is_raw_directive_component(comp):
            return
        sym_name = self._symbol_name(comp)
        drawn = getattr(self, '_local_symbols', {}).get(id(comp))

        self.lines.append(f'SYMBOL {sym_name} {pc.x} {pc.y} {pc.rotation}')

        # WINDOW設定
        win_config = self.WINDOW_CONFIGS.get(sym_name, {}).get(pc.rotation)
        if win_config:
            for win_lines in win_config:
                for wl in win_lines:
                    self.lines.append(wl)

        self._write_attributes(comp)

    def _write_attributes(self, comp: Component):
        if comp.comp_type == ComponentType.SUBCIRCUIT:
            name = comp.name[2:] if comp.name.startswith('X§') else comp.name
            self.lines.append(f'SYMATTR InstName {name}')
            own = getattr(self, '_own_subcircuits', {}).get(id(comp))
            if own is not None:
                self.lines.append(f'SYMATTR Value {comp.value}')
                if own[2]:
                    self.lines.append(f'SYMATTR SpiceLine {own[2]}')
                return
            found = getattr(self, '_universal_opamps', {}).get(id(comp))
            if found is not None:
                # The symbol's own parameters differ from the subcircuit's, so
                # every one of its lines is replaced. "" empties a line.
                for attr, text in (('SpiceModel', comp.value), ('Value2', found[1]), ('SpiceLine', ''), ('SpiceLine2', '')):
                    self.lines.append(f'SYMATTR {attr} {text or chr(34) * 2}')
                return
            # A library symbol's SpiceModel names the file of its model. Over
            # it, the subcircuit's name would be read as that file.
            if comp.value and not self._symbol_attr(comp, 'SpiceModel'):
                self.lines.append(f'SYMATTR SpiceModel {comp.value}')
            return
        drawn = getattr(self, '_local_symbols', {}).get(id(comp))
        self.lines.append(f'SYMATTR InstName {comp.name}')
        if comp.comp_type == ComponentType.OPAMP:
            # Write SpiceModel for opamp/subcircuit so re-extraction preserves model name
            if comp.value:
                val_lower = comp.value.lower()
                if val_lower not in self.OPAMP_SYMBOL_MAP:
                    self.lines.append(f'SYMATTR SpiceModel {comp.value}')
        elif drawn is not None:
            self.lines.append(f'SYMATTR Value {drawn[1]}')
        elif not comp.value:
            self.lines.append('SYMATTR Value ""')
        else:
            value, value2 = self._split_value_ac(comp)
            if value:
                self.lines.append(f'SYMATTR Value {value}')
            if value2:
                if not value:
                    # AC-only source: promote Value2 to Value
                    self.lines.append(f'SYMATTR Value {value2}')
                else:
                    self.lines.append(f'SYMATTR Value2 {value2}')

    def _generate_wires(self, pins: Dict[Tuple[int, int], str]) -> List[Tuple[int, int, int, int]]:
        """Place one labelled stub at each actual symbol pin."""
        wires = []
        wire_set = set()
        self._flag_positions = {}
        node_pins = {}
        for point, node in pins.items():
            node_pins.setdefault(node, []).append(point)

        # 全ピン座標と全ワイヤセグメントを追跡
        all_pin_coords = set()
        for pts in node_pins.values():
            all_pin_coords.update(pts)

        # スタブ端点とワイヤセグメントの追跡（T字接続回避）
        occupied_points = set(all_pin_coords)
        placed_segments: List[Tuple[int, int, int, int]] = []

        def point_on_segment(px, py, x1, y1, x2, y2):
            """点(px,py)がワイヤ(x1,y1)-(x2,y2)上にあるか（端点除く）"""
            if y1 == y2 == py:  # 水平
                return min(x1, x2) < px < max(x1, x2)
            if x1 == x2 == px:  # 垂直
                return min(y1, y2) < py < max(y1, y2)
            return False

        def is_safe_stub(pt, stub_end):
            """スタブ端点が既存ワイヤ上にないか確認"""
            if stub_end in occupied_points:
                return False
            # スタブ端点が既存ワイヤセグメントの中間にないか
            for seg in placed_segments:
                if point_on_segment(stub_end[0], stub_end[1], *seg):
                    return False
            # 新スタブワイヤが既存のスタブ端点を通過しないか
            for seg_end in occupied_points - {pt}:
                if point_on_segment(seg_end[0], seg_end[1],
                                   pt[0], pt[1], stub_end[0], stub_end[1]):
                    return False
            return True

        for node_name, pins in node_pins.items():
            unique_pts = list(dict.fromkeys(pins))
            flag_pts = []

            for pt in unique_pts:
                stub_end = None
                for dx, dy in [(0, 16), (0, -16), (-16, 0), (16, 0),
                               (0, 32), (0, -32), (-32, 0), (32, 0)]:
                    candidate = (pt[0] + dx, pt[1] + dy)
                    if is_safe_stub(pt, candidate):
                        stub_end = candidate
                        break
                if stub_end is None:
                    stub_end = (pt[0], pt[1] + 16)  # fallback

                w = (pt[0], pt[1], stub_end[0], stub_end[1])
                if w not in wire_set:
                    wire_set.add(w)
                    wires.append(w)
                    placed_segments.append(w)
                occupied_points.add(stub_end)
                flag_pts.append(stub_end)

            self._flag_positions[node_name] = flag_pts

        return wires

    def _calc_sheet_size(self, placed: List[PlacedComponent],
                          node_positions: Dict[str, NodePosition]
                          ) -> Tuple[int, int]:
        """シートサイズを自動計算"""
        max_x = 400
        max_y = 400
        min_x = 0
        min_y = 0

        for pc in placed:
            max_x = max(max_x, pc.x + 200, pc.terminal1[0] + 100,
                       pc.terminal2[0] + 100)
            max_y = max(max_y, pc.y + 200, pc.terminal1[1] + 100,
                       pc.terminal2[1] + 100)
            min_x = min(min_x, pc.x, pc.terminal1[0], pc.terminal2[0])
            min_y = min(min_y, pc.y, pc.terminal1[1], pc.terminal2[1])

        for pos in node_positions.values():
            max_x = max(max_x, pos.x + 200)
            max_y = max(max_y, pos.y + 200)

        # ディレクティブ用スペース
        max_y += 150

        # 最小サイズ
        max_x = max(max_x, 880)
        max_y = max(max_y, 680)

        return (snap(max_x), snap(max_y))


# =============================================================================
# 4. NetlistToAsc - 統合クラス
# =============================================================================

class NetlistToAsc:
    """ネットリスト → ASC変換の統合インターフェース"""

    def __init__(self, asy_search_dirs: Optional[List[str]] = None,
                 own_symbols: Optional[Dict[str, str]] = None,
                 title_mode: str = 'guess'):
        """Initialize converter.

        Args:
            asy_search_dirs: additional directories to scan for `.asy`
                files (used by multi-pin SUBCIRCUIT pin-offset lookup).
                Falls back to the ``LTSPICE_ASY_SEARCH_PATH`` env var
                (os.pathsep-separated) when None.
        """
        self.parser = NetlistParser(title_mode)
        self.layouter = CircuitLayouter()
        self.generator = AscGenerator()
        # A dict takes the symbol files the sheet needs; None asks for none.
        self.generator.own_symbols = own_symbols
        # Resolve search dirs: explicit arg > env var > none.
        if asy_search_dirs is None:
            import os as _os
            env = _os.environ.get('LTSPICE_ASY_SEARCH_PATH', '')
            asy_search_dirs = [d for d in env.split(_os.pathsep) if d.strip()]
        self.generator.asy_search_dirs = [
            __import__('pathlib').Path(d) for d in (asy_search_dirs or [])
        ]

    def convert_file(self, input_path: str, output_path: str = None) -> str:
        """.cirファイルを.ascファイルに変換"""
        self.parser.parse_file(input_path)
        self.layouter.layout(self.parser)
        asc_content = self.generator.generate(self.layouter, self.parser)

        if output_path is None:
            output_path = input_path.rsplit('.', 1)[0] + '.asc'

        # LTspice reads .asc as latin-1/cp1252, not UTF-8. Writing UTF-8
        # corrupts characters like µ (0xB5 in latin-1) into the byte
        # sequence 0xC2 0xB5 which LTspice interprets as `Âµ` — making
        # `.tran 250µ` round-trip as `.tran 250Âµ` (interpreted as 250s
        # instead of 250µs, a 10⁶× factor in the .raw time axis).
        with open(output_path, 'w', encoding='latin-1', errors='replace') as f:
            f.write(asc_content)

        print(f'ASC saved: {output_path}')
        print(f'  Components: {len(self.parser.components)}')
        print(f'  Nodes: {len(self.parser.get_all_nodes())}')
        print(f'  Directives: {len(self.parser.directives)}')

        return asc_content

    def convert_string(self, netlist: str, output_path: str = None) -> str:
        """ネットリスト文字列を.ascに変換"""
        self.parser.parse_string(netlist)
        self.layouter.layout(self.parser)
        asc_content = self.generator.generate(self.layouter, self.parser)

        if output_path:
            with open(output_path, 'w', encoding='utf-8') as f:
                f.write(asc_content)
            print(f'ASC saved: {output_path}')

        return asc_content
