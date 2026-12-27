# arc_geometry.py — arc angle maths for the plotter and the stock model, free of
# GUI dependencies.
#
# Kept out of gcode_plotter so the direction logic can be tested on a bare
# interpreter, like the parser and the lint engine. Whether an operator sees the
# programmed arc or its complement is not a cosmetic question, so it belongs in
# the fast CI job rather than behind a Qt import.
#
# An arc is an ir.Arc: X a diameter, the centre absolute.
import math

# Default chord count when sampling arcs for collision, contour, and clearance
# checks. Kept here so the parser and linter share the same approximation.
ARC_SAMPLE_STEPS = 24


def _arc(arc) -> tuple:
    """(start, end, centre, radius, clockwise) of an ir.Arc."""
    return arc.start, arc.end, arc.centre, arc.radius, arc.clockwise


def is_full_circle(arc) -> bool:
    x1, z1 = arc.start
    x2, z2 = arc.end
    return abs(x1 - x2) < 1e-9 and abs(z1 - z2) < 1e-9


def arc_thetas(arc) -> tuple:
    """Returns (theta1, theta2) for matplotlib from one parsed G02/G03 arc.

    matplotlib's Arc always sweeps counter-clockwise from theta1 to theta2, and
    normalises both angles modulo 360 before drawing. An arc that runs the
    other way is therefore drawn by handing over the two endpoints the other
    way round -- the same set of points, traversed the other way, which for a
    static patch looks identical.

    Subtracting 360 from theta2 does not work: the normalisation undoes it and
    the complementary arc comes out. Note the asymmetry -- the same subtraction
    applied to theta1 does survive, which is why only G02 was ever wrong.

    Angles are computed in radius space because X values are diameters.
    """
    (x1, z1), (x2, z2), (cx, cz), _radius, clockwise = _arc(arc)

    cr = cx / 2.0
    angle1 = math.degrees(math.atan2(z1 - cz, x1 / 2.0 - cr))
    angle2 = math.degrees(math.atan2(z2 - cz, x2 / 2.0 - cr))

    if is_full_circle(arc):
        # Full circle: I/K with no X/Z, so the endpoints and therefore the
        # angles coincide. Leaving it at angle1 twice makes matplotlib draw
        # nothing at all, so hand back a whole turn. Direction does not matter
        # here -- both ways cover the same points.
        return angle1, angle1 + 360.0

    # Which way round is decided in the plane these angles live in, not in the
    # one the operator sees. atan2 was taken over (radius, Z) with the radius
    # as the abscissa, and that is the transpose of the picture a lathe control
    # draws -- Z across, X up. Transposing reflects the plane, so a G02 that is
    # clockwise on screen runs counter-clockwise here, and matplotlib, which
    # only ever sweeps counter-clockwise, wants its endpoints in that order.
    # Handing them over the other way round drew the complement: the quarter
    # circle of a shoulder fillet came out as the remaining three quarters.
    if clockwise:      # G02
        return angle1, angle2
    return angle2, angle1   # G03


def arc_sweep(arc) -> float:
    """Degrees the arc covers, following matplotlib's own normalisation.

    Path.arc shifts theta2 into the turn above theta1 and, when the two are
    written differently but land on the same angle, adds a further full turn.
    A plain (theta2 - theta1) % 360 gets the full circle wrong -- it yields 0.
    """
    # For an oblique start, (angle + 360) - 360 can round just above
    # angle, collapsing a whole turn into a fraction of a degree.
    if is_full_circle(arc):
        return 360.0
    theta1, theta2 = arc_thetas(arc)
    eta2 = theta2 - 360.0 * math.floor((theta2 - theta1) / 360.0)
    if theta2 != theta1 and eta2 <= theta1:
        eta2 += 360.0
    return eta2 - theta1


def sample_arc(arc, steps: int = ARC_SAMPLE_STEPS) -> list:
    """The arc as steps + 1 points (X, Z), both ends included, in travel order.

    X is a diameter, as everywhere in the toolpath. arc_thetas hands back
    the pair matplotlib wants, which for a counter-clockwise arc means the end
    angle first -- fine for a static patch, and fine for the collision check,
    which only looks at neighbouring pairs. A contour has to come out the way
    the tool runs it, so that case is turned back round here.
    """
    theta1, _theta2 = arc_thetas(arc)
    sweep = arc_sweep(arc)
    _start, _end, (cx, cz), radius, clockwise = _arc(arc)
    cr = cx / 2.0

    points = []
    for step in range(steps + 1):
        angle = math.radians(theta1 + sweep * step / steps)
        points.append((2.0 * (cr + radius * math.cos(angle)),
                       cz + radius * math.sin(angle)))
    if not clockwise:
        points.reverse()
    return points


def distance_to_arc(arc, point) -> float:
    """Shortest distance in mm from an (X diameter, Z) point to the swept arc."""
    x, z = point
    cx, cz = arc.centre
    dr, dz = (x - cx) / 2., z - cz
    angle = math.degrees(math.atan2(dz, dr))
    start, _ = arc_thetas(arc)
    if (angle - start) % 360 <= arc_sweep(arc):
        return abs(math.hypot(dr, dz) - arc.radius)
    # The closest point on the circle falls outside this arc.
    return min(math.hypot((x - px) / 2., z - pz) for px, pz in (arc.start, arc.end))


def arc_extrema(arc):
    """Endpoints and axis extrema on the swept arc, in (X diameter, Z)."""
    yield arc.start
    yield arc.end
    start, _ = arc_thetas(arc)
    sweep = arc_sweep(arc)
    x, z = arc.centre
    r = arc.radius
    # arc_thetas measures angles from the positive radius axis towards Z.
    for angle, point in ((0, (x + 2 * r, z)), (90, (x, z + r)),
                         (180, (x - 2 * r, z)), (270, (x, z - r))):
        if (angle - start) % 360 <= sweep:
            yield point
