"""Tool nose compensation in the X/Z plane. Side is +1 for left and -1 for right."""

import math
from dataclasses import dataclass, replace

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


@dataclass(frozen=True)
class CompStep:
    """One compensated move and the programmed one it belongs to."""
    path: Move | Arc
    programmed: Move | Arc
    index: int              # of the programmed move among all moves of the program
    setting: tuple          # side, nose radius and nose vector it was offset with
    start_up: bool          # the move that brings the nose onto the offset path


def join_steps(steps) -> list:
    """The compensated path with its moves joined where the control joins them.

    From B-64604EN-1/01, for the 0i-F; not checked on the machine:
    - the start-up move ends square to the start of the next one (5.2.4),
      coming from the programmed point, where the nose still was (5.4.1);
    - on an inside corner, and outside up to a right angle, two straight
      moves meet where their offset lines cross (5.4.3).
    Sharper outside corners stay open: the control adds moves there, and
    which ones depends on a parameter. So do corners with an arc that is not
    tangent, and a move too short for the nose, where the control alarms.

    Whether two moves belong together is read off the programmed ones. It was
    guessed from the gap between the offset ends, 0.1 mm at most, and a square
    shoulder leaves a gap of the nose radius: every one of them stayed open,
    with the path a nose radius too long.
    """
    path = [step.path for step in steps]
    for n, (first, second) in enumerate(zip(steps, steps[1:])):
        if (second.start_up or second.index != first.index + 1
                or first.programmed.end != second.programmed.start):
            continue
        if first.start_up:
            if isinstance(first.path, Move):
                path[n] = replace(path[n], start=first.programmed.start, end=path[n + 1].start)
        elif (isinstance(first.path, Move) and isinstance(second.path, Move)
                and first.setting == second.setting):
            corner = _corner(path[n], path[n + 1])
            if corner is not None:
                path[n] = replace(path[n], end=corner)
                path[n + 1] = replace(path[n + 1], start=corner)
    return path


def _along(start, end, direction) -> float:
    """How far start to end runs along direction, in radius space."""
    return (end[0] - start[0]) / 2.0 * direction[0] + (end[1] - start[1]) * direction[1]


def _direction(move) -> tuple:
    dr, dz = (move.end[0] - move.start[0]) / 2.0, move.end[1] - move.start[1]
    length = math.hypot(dr, dz)
    return dr / length, dz / length


def _corner(first: Move, second: Move):
    """Where two offset lines meet, or None when the control does not go there."""
    corner = _line_intersection(*first.start, *first.end, *second.start, *second.end)
    if corner is None:
        return None
    before, after = _direction(first), _direction(second)
    if _along(first.end, corner, before) > 0:
        # Outside corner: both moves get longer. Past a right angle the
        # crossing runs away from the part, and the control cuts it short.
        return corner if before[0] * after[0] + before[1] * after[1] > -1e-9 else None
    # Inside: both get shorter, and must not turn round over it.
    if _along(first.start, corner, before) <= 0 or _along(corner, second.end, after) <= 0:
        return None
    return corner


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
