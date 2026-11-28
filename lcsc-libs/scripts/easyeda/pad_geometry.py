"""Copper-contour geometry for pads, ported from LCSC3D's ``eda_geometry.py``.

LCSC3D recognises standard shapes inside ``POLYGON`` pads — a contour that is a
rectangle, an octagon or a capsule within tolerance is emitted as that native
pad instead of custom copper — and, for contours that really are custom, finds
a circular electrical anchor that lies wholly inside the copper. Both rules are
ported here so lcsc-libs pads match LCSC3D rule for rule. Only the failure
handling differs: LCSC3D refuses the export, this skill warns and degrades.

Coordinates are EasyEDA canvas units with Y growing downwards, exactly as they
arrive in the ``PAD`` record's point list; rotation uses EasyEDA's degrees.
"""

from __future__ import annotations

import heapq
import math
from dataclasses import dataclass

#: Contour match bound in canvas units (0.00127 mm), LCSC3D's ``PAD_TOLERANCE``.
PAD_TOLERANCE = 0.005


@dataclass(frozen=True)
class PadOutline:
    """A validated copper contour; ``shape`` is set when it is a native pad."""

    vertices: tuple[tuple[float, float], ...]
    shape: str | None  # 'RECT' | 'OCTAGON' | 'OVAL' when recognised
    center: tuple[float, float]
    size: tuple[float, float]
    rotation: float


def _distance(point, start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    if not length:
        return math.dist(point, start)
    t = max(0, min(1, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / (length * length)))
    return math.dist(point, (start[0] + t * dx, start[1] + t * dy))


def _segments_point_distance(p, edges):
    return min(_distance(p, a, b) for a, b in edges)


def pad_outline(vertices, rotation=0.0, tolerance=PAD_TOLERANCE):
    """Recognise geometry rather than treating every POLYGON as a custom pad.

    A standard contour must match in both directions, including edge interiors;
    its bounding box alone never qualifies it. Tiny vendor steps may be within
    tolerance, but real notches, chamfers and holes must remain custom geometry.
    Returns ``None`` when the contour is unusable instead of raising, because a
    broken pad in one package must not fail the whole fetch.
    """
    clean = []
    for vertex in vertices:
        p = (float(vertex[0]), float(vertex[1]))
        if not all(math.isfinite(v) for v in p):
            return None
        if not clean or math.dist(p, clean[-1]) > 1e-9:
            clean.append(p)
    if len(clean) > 1 and math.dist(clean[0], clean[-1]) <= 1e-9:
        clean.pop()
    if len(clean) < 3 or len(clean) > 2048:
        return None
    # Work relative to a nearby point to avoid cancellation at large page origins.
    origin = clean[0]
    contour = [(p[0] - origin[0], p[1] - origin[1]) for p in clean]
    edges = list(zip(contour, contour[1:] + contour[:1]))

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    def intersects(a, b, c, d):
        if (max(a[0], b[0]) < min(c[0], d[0]) - 1e-9 or
                max(c[0], d[0]) < min(a[0], b[0]) - 1e-9 or
                max(a[1], b[1]) < min(c[1], d[1]) - 1e-9 or
                max(c[1], d[1]) < min(a[1], b[1]) - 1e-9):
            return False
        ac, ad, ca, cb = cross(a, b, c), cross(a, b, d), cross(c, d, a), cross(c, d, b)
        return ac * ad <= 0 and ca * cb <= 0

    for i, (a, b) in enumerate(edges):
        for j in range(i + 2, len(edges)):
            if i == 0 and j == len(edges) - 1:
                continue
            if intersects(a, b, *edges[j]):
                return None  # self-intersecting or duplicated-edge contour
    area = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in edges)) / 2
    if area <= 1e-12:
        return None

    def matches(points, template):
        # Segment midpoints catch chords across a notch or a curved boundary.
        def samples(p):
            return p + [((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
                        for a, b in zip(p, p[1:] + p[:1])]

        def directed(a, b):
            target = list(zip(b, b[1:] + b[:1]))
            return all(min(_distance(p, x, y) for x, y in target) <= tolerance for p in samples(a))

        return directed(points, template) and directed(template, points)

    longest = max(edges, key=lambda edge: math.dist(*edge))
    edge_angle = math.degrees(math.atan2(-(longest[1][1] - longest[0][1]),
                                          longest[1][0] - longest[0][0])) % 180
    angles = list(dict.fromkeys([rotation % 360, 0.0, edge_angle]))
    for angle in angles:
        rad = math.radians(angle)
        c, s = math.cos(rad), math.sin(rad)
        local = [(c * x - s * y, -s * x - c * y) for x, y in contour]
        xmin, xmax = min(p[0] for p in local), max(p[0] for p in local)
        ymin, ymax = min(p[1] for p in local), max(p[1] for p in local)
        w, h = xmax - xmin, ymax - ymin
        if min(w, h) <= 2 * tolerance:
            continue
        cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
        centered = [(x - cx, y - cy) for x, y in local]
        rectangle = [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]
        kind = 'RECT' if matches(centered, rectangle) else None
        if kind is None:
            bevel = min(w, h) / 4
            octagon = [(-w / 2 + bevel, -h / 2), (w / 2 - bevel, -h / 2), (w / 2, -h / 2 + bevel),
                       (w / 2, h / 2 - bevel), (w / 2 - bevel, h / 2), (-w / 2 + bevel, h / 2),
                       (-w / 2, h / 2 - bevel), (-w / 2, -h / 2 + bevel)]
            if matches(centered, octagon):
                kind = 'OCTAGON'
        if kind is None and len(centered) >= 8:
            # A round pad with unequal dimensions is a capsule, not an ellipse.
            radius = min(w, h) / 2
            steps = max(16, math.ceil(math.pi / math.acos(max(-1., 1 - tolerance / (4 * radius)))))
            if steps > 1024:
                continue  # keep very large / complex geometry as a custom contour
            shift = abs(w - h) / 2
            capsule = []
            for side in (0, 1):
                for i in range(steps + 1):
                    a = -math.pi / 2 + side * math.pi + i * math.pi / steps
                    u, v = radius * math.cos(a) + (shift if side == 0 else -shift), radius * math.sin(a)
                    capsule.append((u, v) if w >= h else (-v, u))
            if matches(centered, capsule):
                kind = 'OVAL'
        if kind:
            center = (origin[0] + c * cx - s * cy, origin[1] - s * cx - c * cy)
            return PadOutline(tuple(clean), kind, center, (w, h), angle)
    xmin, xmax = min(p[0] for p in clean), max(p[0] for p in clean)
    ymin, ymax = min(p[1] for p in clean), max(p[1] for p in clean)
    return PadOutline(tuple(clean), None, ((xmin + xmax) / 2, (ymin + ymax) / 2),
                      (xmax - xmin, ymax - ymin), rotation)


def polygon_anchor(vertices, preferred, tolerance=0.005):
    """Find a circular electrical anchor wholly inside a custom copper polygon.

    Keep the vendor centre when possible. Concave polygons can have their
    bounding-box centre outside the copper; bounded cell subdivision finds an
    interior point without adding copper outside the original outline. Returns
    ``(point, clearance)`` where the clearance is the signed distance to the
    nearest edge (negative when the point lies outside the copper).
    """
    if len(vertices) < 3:
        return preferred, -math.inf
    edges = list(zip(vertices, vertices[1:] + vertices[:1]))

    def distance(p):
        inside = False
        for a, b in edges:
            if (a[1] > p[1]) != (b[1] > p[1]) and p[0] < (b[0] - a[0]) * (p[1] - a[1]) / (b[1] - a[1]) + a[0]:
                inside = not inside
        d = _segments_point_distance(p, edges)
        return d if inside else -d

    clearance = distance(preferred)
    if clearance > tolerance:
        return preferred, clearance
    xmin, xmax = min(v[0] for v in vertices), max(v[0] for v in vertices)
    ymin, ymax = min(v[1] for v in vertices), max(v[1] for v in vertices)
    h = max(xmax - xmin, ymax - ymin) / 2
    if not h:
        return preferred, clearance
    best, best_d = preferred, clearance
    cells = []

    def cell(x, y, half):
        d = distance((x, y))
        heapq.heappush(cells, (-(d + half * math.sqrt(2)), x, y, half, d))

    cell((xmin + xmax) / 2, (ymin + ymax) / 2, h)
    count = 0
    while cells:
        bound, x, y, half, d = heapq.heappop(cells)
        if d > best_d:
            best, best_d = (x, y), d
        if -bound - best_d <= tolerance:
            continue
        count += 1
        if count > 20000:
            break  # LCSC3D refuses here; keep the best point found so far
        half /= 2
        for dx, dy in ((-half, -half), (-half, half), (half, -half), (half, half)):
            cell(x + dx, y + dy, half)
    return best, best_d
