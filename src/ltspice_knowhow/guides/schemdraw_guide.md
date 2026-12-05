# schemdraw <-> LTspice guide

Notes on drawing circuits with [schemdraw](https://schemdraw.readthedocs.io/)
and converting them to LTspice `.asc` with
`ltspice_knowhow.parser.schemdraw_to_ltspice`. For schemdraw's own API and element
catalog, read the schemdraw documentation; this page covers only what matters
for conversion.

## Coordinate conversion

| | schemdraw | LTspice |
|---|---|---|
| Y axis | up | down |
| Units | abstract (default element length 3) | schematic units, 16-unit grid |

`SchemdrawToLTSpice(scale=64, y_offset=192)` maps a schemdraw point
`(sx, sy)` to

```text
lx = sx * scale
ly = 2 * y_offset - sy * scale
```

and snaps both to the 16-unit grid. With the defaults, schemdraw `(0, 0)`
lands at LTspice `(0, 384)` and `(0, 3)` at `(0, 192)`.

## Direction -> rotation

`get_rotation_from_direction(start, end)` compares `|dx|` and `|dy|`:

| schemdraw direction | LTspice rotation |
|---|---|
| right (`dx > 0`) | R90 |
| left (`dx < 0`) | R270 |
| down (`dy < 0`) | R0 |
| up (`dy > 0`) | R180 |

R0 is the vertical symbol with terminal 1 on top, so an element drawn
downward (start above end) is R0. The R90 anchor sits on the right terminal;
the converter accounts for this through the anchor tables in
`ltspice_format_guide.md`.

## Converter API

```python
from ltspice_knowhow.parser.schemdraw_to_ltspice import (
    SchemdrawToLTSpice,
    convert_schemdraw_element,
)

conv = SchemdrawToLTSpice()
conv.add_current_source("I1", "AC 1", (0, 0), (0, 3))
conv.add_resistor("R1", 1e3, (0, 3), (3, 3))
conv.add_capacitor("C1", 1e-6, (3, 3), (3, 0))
conv.add_wire((0, 0), (3, 0))
conv.add_ground((0, 0))
conv.add_label((3, 3), "out", is_output=True)
conv.add_spice_directive(0, 512, ".ac dec 100 1 100k")
asc_text = conv.generate_asc(sheet_width=1600, sheet_height=680)
```

- Passive parts take float values (`1e3`); sources take strings (`"AC 1"`).
- For sources, `start` is the negative terminal and `end` the positive one.
- `convert_schemdraw_element(conv, element, name, value)` reads
  `element.absanchors['start'|'end']` from a placed schemdraw element and
  dispatches on its class name (`Resistor`, `Inductor`/`Inductor2`,
  `Capacitor`/`Capacitor2`, `SourceI`, `SourceV`, `Line`).
- Zero-length wires and exact duplicates (same endpoints in the same order)
  are dropped; values are formatted with SPICE
  suffixes (`1k`, `1u`, `1Meg`).

For netlist-level conversion use `ltspice_knowhow.conversion`
(`netlist_to_schemdraw`, `schemdraw_to_netlist`, `netlist_to_asc`,
`asc_to_netlist`), and compare results with `ltspice_knowhow.topology` signatures
rather than by node names.

## Pitfalls when drawing for conversion

1. Always add a ground: LTspice needs node `0`, and a drawing without
   `elm.Ground()` converts to a floating circuit.
2. Pass element instances, not classes: `elm.Dot()`, not `elm.Dot`.
3. Label locations (`loc='top'`, `'left'`, ...) are relative to the drawing
   direction, so they look rotated on vertical elements. They do not affect
   conversion.
4. In scripts and servers select a non-interactive matplotlib backend
   (`matplotlib.use('Agg')`) before importing schemdraw, or use schemdraw's
   SVG backend.
5. Inside `with schemdraw.Drawing() as d:` elements are added automatically;
   reading an anchor such as `R.end` places a pending element immediately.
6. Branch with `d.push()` / `d.pop()` (or `with d.hold():`): put an
   `elm.Dot()` on the junction, push, draw the branch, pop, and continue on
   the main path. Parallel parts and pi/T networks follow this pattern.
7. Sources default to a vertical direction, while passives default to the
   right; set the direction explicitly so that the rotation mapping above is
   predictable.
8. Keep the sheet height large enough for every component: 400-680 suffices
   for small circuits.
