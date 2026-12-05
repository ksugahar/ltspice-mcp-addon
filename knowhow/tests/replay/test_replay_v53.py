from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v53_review import LIBRARY, RAW_COMPLEX, validate_ltspice_v53_run


PROMOTED_CASE_IDS = {
    "v53_source_tool_raw_complex_ac_realimag_variableorder_frequency_owner_mismatch",
    "v53_source_tool_include_library_searchpath_section_model_duplicate_owner_mismatch",
}


def _run() -> dict[str, object]:
    raw_generation = "raw-complex-source-v53"
    library_generation = "library-source-v53"
    order = ["frequency", "V(out)", "I(R1)"]
    frequency = [10.0, 100.0, 1000.0]
    real = {"V(out)": [0.99, 0.70, 0.10], "I(R1)": [0.001, 0.0007, 0.0001]}
    imaginary = {"V(out)": [-0.01, -0.70, -0.99], "I(R1)": [-0.00001, -0.0007, -0.00099]}
    search = ["library:project", "library:models"]
    candidates = ["library:project/models.lib#typ:NMOS_A", "library:models/vendor.lib#typ:NMOS_A"]
    return {
        RAW_COMPLEX: {
            "generation_id": raw_generation,
            **{name: raw_generation for name in ("layout_generation_id", "variable_generation_id", "frequency_generation_id", "owner_generation_id", "result_generation_id")},
            "complex_layout": "split-real-imag", "parsed_complex_layout": "split-real-imag",
            "variable_order": order, "parsed_variable_order": order,
            "frequency_hz": frequency, "parsed_frequency_hz": frequency,
            "real_values": real, "parsed_real_values": real,
            "imag_values": imaginary, "parsed_imag_values": imaginary,
            "run_owner": "ltspice/raw:complex-v53", "parsed_run_owner": "ltspice/raw:complex-v53",
            "result_sha256": "7" * 64, "parsed_result_sha256": "7" * 64,
        },
        LIBRARY: {
            "generation_id": library_generation,
            **{name: library_generation for name in ("search_generation_id", "section_generation_id", "model_generation_id", "duplicate_generation_id", "owner_generation_id", "result_generation_id")},
            "include_search_path": search, "parsed_include_search_path": search,
            "library_section": "typ", "parsed_library_section": "typ",
            "requested_model": "NMOS_A", "parsed_requested_model": "NMOS_A",
            "candidate_model_origins": candidates, "parsed_candidate_model_origins": candidates,
            "duplicate_policy": "first-match", "parsed_duplicate_policy": "first-match",
            "resolved_model_origin": candidates[0], "parsed_resolved_model_origin": candidates[0],
            "netlist_owner": "ltspice/netlist:library-v53", "parsed_netlist_owner": "ltspice/netlist:library-v53",
            "result_sha256": "8" * 64, "parsed_result_sha256": "8" * 64,
        },
    }


def test_v53_positive_identity_is_accepted() -> None:
    assert validate_ltspice_v53_run(_run()) is True


def test_v53_frozen_source_counterfactuals_are_rejected() -> None:
    value = deepcopy(_run())
    value[RAW_COMPLEX].update({"parsed_complex_layout": "interleaved", "parsed_variable_order": ["I(R1)", "V(out)", "frequency"], "parsed_frequency_hz": [1000.0, 100.0, 10.0], "parsed_real_values": {"V(out)": [9.0]}, "parsed_imag_values": {"V(out)": [8.0]}, "parsed_run_owner": "ltspice/raw:foreign"})
    value[LIBRARY].update({"parsed_include_search_path": ["library:foreign"], "parsed_library_section": "max", "parsed_requested_model": "OTHER", "parsed_candidate_model_origins": ["library:foreign/other.lib#max:OTHER"], "parsed_duplicate_policy": "last-match", "parsed_resolved_model_origin": "library:foreign/other.lib#max:OTHER", "parsed_netlist_owner": "ltspice/netlist:foreign"})
    assert validate_ltspice_v53_run(value) is False


def test_v53_self_consistent_invalid_raw_layout_is_rejected() -> None:
    value = deepcopy(_run())
    value[RAW_COMPLEX]["complex_layout"] = value[RAW_COMPLEX]["parsed_complex_layout"] = "interleaved"
    value[RAW_COMPLEX]["frequency_hz"] = value[RAW_COMPLEX]["parsed_frequency_hz"] = [1000.0, 100.0, 10.0]
    assert validate_ltspice_v53_run(value) is False


def test_v53_self_consistent_invalid_library_resolution_is_rejected() -> None:
    value = deepcopy(_run())
    value[LIBRARY]["duplicate_policy"] = value[LIBRARY]["parsed_duplicate_policy"] = "last-match"
    value[LIBRARY]["resolved_model_origin"] = value[LIBRARY]["parsed_resolved_model_origin"] = value[LIBRARY]["candidate_model_origins"][-1]
    assert validate_ltspice_v53_run(value) is False
