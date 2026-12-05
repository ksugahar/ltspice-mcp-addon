from copy import deepcopy

from ltspice_knowhow.replay.ltspice_v43_review import include_library_identity_ok, raw_binary_identity_ok


def _include():
    fields = {
        "include_path": "lib/power.lib",
        "library_section": ".model SWMOD SW(Ron=0.1)",
        "search_path": ["project/lib", "shared/lib"],
        "selected_model": "SWMOD@project/lib/power.lib",
        "shadowed_model": "SWMOD@shared/lib/power.lib",
        "parameter_scope": "run:positive",
        "expanded_netlist_owner": "ltspice/expanded-netlist-843",
    }
    return {
        "include_generation_id": "include-model-843",
        **fields, **{f"parsed_{name}": value for name, value in fields.items()},
        "netlist_sha256": "9" * 64, "parsed_netlist_sha256": "9" * 64,
        "result_sha256": "a" * 64, "parsed_result_sha256": "a" * 64,
    }


def _raw():
    fields = {
        "byte_order": "little", "variable_table": ["time", "V(out)", "I(L1)"],
        "complex_trace_layout": "real_imag_interleaved", "stepped_run_index": 2,
        "sample_count": 1042, "result_owner": "ltspice/raw-result-843:step-2",
        "netlist_owner": "ltspice/netlist-843",
    }
    return {
        "raw_generation_id": "raw-binary-843",
        **fields, **{f"parsed_{name}": value for name, value in fields.items()},
        "raw_sha256": "b" * 64, "parsed_raw_sha256": "b" * 64,
        "netlist_sha256": "c" * 64, "parsed_netlist_sha256": "c" * 64,
    }


def test_v43_positive_include_and_raw_closure():
    assert include_library_identity_ok(_include())
    assert raw_binary_identity_ok(_raw())


def test_v43_rejects_include_shadowing_mismatch():
    row = deepcopy(_include())
    row["parsed_selected_model"] = "SWMOD@shared/lib/power.lib"
    assert not include_library_identity_ok(row)
    row = deepcopy(_include())
    row["shadowed_model"] = row["parsed_shadowed_model"] = row["selected_model"]
    assert not include_library_identity_ok(row)


def test_v43_rejects_raw_layout_mismatch():
    row = deepcopy(_raw())
    row["parsed_byte_order"] = "big"
    assert not raw_binary_identity_ok(row)
    row = deepcopy(_raw())
    row["variable_table"] = row["parsed_variable_table"] = ["time", "time"]
    assert not raw_binary_identity_ok(row)
