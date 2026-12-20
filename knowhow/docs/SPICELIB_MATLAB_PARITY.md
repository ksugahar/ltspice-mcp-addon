# spicelib 1.6.4 to MATLAB compatibility inventory

Reference package: spicelib 1.6.4, where the classes the LTspice tools use
live (PyLTSpice is spicelib with LTspice selected). The reference was
installed in an isolated temporary environment for public-signature inspection;
its source is not copied into this repository.

## Definition of complete

The port is complete only when every public spicelib class and method an LTspice
workflow uses is classified in `knowhow/matlab/spicelib_api_compatibility.json`, every `native-matlab`
or `native-mex` entry has a MATLAB regression test, and the checked inventory
contains no `missing` entry.  snake_case compatibility aliases and the idiomatic
MATLAB camelCase names are both part of the contract.

## Current implementation

`knowhow/matlab/spicelib_surface.json` lists every public method and property of
the ten classes, generated from spicelib 1.6.4 by `knowhow/tools/spicelib_surface.py`;
`knowhow/tests/test_spicelib_matlab_surface.py` fails when the MATLAB client lacks
any of them. Each family has a MATLAB regression test named in the manifest.

| Family | MATLAB surface | Behaviour |
|---|---|---|
| RAW read | `ltspice.RawRead`, `Trace` | Binary and ASCII, UTF-8/UTF-16LE headers, steps, multi-plot files, operating point (no axis), aliases, back-annotation, partial trace loading |
| RAW write | `ltspice.RawWrite` | Binary (fast-access or point layout) and ASCII; merging runs with tags, renaming and axis alignment |
| Netlist editing | `ltspice.SpiceEditor`, `SpiceCircuit` | Update records, hierarchical `XU1:R1` editing with per-instance clones, library subcircuits, live subcircuit views |
| ASC editing | `ltspice.AscEditor`, `SchematicEditor` | Update records, values, attributes, SpiceLine, instructions, drawing (scale, positions), hierarchical block schematics |
| Simulation | `ltspice.SimRunner`, `RunTask`, `LTspice` | Background runs without Parallel Computing Toolbox, parallel slots, callbacks with arguments, switches, exe_log, editor input with edits, task filters, merged RAW of several runs |
| Log reading | `ltspice.LTSpiceLogReader`, `LogReader` | Plain and stepped `.meas` results with `_at`/`_from`/`_to`, complex AC values, failed steps as NaN, step conditions, `.four` tables, TSV export, histogram |
| Simulink | `ltspice.simulink` | Native MATLAB; readable Level-2 MATLAB S-Function; arbitrary fixed-at-compile vector input width through `InputNames` |

## Deliberate differences from spicelib

Where spicelib 1.6.4 gives a wrong or unsafe result the MATLAB client does not copy it:

- An unstepped WHEN measure returns the measured point (as spicelib does for stepped runs), not the condition's right-hand side.
- `kill_all_spice` stops only the runs this runner started, not every LTspice process on the machine.
- Callbacks run when the runner or task is polled; only function handles are accepted (no `ProcessCallback` classes).
- RAW: stepped ASCII files, multi-plot ASCII files and the axis of a later plot are read (spicelib fails on these); axis alignment keeps the last points and the requested step; flags always match the written bytes.
- Editors keep untouched lines byte for byte, format numbers with 15 significant digits, and keep library search paths per editor instead of per class.
- `.param` names starting with e/E are read back correctly in schematics.

Tested with LTspice 26.1.1 and MATLAB R2026a on Windows. macOS and wine runs are not tested.

## MEX promotion boundary

Do not make the complete Level-2 wrapper a MEX S-Function.  Profile warmed runs
first.  Binary RAW decoding/encoding, very large trace slicing, or persistent
native circuit state may be promoted to independently callable MEX functions
when measured transfer and parsing cost is material.  Such state uses checked
opaque `uint64` handles and remains owned by the Level-2 MATLAB wrapper.
