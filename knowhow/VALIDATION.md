# Validation record for knowhow/ (named lab/ until 2026-12-02)

Each row says how far a check reached. "Offline" runs without a simulator.
"Real LTspice" starts LTspice itself. "Through MCP" drives the upstream
`ltspice-mcp` server over MCP stdio.

Environment of the 2026-11-29 runs: Windows Server 2022, LTspice 26.1.1.0
(SHA-256 `3C144A2B3EC6A30BAAC6761C502D99B95AAA40B947FF5ECA25B8FBD80D68AF72`),
MATLAB R2026a Update 5, Python 3.12.

## lab/ itself

| Check | Level | Result |
|---|---|---|
| `lab/tests` pytest, editable install of `lab[test]` | Offline, plus real LTspice where present | 388 passed |
| `tests/test_ltspice_backend.py` (LTspice's own `-netlist` path) | Real LTspice | 8 passed, 0 skipped |
| GitHub Actions `Lab` at 7f8828bb (Ubuntu 3.11/3.12/3.13, Windows 3.12, MATLAB) | Offline | 5 jobs passed |
| `lab/matlab/tests` (RAW data safety, transient-state contract) | Offline | 18 passed |
| `validate_interval_state_handoff.m` | Real LTspice | Gates pass; relative endpoint errors and fit slope identical to the recorded result to the last digit (recorded on LTspice 26.0.2.1, rerun on 26.1.1.0) |
| `ltspice.SimCommander` run of `ltspice_rc.cir`, RAW read back | Real LTspice | Run completed, `.raw` and `.op.raw` written and parsed |

## Through the upstream server

| Check | Level | Result |
|---|---|---|
| `tools/list` with `run_code = false` | Through MCP | 7 tools |
| `run_experiments` + `bode_filter` on `matlab/tests/fixtures/ltspice_ac_rc.cir` (R = 1 kΩ, C = 1 µF, `.ac dec 10`) | Through MCP, real LTspice | `cutoff_high_hz` 159.98 against 1/(2πRC) = 159.15 (+0.52 %, coarse 10 points per decade); roll-off −19.96 dB/decade, order 1 |

## Upstream integration tier on this machine

Upstream's own LTspice integration tests (`LTSPICE_MCP_RUN_LTSPICE_INTEGRATION=1`)
are not part of `lab/`, but they show what this machine's LTspice does:

- 291 passed, 19 skipped in the first parallel run.
- The window-bridge tests (`TestSheetOpenInAWindow`, 16) failed or errored:
  LTspice never offered its window to the bridge. They need an interactive
  desktop and were run with 8 workers; not rerun serially.
- The recorded-behaviour comparison first stopped because the pytest temporary
  path contained the letters `ini` (LTspice ignores `-ini` then). With
  `--basetemp` outside the user folder: 99 passed, 13 skipped (an LTspice
  build that was not installed), 9 case groups differ from the recording made with the same LTspice
  build. Three of them (`draw`, `plot`, `save`) show LTspice's update prompt
  ("Web Sync") stopping the run; the rest are not yet explained.

## Changes made because of these runs

- Four MATLAB compatibility classes no longer call their superclass
  constructor as `obj@ltspice.X(...)`. Upstream's tracked-file privacy scan
  reads that syntax as an e-mail address. `AscEditor`, `LTSpiceLogReader` and
  `SpiceCircuit` use MATLAB's implicit constructor, which forwards the
  arguments; `SimCommander` builds an empty `SpiceEditor` and calls the new
  protected `loadFile`.

## Known gaps

- `SimRunner` opens a MATLAB parallel pool sized to every core even for one
  run.
- No check yet compares `ltspice_knowhow` conversion output with the upstream
  server's `verify_circuit` on the same circuits.
