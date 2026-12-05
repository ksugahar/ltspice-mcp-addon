"""review_job on logs recorded on LTspice 26.1.1 (tests/fixtures/lt26/log),
laid out as a batch of runs in a temporary folder."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from ltspice_mcp_addon.paths import PathRefusedError, Sandbox
from ltspice_mcp_addon.review_job import RUN_CAP, review

LOG = Path(__file__).parent / "fixtures" / "lt26" / "log"
DECK = Path(__file__).parent / "fixtures" / "lt26" / "deck"


def _batch(root: Path, stem: str, runs: int, source: Path = LOG) -> Path:
    for index in range(runs):
        folder = root / f"case{index:03d}"
        folder.mkdir(parents=True)
        for suffix in (".log", ".raw"):
            if (source / f"{stem}{suffix}").is_file():
                shutil.copy(source / f"{stem}{suffix}", folder / f"run{suffix}")
    return root


def _kinds(reply: dict) -> list[str]:
    return [o["kind"] for o in reply["observations"]]


def test_a_floating_node_in_runs_that_produced_results(tmp_path):
    reply = review([str(_batch(tmp_path, "err_floating_node", 3))])
    assert reply["logs"] == 3 and reply["produced"] == 3
    (observation,) = reply["observations"]
    assert observation["kind"] == "error_in_produced_run"
    assert observation["text"].startswith("ERROR: Node a is floating")
    assert observation["count"] == 3


def test_a_run_without_results_is_not_called_produced(tmp_path):
    # The inductor loop stops the run; its raw is empty and its log has no ERROR: line.
    reply = review([str(_batch(tmp_path, "err_inductor_loop", 2))])
    assert reply["produced"] == 0
    assert reply["observations"] == []


def test_measurements_failed_in_every_run(tmp_path):
    reply = review([str(_batch(tmp_path, "meas_failed", 2))])
    failed = {o["meas"]: o for o in reply["observations"]}
    assert set(failed) == {"never", "depends"}
    assert all(
        o["kind"] == "meas_failed_in_every_run" and o["count"] == 2 for o in failed.values()
    )


def test_a_measurement_failed_in_some_runs(tmp_path):
    _batch(tmp_path, "meas_failed", 2)
    taken = tmp_path / "case001" / "run.log"
    text = taken.read_text(encoding="utf-8").replace(
        'Measurement "never" FAIL\'ed', "never: v(out)=2 AT 0.0005"
    )
    taken.write_text(text, encoding="utf-8")
    failed = {o["meas"]: o for o in review([str(tmp_path)])["observations"]}
    assert failed["never"]["kind"] == "meas_failed_in_some_runs"
    assert failed["never"]["count"] == 1
    assert failed["depends"]["kind"] == "meas_failed_in_every_run"


def test_a_clean_batch_has_no_observations(tmp_path):
    reply = review([str(_batch(tmp_path, "meas_when_td", 2, source=DECK))])
    assert reply["produced"] == 2
    assert reply["observations"] == []


def test_runs_are_capped_with_a_count(tmp_path):
    reply = review([str(_batch(tmp_path, "err_floating_node", RUN_CAP + 2))])
    (observation,) = reply["observations"]
    assert observation["count"] == RUN_CAP + 2
    assert len(observation["runs"]) == RUN_CAP
    assert observation["runs_left_out"] == 2


def test_paths_obey_the_sandbox(tmp_path):
    inside = tmp_path / "work"
    _batch(inside, "meas_failed", 1)
    outside = tmp_path / "elsewhere"
    _batch(outside, "meas_failed", 1)
    sandbox = Sandbox([inside])
    assert review([str(inside)], sandbox)["logs"] == 1
    with pytest.raises(PathRefusedError):
        review([str(outside)], sandbox)


def test_every_measured_form_counts_as_measured():
    from ltspice_mcp_addon.review_job import read_log

    row = read_log(DECK / "meas_when_td.log")
    assert row["measured"] == ["t1", "t2", "t3", "t4"]
    assert row["errors"] == [] and row["failed"] == []


def test_console_captures_and_empty_logs_are_not_runs(tmp_path):
    _batch(tmp_path, "meas_failed", 1)
    (tmp_path / "case000" / "run.exe.log").write_text("ERROR: not a run log\n", encoding="utf-8")
    (tmp_path / "case000" / "empty.log").write_bytes(b"")
    reply = review([str(tmp_path)])
    assert reply["logs"] == 1
    assert {o["kind"] for o in reply["observations"]} == {"meas_failed_in_every_run"}
