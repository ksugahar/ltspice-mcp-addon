from __future__ import annotations

from ltspice_knowhow.replay.result_contract import (
    SCHEMA,
    artifact_record,
    build_learning_result_contract,
    build_ltspice_run_result,
)


def test_common_contract_records_version_artifacts_and_four_timings(tmp_path) -> None:
    source = tmp_path / "case.cir"
    source.write_text("contract\n.end\n", encoding="ascii")
    result = build_ltspice_run_result(
        run_id="unit-run",
        mode="direct_runner",
        status="ok",
        executable="LTspice.exe",
        solver_version="24.1.0",
        exit_code=0,
        timed_out=False,
        artifact_paths={"source": source, "raw": None, "log": None},
        timing_breakdown_s={"setup": 0.1, "solver": 0.2, "postprocess": 0.3, "total": 0.6},
    )
    assert result["schema"] == SCHEMA
    assert result["created_at_utc"].endswith("+00:00")
    assert result["solver"]["version"] == "24.1.0"
    assert len(result["artifacts"]["source"]["sha256"]) == 64
    assert result["artifacts"]["raw"]["exists"] is False
    assert set(result["timing_breakdown_s"]) == {"setup", "solver", "postprocess", "total"}


def test_missing_artifact_record_has_no_digest(tmp_path) -> None:
    record = artifact_record(tmp_path / "absent.raw", "raw")
    assert record["exists"] is False
    assert record["sha256"] is None and record["bytes"] is None


def test_learning_runner_is_normalized_to_the_same_contract(tmp_path) -> None:
    record = {
        "id": "learning-1",
        "ltspice_exe": "LTspice.exe",
        "local_dir": str(tmp_path / "missing-learning-run"),
        "remote": {"run": {"ok": False, "returncode": 1, "duration_s": 0.4}},
        "files": [],
        "raw_summary": {"present": False},
        "log_summary": {"present": False},
    }
    result = build_learning_result_contract(record)
    assert result["schema"] == SCHEMA
    assert result["mode"] == "learning_runner"
    assert result["status"] == "needs_attention"
    assert result["execution"]["exit_code"] == 1
    assert result["timing_breakdown_s"]["total"] == 0.4
