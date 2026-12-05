# Provenance of knowhow/ and src/ltspice_knowhow/

Source: the author's own Radia repository, November 2026. It held 273
tracked files for LTspice; 235 moved here and 38 did not. Radia no longer
contains any of them, so this repository does not pin a Radia commit and does not
depend on Radia or radia-mcp.

## What moved

| Source in Radia | Here |
|---|---|
| `packages/radia-simulink/src/radia_simulink/ltspice/**` (56) | `src/ltspice_knowhow/**`, licence as `LICENSE-MIT` |
| `packages/radia-simulink/tests/ltspice/**` (123) | `tests/**` |
| `packages/radia-simulink/matlab/+radia/+ltspice/**` (30 of 32) | `matlab/+ltspice/**` |
| `packages/radia-simulink/matlab/pyltspice_api_compatibility.json` | `matlab/` |
| `packages/radia-simulink/matlab/samples/ltspice_*.cir` (2) | `matlab/samples/` |
| `tests/matlab/fixtures/ltspice_*` (13) | `matlab/tests/fixtures/` |
| `tests/matlab/test_ltspice_data_safety.m`, `test_ltspice_state_contract.m` | `matlab/tests/` |
| `validation_test/ltspice/*` (2) | `matlab/validation/` |
| `tests/test_pyltspice_matlab_parity_manifest.py` | `tests/` |
| `docs/ltspice/**` (4), `docs/api_inventory/PYLTSPICE_MATLAB_PARITY_2026-08-03.md` | `docs/` |

## What changed in the moved files

- Python namespace `radia_simulink.ltspice` became `ltspice_knowhow`. The package
  version comes from its own metadata instead of `radia_simulink`.
- MATLAB package `radia.ltspice` became `ltspice`; error identifiers
  `radia:ltspice:*` became `ltspice:*`.
- JSON schema identifiers `radia-spice-lab.*` / `radia-spice-*` became
  `ltspice-knowhow.*` / `ltspice-knowhow-*`; `radia.ltspice.*` became `ltspice.*`.
- The CLI `radia-ltspice` became `ltspice-convert`; `spice-circuit-lab` and
  `ltspice-convert` remain aliases.
- Hard-coded `C:\temp` defaults in MATLAB became `tempdir`.
- Test path wiring now points into this folder. The standalone-import test also
  rejects `radia_simulink`, `radia_mcp` and `ltspice_mcp`.
- `validate_interval_state_handoff.m` no longer reads the host name (it was
  unused). Its recorded result JSON now carries the current schema string.
- Fixture circuits match the source except for their title comments, which
  no longer name Radia; titles do not affect results.

Results after the move (2026-11-29, Python 3.12, MATLAB R2026a):
`pytest` 388 passed; MATLAB `test_ltspice_data_safety` and
`test_ltspice_state_contract` 18 passed; all 33 MATLAB files free of syntax
errors.

## What did not move (38 files)

These depend on Radia packages (`radia.simulink`, `radia.optuna`,
`radia.kicad`, `radia.python`, `radia.peec`, `radia.urn`, `radia_simulink`
ports) or on Radia's own CI, so they cannot run standalone here. Radia deletes
them without a replacement; they remain retrievable from the source commit. A
Radia-free equivalent, if one is wanted, would be new work here.

- MATLAB `+radia/+ltspice`: `rlcResonanceObjective.m`,
  `runRLCResonanceOptimizationDemo.m` (radia.optuna, radia.simulink).
- MATLAB `+radia/+kicad`: `buildLTspiceBlock.m`, `prepareLTspice.m`.
- MATLAB `+radia/+python`: `ltspiceConversion.m`, `ltspiceGate.m`.
- MATLAB `+radia/+simulink`: `buildHystereticLTspiceBlock.m`,
  `buildLTspiceBlock.m`, `buildLTspicePIDOptunaExample.m`,
  `hystereticLTspiceSFunction.m`, `ltspicePIDObjective.m`,
  `ltspiceSFunction.m`, `runHystereticLTspiceInterval.m`, `runLTspice.m`,
  `runLTspiceClosedLoop.m`, `runLTspiceInterval.m`.
- MATLAB top level: `radia_hysteretic_ltspice_sfun.m`, `radia_ltspice_sfun.m`,
  `radia_ltspice_pid_optuna.slx`, `radia_ltspice_pid_plant.slx`.
- MATLAB tests: `test_kicad_ltspice_workflow.m`,
  `test_ltspice_hysteresis_coupling.m`, `test_ltspice_pid_optuna_example.m`,
  `test_ltspice_rlc_resonance_optimization.m`,
  `test_ltspice_simulink_coupling.m`, `test_ltspice_workflow.m`, fixture
  `kicad_ltspice_bridge.kicad_sch`.
- Validation: `validation_test/optimization/*ltspice*` (7 files),
  `validation_test/radia_simulink/test_prima_laplace_ltspice.py`,
  `validation_test/universal_relaxation_network/run_ltspice_verification.py`.
- Radia CI: `.github/workflows/ltspice-data-safety.yml`,
  `tests/test_ltspice_ci_scope.py`.

## Simulink coupling, rebuilt (December 2026)

The LTspice-Simulink coupling belongs here, not in Radia. The parts of the
list above that need nothing from Radia were rebuilt from the author's code
as `matlab/+ltspice/+simulink` (MIT) on top of this folder's `+ltspice`:

| Radia file | Here |
|---|---|
| `+radia/+simulink/runLTspice.m` | `runWithSignals.m` (placeholders checked both ways, local dependencies staged, timeseries accepted) |
| `+radia/+simulink/runLTspiceInterval.m` | `runInterval.m` |
| `+radia/+simulink/ltspiceSFunction.m`, `radia_ltspice_sfun.m` | `sfunction.m`, `ltspice_sfun.m` |
| `+radia/+simulink/buildLTspiceBlock.m` | `buildBlock.m` |
| `+radia/+simulink/runLTspiceClosedLoop.m` | `runClosedLoop.m` (held inputs, zero-state start, same sample timing as the block) |
| `+radia/+simulink/+internal/runArtifacts.m` | `+internal/runArtifacts.m` |
| `tests/matlab/test_ltspice_simulink_coupling.m` | `tests/test_simulink_coupling.m` (rewritten, with fixed pass criteria) |

New: `toTimeseries.m`, `emptyState.m`, `+internal/stageNetlist.m`. Error
identifiers `radia:simulink:*` became `ltspice:simulink:*`. The hysteretic
block (Radia's `radia.MatHys*`), the PID/Optuna example (`radia.optuna`) and
the KiCad bridge (`radia.kicad`) stay out.

## Other sources looked at

- `ksugahar/spice-circuit-lab` already holds only a migration README; its code
  had moved into Radia and arrives here through the commit above.
- Material built from LTspice's bundled examples or other sources that may
  not be redistributed was not copied.

## Circuit operation reading

Source: the author's own unpublished LTspice tool code (`circuit/operation_reading.py`).
On 2026-11-29 the author approved its redistribution here under MIT, together
with the author-made cases of its operation-reading and block-decomposition
checks. The MIT notice is in `LICENSE-MIT`.

The four `circuit_explain_*` entry points and their parser, recognizers and
block helpers moved to `src/ltspice_knowhow/operation_reading.py`. ASC reading uses
the offline extractor. The same module carries the family scoring and probe
coverage checks. The family catalog starts with the synthetic loaded RC case.
The waveform check retains the source AC band-ratio criteria for RC filters and
takes synthetic or externally supplied magnitude arrays.

`tests/test_operation_reading.py` traces to `rc_lowpass_1khz`,
`blocks_loaded_rc_lowpass_divider_bypass` and
`blocks_output_node_selected_internal_filter_boundary`. Additional cases vary
connections, probes or analytic RC response samples independently of the code
under test. Third-party references, check reports and waveform recordings
were excluded.

### The rest of `circuit/operation_reading.py`

The remaining parts of the same source file moved in a second step, as offline
code:

| Source part | Here |
|---|---|
| waveform shape checks, `_run_shape_checks`, the synthetic and RAW-backed waveform-shape drills and their case tables | `src/ltspice_knowhow/operation_waveforms.py`, `src/ltspice_knowhow/_waveform_drill_cases.py` |
| operation-reading, block, block-interaction and known-family drills, invention triage, prior-art and RAW-validation summary checks, and their case tables | `src/ltspice_knowhow/operation_drills.py`, `src/ltspice_knowhow/_operation_drill_cases.py` |
| operation review packets and EDA handoff packets, their validator and drills | `src/ltspice_knowhow/eda_handoff.py` |

`circuit_check_operation_waveform_shape` keeps its RC AC criteria and now
dispatches every other circuit family, time-axis payloads and RAW files to the
moved checks. The RAW-backed drill never simulates: it takes waveforms, RAW
files or logs from the caller and lists the cases it could not evaluate. A
minimal binary RAW header reader replaces the source's. The known-family drill
and triage compare against signatures built from the block-drill cases
(`circuit_compare_operation_blocks_to_drill_families`), as the source did.
Drill reports are written only to an optional `save_dir`. One review-packet
case used a block-drill netlist and now uses a small loaded RC circuit. All case
tables are author-made synthetic circuits. Tests are new, with waveforms built
from circuit equations in the test rather than from the code under test.

## Other code from the same source

On 2026-11-29 the author also approved moving the rest of their own code from
the same unpublished tool, under MIT. Only offline parts moved: nothing here
launches LTspice, reads the tool's learning store or experience memory, or
uses its reference-book or magazine indexes. Material derived from LTspice's
bundled examples or vendor examples was left out.

| Source module | Here |
|---|---|
| `circuit/ltspice_v43_review.py` … `ltspice_v59_review.py`, `ltspice_startup_device_review.py`, `ltspice_behavioral_pwl_review.py`, `result_contract.py` | `src/ltspice_knowhow/replay/` (same file names) |
| `circuit/forge.py`, parts of `circuit/invention.py` | `src/ltspice_knowhow/forge.py`, `src/ltspice_knowhow/_forge_helpers.py` |
| `circuit/ltspice_dialect.py` | `src/ltspice_knowhow/ltspice_dialect.py` |
| `circuit/simulator_principles.py`, `circuit/static_theory.py` | `src/ltspice_knowhow/simulator_theory.py` |
| `circuit/image_symbolic.py` (symbolic analysis only) | `src/ltspice_knowhow/symbolic.py` |
| `circuit/static_ltspice.py`, `circuit/static_schemdraw.py` | `src/ltspice_knowhow/guides/ltspice_format_guide.md`, `src/ltspice_knowhow/guides/schemdraw_guide.md` |
| `circuit/__init__.py`, `circuit/stdio_server.py`, `circuit/case_dispatch.py` (the MCP layer) | `src/ltspice_mcp_addon/knowhow_tool.py` and `src/ltspice_knowhow/ops.py` (rewritten: one `knowhow` tool of the add-on server, called by op; wrappers for conversion, lint, topology and theory) |

Changes on the way:

- Drills that ran LTspice became plans (`*_drill_plan()`) or checkers that take
  traces, logs or summaries from the caller. Prior-art search became a
  caller-supplied `prior_art_notes` list. Reports go to an optional
  `save_dir` instead of a fixed data folder.
- Function names lost the `circuit_` tool prefix where the module returns
  dicts; JSON wrappers remain where noted in the module.
- Schema ids were renamed to `ltspice-knowhow.*`, `ltspice.replay.*` and
  `ltspice.run-result.v1`.
- Book citations and third-party API text were dropped from the theory and
  guide text. The Shockley equation lost a stray `+ I_s`, and the Schemdraw
  guide now states the direction mapping the converter actually uses.
- Tests are new or adapted, with small author-made inline fixtures. The forge
  boost seed is a design-equation seed, not the source's tuned builder.
- `rotation_source_gate.py` did not move: it pinned digests of files from
  unpublished runs, which say nothing without those files.
- `forge_history.py` (SQLite store of finished forge trials) is new code, not
  from the source.

Fixes after review (2026-11-29), which change behaviour from the source:

- A circuit with no topology-specific shape check now returns `ok: false` with
  `verdict: "unchecked"` instead of passing.
- The binary RAW reader checks the payload size against `No. Points` and
  `No. Variables`, reads `double` files, and rejects `fastaccess` and unknown
  flags instead of reading a truncated or misread payload.
- In both waveform-shape drills, a case counts as a negative control only
  when its failure came from readable evidence. Unreadable RAW, missing
  `.measure` results or an unchecked topology give `status:
  "invalid_evidence"` or `"unchecked"` and fail the drill.
- The diode-clamper timing check wraps the pulse-to-extreme delay by the
  input period, so extremes in different cycles no longer fail it.
- `circuit_compare_operation_blocks_to_known_families` now scores against the
  whole operation-block drill catalog; `circuit_compare_operation_blocks_to_drill_families`
  is kept as the same function.
- The synthetic emitter-degenerated common-emitter case passed only because
  its netlist was not recognized; it now drives the base through a resistor
  and is checked.

## Layout since 2026-12-02

The library first lived in `lab/` as a separate package, `ltspice_lab`, with its
own MCP server. On 2026-12-02 it became the subpackage `ltspice_knowhow`
of the server, called through one tool, `knowhow`; the separate server was
removed. `lab/` became `knowhow/`. JSON schema identifiers `ltspice-lab.*`
became `ltspice-knowhow.*`, and the CLI is `ltspice-convert`.

## Move into ltspice-mcp-addon

Until December 2026 these files lived in the ksugahar/ltspice-mcp fork
(`knowhow/`, `src/ltspice_knowhow/`, and the server tool
`src/ltspice_mcp/tools/knowhow.py`). They moved here unchanged from fork
commit 36cdeddc, except that the tool became `src/ltspice_mcp_addon/knowhow_tool.py`
with its own path sandbox, and its tests moved from `knowhow/tests/test_ops.py`
to `tests/test_knowhow_tool.py`.
