"""Waveform-shape checks driven by small analytic waveforms.

Each waveform is built here from the ideal circuit equations (diode
exponential law, tanh steering of a differential pair, charge sharing in a
pump), independently of the checker under test.
"""

from __future__ import annotations

import json
import struct

import pytest

np = pytest.importorskip("numpy")

from ltspice_knowhow.operation_reading import circuit_check_operation_waveform_shape
from ltspice_knowhow.operation_waveforms import (
    _parse_raw_header,
    check_operation_waveform_shape,
    circuit_run_raw_waveform_shape_drill,
    circuit_run_waveform_shape_drill,
    raw_waveform_shape_drill_cases,
)


CASES = {case["name"]: case for case in raw_waveform_shape_drill_cases()}


def _payload(t, traces):
    return json.dumps({"time": t.tolist(), "traces": {k: np.asarray(v).tolist() for k, v in traces.items()}})


def _check(case_name, t, traces):
    case = CASES[case_name]
    netlist = case.get("check_netlist", case["netlist"])
    return json.loads(circuit_check_operation_waveform_shape(netlist, _payload(t, traces)))


# ---------------------------------------------------------------- waveforms


def _half_wave_rectifier(rectify=True):
    t = np.linspace(0.0, 0.1, 20001)
    dt = t[1] - t[0]
    vin = 10.0 * np.sin(2 * np.pi * 60.0 * t)
    cap, load, drop = 100e-6, 1e3, 0.7
    vout = np.zeros_like(t)
    for i in range(1, t.size):
        vout[i] = max(vout[i - 1] * (1 - dt / (load * cap)), vin[i] - drop)
    if not rectify:
        vout = vin.copy()
    ic = cap * np.gradient(vout, t)
    ir = vout / load
    return t, {"V(in)": vin, "V(out)": vout, "I(D1)": np.clip(ic + ir, 0, None), "I(C1)": ic, "I(RLOAD)": ir}


def _voltage_doubler(pump_works=True):
    t = np.linspace(0.0, 0.05, 50001)
    dt = t[1] - t[0]
    vin = 5.0 * np.sin(2 * np.pi * 1e3 * t)
    cfly, cout, load, drop = 10e-6, 47e-6, 1e4, 0.6
    vcf, vo, pump = (np.zeros_like(t) for _ in range(3))
    for i in range(1, t.size):
        vc = vcf[i - 1] if pump_works else 0.0
        out = vo[i - 1] * (1 - dt / (load * cout))
        p = vin[i] + vc
        if pump_works and p < -drop:
            vc, p = -drop - vin[i], -drop
        if p - drop > out:
            out = (cfly * (vin[i] + vc) + cout * out - cfly * drop) / (cfly + cout)
            p, vc = out + drop, out + drop - vin[i]
        vcf[i], vo[i], pump[i] = vc, out, p
    ico = cout * np.gradient(vo, t)
    ir = vo / load
    idch = np.clip(ico + ir, 0, None)
    icf = cfly * np.gradient(vcf, t)
    return t, {
        "V(ac)": vin, "V(pump)": pump, "V(out)": vo,
        "I(DCHG)": idch, "I(DCLAMP)": np.clip(icf - idch, 0, None),
        "I(COUT)": ico, "I(RLOAD)": ir, "I(CFLY)": icf,
    }


def _diode_clamper(clamp=True):
    t = np.linspace(0.0, 0.03, 30001)
    dt = t[1] - t[0]
    vin = 2.0 * (1 + 0.3 * t) * np.sin(2 * np.pi * 1e3 * t)
    cap, load, i_sat, n_vt = 100e-9, 1e5, 1e-14, 0.02585
    vo = np.zeros_like(t)
    for i in range(1, t.size):
        v_cap_prev, out = vin[i - 1] - vo[i - 1], vo[i - 1]
        for _ in range(50):  # implicit Euler with an exponential clamp diode
            e = np.exp(min(-out / n_vt, 80.0))
            f = cap * ((vin[i] - out) - v_cap_prev) / dt + i_sat * (e - 1) - out / load
            out -= f / (-cap / dt - i_sat * e / n_vt - 1 / load)
        vo[i] = out
    if not clamp:
        vo = vin.copy()
    idl = i_sat * (np.exp(np.minimum(-vo / n_vt, 80.0)) - 1)
    return t, {"V(in)": vin, "V(out)": vo, "I(C1)": cap * np.gradient(vin - vo, t), "I(DCL)": idl, "I(RLOAD)": vo / load}


def _bjt_differential_pair(steer=True):
    t = np.linspace(0.0, 4e-3, 4001)
    vinp = 2e-3 * np.sin(2 * np.pi * 1e3 * t)
    vinn = -vinp
    vt, tail, beta = 0.02585, 1e-3, 150.0
    ie1 = tail / 2 * (1 + np.tanh((vinp - vinn) / (2 * vt)))
    if not steer:
        ie1 = tail / 2 * (1 + 0.0 * t)
    ie2 = tail - ie1
    ic1, ic2 = ie1 * beta / (beta + 1), ie2 * beta / (beta + 1)
    vemit = -vt * np.log(tail / 2 / 1e-15) + 0.0 * t
    return t, {
        "V(inp)": vinp, "V(inn)": vinn, "V(outp)": 12 - 1e4 * ic1, "V(outn)": 12 - 1e4 * ic2,
        "V(emit)": vemit, "V(vcc)": 12 + 0 * t, "V(vee)": -12 + 0 * t,
        "Ic(Q1)": ic1, "Ic(Q2)": ic2, "Ie(Q1)": -ie1, "Ie(Q2)": -ie2,
        "Ib(Q1)": ic1 / beta, "Ib(Q2)": ic2 / beta, "I(ITAIL)": tail + 0 * t,
    }


def _inverting_amp(gain=-2.0):
    t = np.linspace(0.0, 4e-3, 2001)
    vin = 0.1 * np.sin(2 * np.pi * 1e3 * t)
    vout = gain * vin
    return t, {"V(in)": vin, "V(out)": vout, "V(nfb)": -vout / 1e5}


INVERTING_AMP_LOG = "\n".join([
    "in_pp: PP(v(in))=0.2 FROM 0.001 TO 0.004",
    "out_pp: PP(v(out))=0.4 FROM 0.001 TO 0.004",
    "in_pos: v(in)=0.1 at 0.00125",
    "out_at_in_pos: v(out)=-0.2 at 0.00125",
    "nfb_abs_max: MAX(abs(v(nfb)))=2e-06 FROM 0.001 TO 0.004",
    "nfb_pp: PP(v(nfb))=4e-06 FROM 0.001 TO 0.004",
    "sum_kcl_abs_avg: AVG(abs((v(in)-v(nfb))/10k+(v(out)-v(nfb))/20k))=1e-12 FROM 0.001 TO 0.004",
])


# -------------------------------------------------------------------- tests


@pytest.mark.parametrize("case_name,builder,topology,check_name", [
    ("raw_rectifier_charge_discharge", _half_wave_rectifier, "diode_rectifier", "rectifier_charge_discharge"),
    ("raw_diode_capacitor_voltage_doubler", _voltage_doubler, "diode_capacitor_voltage_doubler", "voltage_doubler_shape"),
    ("raw_diode_clamper_dc_restorer", _diode_clamper, "diode_clamper_dc_restorer", "diode_clamper_shape"),
    ("raw_bjt_differential_pair_steering", _bjt_differential_pair, "bjt_differential_pair", None),
])
def test_family_shape_check_accepts_physics_and_rejects_broken_waveform(case_name, builder, topology, check_name):
    report = _check(case_name, *builder())
    assert report["recognized_topology"] == topology
    assert report["ok"], report["failed_checks"]
    if check_name:
        assert check_name in {check["name"] for check in report["checks"]}
    broken = _check(case_name, *builder(False))
    assert not broken["ok"] and broken["failed_checks"]


def test_inverting_amp_phase_and_closed_loop_gain():
    netlist = CASES["raw_inverting_amp_phase"]["netlist"]
    good = json.loads(check_operation_waveform_shape(netlist, waveform_json=_payload(*_inverting_amp())))
    assert good["recognized_topology"] == "inverting_amp"
    assert good["ok"], good["failed_checks"]
    assert {"closed_loop_gain"} <= {check["name"] for check in good["checks"]}
    wrong = json.loads(check_operation_waveform_shape(netlist, waveform_json=_payload(*_inverting_amp(gain=2.0))))
    assert not wrong["ok"]


def test_rc_dispatch_keeps_ac_path_and_adds_step_response():
    netlist = "* rc\nV1 in 0 PULSE(0 1 0)\nR1 in out 10k\nC1 out 0 80n\n.tran 0 5m\n.end\n"
    t = np.linspace(0.0, 5e-3, 600)
    step = _payload(t, {"V(in)": np.ones_like(t), "V(out)": 1 - np.exp(-t / 8e-4)})
    report = json.loads(circuit_check_operation_waveform_shape(netlist, step))
    assert report["ok"] and report["recognized_topology"] == "rc_lowpass"
    freq = np.logspace(1, 5, 40)
    mag = 1 / np.abs(1 + 1j * freq / 200.0)
    ac = json.dumps({"frequency": freq.tolist(), "traces": {"V(out)": mag.tolist()}})
    ac_report = json.loads(circuit_check_operation_waveform_shape(netlist, ac))
    assert ac_report["checks"][0]["name"] == "lowpass_or_compensation_rolloff" and ac_report["ok"]


def test_missing_waveform_is_a_failed_check():
    report = json.loads(circuit_check_operation_waveform_shape(CASES["raw_inverting_amp_phase"]["netlist"], ""))
    assert not report["ok"] and report["failed_checks"][0]["name"] == "waveform_data"


def test_synthetic_drill_runs_offline_and_saves(tmp_path):
    report = json.loads(circuit_run_waveform_shape_drill(max_cases=100, save_dir=str(tmp_path)))
    assert report["ok"], [row for row in report["results"] if not row["ok"]]
    assert report["case_count"] == report["available_case_count"] >= 8
    names = {row["name"] for row in report["results"]}
    assert {"boost_switch_and_inductor_shape", "common_source_wrong_noninverting_waveform"} <= names
    assert list(tmp_path.glob("waveform_shape_drill_*.json"))


def test_raw_drill_without_results_lists_netlists():
    report = json.loads(circuit_run_raw_waveform_shape_drill(max_cases=3))
    assert report["evaluated"] == 0 and report["not_run"] == 3 and not report["ok"]
    assert all(row["status"] == "not_run" and ".end" in row["netlist"] for row in report["results"])
    assert len(CASES) == report["available_case_count"] > 100


def _drill_index(name):
    return [case["name"] for case in raw_waveform_shape_drill_cases()].index(name)


def test_raw_drill_with_supplied_arrays_and_log():
    name = "raw_inverting_amp_phase"
    common = {"max_cases": 1, "start_index": _drill_index(name)}
    waveforms = json.dumps({name: json.loads(_payload(*_inverting_amp()))})
    report = json.loads(circuit_run_raw_waveform_shape_drill(
        waveforms_json=waveforms, logs_json=json.dumps({name: INVERTING_AMP_LOG}), **common))
    row = report["results"][0]
    assert report["ok"] and row["status"] == "evaluated", row
    assert len(row["measure_checks"]) == 7 and len(row["measure_ratio_checks"]) == 2
    no_log = json.loads(circuit_run_raw_waveform_shape_drill(waveforms_json=waveforms, **common))
    assert not no_log["ok"] and no_log["results"][0]["failed_measure_checks"]


def _write_binary_raw(path, t, traces):
    names = list(traces)
    header = [
        "Title: * synthetic", "Date: none", "Plotname: Transient Analysis", "Flags: real forward",
        f"No. Variables: {len(names) + 1}", f"No. Points: {t.size}", "Offset: 0.0", "Command: synthetic",
        "Variables:", "\t0\ttime\ttime",
    ]
    header += [f"\t{i}\t{n}\t{'voltage' if n.startswith('V(') else 'device_current'}" for i, n in enumerate(names, 1)]
    header.append("Binary:\n")
    payload = bytearray("\n".join(header).encode("utf-16-le"))
    for k in range(t.size):
        payload += struct.pack("<d", float(t[k]))
        payload += struct.pack(f"<{len(names)}f", *(float(traces[n][k]) for n in names))
    path.write_bytes(bytes(payload))


def test_raw_drill_reads_binary_raw_and_log_files(tmp_path):
    name = "raw_inverting_amp_phase"
    t, traces = _inverting_amp()
    _write_binary_raw(tmp_path / f"{name}.raw", t, traces)
    (tmp_path / f"{name}.log").write_bytes(INVERTING_AMP_LOG.encode("utf-16-le"))
    props, variables, encoding, binary = _parse_raw_header((tmp_path / f"{name}.raw").read_bytes())
    assert encoding == "utf-16-le" and props["No. Points"] == str(t.size)
    assert [v["name"] for v in variables] == ["time", *traces] and len(binary) == t.size * (8 + 4 * len(traces))
    report = json.loads(circuit_run_raw_waveform_shape_drill(
        max_cases=1, start_index=_drill_index(name), raw_dir=str(tmp_path), save_dir=str(tmp_path / "out")))
    row = report["results"][0]
    assert report["ok"] and row["waveform_source"].endswith(".raw"), row
    assert list((tmp_path / "out").glob("raw_waveform_shape_drill_*.json"))


# ------------------------------------------------- evidence (review 2026-11-29)


def _write_raw_with(path, t, traces, *, flags="real forward", points=None, drop_bytes=0):
    _write_binary_raw(path, t, traces)
    data = path.read_bytes()
    data = data.replace("Flags: real forward".encode("utf-16-le"), f"Flags: {flags}".encode("utf-16-le"))
    if points is not None:
        data = data.replace(f"No. Points: {t.size}".encode("utf-16-le"), f"No. Points: {points}".encode("utf-16-le"))
    path.write_bytes(data[:len(data) - drop_bytes] if drop_bytes else data)


@pytest.mark.parametrize("kwargs, message", [
    ({"drop_bytes": 32}, "raw payload is"),
    ({"points": 10}, "raw payload is"),
    ({"flags": "real forward fastaccess"}, "unsupported raw flags: fastaccess"),
])
def test_raw_reader_rejects_header_payload_mismatch(tmp_path, kwargs, message):
    t, traces = _inverting_amp()
    path = tmp_path / "bad.raw"
    _write_raw_with(path, t, traces, **kwargs)
    report = json.loads(check_operation_waveform_shape(CASES["raw_inverting_amp_phase"]["netlist"], raw_file=str(path)))
    assert not report["ok"] and report["verdict"] == "invalid_evidence"
    assert message in report["error"], report["error"]


def test_raw_reader_accepts_exact_payload(tmp_path):
    t, traces = _inverting_amp()
    path = tmp_path / "good.raw"
    _write_raw_with(path, t, traces)
    report = json.loads(check_operation_waveform_shape(CASES["raw_inverting_amp_phase"]["netlist"], raw_file=str(path)))
    assert report["ok"] and report["verdict"] == "passed", report["failed_checks"]


def test_unrecognized_topology_is_unchecked_not_passed():
    netlist = "V1 a 0 1\nR1 a 0 1k\n.tran 1m\n.end\n"
    t = np.linspace(0.0, 1e-3, 50)
    report = json.loads(circuit_check_operation_waveform_shape(netlist, _payload(t, {"V(random)": np.sin(t)})))
    assert report["recognized_topology"] == "unclassified"
    assert not report["ok"] and report["verdict"] == "unchecked"


def _negative_raw_case():
    return next(case for case in raw_waveform_shape_drill_cases()
                if not case.get("expected_ok", True) and case.get("measure_gates"))


def test_negative_control_needs_readable_evidence(tmp_path):
    case = _negative_raw_case()
    t, traces = _inverting_amp()
    _write_raw_with(tmp_path / f"{case['name']}.raw", t, traces, drop_bytes=32)
    report = json.loads(circuit_run_raw_waveform_shape_drill(
        max_cases=1, start_index=_drill_index(case["name"]), raw_dir=str(tmp_path)))
    row = report["results"][0]
    assert row["expected_ok"] is False and row["actual_ok"] is False
    assert row["status"] == "invalid_evidence" and not row["ok"] and not report["ok"]
    assert report["invalid_evidence"] == 1 and report["evaluated"] == 0


def test_negative_control_with_missing_measures_is_invalid():
    case = _negative_raw_case()
    waveforms = json.dumps({case["name"]: json.loads(_payload(*_inverting_amp()))})
    report = json.loads(circuit_run_raw_waveform_shape_drill(
        max_cases=1, start_index=_drill_index(case["name"]), waveforms_json=waveforms))
    row = report["results"][0]
    assert row["status"] in {"invalid_evidence", "unchecked"} and not row["ok"], row["status"]


def test_clamper_timing_wraps_by_period():
    from ltspice_knowhow.operation_waveforms import _wrapped_period_fraction

    assert _wrapped_period_fraction(0.95e-3, 1e-3) == pytest.approx(0.05)
    assert _wrapped_period_fraction(3.02e-3, 1e-3) == pytest.approx(0.02)
    assert _wrapped_period_fraction(0.5e-3, 1e-3) == pytest.approx(0.5)
