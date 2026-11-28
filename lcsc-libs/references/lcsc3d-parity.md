# LCSC3D parity — rule by rule

The converter is our own code, but the conversion **logic** follows LCSC3D, which was
verified to produce symbols that open correctly in KiCad. This table is the audit: what
LCSC3D does, what we do, and how each rule is checked. Two entries are deliberate
improvements (marked *improved*).

Reference files read: `eda/easyeda_import.py` (source parsing) and `eda/kicad.py`
(target emission).

## Geometry

| Rule | LCSC3D | Here | Check |
|---|---|---|---|
| Canvas unit | `length(v) = v * UNIT`, UNIT = 10 mil | 0.254 mm | R0603 pads match KiCad's land pattern |
| Y axis (symbol) | `(head.y - y) * UNIT` | same | rendered SVGs look upright |
| Symbol origin | document head `x`/`y` | head origin, then **centre the body on (0,0)**, shift snapped to 1.27 mm | *improved*: body centre measured at (±0.000, ±0.000) mm for all 5 fixtures; pins still on the 1.27 mm grid |
| Y axis (footprint) | `(y - head.y) * UNIT` — KiCad footprints are Y-down like EasyEDA, so only the origin is removed (the IR's Y-up is negated back via `p(…, pcb=True)`) | same (`to_mm` does **not** negate Y) | C2827693 pad 1 lands on the bottom row, matching KiCad's own SOT-23-6; a Y-negation would mirror the package |
| Footprint origin | — | pad bounding-box centre | pad centres symmetric; R0603 ±0.7534 mm |
| Pin connection point | **the pin dot** (segment 1), header as fallback | same | `M315,185h10` and reversed paths give the same pin |
| Pin body end | endpoint farthest from the dot | same | far end lands on the body edge, gap 0.000 mm |
| Pin angle | `body - connection`: `dx>0→0, dx<0→180, dy>0→90, dy<0→270` | same | LQFP-48 = 24 × 0 + 24 × 180; matches KiCad `Device:D` (left 0, right 180) |
| Pin length | `abs(dx) + abs(dy)` | same | 2.54 mm on the fixtures |
| Pin drawing | `P` groups: header/path/name/number/inverted/clock | same | inverted/clock → `inverted`/`clock`/`inverted_clock` |
| Pin name/number source | `label[4]` / `designator[4]`, number falls back to `header[3]` | same | names and numbers render |
| Pin visibility | `header[1] == 'show'`, label/number `== '1'` | same | hidden pins get `(hide yes)` |
| Pin label size | `min(size, 1.27)` mm, hidden → **size 0** (no `hide` flag) | same | dense parts no longer collide |
| Pin electrical | `1→input, 2→output, 3→bidirectional, 4→power` | same, with `power_in` (the token KiCad accepts) | — |
| Rectangle | anchor `(x, y+h)`, size `(w, h)`; fill `background`; stroke from fields | same | R0603 body 5.08 × 2.032 mm |
| Stroke width/style | field width × UNIT, styles `0..3 → default/dash/dot/dash_dot` | same | emitted per shape |
| Circle | `C`: radius = field 3 for both axes | same | — |
| Ellipse | `E` with `rx != ry` → **tessellated polyline** | same (sagitta-based vertex count) | warning recorded |
| Polyline / polygon | `PL`/`PG` point list; `PG` is a polygon | same; `PG` gets its closing point | every `PG` in 18 recorded parts closes |
| Path (`PT`, `A`) | SVG path → contours, curves flattened | same; a `Z` closes the contour | C965839's 6 triangles, C163691's 4 arcs |
| Closing rule | append the first point when `PG`, or when the fill is not `none` | same (also for a path already closed by `Z`) | filled shapes end where they start |
| Curve flattening | Bézier and elliptical arcs sampled to a tolerance | same — 0.005 mm, sagitta-based arc step | arc end points exact to 1e-6; inductor humps bulge 4.25 units |
| Fill type | `background` if mean RGB ≥ 192 else `outline`, `none` when absent | same | — |
| Text | `(at x y rotation*10)`, justify mapped from start/end | same | — |
| Unsupported op | raises / records | skipped **with a warning**, never silent | manifest lists them |

Path parsing is the part that quietly loses geometry: taking only a command's end point
turns a curve into a straight line, and treating `PT` as decoration deletes the shape
outright. `A` and `PT` share a parser here, differing only in where their stroke block
starts (field 3 for `A`, field 2 for `PT`).

## Layers (footprint)

EasyEDA numbers **5/6 as paste and 7/8 as mask** — the reverse is an easy mistake, and
this converter had it backwards until the parity audit. Layer 99 is component shape
(`Dwgs.User`), 100/101 are component shape/mark (`F.Fab`).

| id | EasyEDA | KiCad |
|---|---|---|
| 1 / 2 | top/bottom copper | `F.Cu` / `B.Cu` |
| 3 / 4 | top/bottom silk | `F.SilkS` / `B.SilkS` |
| 5 / 6 | top/bottom **paste** | `F.Paste` / `B.Paste` |
| 7 / 8 | top/bottom **mask** | `F.Mask` / `B.Mask` |
| 10 | outline | `Edge.Cuts` |
| 12, 15 | documentation, mechanical | `Dwgs.User` |
| 13 / 14 | top/bottom assembly | `F.Fab` / `B.Fab` |
| 99 | component shape | `Dwgs.User` |
| 100 / 101 | component shape / mark | `F.Fab` |

## Pads and 3D placement (footprint)

Ported rule for rule from LCSC3D's `eda/easyeda_import.py`, `eda/kicad.py` and
`eda/eda_geometry.py`; the two deliberate deviations are marked.

| Rule | LCSC3D | Here | Check |
|---|---|---|---|
| Layer 11 (multilayer) | `all_copper`; plated pads are normal, SMD-only is refused | same, but SMD-on-11 warns and uses `F.Cu` instead of refusing | C2906289 shell pads, synthetic test |
| Slotted holes | `drill oval slot drill`, the pad `(at …)` takes the slot's angle | same; a slot shorter than its drill degrades to round with a warning | synthetic test |
| Pad margins | f[17] → paste, f[18] → solder mask, written verbatim | same, but margins beyond ±2 mm are dropped with a warning — C25804 carries a −393.7008-canvas-unit "paste margin" (−100 mm) that no land pattern means | synthetic test |
| `POLYGON` pads | contours recognised as rectangle/octagon/capsule become that native pad (`eda_geometry.pad_outline`) | same, except an octagon is emitted as custom copper with its outline — **KiCad 10.0.8 rejects the native octagon token** (`fp upgrade` exit 2, zero octagon pads in its own 50k-footprint library) | synthetic test; every synthetic case through `kicad-cli fp upgrade` |
| Custom-pad anchor | `polygon_anchor`: a circle wholly inside the copper, anchor doubles as the pad position for undrilled pads | same, ported verbatim; LCSC3D refuses unpromising contours, this warns and anchors anyway | synthetic test (L-shaped copper) |
| `HOLE` / `VIA` | unplated mounting pad / unnumbered plated pad | same | synthetic tests |
| Model placement | `c_origin` (rewritten from the model's own SVG outline when stale) + `c_rotation` + `z`; offset written in a Y-up frame, rotation negated; the raw origin is corrected by scanning the companion **OBJ** | same minus the OBJ scan (a second download this skill does not make — *deliberate deviation*, documented) | offset/rotate measured against `kicad-cli pcb export step` on probe boards; C25804's model lands `(rotate (xyz 0 0 -90))` |
| 3D frame | offset Y written as the IR's Y-up value, angles negated | same, derived independently in the Y-down canvas frame | probe boards: file `offset Y = −board Y`; C25804's Y-authored model lies along its X pads |

## Output format (differs on purpose)

LCSC3D writes KiCad 6/7-era stamps (`SYMBOL_VERSION 20211014`, `FOOTPRINT_VERSION
20240108`). This skill targets the installed **KiCad 10.0.8**: `20251024` for symbols,
`20260206` for footprints, `(hide yes)` as a child token, `(fill yes|no)` for footprint
graphics, `(embedded_fonts no)` per symbol. KiCad 10 accepts both, but only one is
native.

## Verification commands

```bash
python scripts/lcsc_libs.py selftest            # 32 offline geometry/writer checks
pytest tests -q                                 # offline tests (fixtures + synthetic records)
kicad-cli sym upgrade --output out lib.kicad_sym   # parse (from a shell, not Python)
kicad-cli sym export svg --output out lib.kicad_sym
kicad-cli fp  upgrade --output out dir.pretty
```

Current state: all eight fixture libraries parse and render; every pin's far end sits on
the body edge (0.000 mm); bodies centred at (0, 0); every `PT`/`A`/`PG` shape in the 18
recorded parts reaches the output (41 shapes on the MOSFET, 16 on the dual LED, 4 arcs on
the inductor). Footprints keep EasyEDA's Y-down orientation (no mirror), convert the
`RECT` body outline, `ARC` pin-1 marker and `TEXT`, scale `CIRCLE` radius/width as canvas
units, double the EasyEDA hole radius into KiCad's `(drill …)` diameter, honour slots,
margins, `HOLE`/`VIA` records, polygon recognition with inside anchors, and place the
3D model from its own record.
