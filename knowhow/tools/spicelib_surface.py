"""List the public surface of the spicelib classes the MATLAB client mirrors.

Run with the pinned spicelib installed (the version in
knowhow/matlab/spicelib_api_compatibility.json) when moving the reference:

    python knowhow/tools/spicelib_surface.py > surface.json

It prints, per class, every public method and property spicelib defines
(members inherited from Python's own classes, such as threading.Thread, are
left out), with the signature of each method.
"""

from __future__ import annotations

import importlib
import importlib.metadata
import inspect
import json
from pathlib import Path

MANIFEST = Path(__file__).resolve().parents[1] / "matlab" / "spicelib_api_compatibility.json"


def surface() -> dict:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    out = {"spicelib": importlib.metadata.version("spicelib"), "classes": {}}
    for family in manifest["families"]:
        module_name, class_name = family["python"].rsplit(".", 1)
        cls = getattr(importlib.import_module(module_name), class_name)
        members = {}
        for name in sorted(dir(cls)):
            if name.startswith("_"):
                continue
            owner = next((c for c in inspect.getmro(cls) if name in c.__dict__), None)
            if owner is None or not owner.__module__.startswith("spicelib"):
                continue
            raw = owner.__dict__[name]
            if isinstance(raw, property):
                members[name] = {"kind": "property"}
            elif isinstance(raw, (staticmethod, classmethod)) or inspect.isfunction(raw):
                function = raw.__func__ if isinstance(raw, (staticmethod, classmethod)) else raw
                try:
                    signature = str(inspect.signature(function))
                except (TypeError, ValueError):
                    signature = "(...)"
                members[name] = {"kind": "method", "signature": signature}
            else:
                members[name] = {"kind": "attribute"}
        out["classes"][class_name] = members
    return out


if __name__ == "__main__":
    print(json.dumps(surface(), indent=1, sort_keys=True))
