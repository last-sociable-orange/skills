"""Footprint geometry from an EasyEDA package document.

Units are canvas units (10 mil). The footprint is translated so the centre of the pad
bounding box sits on the origin, which is KiCad's convention.

EasyEDA footprints and KiCad footprints both grow Y downwards (PCB top view), so only
the head origin is subtracted — no Y negation, unlike the symbol (which is Y-up in
KiCad). Every measure in the document, ``CIRCLE`` radius/width included, is a canvas
unit and is scaled by ``UNIT_MM``.

Pads follow LCSC3D rule for rule: a slotted hole's length is field 13 with its centre
line in field 14 (doubled into KiCad's ``(drill oval …)``), the paste/solder-mask
margins are fields 17/18, a ``POLYGON`` contour that is really a rectangle, octagon or
capsule becomes that native pad, and a truly custom contour keeps its copper outline
with an anchor that lies wholly inside it. ``HOLE`` records become unplated mounting
pads, ``VIA`` records unnumbered plated pads. One EasyEDA detail is handled the way
LCSC3D handles it: layer 11 is multilayer, and a plated pad there is a normal
through-hole (``*.Cu``), not a warning.

One detail is recorded as an assumption because only a visual check in KiCad can
settle it: layer ids ``100``/``101`` carry manufacturing/assembly drawing and are
mapped to ``F.Fab`` so they never pollute the silkscreen.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from .document import Record, numbers, parse_records
from .model3d import Model3D, parse_model
from .pad_geometry import pad_outline
from .symbol import path_contours

UNIT_MM = 0.254

#: EasyEDA footprint layer id -> KiCad layer. Mirrors LCSC3D's map, including its
#: ordering: 5/6 are **paste**, 7/8 are **mask**, 99 is component shape (Dwgs.User),
#: 100/101 are component shape/mark (F.Fab).
LAYERS = {
    "1": "F.Cu",
    "2": "B.Cu",
    "3": "F.SilkS",
    "4": "B.SilkS",
    "5": "F.Paste",
    "6": "B.Paste",
    "7": "F.Mask",
    "8": "B.Mask",
    "10": "Edge.Cuts",
    "12": "Dwgs.User",
    "13": "F.Fab",
    "14": "B.Fab",
    "15": "Dwgs.User",
    "99": "Dwgs.User",
    "100": "F.Fab",
    "101": "F.Fab",
}


@dataclass(frozen=True)
class Pad:
    number: str
    shape: str
    x: float
    y: float
    width: float
    height: float
    rotation: float
    layer: str
    hole: float
    points: tuple[tuple[float, float], ...] = ()
    slot: float = 0.0            # canvas length of the plated slot, 0 for a round hole
    slot_angle: float = 0.0     # absolute slot orientation in degrees
    paste_margin: float = 0.0    # millimetres, already clamped sane
    solder_margin: float = 0.0   # millimetres, already clamped sane
    mechanical: bool = False     # HOLE record: unplated mounting pad

    @property
    def plated(self) -> bool:
        return self.hole > 0

    @property
    def kind(self) -> str:
        if self.mechanical:
            return "np_thru_hole"
        return "thru_hole" if self.plated else "smd"

    def kicad_shape(self) -> str:
        shape = self.shape.upper()
        if shape in {"ELLIPSE", "OVAL", "CIRCLE"}:
            return "circle" if abs(self.width - self.height) < 1e-6 else "oval"
        if shape in {"POLYGON", "OCTAGON"}:
            # KiCad 10.0.8 rejects a native octagon pad token, so both stay
            # custom copper carrying their outline.
            return "custom"
        return "rect"


@dataclass(frozen=True)
class Track:
    width: float
    layer: str
    points: tuple[tuple[float, float], ...]


@dataclass(frozen=True)
class Circle:
    cx: float
    cy: float
    radius_mm: float
    width_mm: float
    layer: str
    fill: str = "none"


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    width: float
    height: float
    layer: str
    stroke_width: float
    filled: bool


@dataclass(frozen=True)
class Text:
    text: str
    x: float
    y: float
    angle: float
    size: float
    width: float
    layer: str
    mirrored: bool = False
    visible: bool = True


@dataclass(frozen=True)
class Region:
    layer: str
    points: tuple[tuple[float, float], ...]
    fill: str = "solid"


@dataclass
class Footprint:
    name: str
    pads: list[Pad] = field(default_factory=list)
    tracks: list[Track] = field(default_factory=list)
    circles: list[Circle] = field(default_factory=list)
    regions: list[Region] = field(default_factory=list)
    rects: list[Rect] = field(default_factory=list)
    texts: list[Text] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    offset: tuple[float, float] = (0.0, 0.0)
    model: Model3D | None = None

    def bounds(self) -> tuple[float, float, float, float] | None:
        """Pad bounding box in canvas units."""
        if not self.pads:
            return None
        left = min(pad.x - pad.width / 2 for pad in self.pads)
        right = max(pad.x + pad.width / 2 for pad in self.pads)
        top = min(pad.y - pad.height / 2 for pad in self.pads)
        bottom = max(pad.y + pad.height / 2 for pad in self.pads)
        return left, top, right, bottom

    def to_mm(self, x: float, y: float) -> tuple[float, float]:
        ox, oy = self.offset
        # EasyEDA and KiCad footprints both grow Y downwards (screen/PCB top view),
        # so only the origin is removed — no Y negation, unlike the symbol.
        return ((x - ox) * UNIT_MM, (y - oy) * UNIT_MM)

    def pad_centres_mm(self) -> list[tuple[str, float, float, float, float, float]]:
        return [
            (pad.number, *self.to_mm(pad.x, pad.y), pad.width * UNIT_MM,
             pad.height * UNIT_MM, pad.rotation)
            for pad in self.pads
        ]


def _num(record: Record, index: int) -> float:
    try:
        return float(record.field(index))
    except (TypeError, ValueError):
        return 0.0


def _pairs(text: str) -> tuple[tuple[float, float], ...]:
    values = numbers(text)
    return tuple((values[i], values[i + 1]) for i in range(0, len(values) - 1, 2))


#: A pad margin wider than this is garbage in the record, not a real expansion
#: (C25804 carries a paste "margin" of -393.7008 canvas units = -100 mm).
_MARGIN_LIMIT_MM = 2.0


def _margin(record: Record, index: int, label: str, number: str,
            warnings: list[str]) -> float:
    value = _num(record, index) * UNIT_MM
    if value and abs(value) > _MARGIN_LIMIT_MM:
        warnings.append(
            f"pad {number or '(unnumbered)'} has an implausible {label} margin "
            f"{value:.3f} mm, dropped")
        return 0.0
    return value


def parse_footprint(result: dict) -> Footprint | None:
    package = result.get("packageDetail") or {}
    records = parse_records(package.get("dataStr"))
    if not records:
        return None
    footprint = Footprint(name=str(package.get("title") or "").strip())

    for record in records:
        op = record.op
        if op == "PAD":
            number = record.field(8).strip()
            layer_id = record.field(6).strip()
            hole = _num(record, 9)
            layer = LAYERS.get(layer_id)
            if layer not in {"F.Cu", "B.Cu"}:
                # EasyEDA layer 11 is multilayer (all copper). A plated pad there
                # is a normal through-hole and writes (*.Cu *.Mask) whatever this
                # value is, so it is not a warning (LCSC3D calls it all_copper).
                if layer_id == "11" and hole > 0:
                    layer = "F.Cu"
                else:
                    layer = "F.Cu"
                    if layer_id:
                        footprint.warnings.append(
                            f"pad {number or '(unnumbered)'} had layer id {layer_id}, used F.Cu")
            shape = record.field(1, "RECT").upper()
            x, y = _num(record, 2), _num(record, 3)
            width, height = _num(record, 4), _num(record, 5)
            rotation = _num(record, 11)
            points = _pairs(record.field(10))
            if shape == "POLYGON" and len(points) >= 3:
                outline = pad_outline(points, rotation)
                if outline is None:
                    footprint.warnings.append(
                        f"pad {number or '(unnumbered)'} polygon contour is invalid, emitted as recorded")
                elif outline.shape:
                    # A contour that is really a rectangle/octagon/capsule becomes
                    # that native pad — LCSC3D's recognition rule. The cleaned
                    # contour is kept too: KiCad 10 rejects a native octagon pad,
                    # so the writer emits one as custom copper instead.
                    shape = outline.shape
                    width, height = outline.size
                    rotation = outline.rotation
                    points = outline.vertices
                    if hole > 0:
                        if math.hypot(outline.center[0] - x, outline.center[1] - y) > 0.04:
                            footprint.warnings.append(
                                f"pad {number or '(unnumbered)'} copper centre is offset "
                                "from its hole, emitted at the hole")
                    else:
                        x, y = outline.center
                else:
                    # Truly custom copper: keep the cleaned contour for the writer.
                    points = outline.vertices
            slot = _num(record, 13)
            slot_angle = 0.0
            if slot > 0:
                line = _pairs(record.field(14))
                if len(line) == 2:
                    a, b = line
                    slot_angle = math.degrees(math.atan2(a[1] - b[1], b[0] - a[0]))
                else:
                    footprint.warnings.append(
                        f"pad {number or '(unnumbered)'} has a slot without a centre line, emitted round")
                    slot = 0.0
            footprint.pads.append(Pad(
                number=number,
                shape=shape,
                x=x,
                y=y,
                width=width,
                height=height,
                rotation=rotation,
                layer=layer,
                hole=hole,
                points=points,
                slot=slot,
                slot_angle=slot_angle,
                paste_margin=_margin(record, 17, "paste", number, footprint.warnings),
                solder_margin=_margin(record, 18, "solder mask", number, footprint.warnings),
            ))
        elif op == "HOLE":
            # Locating hole: unplated, no pin number (LCSC3D: mechanical_hole).
            radius = _num(record, 3)
            if radius <= 0:
                footprint.warnings.append("HOLE record has no diameter, skipped")
            else:
                footprint.pads.append(Pad(
                    number="", shape="CIRCLE", x=_num(record, 1), y=_num(record, 2),
                    width=radius * 2, height=radius * 2, rotation=0.0,
                    layer="F.Cu", hole=radius, mechanical=True))
        elif op == "VIA":
            # A library via keeps its copper ring as an unnumbered plated pad;
            # its net belongs to the board, not the footprint (LCSC3D's rule).
            diameter, drill = _num(record, 3), _num(record, 5)
            if diameter > 0 and drill > 0:
                footprint.pads.append(Pad(
                    number="", shape="CIRCLE", x=_num(record, 1), y=_num(record, 2),
                    width=diameter, height=diameter, rotation=0.0,
                    layer="F.Cu", hole=drill))
            else:
                footprint.warnings.append("VIA record is missing sizes, skipped")
        elif op == "TRACK":
            points = _pairs(record.field(4))
            if len(points) >= 2:
                footprint.tracks.append(Track(
                    width=_num(record, 1) * UNIT_MM,
                    layer=LAYERS.get(record.field(2).strip(), "F.SilkS"),
                    points=points,
                ))
        elif op == "CIRCLE":
            radius_raw = _num(record, 3)
            width_raw = _num(record, 4)
            layer_id = record.field(5).strip()
            # Radius and stroke width are canvas units, like every other measure in
            # the document (LCSC3D scales them by UNIT). EasyEDA layer 101 marks are
            # filled when the stroke is at least the diameter.
            filled = layer_id == "101" and width_raw >= 2 * radius_raw
            footprint.circles.append(Circle(
                cx=_num(record, 1),
                cy=_num(record, 2),
                radius_mm=radius_raw * UNIT_MM,
                width_mm=(width_raw * UNIT_MM) or 0.15,
                layer=LAYERS.get(layer_id, "F.Fab"),
                fill="#000000" if filled else "none",
            ))
        elif op == "SOLIDREGION":
            points = _pairs(record.field(3))
            if len(points) >= 3:
                footprint.regions.append(Region(
                    layer=LAYERS.get(record.field(1).strip(), "F.Fab"),
                    points=points,
                    fill=record.field(4) or "solid",
                ))
        elif op == "RECT":
            filled = record.field(9).strip().casefold() != "none"
            footprint.rects.append(Rect(
                x=_num(record, 1),
                y=_num(record, 2),
                width=_num(record, 3),
                height=_num(record, 4),
                layer=LAYERS.get(record.field(5).strip(), "F.SilkS"),
                stroke_width=_num(record, 8) * UNIT_MM,
                filled=filled,
            ))
        elif op == "ARC":
            width_mm = _num(record, 1) * UNIT_MM
            layer = LAYERS.get(record.field(2).strip(), "F.SilkS")
            contours = path_contours(record.field(4))
            if not contours:
                footprint.warnings.append("ARC record has no usable path")
            for contour in contours:
                if len(contour) >= 2:
                    footprint.tracks.append(Track(
                        width=width_mm,
                        layer=layer,
                        points=contour,
                    ))
        elif op == "TEXT":
            text = record.field(10)
            if text:
                footprint.texts.append(Text(
                    text=text,
                    x=_num(record, 2),
                    y=_num(record, 3),
                    angle=_num(record, 5),
                    size=(_num(record, 9) * UNIT_MM) or 1.0,
                    width=(_num(record, 4) * UNIT_MM) or 0.15,
                    layer=LAYERS.get(record.field(7).strip(), "F.SilkS"),
                    mirrored=record.field(6).strip() in ("1", "true"),
                    visible=record.field(13).strip() == "1",
                ))
        elif op == "SVGNODE":
            # 3D reference, handled by easyeda.model3d.
            pass
        else:
            footprint.warnings.append(f"skipped unsupported footprint op {op!r}")

    if not footprint.pads:
        footprint.warnings.append("the footprint has no pads")
    bounds = footprint.bounds()
    if bounds is not None:
        footprint.offset = ((bounds[0] + bounds[2]) / 2.0, (bounds[1] + bounds[3]) / 2.0)
    footprint.model = parse_model(records)
    return footprint


def distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])
