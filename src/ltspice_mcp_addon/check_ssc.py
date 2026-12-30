"""``check_subcircuit2ssc``: what MATLAB's ``subcircuit2ssc`` (Simscape
Electrical) will do with an LTspice subcircuit, read from the text alone.

Every rule comes from a deck run through ``subcircuit2ssc`` and ``ssc_build``
on MATLAB R2026a / Simscape Electrical 26.1; the decks and what happened are
in ``tests/fixtures/ssc26``. Nothing is run.

The converter reads only ``.subckt`` blocks. Outcomes, worst first:

| Outcome | Meaning | Recorded on |
|---|---|---|
| ``error`` | ``subcircuit2ssc`` stops; no file for the whole netlist | ``buf()``, ``inv()``, ``idt()``, ``sdt()``, ``absdelay()``, ``SINE(`` / ``sine(``, a ``VDMOS`` model, a port named ``0``, no ``.subckt`` block, a UTF-16 file without a byte order mark |
| ``build_fail`` | converts, but ``ssc_build`` of the result fails | ``laplace=`` on E / G (read as a gain variable named ``laplace``) |
| ``not_converted`` | converts and builds, without the listed part | instance parameters (``Rser``, ``Ipk``, ``tc``, ``noiseless``, ...), ``AC`` on a source, ideal-diode model parameters, ``T`` / ``A`` devices, a ``;`` comment |
| ``clean`` | nothing found | |

A function in a behavioural expression that no recording covers is reported
as ``unverified`` and does not change the outcome. Every LTspice-only
function tried so far stopped the converter; standard ones (``sin``,
``if``, ``table``, ``limit``, ...) and names defined by ``.func`` converted.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ltspice_knowhow._shared import decode_asc_bytes

CONVERTER = "MATLAB subcircuit2ssc (Simscape Electrical 26.1)"
OUTCOMES = ("error", "build_fail", "not_converted", "clean")
_SEVERITY_OUTCOME = {
    "error": "error",
    "build_fail": "build_fail",
    "not_converted": "not_converted",
}


@dataclass
class Finding:
    rule: str
    severity: str  # error | build_fail | not_converted | unverified
    line: int
    subject: str
    message: str
    suggestion: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass
class _Card:
    line: int
    text: str
    comment: str  # text after an LTspice ';' comment, "" if none


# Functions recorded in a B / E / G expression.
RECORDED_FAILING_FUNCTIONS = {
    "buf": "b_buf",
    "idt": "b_idt",
    "inv": "h_inv",
    "sdt": "h_sdt",
    "absdelay": "h_absdelay",
}
RECORDED_CONVERTING_FUNCTIONS = frozenset(
    {"if", "table", "limit", "uramp", "sgn", "pwr", "ddt", "sin", "v", "i", "poly"}
)
# Element letters the converter has no class for; it lists the line and drops it.
DROPPED_DEVICES = {
    "t": "a transmission line (T)",
    "o": "a lossy transmission line (O)",
    "u": "a uniform RC line (U)",
    "a": "an LTspice special-function device (A)",
}
# LTspice ideal-diode model parameters (recorded: Ron, Roff, Vfwd).
IDEAL_DIODE_PARAMETERS = frozenset(
    {"ron", "roff", "vfwd", "vrev", "rrev", "ilimit", "revilimit", "epsilon", "revepsilon"}
)
_SOURCE_FUNCTIONS = frozenset({"pulse", "pwl", "sin", "exp", "sffm"})
_CALL_RE = re.compile(r"\b([a-z_]\w*)\s*\(", re.IGNORECASE)
_PARAM_RE = re.compile(r"^([a-z_]\w*)\s*=", re.IGNORECASE)


def _cards(netlist: str) -> list[_Card]:
    """Join '+' continuations; drop blank and comment lines; split a ';' comment."""
    cards: list[_Card] = []
    for number, raw in enumerate(netlist.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("*"):
            continue
        body, _, comment = stripped.partition(";")
        if not body:
            continue  # a line that is only a comment converts cleanly
        if stripped.startswith("+") and cards:
            cards[-1].text += " " + body[1:].strip()
            cards[-1].comment = cards[-1].comment or comment.strip()
            continue
        cards.append(_Card(number, body.strip(), comment.strip() if ";" in stripped else ""))
    return cards


def _tokens(text: str) -> list[str]:
    """Split on blanks outside braces and parentheses; keep 'a=b' and 'a = b' as one."""
    tokens: list[str] = []
    depth = 0
    current = ""
    for char in text:
        if char in "({":
            depth += 1
        elif char in ")}":
            depth -= 1
        if char.isspace() and depth == 0:
            if current:
                tokens.append(current)
                current = ""
            continue
        current += char
    if current:
        tokens.append(current)
    joined: list[str] = []
    for token in tokens:
        if joined and (token.startswith("=") or joined[-1].endswith("=")):
            joined[-1] += token
        else:
            joined.append(token)
    return joined


def _models(cards: list[_Card]) -> dict[str, tuple[str, dict[str, str]]]:
    models: dict[str, tuple[str, dict[str, str]]] = {}
    for card in cards:
        words = card.text.split(None, 2)
        if len(words) < 3 or words[0].casefold() != ".model":
            continue
        match = re.match(r"(\w+)\s*\((.*)\)\s*$", words[2], re.DOTALL)
        kind, body = (match.group(1), match.group(2)) if match else (words[2].split()[0], "")
        parameters = {
            key.casefold(): value for key, value in re.findall(r"(\w+)\s*=\s*([^\s,()]+)", body)
        }
        models[words[1].casefold()] = (kind.casefold(), parameters)
    return models


def _function_findings(
    card: _Card, name: str, expression: str, defined: frozenset[str]
) -> list[Finding]:
    findings = []
    for function in sorted({f.casefold() for f in _CALL_RE.findall(expression)} - defined):
        if function in RECORDED_FAILING_FUNCTIONS:
            findings.append(
                Finding(
                    "unknown-function",
                    "error",
                    card.line,
                    name,
                    f"subcircuit2ssc does not know {function}() and stops on the whole netlist.",
                    "Write the expression without it (for example if() or limit()), or model "
                    "that part by hand after conversion.",
                    {"function": function, "recorded": RECORDED_FAILING_FUNCTIONS[function]},
                )
            )
        elif function not in RECORDED_CONVERTING_FUNCTIONS:
            findings.append(
                Finding(
                    "unrecorded-function",
                    "unverified",
                    card.line,
                    name,
                    f"{function}() has not been tried with subcircuit2ssc; every LTspice-only "
                    "function tried so far stopped it.",
                    "Check the generated file and ssc_build.",
                    {"function": function},
                )
            )
    return findings


def _extra_parameters(
    card: _Card, name: str, extras: list[str], allowed: frozenset[str]
) -> list[Finding]:
    findings = []
    for token in extras:
        match = _PARAM_RE.match(token)
        key = (match.group(1) if match else token).casefold()
        if key in allowed:
            continue
        findings.append(
            Finding(
                "instance-parameter",
                "not_converted",
                card.line,
                name,
                f"subcircuit2ssc lists '{token}' on {name} as not supported and leaves it out.",
                "Add it by hand in the generated component, or model it with an extra element.",
                {"parameter": key},
            )
        )
    return findings


def _source_findings(card: _Card, name: str, words: list[str]) -> list[Finding]:
    findings = []
    rest = words[3:]
    index = 0
    while index < len(rest):
        token = rest[index]
        folded = token.casefold()
        head = folded.split("(", 1)[0]
        if head == "sine":
            findings.append(
                Finding(
                    "sine-keyword",
                    "error",
                    card.line,
                    name,
                    "subcircuit2ssc does not know SINE (LTspice's spelling) and stops on the whole netlist.",
                    "Write SIN(...).",
                    {"recorded": "v_sine"},
                )
            )
        elif head in _SOURCE_FUNCTIONS or folded == "dc":
            pass
        elif folded == "ac":
            findings.append(
                Finding(
                    "source-ac",
                    "not_converted",
                    card.line,
                    name,
                    f"subcircuit2ssc leaves out the AC specification of {name}.",
                    "Small-signal analysis is set up in Simscape, not on the source.",
                    {"recorded": "v_dc_ac"},
                )
            )
            index += 2  # AC magnitude [phase]
            continue
        elif _PARAM_RE.match(token) or not _is_number(token):
            findings.extend(_extra_parameters(card, name, [token], frozenset()))
        index += 1
    return findings


def _is_number(token: str) -> bool:
    return re.fullmatch(
        r"[-+]?(\d+\.?\d*|\.\d+)(e[-+]?\d+)?[a-zµ]*", token, re.IGNORECASE
    ) is not None or (token.startswith("{") and token.endswith("}"))


def _element_findings(
    card: _Card, models: dict[str, tuple[str, dict[str, str]]], defined: frozenset[str]
) -> list[Finding]:
    words = _tokens(card.text)
    name = words[0]
    letter = name[0].casefold()
    findings: list[Finding] = []
    if letter in DROPPED_DEVICES:
        findings.append(
            Finding(
                "dropped-device",
                "not_converted",
                card.line,
                name,
                f"subcircuit2ssc has no equivalent for {DROPPED_DEVICES[letter]}; it lists the line "
                "and the component has no such element.",
                "Model it by hand in Simscape.",
                {"recorded": {"t": "t_tline", "a": "a_special"}.get(letter, "")},
            )
        )
        return findings
    if letter == "r":
        findings.extend(_extra_parameters(card, name, words[4:], frozenset()))
    elif letter in "cl":
        findings.extend(_extra_parameters(card, name, words[4:], frozenset({"ic"})))
    elif letter in "vi":
        findings.extend(_source_findings(card, name, words))
    elif letter in "beg":
        expression = card.text
        if letter in "eg" and re.search(r"\blaplace\s*=", expression, re.IGNORECASE):
            findings.append(
                Finding(
                    "laplace",
                    "build_fail",
                    card.line,
                    name,
                    f"subcircuit2ssc converts {name} without a word, reading 'laplace' as a gain "
                    "variable; ssc_build of the result then fails.",
                    "Replace the Laplace source by its state-space or RC/RL equivalent before converting.",
                    {"recorded": "e_laplace"},
                )
            )
        findings.extend(_function_findings(card, name, expression, defined))
    elif letter in "dmqjsw":
        model_name = {"d": 3, "m": 5, "q": 4, "j": 4, "s": 5, "w": 4}[letter]
        model = models.get(words[model_name].casefold()) if len(words) > model_name else None
        if model is None and letter == "m" and len(words) > 4:
            model = models.get(words[4].casefold())  # 3-terminal VDMOS form
        if model is not None:
            kind, parameters = model
            if letter == "m" and kind == "vdmos":
                findings.append(
                    Finding(
                        "vdmos",
                        "error",
                        card.line,
                        name,
                        "subcircuit2ssc cannot read an LTspice VDMOS model and stops on the whole netlist.",
                        "Use a SPICE NMOS/PMOS model, or the Simscape MOSFET block, for this device.",
                        {"recorded": "m_vdmos"},
                    )
                )
            if letter == "d":
                ideal = sorted(set(parameters) & IDEAL_DIODE_PARAMETERS)
                if ideal:
                    findings.append(
                        Finding(
                            "ideal-diode",
                            "not_converted",
                            card.line,
                            name,
                            "subcircuit2ssc leaves out the LTspice ideal-diode parameters "
                            + ", ".join(ideal)
                            + ".",
                            "Use a Simscape diode block set to piecewise linear, or a SPICE diode model.",
                            {"parameters": ideal, "recorded": "d_ideal"},
                        )
                    )
    return findings


def check_ssc_text(netlist: str) -> dict[str, Any]:
    """Every finding on ``netlist`` and the outcome they predict."""
    netlist = netlist.removeprefix("\ufeff")
    if "\0" in netlist:
        raise ValueError("the netlist holds NUL characters; give the decoded text or the file's path")
    cards = _cards(netlist)
    models = _models(cards)
    defined = frozenset(
        match.group(1).casefold()
        for card in cards
        if (match := re.match(r"\.func\s+(\w+)", card.text, re.IGNORECASE))
    )
    findings: list[Finding] = []
    subcircuits: list[str] = []
    inside = False
    for card in cards:
        words = card.text.split()
        head = words[0].casefold()
        if head == ".subckt":
            inside = True
            subcircuits.append(words[1] if len(words) > 1 else "")
            ports = []
            for word in words[2:]:
                if word.casefold().startswith("params:") or "=" in word:
                    break
                ports.append(word)
            if "0" in ports:
                findings.append(
                    Finding(
                        "port-zero",
                        "error",
                        card.line,
                        words[1],
                        "A subcircuit port named 0 is the ground node; subcircuit2ssc refuses it "
                        "(illegal connection) and stops on the whole netlist.",
                        "Rename the port (for example to gnd).",
                        {"recorded": "port_zero"},
                    )
                )
        elif head == ".ends":
            inside = False
        if not inside:
            continue
        if card.comment:
            findings.append(
                Finding(
                    "semicolon-comment",
                    "not_converted",
                    card.line,
                    words[0],
                    "subcircuit2ssc does not know LTspice's ';' comment; it lists the line as "
                    "having an unsupported part.",
                    "Move the comment to its own '*' line.",
                    {"recorded": "semicolon_comment"},
                )
            )
        if head.startswith(".") or not words:
            continue
        findings.extend(_element_findings(card, models, defined))
    if not subcircuits:
        findings.append(
            Finding(
                "no-subcircuit",
                "error",
                1,
                "",
                "There is no .subckt block; subcircuit2ssc stops because it finds no valid subcircuit.",
                "Put the elements to convert in a .subckt ... .ends block.",
                {"recorded": "MATLAB R2026a"},
            )
        )
    outcome = "clean"
    for finding in findings:
        candidate = _SEVERITY_OUTCOME.get(finding.severity)
        if candidate and OUTCOMES.index(candidate) < OUTCOMES.index(outcome):
            outcome = candidate
    findings.sort(key=lambda f: f.line)
    return {
        "converter": CONVERTER,
        "subcircuits": subcircuits,
        "outcome": outcome,
        "findings": [asdict(f) for f in findings],
    }


def check_ssc_file(path: Path) -> dict[str, Any]:
    """``check_ssc_text`` on a file in any encoding LTspice netlists come in."""
    raw = path.read_bytes()
    report = check_ssc_text(decode_asc_bytes(raw))
    if raw[1:2] == b"\0" or raw[:1] == b"\0":
        finding = Finding(
            "utf16-without-mark",
            "error",
            1,
            "",
            "The file is UTF-16 without a byte order mark; subcircuit2ssc finds no subcircuit in it and stops.",
            "Save the netlist as UTF-8.",
            {"recorded": "MATLAB R2026a"},
        )
        report["findings"].insert(0, asdict(finding))
        report["outcome"] = "error"
    return report


DESCRIPTION = (
    "Before converting an LTspice subcircuit to Simscape with MATLAB's subcircuit2ssc "
    "(Simscape Electrical), say from the text what will happen, from behaviour recorded "
    "on MATLAB R2026a: outcome 'error' (the converter stops: buf(), inv(), idt(), sdt(), absdelay(), SINE, a VDMOS "
    "model, a port named 0, no .subckt block), 'build_fail' (converts but ssc_build fails: laplace= on E/G), "
    "'not_converted' (instance parameters such as Rser, AC on a source, ideal-diode "
    "parameters, T/A devices, ';' comments are left out) or 'clean', with one finding per "
    "line. Functions no recording covers are reported as unverified. Give the netlist text "
    "or a path. Runs nothing."
)
