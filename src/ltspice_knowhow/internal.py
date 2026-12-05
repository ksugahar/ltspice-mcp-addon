"""Optional private tools kept outside the published repository.

A checkout may hold a folder ``internal/`` at its root (git ignores it) with a
``circuit`` package whose ``circuit.tools`` module defines ``circuit_*``
functions. Those functions become extra ``knowhow`` ops on this machine
only. ``LTSPICE_KNOWHOW_INTERNAL_DIR`` points at another folder instead, and an
empty value turns the lookup off. Nothing here is required: without the folder
the ops are the published ones.
"""
from __future__ import annotations

import importlib
import inspect
import logging
import os
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

ENV = "LTSPICE_KNOWHOW_INTERNAL_DIR"


@dataclass(frozen=True)
class InternalOps:
    """What the internal folder offered: its ops, or why there are none."""

    folder: str | None
    ops: dict[str, Callable[..., Any]] = field(default_factory=dict)
    error: str | None = None


_lock = threading.Lock()
_cache: dict[str, InternalOps] = {}
_log = logging.getLogger(__name__)


def internal_dir() -> Path | None:
    """The folder to read private tools from, or None when there is none."""
    configured = os.environ.get(ENV)
    if configured is not None:
        return Path(configured) if configured.strip() else None
    candidate = Path(__file__).resolve().parents[2] / "internal"
    return candidate if candidate.is_dir() else None


def _inside(module: Any, folder: Path) -> bool:
    origin = getattr(module, "__file__", None)
    if not origin:
        return False
    try:
        Path(origin).resolve().relative_to(folder.resolve())
    except ValueError:
        return False
    return True


def _failed(folder: Path, reason: str, detail: str) -> InternalOps:
    # The reply says only the kind of failure; the detail (paths, the
    # exception text) stays in this machine's log.
    _log.warning("internal know-how folder %s gave no ops: %s", folder, detail)
    return InternalOps(str(folder), error=reason)


def _load(folder: Path) -> InternalOps:
    if not (folder / "circuit" / "tools.py").is_file():
        return InternalOps(str(folder), error="the internal folder has no circuit/tools.py")
    loaded = sys.modules.get("circuit")
    if loaded is not None and not _inside(loaded, folder):
        # The package name is process-wide: a ``circuit`` package from another
        # folder (or another project) is already imported, and importing again
        # would hand back its ops, not this folder's.
        return _failed(
            folder,
            "another 'circuit' package is already loaded in this process; restart the server",
            f"circuit is {getattr(loaded, '__file__', None)!r}",
        )
    text = str(folder)
    if text not in sys.path:
        # The private package imports itself by its own name, so its folder
        # stays on the path for as long as its ops are served.
        sys.path.insert(0, text)
    try:
        tools = importlib.import_module("circuit.tools")
        shared = importlib.import_module("circuit._shared")
        ensure = getattr(shared, "_ensure_parser_on_path", None)
        if callable(ensure):
            ensure()
    except Exception as exc:  # a broken private folder must not stop the server
        return _failed(
            folder,
            f"the internal folder failed to import ({type(exc).__name__}); see the server log",
            f"{type(exc).__name__}: {exc}",
        )
    if not _inside(tools, folder):
        return _failed(
            folder,
            "circuit.tools did not come from the internal folder; restart the server",
            f"circuit.tools is {getattr(tools, '__file__', None)!r}",
        )
    ops = {
        name: value
        for name, value in sorted(vars(tools).items())
        if name.startswith("circuit_") and inspect.isfunction(value)
    }
    return InternalOps(text, ops)


def internal_ops() -> InternalOps:
    """The internal folder's ``circuit_*`` functions.

    A folder that loaded is kept for the life of the process. A failure is not
    kept: the next call tries again, so a fixed folder needs no restart unless
    another ``circuit`` package was imported first.
    """
    folder = internal_dir()
    if folder is None:
        return InternalOps(None)
    key = str(folder)
    with _lock:
        found = _cache.get(key)
        if found is None:
            found = _load(folder)
            if found.error is None:
                _cache[key] = found
        return found
