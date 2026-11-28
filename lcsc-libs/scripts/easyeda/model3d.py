"""The 3D model reference carried inside an EasyEDA footprint.

The footprint's ``shape`` list ends with one ``SVGNODE~{json}`` record whose
``attrs`` hold the model UUID, the canvas origin, the rotation and a title. The
geometry itself is a separate download (STEP or OBJ).

Placement follows LCSC3D's ``import_models``: the model sits at ``c_origin``
(rotated by ``c_rotation``, raised by ``z``), and — like LCSC3D's Standard PCB
placement path — a stale ``c_origin`` that disagrees with the model's own SVG
outline is replaced by that outline's bounding-box centre. What is **not**
reproduced is LCSC3D's OBJ-scan anchor correction: without the companion OBJ
the STEP's own raw origin is assumed aligned, so a model whose raw origin is
misaligned still sits wrong — that remains the first thing to check visually.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass

from .document import Record, document, number


@dataclass(frozen=True)
class Model3D:
    """A published 3D model, identified by its EasyEDA UUID."""

    uuid: str
    title: str
    origin: tuple[float, float] = (0.0, 0.0)
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0)
    z: float = 0.0

    @property
    def step_filename(self) -> str:
        return f"{self.title or self.uuid}.step"


def _vector(text: str, size: int) -> tuple[float, ...]:
    values = [number(part) for part in (text or "").split(",")]
    while len(values) < size:
        values.append(0.0)
    return tuple(values[:size])


def _numbers(text: str) -> list[float]:
    values = []
    for token in str(text or "").replace(",", " ").split():
        try:
            values.append(float(token))
        except ValueError:
            return []
    return values


def outline_center(node: dict) -> tuple[float, float] | None:
    """The model SVG's group bbox centre, LCSC3D's ``model_outline_center``.

    Published model outlines use untransformed polyline children; a group
    transform, style or display attribute disqualifies the node, mirroring
    LCSC3D exactly. The result is rounded the way their viewer rounds
    (``Math.round(value * 10000) / 10000``).
    """
    pending, vertices, count = list(node.get("childNodes") or []), [], 0
    while pending:
        child = pending.pop()
        count += 1
        if count > 1024 or not isinstance(child, dict):
            return None
        attrs = child.get("attrs")
        if not isinstance(attrs, dict) or attrs.get("transform") or attrs.get("style") or attrs.get("display"):
            return None
        kind = child.get("nodeName")
        if kind == "g":
            nested = child.get("childNodes")
            if not isinstance(nested, list):
                return None
            pending.extend(nested)
        elif kind in ("polyline", "polygon"):
            pts = _numbers(str(attrs.get("points", "")))
            if not pts or len(pts) % 2:
                return None
            vertices.extend((pts[i], pts[i + 1]) for i in range(0, len(pts), 2))
            if len(vertices) > 200000:
                return None
        else:
            return None
    if not vertices:
        return None
    low = (min(p[0] for p in vertices), min(p[1] for p in vertices))
    high = (max(p[0] for p in vertices), max(p[1] for p in vertices))
    if low[0] >= high[0] or low[1] >= high[1]:
        return None
    # hn.toFixed(..., 4): Math.round(value * 10000) / 10000.
    return tuple(math.floor((a + (b - a) / 2) * 10000 + .5) / 10000 for a, b in zip(low, high))


def rotation_zxy(angles):
    """LCSC3D's source rotation matrix, ``Rz(z) Ry(y) Rx(x)`` composition."""
    x, y, z = (math.radians(float(a)) for a in angles)
    cx, cy, cz, sx, sy, sz = math.cos(x), math.cos(y), math.cos(z), math.sin(x), math.sin(y), math.sin(z)
    return ((cy * cz + sy * sx * sz, -cy * sz + sy * sx * cz, sy * cx),
            (cx * sz, cx * cz, -sx),
            (-sy * cz + cy * sx * sz, sy * sz + cy * sx * cz, cy * cx))


def euler_xyz(matrix):
    """Decompose ``Rz(z) Ry(y) Rx(x)``; return right-handed X/Y/Z degrees."""
    r = matrix
    y = math.asin(max(-1., min(1., -float(r[2][0]))))
    if abs(math.cos(y)) > 1e-9:
        x, z = math.atan2(float(r[2][1]), float(r[2][2])), math.atan2(float(r[1][0]), float(r[0][0]))
    else:
        x, z = math.atan2(-float(r[1][2]), float(r[1][1])), 0.
    return tuple(math.degrees(v) for v in (x, y, z))


def placement_rotation(angles) -> tuple[float, float, float]:
    """The ``(rotate …)`` token KiCad wants for an EasyEDA ``c_rotation``.

    KiCad's 3D model frame is Y-up (the board's Y grows down), so every source
    angle is written negated, exactly as LCSC3D's exporter does.
    """
    return tuple(-float(v) for v in euler_xyz(rotation_zxy(angles)))


def parse_model(records: list[Record]) -> Model3D | None:
    """Return the model referenced by a footprint, or ``None`` when it has none."""
    for record in records:
        if record.op != "SVGNODE":
            continue
        payload = record.fields[1] if len(record.fields) > 1 else ""
        try:
            raw = json.loads(payload)
        except json.JSONDecodeError:
            continue
        attrs = document(raw.get("attrs") if isinstance(raw, dict) else None)
        if not attrs:
            continue
        uuid = str(attrs.get("uuid") or "").strip()
        if not uuid:
            continue
        origin = _vector(str(attrs.get("c_origin") or ""), 2)
        # LCSC3D's rule: a c_origin that disagrees with the model's own outline
        # is stale and is rewritten from that outline.
        center = outline_center(raw) if isinstance(raw, dict) else None
        if center and any(abs(a - b) > 1e-4 for a, b in zip(origin, center)):
            origin = center
        rotation = _vector(str(attrs.get("c_rotation") or ""), 3)
        return Model3D(
            uuid=uuid,
            title=str(attrs.get("title") or "").strip(),
            origin=(origin[0], origin[1]),
            rotation=(rotation[0], rotation[1], rotation[2]),
            z=number(str(attrs.get("z") or "0")),
        )
    return None
