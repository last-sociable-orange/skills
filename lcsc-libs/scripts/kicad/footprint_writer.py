"""Emit a native KiCad 10 footprint (``.kicad_mod``) for one part.

Grammar from the installed KiCad 10.0.8 libraries: ``(version 20260206)``, properties
carrying ``(layer …)`` and ``(effects …)``, ``(attr smd)``, ``(pad … smd|thru_hole …)``,
and ``(embedded_fonts no)`` before the model block.
"""

from __future__ import annotations

import itertools
import math

from easyeda import footprint as easyfp
from easyeda.model3d import placement_rotation
from easyeda.pad_geometry import PAD_TOLERANCE, polygon_anchor

from kicad.sexpr import (
    FOOTPRINT_VERSION,
    GENERATOR,
    GENERATOR_VERSION,
    indent,
    n,
    q,
)

_SILK_WIDTH = 0.12
_TEXT_SIZE = 1.0


def _effects(level: int, *, size: float = _TEXT_SIZE, thickness: float = 0.15) -> list[str]:
    return [
        f"{indent(level)}(effects",
        f"{indent(level + 1)}(font",
        f"{indent(level + 2)}(size {n(size)} {n(size)})",
        f"{indent(level + 2)}(thickness {n(thickness)})",
        f"{indent(level + 1)})",
        f"{indent(level)})",
    ]


def _property(level: int, name: str, value: str, x: float, y: float, layer: str) -> list[str]:
    lines = [f"{indent(level)}(property {q(name)} {q(value)}"]
    lines.append(f"{indent(level + 1)}(at {n(x)} {n(y)} 0)")
    lines.append(f"{indent(level + 1)}(layer {q(layer)})")
    lines.extend(_effects(level + 1))
    lines.append(f"{indent(level)})")
    return lines


def _stroke(level: int, width: float) -> list[str]:
    return [
        f"{indent(level)}(stroke",
        f"{indent(level + 1)}(width {n(width)})",
        f"{indent(level + 1)}(type solid)",
        f"{indent(level)})",
    ]


def _layers_for(kind: str, layer: str) -> str:
    if kind in {"thru_hole", "np_thru_hole"}:
        return '"*.Cu" "*.Mask"'
    if layer == "B.Cu":
        return '"B.Cu" "B.Paste" "B.Mask"'
    return '"F.Cu" "F.Paste" "F.Mask"'


def write_footprint(result: dict, identity, model_reference: str = "") -> tuple[str | None, list[str]]:
    """Return ``(footprint text, warnings)``; text is ``None`` when none was published."""
    footprint = easyfp.parse_footprint(result)
    if footprint is None or not footprint.pads:
        return None, (footprint.warnings if footprint else ["no footprint data published"])

    warnings = list(footprint.warnings)
    bounds = footprint.bounds() or (0.0, 0.0, 0.0, 0.0)
    _, top = footprint.to_mm(0.0, bounds[1])
    _, bottom = footprint.to_mm(0.0, bounds[3])

    kinds = {pad.kind for pad in footprint.pads}
    if kinds == {"smd"}:
        attr = "smd"
    elif kinds <= {"thru_hole", "np_thru_hole"}:
        attr = "through_hole"
    else:
        attr = "smd through_hole"

    lines = [f"(footprint {q(identity.footprint_name)}"]
    lines.append(f"{indent(1)}(version {FOOTPRINT_VERSION})")
    lines.append(f"{indent(1)}(generator {q(GENERATOR)})")
    lines.append(f"{indent(1)}(generator_version {q(GENERATOR_VERSION)})")
    lines.append(f"{indent(1)}(layer {q('F.Cu')})")
    if identity.description:
        lines.append(f"{indent(1)}(descr {q(identity.description[:200])})")
    tags = " ".join(part for part in (identity.mpn, identity.package, "LCSC", identity.part) if part)
    lines.append(f"{indent(1)}(tags {q(tags)})")
    lines.extend(_property(1, "Reference", "REF**", 0.0, top - 1.27, "F.SilkS"))
    lines.extend(_property(1, "Value", identity.mpn or identity.footprint_name, 0.0,
                           bottom + 1.27, "F.Fab"))
    lines.append(f"{indent(1)}(attr {attr})")
    lines.append(f"{indent(1)}(duplicate_pad_numbers_are_jumpers no)")

    for track in footprint.tracks:
        width = track.width or _SILK_WIDTH
        points = [footprint.to_mm(x, y) for x, y in track.points]
        for start, end in itertools.pairwise(points):
            lines.append(f"{indent(1)}(fp_line")
            lines.append(f"{indent(2)}(start {n(start[0])} {n(start[1])})")
            lines.append(f"{indent(2)}(end {n(end[0])} {n(end[1])})")
            lines.extend(_stroke(2, width))
            lines.append(f"{indent(2)}(layer {q(track.layer)})")
            lines.append(f"{indent(1)})")

    for circle in footprint.circles:
        cx, cy = footprint.to_mm(circle.cx, circle.cy)
        radius = circle.radius_mm
        filled = circle.fill != "none"
        lines.append(f"{indent(1)}(fp_circle")
        lines.append(f"{indent(2)}(center {n(cx)} {n(cy)})")
        lines.append(f"{indent(2)}(end {n(cx + radius)} {n(cy)})")
        lines.extend(_stroke(2, 0.0 if filled else (circle.width_mm or 0.15)))
        lines.append(f"{indent(2)}(fill {'yes' if filled else 'no'})")
        lines.append(f"{indent(2)}(layer {q(circle.layer)})")
        lines.append(f"{indent(1)})")

    for region in footprint.regions:
        points = [footprint.to_mm(x, y) for x, y in region.points]
        lines.append(f"{indent(1)}(fp_poly")
        lines.append(f"{indent(2)}(pts")
        for x, y in points:
            lines.append(f"{indent(3)}(xy {n(x)} {n(y)})")
        lines.append(f"{indent(2)})")
        lines.extend(_stroke(2, 0.0))
        # KiCad 10 footprints only accept the enumerated fill form: (fill yes|no).
        filled = str(region.fill).strip().lower() in {"solid", "yes", "true"}
        lines.append(f"{indent(2)}(fill {'yes' if filled else 'no'})")
        lines.append(f"{indent(2)}(layer {q(region.layer)})")
        lines.append(f"{indent(1)})")

    for rect in footprint.rects:
        corners = [
            footprint.to_mm(rect.x, rect.y),
            footprint.to_mm(rect.x + rect.width, rect.y),
            footprint.to_mm(rect.x + rect.width, rect.y + rect.height),
            footprint.to_mm(rect.x, rect.y + rect.height),
        ]
        if rect.filled:
            lines.append(f"{indent(1)}(fp_poly")
            lines.append(f"{indent(2)}(pts")
            for x, y in corners:
                lines.append(f"{indent(3)}(xy {n(x)} {n(y)})")
            lines.append(f"{indent(2)})")
            lines.extend(_stroke(2, 0.0))
            lines.append(f"{indent(2)}(fill yes)")
            lines.append(f"{indent(2)}(layer {q(rect.layer)})")
            lines.append(f"{indent(1)})")
        else:
            width = rect.stroke_width or _SILK_WIDTH
            for start, end in zip(corners, corners[1:] + corners[:1]):
                lines.append(f"{indent(1)}(fp_line")
                lines.append(f"{indent(2)}(start {n(start[0])} {n(start[1])})")
                lines.append(f"{indent(2)}(end {n(end[0])} {n(end[1])})")
                lines.extend(_stroke(2, width))
                lines.append(f"{indent(2)}(layer {q(rect.layer)})")
                lines.append(f"{indent(1)})")

    for text in footprint.texts:
        if not text.visible:
            continue
        x, y = footprint.to_mm(text.x, text.y)
        size = text.size or _TEXT_SIZE
        lines.append(f"{indent(1)}(fp_text user {q(text.text)}")
        lines.append(f"{indent(2)}(at {n(x)} {n(y)} {n(text.angle)})")
        lines.append(f"{indent(2)}(layer {q(text.layer)})")
        lines.append(f"{indent(2)}(effects")
        lines.append(f"{indent(3)}(font")
        lines.append(f"{indent(4)}(size {n(size)} {n(size)})")
        lines.append(f"{indent(4)}(thickness {n(text.width or 0.15)})")
        lines.append(f"{indent(3)})")
        if text.mirrored:
            lines.append(f"{indent(3)}(justify mirror)")
        lines.append(f"{indent(2)})")
        lines.append(f"{indent(1)})")

    for pad in footprint.pads:
        shape = pad.kicad_shape()
        pad_number = pad.number or ""
        x, y = footprint.to_mm(pad.x, pad.y)
        size_w = pad.width * easyfp.UNIT_MM
        size_h = pad.height * easyfp.UNIT_MM
        rotation = pad.rotation
        primitives: list[str] = []
        if shape == "custom":
            # LCSC3D's custom-pad rule: the electrical anchor is a circle that
            # lies wholly inside the copper outline, and the outline itself is a
            # pad-local gr_poly. The anchor point is also the pad position for
            # undrilled pads, so the copper never moves relative to the net.
            anchor, clearance = polygon_anchor(pad.points, (pad.x, pad.y))
            if clearance <= PAD_TOLERANCE:
                warnings.append(
                    f"pad {pad_number or '(unnumbered)'} copper does not contain its "
                    "centre, anchored at the nearest interior point")
            if not pad.plated:
                x, y = footprint.to_mm(*anchor)
            elif math.hypot(anchor[0] - pad.x, anchor[1] - pad.y) > 0.04:
                warnings.append(
                    f"pad {pad_number or '(unnumbered)'} anchor is offset from its "
                    "drill centre, kept at the drill")
            diameter = min(clearance, min(pad.width, pad.height) / 2)
            if diameter <= 1e-6:
                diameter = min(pad.width, pad.height) / 2
            size_w = size_h = diameter * easyfp.UNIT_MM
            # Pad-local points: KiCad renders p_abs = pos + Rot(rot)·p_local with
            # Rot counter-clockwise on screen, so the inverse is the plain
            # right-handed rotation of the source offset by +rot.
            rad = math.radians(rotation)
            cos_r, sin_r = math.cos(rad), math.sin(rad)
            local_x, local_y = (pad.x, pad.y) if pad.plated else anchor
            pts = []
            for px, py in pad.points:
                dx, dy = (px - local_x) * easyfp.UNIT_MM, (py - local_y) * easyfp.UNIT_MM
                pts.append((dx * cos_r - dy * sin_r, dx * sin_r + dy * cos_r))
            primitives.append(f"{indent(2)}(options (clearance outline) (anchor circle))")
            primitives.append(f"{indent(2)}(primitives")
            primitives.append(f"{indent(3)}(gr_poly")
            primitives.append(f"{indent(4)}(pts")
            for lx, ly in pts:
                primitives.append(f"{indent(5)}(xy {n(lx)} {n(ly)})")
            primitives.append(f"{indent(4)})")
            primitives.append(f"{indent(4)}(width 0)")
            primitives.append(f"{indent(4)}(fill yes)")
            primitives.append(f"{indent(3)})")
            primitives.append(f"{indent(2)})")
        lines.append(f"{indent(1)}(pad {q(pad_number)} {pad.kind} {shape}")
        if pad.plated and pad.slot > 0:
            # A slotted pad is oriented by its slot (LCSC3D writes the slot
            # angle); copper that does not align with it is the data's problem.
            if (pad.rotation - pad.slot_angle) % 180 not in (0, 90):
                warnings.append(
                    f"pad {pad_number or '(unnumbered)'} copper rotation does not "
                    "align with its slot, emitted at the slot angle")
            rotation = pad.slot_angle
        lines.append(f"{indent(2)}(at {n(x)} {n(y)} {n(rotation)})"
                     if rotation else f"{indent(2)}(at {n(x)} {n(y)})")
        lines.append(f"{indent(2)}(size {n(size_w)} {n(size_h)})")
        if pad.plated or pad.mechanical:
            drill_mm = pad.hole * easyfp.UNIT_MM * 2
            if pad.plated and pad.slot > 0:
                slot_mm = pad.slot * easyfp.UNIT_MM
                if slot_mm < drill_mm:
                    warnings.append(
                        f"pad {pad_number or '(unnumbered)'} slot {slot_mm} mm is shorter "
                        f"than its {drill_mm} mm drill, emitted round")
                    lines.append(f"{indent(2)}(drill {n(drill_mm)})")
                else:
                    lines.append(f"{indent(2)}(drill oval {n(slot_mm)} {n(drill_mm)})")
            else:
                # EasyEDA's hole field is a radius in canvas units; KiCad's
                # (drill …) is a diameter in millimetres, so scale by UNIT twice.
                lines.append(f"{indent(2)}(drill {n(drill_mm)})")
        lines.append(f"{indent(2)}(layers {_layers_for(pad.kind, pad.layer)})")
        if pad.solder_margin:
            lines.append(f"{indent(2)}(solder_mask_margin {n(pad.solder_margin)})")
        if pad.paste_margin:
            lines.append(f"{indent(2)}(solder_paste_margin {n(pad.paste_margin)})")
        lines.extend(primitives)
        lines.append(f"{indent(1)})")

    if not footprint.tracks and not footprint.circles:
        warnings.append("the footprint has no silkscreen drawing")
    lines.append(f"{indent(1)}(embedded_fonts no)")
    if model_reference:
        # The model sits at its c_origin (rewritten from the model's own outline
        # when stale) rotated by c_rotation and raised by z. KiCad's 3D model
        # frame grows Y upwards while the footprint grows Y down, so the offset
        # flips Y and every angle is written negated — both measured against
        # kicad-cli's own STEP export and matching LCSC3D's exporter.
        if footprint.model is not None:
            model = footprint.model
            mx, my = footprint.to_mm(model.origin[0], model.origin[1])
            offset = (mx, -my, model.z * easyfp.UNIT_MM)
            rotate = placement_rotation(model.rotation)
        else:
            offset = (0.0, 0.0, 0.0)
            rotate = (0.0, 0.0, 0.0)
        lines.append(f"{indent(1)}(model {q(model_reference)}")
        lines.append(f"{indent(2)}(offset")
        lines.append(f"{indent(3)}(xyz {n(offset[0])} {n(offset[1])} {n(offset[2])})")
        lines.append(f"{indent(2)})")
        lines.append(f"{indent(2)}(scale")
        lines.append(f"{indent(3)}(xyz 1 1 1)")
        lines.append(f"{indent(2)})")
        lines.append(f"{indent(2)}(rotate")
        lines.append(f"{indent(3)}(xyz {n(rotate[0])} {n(rotate[1])} {n(rotate[2])})")
        lines.append(f"{indent(2)})")
        lines.append(f"{indent(1)})")
    lines.append(")")
    return "\n".join(lines) + "\n", warnings
