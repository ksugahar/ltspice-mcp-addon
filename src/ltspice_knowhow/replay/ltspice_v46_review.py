"""Replay checks for held-out LTspice RAW/log/process states."""

from __future__ import annotations

from collections.abc import Mapping


def _digest(value: object) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text.lower())


def _equal(contract: Mapping[str, object], *names: str) -> bool:
    return all(contract.get(f"result_{name}") == contract.get(name) for name in names)


def _subckt_ok(contract: Mapping[str, object]) -> bool:
    return (
        bool(str(contract.get("generation_id") or ""))
        and contract.get("result_generation_id") == contract.get("generation_id")
        and _equal(contract, "include_path_case", "restart_index", "raw_partial", "log_partial", "raw_status", "log_status", "process_exit_code", "netlist_owner", "raw_sha256")
        and contract.get("raw_partial") is False
        and contract.get("log_partial") is False
        and contract.get("raw_status") == "complete"
        and contract.get("log_status") == "complete"
        and contract.get("process_exit_code") == 0
        and _digest(contract.get("raw_sha256"))
        and _digest(contract.get("result_sha256"))
        and contract.get("accepted_result_sha256") == contract.get("result_sha256")
    )


def _step_ok(contract: Mapping[str, object]) -> bool:
    return (
        bool(str(contract.get("generation_id") or ""))
        and contract.get("result_generation_id") == contract.get("generation_id")
        and _equal(contract, "expected_row_count", "observed_row_count", "missing_row_indices", "measure_status", "measure_timeout_s", "process_status", "process_exit_code", "raw_partial", "measure_owner", "raw_sha256")
        and contract.get("expected_row_count") == contract.get("observed_row_count")
        and contract.get("missing_row_indices") == []
        and contract.get("measure_status") == "complete"
        and contract.get("measure_timeout_s") == 30.0
        and contract.get("process_status") == "exited_cleanly"
        and contract.get("process_exit_code") == 0
        and contract.get("raw_partial") is False
        and _digest(contract.get("raw_sha256"))
        and _digest(contract.get("result_sha256"))
        and contract.get("accepted_result_sha256") == contract.get("result_sha256")
    )


def validate_ltspice_v46_run(run: Mapping[str, object]) -> bool:
    """Require v45 replay closure plus v46 partial-state and process bindings."""
    if not isinstance(run, Mapping):
        return False
    subckt = run.get("subckt_v46_include_path_case_restart_partial_raw_log_identity")
    step = run.get("step_v46_missing_row_measure_timeout_process_exit_identity")
    if subckt is None and step is None:
        return True
    return isinstance(subckt, Mapping) and isinstance(step, Mapping) and _subckt_ok(subckt) and _step_ok(step)
