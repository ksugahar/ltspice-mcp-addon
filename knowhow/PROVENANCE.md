# Provenance of knowhow/ and src/ltspice_knowhow/

All of it is the author's own code (© 2026 Kengo Sugahara, MIT, see
`LICENSE-MIT`). It came from the author's Radia repository and the author's
earlier MCP server, neither of which contains it any more, so this
repository pins no commit of either and depends on neither.

- The converters (`src/ltspice_knowhow/parser/`, `conversion.py`,
  `topology.py`, `cli.py`) and their tests and fixtures were written by the
  author. The automatic layout (`parser/sheet_layout.py`) and its Schemdraw
  drawing (`parser/sheet_to_schemdraw.py`) were written in this repository.
- The MATLAB client (`matlab/+ltspice/`) and the Simulink coupling
  (`matlab/+ltspice/+simulink/`) were written by the author; Radia's own
  blocks (hysteresis, Optuna, KiCad) are not here.
- The guides (`src/ltspice_knowhow/guides/`) are the author's notes on the
  LTspice `.asc` format and on Schemdraw.

Nothing here comes from LTspice's bundled examples, vendor examples,
textbooks or third-party circuit collections.
