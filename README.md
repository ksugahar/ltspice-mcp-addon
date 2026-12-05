# ltspice-mcp-addon

An add-on to [ltspice-mcp](https://github.com/cognitohazard/ltspice-mcp).
It is a second MCP server that runs beside ltspice-mcp and adds what
ltspice-mcp and LTspice's own MCP bridge do not offer. It does not replace
or patch ltspice-mcp: simulation, schematic editing and waveform reading
stay there.

| Tool | What it adds |
|---|---|
| `check_subcircuit2ssc` | Before converting an LTspice subcircuit to Simscape with MATLAB's `subcircuit2ssc` (Simscape Electrical): whether the converter stops (`buf()`, `inv()`, `idt()`, `SINE`, a `VDMOS` model, a port named `0`, ...), converts something `ssc_build` then refuses (`laplace=`), or leaves parts out (`Rser`, `AC`, ideal-diode parameters, `T` / `A` / `O` / `U` devices, `;` comments). Recorded on MATLAB R2026a for 68 decks (`tests/fixtures/ssc26`). |
| `knowhow` | Offline circuit know-how: ASC / CIR / Schemdraw conversion, node-name-invariant topology comparison, `.measure` log summaries, operation reading of a netlist, solver-neutral review gates, design seeds, SPICE simulator theory. `op="list"` names every op. |

## Conversion between netlist, schematic and Schemdraw

| From → to | MCP (`knowhow` op) | Command line / Python |
|---|---|---|
| netlist → LTspice `.asc` | `netlist_to_asc`, `netlist_to_sheet` | `ltspice-convert in.cir -o out.asc` |
| `.asc` → netlist | `asc_to_netlist` | `ltspice-convert in.asc -o out.cir` |
| netlist → Schemdraw script | `netlist_to_schemdraw` | `ltspice-convert in.cir -o out.py` |
| Schemdraw script → netlist | not served (it runs the script as Python) | `ltspice-convert in.py -o out.cir` |

A conversion keeps the circuit: `compare_topology` (or
`ltspice-convert --check`) compares two netlists node-name-invariantly, so a
round trip can be checked. `asc_to_netlist` uses LTspice's own `-netlist`
when LTspice is installed and a pure-Python reader otherwise
(`--use-ltspice` / `--no-ltspice` choose). Vendor symbols are found through
`--asy-dir` or `LTSPICE_ASY_SEARCH_PATH`. Schemdraw needs the `schemdraw`
extra. A generated Schemdraw script, when run (also by `ltspice-convert`
on it), saves its drawing as a PDF in the working folder. Over MCP the tool
writes no files: the converted text is in the reply.

## MATLAB and Simulink

`knowhow/matlab` is a MATLAB client: RAW and log readers, netlist editors,
LTspice runners, and `ltspice.simulink`, which drives a circuit with Simulink
signals or puts it inside a Simulink model as a sampled block. These run
LTspice from MATLAB, not over MCP. See `knowhow/README.md`. For the third route,
converting a subcircuit into Simscape with `subcircuit2ssc`, check it first
with `check_subcircuit2ssc`.

## Install

Not on PyPI. Install from a checkout; ltspice-mcp comes in as a dependency.

```bash
python -m pip install -e ".[schemdraw]"
```

## Use with an MCP client

Register both servers:

```json
{
  "mcpServers": {
    "ltspice": { "command": "ltspice-mcp" },
    "ltspice-addon": { "command": "ltspice-mcp-addon" }
  }
}
```

`--allowed-path DIR` (repeatable) or `LTSPICE_MCP_ADDON_ALLOWED_PATHS`
limits the folders the add-on's tools read. Without either there is no
sandbox, as with ltspice-mcp's default.

Checks before and after a run (a `.step` that makes one step, a `.meas`
crossing given a range, `db()` of a complex AC value, a run that wrote
results although its log has an `ERROR:` line, `.meas` that failed in every
run) belong to ltspice-mcp's lint and job receipt. They go to ltspice-mcp
through [ksugahar/ltspice-mcp](https://github.com/ksugahar/ltspice-mcp),
which already has them, and are not offered here.

## Develop

```bash
python -m pip install -e ".[test]"
python -m pytest
```

`tests/` holds the add-on's own tests; `check_subcircuit2ssc` is tested on
decks recorded on MATLAB R2026a (`tests/fixtures/ssc26`).
`knowhow/tests` is the know-how package's suite.

## Scope

- Only what ltspice-mcp and LTspice's own bridge lack. A tool that either
  of them gains is dropped here.
- Only the latest LTspice.
- Fixes to ltspice-mcp itself go to ltspice-mcp as pull requests, not here.

## Licence

GPL-3.0-or-later (it builds on ltspice-mcp). The know-how package
`src/ltspice_knowhow/` is also available under the MIT licence in
`src/ltspice_knowhow/LICENSE-MIT`.
