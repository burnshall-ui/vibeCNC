"""Decode FANUC I/K offsets and signed R words into absolute arcs."""

import math

from .compensation import left_normal
from .ir import Arc, Point


def programmed_arc(
    line_num: int,
    start: Point,
    end: Point,
    clockwise: bool,
    offsets: Point | None,
    radius: float | None,
    warn,
) -> Arc | None:
    """Resolve the centre in radius space. I/K take precedence over R."""
    r1, z1 = start[0] / 2.0, start[1]
    r2, z2 = end[0] / 2.0, end[1]
    if offsets is not None:
        i, k = offsets
        cr, cz = r1 + i, z1 + k
        radius = math.hypot(i, k)
        end_radius = math.hypot(r2 - cr, z2 - cz)
        # Numerical tolerance for the simulator, independent of control parameters.
        if not radius or not math.isclose(radius, end_radius, abs_tol=1e-6):
            warn(
                line_num,
                "ARC_INVALID_CENTER",
                f"I/K need a common nonzero radius. Start {radius:.9g} mm, "
                f"end {end_radius:.9g} mm. No arc drawn.",
            )
            return None
    elif radius is not None:
        centre = _center_from_r(r1, z1, r2, z2, radius, clockwise, line_num, warn)
        if centre is None:
            return None
        cr, cz, radius = centre
    else:
        warn(line_num, "ARC_NO_CENTER", "G02/G03 without I/K and without R — no arc can be drawn")
        return None

    return Arc(line_num, start, end, (cr * 2.0, cz), radius, clockwise)


def _center_from_r(r1, z1, r2, z2, r_word, clockwise, line_num, warn):
    """Arc centre from an R word, in radius space.

    Fanuc convention: a positive R selects the arc of 180 degrees or less,
    a negative R the one greater than 180. Returns (cr, cz, radius), or
    None when no circle of that radius passes through both endpoints — in
    which case a warning has been recorded rather than a silent null arc.
    """
    radius = abs(r_word)
    dr = r2 - r1
    dz = z2 - z1
    chord = math.hypot(dr, dz)
    if chord < 1e-9:
        warn(
            line_num,
            "ARC_R_ZERO_CHORD",
            "R arc needs two distinct endpoints; a full circle needs I/K",
        )
        return None

    half_chord = chord / 2.0
    if radius < half_chord - 1e-9:
        warn(
            line_num,
            "ARC_R_TOO_SMALL",
            f"R{r_word:g} is below half the chord ({half_chord:.4f} mm) — "
            "no arc of that radius reaches both endpoints",
        )
        return None

    # Distance from chord midpoint to centre.
    height = math.sqrt(max(radius * radius - half_chord * half_chord, 0.0))
    # Which of the two candidate centres. The centre of curvature lies to
    # the left of the direction of travel for a counter-clockwise arc and
    # to the right for a clockwise one; a negative R picks the other one,
    # which is the same circle traversed the long way round.
    #
    # Left is the left of the picture the control draws -- see
    # left_normal. Taking the normal in the (X, Z) plane instead mirrors
    # it, and mirroring puts every R arc on the wrong side of its chord:
    # a hemisphere on the face came out as a hollow, and the I/K form of
    # the same arc disagreed with the R form.
    nr, nz = left_normal(dr, dz, chord)
    side = (-1.0 if clockwise else 1.0) * (-1.0 if r_word < 0 else 1.0)

    cr = (r1 + r2) / 2.0 + side * height * nr
    cz = (z1 + z2) / 2.0 + side * height * nz
    return cr, cz, radius
