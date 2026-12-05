"""check_deck against decks recorded on LTspice 26.1.1 (tests/fixtures/lt26).

Each rule must fire on every recorded deck that LTspice refused or misread,
and must stay quiet on the recorded deck that ran as meant. Where the deck was
refused, its recorded log must show the refusal, so a rule cannot drift from
the recording it stands on.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ltspice_mcp_addon.check_deck import check_deck_text

LT26 = Path(__file__).parent / "fixtures" / "lt26"


def _check(rel: str) -> dict:
    return check_deck_text((LT26 / rel).read_text(encoding="utf-8"))


def _rules(reply: dict) -> list[str]:
    return [f["rule"] for f in reply["findings"]]


def _log(rel: str) -> str:
    return (LT26 / rel).with_suffix(".log").read_text(encoding="utf-8", errors="replace")


@pytest.mark.parametrize(
    "deck", ["step_one_list", "step_one_lin", "step_one_temp", "step_one_dec"]
)
def test_one_step_is_an_error_where_lt26_stopped(deck):
    reply = _check(f"deck/{deck}.cir")
    assert _rules(reply) == ["step-one-value"]
    assert reply["errors"] == 1
    assert "This results in only one step." in _log(f"deck/{deck}.cir")


def test_a_sweep_that_passes_its_stop_runs_and_is_not_flagged():
    assert _rules(_check("deck/step_past_stop.cir")) == []
    assert "only one step" not in _log("deck/step_past_stop.cir")
    assert (LT26 / "deck" / "step_past_stop.raw").stat().st_size > 0


@pytest.mark.parametrize(
    "deck",
    [
        "meas_when_from",
        "meas_when_to",
        "meas_find_when_from",
        "meas_trig_from",
        "meas_ac_when_from",
    ],
)
def test_a_crossing_given_a_window_is_an_error_where_lt26_stopped(deck):
    reply = _check(f"deck/{deck}.cir")
    assert _rules(reply) == ["meas-crossing-window"]
    assert "syntax error" in _log(f"deck/{deck}.cir")


def test_td_on_a_crossing_and_a_window_on_max_run_and_are_not_flagged():
    assert _rules(_check("deck/meas_when_td.cir")) == []
    log = _log("deck/meas_when_td.cir")
    assert "syntax error" not in log
    lines = log.replace("\r\n", "\n").split("\n")
    for name in ("t1", "t2", "t3", "t4"):  # t3, a TRIG/TARG, prints as "t3=..."
        assert any(line.startswith((f"{name}:", f"{name}=")) for line in lines)


def test_db_of_a_complex_value():
    reply = _check("log/meas_db.cir")
    flagged = {f["subject"] for f in reply["findings"] if f["rule"] == "meas-db-complex"}
    # FIND db(V(out)) is read as a length; re(db(...)), db(mag(...)) and a
    # WHEN level are right.
    assert flagged == {"g_db"}
    log = _log("log/meas_db.cir")
    assert "g_db: db(V(out))=(17.4" in log  # the length of the complex dB, not -3 dB


def test_signed_reductions_over_an_ac_sweep():
    reply = _check("log/meas_ac_reduce.cir")
    flagged = {f["subject"] for f in reply["findings"] if f["rule"] == "meas-ac-reduce-sign"}
    assert flagged == {"db_max", "db_min", "db_pp", "db_avg", "neg_max"}
    assert reply["errors"] == 0
    log = _log("log/meas_ac_reduce.cir")
    # The passband of an RC low-pass is at 0 dB; LTspice's MAX is not.
    assert "db_max: MAX(db(mag(V(out))))=(32.04" in log


@pytest.mark.parametrize("deck", ["op_step_two", "op_step_two_swapped"])
def test_two_steps_beside_op(deck):
    reply = _check(f"log/{deck}.cir")
    assert _rules(reply) == ["op-step-last-only"]
    lines = (LT26 / f"log/{deck}.cir").read_text(encoding="utf-8").splitlines()
    first_step = next(i for i, line in enumerate(lines, 1) if line.startswith(".step"))
    assert reply["findings"][0]["line"] == first_step


def test_a_clean_deck_has_no_findings():
    reply = check_deck_text("* rc\nV1 in 0 1\nR1 in out 1k\nC1 out 0 1u\n.tran 1m\n.end\n")
    assert reply["findings"] == [] and reply["errors"] == 0 and reply["warnings"] == 0
