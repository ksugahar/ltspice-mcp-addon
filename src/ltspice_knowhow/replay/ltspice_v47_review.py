"""Replay checks for include dependency and run identities."""

from __future__ import annotations

from collections.abc import Mapping


def _digest(value: object) -> bool:
    text = str(value or "")
    return len(text) == 64 and all(char in "0123456789abcdef" for char in text.lower())


def _generation_closed(contract: Mapping[str, object], *names: str) -> bool:
    generation = str(contract.get("generation_id") or "")
    return bool(generation) and all(contract.get(name) == generation for name in names)


def _include_ok(contract: Mapping[str, object]) -> bool:
    includes = contract.get("include_resolution")
    edges = contract.get("dependency_edges")
    models = contract.get("model_digests")
    return (
        _generation_closed(
            contract,
            "include_generation_id",
            "library_generation_id",
            "dependency_generation_id",
            "model_generation_id",
            "result_generation_id",
        )
        and isinstance(includes, list)
        and bool(includes)
        and contract.get("parsed_include_resolution") == includes
        and isinstance(edges, list)
        and bool(edges)
        and contract.get("parsed_dependency_edges") == edges
        and isinstance(models, Mapping)
        and bool(models)
        and all(_digest(value) for value in models.values())
        and contract.get("parsed_model_digests") == models
        and str(contract.get("run_owner") or "").startswith("ltspice/run-")
        and contract.get("parsed_run_owner") == contract.get("run_owner")
        and _digest(contract.get("result_sha256"))
        and contract.get("parsed_result_sha256") == contract.get("result_sha256")
    )


def _replay_ok(contract: Mapping[str, object]) -> bool:
    run_uuid = str(contract.get("raw_run_uuid") or "")
    order = contract.get("sweep_tuple_order")
    return (
        _generation_closed(
            contract,
            "raw_generation_id",
            "log_generation_id",
            "netlist_generation_id",
            "sweep_generation_id",
            "result_generation_id",
        )
        and bool(run_uuid)
        and contract.get("log_run_uuid") == run_uuid
        and contract.get("netlist_run_uuid") == run_uuid
        and isinstance(order, list)
        and bool(order)
        and contract.get("parsed_sweep_tuple_order") == order
        and str(contract.get("result_owner") or "").startswith("ltspice/result-")
        and contract.get("parsed_result_owner") == contract.get("result_owner")
        and _digest(contract.get("raw_sha256"))
        and contract.get("parsed_raw_sha256") == contract.get("raw_sha256")
        and _digest(contract.get("log_sha256"))
        and contract.get("parsed_log_sha256") == contract.get("log_sha256")
    )


def validate_ltspice_v47_run(run: Mapping[str, object]) -> bool:
    """Bind include dependencies and RAW/log/netlist run identities."""
    if not isinstance(run, Mapping):
        return False
    include = run.get("include_v47_library_dependency_model_owner_identity")
    replay = run.get("replay_v47_raw_log_netlist_uuid_sweep_order_identity")
    if include is None and replay is None:
        return True
    return isinstance(include, Mapping) and isinstance(replay, Mapping) and _include_ok(include) and _replay_ok(replay)
