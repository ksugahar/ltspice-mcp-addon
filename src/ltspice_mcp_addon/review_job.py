"""``review_job``: what the logs of a batch of LTspice runs say together.

ltspice-mcp reports each run on its own. This tool reads the LTspice logs a
batch left (a job's folder, or the log files) and says what only shows across
them:

- ``error_in_produced_run``: runs that wrote results although LTspice called a
  line of their log an error. LTspice 26 writes "ERROR: Node a is floating ..."
  and still solves the circuit (recorded: log/err_floating_node), so a run
  that looks fine may rest on a node with no DC path.
- ``meas_failed_in_every_run``: a ``.meas`` that LTspice could not take in any
  run that names it, which points at the measurement rather than the circuit
  (recorded: log/meas_failed).
- ``meas_failed_in_some_runs``: the same, in some runs only.

A run counts as having written results when a non-empty ``.raw`` sits beside
its log or its log holds a measured value. Nothing is run.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from ltspice_mcp_addon.paths import Sandbox

#: Runs listed per observation; the count says how many there were.
RUN_CAP = 10
#: Logs read at most from the folders given.
LOG_CAP = 5000

_ERROR_LINE = re.compile(r"^ERROR:\s*(?P<text>.+?)\s*$")
_FAILED = re.compile(r'^Measurement "(?P<name>[^"]+)" FAIL\'ed\s*$')
#: A measured value as LTspice 26 prints it: ``name: expression=value ...``,
#: or ``name=value ...`` for a TRIG/TARG (recorded: deck/meas_when_td).
_MEASURED = re.compile(r"^(?P<name>[A-Za-z_][\w.]*)(?::\s+\S.*=|=\S)")


def _decode(data: bytes) -> str:
    if data.startswith(b"\xff\xfe") or (len(data) > 1 and data[1:2] == b"\x00"):
        return data.decode("utf-16-le", errors="replace").lstrip("﻿")
    return data.decode("utf-8", errors="replace").lstrip("﻿")


def read_log(path: Path) -> dict[str, Any]:
    """The facts of one run's log that the review uses."""
    lines = _decode(path.read_bytes()).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    errors, failed, measured = [], [], []
    for line in lines:
        if (match := _ERROR_LINE.match(line)) is not None:
            errors.append(match["text"])
        elif (match := _FAILED.match(line)) is not None:
            failed.append(match["name"])
        elif (match := _MEASURED.match(line)) is not None:
            measured.append(match["name"])
    raw = path.with_suffix(".raw")
    produced = (raw.is_file() and raw.stat().st_size > 0) or bool(measured)
    return {
        "log": str(path),
        "produced": produced,
        "errors": list(dict.fromkeys(errors)),
        "failed": list(dict.fromkeys(failed)),
        "measured": list(dict.fromkeys(measured)),
    }


def _is_run_log(path: Path) -> bool:
    """A simulator's log of a run: not empty, and not the captured console
    output that ltspice-mcp keeps beside it (``*.exe.log``)."""
    return not path.name.casefold().endswith(".exe.log") and path.stat().st_size > 0


def _logs(paths: list[str], sandbox: Sandbox) -> list[Path]:
    found: list[Path] = []
    for value in paths:
        path = sandbox.resolve(value)
        if path.is_dir():
            logs = (p for p in sorted(path.rglob("*.log")) if _is_run_log(p))
            found.extend(list(logs)[: LOG_CAP - len(found)])
        elif path.is_file():
            found.append(path)
        else:
            raise FileNotFoundError(f"{value!r} is neither a log file nor a folder")
        if len(found) >= LOG_CAP:
            break
    return list(dict.fromkeys(found))


def _runs(rows: list[dict[str, Any]]) -> dict[str, Any]:
    named = [row["log"] for row in rows]
    reply: dict[str, Any] = {"count": len(named), "runs": named[:RUN_CAP]}
    if len(named) > RUN_CAP:
        reply["runs_left_out"] = len(named) - RUN_CAP
    return reply


def review(paths: list[str], sandbox: Sandbox | None = None) -> dict[str, Any]:
    """Review the logs under ``paths`` (log files or folders)."""
    sandbox = sandbox or Sandbox()
    logs = _logs(paths, sandbox)
    rows = [read_log(path) for path in logs]
    observations: list[dict[str, Any]] = []

    by_error: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        if row["produced"]:
            for text in row["errors"]:
                by_error[text].append(row)
    for text, hit in by_error.items():
        observations.append(
            {
                "kind": "error_in_produced_run",
                "text": f"ERROR: {text}",
                "detail": f"{len(hit)} run(s) wrote results although LTspice called a line "
                "of their log an error; check the circuit before using those results.",
                **_runs(hit),
            }
        )

    named: dict[str, list[dict[str, Any]]] = defaultdict(list)
    failing: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        for name in row["failed"] + row["measured"]:
            named[name.casefold()].append(row)
        for name in row["failed"]:
            failing[name.casefold()].append(row)
    for key, hit in failing.items():
        name = next(n for n in hit[0]["failed"] if n.casefold() == key)
        every = len(hit) == len(named[key])
        observations.append(
            {
                "kind": "meas_failed_in_every_run" if every else "meas_failed_in_some_runs",
                "meas": name,
                "detail": (
                    f"LTspice could not take .meas {name} in any of the {len(hit)} run(s) "
                    "that name it: look at the measurement (its level, window or the "
                    "measurement it depends on) before the circuit."
                    if every
                    else f"LTspice could not take .meas {name} in {len(hit)} of the "
                    f"{len(named[key])} run(s) that name it."
                ),
                **_runs(hit),
            }
        )

    return {
        "logs": len(rows),
        "produced": sum(1 for row in rows if row["produced"]),
        "logs_capped": len(logs) >= LOG_CAP,
        "observations": observations,
    }


DESCRIPTION = (
    "Review the LTspice logs a batch of runs left (a job's output folder or log files), "
    "for what shows only across runs: runs that wrote results although their log has an "
    "ERROR line (LTspice 26 solves a circuit with a floating node and says so only "
    "there), and .meas that failed in every run or in some. Use it after ltspice-mcp's "
    "run_experiments; it runs nothing."
)
