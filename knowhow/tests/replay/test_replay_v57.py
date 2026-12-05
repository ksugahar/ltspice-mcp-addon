from copy import deepcopy
import random

from ltspice_knowhow.replay.ltspice_v57_review import MONTE_CARLO, PARAMETER, validate_ltspice_v57_run


PROMOTED_CASE_IDS = {
    "v57_source_tool_parameter_expression_dependency_order_unit_cycle_netlist_owner_mismatch",
    "v57_source_tool_montecarlo_seed_distribution_sample_measurement_run_owner_mismatch",
}


def _run() -> dict[str, object]:
    parameter_generation = "parameter-source-v57"
    monte_generation = "monte-source-v57"
    definitions = [
        {"name": "VIN", "expression": "5", "dependencies": [], "unit": "V", "value": 5.0},
        {"name": "RLOAD", "expression": "10", "dependencies": [], "unit": "ohm", "value": 10.0},
        {"name": "ILOAD", "expression": "VIN/RLOAD", "dependencies": ["VIN", "RLOAD"], "unit": "A", "value": 0.5},
    ]
    order = ["VIN", "RLOAD", "ILOAD"]
    seed = 5757
    sample_index = 3
    rng = random.Random(seed)
    sample = [rng.gauss(100.0, 5.0) for _ in range(sample_index + 1)][-1]
    distribution = {"name": "normal", "mean": 100.0, "stddev": 5.0, "unit": "ohm"}
    return {
        PARAMETER: {
            "generation_id": parameter_generation, **{field: parameter_generation for field in ("expression_generation_id", "dependency_generation_id", "order_generation_id", "unit_generation_id", "cycle_generation_id", "netlist_generation_id", "owner_generation_id", "result_generation_id")},
            "parameter_definitions": definitions, "replayed_parameter_definitions": definitions, "evaluation_order": order, "replayed_evaluation_order": order,
            "cycle_detected": False, "replayed_cycle_detected": False, "netlist_revision_sha256": "3" * 64, "replayed_netlist_revision_sha256": "3" * 64,
            "netlist_owner": "ltspice/netlist:parameter-v57", "replayed_netlist_owner": "ltspice/netlist:parameter-v57", "result_sha256": "4" * 64, "replayed_result_sha256": "4" * 64,
        },
        MONTE_CARLO: {
            "generation_id": monte_generation, **{field: monte_generation for field in ("seed_generation_id", "distribution_generation_id", "sample_generation_id", "measurement_generation_id", "run_generation_id", "owner_generation_id", "result_generation_id")},
            "random_seed": seed, "replayed_random_seed": seed, "distribution": distribution, "replayed_distribution": distribution,
            "sample_index": sample_index, "replayed_sample_index": sample_index, "sampled_parameter_value": sample, "replayed_sampled_parameter_value": sample,
            "measurement_name": "vout", "replayed_measurement_name": "vout", "measurement_value": 5.0 * sample / (sample + 50.0), "replayed_measurement_value": 5.0 * sample / (sample + 50.0),
            "measurement_unit": "V", "replayed_measurement_unit": "V", "run_id": "run:monte-v57", "replayed_run_id": "run:monte-v57",
            "run_owner": "ltspice/run:monte-v57", "replayed_run_owner": "ltspice/run:monte-v57", "result_sha256": "5" * 64, "replayed_result_sha256": "5" * 64,
        },
    }


def test_v57_positive_identity_is_accepted() -> None:
    assert validate_ltspice_v57_run(_run()) is True


def test_v57_frozen_source_counterfactuals_are_rejected() -> None:
    value = deepcopy(_run())
    value[PARAMETER].update({"replayed_evaluation_order": ["ILOAD", "VIN"], "replayed_netlist_owner": "ltspice/netlist:stale"})
    value[MONTE_CARLO].update({"replayed_random_seed": -1, "replayed_run_owner": "ltspice/run:stale"})
    assert validate_ltspice_v57_run(value) is False


def test_v57_self_consistent_bad_dependency_order_is_rejected() -> None:
    value = deepcopy(_run())
    value[PARAMETER]["evaluation_order"] = value[PARAMETER]["replayed_evaluation_order"] = ["ILOAD", "VIN", "RLOAD"]
    assert validate_ltspice_v57_run(value) is False


def test_v57_self_consistent_bad_monte_carlo_sample_is_rejected() -> None:
    value = deepcopy(_run())
    value[MONTE_CARLO]["sampled_parameter_value"] = value[MONTE_CARLO]["replayed_sampled_parameter_value"] = -1.0
    assert validate_ltspice_v57_run(value) is False
