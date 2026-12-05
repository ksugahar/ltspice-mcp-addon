"""check_subcircuit2ssc against decks recorded with MATLAB subcircuit2ssc."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ltspice_mcp_addon.check_ssc import check_ssc_text

FIXTURES = Path(__file__).parent / "fixtures" / "ssc26"


def _recorded_outcome(record: dict) -> str:
    if not record["converted"]:
        return "error"
    if not record["build_ok"]:
        return "build_fail"
    return "not_converted" if _unsupported(record) else "clean"


def _unsupported(record: dict) -> list[str]:
    items = record["unsupported"]
    return [items] if isinstance(items, str) else list(items)


def _named(record: dict) -> set[str]:
    """Element names in the converter's list: 'C1: rser 0.1' or 'dut: T1 a 0 ...'."""
    names = set()
    for item in _unsupported(record):
        head, _, rest = item.partition(":")
        if head.strip().casefold() == "dut" and rest.split():
            names.add(rest.split()[0])
        else:
            names.add(head.strip())
    return names


def _cases() -> list[tuple[str, dict]]:
    cases = []
    for folder, results in (("decks", "results_fitted.json"), ("heldout", "results_heldout.json")):
        for record in json.loads((FIXTURES / results).read_text(encoding="utf-8")):
            cases.append((f"{folder}/{record['name']}", record))
    return cases


CASES = _cases()


def test_all_recorded_decks_are_present() -> None:
    assert len(CASES) == 68


@pytest.mark.parametrize(("deck", "record"), CASES, ids=[deck for deck, _ in CASES])
def test_prediction_matches_recording(deck: str, record: dict) -> None:
    reply = check_ssc_text((FIXTURES / f"{deck}.cir").read_text(encoding="ascii"))
    assert reply["outcome"] == _recorded_outcome(record)
    flagged = {f["subject"] for f in reply["findings"] if f["severity"] != "unverified"}
    assert _named(record) <= flagged


def test_clean_decks_have_no_finding_that_counts() -> None:
    for deck, record in CASES:
        if _recorded_outcome(record) != "clean":
            continue
        reply = check_ssc_text((FIXTURES / f"{deck}.cir").read_text(encoding="ascii"))
        assert all(f["severity"] == "unverified" for f in reply["findings"]), deck


def test_lines_outside_subcircuits_are_not_read() -> None:
    deck = "* top\nB1 a 0 V=buf(V(b))\n.subckt dut a b\nR1 a b 1k\n.ends dut\n.end\n"
    reply = check_ssc_text(deck)
    assert reply["outcome"] == "clean"
    assert reply["subcircuits"] == ["dut"]


def test_func_names_and_continuations() -> None:
    deck = (
        ".subckt dut a b\n.func half(x) {x/2}\nB1 a b\n+ V=half(V(a))\nC1 a b 1u\n"
        "+ Rser=1\n.ends dut\n"
    )
    reply = check_ssc_text(deck)
    rules = [(f["rule"], f["line"]) for f in reply["findings"]]
    assert rules == [("instance-parameter", 5)]
    assert reply["outcome"] == "not_converted"


def test_unrecorded_function_is_unverified_only() -> None:
    reply = check_ssc_text(".subckt dut a b\nB1 a b V=smoothstep(V(a))\n.ends dut\n")
    assert reply["outcome"] == "clean"
    assert [f["severity"] for f in reply["findings"]] == ["unverified"]
