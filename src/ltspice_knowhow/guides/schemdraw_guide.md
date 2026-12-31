# schemdraw <-> SPICE and LTspice guide

Notes on drawing circuits with [schemdraw](https://schemdraw.readthedocs.io/)
and converting them to a netlist or an LTspice `.asc` sheet. For schemdraw's
own API and element catalog, read the schemdraw documentation; this page
covers only what matters for conversion.

## Converter API

A drawing becomes a netlist first, and the netlist becomes a sheet:

```python
from ltspice_knowhow.conversion import netlist_to_asc, schemdraw_to_netlist

script = """
import schemdraw
import schemdraw.elements as elm

with schemdraw.Drawing(show=False) as d:
    elm.SourceV().up().label('V1 AC 1')
    elm.Resistor().right().label('R1 1k')
    elm.Capacitor().down().label('C1 1u')
    elm.Line().left()
    elm.Ground()
    elm.Label().at((0, 5)).label('.ac dec 20 1 100k')
"""
netlist = schemdraw_to_netlist(script, "rc")
asc_text = netlist_to_asc(netlist)
```

`netlist` is:

```text
* rc
V1 1 0 AC 1
R1 1 2 1k
C1 2 0 1u
.ac dec 20 1 100k
.end
```

- `schemdraw_to_netlist(script, title)` runs the script and reads its last
  drawing. Run only scripts you trust.
- `ltspice_knowhow.parser.schemdraw_to_cir.schemdraw_to_cir(drawing, title)`
  reads a `schemdraw.Drawing` object you already have; it is a short form of
  `SchemdrawToCir().convert(drawing, title)`.
- `netlist_to_schemdraw(netlist, name)` writes a drawing script. The script
  carries the whole netlist in hidden labels, so converting it back returns
  the same elements and node names.
- Compare results with `ltspice_knowhow.topology` signatures rather than by
  node names.

## What is read from a drawing

Points at the same place, or joined by lines, are one node; `elm.Ground()`
makes it node `0`. The other nodes are numbered, and net names written in
visible labels are not kept.

| schemdraw element | Line | First node |
|---|---|---|
| `Resistor`, `Capacitor`, `Inductor`, `Inductor2` and their variable forms | R / C / L | `start` |
| `Diode`, `Schottky`, `Zener`, `LED` | D | `start` (anode) |
| `SourceV`, `SourceSin`, `SourcePulse`, `SourceSquare`, `SourceRamp`, `SourceTriangle` | V | `end` (drawn `+`) |
| `BatteryCell`, `Battery`, `BatteryDouble` | V | `start` (long plate) |
| `SourceI` | I | `start` (the arrow is the current through the source) |
| `BjtNpn`, `BjtPnp` | Q | collector, base, emitter |
| `NFet`, `PFet` | M | drain, gate, source; the body is tied to the source |
| `JFetN`, `JFetP` | J | drain, gate, source |
| `Opamp` | X | `in1`, `in2`, `out` |

So `elm.SourceI().up()` from ground drives its current into the upper node:
`I1 0 1 ...`. The waveform drawn on a source is only a picture; write the
value, such as `SINE(0 1 1k)`, in its label. Another part between two points
(`Fuse`, `Crystal`, ...) is left out and named in a `* WARNING:` line.

## Labels

- Name and value in one label, `'R1 1k'`, or in two:
  `.label('R7').label('2k', loc='bottom')`. A part without a name is
  numbered.
- Without a value, R, C and L get `1` and a V or I source gets `DC 1`.
- Values are copied as written, so use SPICE suffixes (`1k`, `1u`, `1Meg`).
- A directive such as `.tran 10m` goes in a label of its own, one per line.

## Coordinates in generated drawings

`netlist_to_schemdraw` draws the layout of `netlist_to_asc` with 1 schemdraw
unit = 32 LTspice units and the Y axis turned (up in schemdraw, down in
LTspice). In the other direction only the connections are used:
`netlist_to_asc` lays the circuit out anew.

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
7. Set the direction of every part explicitly; it decides which node of a
   source or a diode comes first.
