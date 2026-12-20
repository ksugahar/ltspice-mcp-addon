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

| Family | MATLAB surface | Status |
|---|---|---|
| RAW read | `ltspice.RawRead`, `Trace` | Native MATLAB; real/complex, ASCII/binary, step slicing, export/table/CSV/Excel |
| RAW write | `ltspice.RawWrite` | Native MATLAB ASCII writer; real/complex round-trip |
| Netlist editing | `ltspice.SpiceEditor`, `SpiceCircuit` | Native MATLAB core editing and query operations; hierarchy and component-attribute parity remain incomplete |
| ASC editing | `ltspice.AscEditor`, `SchematicEditor` | Native MATLAB core value/directive/component operations; graphical wire/move/scale parity remains incomplete |
| Simulation | `ltspice.SimRunner`, `RunTask`, `LTspice` | Native MATLAB synchronous execution and batch/parallel execution; asynchronous callback/task filtering remains incomplete |
| Log reading | `ltspice.LTSpiceLogReader`, `LogReader` | Native MATLAB measure API, including the step tables a `.step` run writes (a failed step reads as NaN); filtering steps by condition and complex dataset transforms remain incomplete |
| Simulink | `ltspice.simulink` | Native MATLAB; readable Level-2 MATLAB S-Function; arbitrary fixed-at-compile vector input width through `InputNames` |

## MEX promotion boundary

Do not make the complete Level-2 wrapper a MEX S-Function.  Profile warmed runs
first.  Binary RAW decoding/encoding, very large trace slicing, or persistent
native circuit state may be promoted to independently callable MEX functions
when measured transfer and parsing cost is material.  Such state uses checked
opaque `uint64` handles and remains owned by the Level-2 MATLAB wrapper.

## Remaining gates

1. Generate the exhaustive method manifest from the pinned spicelib and
   fail CI when the upstream signature changes.
2. Complete hierarchical netlist and graphical ASC editing.
3. Complete asynchronous `SimRunner`/`RunTask` behavior and callback semantics.
4. Complete multi-plot RAW, stepped-log condition query, operating-point, alias,
   back-annotation, and property readers.
5. Run MATLAB and Simulink E2E tests on validation host and development host with the current ADI
   LTspice release.

Until all five gates pass, documentation and release notes must say
"spicelib-compatible core" rather than "complete spicelib port".
