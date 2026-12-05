# knowhow

Circuit know-how of ltspice-mcp-addon. The Python code is the package
`src/ltspice_knowhow/`; the add-on server's `knowhow` tool calls it. This folder holds what is not Python package code.

| Part | Path | What it is |
|---|---|---|
| Python package | `../src/ltspice_knowhow/` | ASC / CIR / Schemdraw conversion, node-rename-invariant topology identity, `.measure` log summaries, operation reading, circuit-quality gates, design seeds, simulator theory |
| MCP tool | `../src/ltspice_mcp_addon/knowhow_tool.py` | `knowhow(op, args)`: `op="list"` names every op; published ops start no simulator |
| Python tests | `tests/` | Offline tests with small author-made fixtures |
| MATLAB client | `matlab/+ltspice/` | Native MATLAB RAW/log readers, netlist and ASC editors, LTspice runners, transient-state handoff |
| MATLAB tests | `matlab/tests/` | RAW data-safety and transient-state contract tests |
| Validation | `matlab/validation/` | Interval-handoff error growth study and its recorded result |
| Documents | `docs/` | Usage, conversion-gate methodology, PyLTSpice API reference, MATLAB parity inventory |

The package imports no Radia package and none of the server modules, so it
also works as a plain library. `tests/test_compatibility_imports.py` checks
that.

## Use

The add-on is not published on PyPI. Install from a checkout:

```bash
python -m pip install -e ".[schemdraw]"
python -m pytest knowhow/tests -q
ltspice-convert --check --strict circuit.asc
```

In an MCP client, call `knowhow` with `op="list"` first; it gives each op's
signature and summary. Then call the op with its keyword arguments in `args`.

The tool serves the library under the server's own rules. A path argument
(`raw_file`, `raw_dir`, `asy_search_dirs`, ...) is resolved like every other
path of the add-on, so `--allowed-path` / `LTSPICE_MCP_ADDON_ALLOWED_PATHS` holds. The tool writes no files
(`save_dir` is refused; the report is in the reply), starts no LTspice from a
published op, and does not serve `schemdraw_to_netlist`, which executes the
script as Python; call that from Python or `ltspice-convert` instead.

MATLAB:

```matlab
addpath("knowhow/matlab")
r = ltspice.run("circuit.cir");
runtests("knowhow/matlab/tests")
```

LTspice itself is not redistributed. Install it separately; the runners find
`LTspice.exe` in the usual install locations or take an explicit path.

## Private ops

A checkout may hold a folder `internal/` at the repository root, which git
ignores. When it contains a `circuit` package with `circuit/tools.py`, the
`circuit_*` functions there become extra `knowhow` ops on that machine, listed
with `source: "internal"`. `LTSPICE_KNOWHOW_INTERNAL_DIR` points at another folder;
an empty value turns this off. Nothing in the published code needs the folder.
Private ops may run LTspice. The `op="list"` reply says whether a folder is
configured and, when it gave no ops, the kind of failure; the folder path and
the exception text go to the server log only. A folder that loaded stays
loaded for the life of the process; a failed load is retried on the next call.

## Licence

The files under `knowhow/` and `src/ltspice_knowhow/` are MIT
(`LICENSE-MIT`, Copyright 2026 Kengo Sugahara). The repository as a whole,
including the upstream `ltspice_mcp` package, is GPL-3.0 (`../LICENSE`).

## Origin

The code came from the author's own Radia repository (November 2026), which
no longer contains it, and from the author's own earlier MCP server.
`PROVENANCE.md` lists what moved, what was renamed and what stayed behind.
