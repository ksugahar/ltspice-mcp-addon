"""Every public member of the pinned spicelib classes exists in the MATLAB client.

knowhow/matlab/spicelib_surface.json is generated from the pinned spicelib with
knowhow/tools/spicelib_surface.py. A member counts as present when the MATLAB
class (or an ltspice.* superclass) defines a method or property with the
spicelib name or its camelCase form. Regenerate the JSON when the reference
version in spicelib_api_compatibility.json moves; this test then lists what the
MATLAB client still lacks.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

MATLAB = Path(__file__).resolve().parents[1] / "matlab"
PACKAGE = MATLAB / "+ltspice"


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(part[:1].upper() + part[1:] for part in rest)


def _members(class_name: str) -> set[str]:
    source = (PACKAGE / f"{class_name}.m").read_text(encoding="utf-8")
    names = set(re.findall(r"^\s*function\s+(?:\[[^\]]*\]\s*=\s*|\w+\s*=\s*)?(\w+)", source, re.M))
    names |= set(re.findall(r"[;,]\s*function\s+(?:\[[^\]]*\]\s*=\s*|\w+\s*=\s*)?(\w+)", source))
    for header, body in re.findall(r"^\s*properties\b([^\n]*)\n?(.*?)^\s*end\b", source, re.M | re.S):
        text = header.split(")", 1)[-1] if header.strip().startswith("(") else header
        for chunk in re.split(r"[;\n]", text + "\n" + body):
            match = re.match(r"\s*,?\s*([A-Za-z]\w*)\b", chunk)
            if match and match.group(1) != "end":
                names.add(match.group(1))
    parent = re.search(r"classdef\s+\w+\s*<\s*ltspice\.(\w+)", source)
    if parent:
        names |= _members(parent.group(1))
    return names


def test_surface_reference_matches_manifest() -> None:
    surface = json.loads((MATLAB / "spicelib_surface.json").read_text(encoding="utf-8"))
    manifest = json.loads((MATLAB / "spicelib_api_compatibility.json").read_text(encoding="utf-8"))
    assert manifest["reference"] == {"spicelib": surface["spicelib"]}
    assert sorted(surface["classes"]) == sorted(f["matlab"].split(".")[-1] for f in manifest["families"])


def test_every_spicelib_member_exists_in_matlab() -> None:
    surface = json.loads((MATLAB / "spicelib_surface.json").read_text(encoding="utf-8"))
    missing = {}
    for class_name, members in surface["classes"].items():
        have = _members(class_name)
        lacking = sorted(name for name in members if name not in have and _camel(name) not in have)
        if lacking:
            missing[class_name] = lacking
    assert missing == {}
