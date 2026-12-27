# ltspice-mcp-addon

An add-on MCP server for LTspice. Give it a SPICE netlist and it lays the
circuit out as a readable LTspice schematic (`.asc`) or Schemdraw drawing:
parts placed, wires routed, no hand placement.

<p>
<img src="docs/images/amplifier.png" alt="A common-emitter amplifier drawn from its netlist" width="65%">
<img src="docs/images/bridge.png" alt="A diode bridge rectifier drawn from its netlist" width="31%">
</p>

*Drawn by `netlist_to_schemdraw` from netlists alone: a common-emitter
amplifier (11 parts) and a diode bridge rectifier (6 parts). The same layout
is written to `.asc` by `netlist_to_asc`.*

Three servers share the work:

| Server | Its part |
|---|---|
| LTspice's own MCP bridge (`ltspice-mcp-bridge`, shipped with LTspice 26.1) | Runs LTspice: simulations, windows and documents, logs and waveforms |
| [ltspice-mcp](https://github.com/cognitohazard/ltspice-mcp) | Understands circuits: lint before a run, log diagnostics, sweeps and jobs, measurements and analysis |
| this add-on | What neither does: a netlist laid out as a schematic, the Simulink coupling, a `subcircuit2ssc` pre-check |

The add-on runs beside the other two and replaces neither. It is not
affiliated with Analog Devices or with ltspice-mcp's author, and it does not
import ltspice-mcp.

| Tool | What it adds |
|---|---|
| `check_subcircuit2ssc` | Before converting an LTspice subcircuit to Simscape with MATLAB's `subcircuit2ssc` (Simscape Electrical): whether the converter stops (`buf()`, `inv()`, `idt()`, `SINE`, a `VDMOS` model, a port named `0`, ...), converts something `ssc_build` then refuses (`laplace=`), or leaves parts out (`Rser`, `AC`, ideal-diode parameters, `T` / `A` / `O` / `U` devices, `;` comments). Recorded on MATLAB R2026a for 68 decks (`tests/fixtures/ssc26`). |
| `knowhow` | Offline conversion: a netlist laid out as an LTspice `.asc` or a Schemdraw script, `.asc` back to a netlist, lint and info of a circuit, node-name-invariant topology comparison. `op="list"` names every op. |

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
on it), saves its drawing as a PDF in the working folder. What wires cannot
show (couplings, included files, subcircuit definitions, warnings) is listed
below the circuit as "Not drawn". A
generated script also holds the netlist's own lines as hidden text, and reading
it back returns those: change the netlist, not the drawn wires. Over MCP the tool
writes no files: the converted text is in the reply.

### Japanese and other non-ASCII text in a sheet

LTspice 26 does not read a sheet as UTF-8: `10µ` becomes `10Âµ`, which it
takes as 10. It does not open a sheet that starts with a byte order mark. The
converter writes sheets as LTspice reads them. For sheets that another tool
saved, close them in LTspice and run:

```
ltspice-convert --fix-encoding --dry-run folder/
ltspice-convert --fix-encoding folder/
```

The first only reports. The second changes the encoding, not the text. Each
original file is renamed to `name.asc.bak`, or `.bak2` and so on when that
exists. A folder includes its subfolders, but not what links and junctions in
it point to.

A sheet counts as UTF-8 when all of it is valid UTF-8. 8-bit text that is
neither that nor Latin-1, such as Shift-JIS, is reported and left as it is: if
LTspice shows wrong characters, save it as UTF-8 and run the command again. A
sheet with only a few characters in Shift-JIS can look like Latin-1 or UTF-8 and
is then not reported or converted wrongly, so check the text of such sheets.
Read-only files and links are also reported and left as they are.

## MATLAB and Simulink

`knowhow/matlab` is a MATLAB client: RAW and log readers, netlist editors,
LTspice runners, and `ltspice.simulink`, which drives a circuit with Simulink
signals or puts it inside a Simulink model as a sampled block. These run
LTspice from MATLAB, not over MCP. See `knowhow/README.md`. For the third route,
converting a subcircuit into Simscape with `subcircuit2ssc`, check it first
with `check_subcircuit2ssc`.

## Install

Not on PyPI. Install from a checkout.

```bash
python -m pip install -e ".[schemdraw]"
```

## Use with an MCP client

Register the add-on beside LTspice's bridge and, for circuit checks and
analysis, ltspice-mcp:

```json
{
  "mcpServers": {
    "ltspice-bridge": { "command": "<LTspice folder>/ltspice-mcp-bridge.exe" },
    "ltspice": { "command": "ltspice-mcp" },
    "ltspice-addon": { "command": "ltspice-mcp-addon" }
  }
}
```

`--allowed-path DIR` (repeatable) or `LTSPICE_MCP_ADDON_ALLOWED_PATHS`
limits the folders the add-on's tools read. Without either there is no
sandbox.

Checks before and after a run (a `.step` that makes one step, a `.meas`
crossing given a range, `db()` of a complex AC value, a run that wrote
results although its log has an `ERROR:` line, `.meas` that failed in every
run) are circuit understanding: they belong to ltspice-mcp's lint and job
receipt, and are not offered here.

## Develop

```bash
python -m pip install -e ".[test]"
python -m pytest
```

`tests/` holds the add-on's own tests; `check_subcircuit2ssc` is tested on
decks recorded on MATLAB R2026a (`tests/fixtures/ssc26`).
`knowhow/tests` is the conversion package's suite.

## Scope

- Only what LTspice's own bridge and ltspice-mcp lack. A tool that either
  of them gains is dropped here.
- Only the latest LTspice.
- Fixes to ltspice-mcp itself go to ltspice-mcp as pull requests, not here.

## Licence

GPL-3.0-or-later. The conversion package
`src/ltspice_knowhow/` is also available under the MIT licence in
`src/ltspice_knowhow/LICENSE-MIT`.
