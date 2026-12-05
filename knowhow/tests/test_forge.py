import json
import math
import sqlite3

import pytest

from ltspice_knowhow import forge
from ltspice_knowhow._forge_helpers import (
    _extract_current,
    _extract_frequency,
    _extract_voltage_ratio,
    _operation_block_plan_for_topology,
    _validate_generation_contract_against_schema,
    _validate_operation_block_plan,
)


# Small author-made boost power stage used as a mutation fixture.
BOOST_FIXTURE = """* fixture boost stage
VIN vin 0 DC 12
BSS gate 0 V=if((time/10u-floor(time/10u))<0.5*min(time/1m,1),10,0)
L1 vin lsw 47u
RL1 lsw sw 50m
SMAIN sw 0 gate 0 SWX
D1 sw out DX
RCOUT out cout 20m
COUT cout 0 47u
RLOAD out 0 24
.model SWX SW(Ron=50m Roff=10Meg Vt=4 Vh=0.4)
.model DX D(Is=10n Rs=40m N=1.1)
.tran 0 5m 0 100n startup
.end
"""

BOOST_BLOCK_IDS = [
    block["id"] for block in _operation_block_plan_for_topology("boost_converter")
]


def _snubber_candidate():
    mutations = forge._boost_mutations(BOOST_FIXTURE, {
        "vout_target_v": 24.0, "iout_a": 1.0, "fsw_hz": 100e3,
        "inductor_h": 47e-6, "cout_f": 47e-6, "rload_ohm": 24.0,
    })
    snub = next(item for item in mutations if item["family"] == "boost_rc_snubber")
    delta = forge._mutation_block_delta(snub, BOOST_FIXTURE, snub["netlist"], BOOST_BLOCK_IDS)
    validation = forge._validate_mutation_block_delta_against_netlist(
        delta, snub["netlist"], BOOST_BLOCK_IDS,
    )
    plan = forge._mutation_raw_validation_plan(delta, validation)
    return snub, delta, validation, plan


def test_goal_text_extraction():
    assert _extract_voltage_ratio("12V to 18V boost", "") == (12.0, 18.0)
    assert _extract_current("", "load 2A", 1.0) == 2.0
    assert _extract_current("", "load 250mA", 1.0) == 0.25
    assert _extract_frequency("", "switching frequency 150kHz", 1.0) == 150e3
    assert _extract_frequency("1 kHz low-pass", "", 1.0) == 1e3


def test_suggest_topologies_carries_block_plans():
    result = forge.circuit_forge_suggest_topologies("24V to 5V buck converter", "")
    top = result["candidates"][0]
    assert top["topology"] == "buck_converter"
    assert _validate_operation_block_plan(top["operation_block_plan"])["ok"]
    assert top["generation_contract"]["requires_block_plan"] is True
    fallback = forge.circuit_forge_suggest_topologies("something unrelated", "")
    assert fallback["candidates"][0]["topology"] == "rc_lowpass"


def test_boost_seed_follows_volt_second_balance_and_contract():
    seed = forge.circuit_forge_seed_circuit("12V to 24V boost converter", "load 1A 100kHz", topology="boost")
    calc = seed["calculations"]
    assert seed["topology"] == "boost_converter"
    assert math.isclose(calc["duty"], 1.0 - 12.0 / (24.0 + calc["diode_drop_est_v"]), rel_tol=1e-9)
    assert math.isclose(calc["input_current_seed_a"], 1.0 / (1.0 - calc["duty"]), rel_tol=1e-9)
    assert seed["check"]["ok"], seed["check"]["warnings"]
    assert seed["asc"]["ok"]
    assert seed["generation_contract_validation"]["ok"], seed["generation_contract_validation"]
    refs = {row["name"] for row in seed["structured_schema"]["componentInstances"]}
    assert {"VIN", "BSS", "L1", "SMAIN", "D1", "COUT", "RLOAD"} <= refs


def test_generation_contract_rejects_unresolved_port_and_probe():
    seed = forge.circuit_forge_seed_circuit("1 kHz low-pass filter", "", topology="rc_lowpass")
    plan = json.loads(json.dumps(seed["operation_block_plan"]))
    plan[1]["validation_probes"].append("I(CGHOST)")
    plan[2]["required_ports"].append("nowhere")
    report = _validate_generation_contract_against_schema(plan, seed["structured_schema"])
    assert report["ok"] is False
    assert any("CGHOST" in warning for warning in report["warnings"])
    assert any("nowhere" in warning for warning in report["warnings"])


def test_topology_generation_contract_drill_passes():
    report = forge.circuit_run_topology_generation_contract_drill()
    assert report["ok"], report
    assert report["case_count"] == 3
    assert all(row["negative_artifact_contract"]["ok"] is False for row in report["results"])


def test_mutation_operator_catalog_filters_by_topology():
    full = json.loads(forge.circuit_mutation_operator_catalog())
    assert full["implemented_operator_count"] == 6
    buck = json.loads(forge.circuit_mutation_operator_catalog("buck"))
    assert {op["family"] for op in buck["operators"]} == {
        "buck_rc_snubber", "buck_output_feedforward_cap",
    }


def test_mutation_operator_contract_drill_passes(tmp_path):
    report = forge.circuit_run_mutation_operator_contract_drill(save_dir=str(tmp_path))
    assert report["ok"], report
    assert report["operator_count"] == 6
    assert "boost_post_lc_filter" in report["experimental_sweep_families"]
    assert json.loads(open(report["saved_path"], encoding="utf-8").read())["ok"] is True


def test_snubber_mutation_maps_to_switching_block():
    snub, delta, validation, plan = _snubber_candidate()
    assert delta["ok"]
    assert delta["target_block_id"] == "switching_energy_storage"
    assert delta["added_component_refs"] == ["CSNUB", "RSNUB"]
    assert delta["added_nodes"] == ["snub"]
    assert validation["ok"], validation
    assert plan["ok"]
    assert len(plan["measure_specs"]) == 3 * len(plan["required_traces"])
    assert any(d.startswith(".save ") and "I(RSNUB)" in d for d in plan["save_directives"])
    checked = forge._validate_mutation_raw_validation_plan_against_netlist(plan, delta, snub["netlist"])
    assert checked["ok"], checked


def test_block_delta_validation_rejects_ghost_probe():
    snub, delta, _, _ = _snubber_candidate()
    bad = json.loads(json.dumps(delta))
    bad["validation_probe_hints"].append("I(GHOST)")
    report = forge._validate_mutation_block_delta_against_netlist(bad, snub["netlist"], BOOST_BLOCK_IDS)
    assert report["ok"] is False
    assert any("GHOST" in warning for warning in report["warnings"])


def test_raw_plan_requires_tran_analysis():
    snub, delta, _, plan = _snubber_candidate()
    no_tran = "\n".join(line for line in snub["netlist"].splitlines() if not line.startswith(".tran"))
    report = forge._validate_mutation_raw_validation_plan_against_netlist(plan, delta, no_tran)
    assert report["ok"] is False
    assert any(".tran" in warning for warning in report["warnings"])


def test_post_lc_mutation_rewires_rectifier():
    mutations = forge._boost_mutations(BOOST_FIXTURE, {"inductor_h": 47e-6, "cout_f": 47e-6})
    post = next(item for item in mutations if item["family"] == "boost_post_lc_filter")
    assert "D1 sw preout DX" in post["netlist"]
    assert post["netlist"].rstrip().endswith(".end")
    delta = forge._mutation_block_delta(post, BOOST_FIXTURE, post["netlist"], BOOST_BLOCK_IDS)
    assert delta["rewired_component_refs"] == ["D1"]
    assert set(delta["impacted_block_ids"]) == {"output_filter_load", "rectification_transfer"}


def _log_for(plan, value_for):
    lines = []
    for spec in plan["measure_specs"]:
        value = value_for(spec["probe"], spec["metric"])
        if value is None:
            continue
        lines.append(f"{spec['id']}: {spec['metric'].upper()}({spec['probe'].lower()})={value:g} FROM 0 TO 0.005")
    return "\n".join(lines)


def test_measure_log_scoring_accepts_consistent_snubber():
    _, _, _, plan = _snubber_candidate()

    def values(probe, metric):
        base = 30.0 if probe.startswith("V(") else 0.2
        return {"max": 0.5 * base, "min": -0.5 * base, "pp": base}[metric]

    report = forge.circuit_evaluate_mutation_measure_log(plan, _log_for(plan, values))
    assert report["ok"], report
    assert report["mutation_measure_family_consistency"]["checks"][0]["ok"] is True


def test_measure_log_scoring_rejects_missing_inactive_and_mismatch():
    _, _, _, plan = _snubber_candidate()

    missing = forge.circuit_evaluate_mutation_measure_log(plan, "")
    assert missing["ok"] is False
    assert missing["mutation_measure_results"]["missing"]

    zero = forge.circuit_evaluate_mutation_measure_log(plan, _log_for(plan, lambda p, m: 0.0))
    assert zero["mutation_measure_results"]["ok"] is True
    assert zero["mutation_measure_activity"]["ok"] is False

    def mismatch(probe, metric):
        base = 30.0 if probe.startswith("V(") else (0.002 if probe == "I(RSNUB)" else 0.2)
        return {"max": 0.5 * base, "min": -0.5 * base, "pp": base}[metric]

    bad = forge.circuit_evaluate_mutation_measure_log(plan, _log_for(plan, mismatch))
    assert bad["mutation_measure_activity"]["ok"] is True
    assert bad["mutation_measure_family_consistency"]["ok"] is False


def test_sweep_plan_preserves_snubber_time_constant():
    snub, delta, validation, plan = _snubber_candidate()
    candidate = {
        "family": snub["family"],
        "mutation_calculations": snub["calculations"],
        "netlist": snub["netlist"],
        "mutation_raw_validation_plan": plan,
    }
    sweep = forge.circuit_mutation_sweep_plan(candidate, sweep_points=3)
    assert sweep["ok"] and sweep["point_count"] == 3
    taus = [
        point["calculations"]["snubber_r_ohm"] * point["calculations"]["snubber_c_f"]
        for point in sweep["points"]
    ]
    assert max(taus) / min(taus) < 1.0 + 1e-9
    for point in sweep["points"]:
        assert point["applied"] is True
        assert f"RSNUB sw snub {point['component_values']['RSNUB']}" in point["netlist"]
        assert ".meas TRAN" in point["netlist"]


def test_forge_topology_contract_drill_rejects_all_negative_variants():
    report = forge.circuit_forge_topology_contract_drill()
    assert report["ok"], report
    for key in (
        "invalid_probe_rejected",
        "missing_trace_rejected",
        "ghost_measure_rejected",
        "zero_measure_activity_rejected",
        "family_current_mismatch_rejected",
    ):
        assert report[key] is True, key
    assert report["family_consistency_rule_count"] >= 2


def test_prior_art_notes_penalize_matching_family():
    plain = json.loads(forge.circuit_forge_invention_candidates(topology="buck", goal="24V to 5V buck"))
    noted = json.loads(forge.circuit_forge_invention_candidates(
        topology="buck", goal="24V to 5V buck", prior_art_notes=["RC snubber on the switch node"],
    ))
    score = {item["family"]: item["novelty"]["score"] for item in plain["candidates"]}
    noted_score = {item["family"]: item["novelty"]["score"] for item in noted["candidates"]}
    assert noted_score["buck_rc_snubber"] < score["buck_rc_snubber"]
    assert noted_score["buck_output_feedforward_cap"] == score["buck_output_feedforward_cap"]


def test_static_pipeline_stops_before_measured_and_human_gates():
    result = json.loads(forge.circuit_run_static_invention_pipeline(topology="buck_converter", goal="24V to 5V buck"))
    assert result["pipeline_complete"] is False
    assert result["ready_for_human_review"] is False
    assert result["stages"]["static_gates"]["ok"] is True
    assert result["stages"]["operation_block_graph"]["ok"] is True
    for candidate in result["candidates"]:
        assert "netlist" not in candidate
        assert candidate["measured_gates"]["skipped"] is True
        assert candidate["human_review_gate"]["ok"] is False


def test_trial_history_reuses_scored_synthetic_log(tmp_path, monkeypatch):
    from hashlib import sha256

    snubber, _, _, plan = _snubber_candidate()
    netlist = snubber["netlist"]
    database = tmp_path / "trials.sqlite"
    history = forge.ForgeTrialHistory(database)
    conditions = {"solver": "synthetic-v1", "analysis": "tran", "seed": 3}
    params = {"r_snub": 10, "c_snub": 1e-9}
    evaluate = forge.circuit_evaluate_mutation_trial
    assert evaluate(history, netlist, params, conditions, plan) is None

    values = {"max": 0.25, "min": -0.25, "pp": 0.5}
    log = _log_for(plan, lambda probe, metric: values[metric])
    artifacts = {"log": "synthetic/log-01", "raw": "synthetic/raw-01"}
    first = evaluate(history, netlist, params, conditions, plan, log_text=log, artifacts=artifacts)
    assert first["circuit_sha256"] == sha256(netlist.encode("utf-8")).hexdigest()
    assert first["parameters"] == params
    assert first["conditions"]["run"] == conditions
    assert first["measurements"] == {
        spec["id"]: values[spec["metric"]] for spec in plan["measure_specs"]
    }
    assert first["verdict"]["ok"]
    assert first["verdict"] == forge.circuit_evaluate_mutation_measure_log(plan, log)
    assert first["artifacts"] == artifacts

    def unexpected_rescore(*args, **kwargs):
        raise AssertionError("cache hit rescored the log")

    monkeypatch.setattr(forge, "circuit_evaluate_mutation_measure_log", unexpected_rescore)
    reopened = forge.ForgeTrialHistory(database)
    assert evaluate(reopened, netlist, dict(reversed(list(params.items()))),
                    conditions, plan, log_text=log) == first
    assert evaluate(reopened, netlist + "\n", params, conditions, plan) is None
    assert evaluate(reopened, netlist, {**params, "r_snub": 20}, conditions, plan) is None
    assert evaluate(reopened, netlist, params, {**conditions, "seed": 4}, plan) is None
    assert evaluate(reopened, netlist, params, conditions, {**plan, "measure_specs": []}) is None


def test_trial_history_retains_first_passing_result_for_duplicate_keys(tmp_path):
    history = forge.ForgeTrialHistory(tmp_path / "trials.sqlite")
    condition = {"solver": "synthetic"}
    rejected = history.record(
        BOOST_FIXTURE, {}, condition, measurements={"vout": 0.0},
        verdict={"ok": False}, artifacts={"log": "rejected"},
    )
    duplicate = history.record(
        BOOST_FIXTURE, {}, condition, measurements={"vout": 24.0},
        verdict={"ok": True}, artifacts={"log": "accepted"},
    )
    assert not rejected["verdict"]["ok"]
    assert duplicate["verdict"]["ok"]
    later = history.record(
        BOOST_FIXTURE, {}, condition, measurements={"vout": 25.0},
        verdict={"ok": True}, artifacts={"log": "later"},
    )
    assert later == duplicate == history.lookup(BOOST_FIXTURE, {}, condition)


def test_trial_history_recovers_from_truncated_or_nonfinite_log(tmp_path):
    snubber, _, _, plan = _snubber_candidate()
    history = forge.ForgeTrialHistory(tmp_path / "trials.sqlite")
    key = (history, snubber["netlist"], {}, {"solver": "synthetic"}, plan)
    evaluate = forge.circuit_evaluate_mutation_trial
    invalid = _log_for(plan, lambda probe, metric: 1e308).replace("1e+308", "1e+999")
    failed = evaluate(*key, log_text=invalid)
    assert failed["verdict"]["ok"] is False
    assert failed["verdict"]["nonfinite_measurements"] is True
    assert failed["measurements"] and all(v is None for v in failed["measurements"].values())
    assert evaluate(*key) is None

    # A syntactically valid log with just the first measurement is incomplete.
    values = {"max": 0.25, "min": -0.25, "pp": 0.5}
    good_log = _log_for(plan, lambda probe, metric: values[metric])
    retry_key = (history, snubber["netlist"], {}, {"solver": "synthetic", "seed": 1}, plan)
    truncated = evaluate(*retry_key, log_text=good_log.splitlines()[0])
    assert not truncated["verdict"]["ok"]
    assert evaluate(*retry_key) is None
    for trial in (key, retry_key):
        passed = evaluate(*trial, log_text=good_log)
        assert passed["verdict"]["ok"]
        assert evaluate(*trial) == passed


def test_trial_history_rejects_unknown_database_schema(tmp_path):
    path = tmp_path / "trials.sqlite"
    forge.ForgeTrialHistory(path)
    connection = sqlite3.connect(path)
    try:
        assert connection.execute("PRAGMA user_version").fetchone() == (1,)
        connection.execute("PRAGMA user_version = 99")
    finally:
        connection.close()
    with pytest.raises(ValueError, match="schema version: 99"):
        forge.ForgeTrialHistory(path)


def test_trial_history_latest_failure_replaces_older_failure(tmp_path):
    from ltspice_knowhow.forge_history import ForgeTrialHistory

    history = ForgeTrialHistory(tmp_path / "trials.sqlite")
    key = ("* net\nR1 a 0 1\n.end\n", {"r": 1}, {"seed": 1})
    first = history.record(*key, measurements={"m": 1.0}, verdict={"ok": False, "why": "first"}, artifacts={})
    second = history.record(*key, measurements={"m": 2.0}, verdict={"ok": False, "why": "second"}, artifacts={})
    assert first["verdict"]["why"] == "first" and second["verdict"]["why"] == "second"
    passed = history.record(*key, measurements={"m": 3.0}, verdict={"ok": True}, artifacts={})
    later = history.record(*key, measurements={"m": 4.0}, verdict={"ok": False, "why": "late"}, artifacts={})
    assert passed["verdict"] == later["verdict"] == {"ok": True} and later["measurements"] == {"m": 3.0}
