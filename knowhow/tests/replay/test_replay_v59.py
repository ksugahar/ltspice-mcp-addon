from copy import deepcopy
import json

from ltspice_knowhow.replay.ltspice_v59_review import (
    RAW_PROVENANCE,
    review_ltspice_raw_provenance_json,
    review_ltspice_raw_provenance,
)


PROMOTED_CASE_IDS = {
    "v59_compressed_raw_legacy_fixed_record_exact_grid_claim",
    "v59_uncompressed_raw_header_decoded_point_mismatch",
    "v59_raw_netlist_owner_digest_replay_mismatch",
}


def _summary(*, compressed: bool = False) -> dict[str, object]:
    generation = "raw-source-v59"
    fields = {
        "claim_class": "waveform_observable" if compressed else "accepted_timestep_grid",
        "storage_mode": "ltspice_compressed" if compressed else "uncompressed",
        "raw_options": {"plotwinsize": "default", "numdgt": "default"} if compressed else {"plotwinsize": 0, "numdgt": 15},
        "decoder": {"name": "spicelib.RawRead", "version": "1.6.3", "supports_compressed_raw": True},
        # Synthetic sizes (4001 points x 32-byte records), not from any real run.
        "raw_header_points": 4001,
        "decoded_points": 4001,
        "raw_bytes": 96024 if compressed else 128032,
        "netlist_owner": "ltspice/netlist:case-v59",
        "raw_owner": "ltspice/raw:case-v59",
        "netlist_sha256": "e" * 64,
        "raw_sha256": "f" * 64,
    }
    return {
        RAW_PROVENANCE: {
            "generation_id": generation,
            **{
                name: generation
                for name in (
                    "decoder_generation_id",
                    "storage_generation_id",
                    "point_grid_generation_id",
                    "owner_generation_id",
                    "result_generation_id",
                )
            },
            **fields,
            **{"replayed_" + name: value for name, value in fields.items()},
        }
    }


def test_v59_source_accepts_compressed_observable_and_uncompressed_exact_grid() -> None:
    assert review_ltspice_raw_provenance(_summary())["ok"] is True
    assert review_ltspice_raw_provenance(_summary(compressed=True))["ok"] is True


def test_v59_promoted_compressed_fixed_record_exact_grid_claim_is_rejected() -> None:
    value = _summary(compressed=True)
    contract = value[RAW_PROVENANCE]
    contract["claim_class"] = contract["replayed_claim_class"] = "accepted_timestep_grid"
    contract["decoder"] = contract["replayed_decoder"] = {
        "name": "legacy_fixed_record",
        "version": "1",
        "supports_compressed_raw": False,
    }
    assert review_ltspice_raw_provenance(value)["ok"] is False


def test_v59_promoted_header_decoder_point_mismatch_is_rejected() -> None:
    value = _summary()
    value[RAW_PROVENANCE]["decoded_points"] = value[RAW_PROVENANCE]["replayed_decoded_points"] = 2000
    assert review_ltspice_raw_provenance(value)["ok"] is False


def test_v59_promoted_owner_and_digest_replay_mismatch_is_rejected() -> None:
    value = _summary()
    value[RAW_PROVENANCE]["replayed_raw_owner"] = "ltspice/raw:stale"
    value[RAW_PROVENANCE]["replayed_netlist_sha256"] = "0" * 64
    assert review_ltspice_raw_provenance(value)["ok"] is False


def test_v59_json_entry_rejects_malformed_json_and_calls_gate() -> None:
    assert review_ltspice_raw_provenance_json("{")["status"] == "invalid_input"
    result = review_ltspice_raw_provenance_json(json.dumps(deepcopy(_summary())))
    assert result["status"] == "ok"
    assert result["ok"] is True
