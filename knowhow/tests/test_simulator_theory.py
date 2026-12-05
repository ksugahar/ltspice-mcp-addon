from __future__ import annotations

import json
import math

import numpy as np
import pytest

from ltspice_knowhow.simulator_theory import (
    SECTION_ORDER,
    mna_micro_demo,
    mna_micro_demo_json,
    simulator_principles,
    simulator_theory,
    stamp_resistor,
    stamp_voltage_source,
)


def test_principles_overview_contains_every_section():
    text = simulator_principles()
    for heading in ("Processing Flow", "Modified Nodal Analysis", "DC Operating Point",
                    "Transient Analysis", "AC Small-Signal Analysis", "Core Stamps",
                    "Nonlinear Companions", "Python/MATLAB Implementation Level"):
        assert f"## {heading}" in text
    assert simulator_principles("all") == text


@pytest.mark.parametrize("alias,heading", [
    ("newton", "## DC Operating Point"),
    ("trapezoidal", "## Transient Analysis"),
    ("diode", "## Nonlinear Companions"),
    ("Modified-Nodal", "## Modified Nodal Analysis"),
])
def test_principles_aliases(alias, heading):
    text = simulator_principles(alias)
    assert heading in text
    assert text.count("\n## ") == 1


def test_principles_unknown_topic_lists_valid_topics():
    text = simulator_principles("magic")
    assert text.startswith("Unknown topic 'magic'")
    for name in SECTION_ORDER:
        assert name in text


def test_theory_doc_sections():
    text = simulator_theory()
    for number in range(1, 8):
        assert f"## {number}." in text
    assert "| VCCS G" in text


def test_stamps_build_divider_matrix():
    a = np.zeros((3, 3))
    z = np.zeros(3)
    stamp_resistor(a, 0, 1, 1e3)
    stamp_resistor(a, 1, None, 1e3)
    stamp_voltage_source(a, z, 0, None, 2, 5.0)
    assert np.allclose(a, [[1e-3, -1e-3, 1.0], [-1e-3, 2e-3, 0.0], [1.0, 0.0, 0.0]])
    assert np.allclose(z, [0.0, 0.0, 5.0])


def test_dc_divider_demo():
    case = mna_micro_demo("dc_divider")["cases"]["dc_divider"]
    assert case["solution"]["V(out)"] == pytest.approx(2.5)
    assert case["solution"]["V(in)"] == pytest.approx(5.0)
    # MNA sign convention: source current flows into the + node from the branch.
    assert case["solution"]["I(V1)"] == pytest.approx(-2.5e-3)


def test_rc_backward_euler_demo_tracks_exact_solution():
    case = mna_micro_demo("rc_be")["cases"]["rc_be"]
    assert case["parameters"]["tau_s"] == pytest.approx(1e-3)
    assert abs(case["final"]["error_v"]) < 5e-3
    first = case["samples"][0]
    # One BE step of h/tau = 0.05 gives 0.05/1.05.
    assert first["vout_be"] == pytest.approx(0.05 / 1.05, abs=1e-9)


def test_diode_newton_demo_converges_to_kcl_solution():
    case = mna_micro_demo("newton")["cases"]["newton"]
    params = case["parameters"]
    vd = case["solution"]["Vd_v"]
    diode_current = params["Is_a"] * (math.exp(vd / params["Vt_v"]) - 1.0)
    resistor_current = (params["Vs_v"] - vd) / params["R_ohm"]
    assert diode_current == pytest.approx(resistor_current, rel=1e-6)
    assert case["solution"]["iterations"] < 30
    assert 0.4 < vd < 0.7


def test_all_and_unknown_demo_cases():
    result = mna_micro_demo()
    assert result["ok"] is True
    assert set(result["cases"]) == {"dc_divider", "rc_backward_euler", "diode_newton"}
    bad = json.loads(mna_micro_demo_json("nope"))
    assert bad["ok"] is False
    assert "dc_divider" in bad["valid_cases"]
