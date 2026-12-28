"""Geometry for the lathe view, with Z horizontal and diameter X vertical."""

import math
from bisect import bisect_right
from dataclasses import dataclass
from itertools import chain
from operator import itemgetter

from .arc_geometry import arc_extrema, distance_to_arc
from .ir import Arc, Move, Point, ProgramAnalysis, Toolpath


def origin_label(analysis: ProgramAnalysis, line: int | None = None) -> str:
    """Label programmed zero without assuming any particular work offset."""
    changes = analysis.datum_changes
    if line is not None:
        end = bisect_right(changes, line, key=itemgetter(0))
        label = changes[end - 1][1] if end else None
        return label or 'X0 Z0'
    labels = {label for _, label in changes if label}
    return labels.pop() if len(labels) == 1 else 'X0 Z0'


def _distance_to_segment(move: Move, point: Point) -> float:
    """Project onto the segment in radius space, clamping at both ends."""
    x, z = move.start
    dr, dz = (move.end[0] - x) / 2., move.end[1] - z
    pr, pz = (point[0] - x) / 2., point[1] - z
    length_sq = dr * dr + dz * dz
    t = min(1., max(0., (pr * dr + pz * dz) / length_sq)) if length_sq else 0.
    return math.hypot(pr - t * dr, pz - t * dz)


def closest_line(path: Toolpath, point: Point, live_line: int | None = None) -> int | None:
    """Pick a visible path or tool marker. Faint future moves are visible too."""
    best = math.inf
    line = None
    for change in path.tool_changes:
        if change.at is not None and (live_line is None or change.line <= live_line):
            distance = math.hypot((point[0] - change.at[0]) / 2., point[1] - change.at[1])
            if distance < best:
                best, line = distance, change.line
    offsets = (m for m in path.compensated if live_line is None or m.line <= live_line)
    for move in chain(path.moves, offsets):
        distance = (distance_to_arc(move, point) if isinstance(move, Arc)
                    else _distance_to_segment(move, point))
        if distance < best:
            best, line = distance, move.line
    return line


def fit_bounds(path: Toolpath, collisions, mirror: bool):
    """Return (z_min, z_max, x_min, x_max), or None for an empty scene."""
    points = []
    for move in chain(path.moves, path.compensated):
        if isinstance(move, Arc):
            points.extend(arc_extrema(move))
        elif move.purpose != 'rapid':
            points.extend((move.start, move.end))
    for hit in collisions:
        points.extend((hit.start, hit.end) if isinstance(hit, Move) else hit[:2])
    stock = path.stock
    if stock:
        back = stock.z_front - stock.length
        points.extend(((stock.diameter, stock.z_front), (0., back)))
        if mirror:
            points.append((-stock.diameter, back))
    # Frame the cuts, leaving distant tool-change positions out unless the
    # program consists entirely of rapids.
    if not points:
        for move in path.moves:
            points.extend((move.start, move.end))
    if not points:
        return None
    points.append((0., 0.))  # programmed origin
    xs, zs = zip(*points)
    return min(zs), max(zs), min(xs), max(xs)


def _stable_limits(low, high, previous, min_pad):
    pad = max(min_pad, (high - low) * 0.1)
    proposed = low - pad, high + pad
    if previous is None or low < previous[0] or high > previous[1]:
        return proposed
    width = previous[1] - previous[0]
    if abs(proposed[1] - proposed[0] - width) > 0.2 * max(width, 0.1):
        return proposed
    return previous


def fit_limits(bounds, previous_z, previous_x):
    """Keep small edits stable while all geometry fits, before aspect correction."""
    z_min, z_max, x_min, x_max = bounds
    # Ten units of diameter give the same physical margin as five along Z.
    return (_stable_limits(z_min, z_max, previous_z, 5.),
            _stable_limits(x_min, x_max, previous_x, 10.))


# A step in diameter this big (mm) is a shoulder, drawn as a line across the
# view. Smaller ones are the slices of a chamfer or a radius.
SHOULDER_MIN = 1.0


@dataclass
class StockProfile:
    """Filled polygons and visible and hidden edges in plot coordinates."""
    outlines: list
    section: list
    view: list
    hidden: list


def _segments(points, mirror=False):
    """A polyline of (X, Z) points as ((z, x), (z, x)) segments.

    Stretches that lie on the centre line are left out: that is where the
    section ends, and the centre line is drawn there already.
    """
    sign = -1.0 if mirror else 1.0
    return [((z0, sign * x0), (z1, sign * x1))
            for (x0, z0), (x1, z1) in zip(points, points[1:])
            if not (x0 == 0.0 and x1 == 0.0)]


def stock_profile(model) -> StockProfile:
    """Convert the remaining material to a section and a mirrored side view."""
    outlines, section, view, hidden = [], [], [], []
    for first, stop in model.pieces():
        outer = model.edge('outer', first, stop)
        inner = model.edge('inner', first, stop)
        outlines.append([(z, x) for x, z in outer + inner[::-1]])
        section += _segments(outer) + _segments(inner)
        view += _segments(outer, mirror=True)
        hidden += _segments(inner, mirror=True)
        # The back face and the front face: from the bore to the outside
        # in the section, from the centre line in the view.
        for i in (0, -1):
            z = outer[i][1]
            section.append(((z, inner[i][0]), (z, outer[i][0])))
            view.append(((z, 0.0), (z, -outer[i][0])))
    # A shoulder is the edge of a face, seen side on: a line across the
    # whole half, not only the step.
    radii, cores = model.outer, model.inner
    for i in range(len(radii) - 1):
        if (2.0 * abs(radii[i + 1] - radii[i]) > SHOULDER_MIN
                and radii[i] > cores[i] and radii[i + 1] > cores[i + 1]):
            z = model.z_back + (i + 1) * model.cell
            view.append(((z, 0.0), (z, -2.0 * max(radii[i], radii[i + 1]))))
    return StockProfile(outlines, section, view, hidden)
