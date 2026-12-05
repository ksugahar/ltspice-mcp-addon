"""stdio MCP server of the add-on.

Run with ``ltspice-mcp-addon`` (or ``python -m ltspice_mcp_addon``) beside the
``ltspice-mcp`` server. The add-on offers only what ltspice-mcp and LTspice's
own MCP bridge do not: simulation, schematic editing and waveform reading stay
with them.
"""

from __future__ import annotations

import argparse
import functools
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import anyio.to_thread
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from ltspice_mcp_addon import __version__, check_deck, check_ssc, knowhow_tool, review_job
from ltspice_mcp_addon.paths import Sandbox

SERVER_NAME = "ltspice-mcp-addon"

INSTRUCTIONS = (
    "An add-on to the ltspice-mcp server; use the two side by side. ltspice-mcp "
    "runs the simulations, edits schematics and reads results; this server adds "
    "check_deck (LTspice 26 deck checks to make before a run), review_job (what a "
    "batch's logs say together, after a run), check_subcircuit2ssc (what MATLAB's "
    "subcircuit2ssc will do with a subcircuit) and knowhow (offline circuit know-how; "
    "op='list' names every op). It starts no simulator from a published op and "
    "writes no files."
)


def explained(
    fn: Callable[..., Awaitable[dict[str, Any]]],
) -> Callable[..., Awaitable[dict[str, Any]]]:
    """Send the reason of a failure the tool expects (a bad argument, a path
    outside the sandbox, a missing file) to the client. The MCP SDK sends only
    "Error executing tool <name>" for any other exception."""

    @functools.wraps(fn)
    async def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return await fn(*args, **kwargs)
        except (ValueError, OSError) as exc:
            raise ToolError(f"{type(exc).__name__}: {exc}") from exc

    return wrapper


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
    @explained
    async def knowhow(
        op: str = knowhow_tool.LIST_OP, args: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Run one know-how op; op='list' names every op with its arguments."""
        return await anyio.to_thread.run_sync(knowhow_tool.run_op, op, dict(args or {}), sandbox)

    read_only = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )

    @server.tool(
        name="check_deck",
        title="Check Deck",
        description=check_deck.DESCRIPTION,
        annotations=read_only,
    )
    @explained
    async def check_deck_tool(
        netlist: str | None = None, path: str | None = None
    ) -> dict[str, Any]:
        """Check a deck given as text (netlist) or as a file (path)."""
        if (netlist is None) == (path is None):
            raise ValueError("give exactly one of netlist (the text) or path (a file)")
        if path is not None:
            file = sandbox.resolve(path)
            text = await anyio.to_thread.run_sync(
                lambda: file.read_text(encoding="utf-8", errors="replace")
            )
            reply = check_deck.check_deck_text(text)
            return {"path": str(file), **reply}
        return await anyio.to_thread.run_sync(check_deck.check_deck_text, netlist)

    @server.tool(
        name="check_subcircuit2ssc",
        title="Check for subcircuit2ssc",
        description=check_ssc.DESCRIPTION,
        annotations=read_only,
    )
    @explained
    async def check_ssc_tool(
        netlist: str | None = None, path: str | None = None
    ) -> dict[str, Any]:
        """Predict subcircuit2ssc on a netlist given as text or as a file."""
        if (netlist is None) == (path is None):
            raise ValueError("give exactly one of netlist (the text) or path (a file)")
        if path is not None:
            file = sandbox.resolve(path)
            text = await anyio.to_thread.run_sync(
                lambda: file.read_text(encoding="utf-8", errors="replace")
            )
            return {"path": str(file), **check_ssc.check_ssc_text(text)}
        return await anyio.to_thread.run_sync(check_ssc.check_ssc_text, netlist)

    @server.tool(
        name="review_job",
        title="Review Job Logs",
        description=review_job.DESCRIPTION,
        annotations=read_only,
    )
    @explained
    async def review_job_tool(paths: list[str]) -> dict[str, Any]:
        """Review the LTspice logs in these files or folders."""
        if not paths:
            raise ValueError("give at least one log file or folder")
        return await anyio.to_thread.run_sync(review_job.review, list(paths), sandbox)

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
