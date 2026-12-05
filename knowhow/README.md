# knowhow

Circuit know-how of ltspice-mcp-addon. The Python code is the package
`src/ltspice_knowhow/`; the add-on server's `knowhow` tool calls it. This folder holds what is not Python package code.

| Part | Path | What it is |
|---|---|---|
| Python package | `../src/ltspice_knowhow/` | ASC / CIR / Schemdraw conversion, node-rename-invariant topology identity, `.measure` log summaries, operation reading, circuit-quality gates, design seeds, simulator theory |
| MCP tool | `../src/ltspice_mcp_addon/knowhow_tool.py` | `knowhow(op, args)`: `op="list"` names every op; published ops start no simulator |
| Python tests | `tests/` | Offline tests with small author-made fixtures |
| MATLAB client | `matlab/+ltspice/` | Native MATLAB RAW/log readers, netlist and ASC editors, LTspice runners, transient-state handoff |
| Simulink coupling | `matlab/+ltspice/+simulink/`, `matlab/ltspice_sfun.m` | LTspice as a sampled Simulink block, Simulink signals as PWL sources, traces back as timeseries |
| MATLAB tests | `matlab/tests/` | RAW data-safety, transient-state contract, Simulink coupling and example-model tests |
| Simulink examples | `matlab/examples/` | block library and an RC control model |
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

## Simulink

Two ways, both in `ltspice.simulink` (add `knowhow/matlab` to the path):

| Need | Use | Cost |
|---|---|---|
| Drive a circuit with Simulink signals, no feedback | `runWithSignals(file, InputSignals=struct("drive", ts))`, then `toTimeseries(r, "V(out)")` | one LTspice run, exact |
| The circuit inside a Simulink loop | `buildBlock(model, Netlist=file, InputNames=..., OutputTraces=..., SampleTime_s=T)` | one LTspice run per sample |

The netlist takes each input through a PWL source with a placeholder:
`V1 in 0 PWL FILE="${drive_PWL}"`. Every placeholder needs a signal and every
signal a placeholder.

The block holds its inputs for one sample (zero-order hold), runs LTspice
for that sample from the state the previous sample left, and outputs the
traces at the end of the sample. The input feeds the output directly, so a
feedback loop needs a Unit Delay. Between samples only node voltages and
inductor currents are handed over (`ltspice.extractTransientState`; it
refuses a subcircuit whose internal state was not saved). The handover
error grew by about 2.4e-4 (relative) per handover in the recorded RLC study
(`matlab/validation`). Each run writes a log beside its folder; the last
three step folders are kept while it runs, removed when it ends well and
kept when it fails. `runClosedLoop` reruns the circuit from t = 0 at each
sample instead: exact, but its cost grows with the square of the steps; it
is the reference the block is tested against.

The netlist may also be an `.asc` schematic (LTspice turns it into a
netlist once per run). In a block, a relative netlist path is taken relative
to the model file, so a model and its circuit can move together.

`matlab/examples/` holds `ltspice_lib.slx`, a library with the masked block
"LTspiceCircuit", and `ltspice_rc_control.slx`, an RC plant under P control
(reference 1 V, gain 2, 1 ms samples). Add `knowhow/matlab` and the examples
folder to the path, open the model and press Run. Both are rebuilt by
`ltspice.simulink.makeExamples(folder)`.

The block is a Level-2 MATLAB S-function, tested in normal mode; it does
not support Rapid Accelerator or code generation.
A block step cost about 2 s in the tests (one LTspice start each).
Runs start from zero state (`.tran ... uic`), not from an operating point.
Windows and the latest LTspice only.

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
