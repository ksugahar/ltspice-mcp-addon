"""Shared paths and helpers for :mod:`ltspice`.

The training datasets (textbook DB, LTspice bundled examples, third-party
GitHub repos) are intentionally NOT shipped with this package -- only the
trained converter itself and a handful of author-authored test fixtures.
See README.md for the copyright rationale.
"""
from __future__ import annotations

import re

import os
from pathlib import Path

_PACKAGE_DIR = Path(__file__).parent              # src/ltspice_knowhow/
_PARSER_DIR = _PACKAGE_DIR / "parser"


def encode_asc_text(text: str) -> bytes:
    """Sheet text in an encoding LTspice reads: Latin-1, else UTF-16 LE.

    LTspice 26 takes UTF-8 bytes for Latin-1 (10µ becomes 10Âµ) and does not
    read a UTF-16 sheet that starts with a byte order mark. Latin-1 bytes that
    decode_asc_bytes would take for another encoding are not used either."""
    try:
        raw = text.encode("latin-1")
    except UnicodeEncodeError:
        return text.encode("utf-16-le")
    return raw if decode_asc_bytes(raw) == text else text.encode("utf-16-le")


def plain_warnings(line: str) -> str:
    """A warning comment as we write it: LTspice's netlist puts its own star
    before a sheet comment, which makes it ``* * WARNING:``."""
    return re.sub(r"(?m)^[ \t]*\*[ \t]*\*[ \t]*WARNING:", "* WARNING:", line)


def decode_sheet(raw: bytes) -> str:
    """The text of an .asc file. LTspice 26 never writes UTF-8 and reads it as
    Latin-1, so such a sheet gets a warning, as a comment that every reader
    of the sheet passes on."""
    text = decode_asc_bytes(raw)
    if raw.isascii() or raw[:2] in (b"\xff\xfe", b"\xfe\xff") or _bare_utf16(raw):
        return text
    try:
        raw.decode("utf-8")
    except UnicodeDecodeError:
        return text
    return text.rstrip("\r\n") + (
        "\nTEXT 0 0 Left 2 ;* WARNING: This sheet file is UTF-8, which LTspice reads as Latin-1: "
        "it sees other characters in names and values such as 10\u00b5\n")


# Control codes of Latin-1, or a character in UTF-8: Latin-1 sheets hardly have them.
_NOT_LATIN1 = re.compile(rb"[\x80-\x9f]|[\xc2-\xdf][\x80-\xbf]|[\xe0-\xef][\x80-\xbf]{2}")


def repair_sheet_bytes(raw: bytes) -> tuple[str, bytes]:
    """Why LTspice misreads an .asc file, and the bytes it reads as meant.

    The reason is empty, and the bytes are the same, for a sheet LTspice reads.
    Only the encoding changes: every character and line ending stays. Raises
    ValueError for a file that is not a sheet, does not decode cleanly or is
    8-bit text whose encoding cannot be told."""
    if raw[:3] == b"\xef\xbb\xbf":
        reason, codec, body = "UTF-8 with a byte order mark: LTspice does not open it", "utf-8", raw[3:]
    elif raw[:2] == b"\xff\xfe":
        reason, codec, body = "UTF-16 with a byte order mark: LTspice does not open it", "utf-16-le", raw[2:]
    elif raw[:2] == b"\xfe\xff":
        reason, codec, body = "UTF-16 BE: LTspice does not open it", "utf-16-be", raw[2:]
    elif _bare_utf16(raw) == "utf-16-be":
        reason, codec, body = "UTF-16 BE: LTspice does not open it", "utf-16-be", raw
    elif _bare_utf16(raw):
        reason, codec, body = "", "utf-16-le", raw
    else:
        reason, codec, body = "UTF-8: LTspice reads other characters", "utf-8", raw
        try:
            raw.decode("utf-8")
        except UnicodeDecodeError:
            reason, codec = "", "latin-1"  # 8-bit text, as LTspice takes it
        if raw.isascii():
            reason = ""
    try:
        text = body.decode(codec)
    except UnicodeDecodeError as exc:
        raise ValueError(f"damaged {codec} text at byte {exc.start}") from exc
    if not re.match(r"version\s+\d[\d.]*\s*\n\s*sheet[ \t]+\d+[ \t]+-?\d+[ \t]+-?\d+\s*?(\n|$)", text, re.IGNORECASE):
        raise ValueError("not an LTspice sheet: it does not start with a Version and a SHEET line")
    if codec == "latin-1" and _NOT_LATIN1.search(raw):
        raise ValueError("8-bit text in an encoding that cannot be told, such as Shift-JIS or damaged UTF-8: "
                         "LTspice reads it as Latin-1. If LTspice shows wrong characters, save it as UTF-8 "
                         "and run this again")
    if not reason:
        return "", raw
    fixed = encode_asc_text(text)
    if decode_asc_bytes(fixed) != text:
        raise ValueError("the text does not survive a change of encoding")
    return reason, fixed


def _bare_utf16(raw: bytes) -> str:
    """The UTF-16 codec of bytes without a mark, or an empty string.

    Sheets and netlists begin with ASCII text, whatever follows. Elsewhere a
    quarter-or-more NUL density is a reliable tell."""
    head = raw[:400]
    if len(raw) >= 4 and raw[0] and raw[2] and not raw[1] and not raw[3]:
        return "utf-16-le"
    if len(raw) >= 4 and raw[1] and raw[3] and not raw[0] and not raw[2]:
        return "utf-16-be"
    if head.count(0) > len(head) // 4:
        return "utf-16-le" if head[1::2].count(0) >= head[0::2].count(0) else "utf-16-be"
    return ""


def decode_asc_bytes(raw: bytes) -> str:
    """Decode .asc / .net bytes to text, covering every encoding LTspice
    has shipped over the years.

    LTspice files appear in the wild as:
      - UTF-16 LE with BOM (LTspice 17+, the common modern case)
      - UTF-16 LE/BE *without* a BOM (some bundled symbol-test schematics
        such as ``UniversalOpAmp*.asc`` -- the case that motivated this)
      - UTF-8 (with or without BOM)
      - Windows-1252 / Latin-1 (older 8-bit; e.g. a bare 0xB5 for µ)

    The historical `raw[:2] == b"private-runtime-path"` check only caught BOM-marked
    UTF-16 LE; a BOM-less UTF-16 file decoded as UTF-8 yields text riddled
    with NUL characters, so `Version` / `SHEET` / `WIRE` never match and
    the schematic reads as empty.  This helper detects that case by the
    tell-tale density of NUL bytes (ASCII text in UTF-16 has a NUL in
    every other byte) and is shared by the CLI reader and the parser so
    both agree.
    """
    if raw[:2] == b"\xff\xfe":
        return raw[2:].decode("utf-16-le", errors="replace")
    if raw[:2] == b"\xfe\xff":
        return raw[2:].decode("utf-16-be", errors="replace")
    if raw[:3] == b"\xef\xbb\xbf":
        return raw[3:].decode("utf-8", errors="replace")
    bare = _bare_utf16(raw)
    if bare:
        return raw.decode(bare, errors="replace")
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")
