"""check_subcircuit2ssc against decks recorded with MATLAB subcircuit2ssc."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ltspice_mcp_addon.check_ssc import check_ssc_file, check_ssc_text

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


def test_a_comment_line_alone_is_not_a_finding() -> None:
    # Recorded: such a line converts cleanly; a comment after an element does not.
    reply = check_ssc_text(".subckt dut a b\n; note\n  ; note\nR1 a b 1k\n.ends\n")
    assert reply["outcome"] == "clean" and reply["findings"] == []
    reply = check_ssc_text(".subckt dut a b\n; note\nR1 a b 1k ; note\n.ends\n")
    assert [(f["rule"], f["line"]) for f in reply["findings"]] == [("semicolon-comment", 3)]


def test_a_deck_without_subcircuit_is_an_error() -> None:
    reply = check_ssc_text("* top\nR1 a b 1k\n.end\n")
    assert reply["outcome"] == "error"
    assert [f["rule"] for f in reply["findings"]] == ["no-subcircuit"]


@pytest.mark.parametrize(
    ("encoding", "mark", "outcome"),
    [
        ("utf-8", b"\xef\xbb\xbf", "not_converted"),
        ("utf-16-le", b"\xff\xfe", "not_converted"),
        ("utf-16-be", b"\xfe\xff", "not_converted"),
        ("utf-16-le", b"", "error"),  # subcircuit2ssc finds no subcircuit in it
        ("latin-1", b"", "not_converted"),
    ],
)
def test_files_are_read_in_every_encoding(tmp_path, encoding, mark, outcome) -> None:
    deck = tmp_path / "dut.cir"
    deck.write_bytes(mark + ".subckt dut a b\nC1 a b 1\u00b5 Rser=1\n.ends\n".encode(encoding))
    reply = check_ssc_file(deck)
    assert reply["subcircuits"] == ["dut"]
    assert reply["outcome"] == outcome
    assert "instance-parameter" in [f["rule"] for f in reply["findings"]]


def test_a_mark_in_text_is_skipped_and_nul_is_refused() -> None:
    assert check_ssc_text("\ufeff.subckt dut a 0\nR1 a 0 1k\n.ends\n")["outcome"] == "error"
    with pytest.raises(ValueError, match="NUL"):
        check_ssc_text(".\0s\0u\0b\0")
