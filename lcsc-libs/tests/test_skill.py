"""Offline tests for the lcsc-libs skill.

Everything here runs against the recorded EasyEDA fixtures: no network, no KiCad
installation. The geometry assertions are the ones that would catch a silently wrong
conversion (units, origin, axes), which is the failure mode that matters.
"""

from __future__ import annotations

import json
import math
import re
import sys
from pathlib import Path

import pytest
from easyeda import footprint as easyfp
from easyeda.document import document, parse_records
from easyeda.model3d import parse_model
from easyeda.symbol import parse_symbol, path_contours, to_mm
from kicad.footprint_writer import write_footprint
from kicad.symbol_writer import write_symbol_library
from kicad.validate import ValidationError, check_balanced, check_symbol_library, count_pads
from libs import naming
from libs.bundle import identity_of
from libs.cache import ResponseCache

FIXTURES = Path(__file__).resolve().parent / "fixtures"
UNIT = easyfp.UNIT_MM


def fixture(part: str) -> dict:
    return json.loads((FIXTURES / f"{part}.json").read_text(encoding="utf-8"))["result"]


def identity(part: str):
    return identity_of(part, fixture(part))


class _SynthIdent:
    """Duck-typed identity so synthetic packages can go through the writer."""

    footprint_name = "SYNTH"
    description = ""
    mpn = "SYNTH"
    package = "SYNTH"
    part = "C0"


def _package(shapes):
    """A minimal packageDetail document carrying the given shape records."""
    return {"packageDetail": {"title": "SYNTH",
                              "dataStr": json.dumps({"head": {"c_para": {}}, "shape": shapes})}}


def _pad_record(**fields):
    """A 20-field PAD record; keyword arguments override by index (``f13=…``)."""
    base = ["PAD", "RECT", "0", "0", "10", "10", "1", "", "1", "0", "", "0",
            "g", "0", "", "Y", "0", "0", "0", ""]
    for key, value in fields.items():
        base[int(key[1:])] = str(value)
    return "~".join(base)


# -- document format -------------------------------------------------------


class TestDocument:
    def test_accepts_both_string_and_object_documents(self):
        part = fixture("C25804")
        assert parse_records(part["dataStr"])
        assert isinstance(document(part["dataStr"]), dict)

    def test_splits_segments_and_fields(self):
        records = parse_records(fixture("C8734")["dataStr"])
        pins = [record for record in records if record.op == "P"]
        assert len(pins) == 48
        pin = pins[0]
        assert pin.segment_field(0, 0) == "P"
        assert len(pin.segments) >= 5, "a pin carries its name/number segments"

    def test_unknown_ops_are_reported_not_fatal(self):
        symbol = parse_symbol({"dataStr": json.dumps({"shape": ["ZZZ~1~2", "R~0~0~~ ~4~2"]})})
        assert symbol is not None
        assert any("ZZZ" in warning for warning in symbol.warnings)

    def test_empty_document_yields_none(self):
        assert parse_symbol({"dataStr": json.dumps({"shape": []})}) is None


# -- path parsing ---------------------------------------------------------


class TestPaths:
    """`PT`/`A` records carry SVG paths; dropping them loses a symbol's lines."""

    def test_z_closes_the_contour(self):
        (contour,) = path_contours("M 0 0 L 10 0 L 10 10 Z")
        assert len(contour) == 4
        assert contour[0] == contour[-1] == (0.0, 0.0)

    def test_each_move_starts_a_new_contour(self):
        contours = path_contours("M 0 0 L 1 0 M 5 5 L 6 5")
        assert len(contours) == 2
        assert contours[0] == ((0.0, 0.0), (1.0, 0.0))
        assert contours[1] == ((5.0, 5.0), (6.0, 5.0))

    def test_relative_and_shorthand_commands(self):
        (contour,) = path_contours("M 10 10 h 5 v -5")
        assert contour[-1] == (15.0, 5.0)

    def test_degenerate_path_keeps_nothing(self):
        assert path_contours("") == []
        assert path_contours("M 1 2") == []

    def test_curve_is_flattened_not_truncated(self):
        (contour,) = path_contours("M 0 0 C 0 10 10 10 10 0")
        assert len(contour) > 8, "a curve must become points, not just its end"
        assert contour[0] == (0.0, 0.0)
        assert contour[-1] == (10.0, 0.0)
        assert max(point[1] for point in contour) <= 10.0 + 1e-9

    def test_arc_points_lie_on_one_circle(self):
        (contour,) = path_contours("M 0 0 A 10 10 0 0 1 10 10")
        first, middle, last = contour[0], contour[len(contour) // 2], contour[-1]
        centre, radius = _circumcircle(first, middle, last)
        assert radius == pytest.approx(10.0, abs=0.05)
        for point in contour:
            assert math.dist(point, centre) == pytest.approx(radius, abs=0.05)
        assert contour[-1] == (10.0, 10.0)


def _circumcircle(a, b, c):
    ax, ay = a
    bx, by = b
    cx, cy = c
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay)
          + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx)
          + (cx * cx + cy * cy) * (bx - ax)) / d
    centre = (ux, uy)
    return centre, math.dist(centre, a)


# -- symbol geometry ------------------------------------------------------


class TestSymbol:
    def test_two_pin_part_geometry(self):
        symbol = parse_symbol(fixture("C25804"))
        assert symbol is not None
        assert sorted(pin.number for pin in symbol.pins) == ["1", "2"]
        assert len(symbol.rects) == 1
        rect = symbol.rects[0]
        x1, y1 = to_mm(symbol, rect.x1, rect.y1)
        x2, y2 = to_mm(symbol, rect.x2, rect.y2)
        assert abs(abs(x2 - x1) - 5.08) < 0.01
        assert abs(abs(y2 - y1) - 2.032) < 0.01

    def test_pin_angles_follow_the_connection_to_body_direction(self):
        """KiCad's pin angle points from the connection point towards the body.

        Reference: KiCad 10's own ``Device:D`` puts its left pin (connection at
        x = -3.81) at angle 0 and its right pin at 180. C25804's pins land at -5.08 and
        +5.08 after conversion, so the same angles must appear here.
        """
        symbol = parse_symbol(fixture("C25804"))
        by_number = {pin.number: pin for pin in symbol.pins}
        assert by_number["1"].angle == 0      # connection on the left of the body
        assert by_number["2"].angle == 180    # connection on the right of the body
        assert by_number["1"].length == pytest.approx(2.54, abs=0.01)
        assert by_number["2"].length == pytest.approx(2.54, abs=0.01)

    def test_every_pin_reaches_the_body_edge(self):
        """The invariant that catches a wrong angle: the far end must touch the body."""
        for part in ("C25804", "C8734", "C2040", "C351427", "C5380687"):
            symbol = parse_symbol(fixture(part))
            assert symbol is not None and symbol.rects
            rect = symbol.rects[0]
            ax, ay = symbol.to_mm(rect.x1, rect.y1)
            bx, by = symbol.to_mm(rect.x2, rect.y2)
            left, right = min(ax, bx), max(ax, bx)
            bottom, top = min(ay, by), max(ay, by)
            for pin in symbol.pins:
                x, y = symbol.to_mm(pin.x, pin.y)
                if pin.angle == 0:
                    fx, fy = x + pin.length, y
                elif pin.angle == 180:
                    fx, fy = x - pin.length, y
                elif pin.angle == 90:
                    fx, fy = x, y + pin.length
                else:
                    fx, fy = x, y - pin.length
                on_vertical = ((abs(fx - left) < 0.01 or abs(fx - right) < 0.01)
                               and bottom - 0.01 <= fy <= top + 0.01)
                on_horizontal = ((abs(fy - top) < 0.01 or abs(fy - bottom) < 0.01)
                                 and left - 0.01 <= fx <= right + 0.01)
                assert on_vertical or on_horizontal, (
                    f"{part} pin {pin.number} angle {pin.angle} lands at "
                    f"({fx:.2f}, {fy:.2f}), body {left:.2f}..{right:.2f} x "
                    f"{bottom:.2f}..{top:.2f}")

    def test_pins_sit_on_the_1_27_mm_grid(self):
        """The origin is EasyEDA's own, so pins must stay on their drawing grid."""
        for part in ("C25804", "C8734", "C2040"):
            symbol = parse_symbol(fixture(part))
            for pin in symbol.pins:
                x, y = symbol.to_mm(pin.x, pin.y)
                assert abs(x / 1.27 - round(x / 1.27)) < 1e-6, (part, pin.number, x)
                assert abs(y / 1.27 - round(y / 1.27)) < 1e-6, (part, pin.number, y)

    def test_fine_pitch_part_splits_pins_between_left_and_right(self):
        symbol = parse_symbol(fixture("C8734"))
        angles = [pin.angle for pin in symbol.pins]
        assert angles.count(0) == 24 and angles.count(180) == 24

    def test_drawing_is_centred_on_the_origin(self):
        symbol = parse_symbol(fixture("C8734"))
        xs = [to_mm(symbol, pin.x, pin.y)[0] for pin in symbol.pins]
        assert abs(min(xs) + max(xs)) < 0.01, "pins should be symmetric about the origin"

    def test_fine_pitch_part_keeps_all_pins(self):
        symbol = parse_symbol(fixture("C8734"))
        assert symbol is not None
        assert len(symbol.pins) == 48
        numbers = {pin.number for pin in symbol.pins}
        assert numbers == {str(index) for index in range(1, 49)}

    def test_path_shapes_are_drawn_not_skipped(self):
        """C965839 is a dual LED: 10 `PL` lines plus 6 `PT` triangles.

        Regression guard: `PT` used to be skipped with a warning, so the diode bodies
        and every emission arrow disappeared from the symbol.
        """
        symbol = parse_symbol(fixture("C965839"))
        assert symbol is not None
        assert not [w for w in symbol.warnings if "PT" in w or "skipped" in w], symbol.warnings
        assert len(symbol.polylines) == 16

    def test_path_triangles_are_closed(self):
        """EasyEDA closes the path with `Z`; KiCad needs the repeated point to draw it."""
        symbol = parse_symbol(fixture("C965839"))
        closed = [poly for poly in symbol.polylines
                  if len(poly.points) == 4 and poly.points[0] == poly.points[-1]]
        assert len(closed) == 6, [len(poly.points) for poly in symbol.polylines]

        # The two diode bodies are 2.54 mm deep and 3.556 mm tall.
        sizes = sorted((round(max(p[0] for p in poly.points) - min(p[0] for p in poly.points), 3),
                        round(max(p[1] for p in poly.points) - min(p[1] for p in poly.points), 3))
                       for poly in closed)
        bodies = [size for size in sizes if size == (10.0, 14.0)]
        assert len(bodies) == 2, sizes

    def test_filled_path_is_closed_too(self):
        """C965840's RGB triangles carry a fill colour, so the last edge must be drawn."""
        symbol = parse_symbol(fixture("C965840"))
        assert symbol is not None
        filled = [poly for poly in symbol.polylines if poly.fill != "none"]
        assert filled, "the RGB variant has filled triangles"
        for poly in filled:
            assert poly.points[0] == poly.points[-1], poly.points

    def test_polygon_gains_its_closing_edge(self):
        """A `PG` polygon is closed even without a fill colour."""
        shape = "PG~0 0 10 0 10 10~#880000~1~0~none~gge1~0"
        symbol = parse_symbol({"dataStr": json.dumps({
            "head": {"x": 0, "y": 0},
            "shape": ["P~show~0~1~0~0~180~g1~0^^0~0^^M 0 0 h 10~#880000"
                      "^^0~0~0~0~1~start~~~#000^^1~0~0~0~1~end~~~#000^^0~0~0^^0~M 0 0 L 1 1",
                      shape]})})
        assert symbol is not None
        (poly,) = [item for item in symbol.polylines if item.fill == "none"]
        assert poly.points[0] == poly.points[-1]
        assert len(poly.points) == 4

    def test_arc_is_flattened_into_a_curve(self):
        """C163691 is an inductor drawn with four `A` elliptical arcs."""
        symbol = parse_symbol(fixture("C163691"))
        assert symbol is not None
        assert not [w for w in symbol.warnings if "skipped" in w], symbol.warnings
        assert len(symbol.polylines) == 4

        for poly in symbol.polylines:
            assert len(poly.points) > 5, "an arc must become many points"
            xs = [point[0] for point in poly.points]
            ys = [point[1] for point in poly.points]
            # Chord 7.965 canvas units, bulging ~4.25 above it.
            assert (max(xs) - min(xs)) == pytest.approx(7.965, abs=0.01)
            assert (max(ys) - min(ys)) == pytest.approx(4.25, abs=0.02)
            # The coil humps rise above the pin line at y = 300.
            assert max(ys) < 300.0, "humps must be above the pins"
            assert min(ys) == pytest.approx(295.69, abs=0.02)


# -- footprint geometry ---------------------------------------------------


class TestFootprint:
    def test_r0603_pads_match_the_known_land_pattern(self):
        footprint = easyfp.parse_footprint(fixture("C25804"))
        assert footprint is not None
        pads = sorted(footprint.pad_centres_mm())
        assert len(pads) == 2
        for _number, _x, y, width, height, rotation in pads:
            assert width == pytest.approx(0.8065, abs=0.005)
            assert height == pytest.approx(0.8640, abs=0.005)
            assert y == pytest.approx(0.0, abs=0.005)
            assert rotation == 0
        assert pads[0][1] == pytest.approx(-0.7534, abs=0.005)
        assert pads[1][1] == pytest.approx(+0.7534, abs=0.005)

    def test_lqfp48_pitch_and_rows(self):
        footprint = easyfp.parse_footprint(fixture("C8734"))
        assert footprint is not None
        assert len(footprint.pads) == 48
        columns: dict[float, list[float]] = {}
        for pad in footprint.pads:
            columns.setdefault(round(pad.x, 3), []).append(pad.y)
        widest = max(columns.values(), key=len)
        assert len(widest) == 12
        ys = sorted(widest)
        pitch = (ys[-1] - ys[0]) / (len(ys) - 1) * UNIT
        assert pitch == pytest.approx(0.5, abs=0.01)

    def test_footprint_is_centred_on_the_pad_field(self):
        footprint = easyfp.parse_footprint(fixture("C8734"))
        assert footprint is not None
        xs = [footprint.to_mm(pad.x, pad.y)[0] for pad in footprint.pads]
        assert abs(min(xs) + max(xs)) < 0.02

    def test_silk_and_fab_layers_are_separated(self):
        footprint = easyfp.parse_footprint(fixture("C25804"))
        assert footprint is not None
        assert any(track.layer == "F.SilkS" for track in footprint.tracks)
        # Regions land on copper, mask or drawing layers (LCSC3D's mapping, which also
        # sends EasyEDA's component-shape layer 99 to Dwgs.User).
        allowed = {"F.Cu", "B.Cu", "F.Mask", "B.Mask", "F.Paste", "B.Paste",
                   "F.Fab", "B.Fab", "F.SilkS", "B.SilkS", "Dwgs.User", "Edge.Cuts"}
        assert all(region.layer in allowed for region in footprint.regions)

    def test_every_layer_used_is_a_known_kicad_layer(self):
        allowed = {"F.Cu", "B.Cu", "F.SilkS", "B.SilkS", "F.Mask", "B.Mask",
                   "F.Paste", "B.Paste", "Edge.Cuts", "F.Fab", "B.Fab", "Dwgs.User"}
        for part in ("C25804", "C8734", "C2040", "C351427", "C5380687"):
            footprint = easyfp.parse_footprint(fixture(part))
            assert footprint is not None
            layers = ({pad.layer for pad in footprint.pads}
                      | {track.layer for track in footprint.tracks}
                      | {circle.layer for circle in footprint.circles}
                      | {region.layer for region in footprint.regions})
            assert layers <= allowed, (part, layers - allowed)

    def test_paste_and_mask_ids_match_easyeda(self):
        """EasyEDA numbers 5/6 as paste and 7/8 as mask — easy to swap by accident."""
        assert easyfp.LAYERS["5"] == "F.Paste"
        assert easyfp.LAYERS["6"] == "B.Paste"
        assert easyfp.LAYERS["7"] == "F.Mask"
        assert easyfp.LAYERS["8"] == "B.Mask"
        assert easyfp.LAYERS["99"] == "Dwgs.User"

    def test_pads_live_on_copper(self):
        footprint = easyfp.parse_footprint(fixture("C8734"))
        assert footprint is not None
        assert {pad.layer for pad in footprint.pads} == {"F.Cu"}

    def test_footprint_keeps_easyeda_y_orientation(self):
        """KiCad footprints are Y-down like EasyEDA; negating Y mirrors the package.

        LM324's pads 1–7 are drawn on the larger-Y (bottom) row and 8–14 on the
        smaller-Y (top) row. A Y-negation swaps them, putting pin 1 on the wrong
        physical pad (the C2827693 symptom).
        """
        footprint = easyfp.parse_footprint(fixture("C351427"))
        assert footprint is not None
        by_number = {pad.number: footprint.to_mm(pad.x, pad.y) for pad in footprint.pads}
        _x1, y1 = by_number["1"]
        _x8, y8 = by_number["8"]
        assert y1 > y8, (y1, y8)

    def test_rect_body_outline_is_converted(self):
        """LM324's SOIC-14 body is a `RECT`; dropping it loses the silkscreen."""
        footprint = easyfp.parse_footprint(fixture("C351427"))
        assert footprint is not None
        assert footprint.rects, "LM324 should keep its body rectangle"
        rect = footprint.rects[0]
        assert rect.layer == "F.SilkS"
        assert not rect.filled
        assert rect.width * easyfp.UNIT_MM == pytest.approx(8.76, abs=0.05)
        assert rect.height * easyfp.UNIT_MM == pytest.approx(2.79, abs=0.05)

    def test_arc_pin1_marker_is_converted(self):
        """LQFP-48's pin-1 marker is an `ARC`; it must reach the silk as fp_line."""
        footprint = easyfp.parse_footprint(fixture("C8734"))
        assert footprint is not None
        silk = [t for t in footprint.tracks if t.layer == "F.SilkS"]
        assert silk, "C8734 should keep its silkscreen pin-1 marker"

    def test_circle_radius_is_canvas_units(self):
        """`CIRCLE` radius/width are canvas units (× 0.254), not millimetres."""
        footprint = easyfp.parse_footprint(fixture("C25804"))
        assert footprint is not None
        fab = [c for c in footprint.circles if c.layer == "F.Fab"]
        assert fab
        assert fab[0].radius_mm == pytest.approx(0.118 * easyfp.UNIT_MM, abs=0.005)

    def test_multilayer_plated_pad_is_a_quiet_through_hole(self):
        """EasyEDA layer 11 is multilayer: a plated pad there is normal, no warning."""
        pkg = _package([_pad_record(f6="11", f9="5")])
        fp = easyfp.parse_footprint(pkg)
        assert fp.pads[0].kind == "thru_hole"
        assert not any("layer id" in w for w in fp.warnings)
        text, _ = write_footprint(pkg, _SynthIdent())
        assert '(layers "*.Cu" "*.Mask")' in text
        assert "(drill 2.54)" in text  # radius 5 canvas units doubled into a diameter

    def test_multilayer_smd_pad_still_warns(self):
        pkg = _package([_pad_record(f6="11", f9="0")])
        fp = easyfp.parse_footprint(pkg)
        assert any("layer id 11" in w for w in fp.warnings)

    def test_slotted_hole_writes_oval_drill_at_slot_angle(self):
        pkg = _package([_pad_record(f9="5", f13="20", f14="0 0 0 10")])
        text, _ = write_footprint(pkg, _SynthIdent())
        assert "(drill oval 5.08 2.54)" in text
        assert re.search(r"\(at [^)]* -90\)", text), "slot angle atan2(-10, 0) is -90"

    def test_slot_shorter_than_drill_degrades_to_round(self):
        pkg = _package([_pad_record(f9="5", f13="8", f14="0 0 10 0")])
        text, warns = write_footprint(pkg, _SynthIdent())
        assert "(drill 2.54)" in text and "oval" not in text
        assert any("shorter" in w for w in warns)

    def test_pad_margins_are_written_and_implausible_ones_dropped(self):
        pkg = _package([_pad_record(f17="0.1", f18="0.2")])
        text, _ = write_footprint(pkg, _SynthIdent())
        assert "(solder_mask_margin 0.0508)" in text   # f18 * UNIT
        assert "(solder_paste_margin 0.0254)" in text  # f17 * UNIT
        pkg = _package([_pad_record(f17="-393.7008")])
        text, warns = write_footprint(pkg, _SynthIdent())
        assert "solder_paste_margin" not in text
        assert any("implausible paste margin" in w for w in warns)

    def test_rectangular_polygon_becomes_native_pad(self):
        """LCSC3D's rule: a polygon that is really a rectangle becomes one."""
        pkg = _package([_pad_record(f1="POLYGON", f4="40", f5="20", f2="20", f3="10",
                                     f10="0 0 40 0 40 20 0 20")])
        fp = easyfp.parse_footprint(pkg)
        pad = fp.pads[0]
        assert pad.shape == "RECT"
        assert (pad.width, pad.height) == pytest.approx((40, 20))
        assert (pad.x, pad.y) == pytest.approx((20, 10))

    def test_irregular_polygon_keeps_custom_copper_with_inside_anchor(self):
        contour = [(0, 0), (40, 0), (40, 10), (10, 10), (10, 20), (0, 20)]  # an L
        pkg = _package([_pad_record(f1="POLYGON", f4="40", f5="20", f2="20", f3="10",
                                    f10=" ".join(f"{x} {y}" for x, y in contour))])
        fp = easyfp.parse_footprint(pkg)
        assert fp.pads[0].kicad_shape() == "custom"
        text, _ = write_footprint(pkg, _SynthIdent())
        assert "(anchor circle)" in text
        assert text.count("(xy ") == len(contour)  # the whole outline reaches the file
        at = re.search(r'\(pad "1" smd custom\n\s*\(at ([-\d.]+) ([-\d.]+)', text)
        anchor = (float(at[1]) / UNIT + 20, float(at[2]) / UNIT + 10)
        assert anchor != (20, 10), "the L's bounding-box centre is on an edge, not inside"
        inside = False
        for (x1, y1), (x2, y2) in zip(contour, contour[1:] + contour[:1]):
            if (y1 > anchor[1]) != (y2 > anchor[1]) and \
                    anchor[0] < (x2 - x1) * (anchor[1] - y1) / (y2 - y1) + x1:
                inside = not inside
        assert inside

    def test_custom_pad_rotation_reconstructs_the_source_contour(self):
        """KiCad renders p_abs = pos + Rot(rot)p_local with Rot CCW on screen."""
        contour = [(0, 0), (40, 0), (40, 10), (10, 10), (10, 20), (0, 20)]
        pkg = _package([_pad_record(f1="POLYGON", f4="40", f5="20", f11="90",
                                    f2="20", f3="10",
                                    f10=" ".join(f"{x} {y}" for x, y in contour))])
        text, _ = write_footprint(pkg, _SynthIdent())
        assert re.search(r"\(at [^)]* 90\)", text)
        pts = [(float(a), float(b)) for a, b in re.findall(r"\(xy ([-\d.]+) ([-\d.]+)\)", text)]
        assert len(pts) == len(contour)
        rad = math.radians(90)
        cos_r, sin_r = math.cos(rad), math.sin(rad)
        for i in range(1, len(contour)):
            dx, dy = pts[i][0] - pts[0][0], pts[i][1] - pts[0][1]
            rotated = (dx * cos_r + dy * sin_r, -dx * sin_r + dy * cos_r)
            expected = ((contour[i][0] - contour[0][0]) * UNIT,
                        (contour[i][1] - contour[0][1]) * UNIT)
            assert rotated == pytest.approx(expected, abs=1e-3)

    def test_octagon_polygon_is_custom_copper_not_native(self):
        """KiCad 10.0.8 rejects a native octagon pad token (fp upgrade exit 2)."""
        pkg = _package([_pad_record(f1="POLYGON", f4="40", f5="40", f2="20", f3="10",
                                     f10="30 0 40 10 40 30 30 40 10 40 0 30 0 10 10 0")])
        fp = easyfp.parse_footprint(pkg)
        assert fp.pads[0].shape == "OCTAGON"      # recognised by the LCSC3D rule
        assert fp.pads[0].kicad_shape() == "custom"
        text, _ = write_footprint(pkg, _SynthIdent())
        assert "(anchor circle)" in text and text.count("(xy ") == 8

    def test_hole_record_becomes_unplated_mounting_pad(self):
        pkg = _package(["HOLE~50~60~3~h1"])
        fp = easyfp.parse_footprint(pkg)
        pad = fp.pads[0]
        assert pad.kind == "np_thru_hole" and pad.number == ""
        text, _ = write_footprint(pkg, _SynthIdent())
        assert '(pad "" np_thru_hole circle' in text
        assert "(drill 1.524)" in text  # radius 3 canvas units doubled
        assert '(layers "*.Cu" "*.Mask")' in text

    def test_via_record_becomes_unnumbered_plated_pad(self):
        pkg = _package(["VIA~10~20~8~GND~4~v1"])
        fp = easyfp.parse_footprint(pkg)
        pad = fp.pads[0]
        assert pad.kind == "thru_hole" and pad.number == ""
        text, _ = write_footprint(pkg, _SynthIdent())
        assert '(pad "" thru_hole circle' in text
        assert "(size 2.032 2.032)" in text and "(drill 2.032)" in text

    def test_text_visibility_follows_the_flag(self):
        visible = "~".join(["TEXT", "", "10", "20", "0.315", "0", "0", "3", "", "",
                            "HELLO", "", "", "1", ""])
        absent = "~".join(["TEXT", "", "10", "20", "0.315", "0", "0", "3", "", "",
                           "WORLD", "", "", "", ""])
        # a PAD record too: the writer refuses a package with no pads at all
        text, _ = write_footprint(_package([_pad_record(), visible, absent]), _SynthIdent())
        assert '"HELLO"' in text
        assert '"WORLD"' not in text

    def test_model_placement_honours_c_origin_and_rotation(self):
        """C25804's model is authored lying along Y and rotated 90 in the package.

        KiCad's 3D model frame is Y-up while the footprint grows Y down, so the
        offset flips Y and the rotation is written negated.
        """
        text, _ = write_footprint(fixture("C25804"), identity("C25804"), "R0603.step")
        assert re.search(r"\(rotate\n\s*\(xyz 0 0 -90\)", text)
        m = re.search(r"\(offset\n\s*\(xyz ([^)]*)\)", text)
        x, y, z = (float(v) for v in m.group(1).split())
        assert abs(x) <= 0.01 and abs(y) <= 0.01 and z == 0


# -- 3D model ------------------------------------------------------------


class TestModel:
    def test_model_reference_is_found(self):
        part = fixture("C8734")
        records = parse_records((part.get("packageDetail") or {}).get("dataStr"))
        model = parse_model(records)
        assert model is not None
        assert model.uuid == "a4b96ad857dc48c08dab3d0efdf20aec"
        assert model.title

    def test_absent_model_is_none(self):
        assert parse_model([]) is None


# -- writers -------------------------------------------------------------


class TestWriters:
    def test_symbol_file_is_valid_and_stamped(self):
        text, _ = write_symbol_library(fixture("C8734"), identity("C8734"))
        assert text is not None
        check_symbol_library(text, expected_symbol="STM32F103C8T6")
        assert "(version 20251024)" in text
        assert "(embedded_fonts no)" in text
        assert text.count("(pin ") == 48

    def test_footprint_file_is_valid_and_stamped(self):
        text, _ = write_footprint(fixture("C8734"), identity("C8734"), "P/f.step")
        assert text is not None
        assert "(version 20260206)" in text
        assert "(embedded_fonts no)" in text
        assert count_pads(text) == 48
        assert "(model \"P/f.step\"" in text

    def test_graphics_use_the_enumerated_fill_form(self):
        """KiCad 10 rejects `(fill solid)` / `(fill none)` and then loads nothing.

        Regression guard: only `(fill yes)` and `(fill no)` exist in KiCad's own
        50k-footprint library, and a bad form makes the whole `.pretty` unreadable.
        """
        for part in ("C25804", "C8734", "C2040"):
            text, _ = write_footprint(fixture(part), identity(part), "")
            assert text is not None
            assert "(fill solid)" not in text, part
            assert "(fill none)" not in text, part
            fills = {line.strip() for line in text.splitlines() if line.strip().startswith("(fill ")}
            assert fills <= {"(fill yes)", "(fill no)"}, (part, fills)

    def test_footprint_name_matches_folder_and_file(self):
        part = identity("C8734")
        assert part.footprint_name == part.bundle == "C8734_STM32F103C8T6"

    def test_no_model_block_without_a_model(self):
        text, _ = write_footprint(fixture("C25804"), identity("C25804"), "")
        assert text is not None
        assert "(model " not in text

    def test_part_without_symbol_is_none_not_an_exception(self):
        text, warnings = write_symbol_library({"dataStr": json.dumps({"shape": []})},
                                              identity("C25804"))
        assert text is None
        assert warnings

    def test_balance_check_catches_broken_output(self):
        with pytest.raises(ValidationError):
            check_balanced("(a (b)")
        with pytest.raises(ValidationError):
            check_balanced("(a))")


# -- naming, cache, manifest ---------------------------------------------


class TestNaming:
    def test_bundle_name_combines_part_and_mpn(self):
        assert naming.bundle_name("C8734", "STM32F103C8T6") == "C8734_STM32F103C8T6"

    def test_bundle_name_does_not_repeat_the_part_number(self):
        assert naming.bundle_name("C25804", "C25804") == "C25804"

    def test_unsafe_characters_are_replaced(self):
        assert naming.bundle_name("C1", "A/B C:D") == "C1_A_B_C_D"


class TestCache:
    def test_round_trip(self, workdir):
        cache = ResponseCache(workdir, ttl=60)
        cache.put("https://example.invalid/x", b"payload")
        assert cache.get("https://example.invalid/x") == b"payload"

    def test_ttl_zero_disables_the_cache(self, workdir):
        cache = ResponseCache(workdir, ttl=0)
        cache.put("https://example.invalid/x", b"payload")
        assert cache.get("https://example.invalid/x") is None

    def test_unknown_url_misses(self, workdir):
        assert ResponseCache(workdir, ttl=60).get("https://example.invalid/other") is None

    def test_unwritable_directory_falls_back_instead_of_disabling(self, workdir, monkeypatch):
        blocked = workdir / "blocked"
        blocked.write_text("a file, not a cache directory", encoding="utf-8")
        monkeypatch.chdir(workdir)

        cache = ResponseCache(blocked, ttl=60)
        cache.put("https://example.invalid/x", b"payload")

        assert cache.enabled, "a failed write must not switch the cache off"
        assert cache.get("https://example.invalid/x") == b"payload"
        assert (workdir / ".lcsc-libs-cache").is_dir()
        assert cache.clear() >= 1

    def test_fallback_entries_are_read_by_a_later_instance(self, workdir, monkeypatch):
        """The throttle retry happens in a *new* process; the fallback must survive it."""
        blocked = workdir / "blocked"
        blocked.write_text("a file, not a cache directory", encoding="utf-8")
        monkeypatch.chdir(workdir)

        ResponseCache(blocked, ttl=60).put("https://example.invalid/x", b"payload")
        later = ResponseCache(blocked, ttl=60)  # what the next process constructs

        assert later.get("https://example.invalid/x") == b"payload", \
            "a fresh instance forgot the fallback directory"
        assert later.clear() >= 1


class TestProductRecordsAreCached:
    """The product record is what easyeda.com throttles with an HTTP 403."""

    @staticmethod
    def _payload() -> bytes:
        return json.dumps({"success": True, "result": fixture("C25804")}).encode()

    def test_a_cached_record_is_never_requested_again(self, workdir):
        from easyeda import client as http
        from libs.bundle import Fetcher

        class NoNetwork:
            def get(self, url, **kwargs):  # pragma: no cover - must not be reached
                raise AssertionError("the product record went to the network again")

        cache = ResponseCache(workdir, ttl=60)
        cache.put(http.product_url("C25804"), self._payload())

        result = Fetcher(NoNetwork(), cache).product("C25804")
        assert result["title"] or result["lcsc"]

    def test_a_miss_is_fetched_once_then_served_from_the_cache(self, workdir):
        from easyeda import client as http
        from libs.bundle import Fetcher

        class OneResponse:
            def __init__(self, body):
                self.body = body
                self.calls = 0

            def get(self, url, **kwargs):
                self.calls += 1
                return http.Response(url=url, status=200, body=self.body)

        client = OneResponse(self._payload())
        cache = ResponseCache(workdir, ttl=60)
        fetcher = Fetcher(client, cache)

        first = fetcher.product("C25804")
        second = fetcher.product("C25804")
        assert first == second
        assert client.calls == 1

    def test_a_throttled_html_page_is_reported_not_cached(self, workdir):
        from easyeda import client as http
        from libs.bundle import Fetcher

        class HtmlPage:
            def get(self, url, **kwargs):
                return http.Response(url=url, status=200, body=b"<html>403</html>")

        cache = ResponseCache(workdir, ttl=60)
        with pytest.raises(http.ParseError):
            Fetcher(HtmlPage(), cache).product("C25804")
        assert cache.get(http.product_url("C25804")) is None


class TestOfflineMode:
    """``--offline`` must neither touch the network nor leave a miss unexplained."""

    def _run(self, workdir, monkeypatch, capsys):
        import lcsc_libs

        argv = ["lcsc_libs.py", "--cache-dir", str(workdir),
                "--out", str(workdir / "out"), "--offline",
                "fetch", "C25804", "--parts", "footprint"]
        monkeypatch.setattr(sys, "argv", argv)
        code = lcsc_libs.main()
        return code, capsys.readouterr()

    def test_a_cache_miss_fails_fast_without_a_request(self, workdir, monkeypatch, capsys):
        code, captured = self._run(workdir, monkeypatch, capsys)
        assert code == 1
        assert "not in the cache" in captured.err, captured.err
        assert "--offline" in captured.err

    def test_a_populated_cache_rebuilds_offline(self, workdir, monkeypatch, capsys):
        from easyeda import client as http

        ResponseCache(workdir, ttl=60).put(
            http.product_url("C25804"),
            json.dumps({"success": True, "result": fixture("C25804")}).encode())
        code, captured = self._run(workdir, monkeypatch, capsys)
        assert code == 0
        assert "kicad_mod" in captured.out, captured.err


class TestManifest:
    def test_identity_reads_the_store_fields(self):
        part = identity("C5380687")
        assert part.part == "C5380687"
        assert part.mpn
        assert part.package
        assert part.bundle.startswith("C5380687")

    def test_manifest_serialises(self):
        from libs.bundle import Manifest

        manifest = Manifest(part=identity("C25804"), output="/tmp/out", model_prefix="/m")
        payload = manifest.as_dict()
        assert payload["part"]["lcsc"] == "C25804"
        assert payload["artefacts"] == []
        json.dumps(payload)  # must be JSON-serialisable
