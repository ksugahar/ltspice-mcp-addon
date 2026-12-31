#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
schemdraw Drawing to SPICE netlist (.cir) converter

schemdraw Drawingオブジェクトからトポロジーを抽出し、SPICEネットリストを生成する。

アルゴリズム:
1. drawing.elements を走査し、各要素のアンカー座標を取得
2. 同一座標（tolerance内）のアンカーを同一ノードとしてグループ化
3. Ground() の位置をノード "0" に割り当て
4. 各コンポーネント要素をSPICE行にマッピング
"""

import re
import sys
import math
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple
from collections import defaultdict


# =============================================================================
# schemdraw要素名 → SPICEプレフィクスのマッピング
# =============================================================================

SCHEMDRAW_TO_SPICE = {
    # Resistors (elm.Resistor() creates ResistorIEEE internally)
    'Resistor': 'R', 'ResistorIEEE': 'R', 'ResistorIEC': 'R',
    'Resistor2': 'R', 'ResistorVar': 'R',
    'ResistorVarIEEE': 'R', 'ResistorVarIEC': 'R',
    # Capacitors
    'Capacitor': 'C', 'Capacitor2': 'C', 'CapacitorVar': 'C',
    'CapacitorTrim': 'C',
    # Inductors
    'Inductor': 'L', 'Inductor2': 'L',
    # Sources
    'SourceV': 'V', 'SourceSin': 'V', 'SourcePulse': 'V', 'SourceSquare': 'V',
    'SourceRamp': 'V', 'SourceTriangle': 'V',
    'BatteryCell': 'V', 'Battery': 'V', 'BatteryDouble': 'V',
    'SourceI': 'I',
    # Diodes
    'Diode': 'D', 'Schottky': 'D', 'Zener': 'D', 'LED': 'D',
    # BJTs
    'BjtNpn': 'Q', 'BjtPnp': 'Q',
    # MOSFETs
    'NFet': 'M', 'PFet': 'M',
    # JFETs
    'JFetN': 'J', 'JFetP': 'J',
    # Opamp
    'Opamp': 'X',
    # Controlled sources
    'SourceControlledV': 'E', 'SourceControlledI': 'G',
    # Switch
    'Switch': 'S',
    # Transmission line (cir_to_schemdraw emits ``elm.Coax()`` for T)
    'Coax': 'T',
}

# 3端子要素のアンカー名マッピング
THREE_TERMINAL_ANCHORS = {
    'BjtNpn': ('collector', 'base', 'emitter'),
    'BjtPnp': ('collector', 'base', 'emitter'),
    'NFet': ('drain', 'gate', 'source'),
    'PFet': ('drain', 'gate', 'source'),
    'JFetN': ('drain', 'gate', 'source'),
    'JFetP': ('drain', 'gate', 'source'),
}

# Opampのアンカー名
OPAMP_ANCHORS = ('in1', 'in2', 'out')

# 非コンポーネント要素（ノード接続やアノテーションのみ）
NON_COMPONENT_TYPES = {
    'Ground', 'GroundSignal', 'GroundChassis',
    'Dot', 'DotDotDot', 'Arrowhead', 'Gap',
    'Label', 'CurrentLabel', 'CurrentLabelInline',
    'Annotate', 'LoopCurrent', 'LoopArrow',
    'Vss', 'Vdd',
}

# Line系要素（ノード接続のみ、コンポーネントではない）
LINE_TYPES = {'Line', 'Arrow', 'LineDot', 'Wire'}


# Sources drawn with the plus sign at ``end``. A battery has its long plate at
# ``start``, and the arrow of a current source runs from ``start`` to ``end``,
# as the current in SPICE does from the first node to the second.
PLUS_AT_END = {'SourceV', 'SourceSin', 'SourcePulse', 'SourceSquare', 'SourceRamp',
               'SourceTriangle', 'SourceControlledV'}


# =============================================================================
# ユーティリティ
# =============================================================================

def _point_key(pt, eps=0.05):
    """座標をグリッドに丸めてハッシュ可能なキーにする"""
    scale = 1.0 / eps
    x = round(float(pt[0]) * scale) / scale
    y = round(float(pt[1]) * scale) / scale
    return (x, y)


def _get_anchor_pos(element, anchor_name):
    """要素のアンカー位置を取得（absanchorsを使用）"""
    anchors = getattr(element, 'absanchors', None)
    if anchors is None:
        return None
    pos = anchors.get(anchor_name)
    if pos is None:
        return None
    try:
        return (float(pos[0]), float(pos[1]))
    except (TypeError, IndexError):
        return None


def _shown(text: str) -> str:
    """The card in a hidden label (written by cir_to_schemdraw._hidden)."""
    return re.sub(r'\\([\\nd])', lambda m: {'n': '\n', 'd': '$'}.get(m[1], m[1]), text)


def _unpacked(block: str) -> str:
    """The lines of a .subckt block that an older script packed with a written
    ``\\n``, which may also stand in a path such as C:\\new."""
    lines: List[str] = []
    for piece in block.split(r'\n'):
        words = piece.split()
        if lines and re.match(r'\s*\.(inc|include|lib)\s', lines[-1], re.IGNORECASE) and words:
            card = (words[0][0] in '.*;+' or words[0][0].isalpha() and '\\' not in words[0]
                    and len(words) > 2 and words[1][0] != ';')
            if lines[-1].split(';')[0].count('"') % 2 or not card:
                lines[-1] += r'\n' + piece
                continue
        lines.append(piece)
    return '\n'.join(lines)


# A number, an expression, a function or a source's DC or AC part.
_VALUE = re.compile(r'[-+.]?\d|\{|[^=]*\(|(DC|AC)\s', re.IGNORECASE)


def _value_first(texts: List[str], prefix: str) -> bool:
    """Whether the first of several labels is the value, not the name.

    A plain count is the name only before a value: ``3`` and ``1k``."""
    if texts[0].isdigit():
        return not (_VALUE.match(texts[1]) and not re.match(r'(DC|AC)\s', texts[1], re.IGNORECASE)
                    or prefix in 'DQMJX' and re.match(r'[^\s=]+$', texts[1])
                    and not re.match(prefix + r'\S*\d$', texts[1], re.IGNORECASE))
    return bool(_VALUE.match(texts[0]))

# Cards of one word, which may as well be the name of a net.
_BARE = ('.op', '.ends', '.else', '.endif')

# A card in a label of a part or a wire, where a value may stand as well.
_CARD = re.compile(
    r'(CARD|SPICELINE|DIRECTIVE):|\.[A-Za-z]+\s|\.(op|ends|else|endif)$'
    r'|K\S*(\s+L[^\s=]*){2,}\s+[^\s=;]+\s*(;.*)?$|(?!AC\s)A\S*(\s+[^\s=()]+){9}', re.IGNORECASE)
_AC_CARD = re.compile(r'AC(\s+[^\s=()]+){9}', re.IGNORECASE)


def _label_texts(element) -> List[str]:
    """Every text on an element: labels may be several, and lists."""
    labels = [getattr(label, 'label', None) for label in getattr(element, '_userlabels', [])]
    if not any(labels):
        params = getattr(element, '_userparams', {})
        labels = [params.get('label')] if isinstance(params, dict) else []
    texts: List[str] = []
    for label in labels:
        texts.extend(str(item) for item in (label if isinstance(label, (list, tuple)) else [label])
                     if item)
    return texts


def _two_terminal(element) -> bool:
    """Whether an element is a part between two points, not a wire."""
    from schemdraw.elements import Element2Term, Line
    return isinstance(element, Element2Term) and not isinstance(element, Line)


def _is_part(element) -> bool:
    return type(element).__name__ in SCHEMDRAW_TO_SPICE or type(element).__name__ == 'PinBox'


def _is_card(element, line: str) -> bool:
    # On a source or a box, AC begins a value.
    kind = SCHEMDRAW_TO_SPICE.get(type(element).__name__, '')
    source = kind in ('V', 'I') or type(element).__name__ == 'PinBox'
    return bool(_CARD.match(line) or not source and _AC_CARD.match(line))


def _label_lines(element) -> List[str]:
    """The lines of an element's labels that may be cards."""
    lines = [line for text in _label_texts(element) for line in text.split('\n')]
    if type(element).__name__ in ('Label', 'Annotate'):
        return lines
    return [line for line in lines if _is_card(element, line.strip())]


def _parse_label(element) -> Tuple[Optional[str], Optional[str]]:
    """The name and the value written on a part, in one label or in several."""
    prefix = SCHEMDRAW_TO_SPICE.get(type(element).__name__, '')
    texts = [line.strip() for text in _label_texts(element) for line in text.split('\n')]
    texts = [text for text in texts if text and not _is_card(element, text)]
    if len(texts) > 1:
        # Signs drawn at the ends of a source; then the name, wherever it stands.
        texts = [text for text in texts if text not in ('+', '-', '\u2212', '\u2013', '\u2022')]
        named = [text for text in texts
                 if prefix and re.match(prefix + r'[^\s=(){},]*$', text, re.IGNORECASE)]
        # A later text such as R2 is the name; D4148 or DFAST may be a model.
        numbered = [text for text in named if text[-1].isdigit() and not re.search(r'\d{4}', text)]
        if numbered and texts[0] not in numbered:
            named = numbered
        elif len(texts) < 2 or not _value_first(texts, prefix):
            named = []
        if named:
            texts.remove(named[0])
            texts.insert(0, named[0])
    if not texts:
        return None, None
    first, rest = texts[0].split(), texts[1:]
    if len(first) > 1 and prefix and first[0].upper().startswith(prefix):
        return first[0], ' '.join(first[1:] + rest)
    if rest:
        if _value_first(texts, prefix):
            return None, ' '.join(texts)
        return '_'.join(first), ' '.join(rest)
    if re.match(r'^[A-Za-z]+\d+$', texts[0]):
        return texts[0], None
    return None, texts[0]


# =============================================================================
# Union-Find for node merging
# =============================================================================

class UnionFind:
    """Union-Find data structure for merging coordinate-based nodes."""

    def __init__(self):
        self.parent: Dict[Tuple[float, float], Tuple[float, float]] = {}

    def find(self, x):
        if x not in self.parent:
            self.parent[x] = x
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]  # path compression
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[ra] = rb


# =============================================================================
# メインコンバータ
# =============================================================================

class SchemdrawToCir:
    """schemdraw Drawing -> SPICE netlist converter"""

    def __init__(self, eps: float = 0.05):
        self.eps = eps
        self.uf = UnionFind()
        # グラウンド座標キーのセット
        self.ground_keys: Set[Tuple[float, float]] = set()
        # ルートキー → ノード名
        self.root_to_node: Dict[Tuple[float, float], str] = {}
        # ノードカウンタ
        self._next_node: int = 1
        # コンポーネントプレフィクスごとのカウンタ
        self._comp_counters: Dict[str, int] = defaultdict(int)
        # SPICE行リスト
        self.spice_lines: List[str] = []
        # Cards written in labels, in drawing order.
        self.cards: List[str] = []
        # Hidden device cards (cir_to_schemdraw) are the whole circuit and
        # replace the parts derived from the drawing.
        self.complete = False
        self.remarks: List[str] = []
        # Drawn parts this converter has no SPICE element for.
        self.unread: List[str] = []
        # A part's name in spice_lines -> its name in the drawing.
        self.drawn_as: Dict[str, str] = {}
        # タイトル
        self.title: str = ''

    def _reset(self):
        self.uf = UnionFind()
        self.ground_keys = set()
        self.root_to_node = {}
        self._next_node = 1
        self._comp_counters = defaultdict(int)
        self.spice_lines = []
        self.cards = []
        self.complete = False
        self.remarks = []
        self.unread = []
        self.drawn_as = {}
        self.title = ''

    def _key(self, pt):
        return _point_key(pt, self.eps)

    def _get_node(self, coord: Tuple[float, float]) -> str:
        """座標に対応するノード名を返す"""
        key = self._key(coord)
        root = self.uf.find(key)

        # グラウンドチェック
        if root in self.ground_keys:
            self.root_to_node[root] = '0'
            return '0'

        if root in self.root_to_node:
            return self.root_to_node[root]

        node_name = str(self._next_node)
        self._next_node += 1
        self.root_to_node[root] = node_name
        return node_name

    def _auto_name(self, prefix: str) -> str:
        """自動コンポーネント名を生成"""
        self._comp_counters[prefix] += 1
        return f"{prefix}{self._comp_counters[prefix]}"

    def _pass1_collect_all_connections(self, drawing):
        """Pass 1: 全要素のアンカー座標をUnion-Findに登録し、
        接続関係（Line, Dot, コンポーネント端子の位置一致）を構築。
        Ground位置も収集。"""

        for elem in drawing.elements:
            type_name = type(elem).__name__

            # Ground要素: startアンカーの位置をグラウンドとしてマーク
            if type_name in ('Ground', 'GroundSignal', 'GroundChassis'):
                pos = _get_anchor_pos(elem, 'start')
                if pos is not None:
                    key = self._key(pos)
                    self.uf.find(key)  # register
                    self.ground_keys.add(key)
                continue

            # Dot要素: 位置を登録（他の要素との接続点）
            if type_name == 'Dot':
                pos = _get_anchor_pos(elem, 'center') or _get_anchor_pos(elem, 'start')
                if pos is not None:
                    self.uf.find(self._key(pos))
                continue

            # Line系要素: start-endを同一ノードに統合
            if type_name in LINE_TYPES:
                start = _get_anchor_pos(elem, 'start')
                end = _get_anchor_pos(elem, 'end')
                if start is not None and end is not None:
                    self.uf.union(self._key(start), self._key(end))
                continue

            # コンポーネント要素: 各アンカーを登録
            if type_name in THREE_TERMINAL_ANCHORS:
                for aname in THREE_TERMINAL_ANCHORS[type_name]:
                    pos = _get_anchor_pos(elem, aname)
                    if pos is not None:
                        self.uf.find(self._key(pos))
            elif type_name == 'Opamp':
                for aname in OPAMP_ANCHORS:
                    pos = _get_anchor_pos(elem, aname)
                    if pos is not None:
                        self.uf.find(self._key(pos))
            else:
                for aname in ('start', 'end'):
                    pos = _get_anchor_pos(elem, aname)
                    if pos is not None:
                        self.uf.find(self._key(pos))

        # Ground キーをルートに伝搬
        new_ground_keys = set()
        for gk in self.ground_keys:
            root = self.uf.find(gk)
            new_ground_keys.add(root)
        self.ground_keys = new_ground_keys

    def _pass2_merge_coincident(self, drawing):
        """Pass 2: 同じ座標（tolerance内）にあるアンカーを統合。
        これはLine経由でなくても位置が一致する端子同士を接続する。

        全要素の全アンカー座標を集めて、同一キーのものをunionする。"""
        # 座標キー → 最初のキー（代表）
        key_to_representative: Dict[Tuple[float, float], Tuple[float, float]] = {}

        for elem in drawing.elements:
            type_name = type(elem).__name__
            if type_name in NON_COMPONENT_TYPES:
                # Ground等は既にpass1で処理済み
                # ただし位置は他の要素と統合する必要がある
                if type_name in ('Ground', 'GroundSignal', 'GroundChassis'):
                    pos = _get_anchor_pos(elem, 'start')
                    if pos is not None:
                        key = self._key(pos)
                        if key in key_to_representative:
                            self.uf.union(key, key_to_representative[key])
                        else:
                            key_to_representative[key] = key
                elif type_name == 'Dot':
                    pos = _get_anchor_pos(elem, 'center') or _get_anchor_pos(elem, 'start')
                    if pos is not None:
                        key = self._key(pos)
                        if key in key_to_representative:
                            self.uf.union(key, key_to_representative[key])
                        else:
                            key_to_representative[key] = key
                continue

            # 全アンカー位置を集める
            anchors_to_check = []
            if type_name in LINE_TYPES:
                anchors_to_check = ['start', 'end']
            elif type_name in THREE_TERMINAL_ANCHORS:
                anchors_to_check = list(THREE_TERMINAL_ANCHORS[type_name])
            elif type_name == 'Opamp':
                anchors_to_check = list(OPAMP_ANCHORS)
            else:
                anchors_to_check = ['start', 'end']

            for aname in anchors_to_check:
                pos = _get_anchor_pos(elem, aname)
                if pos is not None:
                    key = self._key(pos)
                    if key in key_to_representative:
                        self.uf.union(key, key_to_representative[key])
                    else:
                        key_to_representative[key] = key

        # Ground キーをルートに再伝搬
        new_ground_keys = set()
        for gk in self.ground_keys:
            root = self.uf.find(gk)
            new_ground_keys.add(root)
        # Also check all keys that share a root with any ground key
        for key in list(self.uf.parent.keys()):
            root = self.uf.find(key)
            if root in new_ground_keys:
                continue
            # Check if this key was originally a ground
            if key in self.ground_keys:
                new_ground_keys.add(root)
        self.ground_keys = new_ground_keys

    def _process_element(self, elem):
        """1つのschemdraw要素をSPICE行に変換"""
        type_name = type(elem).__name__

        # 非コンポーネント要素はスキップ
        if type_name in NON_COMPONENT_TYPES or type_name in LINE_TYPES:
            return

        # SPICEプレフィクスを取得
        prefix = SCHEMDRAW_TO_SPICE.get(type_name)
        if prefix is None:
            if _two_terminal(elem):
                self.unread.append(type_name)
            return

        # ラベルから名前と値を抽出
        label_name, label_value = _parse_label(elem)

        # コンポーネント名を決定
        comp_name = None
        if label_name:
            # ラベル名がSPICEプレフィクスで始まるか確認
            if label_name[0].upper() == prefix[0].upper():
                comp_name = label_name
            else:
                comp_name = prefix + label_name
        if not comp_name:
            comp_name = self._auto_name(prefix)
        self.drawn_as[comp_name] = (label_name or label_value or comp_name).split()[0].casefold()

        # 値を決定
        value = label_value if label_value else ''

        # ノード接続を抽出
        if type_name in THREE_TERMINAL_ANCHORS:
            anchor_names = THREE_TERMINAL_ANCHORS[type_name]
            nodes = []
            for aname in anchor_names:
                pos = _get_anchor_pos(elem, aname)
                if pos is not None:
                    nodes.append(self._get_node(pos))
                else:
                    nodes.append('0')
            model = value if value else type_name
            if prefix == 'Q':
                self.spice_lines.append(
                    f"{comp_name} {nodes[0]} {nodes[1]} {nodes[2]} {model}")
            elif prefix == 'M':
                self.spice_lines.append(
                    f"{comp_name} {nodes[0]} {nodes[1]} {nodes[2]} {nodes[2]} {model}")
            elif prefix == 'J':
                self.spice_lines.append(
                    f"{comp_name} {nodes[0]} {nodes[1]} {nodes[2]} {model}")
        elif type_name == 'Opamp':
            nodes = []
            for aname in OPAMP_ANCHORS:
                pos = _get_anchor_pos(elem, aname)
                if pos is not None:
                    nodes.append(self._get_node(pos))
                else:
                    nodes.append('0')
            model = value if value else 'OPAMP'
            self.spice_lines.append(
                f"{comp_name} {nodes[0]} {nodes[1]} {nodes[2]} {model}")
        else:
            # 2端子要素
            start_pos = _get_anchor_pos(elem, 'start')
            end_pos = _get_anchor_pos(elem, 'end')
            if start_pos is None or end_pos is None:
                return

            node_start = self._get_node(start_pos)
            node_end = self._get_node(end_pos)

            if type_name in PLUS_AT_END:
                node_start, node_end = node_end, node_start
            if prefix in ('V', 'I'):
                val_str = value if value else 'DC 1'
                self.spice_lines.append(
                    f"{comp_name} {node_start} {node_end} {val_str}")
            elif prefix in ('E', 'G'):
                val_str = value if value else '1'
                self.spice_lines.append(
                    f"{comp_name} {node_start} {node_end} {val_str}")
            elif prefix == 'D':
                model = value if value else 'D'
                self.spice_lines.append(
                    f"{comp_name} {node_start} {node_end} {model}")
            elif prefix == 'T':
                # SPICE transmission line: T<name> A+ A- B+ B- [params]
                # schemdraw's Coax has 2 signal anchors (start, end); the
                # shield/return is implicit (and grounded in practice).
                # Map A+ = start, A- = 0, B+ = 0, B- = end; preserves
                # component count and signal-path semantics on round-trip.
                val_str = value if value else ''
                self.spice_lines.append(
                    f"{comp_name} {node_start} 0 0 {node_end} {val_str}".rstrip())
            else:
                # R, L, C
                val_str = value if value else '1'
                self.spice_lines.append(
                    f"{comp_name} {node_start} {node_end} {val_str}")

    def _collect_directives_and_node_names(self, drawing):
        """Collect the cards and node names written in labels.

        cir_to_schemdraw keeps them in hidden Annotate labels: CARD:, DIRECTIVE:,
        REMARK: and NODE: (older scripts: SPICELINE:, NODE: and bare directives).
        By hand they may stand in any label, one per line.
        """
        node_names_found = []
        cards = []  # (card, whether it may as well be a net or a value)
        values = []  # (index in cards, text): labels of parts that look like cards
        for elem in drawing.elements:
            hidden = type(elem).__name__ == 'Annotate'
            drawn = _is_part(elem)
            for text in _label_lines(elem):
                text = text.strip()
                words = text.split()
                if not words or not hidden and re.match(r'\.\d', text):
                    continue
                word = not hidden and len(words) == 1
                kind = text[0].upper()
                bare = re.sub('^(CARD|SPICELINE|DIRECTIVE):', '', text)
                if word and bare.casefold() in _BARE:
                    cards.append((bare, True))
                    continue
                if drawn and kind != '.' and not text.startswith(('CARD:', 'SPICELINE:', 'DIRECTIVE:')):
                    values.append((len(cards), f" {' '.join(text.split(';')[0].split())} "))
                if text.startswith(('CARD:', 'SPICELINE:')) and not word:
                    self.complete |= hidden
                    prefix, card = text.split(':', 1)
                    cards.append((_shown(card) if prefix == 'CARD' else card, False))
                elif text.startswith('DIRECTIVE:') and not word:
                    cards.append((_shown(text[len('DIRECTIVE:'):]), False))
                elif text.startswith('REMARK:') and not word:
                    self.remarks.append(_shown(text[len('REMARK:'):]))
                elif text.startswith('NODE:') and hidden:
                    node_names_found.append(_shown(text[len('NODE:'):]))
                elif word:
                    continue
                elif kind == '.' or kind == 'K' and len(words) >= 4 or kind == 'A' and len(words) >= 10:
                    cards.append((_unpacked(text) if text.lower().startswith('.subckt') else text, False))
        if self.complete:
            # What a generated script writes on a part is a piece of its card.
            whole = [f" {' '.join(card.split(';')[0].split())} " for i, (card, _) in enumerate(cards)
                     if i not in {index for index, _ in values}]
            shown = {index for index, text in values if any(text in card and text != card for card in whole)}
            cards = [card for i, card in enumerate(cards) if i not in shown]
        # Beside a whole circuit a single visible word is a net name, unless it
        # belongs to a block that is open there.
        blocks = {'.subckt': 1, '.if': 1, '.ends': -1, '.endif': -1}
        depth = 0
        for card, unsure in cards:
            word = card.split()[0].casefold() if card.strip() else '.end'
            if word == '.end' or unsure and self.complete and (word == '.op' or not depth):
                continue
            self.cards.append(card)
            depth = max(0, depth + sum(blocks.get(line.split()[0].casefold(), 0)
                                       for line in card.splitlines() if line.strip()))

        # ノード名の復元: numeric ノード → named ノード
        # spice_lines 中のノード番号を、発見順に名前付きノードに置換
        if node_names_found:
            # 現在使われている numeric ノード（0以外）を収集
            used_nodes = set()
            for line in self.spice_lines:
                parts = line.split()
                if len(parts) >= 3 and parts[0][0].isalpha():
                    for p in parts[1:]:
                        if p != '0' and re.match(r'^\d+$', p):
                            used_nodes.add(p)

            # numeric ノードを昇順で並べ、名前を割り当て
            sorted_nodes = sorted(used_nodes, key=lambda x: int(x))
            rename_map = {}
            for i, num_node in enumerate(sorted_nodes):
                if i < len(node_names_found):
                    rename_map[num_node] = node_names_found[i]

            # spice_lines のノード位置のみ置換（値部分は置換しない）
            if rename_map:
                new_lines = []
                for line in self.spice_lines:
                    parts = line.split()
                    if len(parts) >= 3 and parts[0][0].isalpha():
                        prefix = parts[0][0].upper()
                        # ノード位置を決定（コンポーネントタイプ依存）
                        if prefix == 'Q':      # Q name C B E model
                            node_indices = {1, 2, 3}
                        elif prefix == 'M':    # M name D G S B model
                            node_indices = {1, 2, 3, 4}
                        elif prefix == 'J':    # J name D G S model
                            node_indices = {1, 2, 3}
                        elif prefix == 'X':    # X name n1 n2 ... subckt
                            node_indices = set(range(1, len(parts) - 1))
                        else:                  # 2端子: name n+ n- value...
                            node_indices = {1, 2}
                        new_parts = []
                        for idx, p in enumerate(parts):
                            if idx in node_indices:
                                new_parts.append(rename_map.get(p, p))
                            else:
                                new_parts.append(p)
                        new_lines.append(' '.join(new_parts))
                    else:
                        new_lines.append(line)
                self.spice_lines = new_lines

    def convert(self, drawing, title: str = 'schemdraw circuit') -> str:
        """schemdraw Drawingオブジェクト -> SPICEネットリスト文字列"""
        self._reset()
        self.title = title

        # Pass 1: Ground収集 + Line統合
        self._pass1_collect_all_connections(drawing)

        # Pass 2: 同一座標のアンカーを統合
        self._pass2_merge_coincident(drawing)

        # Finalize ground roots: any key whose root shares a group with a ground key
        final_ground_roots = set()
        for gk in self.ground_keys:
            final_ground_roots.add(self.uf.find(gk))
        self.ground_keys = final_ground_roots

        # Pass 3: コンポーネントをSPICE行に変換
        for elem in drawing.elements:
            self._process_element(elem)

        # Pass 4: ディレクティブとノード名を収集・復元
        self._collect_directives_and_node_names(drawing)

        return self._format_netlist()

    def _format_netlist(self) -> str:
        """SPICEネットリスト文字列を生成"""
        lines = []
        lines.append(f"* {self.title}")
        lines.extend(self.remarks)
        if self.complete:
            # A part drawn in addition has no card; its nodes have no names.
            known, depth = set(), 0
            for line in '\n'.join(self.cards).splitlines():
                word = (line.split() or [''])[0].casefold()
                depth += (word == '.subckt') - (word == '.ends')
                if not depth:
                    known.add(word)
            lines.extend(f'* WARNING: {name} is drawn but has no card: '
                         'it is missing from this netlist'
                         for name in (line.split()[0] for line in self.spice_lines)
                         if not known & {name.casefold(), self.drawn_as.get(name)})
        else:
            lines.extend(f'* WARNING: {kind} has no SPICE element here: '
                         'it is missing from this netlist' for kind in self.unread)
            lines.extend(self.spice_lines)
        lines.extend(self.cards)
        lines.append('.end')
        return '\n'.join(lines)


# =============================================================================
# 公開API関数
# =============================================================================

def schemdraw_to_cir(drawing, title: str = 'schemdraw circuit') -> str:
    """Extract SPICE netlist from a schemdraw Drawing object.

    Args:
        drawing: schemdraw.Drawing instance
        title: netlist title line

    Returns:
        SPICE netlist string
    """
    converter = SchemdrawToCir()
    return converter.convert(drawing, title)


def schemdraw_script_to_cir(
    script: str,
    title: str = 'schemdraw circuit',
    source_path: str | Path | None = None,
) -> str:
    """Execute a schemdraw script and extract the netlist.

    The script should create a Drawing and assign it to a variable 'd' or 'drawing',
    or use 'with schemdraw.Drawing() as d:' pattern.

    Args:
        script: Python source code string that creates a schemdraw Drawing
        title: netlist title line
        source_path: optional original script path.  When provided, it is
            exposed as ``__file__`` while the script runs so user scripts can
            resolve adjacent assets or helper modules.

    Returns:
        SPICE netlist string
    """
    import schemdraw
    import schemdraw.elements as elm
    script_path = Path(source_path) if source_path is not None else Path.cwd() / "<schemdraw-script>"

    namespace = {
        'schemdraw': schemdraw,
        'elm': elm,
        '__file__': str(script_path),
        '__name__': '__ltspice_converter_schemdraw__',
        '__builtins__': __builtins__,
    }

    # Capture Drawing objects by monkey-patching __init__
    original_init = schemdraw.Drawing.__init__
    captured_drawings = []

    def patched_init(self, *args, **kwargs):
        kwargs['show'] = False
        original_init(self, *args, **kwargs)
        captured_drawings.append(self)

    schemdraw.Drawing.__init__ = patched_init
    try:
        exec(script, namespace)
    finally:
        schemdraw.Drawing.__init__ = original_init

    # Find the Drawing object
    drawing = None
    if captured_drawings:
        drawing = captured_drawings[-1]
    else:
        for name in ('d', 'drawing', 'dwg', 'fig'):
            if name in namespace and isinstance(namespace[name], schemdraw.Drawing):
                drawing = namespace[name]
                break
        if drawing is None:
            for v in namespace.values():
                if isinstance(v, schemdraw.Drawing):
                    drawing = v
                    break

    if drawing is None:
        raise ValueError("No schemdraw Drawing found in script")

    return schemdraw_to_cir(drawing, title)


def schemdraw_file_to_cir(py_path: str, output_path: str = None) -> str:
    """Convert a schemdraw .py file to .cir.

    Args:
        py_path: path to the .py file containing schemdraw code
        output_path: path to write the .cir file (default: same name, .cir extension)

    Returns:
        SPICE netlist string
    """
    py_path = Path(py_path)
    script = py_path.read_text(encoding='utf-8')
    title = py_path.stem

    netlist = schemdraw_script_to_cir(script, title, source_path=py_path)

    if output_path is None:
        output_path = str(py_path.with_suffix('.cir'))

    Path(output_path).write_text(netlist, encoding='utf-8')
    print(f"Saved: {output_path}")
    return netlist
