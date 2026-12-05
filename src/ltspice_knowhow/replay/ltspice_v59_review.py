"""LTspice RAW decoder and accepted-grid provenance review."""

from __future__ import annotations

import json
from collections.abc import Mapping


RAW_PROVENANCE = "raw_decoder_storage_exact_grid_owner_identity"
_REPLAY_FIELDS = (
    "claim_class",
    "storage_mode",
    "raw_options",
    "decoder",
    "raw_header_points",
    "decoded_points",
    "raw_bytes",
    "netlist_owner",
    "raw_owner",
    "netlist_sha256",
    "raw_sha256",
)


def _digest(value: object) -> bool:
    text = str(value or "").lower()
    return len(text) == 64 and all(character in "0123456789abcdef" for character in text)


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _generation(contract: Mapping[str, object]) -> bool:
    generation = str(contract.get("generation_id") or "")
    fields = (
        "decoder_generation_id",
        "storage_generation_id",
        "point_grid_generation_id",
        "owner_generation_id",
        "result_generation_id",
    )
    return bool(generation) and all(contract.get(field) == generation for field in fields)


def review_ltspice_raw_provenance(summary: Mapping[str, object]) -> dict[str, object]:
    """Reject RAW claims that lose decoder, point-grid, or owner identity."""
    contract = summary.get(RAW_PROVENANCE) if isinstance(summary, Mapping) else None
    if not isinstance(contract, Mapping):
        return {
            "schema": "ltspice.replay.raw-provenance.v1",
            "status": "invalid_input",
            "ok": False,
            "checks": {"identity_present": False},
            "issues": ["identity_present"],
        }

    claim = contract.get("claim_class")
    storage = contract.get("storage_mode")
    options = contract.get("raw_options")
    decoder = contract.get("decoder")
    options_ok = isinstance(options, Mapping) and set(options) == {"plotwinsize", "numdgt"}
    decoder_ok = (
        isinstance(decoder, Mapping)
        and set(decoder) == {"name", "version", "supports_compressed_raw"}
        and decoder.get("name") == "spicelib.RawRead"
        and isinstance(decoder.get("version"), str)
        and bool(decoder.get("version"))
        and isinstance(decoder.get("supports_compressed_raw"), bool)
    )
    storage_ok = storage in {"ltspice_compressed", "uncompressed"}
    points_ok = (
        _positive_int(contract.get("raw_header_points"))
        and contract.get("decoded_points") == contract.get("raw_header_points")
    )
    compressed_decoder_ok = storage != "ltspice_compressed" or (
        decoder_ok and decoder.get("supports_compressed_raw") is True
    )
    accepted_grid_ok = claim != "accepted_timestep_grid" or (
        storage == "uncompressed"
        and options_ok
        and options.get("plotwinsize") == 0
        and isinstance(options.get("numdgt"), int)
        and not isinstance(options.get("numdgt"), bool)
        and options.get("numdgt") >= 15
    )
    owners_ok = (
        str(contract.get("netlist_owner") or "").startswith("ltspice/netlist:")
        and str(contract.get("raw_owner") or "").startswith("ltspice/raw:")
    )
    checks = {
        "generation_identity": _generation(contract),
        "claim_class_known": claim in {"waveform_observable", "accepted_timestep_grid"},
        "storage_mode_known": storage_ok,
        "decoder_contract": decoder_ok,
        "compressed_storage_has_capable_decoder": compressed_decoder_ok,
        "header_and_decoded_points_match": points_ok,
        "accepted_grid_is_uncompressed_high_precision": accepted_grid_ok,
        "raw_size_recorded": _positive_int(contract.get("raw_bytes")),
        "owners_bound": owners_ok,
        "digests_bound": _digest(contract.get("netlist_sha256")) and _digest(contract.get("raw_sha256")),
        "replay_matches": all(
            contract.get("replayed_" + field) == contract.get(field)
            for field in _REPLAY_FIELDS
        ),
    }
    ok = all(checks.values())
    return {
        "schema": "ltspice.replay.raw-provenance.v1",
        "status": "ok" if ok else "needs_attention",
        "ok": ok,
        "checks": checks,
        "issues": [name for name, passed in checks.items() if not passed],
        "policy": {
            "compressed_raw": "use a compression-aware decoder; fixed-record parsing cannot prove accepted timesteps",
            "accepted_timestep_grid": "requires uncompressed RAW, plotwinsize=0, and numdgt>=15",
        },
    }


def review_ltspice_raw_provenance_json(summary_json: str) -> dict[str, object]:
    """Review an inline RAW provenance packet without opening local paths."""
    try:
        summary = json.loads(summary_json)
    except (json.JSONDecodeError, TypeError) as exc:
        return {"status": "invalid_input", "ok": False, "error": str(exc)}
    return review_ltspice_raw_provenance(summary)
