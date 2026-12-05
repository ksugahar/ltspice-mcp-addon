"""Canonical result contract shared by direct and learning LTspice runners."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import subprocess
from typing import Any, Mapping


SCHEMA = "ltspice.run-result.v1"


def _sha256(path: Path) -> str | None:
    if not path.is_file():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def artifact_record(path: str | Path | None, role: str) -> dict[str, Any]:
    target = Path(path) if path else None
    exists = bool(target and target.is_file())
    stat = target.stat() if exists and target else None
    return {
        "role": role,
        "path": str(target) if target else None,
        "exists": exists,
        "bytes": int(stat.st_size) if stat else None,
        "modified_at_utc": (
            datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()
            if stat else None
        ),
        "sha256": _sha256(target) if target else None,
    }


@lru_cache(maxsize=8)
def detect_solver_version(executable: str) -> str:
    path = Path(executable)
    if not path.is_file():
        return "unknown"
    if os.name != "nt":
        return "unknown"
    escaped = str(path).replace("'", "''")
    try:
        result = subprocess.run(
            [
                "pwsh",
                "-NoProfile",
                "-Command",
                f"(Get-Item -LiteralPath '{escaped}').VersionInfo.ProductVersion",
            ],
            capture_output=True,
            text=True,
            timeout=5,
        )
        version = (result.stdout or "").strip()
        return version or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def build_ltspice_run_result(
    *,
    run_id: str,
    mode: str,
    status: str,
    executable: str,
    solver_version: str | None,
    exit_code: int | None,
    timed_out: bool,
    artifact_paths: Mapping[str, str | Path | None],
    raw_summary: Mapping[str, Any] | None = None,
    log_summary: Mapping[str, Any] | None = None,
    timing_breakdown_s: Mapping[str, float] | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    timing = {key: max(0.0, float(value)) for key, value in (timing_breakdown_s or {}).items()}
    timing.setdefault("setup", 0.0)
    timing.setdefault("solver", 0.0)
    timing.setdefault("postprocess", 0.0)
    timing.setdefault("total", timing["setup"] + timing["solver"] + timing["postprocess"])
    return {
        "schema": SCHEMA,
        "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "run_id": run_id,
        "status": status,
        "mode": mode,
        "solver": {
            "name": "LTspice",
            "version": solver_version or "unknown",
            "executable": executable,
        },
        "execution": {
            "exit_code": exit_code,
            "timed_out": bool(timed_out),
        },
        "artifacts": {
            role: artifact_record(path, role)
            for role, path in artifact_paths.items()
        },
        "raw_summary": dict(raw_summary or {}),
        "log_summary": dict(log_summary or {}),
        "timing_breakdown_s": timing,
        "error": error,
    }


def build_learning_result_contract(record: Mapping[str, Any]) -> dict[str, Any]:
    remote = dict(record.get("remote") or {})
    run = dict(remote.get("run") or remote)
    local_dir = Path(str(record.get("local_dir") or ""))
    files = list(record.get("files") or [])

    def local_file(*suffixes: str) -> Path | None:
        for item in files:
            name = str(item.get("name") or "").lower()
            if name.endswith(suffixes) and item.get("local"):
                return Path(str(item["local"]))
        return None

    raw_summary = dict(record.get("raw_summary") or {})
    log_summary = dict(record.get("log_summary") or {})
    exit_code = run.get("returncode", run.get("exit_code"))
    timed_out = bool(run.get("timed_out"))
    raw_path = local_file(".raw")
    solver_ok = bool(run.get("ok")) and not timed_out and bool(raw_summary.get("present"))
    duration = float(run.get("duration_s") or 0.0)
    return build_ltspice_run_result(
        run_id=str(record.get("id") or "learning-run"),
        mode="learning_runner",
        status="ok" if solver_ok else "needs_attention",
        executable=str(record.get("ltspice_exe") or ""),
        solver_version=str(run.get("version") or "unknown"),
        exit_code=int(exit_code) if isinstance(exit_code, int) else None,
        timed_out=timed_out,
        artifact_paths={
            "source": local_dir / "experiment.cir" if local_dir else None,
            "raw": raw_path,
            "log": local_file(".log"),
        },
        raw_summary=raw_summary,
        log_summary=log_summary,
        timing_breakdown_s={"setup": 0.0, "solver": duration, "postprocess": 0.0, "total": duration},
        error=str(run.get("error")) if run.get("error") else None,
    )
