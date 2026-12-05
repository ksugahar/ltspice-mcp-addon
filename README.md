# ltspice-mcp-addon

An add-on to [ltspice-mcp](https://github.com/cognitohazard/ltspice-mcp).
It is a second MCP server that runs beside ltspice-mcp and adds what
ltspice-mcp and LTspice's own MCP bridge do not offer. It does not replace
or patch ltspice-mcp: simulation, schematic editing and waveform reading
stay there.

| Tool | What it adds |
|---|---|
| `knowhow` | Offline circuit know-how: ASC / CIR / Schemdraw conversion, node-name-invariant topology comparison, `.measure` log summaries, operation reading of a netlist, solver-neutral review gates, design seeds, SPICE simulator theory. `op="list"` names every op. |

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

## Scope

- Only what ltspice-mcp and LTspice's own bridge lack. A tool that either
  of them gains is dropped here.
- Only the latest LTspice.
- Fixes to ltspice-mcp itself go to ltspice-mcp as pull requests, not here.

## Licence

GPL-3.0-or-later (it builds on ltspice-mcp). The know-how package
`src/ltspice_knowhow/` is also available under the MIT licence in
`src/ltspice_knowhow/LICENSE-MIT`.
