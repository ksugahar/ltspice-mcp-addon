"""An add-on MCP server for ltspice-mcp: what ltspice-mcp and LTspice's own
MCP bridge do not offer, served beside them."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("ltspice-mcp-addon")
except PackageNotFoundError:  # a source tree that is not installed
    __version__ = "0+unknown"
