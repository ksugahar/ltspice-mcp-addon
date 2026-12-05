"""``check_deck``: deck checks recorded on LTspice 26 that ltspice-mcp's own
lint does not make.

Each rule comes from a deck that LTspice 26.1 was seen to refuse or to
misread; the decks and their logs are in ``tests/fixtures/lt26``. The deck is
read with ltspice-mcp's own card reader, so a card means here what it means
there. Nothing is run.

| Rule | Severity | LTspice 26 |
|---|---|---|
| ``step-one-value`` | error | stops: "This results in only one step." |
| ``meas-crossing-window`` | error | stops: syntax error at FROM / TO |
| ``meas-db-complex`` | warning | prints a complex number; its length is not the dB |
| ``meas-ac-reduce-sign`` | warning | compares AC values by length, drops the sign |
| ``op-step-last-only`` | warning | steps only the last .step beside .op |
"""

from __future__ import annotations

import itertools
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from ltspice_mcp.lib.format import parse_spice_value
from ltspice_mcp.lib.spice_lex import SpiceLexError, TokenKind, directive_head, lex_deck
from ltspice_mcp.lib.spice_lex_views import MeasCard
from ltspice_mcp.lib.spice_validator import EXCLUSIVE_ANALYSIS_KINDS

SIMULATOR = "LTspice 26"


@dataclass
class Finding:
    rule: str
    severity: str
    line: int
    subject: str
    message: str
    suggestion: str = ""
    evidence: dict[str, Any] = field(default_factory=dict)


def _plain_number(text: str) -> float | None:
    text = text.strip()
    if not text or "{" in text or "(" in text:
        return None
    try:
        return parse_spice_value(text)
    except ValueError:
        return None


# --- step-one-value ---------------------------------------------------------

_STEP_SWEEP_KINDS = frozenset({"lin", "dec", "oct"})


def _step_one_value(card: Any) -> Finding | None:
    """A ``.step`` that results in one step: a ``list`` of one value, or a
    sweep whose start and stop are the same plain number (recorded:
    deck/step_one_list, step_one_lin, step_one_temp, step_one_dec). A linear
    sweep whose increment passes its stop at once also makes one step, and
    LTspice runs it (deck/step_past_stop), so it passes. A sweep written with
    an expression is not read."""
    words = card.body.split()
    if not words or words[0].casefold() != ".step":
        return None
    folded = [word.casefold() for word in words]
    if "list" in folded:
        values = words[folded.index("list") + 1 :]
        if len(values) != 1:
            return None
        what = f"a .step list of one value ({values[0]})"
    else:
        rest = words[2:] if len(words) > 1 and folded[1] in _STEP_SWEEP_KINDS else words[1:]
        if len(rest) < 4:
            return None
        start, stop = (_plain_number(word) for word in rest[-3:-1])
        if start is None or start != stop:
            return None
        what = f"a .step sweep whose start and stop are the same ({rest[-3]})"
    return Finding(
        rule="step-one-value",
        severity="error",
        line=card.line_start,
        subject=".step",
        message=f"LTspice refuses {what}: it stops before the run "
        "('This results in only one step.').",
        suggestion="Set the value with .param (or .temp, or the source's own value) and "
        "remove the .step line, or give it two values or more.",
        evidence={"directive": card.body},
    )


# --- meas-crossing-window ---------------------------------------------------

_MEAS_CROSSING_WORDS = frozenset({"when", "trig", "targ"})
_MEAS_RANGE_WORDS = frozenset({"from", "to"})


def _meas_crossing_window(card: Any, meas: MeasCard) -> Finding | None:
    """A ``.meas`` that searches for a crossing (WHEN, FIND ... WHEN, TRIG ...
    TARG) and gives FROM or TO: LTspice stops with a syntax error at the FROM
    or TO, in a transient and an AC analysis (deck/meas_when_from and the
    others). TD= on the crossing runs, and so do FROM and TO on a range
    measurement such as MAX (deck/meas_when_td)."""
    crossing = window = None
    for token in meas.body_tokens:
        if token.kind is TokenKind.BARE:
            word = token.text.casefold()
        elif token.kind is TokenKind.KEY_VALUE and token.key:
            word = token.key.casefold()
        else:
            continue
        if crossing is None and token.kind is TokenKind.BARE and word in _MEAS_CROSSING_WORDS:
            crossing = token.text
        elif window is None and word in _MEAS_RANGE_WORDS:
            window = token.key if token.kind is TokenKind.KEY_VALUE else token.text
    if crossing is None or window is None:
        return None
    return Finding(
        rule="meas-crossing-window",
        severity="error",
        line=card.line_start,
        subject=card.name or ".meas",
        message=f"LTspice takes no {window.upper()} in a .meas that searches for a crossing "
        f"({crossing.upper()}): it stops before the run with a syntax error at "
        f"{window.upper()} and runs nothing.",
        suggestion="In a transient, start the search later with TD= on the crossing "
        "(WHEN V(out)=0.5 RISE=1 TD=1m; TRIG ... TD=1m TARG ... TD=1m), or pick the "
        "crossing with RISE=, FALL= or CROSS=. FROM and TO bound a range measurement "
        "such as MAX or AVG.",
        evidence={"directive": card.body},
    )


# --- meas-db-complex and meas-ac-reduce-sign --------------------------------

#: The functions that give a real number of a complex one.
_REAL_FUNCTIONS = frozenset({"mag", "abs", "re", "im", "ph", "cph"})
_CALL_RE = re.compile(r"\b([a-z_]\w*)\s*\(", re.IGNORECASE)


def _takes_db_of_complex(text: str, in_db: bool = False) -> bool:
    """Whether ``text`` takes a ``db()`` of a trace, with no function that
    gives a real number inside it or around it."""
    position = 0
    while (call := _CALL_RE.search(text, position)) is not None:
        depth, end = 1, call.end()
        while end < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[end], 0)
            end += 1
        name = call[1].casefold()
        if name not in _REAL_FUNCTIONS:
            if name[0] in "vi" and in_db:
                return True
            if _takes_db_of_complex(text[call.end() : end], in_db or name == "db"):
                return True
        position = end
    return False


MEAS_DB_MESSAGE = (
    "In an AC .meas, db() of a complex value is complex: its real part is the dB and "
    "its imaginary part comes from the phase. LTspice prints that complex number, so the "
    "value read back is its length, not the dB (recorded: log/meas_db)."
)
MEAS_DB_SUGGESTION = (
    "FIND db(mag(V(out))) AT a point is right, and so is WHEN db(V(out))=level. For MAX, "
    "MIN, PP or AVG, measure mag(V(out)) and convert it to dB yourself."
)


def _meas_db_complex(card: Any, meas: MeasCard) -> Finding | None:
    if meas.analysis != "ac":
        return None
    # A crossing search reads the level of a db() as its real part.
    words = [token.text for token in meas.body_tokens]
    result = itertools.takewhile(lambda word: word.casefold() not in ("when", "trig"), words)
    if not _takes_db_of_complex(" ".join(result)):
        return None
    return Finding(
        rule="meas-db-complex",
        severity="warning",
        line=card.line_start,
        subject=card.name or ".meas",
        message=MEAS_DB_MESSAGE,
        suggestion=MEAS_DB_SUGGESTION,
        evidence={"directive": card.body},
    )


#: The .meas forms that reduce an AC sweep to one value.
_AC_REDUCTIONS = frozenset({"max", "min", "pp", "avg", "rms", "integ"})
#: The words that end a .meas expression.
_MEAS_EXPRESSION_END = frozenset({"from", "to", "when", "trig", "targ", "at"})

MEAS_AC_REDUCE_MESSAGE = (
    "In an AC .meas, LTspice compares values by their length and drops their sign, "
    "so MAX, MIN, PP and AVG of an expression that can be negative, such as a dB or "
    "a phase, give wrong numbers: over an RC low-pass, MAX of db(mag(V(out))) gives "
    "-40 dB and AVG gives +31 (recorded: log/meas_ac_reduce)."
)


def _length_is_value(expression: str) -> bool:
    """Whether an AC expression is one call whose length is the number meant:
    V(...), I(...), mag(...) or abs(...), with nothing outside it."""
    text = expression.strip()
    call = re.match(r"(mag|abs|v|i)\s*\(", text, re.IGNORECASE)
    if call is None:
        return False
    depth = 0
    for index in range(call.end() - 1, len(text)):
        depth += {"(": 1, ")": -1}.get(text[index], 0)
        if depth == 0:
            return index == len(text) - 1
    return False


def _meas_ac_reduce_sign(card: Any, meas: MeasCard) -> Finding | None:
    words = [token.text for token in meas.body_tokens]
    if meas.analysis != "ac" or not words or words[0].casefold() not in _AC_REDUCTIONS:
        return None
    expression = " ".join(
        itertools.takewhile(lambda word: word.casefold() not in _MEAS_EXPRESSION_END, words[1:])
    )
    # A db() of a complex value is meas-db-complex's, whose message says this too.
    if not expression or _length_is_value(expression) or _takes_db_of_complex(expression):
        return None
    return Finding(
        rule="meas-ac-reduce-sign",
        severity="warning",
        line=card.line_start,
        subject=card.name or ".meas",
        message=MEAS_AC_REDUCE_MESSAGE,
        suggestion="Measure MAX or MIN of mag(V(out)) and convert it to dB yourself, or "
        "read the curve with ltspice-mcp's analysis.",
        evidence={"directive": card.body, "expression": expression},
    )


# --- op-step-last-only ------------------------------------------------------


def _op_step_last_only(cards: list[Any]) -> list[Finding]:
    """An .op deck with two or more .step lines: LTspice steps only the last
    one (recorded: log/op_step_two and log/op_step_two_swapped)."""
    heads = [(card, directive_head(card)) for card in cards if card.kind == "directive"]
    steps = [card for card, head in heads if head == ".step"]
    if len(steps) < 2 or not any(head == ".op" for _, head in heads):
        return []
    if any(head[1:] in EXCLUSIVE_ANALYSIS_KINDS for _, head in heads):
        return []
    return [
        Finding(
            rule="op-step-last-only",
            severity="warning",
            line=card.line_start,
            subject=".step",
            message="When .op is the deck's only analysis, LTspice steps only the last .step "
            "line and drops the others without a word in the log (recorded: log/op_step_two).",
            suggestion="Sweep one quantity with .dc (for example .dc temp 0 100 50) and step "
            "the other with .step.",
            evidence={"directive": card.body, "kept_line": steps[-1].line_start},
        )
        for card in steps[:-1]
    ]


# --- the tool ---------------------------------------------------------------

RULES = (
    "step-one-value",
    "meas-crossing-window",
    "meas-db-complex",
    "meas-ac-reduce-sign",
    "op-step-last-only",
)


def check_deck_text(netlist: str) -> dict[str, Any]:
    """Every finding of the rules on ``netlist``, in line order."""
    cards = lex_deck(netlist).cards
    findings: list[Finding] = []
    unread = 0
    for card in cards:
        if card.scope != ():
            continue
        if card.kind == "directive" and (found := _step_one_value(card)) is not None:
            findings.append(found)
        if card.kind != "meas":
            continue
        try:
            meas = MeasCard.from_card(card)
        except SpiceLexError:
            unread += 1
            continue
        for rule in (_meas_crossing_window, _meas_db_complex, _meas_ac_reduce_sign):
            if (found := rule(card, meas)) is not None:
                findings.append(found)
    findings.extend(_op_step_last_only(cards))
    findings.sort(key=lambda f: (f.line, RULES.index(f.rule)))
    reply: dict[str, Any] = {
        "simulator": SIMULATOR,
        "rules": list(RULES),
        "errors": sum(1 for f in findings if f.severity == "error"),
        "warnings": sum(1 for f in findings if f.severity == "warning"),
        "findings": [asdict(f) for f in findings],
    }
    if unread:
        reply["unread_meas_cards"] = unread
    return reply


DESCRIPTION = (
    "Check a SPICE deck for LTspice 26 behaviours that ltspice-mcp's own lint does not "
    "catch, each recorded on LTspice 26.1: errors LTspice stops on before the run "
    "(a .step that makes one step; a .meas WHEN/TRIG/TARG given FROM or TO) and "
    "warnings where it runs but gives another number than meant (db() of a complex "
    "value in an AC .meas; MAX/MIN/PP/AVG of a signed AC expression; two .step lines "
    "beside .op). Give the netlist text or a path to it. Runs nothing; use it before "
    "ltspice-mcp's run_experiments."
)
