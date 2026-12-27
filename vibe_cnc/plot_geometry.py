"""Automatic framing for the lathe view, with Z horizontal and diameter X vertical."""

from itertools import chain

from .arc_geometry import arc_extrema
from .ir import Arc, Move, Toolpath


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
