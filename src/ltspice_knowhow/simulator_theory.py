"""SPICE-class circuit-simulator theory notes and tiny executable MNA demos.

The text here is an independent engineering summary of how SPICE-class
simulators (LTspice, ngspice, SPICE3F5 and similar) work internally: modified
nodal analysis, Newton-Raphson DC solution, implicit transient integration,
small-signal AC analysis, element stamps and nonlinear companion models.  It
is meant to help reason about why a netlist behaves the way it does inside
LTspice and where parser or MNA bugs hide.

The micro demos solve three circuits small enough to inspect by eye with the
same skeleton a real simulator uses (stamp, solve, update).

Public entry points:

* :func:`simulator_principles` -- implementation-level guide, by topic;
* :func:`simulator_theory` -- the longer formulation reference;
* :func:`mna_micro_demo` / :func:`mna_micro_demo_json` -- executable demos.

NumPy is required only by the demos and is imported lazily.
"""
from __future__ import annotations

import json
import math
from typing import Any


SECTION_ORDER = ("flow", "mna", "dc", "transient", "ac", "stamps", "nonlinear", "python_matlab")

_TOPIC_ALIASES = {
    "processing": "flow",
    "modified_nodal": "mna",
    "modified_nodal_analysis": "mna",
    "newton": "dc",
    "newton_raphson": "dc",
    "tran": "transient",
    "be": "transient",
    "trapezoidal": "transient",
    "small_signal": "ac",
    "stamp": "stamps",
    "element": "stamps",
    "diode": "nonlinear",
    "mosfet": "nonlinear",
    "code": "python_matlab",
}

DEMO_CASES = ("dc_divider", "rc_backward_euler", "diode_newton")


def simulator_principles(topic: str = "overview") -> str:
    """Return an implementation-level guide to SPICE-class simulator internals.

    Args:
        topic: One of ``overview`` (or ``all``), ``flow``, ``mna``, ``dc``,
            ``transient``, ``ac``, ``stamps``, ``nonlinear``,
            ``python_matlab``; a few aliases such as ``newton`` or ``diode``
            are accepted.

    Returns:
        Markdown text.  An unknown topic returns a one-line message that lists
        the valid topics.
    """
    topic_key = (topic or "").strip().lower().replace("-", "_") or "overview"
    if topic_key in {"all", "overview"}:
        body = "\n\n".join(_PRINCIPLE_SECTIONS[name] for name in SECTION_ORDER)
    else:
        name = _TOPIC_ALIASES.get(topic_key, topic_key)
        if name not in _PRINCIPLE_SECTIONS:
            valid = ", ".join(["overview", *SECTION_ORDER])
            return f"Unknown topic {topic!r}. Valid topics: {valid}"
        body = _PRINCIPLE_SECTIONS[name]
    return _HEADER + "\n\n" + body


def simulator_theory() -> str:
    """Formulation reference for SPICE-class circuit-simulator internals.

    Markdown with sections on MNA, DC operating point (Newton-Raphson),
    transient integration (BE / trapezoidal / Gear-2), AC small-signal
    analysis, the element stamp table, nonlinear companion models, and the
    ``.cir`` to ``.asc`` node-numbering pitfall.
    """
    return _THEORY_DOC


def mna_micro_demo(case: str = "all") -> dict[str, Any]:
    """Run tiny simulator demos and return matrices and results.

    Args:
        case: ``dc_divider``, ``rc_backward_euler`` (alias ``rc_be``),
            ``diode_newton`` (alias ``newton``), or ``all``.

    Returns:
        ``{"ok": True, "cases": {...}}`` with MNA matrices, numerical results
        and compact MATLAB equivalents, or ``{"ok": False, ...}`` for an
        unknown case.
    """
    case_key = (case or "").strip().lower().replace("-", "_") or "all"
    demos = {
        "dc_divider": _demo_dc_divider,
        "rc_backward_euler": _demo_rc_backward_euler,
        "rc_be": _demo_rc_backward_euler,
        "diode_newton": _demo_diode_newton,
        "newton": _demo_diode_newton,
    }
    if case_key == "all":
        return {"ok": True, "cases": {name: demos[name]() for name in DEMO_CASES}}
    if case_key in demos:
        return {"ok": True, "cases": {case_key: demos[case_key]()}}
    return {"ok": False, "error": f"unknown case {case!r}", "valid_cases": ["all", *DEMO_CASES]}


def mna_micro_demo_json(case: str = "all") -> str:
    """JSON string form of :func:`mna_micro_demo` for tool adapters."""
    return json.dumps(mna_micro_demo(case), ensure_ascii=False, indent=2)


def stamp_resistor(a: Any, p: int | None, n: int | None, resistance: float) -> None:
    """Add a resistor between unknown indices ``p`` and ``n`` (``None`` = ground)."""
    g = 1.0 / resistance
    if p is not None:
        a[p, p] += g
    if n is not None:
        a[n, n] += g
    if p is not None and n is not None:
        a[p, n] -= g
        a[n, p] -= g


def stamp_voltage_source(a: Any, z: Any, p: int | None, n: int | None, b: int, value: float) -> None:
    """Add an ideal voltage source with branch-current unknown at index ``b``."""
    if p is not None:
        a[p, b] += 1.0
        a[b, p] += 1.0
    if n is not None:
        a[n, b] -= 1.0
        a[b, n] -= 1.0
    z[b] += value


def _demo_dc_divider() -> dict[str, Any]:
    """Solve V1 in 0 5; R1 in out 1k; R2 out 0 1k."""
    import numpy as np

    # Unknowns: V(in), V(out), I(V1)
    a = np.zeros((3, 3), dtype=float)
    z = np.zeros(3, dtype=float)
    stamp_resistor(a, 0, 1, 1_000.0)
    stamp_resistor(a, 1, None, 1_000.0)
    stamp_voltage_source(a, z, 0, None, 2, 5.0)
    x = np.linalg.solve(a, z)
    return {
        "netlist": ["V1 in 0 5", "R1 in out 1k", "R2 out 0 1k"],
        "unknown_order": ["V(in)", "V(out)", "I(V1)"],
        "A": _round_matrix(a),
        "z": _round_list(z),
        "solution": dict(zip(["V(in)", "V(out)", "I(V1)"], _round_list(x))),
        "checks": {
            "vout_expected_v": 2.5,
            "vout_error_v": round(float(x[1] - 2.5), 12),
        },
        "matlab_equivalent": "A=[0.001 -0.001 1;-0.001 0.002 0;1 0 0]; z=[0;0;5]; x=A\\z;",
    }


def _demo_rc_backward_euler() -> dict[str, Any]:
    """Simulate a 1 kOhm / 1 uF RC step using Backward Euler companions."""
    import numpy as np

    r = 1_000.0
    c = 1e-6
    h = 50e-6
    t_stop = 5e-3
    n_steps = int(round(t_stop / h))
    v_prev = 0.0
    rows = []
    for k in range(1, n_steps + 1):
        t = k * h
        a = np.zeros((3, 3), dtype=float)
        z = np.zeros(3, dtype=float)
        # Unknowns: V(in), V(out), I(V1)
        stamp_resistor(a, 0, 1, r)
        stamp_voltage_source(a, z, 0, None, 2, 1.0)
        g_c = c / h
        a[1, 1] += g_c
        z[1] += g_c * v_prev
        x = np.linalg.solve(a, z)
        v_prev = float(x[1])
        if k <= 5 or k in {10, 20, 50, 100}:
            exact = 1.0 - math.exp(-t / (r * c))
            rows.append({
                "step": k,
                "time_s": round(t, 9),
                "vout_be": round(v_prev, 9),
                "vout_exact": round(exact, 9),
                "error_v": round(v_prev - exact, 9),
            })
    exact_last = 1.0 - math.exp(-t_stop / (r * c))
    return {
        "netlist": ["V1 in 0 PULSE(0 1 0)", "R1 in out 1k", "C1 out 0 1u", ".tran 0 5m"],
        "method": "Backward Euler capacitor companion: G=C/h, I_hist=G*V_previous injected into the node",
        "parameters": {"R_ohm": r, "C_f": c, "h_s": h, "tau_s": r * c},
        "samples": rows,
        "final": {
            "time_s": t_stop,
            "vout_be": round(v_prev, 9),
            "vout_exact": round(exact_last, 9),
            "error_v": round(v_prev - exact_last, 9),
        },
        "matlab_equivalent": (
            "R=1e3; C=1e-6; h=50e-6; v=0; "
            "for k=1:100, A=[1/R -1/R 1;-1/R 1/R+C/h 0;1 0 0]; "
            "z=[0;(C/h)*v;1]; x=A\\z; v=x(2); end"
        ),
    }


def _demo_diode_newton() -> dict[str, Any]:
    """Solve a source-resistor-diode DC operating point with Newton."""
    vs = 5.0
    r = 1_000.0
    isat = 1e-12
    vt = 0.02585
    v = 0.6
    rows = []
    for iteration in range(1, 30):
        ev = math.exp(max(min(v / vt, 80.0), -80.0))
        diode_i = isat * (ev - 1.0)
        f = (v - vs) / r + diode_i
        g = 1.0 / r + isat * ev / vt
        dv = -f / g
        rows.append({
            "iter": iteration,
            "vd_v": round(v, 9),
            "residual_a": float(f),
            "jacobian_s": float(g),
            "delta_v": float(dv),
        })
        v += dv
        if abs(dv) < 1e-12:
            break
    current = (vs - v) / r
    return {
        "netlist": ["V1 in 0 5", "R1 in d 1k", "D1 d 0 Dideal"],
        "equation": "f(Vd)=(Vd-Vs)/R + Is*(exp(Vd/Vt)-1)=0",
        "parameters": {"Vs_v": vs, "R_ohm": r, "Is_a": isat, "Vt_v": vt},
        "iterations": rows,
        "solution": {
            "Vd_v": round(v, 9),
            "Id_a": round(current, 12),
            "iterations": len(rows),
        },
        "matlab_equivalent": (
            "Vs=5; R=1e3; Is=1e-12; Vt=25.85e-3; v=0.6; "
            "for k=1:30, f=(v-Vs)/R+Is*(exp(v/Vt)-1); "
            "g=1/R+Is*exp(v/Vt)/Vt; dv=-f/g; v=v+dv; if abs(dv)<1e-12, break; end; end"
        ),
    }


def _round_matrix(a: Any) -> list[list[float]]:
    return [[round(float(v), 12) for v in row] for row in a.tolist()]


def _round_list(a: Any) -> list[float]:
    return [round(float(v), 12) for v in a.tolist()]


_HEADER = """# SPICE-Class Simulator Principles

An implementation-level summary of how a SPICE-class simulator is organised:
processing flow, circuit formulation, numerical methods, analysis modes, and
element-by-element stamps.  `mna_micro_demo()` runs the same skeleton on
circuits small enough to check by hand."""


_PRINCIPLE_SECTIONS = {
    "flow": """## Processing Flow

A SPICE-class simulator is a loop around five stages:

1. Parse netlist and build internal device records.
2. Check topology: missing models, floating nodes, zero-resistance voltage-source loops, current-source cutsets, unsupported directives.
3. Assign node numbers and branch-current unknowns.
4. For each analysis point, load/stamp devices into sparse MNA matrix `A` and RHS `z`.
5. Factor/solve `A x = z`, update nonlinear/history states, adapt timestep or sweep variable, then write traces.

The important implementation habit is separation of concerns: parser creates device records; each device owns its stamp; analysis modes decide which stamp variant is active.""",
    "mna": """## Modified Nodal Analysis

Unknowns are all non-ground node voltages plus branch currents for voltage-like elements.  This avoids special casing ideal voltage sources.  In Python/MATLAB terms:

```text
x = [V(node_1), ..., V(node_N), I(branch_1), ..., I(branch_M)]^T
A x = z
```

Resistors and VCCS-like elements add conductance entries.  Independent current sources add only RHS entries.  Voltage sources, inductors in transient form, VCVS, and CCVS add branch rows/columns.""",
    "dc": """## DC Operating Point

Linear DC is one sparse solve.  Nonlinear DC repeats:

1. Evaluate device currents at current guess.
2. Build Jacobian conductances: diode `gd`, MOS `gm/gds/gb`.
3. Stamp equivalent Norton/Thevenin companions.
4. Solve correction system.
5. Check residual and update tolerances.

If Newton fails, practical SPICE engines use source stepping, gmin stepping, damping, and device limiting.""",
    "transient": """## Transient Analysis

Transient analysis turns storage elements into history-dependent companion models at each timestep.

- Backward Euler: robust, first-order, numerically dissipative.
- Trapezoidal: second-order, accurate, can ring in stiff circuits.
- Gear/BDF: more damping, useful for switching/stiff circuits.

Each timestep may require Newton iterations because nonlinear devices are evaluated at the new time point.  Local truncation error controls timestep selection.""",
    "ac": """## AC Small-Signal Analysis

AC analysis first finds a DC operating point.  Nonlinear devices are then frozen as small-signal parameters.  Capacitors stamp `sC`, inductors stamp `1/(sL)` or branch equivalents, and each frequency point solves a complex linear MNA system.""",
    "stamps": """## Core Stamps

For nodes p/n and conductance G:

- R: add `[+G, -G; -G, +G]` to p/n rows.
- I source p->n: RHS `z[p]-=I`, `z[n]+=I`.
- V source: add a branch current unknown and KVL row `V(p)-V(n)=E`.
- C in BE: resistor-like `G=C/h` plus history RHS `G*V_old`.
- L in BE: branch KVL with `-L/h` on branch diagonal and history current term.
- VCVS: voltage-source branch row with sense-node gain terms.
- VCCS: four transconductance entries from control nodes into output nodes.""",
    "nonlinear": """## Nonlinear Companions

Diode and MOSFET models are not solved directly as exponentials/square-law equations in the matrix.  At each Newton iteration the simulator stamps the local linearization:

```text
I(V) ≈ I(Vk) + g(Vk) * (V - Vk)
Ieq = I(Vk) - g(Vk)*Vk
```

The matrix gets `g`; the RHS gets the correction current.  This is why convergence and device limiting are simulator behavior, not just model equations.""",
    "python_matlab": """## Python/MATLAB Implementation Level

In Python, the minimal core is:

```python
A = np.zeros((n_unknowns, n_unknowns))
z = np.zeros(n_unknowns)
stamp_resistor(A, p, n, R)
stamp_voltage_source(A, z, p, n, branch_index, value)
x = np.linalg.solve(A, z)
```

In MATLAB, the same core is intentionally almost identical:

```matlab
A = sparse(n_unknowns, n_unknowns);
z = zeros(n_unknowns, 1);
% stamp devices
x = A \\ z;
```

A production simulator adds sparse reordering, LU reuse, Newton loops, timestep control, and model libraries.  The micro demos in `mna_micro_demo()` keep the same skeleton but are small enough to inspect by eye.""",
}


_THEORY_DOC = r"""# Circuit Simulator Theory

This is the formulation a SPICE-class simulator (LTspice, ngspice, SPICE2G6 /
SPICE3F5 descendants) follows. It gives enough vocabulary to reason about why a
netlist behaves a specific way and where parser/MNA bugs hide.

## 1. Modified Nodal Analysis (MNA)

KCL is written at every non-ground node. For each circuit element we add its
**stamp** to a matrix `Y` (admittance/MNA) and a vector `J` (RHS). The unknowns
are node voltages `V` and a small set of branch currents `I_branch` (for elements
that cannot be stamped via admittance alone — voltage sources, inductors, current-
controlled sources).

  | Y_nn  Y_nb | | V         |   | J_node    |
  |            | |           | = |           |
  | Y_bn  Y_bb | | I_branch  |   | E_branch  |

Block sizes:
  - `Y_nn` : N × N, where N = number of non-ground nodes (= unique node names except 0/gnd)
  - `Y_bb` : M × M, where M = number of voltage-source-like branches (V sources, L, H, E)

Node numbering policy:
  1. Ground is node 0 (always); never appears as a row/column of `Y`.
  2. Other nodes are numbered 1..N in **order of first appearance in the netlist**.
     This is exactly what shows up as `V(<node>)` in `.raw` results.
  3. Subcircuits (`.subckt`) get their own local numbering, mapped at expansion time.

This ordering matters for the .cir ⇔ .asc roundtrip: LTspice's .asc stores nodes
by **wire connectivity** (physical layout), so the numbering can permute relative
to the source netlist's first-appearance order.

## 2. DC operating point — Newton-Raphson

For a nonlinear network the equation is `f(V) = 0` where `f` is the residual KCL
plus branch constitutive relations. We linearise around the current guess `V^k`:

  V^{k+1} = V^k - [J_f(V^k)]^{-1} f(V^k)

`J_f` is the full MNA Jacobian — including small-signal admittance contributions
from nonlinear elements (`g_d = ∂I_d/∂V_d` for a diode, `g_m`/`g_ds` for a MOSFET).
The simulator iterates until `||f(V^k)|| < RELTOL * ||V^k|| + ABSTOL` and the
voltage change is below `VNTOL` [SPICE3F5 defaults: RELTOL=1e-3, ABSTOL=1e-12 A,
VNTOL=1e-6 V].

Damping / gmin-stepping / source-stepping kick in when plain Newton diverges — you
see this in the LTspice log as `Iteration N didn't converge, restarting with gmin`.

## 3. Transient analysis — implicit integration

The capacitor/inductor constitutive equations are ODEs. Discretising at time `t_{n+1}`:

  Backward Euler (first-order):
      V_{n+1} = V_n + h * (dV/dt)_{n+1}      → companion: I_C = (C/h) * V_{n+1} - (C/h) * V_n
  Trapezoidal (second-order, default in SPICE3F5/LTspice):
      V_{n+1} = V_n + (h/2) * [(dV/dt)_n + (dV/dt)_{n+1}]
                                              → companion: I_C = (2C/h)V_{n+1} - (2C/h)V_n - I_n
  Gear-2 (second-order, more dissipative — LTspice's `.opt method=gear`):
      stencil on V_{n+1}, V_n, V_{n-1}        → companion: I_C = (3C/(2h))V_{n+1} - ...

Each timestep is itself a Newton iteration around the linearised companion model.
The local truncation error (LTE) drives timestep adaptation. LTspice exposes:
  `.opt RELTOL=...`, `.opt ABSTOL=...`, `.opt CHGTOL=...`, `.opt TRTOL=...`

## 4. AC small-signal analysis

After DC operating point, freeze nonlinear devices at their small-signal admittance.
The MNA system becomes purely linear over complex frequency `s = jω`:

  [Y(jω)] · V(jω) = J_AC(jω)

`J_AC` carries the AC source amplitudes (`AC 1`, `AC 0.5 90`, etc.). The simulator
factorises `Y(jω)` per frequency point on the `.AC` sweep grid. Convergence is not
needed (linear), but condition number can matter — `gmin` lifts diagonal entries
to keep the system invertible at very high impedance nodes.

## 5. Element stamps reference

For each element we list the (row, col) stamps. `n+`, `n-` are positive/negative
node indices; `b` is the branch-current row index for elements that need one.

| Element | Stamps |
|---|---|
| Resistor R between n+,n-, value G=1/R | Y[n+,n+]+=G; Y[n-,n-]+=G; Y[n+,n-]-=G; Y[n-,n+]-=G |
| Capacitor C between n+,n- (transient companion, BE) | as a Resistor with G=C/h, plus J[n+] -= (C/h)V_n, J[n-] += (C/h)V_n |
| Inductor L between n+,n- (transient companion, BE) | as a branch with V_b = (L/h)*(I_b - I_b^n), so Y[b,b]=-(L/h), B-stamps for KVL |
| Voltage source V between n+,n- | KVL row b: V[n+]-V[n-] = E; column b: I_b enters n+, leaves n- |
| Current source I between n+,n- | J[n+] -= I_src; J[n-] += I_src |
| VCVS E (gain k, sense n_s+,n_s-) | branch row b: V[n+]-V[n-] = k*(V[n_s+]-V[n_s-]) |
| VCCS G (transcond gm, sense n_s+,n_s-) | Y[n+,n_s+]+=gm; Y[n+,n_s-]-=gm; Y[n-,n_s+]-=gm; Y[n-,n_s-]+=gm |
| CCVS H (resistance r, sense branch b_s) | branch row b: V[n+]-V[n-] = r*I_b_s |
| CCCS F (gain k, sense branch b_s) | Y[n+,b_s]+=k; Y[n-,b_s]-=k |

Diode small-signal stamp at operating point:
  g_d = (I_s/V_T) * exp(V_d/V_T)   [linearised conductance]
  Y[n+,n+]+=g_d; Y[n-,n-]+=g_d; Y[n+,n-]-=g_d; Y[n-,n+]-=g_d
  J[n+] -= g_d*V_d - I_d(V_d)      (Newton residual)

## 6. Nonlinear device companion models

### Diode (Shockley)
  I_d = I_s * (exp(V_d / (n*V_T)) - 1)   (with optional series R, breakdown V_BR)
  Newton step: g_d = ∂I_d/∂V_d ; equivalent Norton companion (g_d, I_eq=I_d - g_d*V_d).

### MOSFET (Level 1, square law — pedagogical baseline)
  Saturation: I_d = (k/2)(V_GS - V_th)² (1 + λ V_DS),    V_DS ≥ V_GS - V_th
  Triode:     I_d = k * [(V_GS - V_th) V_DS - V_DS²/2]   (1 + λ V_DS), V_DS < V_GS - V_th
  Stamps include g_m = ∂I_d/∂V_GS and g_ds = ∂I_d/∂V_DS — both add to MNA.

LTspice and other modern SPICE engines ship with much higher-order models
(BSIM3v3, BSIM4, EKV, PSP). For modeling intuition, Level 1 is the universal
baseline.

## 7. The .cir → .asc node-numbering pitfall

A frequent source of node-level roundtrip failures is the asymmetry between
SPICE source ordering and LTspice schematic ordering:

* `.cir` source: node names appear in the order their first occurrence appears in
  the file. Often human-friendly: `in`, `n1`, `out`, `0`.
* `.asc` schematic: nodes are inferred from wire endpoints + flag labels. LTspice
  assigns numbers `N001`, `N002`, ... in the order the **wire segments** were
  drawn (or the first time the autorouter touches each junction).

When converting `.cir` → `.asc` we must:
  1. Preserve user-given names (`in`, `out`) by emitting them as **flag labels**
     rather than auto-numbered junctions.
  2. Map any anonymous internal nodes to fresh `N00x` labels deterministically
     so a back-trip recovers the *names*, not the numeric labels.

Topology signatures (`ltspice_knowhow.topology`) check this invariant independently
of node names.
"""
