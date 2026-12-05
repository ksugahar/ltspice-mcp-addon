"""The ``knowhow`` tool: offline circuit know-how ops from ``ltspice_knowhow``.

One tool with an ``op`` argument: ``op="list"`` names every op with its
signature and summary, and any other op calls that function with ``args``.
Published ops work on the text they are given and start no simulator. A
checkout with a private ``internal/`` folder adds its ops, marked
``source: "internal"``; those may run LTspice.

The tool holds every op to its own rules on arguments: a path is resolved
through the add-on's sandbox, and an argument that would write a file or
choose an executable is not served.
"""

from __future__ import annotations

import inspect
import json
from typing import Any

from ltspice_mcp_addon.paths import Sandbox

LIST_OP = "list"

#: Arguments naming one file or folder the op reads.
PATH_ARGS = frozenset({"raw_file", "raw_dir", "cir_file", "image_path", "root"})
#: Arguments naming a list of folders the op reads.
PATH_LIST_ARGS = frozenset({"asy_search_dirs"})
#: Arguments the tool does not serve, with the reason a refusal gives. Each op
#: returns its whole report in the reply, so nothing is lost without them.
WITHHELD_ARGS = {
    "save_dir": "knowhow writes no files; the report is in the reply",
}
#: Any argument ending in ``_exe`` names an executable to run; the tool runs
#: only what the op finds itself.
EXECUTABLE_SUFFIX = "_exe"
#: Library functions the tool does not serve at all.
WITHHELD_OPS = {
    "schemdraw_to_netlist": "it executes the Schemdraw script as Python",
}

DESCRIPTION = (
    "Offline circuit know-how, called by op with keyword args: ASC/CIR/Schemdraw "
    "conversion, lint and info, node-name-invariant topology comparison, .measure "
    "log summaries, operation reading of a netlist (blocks, probe coverage, "
    "waveform-shape checks, review and EDA handoff packets), solver-neutral "
    "review gates and drills, design seeds and forge drills, prior-art search "
    "plans, Lcapy symbolic analysis, and SPICE simulator theory with MNA demos. "
    "op='list' (the default) names every op with its signature. Published ops "
    "start no simulator and write no files. Path args obey the add-on's allowed "
    "folders."
)


class KnowhowOpError(ValueError):
    """The op or its arguments cannot be served."""


def _ops() -> dict[str, tuple[str, Any]]:
    from ltspice_knowhow.ops import all_ops

    return {name: entry for name, entry in all_ops().items() if name not in WITHHELD_OPS}


def withheld(arg: str) -> str | None:
    """Why the tool does not serve ``arg``, or None when it does."""
    if arg in WITHHELD_ARGS:
        return WITHHELD_ARGS[arg]
    if arg.endswith(EXECUTABLE_SUFFIX):
        return "knowhow runs only the executable the op finds itself"
    return None


def _served_signature(fn: Any) -> inspect.Signature:
    """The op's signature without the arguments the tool does not serve."""
    signature = inspect.signature(fn)
    kept = [p for p in signature.parameters.values() if withheld(p.name) is None]
    return signature.replace(parameters=kept)


def _listing() -> dict[str, Any]:
    from ltspice_knowhow.internal import internal_ops

    rows = []
    for name, (source, fn) in _ops().items():
        doc = inspect.getdoc(fn) or ""
        rows.append(
            {
                "op": name,
                "source": source,
                "signature": str(_served_signature(fn)),
                "summary": doc.splitlines()[0] if doc else "",
            }
        )
    private = internal_ops()
    internal: dict[str, Any] = {
        "configured": private.folder is not None,
        "ops": sum(1 for row in rows if row["source"] == "internal"),
    }
    if private.error:
        internal["error"] = private.error
    return {"op": LIST_OP, "ops": rows, "internal": internal}


def as_json_value(value: Any) -> Any:
    """Text holding a JSON object or array, decoded; anything else unchanged."""
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value
    if isinstance(value, tuple):
        return list(value)
    return value


def _checked_args(name: str, args: dict[str, Any], sandbox: Sandbox) -> dict[str, Any]:
    """``args`` with each path resolved through the sandbox.

    Raises ``KnowhowOpError`` for a withheld argument and ``PathRefusedError``
    for a path outside the allowed folders.
    """
    checked = dict(args)
    for key, value in args.items():
        reason = withheld(key)
        if reason is not None:
            raise KnowhowOpError(f"op {name!r} is not served with {key!r}: {reason}.")
        if key in PATH_ARGS and isinstance(value, str) and value.strip():
            checked[key] = str(sandbox.resolve(value))
        elif key in PATH_LIST_ARGS and isinstance(value, list):
            checked[key] = [
                str(sandbox.resolve(item)) if isinstance(item, str) and item.strip() else item
                for item in value
            ]
    return checked


def run_op(op: str, args: dict[str, Any], sandbox: Sandbox | None = None) -> dict[str, Any]:
    """Run one op synchronously and return the reply payload."""
    sandbox = sandbox or Sandbox()
    name = op.strip().removeprefix("circuit_")
    if name == LIST_OP:
        if args:
            raise KnowhowOpError(f"op 'list' takes no args; got {sorted(args)}.")
        return _listing()
    if name in WITHHELD_OPS:
        raise KnowhowOpError(f"op {name!r} is not served: {WITHHELD_OPS[name]}.")
    entry = _ops().get(name)
    if entry is None:
        raise KnowhowOpError(f"knowhow has no op {op!r}; op='list' names every op.")
    source, fn = entry
    checked = _checked_args(name, args, sandbox)
    served = _served_signature(fn)
    try:
        served.bind(**checked)
    except TypeError as exc:
        raise KnowhowOpError(f"op {name!r} takes {served}: {exc}") from exc
    return {"op": name, "source": source, "result": as_json_value(fn(**checked))}
