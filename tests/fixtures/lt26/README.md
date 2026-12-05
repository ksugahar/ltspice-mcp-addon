# Recorded on LTspice 26.1.1

Small author-made decks (`.cir`) and what LTspice 26.1.1 for Windows wrote for
them (`.log`, `.raw`), run in batch mode with the deck at `C:\recording\`.
`check_deck` and `review_job` are tested against them: a rule must fire where
LTspice refused or misread a deck and stay quiet where it ran as meant.

| Folder | Decks | Behaviour |
|---|---|---|
| `deck/` | `step_one_*`, `step_past_stop` | a `.step` that makes one step stops the run; a sweep that passes its stop runs |
| `deck/` | `meas_*_from`, `meas_when_to`, `meas_when_td` | a crossing given FROM or TO stops the run; TD= and a window on MAX run |
| `log/` | `meas_db`, `meas_ac_reduce` | `db()` of a complex value, and signed reductions, in an AC `.meas` |
| `log/` | `op_step_two`, `op_step_two_swapped` | two `.step` lines beside `.op`: only the last is stepped |
| `log/` | `err_floating_node`, `err_inductor_loop`, `meas_failed` | an `ERROR:` line in a run that produced results; a run that did not; failed `.meas` |

They came from the recordings of the ksugahar/ltspice-mcp fork
(`tests/fixtures/ltspice_recorded`), unchanged.
