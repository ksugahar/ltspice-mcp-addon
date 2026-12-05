from __future__ import annotations

import sys
import types

import pytest

from ltspice_knowhow import symbolic
from ltspice_knowhow.symbolic import clean_netlist_for_lcapy, symbolic_analysis


RC_NETLIST = "* rc\nV1 1 0 AC 1\nR1 1 2 1k\nC1 2 0 1u\n.ac dec 10 1 1Meg\n.end\n"


def test_clean_netlist_keeps_only_lcapy_elements():
    assert clean_netlist_for_lcapy(RC_NETLIST) == "V1 1 0 AC 1\nR1 1 2 1k\nC1 2 0 1u"
    assert clean_netlist_for_lcapy("* only a comment\n.op\nQ1 c b e npn") == ""


def test_unknown_analysis_type_is_rejected_without_lcapy():
    assert symbolic_analysis(RC_NETLIST, analysis_type="noise").startswith("ERROR: Unknown analysis_type")


def test_missing_lcapy_is_reported(monkeypatch):
    monkeypatch.setattr(symbolic, "_import_lcapy", lambda: None)
    assert symbolic.lcapy_available() is False
    assert symbolic_analysis(RC_NETLIST) == "ERROR: lcapy not installed. Install with: pip install lcapy"


class _FakeExpr:
    """Minimal stand-in for an Lcapy s-domain expression of 1/(1+s*tau)."""

    def __init__(self, tau):
        self.tau = tau

    def __call__(self, s):
        return 1.0 / (1.0 + s * self.tau)

    def __str__(self):
        return f"1/(1 + {self.tau}*s)"

    def poles(self):
        return {-1.0 / self.tau: 1}

    def zeros(self):
        return {}


class _FakeCircuit:
    def __init__(self, text):
        if "bad" in text:
            raise ValueError("parse failure")
        self.text = text

    def transfer(self, n1, n2, n3, n4):
        return _FakeExpr(1e-3)

    def impedance(self, n1, n2):
        return "1000 + 1/(1e-6*s)"

    def admittance(self, n1, n2):
        return "1e-6*s/(1 + 1e-3*s)"


@pytest.fixture
def fake_lcapy(monkeypatch):
    module = types.ModuleType("lcapy")
    module.Circuit = _FakeCircuit
    monkeypatch.setitem(sys.modules, "lcapy", module)
    return module


def test_transfer_report_with_fake_lcapy(fake_lcapy):
    assert symbolic.lcapy_available() is True
    report = symbolic_analysis(RC_NETLIST)
    assert "H(s) = 1/(1 + 0.001*s)" in report
    assert "**DC gain:** H(0) = 1.0" in report
    assert "**Poles (1):** [-1000.0]" in report
    rows = {line.split("|")[1].strip(): line for line in report.splitlines()
            if line.startswith("|") and "Frequency" not in line and "---" not in line}
    assert len(rows) == 7
    # 1/(1 + j*2*pi*1000*1e-3): |H| = -16.07 dB, phase = -81.0 deg.
    assert "-16.07" in rows["1e+03"] and "-81.0" in rows["1e+03"]


def test_impedance_admittance_and_parse_error_with_fake_lcapy(fake_lcapy):
    assert "Z(s) = 1000 + 1/(1e-6*s)" in symbolic_analysis(RC_NETLIST, analysis_type="impedance")
    assert "Y(s) = 1e-6*s/(1 + 1e-3*s)" in symbolic_analysis(RC_NETLIST, analysis_type="admittance")
    assert symbolic_analysis("Rbad 1 0 1").startswith("ERROR: Lcapy failed to parse netlist")
    assert symbolic_analysis("* nothing\n.end") == "ERROR: No passive components found for symbolic analysis"


def test_real_lcapy_transfer_if_installed():
    pytest.importorskip("lcapy")
    report = symbolic_analysis(RC_NETLIST)
    assert "Transfer Function" in report
