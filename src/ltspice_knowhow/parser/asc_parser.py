#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LTSpice ASC Parser & Netlist Extractor

.ascファイルを解析し、SPICEネットリスト(.cir)を生成する。
ラウンドトリップ試験（.cir → .asc → .cir）の逆変換側。
"""

from dataclasses import dataclass, field
from typing import List, Dict, Tuple, Set, Optional
from pathlib import Path
from functools import lru_cache
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
import math


# =============================================================================
# LTspice executable detection
# =============================================================================

def _find_ltspice_exe() -> Optional[str]:
    """Locate LTspice.exe for use as a canonical netlist generator.

    Order:
    1. env LTSPICE_EXE (explicit override)
    2. PATH (LTspice.exe)
    3. Current ADI LTspice install locations on Windows.
    """
    env = os.environ.get("LTSPICE_EXE")
    if env and Path(env).is_file():
        return env

    for cand in ("LTspice.exe",):
        found = shutil.which(cand)
        if found:
            return found

    candidates = [
        Path(os.environ.get("PROGRAMFILES", "")) / "ADI" / "LTspice" / "LTspice.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "ADI" / "LTspice" / "LTspice.exe",
    ]
    for p in candidates:
        try:
            if p.is_file():
                return str(p)
        except Exception:
            pass
    return None


def _has_interactive_windows_desktop() -> bool:
    """Return whether this process can interact with the Windows desktop.

    LTspice documents ``-netlist`` as a batch conversion, but the executable
    still creates Windows UI objects.  A service-hosted process (for example a
    self-hosted CI runner in session 0) can therefore hang until timeout even
    for a valid schematic.  Detect that environment before launching LTspice;
    callers can then use the deterministic pure-Python extractor immediately.
    """
    import sys

    if sys.platform != "win32":
        return True

    try:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.windll.kernel32
        session_id = wintypes.DWORD()
        if not kernel32.ProcessIdToSessionId(
            os.getpid(), ctypes.byref(session_id)
        ):
            return False
        if session_id.value == 0:
            return False

        user32 = ctypes.windll.user32
        user32.OpenInputDesktop.argtypes = [
            wintypes.DWORD, wintypes.BOOL, wintypes.DWORD
        ]
        user32.OpenInputDesktop.restype = wintypes.HANDLE
        desktop = user32.OpenInputDesktop(
            0, False, 0x0001 | 0x0040  # DESKTOP_READOBJECTS | ENUMERATE
        )
        if not desktop:
            return False
        user32.CloseDesktop(desktop)
        return True
    except Exception:
        return False


def _dismiss_ltspice_dialogs(pid: int) -> int:
    """Dismiss visible modal dialogs owned by process ``pid``,
    non-destructively. Windows-only; a no-op (returns 0) elsewhere.

    ``LTspice.exe -netlist`` is normally headless, but some schematics
    make it pop a blocking message box -- most commonly *"Duplicate
    overlapping components found: C1 and C2 ..Delete?"* (Yes/No/Cancel).
    Left alone it blocks the whole call until timeout **and** flashes on
    the user's screen. We click **No** (keep the components, netlist the
    schematic exactly as drawn -- never let LTspice silently modify it);
    if there is no No button we fall back to Cancel, then to the
    standard IDNO / IDCANCEL dialog commands.

    Returns the number of dialogs dismissed.
    """
    import sys
    if sys.platform != "win32":
        return 0
    import ctypes
    from ctypes import wintypes

    u = ctypes.windll.user32
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                     wintypes.LPARAM)
    BM_CLICK = 0x00F5
    WM_COMMAND = 0x0111
    IDNO, IDCANCEL = 7, 2

    def _text(hwnd) -> str:
        buf = ctypes.create_unicode_buffer(256)
        u.GetWindowTextW(hwnd, buf, 256)
        return buf.value

    def _cls(hwnd) -> str:
        buf = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(hwnd, buf, 64)
        return buf.value

    dialogs: List[int] = []

    def _top(hwnd, _):
        if not u.IsWindowVisible(hwnd):
            return True
        if _cls(hwnd) != "#32770":          # standard dialog/message-box class
            return True
        wpid = wintypes.DWORD()
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value == pid:
            dialogs.append(hwnd)
        return True

    u.EnumWindows(WNDENUMPROC(_top), 0)

    dismissed = 0
    for dlg in dialogs:
        buttons: List[tuple] = []

        def _child(hwnd, _):
            if _cls(hwnd).lower() == "button":
                buttons.append((hwnd, _text(hwnd)))
            return True

        u.EnumChildWindows(dlg, WNDENUMPROC(_child), 0)

        def _norm(s: str) -> str:
            return s.replace("&", "").strip().lower()

        clicked = False
        for wants in (("no", "いいえ"), ("cancel", "キャンセル")):
            for hwnd, txt in buttons:
                if _norm(txt) in wants:
                    u.SendMessageW(hwnd, BM_CLICK, 0, 0)
                    clicked = True
                    break
            if clicked:
                break
        if not clicked:
            # No recognisable safe button -- send the standard dialog
            # commands (No, then Cancel) so a stuck dialog still closes.
            u.SendMessageW(dlg, WM_COMMAND, IDNO, 0)
            u.SendMessageW(dlg, WM_COMMAND, IDCANCEL, 0)
        dismissed += 1
    return dismissed


def _kill_proc_tree(proc) -> None:
    """Terminate a process and its children (so no orphaned LTspice
    window/dialog is left behind on timeout)."""
    import sys
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True)
        else:
            proc.kill()
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _ltspice_emit_netlist(asc_path: str, ltspice_exe: str,
                          timeout: float = 20.0) -> str:
    """Use LTspice to convert .asc to canonical .net (LTspice's own naming).

    `LTspice.exe -netlist input.asc` writes `input.net` next to the .asc.
    We copy the .asc into a temp dir to avoid polluting the source tree.

    A background watchdog dismisses any LTspice modal dialog that pops up
    during the run (e.g. the "duplicate overlapping components" prompt),
    so the call stays headless and never blocks on -- or flashes -- a
    Yes/No box. On timeout the whole process tree is killed so nothing is
    left orphaned. Returns the .net text on success; raises RuntimeError
    on failure (the caller falls back to the pure-Python extractor).
    """
    import threading

    if not _has_interactive_windows_desktop():
        raise RuntimeError(
            "LTspice -netlist requires an interactive Windows desktop"
        )

    asc = Path(asc_path).resolve()
    if not asc.exists():
        raise FileNotFoundError(asc)
    with tempfile.TemporaryDirectory() as d:
        work = Path(d)
        asc_copy = work / asc.name
        # .asc files are commonly written in cp1252/latin-1; preserve byte-fidelity.
        asc_copy.write_bytes(asc.read_bytes())

        proc = subprocess.Popen(
            [ltspice_exe, "-netlist", str(asc_copy)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )

        stop = threading.Event()

        def _watch():
            # Poll for and dismiss LTspice modal dialogs while it runs.
            while not stop.is_set():
                try:
                    _dismiss_ltspice_dialogs(proc.pid)
                except Exception:
                    pass
                stop.wait(0.25)

        watcher = threading.Thread(target=_watch, daemon=True)
        watcher.start()
        try:
            proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_proc_tree(proc)
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
            raise RuntimeError(f"LTspice -netlist timed out after {timeout}s")
        finally:
            stop.set()
            watcher.join(timeout=1.0)

        net = asc_copy.with_suffix(".net")
        if not net.exists():
            # LTspice sometimes returns nonzero even on success, so the
            # .net file (not the exit code) is the real success signal.
            raise RuntimeError(
                f"LTspice -netlist did not produce {net.name} "
                f"(rc={proc.returncode})"
            )
        # Decode the .net robustly. LTspice 26 writes UTF-8 (`µ` as
        # 0xC2 0xB5); older versions wrote cp1252/latin-1 (a bare 0xB5),
        # and some emit UTF-16. The shared decoder handles all of them in
        # one place (a stray latin-1 read once corrupted `250µ` into
        # `250Âµ`, which LTspice then parsed as 250 *seconds*, dilating
        # the .raw time axis 10⁶×).
        from .._shared import decode_asc_bytes, plain_warnings
        return plain_warnings(decode_asc_bytes(net.read_bytes()))


# =============================================================================
# ASCデータ構造
# =============================================================================

@dataclass
class AscWire:
    """WIRE要素"""
    x1: int
    y1: int
    x2: int
    y2: int


@dataclass
class AscFlag:
    """FLAG要素（ネットラベル・GND）"""
    x: int
    y: int
    name: str   # '0' = GND, otherwise net label


@dataclass
class AscSymbol:
    """SYMBOL要素（コンポーネント）"""
    symbol_type: str    # res, cap, ind, voltage, current, npn, etc.
    x: int
    y: int
    rotation: str       # R0, R90, R180, R270, M0, ...
    inst_name: str = ''
    value: str = ''
    value2: str = ''
    spice_model: str = ''
    spice_line: str = ''
    spice_line2: str = ''
    prefix: str = ''
    windows: List[str] = field(default_factory=list)
    symbol_path: str = ''  # full path from SYMBOL line (e.g. 'Opamps\\opamp')
    overrides: Dict[str, str] = field(default_factory=dict)


@dataclass
class AscText:
    """TEXT要素（ディレクティブ・コメント）"""
    x: int
    y: int
    text: str
    is_directive: bool = False  # ! prefix


# =============================================================================
# 共通端子オフセットテンプレート
# =============================================================================
# .asy シンボルファイルの PIN 座標を基準に、回転/ミラー変換で全方向を生成。
# 変換行列 (実測検証済み):
#   R0:  (x, y)     R90: (-y, x)    R180: (-x, -y)   R270: (y, -x)
#   M0:  (-x, y)    M90: (y, x)     M180: (x, -y)    M270: (-y, -x)


def _make_offsets(pins):
    """R0のピン座標タプルから全8回転のオフセット辞書を生成"""
    tf = {
        'R0':   lambda x, y: (x, y),
        'R90':  lambda x, y: (-y, x),
        'R180': lambda x, y: (-x, -y),
        'R270': lambda x, y: (y, -x),
        'M0':   lambda x, y: (-x, y),
        'M90':  lambda x, y: (y, x),
        'M180': lambda x, y: (x, -y),
        'M270': lambda x, y: (-y, -x),
    }
    return {rot: tuple(f(px, py) for px, py in pins)
            for rot, f in tf.items()}


# .asy PIN 座標 (R0方向)
# res.asy:     PIN 16 16, PIN 16 96
# cap.asy:     PIN 16 0,  PIN 16 64
# ind.asy:     PIN 16 16, PIN 16 96
# ind2.asy:    PIN 16 16, PIN 16 96
# polcap.asy:  PIN 16 0,  PIN 16 64
# voltage.asy: PIN 0 16,  PIN 0 96
# current.asy: PIN 0 0,   PIN 0 80
# battery.asy: PIN 0 16,  PIN 0 96
# diode.asy:   PIN 16 0,  PIN 16 64
# npn.asy:     PIN 64 0,  PIN 0 48,  PIN 64 96  (C, B, E)
# pnp.asy:     PIN 64 0,  PIN 0 48,  PIN 64 96  (C, B, E)
# nmos.asy:    PIN 48 0,  PIN 0 80,  PIN 48 96  (D, G, S)
# pmos.asy:    PIN 48 0,  PIN 0 80,  PIN 48 96  (D, G, S)

_2T_RES = _make_offsets(((16, 16), (16, 96)))
_2T_CAP = _make_offsets(((16, 0), (16, 64)))
_2T_IND = _make_offsets(((16, 16), (16, 96)))
_2T_VOLTAGE = _make_offsets(((0, 16), (0, 96)))
_2T_CURRENT = _make_offsets(((0, 0), (0, 80)))
_2T_BATTERY = _make_offsets(((0, 16), (0, 96)))
_2T_DIODE = _make_offsets(((16, 0), (16, 64)))
_2T_G = _make_offsets(((0, 96), (0, 16)))  # VCCS: pin1(out+)=下, pin2(out-)=上

# opamp.asy: 3-pin (inv, noninv, out)
# PIN -32 48 (invin, SpiceOrder 1), PIN -32 80 (noninvin, SpiceOrder 2), PIN 32 64 (out, SpiceOrder 3)
_3T_OPAMP = _make_offsets(((-32, 48), (-32, 80), (32, 64)))

# UniversalOpAmp*.asy: 5-pin (In+, In-, V+, V-, OUT) — 全バリアント共通
# PIN -32 16 (In+), PIN -32 -16 (In-), PIN 0 -32 (V+), PIN 0 32 (V-), PIN 32 0 (OUT)
_5T_UOPAMP = _make_offsets(((-32, 16), (-32, -16), (0, -32), (0, 32), (32, 0)))

# LT1001.asy 等の5ピンopamp（オフセットが異なる）
# PIN -32 80 (In+), PIN -32 48 (In-), PIN 0 32 (V+), PIN 0 96 (V-), PIN 32 64 (OUT)
_5T_LT1001 = _make_offsets(((-32, 80), (-32, 48), (0, 32), (0, 96), (32, 64)))

_3T_NPN = _make_offsets(((64, 0), (0, 48), (64, 96)))
_3T_PNP = _make_offsets(((64, 0), (0, 48), (64, 96)))
_3T_NMOS = _make_offsets(((48, 0), (0, 80), (48, 96)))
_3T_PMOS = _make_offsets(((48, 0), (0, 80), (48, 96)))
_3T_NJF = _make_offsets(((48, 0), (0, 64), (48, 96)))  # njf.asy実測値
_3T_PJF = _make_offsets(((48, 0), (0, 64), (48, 96)))   # pjf.asy実測値

# アンカーポイントオフセット（シンボル座標 → 端子座標）
TERMINAL_OFFSETS = {
    # 受動素子 (2端子)
    'res':      _2T_RES,
    'cap':      _2T_CAP,
    'ind':      _2T_IND,
    'ind2':     _2T_IND,
    'polcap':   _2T_CAP,

    # ソース (2端子)
    'voltage':  _2T_VOLTAGE,
    'current':  _2T_CURRENT,
    'battery':  _2T_BATTERY,

    # ダイオード系 (2端子)
    'diode':    _2T_DIODE,
    'schottky': _2T_DIODE,
    'zener':    _2T_DIODE,
    'led':      _2T_DIODE,
    'varactor': _2T_DIODE,
    'tvs':      _2T_DIODE,

    # スイッチ (2端子 + 制御)
    'sw':       _2T_CAP,

    # 制御ソース (2端子出力 + 2端子制御) — 出力端子のみ
    'e':        _2T_VOLTAGE,    # VCVS
    'e2':       _2T_VOLTAGE,
    'g':        _2T_G,          # VCCS (pin order reversed vs voltage)
    'g2':       _2T_G,
    'f':        _2T_CURRENT,    # CCCS
    'h':        _2T_VOLTAGE,    # CCVS
    'bv':       _2T_VOLTAGE,    # Behavioral voltage
    'bi':       _2T_CURRENT,    # Behavioral current
    'bi2':      _make_offsets(((0, 80), (0, 0))),  # pins reversed vs bi

    # クリスタル (2端子)
    'xtal':     _2T_CAP,

    # 伝送線路 (4端子→2端子近似)
    'tline':    _2T_CAP,
}

# 4端子素子のオフセット（出力2端子 + 制御2端子）
# e.asy:  PIN 0 16, PIN 0 96, PIN -48 32, PIN -48 80  (out+, out-, ctrl+, ctrl-)
# g.asy:  PIN 0 96, PIN 0 16, PIN -48 32, PIN -48 80  (out-, out+, ctrl+, ctrl-)
# sw.asy: PIN 0 16, PIN 0 96, PIN -48 80, PIN -48 32  (out+, out-, ctrl-, ctrl+)
# tline:  PIN -48 -16, PIN -48 16, PIN 48 -16, PIN 48 16
_4T_E = _make_offsets(((0, 16), (0, 96), (-48, 32), (-48, 80)))
_4T_E2 = _make_offsets(((0, 16), (0, 96), (-48, 80), (-48, 32)))  # e2: ctrl pins swapped
_4T_G = _make_offsets(((0, 96), (0, 16), (-48, 32), (-48, 80)))
_4T_G2 = _make_offsets(((0, 96), (0, 16), (-48, 80), (-48, 32)))  # g2: ctrl pins swapped
_4T_SW = _make_offsets(((0, 16), (0, 96), (-48, 80), (-48, 32)))
_4T_TLINE = _make_offsets(((-48, -16), (-48, 16), (48, -16), (48, 16)))

TERMINAL_OFFSETS_4 = {
    'e':     _4T_E,
    'e2':    _4T_E2,
    'g':     _4T_G,
    'g2':    _4T_G2,
    'sw':    _4T_SW,
    'tline': _4T_TLINE,
}

# 3端子素子のオフセット（別テーブル: C/D, B/G, E/S の3点）
TERMINAL_OFFSETS_3 = {
    'npn':   _3T_NPN,
    'pnp':   _3T_PNP,
    'nmos':  _3T_NMOS,
    'pmos':  _3T_PMOS,
    'njf':   _3T_NJF,
    'pjf':   _3T_PJF,
    'nigbt': _3T_NMOS,
    'opamp': _3T_OPAMP,   # 3-pin opamp (opamp.sub)
}

# 5端子素子のオフセット（opamp: In+, In-, V+, V-, OUT）
TERMINAL_OFFSETS_5 = {
    'universalopamp':  _5T_UOPAMP,
    'universalopamp1': _5T_UOPAMP,
    'universalopamp2': _5T_UOPAMP,
    'universalopamp3': _5T_UOPAMP,
    'universalopamp3a': _5T_UOPAMP,
    'universalopamp3b': _5T_UOPAMP,
    'universalopamp4': _5T_UOPAMP,
    'universalopamp5': _5T_UOPAMP,
    'lt1001':  _5T_LT1001,
    'lt1001a': _5T_LT1001,
    'lt1028':  _5T_LT1001,
    'lt1028a': _5T_LT1001,
}

# シンボルタイプ → SPICEプレフィックス
SYMBOL_TO_SPICE = {
    'res': 'R', 'cap': 'C', 'ind': 'L', 'ind2': 'L',
    'polcap': 'C',
    'voltage': 'V', 'current': 'I', 'battery': 'V',
    'diode': 'D', 'schottky': 'D', 'zener': 'D', 'led': 'D',
    'varactor': 'D', 'tvs': 'D', 'smdiode': 'D',
    'npn': 'Q', 'pnp': 'Q',
    'npn3': 'Q', 'pnp3': 'Q', 'npn4': 'Q', 'pnp4': 'Q',  # substrate variants
    'nmos': 'M', 'pmos': 'M',
    'nmos4': 'M', 'pmos4': 'M',                          # 4-pin (with body)
    'njf': 'J', 'pjf': 'J',
    'njf4': 'J', 'pjf4': 'J',
    'nigbt': 'Z',
    'e': 'E', 'e2': 'E', 'g': 'G', 'g2': 'G',
    'f': 'F', 'h': 'H',
    'bv': 'B', 'bi': 'B', 'bi2': 'B',
    'sw': 'S',
    'xtal': 'X',
    'tline': 'T',
    'opamp': 'U',
    'universalopamp': 'U', 'universalopamp1': 'U', 'universalopamp2': 'U',
    'universalopamp3': 'U', 'universalopamp3a': 'U', 'universalopamp3b': 'U',
    'universalopamp4': 'U', 'universalopamp5': 'U',
    'lt1001': 'U', 'lt1001a': 'U', 'lt1028': 'U', 'lt1028a': 'U',
}


# =============================================================================
# LTspice標準ライブラリ検索パス
# =============================================================================

# LTspice lib.zip の場所候補
_LTSPICE_LIB_ZIP_CANDIDATES = [
    Path(r'C:/Program Files/ADI/LTspice/lib.zip'),
    Path(r'C:/Program Files (x86)/ADI/LTspice/lib.zip'),
]

def _find_ltspice_lib_zip() -> Optional[Path]:
    """LTspice lib.zip を探す"""
    for p in _LTSPICE_LIB_ZIP_CANDIDATES:
        if p.is_file():
            return p
    # LOCALAPPDATA
    local = os.environ.get('LOCALAPPDATA', '')
    if local:
        p = Path(local) / 'Programs' / 'ADI' / 'LTspice' / 'lib.zip'
        if p.is_file():
            return p
    return None


# =============================================================================
# .asy ファイルパーサー (Improvement A)
# =============================================================================

@dataclass
class AsyPin:
    """PIN definition from .asy file"""
    x: int
    y: int
    direction: str  # LEFT, RIGHT, TOP, BOTTOM, NONE
    name: str = ''
    spice_order: int = 0


class AsyParser:
    """Parse .asy files to extract pin definitions and ordering."""

    _zip_file: Optional[zipfile.ZipFile] = None
    _zip_path: Optional[Path] = None

    @classmethod
    def _get_zip(cls) -> Optional[zipfile.ZipFile]:
        """Get (or open) the LTspice lib.zip"""
        zip_path = _find_ltspice_lib_zip()
        if zip_path is None:
            return None
        if cls._zip_file is None or cls._zip_path != zip_path:
            try:
                cls._zip_file = zipfile.ZipFile(str(zip_path), 'r')
                cls._zip_path = zip_path
            except Exception:
                return None
        return cls._zip_file

    @classmethod
    def parse_asy_text(cls, text: str,
                       _spice_model_out: Optional[List[str]] = None
                       ) -> Optional[List[AsyPin]]:
        """Parse .asy file content, return pins sorted by SpiceOrder.

        If _spice_model_out is provided (a list), appends the SpiceModel name.
        """
        pins: List[AsyPin] = []
        current_pin: Optional[AsyPin] = None

        for line in text.split('\n'):
            line = line.strip()
            if line.startswith('PIN '):
                if current_pin is not None:
                    pins.append(current_pin)
                parts = line.split()
                current_pin = AsyPin(
                    x=int(parts[1]) if len(parts) > 1 else 0,
                    y=int(parts[2]) if len(parts) > 2 else 0,
                    direction=parts[3] if len(parts) > 3 else 'NONE',
                )
            elif line.startswith('PINATTR ') and current_pin is not None:
                parts = line.split(' ', 2)
                if len(parts) >= 3:
                    if parts[1] == 'PinName':
                        current_pin.name = parts[2]
                    elif parts[1] == 'SpiceOrder':
                        try:
                            current_pin.spice_order = int(parts[2])
                        except ValueError:
                            pass
            elif line.startswith('SYMATTR SpiceModel '):
                model = line.split(' ', 2)[2] if len(line.split(' ', 2)) > 2 else ''
                if _spice_model_out is not None and model:
                    _spice_model_out.append(model)

        if current_pin is not None:
            pins.append(current_pin)

        if not pins:
            return None

        # Sort by SpiceOrder (0 means unspecified, put at end)
        pins.sort(key=lambda p: (p.spice_order == 0, p.spice_order))
        return pins

    @classmethod
    def symbol_text(cls, symbol_path: str, search_dirs=None) -> str:
        if not search_dirs:
            search_dirs = os.environ.get('LTSPICE_ASY_SEARCH_PATH', '').split(os.pathsep)
        name = symbol_path.replace(chr(92), '/')
        base = name.rsplit('/', 1)[-1]
        raw = None
        for directory in filter(None, search_dirs):
            for candidate in dict.fromkeys((name, base)):
                path = Path(directory) / (candidate + '.asy')
                if path.is_file():
                    raw = path.read_bytes()
                    break
            if raw is not None:
                break
        stock = raw is None
        if stock and name in cls._text_cache:
            return cls._text_cache[name]
        if stock:
            installed = cls._installed_symbols()
            path = installed.get(name.casefold()) or installed.get(base.casefold())
            if path is not None:
                raw = path.read_bytes()
        if raw is None:
            archive = cls._get_zip()
            if archive is not None:
                wanted = f'lib/sym/{name}.asy'.casefold()
                entries = archive.namelist()
                entry = next((e for e in entries if e.casefold() == wanted), None)
                if entry is None:
                    entry = next((e for e in entries if e.startswith('lib/sym/')
                                  and e.rsplit('/', 1)[-1].casefold() == base.casefold() + '.asy'), None)
                if entry is not None:
                    raw = archive.read(entry)
        from .._shared import decode_asc_bytes

        value = decode_asc_bytes(raw or b'')
        if stock:
            cls._text_cache[name] = value
        return value

    _text_cache: Dict[str, str] = {}

    @staticmethod
    @lru_cache(maxsize=1)
    def _installed_symbols():
        local = os.environ.get('LOCALAPPDATA')
        if not local:
            return {}
        root = Path(local) / 'LTspice' / 'lib' / 'sym'
        paths = {}
        for path in sorted(root.rglob('*.asy')):
            paths[path.relative_to(root).with_suffix('').as_posix().casefold()] = path
            paths.setdefault(path.stem.casefold(), path)
        return paths

    @classmethod
    def find_and_parse(cls, symbol_path: str, search_dirs=None) -> Optional[List[AsyPin]]:
        text = cls.symbol_text(symbol_path, search_dirs)
        return cls.parse_asy_text(text) if text else None

    @classmethod
    def get_terminal_offsets(cls, symbol_path: str, rotation: str,
                             search_dirs: Optional[List[Path]] = None
                             ) -> Optional[Tuple[Tuple[int, int], ...]]:
        """Get terminal positions (offsets from symbol origin) in SpiceOrder.

        Returns absolute offsets after applying rotation/mirror transform.
        """
        pins = cls.find_and_parse(symbol_path, search_dirs)
        if pins is None:
            return None

        # Apply rotation/mirror to pin coordinates
        offsets = []
        for pin in pins:
            if pin.spice_order == 0:
                continue  # Skip pins without SpiceOrder
            ox, oy = cls._transform_point(pin.x, pin.y, rotation)
            offsets.append((ox, oy))

        if not offsets:
            # If no SpiceOrder defined, use all pins in order
            for pin in pins:
                ox, oy = cls._transform_point(pin.x, pin.y, rotation)
                offsets.append((ox, oy))

        return tuple(offsets) if offsets else None

    @classmethod
    def get_spice_model(cls, symbol_path: str,
                        search_dirs: Optional[List[Path]] = None) -> str:
        """Get SpiceModel name from .asy file (e.g., 'sample' → 'SAMPLEHOLD')."""
        return cls.get_symbol_attr(symbol_path, 'SpiceModel', search_dirs)

    @classmethod
    def get_symbol_attr(cls, symbol_path: str, attr: str,
                        search_dirs: Optional[List[Path]] = None) -> str:
        """Read a single ``SYMATTR <attr>`` value from the symbol's .asy.

        LTspice symbols declare their SPICE class and default model via
        ``SYMATTR Prefix`` / ``SYMATTR Value`` (e.g. ``xtal`` carries
        ``Prefix C``, ``TowTom2`` carries ``Prefix X`` + ``Value TowTom2``).
        Returns ``''`` when the attribute or the .asy is not found.
        """
        needle = f'SYMATTR {attr} '
        text = cls.symbol_text(symbol_path, search_dirs)
        return next((line.strip()[len(needle):].strip() for line in text.splitlines()
                     if line.strip().startswith(needle)), '')

    @classmethod
    def get_symbol_rectangles(cls, symbol_path: str,
                              search_dirs: Optional[List[Path]] = None
                              ) -> List[Tuple[int, int, int, int]]:
        """The rectangles the symbol draws, each as left, top, right, bottom."""
        out = []
        for line in cls.symbol_text(symbol_path, search_dirs).splitlines():
            words = line.split()
            if len(words) >= 6 and words[0] == 'RECTANGLE':
                try:
                    x0, y0, x1, y1 = (int(w) for w in words[2:6])
                except ValueError:
                    continue
                out.append((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))
        return out

    @staticmethod
    def _transform_point(x: int, y: int, rotation: str) -> Tuple[int, int]:
        """Transform a point by LTspice rotation/mirror.

        LTspice rotations: R0, R90, R180, R270, M0, M90, M180, M270
        In LTspice coordinate system (Y increases downward):
        - R90 = 90 degrees clockwise
        - M = rotate, then mirror about the Y axis
        """
        angle = int(rotation[1:]) if len(rotation) > 1 else 0
        if angle == 90:
            x, y = -y, x
        elif angle == 180:
            x, y = -x, -y
        elif angle == 270:
            x, y = y, -x
        return (-x if rotation.startswith('M') else x, y)


# =============================================================================
# ASCパーサー
# =============================================================================

class AscParser:
    """LTSpice .ascファイルパーサー"""

    def __init__(self, asy_search_dirs: Optional[List[Path]] = None):
        self.wires: List[AscWire] = []
        self.flags: List[AscFlag] = []
        self.symbols: List[AscSymbol] = []
        self.texts: List[AscText] = []
        self.sheet_width: int = 880
        self.sheet_height: int = 680
        self.version: str = '4'
        self.asy_search_dirs: List[Path] = list(asy_search_dirs or [])
        self.source_dir: Optional[Path] = None  # directory of the .asc file

    def parse_file(self, filepath: str) -> 'AscParser':
        """ファイルからASCをパース"""
        path = Path(filepath)
        self.source_path = path.resolve()
        self.source_dir = path.parent
        # Add source directory to .asy search path
        if self.source_dir not in self.asy_search_dirs:
            self.asy_search_dirs.insert(0, self.source_dir)
        # The shared decoder reads UTF-16 (with or without a BOM), UTF-8 and cp1252.
        from .._shared import decode_sheet
        text = decode_sheet(path.read_bytes()).lstrip('\ufeff')
        if 'Version' not in text and 'SHEET' not in text:
            raise ValueError(f"Cannot decode {filepath}")
        return self.parse_string(text)

    def parse_string(self, text: str) -> 'AscParser':
        """文字列からASCをパース"""
        self.wires = []
        self.flags = []
        self.symbols = []
        self.texts = []
        self.ports = []

        lines = text.split('\n')
        current_symbol: Optional[AscSymbol] = None

        for line in lines:
            line = line.rstrip()
            if not line:
                continue

            if line.startswith('Version '):
                self.version = line.split(' ', 1)[1].strip()

            elif line.startswith('SHEET '):
                parts = line.split()
                if len(parts) >= 4:
                    self.sheet_width = int(parts[2])
                    self.sheet_height = int(parts[3])

            elif line.startswith('WIRE '):
                parts = line.split()
                if len(parts) >= 5:
                    self.wires.append(AscWire(
                        x1=int(parts[1]), y1=int(parts[2]),
                        x2=int(parts[3]), y2=int(parts[4])
                    ))

            elif line.startswith('FLAG '):
                parts = line.split()
                if len(parts) >= 4:
                    self.flags.append(AscFlag(
                        x=int(parts[1]), y=int(parts[2]),
                        name=' '.join(parts[3:])
                    ))

            elif line.startswith('IOPIN '):
                _, x, y, *_ = line.split()
                self.ports.append((int(x), int(y)))

            elif line.startswith('SYMBOL '):
                # 前のシンボルを確定
                if current_symbol:
                    self.symbols.append(current_symbol)

                parts = line.split()
                sym_type = parts[1] if len(parts) > 1 else ''
                # パス区切りを統一（backslash → 最後の部分のみ）
                sym_base = sym_type.split('\\')[-1].lower()

                current_symbol = AscSymbol(
                    symbol_type=sym_base,
                    x=int(parts[2]) if len(parts) > 2 else 0,
                    y=int(parts[3]) if len(parts) > 3 else 0,
                    rotation=parts[4] if len(parts) > 4 else 'R0',
                    symbol_path=sym_type,  # keep full path for .asy lookup
                )

            elif line.startswith('WINDOW ') and current_symbol:
                current_symbol.windows.append(line)

            elif line.startswith('SYMATTR ') and current_symbol:
                parts = line.split(' ', 2)
                attr_name = parts[1] if len(parts) > 1 else ''
                attr_value = parts[2] if len(parts) > 2 else ''

                current_symbol.overrides[attr_name] = attr_value
                if attr_name == 'InstName':
                    current_symbol.inst_name = attr_value
                elif attr_name == 'Prefix':
                    current_symbol.prefix = attr_value
                elif attr_name == 'Value':
                    current_symbol.value = attr_value
                elif attr_name == 'Value2':
                    current_symbol.value2 = attr_value
                elif attr_name == 'SpiceModel':
                    current_symbol.spice_model = attr_value
                elif attr_name == 'SpiceLine':
                    current_symbol.spice_line = attr_value
                elif attr_name == 'SpiceLine2':
                    current_symbol.spice_line2 = attr_value

            elif line.startswith('TEXT '):
                parts = line.split(' ', 5)
                if len(parts) >= 6:
                    raw_text = parts[5] if len(parts) > 5 else ''
                    is_dir = raw_text.startswith('!')
                    if is_dir:
                        raw_text = raw_text[1:]
                    self.texts.append(AscText(
                        x=int(parts[1]), y=int(parts[2]),
                        text=raw_text,
                        is_directive=is_dir,
                    ))
                elif len(parts) >= 5:
                    raw_text = parts[4] if len(parts) > 4 else ''
                    is_dir = raw_text.startswith('!')
                    if is_dir:
                        raw_text = raw_text[1:]
                    self.texts.append(AscText(
                        x=int(parts[1]), y=int(parts[2]),
                        text=raw_text,
                        is_directive=is_dir,
                    ))

        # 最後のシンボルを確定
        if current_symbol:
            self.symbols.append(current_symbol)

        return self

    def resolve_symbol(self, sym):
        """Read the selected symbol once and overlay the sheet attributes."""
        source = AsyParser.symbol_text(sym.symbol_path or sym.symbol_type, self.asy_search_dirs)
        attributes = {}
        block = False
        for line in source.splitlines():
            fields = line.split(maxsplit=2)
            if len(fields) == 3 and fields[0] == 'SYMATTR':
                attributes[fields[1]] = fields[2]
            elif fields == ['SymbolType', 'BLOCK']:
                block = True
        original_prefix = attributes.get('Prefix', '')
        original_model = attributes.get('SpiceModel', '')
        default_lines = (attributes.get('SpiceLine', ''), attributes.get('SpiceLine2', ''))
        for key, value in sym.overrides.items():
            attributes[key] = value
        prefix = attributes.get('Prefix', '' if source else SYMBOL_TO_SPICE.get(sym.symbol_type, 'X'))
        pins = AsyParser.parse_asy_text(source) or []
        pins = [pin for pin in pins if pin.spice_order] or pins
        if source:
            terms = tuple(
                (sym.x + x, sym.y + y)
                for x, y in (AsyParser._transform_point(pin.x, pin.y, sym.rotation) for pin in pins)
            )
        else:
            terms = self.get_component_terminals(sym)
        prefix = prefix.upper()[:1] or 'X'
        short = original_prefix.upper() == 'J' and len(terms or ()) == 2
        if short:
            prefix = 'J'
        # A prefix, also one set on the sheet, makes a block a plain card.
        named_kind = bool(attributes.get('Prefix'))
        inline_block = block and named_kind
        block = block and not named_kind
        value, value2, spice_model, spice_line, spice_line2 = (
            attributes.get(key, '') for key in ('Value', 'Value2', 'SpiceModel', 'SpiceLine', 'SpiceLine2')
        )
        file_extensions = ('.lib', '.sub', '.cir', '.mod')
        # A file-backed symbol keeps the file role when an instance replaces its name.
        model_is_file = prefix == 'X' and (
            original_model.casefold().endswith(file_extensions)
            or (not original_model and 'SpiceModel' not in sym.overrides
                and spice_model.casefold().endswith(file_extensions))
        )
        library = attributes.get('ModelFile', '') if prefix == 'X' else ''
        if model_is_file:
            library = library or spice_model
            if sym.prefix and not original_prefix.upper().startswith('X') and value:
                tail = [value]
            else:
                tail = [value2 or value or sym.symbol_type]
                tail.extend(line for line in default_lines if '=' in line)
        elif block:
            params = ' '.join(item for item in (value, spice_line, spice_line2)
                              if '=' in item or item and item is value)
            tail = [sym.symbol_type, 'params:', params] if params else [sym.symbol_type]
        else:
            if inline_block and spice_model == value:
                spice_model = ''
            if prefix == 'X' and value2 == value and 'Value2' not in sym.overrides:
                value2 = ''
            tail = [spice_model, value, value2, spice_line, spice_line2]
        attributes['_CardTail'] = [item for item in tail if item and item != '""']
        attributes['_Library'] = library
        return (prefix, attributes, pins, terms, block, original_prefix)

    def get_component_terminals(self, sym: AscSymbol) -> Optional[Tuple[Tuple[int,int], ...]]:
        """シンボルの端子座標を計算（4端子、2端子、3端子、5端子、.asy、または推定）"""
        # .asy ファイルからピン定義を取得 (Improvement A)
        asy_offsets = AsyParser.get_terminal_offsets(
            sym.symbol_path or sym.symbol_type,
            sym.rotation,
            search_dirs=self.asy_search_dirs if self.asy_search_dirs else None
        )
        if asy_offsets is not None:
            return tuple(
                (sym.x + off[0], sym.y + off[1]) for off in asy_offsets
            )

        # 4端子素子を先にチェック（E/G/SW/Tは2Tテーブルにも出力端子のみ登録されているため）
        offsets4 = TERMINAL_OFFSETS_4.get(sym.symbol_type, {}).get(sym.rotation)
        if offsets4 is not None:
            return tuple(
                (sym.x + off[0], sym.y + off[1]) for off in offsets4
            )

        # 2端子素子（ハードコードテーブル）
        offsets = TERMINAL_OFFSETS.get(sym.symbol_type, {}).get(sym.rotation)
        if offsets is not None:
            off1, off2 = offsets
            t1 = (sym.x + off1[0], sym.y + off1[1])
            t2 = (sym.x + off2[0], sym.y + off2[1])
            return (t1, t2)

        # 3端子素子（ハードコードテーブル）
        offsets3 = TERMINAL_OFFSETS_3.get(sym.symbol_type, {}).get(sym.rotation)
        if offsets3 is not None:
            return tuple(
                (sym.x + off[0], sym.y + off[1]) for off in offsets3
            )

        # 5端子素子（opamp: ハードコードテーブル）
        offsets5 = TERMINAL_OFFSETS_5.get(sym.symbol_type, {}).get(sym.rotation)
        if offsets5 is not None:
            return tuple(
                (sym.x + off[0], sym.y + off[1]) for off in offsets5
            )

        return None


# =============================================================================
# ネットリスト抽出器
# =============================================================================

def _decode_directive(text: str) -> str:
    return re.sub(r'\\([\\n])', lambda match: '\n' if match[1] == 'n' else '\\', text)


class NetlistExtractor:
    """ASCからSPICEネットリストを抽出する

    ワイヤ接続を辿って各コンポーネントの端子がどのノードに
    繋がっているかを特定し、SPICEネットリストを生成する。
    """

    def __init__(self, asc: AscParser, hierarchy=None, definitions=None):
        self.asc = asc
        # 座標 → ノード名のマッピング
        self.coord_to_node: Dict[Tuple[int,int], str] = {}
        self.resolved = {id(sym): asc.resolve_symbol(sym) for sym in asc.symbols}
        self.libraries = {}
        self.hierarchy = hierarchy if hierarchy is not None else {}
        self.top_level = definitions is None
        self.definitions = [] if definitions is None else definitions

    def extract(self) -> str:
        """SPICEネットリストを生成"""
        # Step 1: ワイヤで接続された座標をグループ化（同一ネット）
        net_groups = self._build_net_groups()

        # Notes a caller must see: they go into the netlist as comments,
        # because Python warnings do not reach a tool's caller.
        self.notes = []
        self._missing_mos_nodes = 0
        for group in net_groups:
            labels = {}
            for flag in self.asc.flags:
                if (flag.x, flag.y) in group:
                    labels.setdefault(flag.name.casefold(), flag.name)
            if group & self._wired and any('[' in label and ':' in label for label in labels):
                self.notes.append('unsupported bus wiring: ' + ', '.join(labels.values()))
            if len(labels) > 1:
                self.notes.append('one net carries several labels, and LTspice may keep another one: '
                                  + ', '.join(labels.values()))

        # Step 2: FLAGからノード名を割り当て
        self._assign_flag_names(net_groups)

        # Step 3: 全座標にノード名を割り当て
        self._assign_node_names(net_groups)

        # Step 4: コンポーネントのネットリスト行を生成
        lines = []
        lines.append('* Extracted from ASC')

        # Standard LTspice symbol_type per SPICE class. If the actual symbol
        # is something else (ind2, schottky, pnp, polcap, npn3, ...), emit a
        # hint comment so NetlistToAsc can restore the original SYMBOL kind.
        _DEFAULT_SYM_BY_PREFIX = {
            'R': {'res'}, 'C': {'cap'}, 'L': {'ind'},
            'V': {'voltage'}, 'I': {'current'},
            'D': {'diode'},
            'Q': {'npn'}, 'M': {'nmos'}, 'J': {'njf'},
            'E': {'e', 'e2'}, 'G': {'g', 'g2'}, 'F': {'f'}, 'H': {'h'},
            'B': {'bv', 'bi', 'bi2'}, 'S': {'sw'}, 'T': {'tline'},
        }
        for sym in self.asc.symbols:
            spice_line = self._symbol_to_spice(sym)
            if not spice_line:
                continue
            # Emit hint BEFORE the component line. NetlistParser's
            # ``pending_symbol_hint`` mechanism associates a ``* @sym=...``
            # comment with the NEXT component, so the comment must come
            # first.  Before v0.3.10 the hint was appended after the
            # component, which silently shifted every hint by one and
            # could orphan onto a SPICE class that doesn't match (e.g.
            # a polcap hint orphaning onto an Rload resistor → re-emitted
            # as a polcap, then dropped by the round-trip).
            first = spice_line.lstrip()[:1].upper()
            sym_type = (sym.symbol_type or '').lower()
            defaults = _DEFAULT_SYM_BY_PREFIX.get(first, set())
            # Do NOT emit a hint before an A-element line: NetlistParser
            # absorbs `A...` as a directive, so a preceding `* @sym=` would
            # have no component to bind to and would leak onto the *next*
            # real component (turning e.g. V1 into a bogus X§V1 ... sample).
            if (sym_type and sym_type not in defaults
                    and first not in ('X', 'A')):
                # Avoid leaking proprietary names: only emit the bare symbol
                # type string, no path or model.
                lines.append(f'* @sym={sym.symbol_type}')
            name, body = spice_line.split(maxsplit=1)
            array = re.fullmatch(r'(.*)\[(\d+):(\d+)\]', name)
            node_count = self._card_nodes
            fields = body.split(maxsplit=node_count)
            nodes = fields[:node_count]
            buses = [self._range(node) for node in nodes]
            if any(not bus and '[' in node and (array or ':' in node)
                   for node, bus in zip(nodes, buses)):
                self.notes.append(f'{name}: unsupported bus tap or range')
            if array:
                stem, first, last = array.groups()
                start, end = int(first), int(last)
                step = 1 if start <= end else -1
                indices = range(start, end + step, step)
                if any(bus and len(bus[1]) != len(indices) for bus in buses):
                    self.notes.append(f'{name}: unsupported bus width mismatch')
                for slot, index in enumerate(indices):
                    instance = fields.copy()
                    for pin, bus in enumerate(buses):
                        if bus and len(bus[1]) == len(indices):
                            instance[pin] = f'{bus[0]}[{bus[1][slot]}]'
                        elif slot and nodes[pin] in self._open_nodes:
                            # Every member of an array has open pins of its own.
                            instance[pin] = self._anonymous_name(nodes[pin][:3], 2)
                    lines.append(f'{stem}[{index}] {" ".join(instance)}')
            else:
                if any(buses):
                    self.notes.append(f'{name}: bus range on a scalar instance')
                lines.append(spice_line)

        # Step 5: ディレクティブ (Improvement B & E)
        # TEXT directives in .asc use literal \n as line separator.
        # We must restore them as real newlines. Multi-line .subckt blocks,
        # .model, .param, .lib, .include, .ic, continuation lines (+) are
        # all preserved.
        for text in self.asc.texts:
            if text.is_directive:
                # Split on literal \n (which appears as \\n in the parsed text)
                sub_lines = _decode_directive(text.text).splitlines()
                for sub in sub_lines:
                    sub = sub.strip()
                    if sub:
                        lines.append(sub)
            elif text.text.strip().startswith('.'):
                # Non-directive TEXT that looks like a SPICE directive
                # (sometimes users forget the ! prefix)
                sub_lines = _decode_directive(text.text).splitlines()
                for sub in sub_lines:
                    sub = sub.strip()
                    if sub and sub.startswith('.'):
                        lines.append(sub)

            elif text.text.startswith(';* WARNING:'):
                # A comment is one line, also with a written line break in it.
                lines.append(' '.join(_decode_directive(text.text[1:]).split()))

        for library in self.libraries.values():
            card = f'.lib {library}'
            if card.casefold() not in {line.casefold() for line in lines}:
                lines.append(card)
        if self.top_level:
            lines.extend(self.definitions)
        lines[1:1] = [f'* WARNING: {note}' for note in self.notes]
        lines.append('.end')
        return '\n'.join(lines)

    @staticmethod
    def _range(node):
        match = re.fullmatch(r'(.+)\[(\d+):(\d+)\]', node)
        if match:
            base, first, last = match.groups()
            start, end = int(first), int(last)
            step = 1 if start <= end else -1
            return base, range(start, end + step, step)
        return None

    def _add_block(self, sym, pins):
        name = sym.symbol_type
        relative = Path((sym.symbol_path or name).replace(chr(92), '/') + '.asc')
        child = next((Path(root) / candidate
                      for root in self.asc.asy_search_dirs
                      for candidate in dict.fromkeys((relative, Path(relative.name)))
                      if (Path(root) / candidate).is_file()), None)
        if child is None:
            self.notes.append(f'Block {name}: child sheet is missing')
            return
        child = child.resolve()
        key = name.casefold()
        if key in self.hierarchy:
            previous, complete = self.hierarchy[key]
            if previous != child or not complete:
                self.notes.append(f'Block {name}: conflicting or recursive child sheet')
            return
        if child == getattr(self.asc, 'source_path', None):
            self.notes.append(f'Block {name}: recursive child sheet')
            return
        sheet = AscParser(self.asc.asy_search_dirs).parse_file(str(child))
        port_names = {flag.name.casefold() for flag in sheet.flags
                      if (flag.x, flag.y) in sheet.ports}
        names = [pin.name for pin in pins]
        if len(names) != len(port_names) or {name.casefold() for name in names} != port_names:
            self.notes.append(f'Block {name}: child sheet ports do not match the symbol')
            return
        self.hierarchy[key] = (child, False)
        body = NetlistExtractor(sheet, self.hierarchy, self.definitions).extract().splitlines()[1:-1]
        self.hierarchy[key] = (child, True)
        self.definitions.extend([f'.subckt {name} {" ".join(names)}', *body, f'.ends {name}'])

    def _wires_cut_at_parts(self) -> List[AscWire]:
        """Wires as LTspice joins them: open between the pins of one part.

        A straight run of wire is divided where a label, another part's pin or
        the end of a wire in another direction meets it. LTspice removes the
        stretch between the outermost pins that one part has on such a piece.
        """
        from math import gcd

        lines: Dict[Tuple[int,int,int], List[Tuple[int,int]]] = {}
        result = []
        for w in self.asc.wires:
            dx, dy = w.x2 - w.x1, w.y2 - w.y1
            step = gcd(dx, dy)
            if not step:  # LTspice ignores a wire of no length
                continue
            if (dx, dy) < (0, 0):
                step = -step
            dx, dy = dx // step, dy // step
            low, high = sorted((w.x1 * dx + w.y1 * dy, w.x2 * dx + w.y2 * dy))
            lines.setdefault((dx, dy, w.x1 * dy - w.y1 * dx), []).append((low, high))

        parts = [set(self.resolved[id(sym)][3] or ()) for sym in self.asc.symbols]
        labels = {(flag.x, flag.y) for flag in self.asc.flags}
        for (dx, dy, offset), spans in lines.items():
            norm = dx * dx + dy * dy

            def places(points):
                return {x * dx + y * dy for x, y in points if x * dy - y * dx == offset}

            def wire(low, high):
                return AscWire(*((k * d + e) // norm for k in (low, high)
                                 for d, e in ((dx, offset * dy), (dy, -offset * dx))))

            runs: List[List[int]] = []
            for low, high in sorted(spans):
                if runs and low <= runs[-1][1]:
                    runs[-1][1] = max(runs[-1][1], high)
                else:
                    runs.append([low, high])
            on_line = [places(pins) for pins in parts]
            others = [w for w in self.asc.wires
                      if (w.x2 - w.x1) * dy != (w.y2 - w.y1) * dx]
            # Where two wires of this line meet on another wire, all join.
            joints = set()
            for k in {k for span in spans for k in span}:
                end = wire(k, k)
                if any(self._point_on_wire(end.x1, end.y1, w) for w in others):
                    joints.add(k)
            fixed = joints | places(labels) | places(
                point for w in others for point in ((w.x1, w.y1), (w.x2, w.y2)))
            for low, high in runs:
                gaps = []
                for index, pins in enumerate(on_line):
                    if len(pins) < 2:
                        continue
                    stops = fixed.union(*(on_line[:index] + on_line[index + 1:]))
                    stops = sorted({low, high} | {k for k in stops if low < k < high})
                    for start, end in zip(stops, stops[1:]):
                        inside = [k for k in pins if start <= k <= end]
                        if len(inside) > 1:
                            gaps.append((min(inside), max(inside)))
                pieces = []
                for start, end in sorted(gaps):
                    if low < start:
                        pieces.append((low, start))
                    low = max(low, end)
                if low < high:
                    pieces.append((low, high))
                for low, high in pieces:
                    stops = sorted({low, high} | {k for k in joints if low < k < high})
                    result.extend(wire(*pair) for pair in zip(stops, stops[1:]))
        return result

    def _build_net_groups(self) -> List[Set[Tuple[int,int]]]:
        """Join exact contacts represented by schematic records."""
        from collections import Counter

        pin_counts = Counter(
            pin for sym in self.asc.symbols
            for pin in self.resolved[id(sym)][3] or ()
        )
        self._attached = {pin for pin, count in pin_counts.items() if count > 1}
        self._attached.update((flag.x, flag.y) for flag in self.asc.flags)
        cut_wires = self._wires_cut_at_parts()
        wires = [((w.x1, w.y1), (w.x2, w.y2)) for w in cut_wires]
        for start, end in wires:
            self._attached.update((start, end))
        all_coords = dict.fromkeys([*pin_counts, *sorted(self._attached)])

        parent: Dict[Tuple[int,int], Tuple[int,int]] = {}

        def find(c):
            if c not in parent:
                parent[c] = c
            while parent[c] != c:
                parent[c] = parent[parent[c]]
                c = parent[c]
            return c

        def union(a, b):
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[ra] = rb

        self._wired = set()
        for wire, (start, end) in zip(cut_wires, wires):
            self._wired.update((start, end))
            union(start, end)
            for coord in all_coords:
                if coord != start and coord != end and self._point_on_wire(*coord, wire):
                    union(start, coord)
                    self._attached.add(coord)
                    self._wired.add(coord)

        named_coords = {}
        for flag in self.asc.flags:
            coord = (flag.x, flag.y)
            union(coord, named_coords.setdefault(flag.name.casefold(), coord))

        # Jumper / net-tie symbols are zero-ohm shorts, not components:
        # union their pins so the two nets collapse into one. This matches
        # LTspice's own netlister, which merges the nodes and drops the
        # jumper entirely (the component is suppressed in _symbol_to_spice).
        for sym in self.asc.symbols:
            if self.resolved[id(sym)][0] == 'J' and len(self.resolved[id(sym)][3] or ()) == 2:
                terms = self.resolved[id(sym)][3]
                if terms and len(terms) >= 2:
                    for t in terms[1:]:
                        union(terms[0], t)

        # グループ化
        groups: Dict[Tuple[int,int], Set[Tuple[int,int]]] = {}
        for c in all_coords:
            root = find(c)
            groups.setdefault(root, set()).add(c)

        return list(groups.values())

    @staticmethod
    def _point_on_wire(px: int, py: int, w: AscWire) -> bool:
        """点(px,py)がワイヤw上にあるかチェック（端点含む）"""
        return (min(w.x1, w.x2) <= px <= max(w.x1, w.x2)
                and min(w.y1, w.y2) <= py <= max(w.y1, w.y2)
                and (px - w.x1) * (w.y2 - w.y1) == (py - w.y1) * (w.x2 - w.x1))

    def _assign_flag_names(self, net_groups: List[Set[Tuple[int,int]]]):
        """FLAGの位置からノード名を割り当て"""
        for flag in sorted(self.asc.flags, key=lambda flag: (flag.name != '0', flag.name.casefold()), reverse=True):
            coord = (flag.x, flag.y)
            # このFLAGが所属するグループを探す
            for group in net_groups:
                if coord in group:
                    name = flag.name
                    for c in group:
                        self.coord_to_node[c] = name
                    break

    def _assign_node_names(self, net_groups: List[Set[Tuple[int,int]]]):
        """名前未割り当てのグループに自動名を付ける"""
        self._reserved_names = {flag.name.casefold() for flag in self.asc.flags}
        self._name_counters = {}
        self._open_nodes = set()
        for group in net_groups:
            # 既に名前があるか
            existing_name = None
            for c in group:
                if c in self.coord_to_node:
                    existing_name = self.coord_to_node[c]
                    break

            if existing_name is None:
                if group & self._wired:
                    existing_name = self._anonymous_name('N', 3)
                elif group & self._attached:
                    existing_name = self._anonymous_name('P', 3)
                else:
                    continue

            for c in group:
                if c not in self.coord_to_node:
                    self.coord_to_node[c] = existing_name

    def _anonymous_name(self, prefix: str, width: int) -> str:
        counter = 'open' if prefix in ('MP_', 'NC_') else prefix
        number = self._name_counters.get(counter, 0) + 1
        while f'{prefix}{number:0{width}d}'.casefold() in self._reserved_names:
            number += 1
        self._name_counters[counter] = number
        name = f'{prefix}{number:0{width}d}'
        if counter == 'open':
            self._open_nodes.add(name)
        return name

    def _get_node_at(self, coord: Tuple[int,int]) -> str:
        """座標のノード名を取得"""
        if coord not in self.coord_to_node:
            self.coord_to_node[coord] = self._anonymous_name('NC_', 2)
        return self.coord_to_node[coord]

    def _symbol_to_spice(self, sym: AscSymbol) -> Optional[str]:
        """シンボルをSPICEコンポーネント行に変換"""
        # Jumper / net-tie symbols are shorts, not components — their pins
        # were already merged in _build_net_groups. Emit nothing (matches
        # LTspice, which drops the jumper from the netlist).
        if self.resolved[id(sym)][0] == 'J' and len(self.resolved[id(sym)][3] or ()) == 2:
            return None

        terms = self.resolved[id(sym)][3]
        if not terms:
            import warnings

            note = f'No pin definition for LTspice symbol {sym.symbol_path or sym.symbol_type}'
            warnings.warn(note, stacklevel=2)
            self.notes.append(f'{note}: {sym.inst_name or "?"} is missing from this netlist')
            return None

        prefix, attributes, pins, terms, block, original_prefix = self.resolved[id(sym)]

        def default(attr):
            return attributes.get(attr, '')

        name = sym.inst_name or f'{prefix}?'
        if block or name[0].upper() != prefix:
            name = f'{prefix}§{name}'
        elif prefix == 'X' and sym.prefix and original_prefix.upper() != 'X':
            name = f'X§{name}'
        spice_model = default('SpiceModel')
        library = attributes['_Library']
        if library:
            self.libraries.setdefault(library.casefold(), library)
        tail = attributes['_CardTail']
        if prefix == 'X' and not tail:
            self.notes.append(f'{name}: the call names no subcircuit')
        if block:
            self._add_block(sym, pins)

        if prefix == 'A' and pins:
            connected = {pin.spice_order: self._get_node_at(term)
                         for pin, term in zip(pins, terms) if term in self._attached}
            common = connected.get(8, '0')
            slots = []
            for slot in range(1, 9):
                if slot not in connected:
                    # LTspice allocates an open-node number before tying the slot to common.
                    self._anonymous_name('NC_', 2)
                slots.append(connected.get(slot, common))
            self._card_nodes = 8
            return ' '.join([name, *slots, *tail])

        if prefix in ('R', 'C', 'L') and len(terms) > 2:
            terms = terms[:2]
        if len(terms) < {'R': 2, 'C': 2, 'L': 2, 'Q': 3}.get(prefix, 0):
            self.notes.append(f'{name}: missing nodes for prefix {prefix}')
            return None
        if prefix == 'Q' and len(terms) > 4:
            terms = terms[:3]

        nodes = None
        if prefix == 'X':
            ordered = [pin.spice_order for pin in pins if pin.spice_order]
            by_order = dict(zip(ordered, terms))
            if ordered and len(by_order) == len(ordered):
                nodes = [self._get_node_at(by_order[order]) if order in by_order
                         else self._anonymous_name('MP_', 2)
                         for order in range(1, max(ordered) + 1)]
        if nodes is None:
            nodes = [self._get_node_at(term) for term in terms]
        if prefix == 'M' and len(nodes) < 3:
            self.notes.append(f'{name}: missing MOSFET nodes')
            missing = 4 - len(nodes)
            nodes.extend(f'unconnected_pin{index}' for index in
                         range(self._missing_mos_nodes, self._missing_mos_nodes + missing))
            self._missing_mos_nodes += missing
        if prefix == 'M' and len(nodes) == 3:
            # LTspice writes the bulk also for a VDMOS model.
            nodes.append(nodes[-1] if terms[-1] in self._attached else self._anonymous_name('NC_', 2))
        if prefix == 'Q' and len(nodes) == 4:
            nodes[3] = f'[{nodes[3]}]'
        elif prefix == 'Q' and len(nodes) == 3 and (sym.prefix or spice_model):
            nodes.append('0')
        self._card_nodes = len(nodes)
        return ' '.join([name, *nodes, *tail])


# =============================================================================
# 便利関数
# =============================================================================

def asc_to_netlist(filepath: str,
                   asy_search_dirs: Optional[List[Path]] = None,
                   prefer_ltspice: Optional[bool] = None,
                   ltspice_exe: Optional[str] = None,
                   ltspice_timeout: float = 20.0) -> str:
    """ASCファイルからネットリストを抽出。

    Two backends:
      1. LTspice -netlist (canonical, matches LTspice's own anonymous-node
         numbering exactly). Used when `prefer_ltspice=True` (default when
         LTspice.exe is available).
      2. Pure-Python NetlistExtractor (fallback when LTspice not available
         or `prefer_ltspice=False`).

    The LTspice backend is canonical because its anonymous-node numbering
    (N001, N002, …) is generated by the same algorithm LTspice itself
    uses when reading the .asc, so the resulting .cir round-trips through
    LTspice's simulator without trace-name drift in the .raw output.

    Set env `LTSPICE_NETLIST_PREFER=0` (or pass `prefer_ltspice=False`)
    to force the pure-Python path — useful for environments without
    LTspice or when reproducibility across machines is required.
    """
    if prefer_ltspice is None:
        env = os.environ.get("LTSPICE_NETLIST_PREFER", "1")
        prefer_ltspice = env not in ("0", "false", "False", "")

    if prefer_ltspice:
        exe = ltspice_exe or _find_ltspice_exe()
        if exe:
            try:
                return _ltspice_emit_netlist(filepath, exe, timeout=ltspice_timeout)
            except Exception:
                # Fall through to pure-Python on any LTspice failure
                # (timeout, license issue, malformed .asc, etc.).
                pass

    parser = AscParser(asy_search_dirs=asy_search_dirs)
    parser.parse_file(filepath)
    extractor = NetlistExtractor(parser)
    return extractor.extract()
