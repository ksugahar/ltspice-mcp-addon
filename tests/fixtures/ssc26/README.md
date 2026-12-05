# subcircuit2ssc recordings

Each deck holds one `.subckt dut` with one LTspice feature. Every deck was run
through MATLAB's `subcircuit2ssc` and, when it converted, `ssc_build` of the
generated package, on MATLAB R2026a with Simscape Electrical 26.1
(December 2026). `results_*.json` record per deck:

- `converted`, `error_id`: whether `subcircuit2ssc` threw, and its identifier;
- `unsupported`: the converter's own `unsupportedCommands` list;
- `build_ok`, `build_error_id`: whether `ssc_build` succeeded.

Locale-dependent messages are not kept.

`decks/` (51) were recorded first, and the check's rules were written from
them. `heldout/` (17) were written and recorded before the check existed and
were then compared with it: 14 of 17 agreed. The 3 misses were LTspice-only
functions (`inv`, `sdt`, `absdelay`) that the check had only marked
unverified; they were added as recorded failures afterwards. All 68 agree
now (`tests/test_check_ssc.py`).
