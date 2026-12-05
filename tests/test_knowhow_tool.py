"""The add-on's knowhow tool: argument policy, sandbox and the stdio server."""

from __future__ import annotations

import inspect
import re
import sys

import anyio
import pytest

from ltspice_knowhow import internal, ops
from ltspice_mcp_addon import knowhow_tool
from ltspice_mcp_addon.knowhow_tool import KnowhowOpError, as_json_value, run_op
from ltspice_mcp_addon.paths import PathRefusedError, Sandbox

RC = "* rc\nV1 in 0 1\nR1 in out 1k\nC1 out 0 1u\n.tran 1m\n.end\n"
RL = "* rl\nV1 in 0 1\nR1 in out 1k\nL1 out 0 1m\n.tran 1m\n.end\n"


@pytest.fixture
def no_internal(monkeypatch):
    monkeypatch.setenv(internal.ENV, "")
    monkeypatch.setattr(internal, "_cache", {})


@pytest.fixture
def clean_circuit_modules(monkeypatch):
    """Undo what loading an internal folder adds to ``sys.modules`` and ``sys.path``."""

    def ours(key):
        return key == "circuit" or key.startswith("circuit.")

    before_path = list(sys.path)
    saved = {k: sys.modules.pop(k) for k in [k for k in sys.modules if ours(k)]}
    yield
    for key in [k for k in sys.modules if ours(k)]:
        del sys.modules[key]
    sys.modules.update(saved)
    sys.path[:] = before_path


def test_list_and_run(no_internal):
    listed = run_op("list", {})
    names = {row["op"] for row in listed["ops"]}
    assert "compare_topology" in names
    assert listed["internal"]["ops"] == 0
    ran = run_op("compare_topology", {"netlist_a": RC, "netlist_b": RL})
    assert ran["result"]["equivalent"] is False
    assert ran["source"] == "published"


def test_unknown_op_and_bad_args_are_refused(no_internal):
    with pytest.raises(KnowhowOpError, match="no op"):
        run_op("no_such_op", {})
    with pytest.raises(KnowhowOpError, match="takes"):
        run_op("compare_topology", {"wrong": 1})
    with pytest.raises(KnowhowOpError, match="takes no args"):
        run_op("list", {"verbose": True})


def test_python_execution_and_file_writes_are_withheld(no_internal):
    names = {row["op"] for row in run_op("list", {})["ops"]}
    assert "schemdraw_to_netlist" not in names
    with pytest.raises(KnowhowOpError, match="executes the Schemdraw script"):
        run_op("schemdraw_to_netlist", {"script": "x = 1"})
    with pytest.raises(KnowhowOpError, match="writes no files"):
        run_op("forge_topology_contract_drill", {"max_cases": 1, "save_dir": "out"})
    listed = {row["op"]: row["signature"] for row in run_op("list", {})["ops"]}
    assert "save_dir" not in listed["forge_topology_contract_drill"]
    assert knowhow_tool.withheld("ngspice_exe")
    assert knowhow_tool.withheld("netlist") is None


def test_every_published_path_argument_is_classified(no_internal):
    """A new op argument that names a file, folder or executable must be either
    resolved through the sandbox or withheld; this fails until it is."""
    known = knowhow_tool.PATH_ARGS | knowhow_tool.PATH_LIST_ARGS
    looks_like_path = re.compile(r"(^|_)(file|dir|dirs|path|root|exe)$")
    unclassified = {
        (name, param)
        for name, (_, fn) in ops.all_ops().items()
        for param in inspect.signature(fn).parameters
        if looks_like_path.search(param)
        and param not in known
        and knowhow_tool.withheld(param) is None
    }
    assert not unclassified


def test_path_arguments_obey_the_sandbox(tmp_path, no_internal):
    inside = tmp_path / "work"
    inside.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    sandbox = Sandbox([inside])
    with pytest.raises(PathRefusedError):
        run_op("netlist_to_asc", {"netlist": RC, "asy_search_dirs": [str(outside)]}, sandbox)
    asc = run_op("netlist_to_asc", {"netlist": RC, "asy_search_dirs": [str(inside)]}, sandbox)
    assert asc["result"].startswith("Version")


def test_sandbox_reads_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("LTSPICE_MCP_ADDON_ALLOWED_PATHS", str(tmp_path))
    sandbox = Sandbox.from_env()
    assert sandbox.resolve("a.cir") == (tmp_path / "a.cir").resolve()
    with pytest.raises(PathRefusedError):
        sandbox.resolve(str(tmp_path.parent / "other.cir"))
    monkeypatch.delenv("LTSPICE_MCP_ADDON_ALLOWED_PATHS")
    assert Sandbox.from_env().roots is None


def test_as_json_value_decodes_only_objects_and_arrays():
    assert as_json_value("") == ""
    assert as_json_value("42") == "42"
    assert as_json_value(' {"a": 1}') == {"a": 1}
    assert as_json_value("[1, 2") == "[1, 2"
    assert as_json_value((1, 2)) == [1, 2]


def test_listing_names_no_folder_or_exception_text(tmp_path, monkeypatch, clean_circuit_modules):
    pkg = tmp_path / "circuit"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "_shared.py").write_text("", encoding="utf-8")
    (pkg / "tools.py").write_text(
        "raise RuntimeError('secret detail at C:/private/place')\n", encoding="utf-8"
    )
    monkeypatch.setenv(internal.ENV, str(tmp_path))
    monkeypatch.setattr(internal, "_cache", {})
    reply = run_op("list", {})["internal"]
    assert reply["configured"] is True and reply["ops"] == 0
    assert "RuntimeError" in reply["error"]
    text = str(reply)
    assert str(tmp_path) not in text and "secret detail" not in text


def test_stdio_server_lists_and_calls_the_tool(tmp_path):
    """Start the real server over stdio, as an MCP client would."""
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "ltspice_mcp_addon", "--allowed-path", str(tmp_path)],
        env={"LTSPICE_KNOWHOW_INTERNAL_DIR": "", "PYTHONUTF8": "1"},
    )

    async def session_run():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            names = {tool.name for tool in (await session.list_tools()).tools}
            missing = await session.call_tool("check_deck", {"path": str(tmp_path / "nope.cir")})
            neither = await session.call_tool("check_deck", {})
            reply = await session.call_tool(
                "knowhow",
                {"op": "compare_topology", "args": {"netlist_a": RC, "netlist_b": RC}},
            )
            return names, reply, missing, neither

    names, reply, missing, neither = anyio.run(session_run)
    # A failure the tool expects says why, not only "Error executing tool".
    assert missing.is_error and "nope.cir" in missing.content[0].text
    assert neither.is_error and "exactly one of netlist" in neither.content[0].text
    assert {"knowhow", "check_deck", "check_subcircuit2ssc", "review_job"} <= names
    assert not reply.is_error
    payload = reply.structured_content  # a JSON object, not only text
    assert payload is not None
    assert payload["result"]["equivalent"] is True
