from copy import deepcopy
import math

from ltspice_knowhow.replay.ltspice_v58_review import HIERARCHY, NOISE, validate_ltspice_v58_run


PROMOTED_CASE_IDS = {
    "v58_source_tool_recursive_subcircuit_hierarchy_pinmap_model_netlist_owner_mismatch",
    "v58_source_tool_noise_seed_run_spectrum_integration_bandwidth_owner_mismatch",
}


def _run() -> dict[str, object]:
    hierarchy_generation = "hierarchy-source-v58"
    noise_generation = "noise-source-v58"
    pins = {"TOP": ["IN", "OUT", "0"], "AMP": ["IN", "OUT", "0"], "FILTER": ["IN", "OUT", "0"]}
    edges = [
        {"parent": "TOP", "instance": "XAMP", "child": "AMP", "pin_map": {"IN": "IN", "OUT": "OUT", "0": "0"}},
        {"parent": "AMP", "instance": "XFILT", "child": "FILTER", "pin_map": {"IN": "IN", "OUT": "OUT", "0": "0"}},
    ]
    paths = ["TOP/XAMP", "TOP/XAMP/XFILT"]
    bindings = {"TOP/XAMP/DCLAMP": "DFAST", "TOP/XAMP/XFILT/C1": "C0G"}
    frequency = [100.0, 1000.0, 10000.0]
    density = [1.0e-9, 2.0e-9, 1.0e-9]
    variance = sum((right_f - left_f) * (left_n**2 + right_n**2) / 2.0 for left_f, right_f, left_n, right_n in zip(frequency, frequency[1:], density, density[1:]))
    band = {"lower_hz": 100.0, "upper_hz": 10000.0}
    return {
        HIERARCHY: {
            "generation_id": hierarchy_generation, **{field: hierarchy_generation for field in ("hierarchy_generation_id", "pinmap_generation_id", "model_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id")},
            "root_subcircuit": "TOP", "replayed_root_subcircuit": "TOP", "subcircuit_pins": pins, "replayed_subcircuit_pins": pins,
            "hierarchy_edges": edges, "replayed_hierarchy_edges": edges, "hierarchy_instance_paths": paths, "replayed_hierarchy_instance_paths": paths,
            "model_bindings": bindings, "replayed_model_bindings": bindings, "netlist_revision_sha256": "9" * 64, "replayed_netlist_revision_sha256": "9" * 64,
            "netlist_owner": "ltspice/netlist:hierarchy-v58", "replayed_netlist_owner": "ltspice/netlist:hierarchy-v58", "result_sha256": "a" * 64, "replayed_result_sha256": "a" * 64,
        },
        NOISE: {
            "generation_id": noise_generation, **{field: noise_generation for field in ("seed_generation_id", "run_generation_id", "spectrum_generation_id", "integration_generation_id", "bandwidth_generation_id", "owner_generation_id", "result_generation_id")},
            "random_seed": 5801, "replayed_random_seed": 5801, "run_id": "run:noise-v58", "replayed_run_id": "run:noise-v58",
            "frequency_hz": frequency, "replayed_frequency_hz": frequency, "noise_density_v_per_sqrt_hz": density, "replayed_noise_density_v_per_sqrt_hz": density,
            "integration_band_hz": band, "replayed_integration_band_hz": band, "integrated_noise_v_rms": math.sqrt(variance), "replayed_integrated_noise_v_rms": math.sqrt(variance),
            "run_owner": "ltspice/run:noise-v58", "replayed_run_owner": "ltspice/run:noise-v58", "result_sha256": "b" * 64, "replayed_result_sha256": "b" * 64,
        },
    }


def test_v58_positive_identity_is_accepted() -> None:
    assert validate_ltspice_v58_run(_run()) is True


def test_v58_frozen_source_counterfactuals_are_rejected() -> None:
    value = deepcopy(_run())
    value[HIERARCHY].update(replayed_hierarchy_edges=[{"parent": "TOP", "instance": "XLOOP", "child": "TOP", "pin_map": {}}], replayed_hierarchy_instance_paths=["TOP/XLOOP"], replayed_model_bindings={"stale": "stale"}, replayed_netlist_revision_sha256="f" * 64, replayed_netlist_owner="ltspice/netlist:stale")
    value[NOISE].update(replayed_random_seed=-1, replayed_run_id="run:stale", replayed_frequency_hz=[1.0], replayed_noise_density_v_per_sqrt_hz=[99.0], replayed_integration_band_hz={"lower_hz": 0.0, "upper_hz": 1.0}, replayed_integrated_noise_v_rms=99.0, replayed_run_owner="ltspice/run:stale")
    assert validate_ltspice_v58_run(value) is False


def test_v58_self_consistent_hierarchy_cycle_is_rejected() -> None:
    value = deepcopy(_run())
    edge = {"parent": "FILTER", "instance": "XLOOP", "child": "TOP", "pin_map": {"IN": "IN", "OUT": "OUT", "0": "0"}}
    value[HIERARCHY]["hierarchy_edges"].append(edge)
    value[HIERARCHY]["replayed_hierarchy_edges"] = deepcopy(value[HIERARCHY]["hierarchy_edges"])
    value[HIERARCHY]["hierarchy_instance_paths"].append("TOP/XAMP/XFILT/XLOOP")
    value[HIERARCHY]["replayed_hierarchy_instance_paths"] = deepcopy(value[HIERARCHY]["hierarchy_instance_paths"])
    assert validate_ltspice_v58_run(value) is False


def test_v58_self_consistent_bad_noise_integral_is_rejected() -> None:
    value = deepcopy(_run())
    value[NOISE]["integrated_noise_v_rms"] = value[NOISE]["replayed_integrated_noise_v_rms"] = 99.0
    assert validate_ltspice_v58_run(value) is False
