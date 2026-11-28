"""Offline self-test: parsers, writers and geometry, using the bundled fixtures.

Run via ``python lcsc_libs.py selftest``. No network, no KiCad installation needed.
Assertions are the ones that catch a broken conversion: pin counts, pad geometry
against a known land pattern, and structural validity of the emitted files.
"""

from __future__ import annotations

import collections
import json
import re
from pathlib import Path

from easyeda import footprint as easyfp
from easyeda.document import parse_records
from easyeda.model3d import parse_model
from easyeda.symbol import parse_symbol
from kicad.footprint_writer import write_footprint
from kicad.symbol_writer import write_symbol_library
from kicad.validate import check_footprint, check_symbol_library, count_pads

from libs.bundle import identity_of

TOLERANCE = 0.01


class SelftestFailure(AssertionError):
    pass


def _fixture(fixtures: Path, part: str) -> dict:
    path = fixtures / f"{part}.json"
    if not path.exists():
        raise SelftestFailure(f"missing fixture {path.name}")
    return json.loads(path.read_text(encoding="utf-8"))["result"]


def _close(actual: float, expected: float, label: str) -> None:
    if abs(actual - expected) > TOLERANCE:
        raise SelftestFailure(f"{label}: expected {expected:.4f}, got {actual:.4f}")


def run_selftest(fixtures: Path) -> int:
    checks = 0

    # -- symbol conversion -------------------------------------------------
    result = _fixture(fixtures, "C25804")
    identity = identity_of("C25804", result)
    symbol = parse_symbol(result)
    if symbol is None or len(symbol.pins) != 2:
        raise SelftestFailure("C25804 should have a 2-pin symbol")
    numbers = sorted(pin.number for pin in symbol.pins)
    if numbers != ["1", "2"]:
        raise SelftestFailure(f"C25804 pin numbers: {numbers}")
    if len(symbol.rects) != 1:
        raise SelftestFailure("C25804 should have one body rectangle")
    rect = symbol.rects[0]
    x1, y1 = symbol_to_mm(symbol, rect.x1, rect.y1)
    x2, y2 = symbol_to_mm(symbol, rect.x2, rect.y2)
    _close(abs(x2 - x1), 5.08, "C25804 body width")
    _close(abs(y2 - y1), 2.032, "C25804 body height")
    checks += 4

    text, warnings = write_symbol_library(result, identity)
    if text is None:
        raise SelftestFailure(f"C25804 symbol not written: {warnings}")
    check_symbol_library(text, expected_symbol=identity.symbol_name)
    if text.count("(pin ") != 2:
        raise SelftestFailure("C25804 symbol file should contain two pins")
    if "(version 20251024)" not in text:
        raise SelftestFailure("symbol library must carry the KiCad 10 version stamp")
    if "(embedded_fonts no)" not in text:
        raise SelftestFailure("symbol library must end its symbol with (embedded_fonts no)")
    checks += 4

    # -- path and arc drawing ops ------------------------------------------
    # `PT` (path) and `A` (arc) records are drawn geometry. Skipping them is how a
    # symbol loses its lines: C965839 lost both diode bodies and every arrow.
    led = _fixture(fixtures, "C965839")
    led_symbol = parse_symbol(led)
    if led_symbol is None:
        raise SelftestFailure("C965839 should have a symbol")
    if [warning for warning in led_symbol.warnings if "skipped" in warning]:
        raise SelftestFailure(f"C965839 lost drawing ops: {led_symbol.warnings}")
    if len(led_symbol.polylines) != 16:
        raise SelftestFailure(
            f"C965839 should draw 16 polylines, got {len(led_symbol.polylines)}")
    closed = [poly for poly in led_symbol.polylines
              if len(poly.points) == 4 and poly.points[0] == poly.points[-1]]
    if len(closed) != 6:
        raise SelftestFailure(f"C965839 should have 6 closed triangles, got {len(closed)}")
    checks += 3

    arc_symbol = parse_symbol(_fixture(fixtures, "C163691"))
    if arc_symbol is None or len(arc_symbol.polylines) != 4:
        raise SelftestFailure("C163691 should draw four arc humps")
    for poly in arc_symbol.polylines:
        xs = [point[0] for point in poly.points]
        if len(poly.points) < 5:
            raise SelftestFailure("C163691 arcs must be flattened, not truncated")
        if abs((max(xs) - min(xs)) - 7.965) > TOLERANCE:
            raise SelftestFailure("C163691 arc chord width is wrong")
    checks += 2

    # -- footprint conversion ---------------------------------------------
    footprint = easyfp.parse_footprint(result)
    if footprint is None or len(footprint.pads) != 2:
        raise SelftestFailure("C25804 should have a 2-pad footprint")
    centres = sorted(footprint.pad_centres_mm())
    for _number, _x, y, width, height, _rotation in centres:
        _close(width, 0.8065, "C25804 pad width")
        _close(height, 0.8640, "C25804 pad height")
        _close(y, 0.0, "C25804 pad y")
    if centres[0][1] > 0:
        raise SelftestFailure("C25804 pads should be ordered by x")
    checks += 5
    # Pad 1 is on the negative side, pad 2 on the positive side.
    if centres[0][0] != "1":
        raise SelftestFailure(f"C25804 pad order: {[pad[0] for pad in centres]}")
    checks += 1

    fp_text, fp_warnings = write_footprint(result, identity, "PREFIX/test.step")
    if fp_text is None:
        raise SelftestFailure(f"C25804 footprint not written: {fp_warnings}")
    check_footprint(fp_text, expected_name=identity.footprint_name)
    if count_pads(fp_text) != 2:
        raise SelftestFailure("C25804 footprint file should contain two pads")
    if "(version 20260206)" not in fp_text:
        raise SelftestFailure("footprint must carry the KiCad 10 version stamp")
    if "(model " not in fp_text:
        raise SelftestFailure("footprint should reference the model when one is given")
    # The model is authored lying along Y and carries c_rotation 0,0,90; KiCad's
    # 3D frame is Y-up, so the written rotation is negated (measured against
    # kicad-cli's own STEP export) and the offset sits back on the package.
    if not re.search(r"\(rotate\n\s*\(xyz 0 0 -90\)", fp_text):
        raise SelftestFailure("C25804 model must carry its c_rotation negated: (0 0 -90)")
    offset_match = re.search(r"\(offset\n\s*\(xyz ([^)]*)\)", fp_text)
    if not offset_match:
        raise SelftestFailure("C25804 model block must carry its offset")
    mx, my, mz = (float(v) for v in offset_match.group(1).split())
    if abs(mx) > 0.01 or abs(my) > 0.01 or abs(mz) > 0.001:
        raise SelftestFailure(f"C25804 model offset left the package: {mx} {my} {mz}")
    checks += 7

    # -- a fine-pitch package ---------------------------------------------
    lqfp = _fixture(fixtures, "C8734")
    lqfp_fp = easyfp.parse_footprint(lqfp)
    if lqfp_fp is None or len(lqfp_fp.pads) != 48:
        raise SelftestFailure("C8734 should have 48 pads")
    # A QFP has pads on all four sides: the two x values with the most pads are the
    # left and right columns, twelve pads each.
    columns = collections.Counter(round(pad.x, 3) for pad in lqfp_fp.pads)
    column_x, column_pads = columns.most_common(1)[0]
    if column_pads != 12:
        raise SelftestFailure(f"LQFP-48 columns should hold 12 pads, got {column_pads}")
    ys = sorted(pad.y for pad in lqfp_fp.pads if round(pad.x, 3) == column_x)
    pitch = (ys[-1] - ys[0]) / (len(ys) - 1) * easyfp.UNIT_MM
    _close(pitch, 0.5, "LQFP-48 pin pitch")
    span = (max(columns) - min(columns)) * easyfp.UNIT_MM
    if not 8.0 < span < 10.0:
        raise SelftestFailure(f"LQFP-48 pad-row span should be about 9 mm, got {span:.2f}")
    lqfp_text, _ = write_footprint(lqfp, identity_of("C8734", lqfp))
    if lqfp_text is None or count_pads(lqfp_text) != 48:
        raise SelftestFailure("LQFP-48 footprint should contain 48 pads")
    checks += 5

    # -- 3D model reference ----------------------------------------------
    model = parse_model(parse_records((result.get("packageDetail") or {}).get("dataStr")))
    if model is None or not model.uuid:
        raise SelftestFailure("C25804 should reference a 3D model")
    checks += 1

    print(f"selftest OK — {checks} checks passed against {len(list(fixtures.glob('C*.json')))} "
          f"fixtures")
    return 0


def symbol_to_mm(symbol, x: float, y: float) -> tuple[float, float]:
    from easyeda.symbol import to_mm

    return to_mm(symbol, x, y)
