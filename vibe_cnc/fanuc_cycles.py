"""FANUC pass geometry in diameter coordinates, without parser or tool state."""

import math

# More passes than this is a slip, not a thread: a first cut of 0.001 asks for
# hundreds of thousands, and drawing them would hang the window.
THREAD_PASS_LIMIT = 200

# More passes than this is a slip, as for a thread.
PATTERN_PASS_LIMIT = 200

# The same guard for a groove. A wide groove deep in small pecks is a few
# hundred; a P1 (one micron) is tens of thousands and hangs the window.
GROOVE_PECK_LIMIT = 1000

# X is a diameter, so an amount given as a radius counts twice along it.
AXIS_SCALE = (2.0, 1.0)


def pattern_passes(contour, passes, relief_x, relief_z, allowance_x, allowance_z):
    """G73 contours from full relief through the final allowance."""
    for n in range(1, min(passes, PATTERN_PASS_LIMIT) + 1):
        # From all of the relief on the first pass to none on the last;
        # a single pass is the last. The relief is a radius, X a diameter.
        share = (passes - n) / (passes - 1) if passes > 1 else 0.0
        shift_x = 2.0 * relief_x * share + allowance_x
        shift_z = relief_z * share + allowance_z
        yield [(x + shift_x, z + shift_z) for (x, z) in contour]


# Bound the work before recording any moves, including when a tiny depth
# rounds away at the starting coordinate.
ROUGHING_PASS_LIMIT = 1000


def roughing_levels(contour, rough, start, level, depth):
    """G71/G72 layers before the final pass, or None if expansion is unsafe."""
    # Which way the passes march, and which way they cut, is read off the
    # contour rather than off the sign of the allowance: turning outside
    # goes down in diameter, boring goes up, and the contour says which.
    # What counts is where it goes from the start point, A to A' in
    # B-64604EN-1/01, 4.2.1 -- on the programmed contour: the allowance
    # can move a point that is level with the start past it. A first point
    # level with the start says nothing, so the next one that is not does.
    toward = next((point[level] - start[level] for point in contour
                   if abs(point[level] - start[level]) > 1e-6), 0.0)
    levels = [point[level] for point in rough]
    far = min(levels) if toward < 0.0 else max(levels)
    # U of the first block is a depth in radius, so a G71 layer is twice
    # that in diameter. G72 steps along Z, where the word means itself.
    step = depth * (2.0 if level == 0 else 1.0)
    step = abs(step) if far > start[level] else -abs(step)

    # Compute each position from the start. Repeated decimal additions can
    # leave a phantom layer at the final contour and trip the pass limit.
    layers = []
    distance = abs(far - start[level])
    for n in range(1, ROUGHING_PASS_LIMIT + 2):
        advance = n * step
        if abs(advance) >= distance or math.isclose(abs(advance), distance, rel_tol=1e-14):
            return layers
        position = start[level] + advance
        if position == (layers[-1] if layers else start[level]):
            return None
        layers.append(position)
    return None


def roughing_pass(value, level, travel, start, rough, forward, retract):
    """Entry, cut endpoint, escape corner and return point of one layer."""
    limit = _contour_limit(rough, level, travel, value, forward)

    def point(level_value, travel_value):
        return ((level_value, travel_value) if level == 0
                else (travel_value, level_value))

    entry = point(value, start[travel])
    end = point(value, limit)
    # Escape by R at 45 degrees, away from the wall that stopped the pass,
    # at cutting feed: B-64604EN-1/01, 4.2.1, type I (3) and type II (3);
    # G72 is the same (4.2.2). It was drawn as a rapid. Only the way back
    # to the start is a rapid. R is a radius, so whichever of the two
    # moves runs in X is twice it on the diameter: G71 escapes outwards in
    # X, G72 back along X -- where it used to go R/2, 63 degrees, not 45.
    away = retract * (1.0 if start[level] > value else -1.0)
    back = -retract * forward
    corner = point(value + away * (2.0 if level == 0 else 1.0),
                   limit + back * (2.0 if travel == 0 else 1.0))
    return entry, end, corner, point(corner[level], start[travel])


def _contour_limit(rough, level, travel, value, forward):
    """How far a pass at `value` gets before the contour is in the way.

    The pass stops at the first material it meets, which is the crossing
    that comes first along the direction of travel. With no crossing at all
    the layer clears the whole contour and runs to its far end. This is the
    type I reading of the cycle: material behind a pocket is left for a
    later layer rather than undercut.
    """
    crossings = []
    for first, second in zip(rough, rough[1:]):
        low, high = sorted((first[level], second[level]))
        if low - 1e-9 <= value <= high + 1e-9:
            span = second[level] - first[level]
            if abs(span) < 1e-12:
                crossings.extend((first[travel], second[travel]))
            else:
                ratio = (value - first[level]) / span
                crossings.append(first[travel]
                                 + ratio * (second[travel] - first[travel]))

    if not crossings:
        # Nothing at this level: the layer runs past the whole contour.
        beyond = [point[travel] for point in rough]
        return max(beyond) if forward > 0 else min(beyond)

    return min(crossings) if forward > 0 else max(crossings)


def box_corners(mode, start, target, taper):
    """Entry and return corners of a single G90, G92 or G94 pass."""
    start_x, start_z = start
    target_x, target_z = target
    if mode == 'G94':
        # R is the taper along Z: how far the start of the facing pass
        # lies from its end (sign as for G90; the sign table of the
        # manual, 4.1.3.2, was not compared).
        entry = (start_x, target_z + taper)
        corner = (target_x, start_z)
    else:
        # R is the taper: the difference in *radius* between the start of
        # the cut and its end, so the entry diameter is that much wider.
        entry = (target_x + 2.0 * taper, start_z)
        corner = (start_x, target_z)
    return entry, corner


def thread_depths(height, first, allowance, minimum, finishes):
    """Depth of every pass, from the crest inwards, in the order they are cut.

    The roughing passes get shallower. The first is `first` deep and the
    control keeps the amount of material per pass about equal; for a V
    thread that makes the depth after n passes first * sqrt(n), so each
    pass adds first * (sqrt(n) - sqrt(n-1)). A pass never adds less than
    dmin, which is why the sequence ends in equal steps. Roughing stops
    short of the full height by the finishing allowance. Then come the
    finishing passes, all at the full height: the first takes off the
    allowance and the rest spring off what the tool pushed aside.

    Returns (depths, complete); incomplete means the pass limit was hit.
    """
    roughing_to = max(height - allowance, 0.0)
    depths, depth, n = [], 0.0, 0
    while roughing_to - depth > 1e-9:
        if len(depths) >= THREAD_PASS_LIMIT:
            return depths, False
        n += 1
        step = max(first * (math.sqrt(n) - math.sqrt(n - 1)), minimum)
        depth = min(depth + step, roughing_to)
        depths.append(depth)
    depths.extend([height] * finishes)
    return depths, True


def thread_moves(start, end, depths, height, taper, lead, runout_tenths):
    """G76 passes, including the optional 45 degree run-out."""
    start_x, start_z = start
    end_x, end_z = end
    # X is a diameter and the thread height a radius. An external thread
    # feeds towards the centre line, so its end diameter is the root and
    # the crest is a full height outside it; an internal one is the other
    # way round.
    inwards = -1.0 if end_x < start_x else 1.0
    crest_x = end_x - inwards * 2.0 * height
    towards = 1.0 if end_z > start_z else -1.0
    runout = 0.0
    if lead:
        runout = min(runout_tenths * 0.1 * lead, abs(end_z - start_z))

    for depth in depths:
        x_end = crest_x + inwards * 2.0 * depth
        x_in = x_end + 2.0 * taper     # the taper makes the start wider
        yield 'rapid', (start_x, start_z), (x_in, start_z)
        if runout > 0.0:
            # The last stretch leaves the thread at 45 degrees: as far out
            # as it is along, so the tool is clear when it reaches the end.
            z_out = end_z - towards * runout
            x_out = x_in + (x_end - x_in) * (z_out - start_z) / (end_z - start_z)
            x_clear = x_out - inwards * 2.0 * runout
            x_clear = (min if inwards < 0 else max)(x_clear, start_x)
            yield 'thread', (x_in, start_z), (x_out, z_out)
            yield 'thread', (x_out, z_out), (x_clear, end_z)
            x_last = x_clear
        else:
            yield 'thread', (x_in, start_z), (x_end, end_z)
            x_last = x_end
        yield 'rapid', (x_last, end_z), (start_x, end_z)
        yield 'rapid', (start_x, end_z), (start_x, start_z)


def peck_moves(start, end, along, peck, step, retract, peck_count, plunge_count):
    """G74/G75 plunges, chip breaks and the return to the start."""
    across = 1 - along
    scale = AXIS_SCALE[along]
    inwards = -1.0 if end[along] < start[along] else 1.0

    def point(along_value, across_value):
        p = [0.0, 0.0]
        p[along], p[across] = along_value, across_value
        return tuple(p)

    # The last peck and the last plunge land exactly on the programmed
    # bottom and end, not on a multiple of the step that rounds near them.
    # Past the limit the pecks stop where they stop: no jump to the bottom
    # that the program never made.
    pecks = [start[along] + inwards * scale * peck * k
             for k in range(1, min(peck_count, GROOVE_PECK_LIMIT) + 1)]
    if peck_count <= GROOVE_PECK_LIMIT:
        pecks[-1] = end[along]
    towards = 1.0 if end[across] > start[across] else -1.0
    back_to = min if inwards < 0 else max

    budget = GROOVE_PECK_LIMIT
    at = start[across]
    for plunge in range(plunge_count):
        if budget <= 0:
            break
        plunge_at = (end[across] if plunge == plunge_count - 1 else
                     start[across] + towards * AXIS_SCALE[across] * step * plunge)
        yield 'rapid', point(start[along], at), point(start[along], plunge_at)
        at, depth_now = plunge_at, start[along]
        for n, peck_to in enumerate(pecks):
            if budget <= 0:
                break
            budget -= 1
            yield 'cut', point(depth_now, at), point(peck_to, at)
            depth_now = peck_to
            if n < len(pecks) - 1 and retract > 0.0:
                returned = back_to(peck_to - inwards * scale * retract,
                                   start[along])
                yield 'rapid', point(depth_now, at), point(returned, at)
                depth_now = returned
        yield 'rapid', point(depth_now, at), point(start[along], at)
    yield 'rapid', point(start[along], at), start
