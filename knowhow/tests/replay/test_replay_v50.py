from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v50_review import LIBRARY, RAW_AC, validate_ltspice_v50_run


PROMOTED_CASE_IDS = (
    "v50_source_tool_library_include_section_search_path_case_checksum_owner_mismatch",
    "v50_source_tool_raw_ac_complex_representation_frequency_order_variable_scale_owner_mismatch",
)


def _positive():
    library_generation = "library-v50-test"
    raw_generation = "raw-ac-v50-test"
    frequencies = [10.0, 100.0, 1000.0, 10000.0]
    variables = ["frequency", "V(out)", "I(R1)"]
    scales = {"frequency": "real_hz", "V(out)": "complex_phasor", "I(R1)": "complex_phasor"}
    return {
        LIBRARY: {
            "generation_id": library_generation,
            **{key: library_generation for key in ("directive_generation_id", "section_generation_id", "search_generation_id", "case_generation_id", "checksum_generation_id", "owner_generation_id", "result_generation_id")},
            "include_directive": ".lib models/analog.lib FAST",
            "parsed_include_directive": ".lib models/analog.lib FAST",
            "library_file": "models/analog.lib",
            "parsed_library_file": "models/analog.lib",
            "library_section": "FAST",
            "parsed_library_section": "FAST",
            "search_path_order": ["project/lib", "user/lib"],
            "parsed_search_path_order": ["project/lib", "user/lib"],
            "filename_case_policy": "case_preserving_insensitive",
            "parsed_filename_case_policy": "case_preserving_insensitive",
            "library_sha256": "3" * 64,
            "parsed_library_sha256": "3" * 64,
            "library_owner": "ltspice/library-test",
            "parsed_library_owner": "ltspice/library-test",
        },
        RAW_AC: {
            "generation_id": raw_generation,
            **{key: raw_generation for key in ("representation_generation_id", "frequency_generation_id", "variable_generation_id", "scale_generation_id", "owner_generation_id", "result_generation_id")},
            "complex_representation": "interleaved_real_imag_float64",
            "parsed_complex_representation": "interleaved_real_imag_float64",
            "frequency_hz": frequencies,
            "parsed_frequency_hz": frequencies,
            "variable_order": variables,
            "parsed_variable_order": variables,
            "variable_scales": scales,
            "parsed_variable_scales": scales,
            "run_owner": "ltspice/run-test",
            "parsed_run_owner": "ltspice/run-test",
            "result_sha256": "4" * 64,
            "parsed_result_sha256": "4" * 64,
        },
    }


def test_v50_source_replay_identity():
    assert validate_ltspice_v50_run(_positive()) is True


def test_v50_source_rejects_library_mutation():
    value = deepcopy(_positive())
    value[LIBRARY].update({"parsed_library_section": "SLOW", "parsed_search_path_order": ["user/lib", "project/lib"], "parsed_library_owner": "ltspice/library-foreign"})
    assert validate_ltspice_v50_run(value) is False


def test_v50_source_rejects_raw_ac_mutation():
    value = deepcopy(_positive())
    value[RAW_AC].update({"parsed_complex_representation": "magnitude_phase_float32", "parsed_frequency_hz": list(reversed(value[RAW_AC]["frequency_hz"])), "parsed_run_owner": "ltspice/run-foreign"})
    assert validate_ltspice_v50_run(value) is False


def test_v50_source_rejects_self_consistent_noncanonical_replay():
    value = deepcopy(_positive())
    value[LIBRARY]["filename_case_policy"] = value[LIBRARY]["parsed_filename_case_policy"] = "case_sensitive"
    value[RAW_AC]["complex_representation"] = value[RAW_AC]["parsed_complex_representation"] = "magnitude_phase_float32"
    assert validate_ltspice_v50_run(value) is False
