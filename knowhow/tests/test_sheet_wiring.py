"""Wires stay clear of ground symbols, and wiring again takes crossings away."""
from __future__ import annotations

from ltspice_knowhow.parser import sheet_layout as layout
from ltspice_knowhow.parser.sheet_layout import Part, Shape

LEFT = Shape(((0, 16),), "L", (0, 0, 64, 32), ("R0",))
RIGHT = Shape(((64, 16),), "R", (0, 0, 64, 32), ("R0",))
UP = Shape(((32, 0),), "U", (0, 0, 64, 32), ("R0",))
DOWN = Shape(((32, 32),), "D", (0, 0, 64, 32), ("R0",))


def test_no_grid_point_under_a_ground_symbol_is_free() -> None:
    for shape in (LEFT, RIGHT, UP, DOWN):
        router = layout._Router([Part(shape, ("0",), "X1", "")], [layout.Placed()])
        (x, y, _name) = router.flags[0]
        dx, dy = layout._STEP[shape.faces]
        # The symbol is 18 long: its next grid point is within it.
        assert (x + 16 * dx, y + 16 * dy) in router.blocked, shape.faces


def test_rewiring_never_adds_a_crossing_and_keeps_the_nodes() -> None:
    parts = [Part(layout.SHAPES["res"], (f"n{i % 4}", f"n{(i * 3 + 1) % 5}"), f"R{i}", "1k")
             for i in range(8)]
    draft = layout._draft(parts, 0, 48)
    assert draft is not None
    before = draft.score()
    draft.router.rewire(draft.groups)
    assert draft.score()[:2] <= before[:2]
    assert layout._finish(parts, draft) is not None
