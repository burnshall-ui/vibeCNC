"""Clip segments and sampled arcs against the configured chuck in diameter space."""

from .arc_geometry import ARC_SAMPLE_STEPS, sample_arc
from .ir import Arc


def chuck_collision(move, chuck_z, chuck_diameter, *, steps=ARC_SAMPLE_STEPS):
    """Keep the original straight move or the first colliding chord of an arc."""
    if chuck_z is None:
        return None
    if isinstance(move, Arc):
        span = first_collision_span(sample_arc(move, steps), chuck_z, chuck_diameter)
        if span is not None:
            return [span[0], span[1], move.line]
    elif hits_chuck(*move.start, *move.end, chuck_z, chuck_diameter):
        return move
    return None


def hits_chuck(x1, z1, x2, z2, chuck_z, chuck_diameter) -> bool:
    """Does the straight move from (x1,z1) to (x2,z2) enter the chuck?

    The chuck is the region behind the chuck face that is no wider than the
    jaws: z < chuck_z and |X| < chuck_diameter. X values are diameters and
    the plot mirrors about the centre line, hence the absolute value.

    Clipping the segment's parameter interval against the three half-planes
    catches the case the old endpoint test could not: a move that crosses
    the chuck while both of its endpoints sit outside.
    """
    if chuck_z is None:
        return False
    lo, hi = 0.0, 1.0
    lo, hi = _clip_below(lo, hi, z1, z2 - z1, chuck_z)
    if chuck_diameter is not None:
        dx = x2 - x1
        lo, hi = _clip_below(lo, hi, x1, dx, chuck_diameter)
        lo, hi = _clip_above(lo, hi, x1, dx, -chuck_diameter)
    # A grazing touch leaves a single point, which is the limit, not a crash.
    return hi - lo > 1e-9


def _clip_below(lo, hi, start, delta, bound):
    """Narrow [lo,hi] to the part where start + t*delta < bound."""
    if abs(delta) < 1e-12:
        return (lo, hi) if start < bound else (1.0, 0.0)
    t = (bound - start) / delta
    return (lo, min(hi, t)) if delta > 0 else (max(lo, t), hi)


def _clip_above(lo, hi, start, delta, bound):
    """Narrow [lo,hi] to the part where start + t*delta > bound."""
    if abs(delta) < 1e-12:
        return (lo, hi) if start > bound else (1.0, 0.0)
    t = (bound - start) / delta
    return (max(lo, t), hi) if delta > 0 else (lo, min(hi, t))


def first_collision_span(points, chuck_z, chuck_diameter):
    """First sampled span of the arc that enters the chuck, or None.

    Returning the span rather than a flag keeps the recorded collision on
    the part of the arc that actually offends. Start and end coincide on a
    full circle, so the chord would have been a single point.
    """
    if chuck_z is None:
        return None
    previous = None
    for point in points:
        if previous is not None and hits_chuck(*previous, *point, chuck_z, chuck_diameter):
            return previous, point
        previous = point
    return None
