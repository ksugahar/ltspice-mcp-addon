# LTspice `.asc` and SPICE netlist format guide

Working notes for programmatic `.asc` generation and `.cir` <-> `.asc`
conversion. Coordinates are LTspice schematic units ("pixels"); the
schematic grid is 16 units.

## Symbol pin positions

`(x, y)` is the placement coordinate written on the `SYMBOL` line; the pins
are where wires must end. The first pin is the first node of the element: `+`
of `voltage`, the anode of `diode`, and the tail of the arrow of `current`.

| Symbol | Rotation | First pin | Second pin |
|---|---|---|---|
| `res`, `ind`, `ind2` | R0 | `(x+16, y+16)` | `(x+16, y+96)` |
| `res`, `ind`, `ind2` | R90 | `(x-16, y+16)` | `(x-96, y+16)` |
| `res`, `ind`, `ind2` | R180 | `(x-16, y-16)` | `(x-16, y-96)` |
| `res`, `ind`, `ind2` | R270 | `(x+16, y-16)` | `(x+96, y-16)` |
| `cap`, `diode` | R0 | `(x+16, y)` | `(x+16, y+64)` |
| `cap`, `diode` | R90 | `(x, y+16)` | `(x-64, y+16)` |
| `cap`, `diode` | R180 | `(x-16, y)` | `(x-16, y-64)` |
| `cap`, `diode` | R270 | `(x, y-16)` | `(x+64, y-16)` |
| `voltage` | R0 | `(x, y+16)` | `(x, y+96)` |
| `voltage` | R90 | `(x-16, y)` | `(x-96, y)` |
| `voltage` | R180 | `(x, y-16)` | `(x, y-96)` |
| `voltage` | R270 | `(x+16, y)` | `(x+96, y)` |
| `current` | R0 | `(x, y)` | `(x, y+80)` |
| `current` | R90 | `(x, y)` | `(x-80, y)` |
| `current` | R180 | `(x, y)` | `(x, y-80)` |
| `current` | R270 | `(x, y)` | `(x+80, y)` |

Rotation turns a pin offset clockwise: `(dx, dy)` at R0 is `(-dy, dx)` at
R90, `(-dx, -dy)` at R180 and `(dy, -dx)` at R270. The mirrored forms `M0` to
`M270` negate the x offset after the rotation. Read the pins of any other
symbol from the `PIN` lines of its `.asy` file.

### Coordinate system

- The LTspice Y axis points **down** (schemdraw's points up).
- Snap every coordinate to the nearest multiple of 16.
- Drawings from `netlist_to_schemdraw` use 1 schemdraw unit = 32 LTspice units.

## `.asc` file structure

An `.asc` file is plain text: Latin-1, or UTF-16 LE without a byte order mark
when it holds a character Latin-1 lacks. LTspice does not read UTF-8 sheets
as such (`10µ` in UTF-8 becomes 10), and a sheet with a byte order mark gives
no netlist. The header is `Version 4` (or `Version 4.1`) followed by
`SHEET 1 <width> <height>`; 880x680, 1600x680 and 2844x1336 are typical sheet
sizes.

### Elements

`WIRE x1 y1 x2 y2`
: Axis-aligned wire. Wires meeting at the same coordinate are electrically
  joined. Negative coordinates are valid.

`FLAG x y <netname>`
: Net label. `0` is ground; several `FLAG ... 0` lines are allowed. Any other
  name creates a named net (`out`, `+V`, ...). Nets with the same flag name are
  connected even without a drawn wire, which is how supply pins are usually
  wired.

`IOPIN x y <In|Out|BiDir>`
: Port marker; follows the `FLAG` at the same point.

`SYMBOL <name> x y <rotation>`
: Component placement. Built-in names have no path (`res`, `cap`, `ind`,
  `current`, `voltage`); library symbols use a backslash subdirectory
  (`opamps\<part>`). Rotations are `R0 R90 R180 R270` and mirrored
  `M0 M90 M180 M270`. R0 is vertical; R90 is rotated 90 degrees clockwise.

`WINDOW <num> x y <alignment> <size>`
: Placement of a displayed attribute of the preceding `SYMBOL`. `num` is
  0 = InstName, 3 = Value, 123 = Value2/SpiceLine, 39 = SpiceLine2. The alignment
  `Invisible` hides the text.

`SYMATTR <attribute> <value>`
: Attribute of the preceding `SYMBOL`, after its `WINDOW` lines: `InstName`,
  `Value`, `Value2` (continuation of a long value), `SpiceModel`, `SpiceLine`,
  `SpiceLine2`, `Prefix`, `Def_Sub`.

`TEXT x y <alignment> <size> !<directive>` / `TEXT ... ;<comment>`
: `!` marks a SPICE directive, `;` a comment. A literal `\n` inside the text
  separates lines of a multi-line directive block.

`LINE`, `RECTANGLE`, `CIRCLE`, `ARC`
: Optional graphics; they carry no electrical meaning.

### Ordering convention

LTspice writes: `Version`, `SHEET`, all `WIRE` lines, all `FLAG` lines (each
`IOPIN` after its `FLAG`), each `SYMBOL` block with its `WINDOW` and
`SYMATTR` lines, then `TEXT` lines. Readers should not depend on this order,
but writers that follow it produce diffs that are easy to review.

### Minimal example (RC low-pass written by the converter)

From the netlist

```text
* RC low-pass
V1 in 0 AC 1
R1 in out 1k
C1 out 0 1u
.ac dec 20 1 100k
.end
```

`netlist_to_asc` writes

```text
Version 4
SHEET 1 880 680
WIRE 32 176 32 192
WIRE 176 176 176 192
WIRE 32 48 32 96
WIRE 32 48 64 48
WIRE 144 48 176 48
WIRE 176 48 176 112
WIRE 176 48 192 48
FLAG 32 192 0
FLAG 176 192 0
FLAG 48 48 in
FLAG 192 48 out
SYMBOL voltage 32 80 R0
WINDOW 0 42 42 Left 2
WINDOW 3 42 70 Left 2
SYMATTR InstName V1
SYMATTR Value AC 1
SYMBOL res 48 64 R270
WINDOW 0 50 38 VRight 2
WINDOW 3 -18 38 VRight 2
SYMATTR InstName R1
SYMATTR Value 1k
SYMBOL cap 160 112 R0
WINDOW 0 42 18 Left 2
WINDOW 3 42 46 Left 2
SYMATTR InstName C1
SYMATTR Value 1u
TEXT 0 272 Left 2 !.ac dec 20 1 100k
```

## SPICE netlist (`.cir` / `.net` / `.sp`)

The first line is always the title and is never simulated; start a generated
netlist with a `*` comment line so that a component is not swallowed as the
title. Node `0` (or `GND`) is ground. The first letter of an element name
selects its type:

| Prefix | Element | Line |
|---|---|---|
| R | resistor | `R<name> n+ n- value` |
| C | capacitor | `C<name> n+ n- value [IC=v]` |
| L | inductor | `L<name> n+ n- value [IC=i]` |
| V / I | independent source | `V<name> n+ n- value_or_spec` |
| D | diode | `D<name> anode cathode model` |
| Q | BJT | `Q<name> C B E [S] model` |
| M | MOSFET | `M<name> D G S B model` |
| J | JFET | `J<name> D G S model` |
| X | subcircuit instance | `X<name> nodes... subckt [key=value ...]` |
| E / G | VCVS / VCCS | `E<name> n+ n- nc+ nc- gain` |
| F / H | CCCS / CCVS | `F<name> n+ n- vname gain` |
| K | inductor coupling | `K<name> L1 L2 coefficient` |
| B | behavioral source | `B<name> n+ n- V=expr` or `I=expr` |
| S | voltage-controlled switch | `S<name> n+ n- nc+ nc- model` |

Source specifications: `DC` value, `AC mag [phase]`,
`SINE(offset amplitude freq ...)`, `PULSE(V1 V2 Tdelay Trise Tfall Ton Tperiod)`,
`PWL(t1 v1 t2 v2 ...)`.

Common directives: `.tran`, `.ac dec|oct|lin n fstart fstop`, `.dc`, `.op`,
`.noise`, `.param`, `.step`, `.meas`, `.include` / `.lib`, `.model`,
`.subckt ... .ends`, `.end`. For their LTspice-specific
semantics, read the LTspice help.

## Mapping netlist elements to `.asc`

| Netlist | `.asc` |
|---|---|
| R / C / L | `res` / `cap` / `ind` (`ind2` when coupled) |
| V / I | `voltage` / `current` |
| D | `diode` |
| Q (NPN / PNP) | `npn` / `pnp` |
| M (NMOS / PMOS) | `nmos` / `pmos` |
| J (N / P) | `njf` / `pjf` |
| E / G | `e` / `g` |
| X | the subcircuit's own symbol |
| K | a `TEXT ... !K...` directive |
| directives | `TEXT ... !<directive>` |

A `.cir` -> `.asc` converter needs a placement strategy:

1. Parse components and nodes and build the node adjacency graph.
2. Place ground at the bottom, sources on the left, outputs on the right, and
   internal nodes so that crossings stay few.
3. Choose each component's rotation from its terminal positions and compute
   the `SYMBOL` coordinate from the pin table above.
4. Draw wires from terminals to node points.
5. Add `FLAG 0` for ground and named `FLAG`s for every user-named node, so
   that a round trip recovers node names rather than LTspice's `N00x`
   numbering.
6. Emit directives as `TEXT` lines.

## Value formatting

SPICE suffixes are case-insensitive, so `M` means milli; mega is `Meg`.

| Value | Suffix | Value | Suffix |
|---|---|---|---|
| 1e12 | `T` | 1e-3 | `m` |
| 1e9 | `G` | 1e-6 | `u` |
| 1e6 | `Meg` | 1e-9 | `n` |
| 1e3 | `k` | 1e-12 | `p` |
| 1 | (none) | 1e-15 | `f` |
