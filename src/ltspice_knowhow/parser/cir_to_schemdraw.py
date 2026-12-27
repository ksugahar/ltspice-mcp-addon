#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SPICE netlist (.cir) to a runnable schemdraw script.

The circuit is placed and wired by the same auto-layout as netlist_to_asc,
so the picture shows the circuit the netlist describes (see
sheet_to_schemdraw). The netlist's own lines, directives and node names
are also kept in the drawing as hidden text, so that schemdraw_to_netlist
gets them back exactly.
"""

import re
import sys
from pathlib import Path
from typing import List

from .._shared import plain_warnings
from .asc_parser import _decode_directive
from .netlist_to_asc import NetlistParser, _encode_directive, directive_keyword

# Cards that act on the circuit but that no wire or box shows.
_NOTED = {'.include', '.inc', '.lib', '.global', '.connect', '.alias',
          '.if', '.elseif', '.else', '.endif', '.subckt'}


def _sanitize_label(text: str) -> str:
    """Escape text for a single-quoted Python string on one line."""
    return text.replace('\\', '\\\\').replace("'", "\\'").replace('\n', '\\n')


def _hidden(text: str) -> str:
    """Text for a hidden label; _parse side: schemdraw_to_cir._shown.

    One line, and no $, which would start matplotlib's math text."""
    return _sanitize_label(_encode_directive(text).replace('$', '\\d'))


# =============================================================================
# メインコンバータ
# =============================================================================

class CirToSchemdraw:
    """SPICE netlist → schemdraw script converter"""

    def __init__(self, title_mode: str = "guess"):
        self.parser = NetlistParser(title_mode)
        self.lines: List[str] = []
        self._text = ''

    def convert_string(self, netlist: str, name: str = 'circuit') -> str:
        """ネットリスト文字列 → schemdrawスクリプト"""
        self._text = netlist
        self.parser.parse_string(netlist)
        return self._generate(name)

    def convert_file(self, cir_path: str, output_path: str = None) -> str:
        """ネットリストファイル → schemdrawスクリプト"""
        self._parse_file_robust(cir_path)
        name = Path(cir_path).stem
        script = self._generate(name)

        if output_path is not None:
            Path(output_path).write_text(script, encoding='utf-8')
        return script

    def _parse_file_robust(self, filepath: str):
        """Parse file with encoding fallback (utf-8 → latin-1 → cp1252)."""
        for enc in ('utf-8', 'latin-1', 'cp1252'):
            try:
                with open(filepath, 'r', encoding=enc) as f:
                    lines = f.readlines()
                self.parser.parse_lines(lines)
                self._text = ''.join(lines)
                return
            except (UnicodeDecodeError, UnicodeError):
                continue
        # Last resort: read with errors='replace'
        with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
            lines = f.readlines()
        self.parser.parse_lines(lines)
        self._text = ''.join(lines)

    def _generate(self, name: str) -> str:
        self.lines = []
        self._emit_header(name)
        self._warnings = [line.strip() for line in plain_warnings(self._text).splitlines()
                          if line.lstrip().startswith('* WARNING:')]
        self.lines.extend(f'# {line}' for line in self._warnings)
        self.lines.extend(self._laid_out())
        self._emit_footer(name)
        return '\n'.join(self.lines)

    def _laid_out(self) -> List[str]:
        """The circuit placed and wired as netlist_to_asc draws it."""
        from .netlist_to_asc import NetlistToAsc
        from .sheet_to_schemdraw import body
        # Own subcircuits are drawn as blocks, as netlist_to_sheet does.
        converter = NetlistToAsc(own_symbols={}, title_mode=self.parser.title_mode)
        converter.generator.name_gates = True
        converter.convert_string(self._text)
        sheet = getattr(converter.generator, 'last_sheet', None)
        drawn = {part.name.casefold() for part in sheet[1]} if sheet else set()
        numbers, coupled, notes = {}, set(), []
        missing = [c.name for c in converter.parser.components if c.name.casefold() not in drawn]
        for directive in converter.parser.directives:
            if not directive.text:
                continue
            keyword = directive_keyword(directive.text)
            if keyword in _NOTED or keyword[0] == 'k':
                text = _decode_directive(directive.text) if directive.scoped else directive.text
                notes.append(text.split('\n')[0])
            if keyword[0] == 'k':
                coupled.update(word.casefold() for word in directive.text.split()[1:-1])
            elif keyword[0] == 'a':
                numbers[keyword] = [i for i, node in enumerate(directive.text.split()[1:9], 1)
                                    if node.casefold() not in ('0', 'gnd')]
            if not keyword.startswith('.') and keyword[0].upper() != 'K':
                if keyword.casefold() not in drawn:
                    missing.append(keyword)
            elif keyword != '.subckt' and directive.scoped:
                missing.append(directive.text.replace(chr(92) + 'n', ' / '))
        if missing:
            raise ValueError('Cannot draw: ' + ', '.join(dict.fromkeys(missing)))
        if sheet is None:
            raise ValueError('the auto-layout cannot draw this netlist '
                             '(too many parts, or a symbol it does not know)')
        from .sheet_to_schemdraw import _point
        first = sheet[2].parts[0]
        # The hidden texts stand on a part, so they widen no picture.
        self._hidden_at = _point(first.x, first.y)
        return body(*sheet, numbers, coupled, notes + [w[2:] for w in self._warnings])

    def _named_nodes(self) -> List[str]:
        """Node names in order of first use, ground left out."""
        ground = self.parser.get_ground_nodes()
        seen: List[str] = []
        for comp in self.parser.components:
            for node in comp.raw_line.split()[1:]:
                if node in seen or node in ground:
                    continue
                if node in self.parser.get_signal_nodes():
                    seen.append(node)
        return seen

    def _emit_header(self, name: str):
        # Sanitize the name for use in Python string literals
        safe_name = _sanitize_label(name)
        self.lines.extend([
            '#!/usr/bin/env python3',
            '# -*- coding: utf-8 -*-',
            f'"""Auto-generated schemdraw script from {safe_name}.cir"""',
            '',
            'import schemdraw',
            'import schemdraw.elements as elm',
            '',
            f'with schemdraw.Drawing(show=False) as d:',
            f"    d.config(unit=3, font='Times New Roman')",
            '',
        ])

    def _emit_footer(self, name: str):
        safe_name = _sanitize_label(name)

        # Kept in the script as text too small and clear to see, for
        # schemdraw_to_netlist.
        # Preserve source component lines for lossless reverse conversion
        # when this script was generated from a SPICE netlist.  The visible
        # drawing remains best-effort, but schemdraw->cir can recover exact
        # multi-pin / behavioral / vendor component lines from this metadata.
        for comp in self.parser.components:
            safe_line = _hidden(comp.raw_line)
            self.lines.append(f"    d.add(elm.Annotate().at({self._hidden_at}).delta(0.01, 0.01).label('CARD:{safe_line}', fontsize=0.1).color('#ffffff00'))")

        # ディレクティブを不可視Labelとして埋め込む（schemdraw→.cir で復元可能）
        # 同時にコメントとしても残す（可読性のため）
        for directive in self.parser.directives:
            text = _decode_directive(directive.text) if directive.scoped else directive.text
            safe_dir = _hidden(text)
            self.lines.append(f"    d.add(elm.Annotate().at({self._hidden_at}).delta(0.01, 0.01).label('DIRECTIVE:{safe_dir}', fontsize=0.1).color('#ffffff00'))")
            self.lines.append(f"    # SPICE: {safe_dir}")

        for warning in self._warnings:
            self.lines.append(f"    d.add(elm.Annotate().at({self._hidden_at}).delta(0.01, 0.01).label('REMARK:{_hidden(warning)}', fontsize=0.1).color('#ffffff00'))")

        # ノード名マッピングを埋め込む（schemdraw→.cir でラベル復元用）
        for node in self._named_nodes():
            if node.isdigit() or re.match(r'^[Nn]\d+$', node):
                continue
            safe_node = _hidden(node)
            self.lines.append(f"    d.add(elm.Annotate().at({self._hidden_at}).delta(0.01, 0.01).label('NODE:{safe_node}', fontsize=0.1).color('#ffffff00'))")

        # If the circuit ended up with no drawn elements (.asc had only
        # directives / TEXT blocks, no SYMBOLs), schemdraw cannot compute
        # axis bounds and `d.save()` raises `ValueError: Axis limits cannot
        # be NaN or Inf`. Add a single invisible Line to give matplotlib a
        # finite bounding box.
        # Save: prefer .pdf, fall back to .svg if the backend (e.g. SVG-only
        # on headless Linux without matplotlib) does not support PDF.
        self.lines.extend([
            '',
            "    # Guard against empty drawings (no SYMBOLs in source .asc)",
            "    if not any(s.segments for s in d.elements):",
            "        d.add(elm.Line().right().length(d.unit).color('white'))",
            f"    _saved = False",
            f"    for _ext in ('.pdf', '.svg'):",
            f"        try:",
            f"            d.save('{safe_name}' + _ext)",
            f"            print('Saved: {safe_name}' + _ext)",
            f"            _saved = True",
            f"            break",
            f"        except (ValueError, NotImplementedError):",
            f"            continue",
            f"    if not _saved:",
            f"        print('Drawing skipped (no usable schemdraw backend)')",
        ])


# =============================================================================
# 便利関数
# =============================================================================

def cir_to_schemdraw(cir_path: str, output_path: str = None) -> str:
    """CIRファイルをschemdrawスクリプトに変換"""
    converter = CirToSchemdraw()
    return converter.convert_file(cir_path, output_path)


def cir_string_to_schemdraw(netlist: str, name: str = 'circuit') -> str:
    """ネットリスト文字列をschemdrawスクリプトに変換"""
    converter = CirToSchemdraw()
    return converter.convert_string(netlist, name)


if __name__ == '__main__':
    if len(sys.argv) > 1:
        script = cir_to_schemdraw(sys.argv[1])
        print(script)
    else:
        # テスト: RC ローパスフィルタ
        test_cir = """* RC Lowpass Filter
V1 in 0 AC 1
R1 in out 1k
C1 out 0 1u
.ac dec 20 1 100k
.end"""
        script = cir_string_to_schemdraw(test_cir, 'rc_lowpass')
        print(script)
