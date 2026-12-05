"""stdio MCP server of the add-on.

Run with ``ltspice-mcp-addon`` (or ``python -m ltspice_mcp_addon``) beside the
``ltspice-mcp`` server. The add-on offers only what ltspice-mcp and LTspice's
own MCP bridge do not: simulation, schematic editing and waveform reading stay
with them.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from typing import Any

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from ltspice_mcp_addon import __version__, knowhow_tool
from ltspice_mcp_addon.paths import Sandbox

SERVER_NAME = "ltspice-mcp-addon"

INSTRUCTIONS = (
    "An add-on to the ltspice-mcp server; use the two side by side. ltspice-mcp "
    "runs the simulations, edits schematics and reads results; this server adds "
    "offline circuit know-how (the knowhow tool: op='list' names every op). It "
    "starts no simulator from a published op and writes no files."
)


def build_server(sandbox: Sandbox | None = None) -> MCPServer:
    """Create the server with every add-on tool registered on it."""
    sandbox = sandbox or Sandbox.from_env()
    server = MCPServer(SERVER_NAME, version=__version__, instructions=INSTRUCTIONS)

    @server.tool(
        name="knowhow",
        title="Circuit Know-How",
        description=knowhow_tool.DESCRIPTION,
        annotations=ToolAnnotations(
            read_only_hint=True,
            destructive_hint=False,
            idempotent_hint=True,
            open_world_hint=False,
        ),
    )
    async def knowhow(op: str = knowhow_tool.LIST_OP, args: dict[str, Any] | None = None) -> dict:
        """Run one know-how op; op='list' names every op with its arguments."""
        return await anyio.to_thread.run_sync(
            knowhow_tool.run_op, op, dict(args or {}), sandbox
        )

    return server


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog=SERVER_NAME, description=__doc__)
    parser.add_argument(
        "--allowed-path",
        action="append",
        default=[],
        metavar="DIR",
        help="a folder the tools may read (repeatable); none means no sandbox",
    )
    parser.add_argument("--version", action="version", version=__version__)
    options = parser.parse_args(argv)
    build_server(Sandbox.from_env(options.allowed_path)).run()
