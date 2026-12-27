"""Tool nose compensation in the X/Z plane. Side is +1 for left and -1 for right."""

import math
from dataclasses import replace

from .ir import Arc, Move


class ArcTooTight(ValueError):
    """The requested nose offset would leave no arc."""


def left_normal(dr, dz, length) -> tuple:
    """Unit normal to the left of the direction of travel, as (X, Z).

    Compensation happens in the G18 plane, and ISO reads left from +Y.
    Drawn the way a lathe control draws it -- Z to the right, X upwards --
    +Y points at the reader, so left is the plain counter-clockwise quarter
    turn of that picture: (Z, X) -> (-X, Z), which in the (X, Z) ordering
    used here is (dr, dz) -> (dz, -dr). Turning in the (X, Z) plane instead
    mirrors the picture and swaps G41 with G42. That is what this code did
    before, and it put OD turning on a rear tool post -- G42 on this
    machine -- on the wrong side of the contour.
    """
    return dz / length, -dr / length


def offset_segment(move: Move, side, tnr, nose) -> Move | None:
    """Compensated path for one linear move, in diameter coordinates."""
    (x1, z1), (x2, z2) = move.start, move.end
    r1, r2 = x1 / 2.0, x2 / 2.0
    dr, dz = r2 - r1, z2 - z1
    length = math.hypot(dr, dz)
    if length <= 1e-6:
        return

    nr, nz = left_normal(dr, dz, length)
    nose_r, nose_z = nose
    offr = side * nr * tnr - nose_r
    offz = side * nz * tnr - nose_z

    return Move(move.line, ((r1 + offr) * 2.0, z1 + offz),
                ((r2 + offr) * 2.0, z2 + offz), 'comp')


def offset_arc(arc: Arc, side, tnr, nose) -> Arc | None:
    """Compensated path for one arc, concentric with the programmed one.

    Whether the compensated radius grows or shrinks follows from the
    geometry, not from the G-code alone -- reading G41 as "always larger"
    got every second arc backwards. The tangent at any point of an arc is
    the radius vector turned a quarter turn, counter-clockwise for G03 and
    clockwise for G02. Turning it once more to reach the left normal
    therefore lands on minus the radius vector for G03 and on plus it for
    G02: the offset runs along the radius, and which way is decided by
    direction of travel and compensation side together.

    The endpoints move with it. They used to be copied from the programmed
    arc while the radius changed underneath them, leaving a centre, a
    radius and two endpoints that no single arc could satisfy.
    """
    cr, cz = arc.centre[0] / 2.0, arc.centre[1]
    outward = side * (1.0 if arc.clockwise else -1.0)
    comp_radius = arc.radius + outward * tnr
    if comp_radius <= 1e-9:
        raise ArcTooTight(f'Nose radius {tnr:g} mm does not fit into the '
                         f'R{arc.radius:g} arc — no compensated path exists')

    nose_r, nose_z = nose
    moved = []
    for (x, z) in (arc.start, arc.end):
        ur, uz = x / 2.0 - cr, z - cz
        distance = math.hypot(ur, uz)
        if distance < 1e-9:
            return
        moved.append(((cr + ur / distance * comp_radius - nose_r) * 2.0,
                      cz + uz / distance * comp_radius - nose_z))

    return Arc(arc.line, moved[0], moved[1], ((cr - nose_r) * 2.0, cz - nose_z),
               comp_radius, arc.clockwise, 'comp')


def intersect_corners(moves):
    """Intersects corners of compensated paths (Lookahead Corner Handling)"""
    # Consecutive straight moves of the compensated path; an arc between
    # two of them leaves them apart, which the distance check catches.
    straight = [i for i, move in enumerate(moves) if isinstance(move, Move)]
    for a, b in zip(straight, straight[1:]):
        seg1 = moves[a]
        seg2 = moves[b]

        (x1, z1), (x2, z2) = seg1.start, seg1.end
        (x3, z3), (x4, z4) = seg2.start, seg2.end

        # Check if segments are connected (end point of seg1 near start point of seg2)
        dist = math.hypot(x2 - x3, z2 - z3)
        if dist > 0.1:  # Not connected, skip
            continue

        # Calculate intersection point of the two lines
        intersection = _line_intersection(x1, z1, x2, z2, x3, z3, x4, z4)

        if intersection is not None:
            ix, iz = intersection
            # Update end point of seg1 and start point of seg2
            moves[a] = replace(seg1, end=(ix, iz))
            moves[b] = replace(seg2, start=(ix, iz))


def _line_intersection(x1, z1, x2, z2, x3, z3, x4, z4):
    """
    Calculates intersection point of two lines (not segments, but infinite lines).
    Line 1: through (x1,z1) and (x2,z2)
    Line 2: through (x3,z3) and (x4,z4)
    Returns: (x, z) or None if parallel
    """
    # Direction vectors
    dx1 = x2 - x1
    dz1 = z2 - z1
    dx2 = x4 - x3
    dz2 = z4 - z3

    # Determinant (cross product in 2D)
    det = dx1 * dz2 - dz1 * dx2

    # Parallel or identical
    if abs(det) < 1e-10:
        return None

    # Parameter t for Line 1
    t = ((x3 - x1) * dz2 - (z3 - z1) * dx2) / det

    # Intersection point
    ix = x1 + t * dx1
    iz = z1 + t * dz1

    return (ix, iz)
