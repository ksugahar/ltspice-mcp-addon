"""Where the add-on's tools may read files.

The add-on runs as its own server process, so it keeps its own list of
allowed folders. ``--allowed-path`` on the command line (repeatable) or
``LTSPICE_MCP_ADDON_ALLOWED_PATHS`` (folders joined by the OS path separator)
sets it. With neither, there is no sandbox, as with ltspice-mcp's own default;
a relative path is then taken from the working directory.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

ENV = "LTSPICE_MCP_ADDON_ALLOWED_PATHS"


class PathRefusedError(ValueError):
    """A path argument lies outside every allowed folder."""


class Sandbox:
    """The allowed folders, or none for no sandbox."""

    def __init__(self, roots: Iterable[str | Path] | None = None) -> None:
        cleaned = [Path(r).expanduser().resolve() for r in (roots or []) if str(r).strip()]
        self.roots: list[Path] | None = cleaned or None

    @classmethod
    def from_env(cls, extra: Iterable[str | Path] = ()) -> Sandbox:
        """Folders from ``extra`` (the command line) and then the environment."""
        roots = [str(p) for p in extra]
        value = os.environ.get(ENV, "")
        roots.extend(part for part in value.split(os.pathsep) if part.strip())
        return cls(roots)

    def base(self) -> Path:
        """The folder a relative path is taken from."""
        return self.roots[0] if self.roots else Path.cwd().resolve()

    def resolve(self, value: str) -> Path:
        """``value`` as an absolute path, refused when it leaves the sandbox."""
        path = Path(value).expanduser()
        if not path.is_absolute():
            path = self.base() / path
        path = path.resolve()
        if self.roots is None:
            return path
        for root in self.roots:
            if path == root or path.is_relative_to(root):
                return path
        allowed = ", ".join(str(r) for r in self.roots)
        raise PathRefusedError(
            f"{value!r} is outside the allowed folders ({allowed}); set --allowed-path "
            f"or {ENV} to reach it."
        )
