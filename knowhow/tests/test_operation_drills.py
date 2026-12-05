import json

import pytest

from ltspice_knowhow import operation_drills as drills
from ltspice_knowhow._operation_drill_cases import operation_block_drill_cases, operation_drill_cases


def _run(func, **kwargs):
    return json.loads(func(**kwargs))


def test_operation_reading_drill_full_core_table():
    total = len(operation_drill_cases("core"))
    report = _run(drills.circuit_run_operation_reading_drill, max_cases=total)
    assert report["case_count"] == total >= 100
    assert report["failed"] == 0, [row for row in report["results"] if not row["ok"]]
    assert report["asc_cir_pair_checks"], "expected at least one ASC/CIR pair"
    assert all(row["ok"] for row in report["asc_cir_pair_checks"])
    assert report["ok"] is True
    assert "saved_path" not in report


def test_operation_reading_drill_window_and_unknown_set():
    report = _run(drills.circuit_run_operation_reading_drill, start_index=3, max_cases=2)
    assert (report["start_index"], report["end_index"], report["case_count"]) == (3, 5, 2)
    with pytest.raises(ValueError):
        drills.circuit_run_operation_reading_drill(problem_set="nope")


def test_operation_block_drill_full_table():
    total = len(operation_block_drill_cases())
    report = _run(drills.circuit_run_operation_block_drill, max_cases=total)
    assert report["case_count"] == total >= 40
    assert report["failed"] == 0, [row["name"] for row in report["results"] if not row["ok"]]
    assert report["block_probe_coverage_checks"]
    assert all(row["ok"] for row in report["asc_cir_pair_checks"])
    assert all(row["ok"] for row in report["block_probe_coverage_checks"])
    assert report["ok"] is True


@pytest.mark.parametrize("func, count", [
    (drills.circuit_run_operation_block_known_family_drill, 5),
    (drills.circuit_run_operation_block_interaction_drill, 3),
    (drills.circuit_run_operation_invention_triage_drill, 7),
    (drills.circuit_run_operation_prior_art_summary_drill, 3),
    (drills.circuit_run_operation_raw_validation_summary_drill, 4),
])
def test_static_drills_pass(func, count):
    report = _run(func, max_cases=99)
    assert report["case_count"] == count
    assert report["ok"] is True, [row for row in report["results"] if not row["ok"]]


def test_save_dir_writes_report(tmp_path):
    report = _run(drills.circuit_run_operation_prior_art_summary_drill, save_dir=str(tmp_path / "out"))
    saved = json.loads(open(report["saved_path"], encoding="utf-8").read())
    assert saved["ok"] is True and saved["case_count"] == 3


def test_drill_family_catalog_matches_cases_to_themselves():
    case = {c["name"]: c for c in operation_block_drill_cases()}["blocks_zener_shunt_regulator"]
    result = _run(drills.circuit_compare_operation_blocks_to_drill_families, netlist=case["netlist"],
                  assumed_output_node=case.get("assumed_output_node", ""), top_k=3)
    assert result["catalog"] == "operation_block_drill_cases"
    assert result["best_match"]["name"] == "blocks_zener_shunt_regulator"
    assert result["verdict"] == "exact_known_family"
    assert len(result["top_matches"]) == 3


VARIED_CLAMP = "\n".join([
    "* independently varied candidate: different values and node names",
    "IBIAS hold 0 DC 250u",
    "CHOLD hold 0 470n",
    "DCL hold ref D",
    "VREF ref 0 DC 1.2",
    "RBLEED hold 0 220k",
    ".model D D(Is=1e-14)",
    ".tran 0 2m",
    ".end",
])


def test_triage_gates_follow_supplied_evidence_in_order():
    traces = "V(hold), V(ref), I(CHOLD), I(DCL)"
    raw = {
        "ok": True, "source": "caller", "artifacts": ["a.raw"],
        "trace_names": ["V(hold)", "V(ref)", "I(CHOLD)", "I(DCL)"],
        "checks": [{"name": "clamp interval", "ok": True}],
    }

    def decide(**kwargs):
        return _run(drills.circuit_triage_operation_invention_candidate, netlist=VARIED_CLAMP,
                    assumed_output_node="hold", **kwargs)

    first = decide()
    assert first["known_family_gate"]["verdict"] == "structurally_unmatched_candidate"
    assert first["decision"] == "candidate_needs_block_probe_coverage"
    assert decide(available_traces=traces)["decision"] == "candidate_needs_raw_validation"
    failed_raw = dict(raw, ok=False)
    assert decide(available_traces=traces, raw_validation_summary=json.dumps(failed_raw))["decision"] \
        == "candidate_failed_raw_validation"
    assert decide(available_traces=traces, raw_validation_summary=json.dumps(raw),
                  prior_art_summary="I looked, nothing")["decision"] == "candidate_needs_structured_prior_art_summary"


def test_prior_art_validator_rejects_missing_feature_and_unreviewed():
    summary = drills._synthetic_prior_art_summary()
    missing_feature = _run(drills.circuit_validate_operation_prior_art_summary,
                           prior_art_summary=json.dumps(summary), required_features="current source, hysteresis")
    assert missing_feature["status"] == "invalid_contract"
    assert any("hysteresis" in w for w in missing_feature["warnings"])
    unreviewed = _run(drills.circuit_validate_operation_prior_art_summary,
                      prior_art_summary=json.dumps(dict(summary, reviewed=False)))
    assert unreviewed["ok"] is False and "reviewed=true" in unreviewed["missing_fields"]
    same_mode = _run(drills.circuit_validate_operation_prior_art_summary,
                     prior_art_summary=json.dumps(dict(summary, same_operating_mode_found=True)))
    assert same_mode["status"] == "blocking_prior_art_found"


def test_raw_validator_trace_case_and_passed_alias():
    summary = {"passed": True, "source": "x", "artifacts": ["r"], "traces": ["v(out)"], "checks": ["ok"]}
    result = _run(drills.circuit_validate_operation_raw_validation_summary,
                  raw_validation_summary=json.dumps(summary), required_traces="V(OUT)")
    assert result["status"] == "passed" and result["contract_ok"] is True
    missing = _run(drills.circuit_validate_operation_raw_validation_summary,
                   raw_validation_summary=json.dumps(summary), required_traces="V(OUT); I(L1)")
    assert missing["status"] == "invalid_contract" and missing["missing_required_traces"] == ["I(L1)"]
    bad_measure = dict(summary, measure_checks=[{"value": 1}])
    assert _run(drills.circuit_validate_operation_raw_validation_summary,
                raw_validation_summary=json.dumps(bad_measure))["status"] == "invalid_contract"


def test_reference_node_interaction_filter():
    assert drills._interaction_mentions_reference_node("A couples to B through node(s) 0.")
    assert drills._interaction_mentions_reference_node("A couples to B through node(s) out, GND.")
    assert not drills._interaction_mentions_reference_node("A couples to B through node(s) out10.")
