"""Moves that run into the material, judged against the blank as it is by then.

Needs a (STOCK ...) comment. The program is walked once in the order it runs,
and what the tools cut is taken off the blank (stock_model). Three things are
looked at on the way:

- a rapid whose tool point is inside the material, for a drill its whole
  width and for a blade both corners;
- a boring bar whose back meets the other side of the bore;
- a tap that goes where the hole is too small or not deep enough.

Only what is certain is reported. The insert and the holder are not checked,
beyond that point. Where a tool cut whose shape the table does not give, or a
thread was cut, the material is not known any more and nothing is said about
it. A clean result is therefore no proof that a program is free of
collisions.
"""

import bisect
import math
from dataclasses import dataclass

from .arc_geometry import sample_arc
from .diagnostics import ERROR, WARNING, Diagnostic
from .ir import Arc, Point
from .playback import ToolChangeIndex
from .stock_model import CUTTING_PURPOSES, DRILL_POINT_DEG, ON_AXIS, StockModel, body_for
from .tool_data import min_bore, tap_thread
from .tool_shape import bar_diameter

# How deep inside the material a point must be, in mm of the radius and of Z.
# The slices and the chords of an arc are finer than this.
MARGIN = 0.1
# How far beside its path a tool of unknown shape may have cut.
UNKNOWN_REACH = 10.0
# A tap has its full width after at most this many threads.
TAP_LEAD = 6.0


@dataclass(frozen=True)
class MaterialHit:
    """Where it happens, as (X diameter, Z) points, and what to say about it."""
    start: Point
    end: Point
    diagnostic: Diagnostic

    @property
    def line(self) -> int:
        return self.diagnostic.line


class _Blank:
    """The stock model, and which of its slices are still known."""

    def __init__(self, stock):
        self.model = StockModel(stock)
        self.known = [True] * len(self.model.z)
        self.margin = max(MARGIN, 2.0 * self.model.cell)

    # --- cutting ---------------------------------------------------------

    def apply(self, move, body, tap):
        """Takes off what the move cuts, or forgets what it may have cut."""
        points = sample_arc(move) if isinstance(move, Arc) else [move.start, move.end]
        off_axis = max(abs(x) for x, _z in points) > ON_AXIS
        axial = max(x for x, _z in points) - min(x for x, _z in points) < 1e-9
        if tap is not None and not off_axis:
            return                      # it follows the hole, and the thread does not show
        if (move.purpose not in CUTTING_PURPOSES or body.kind == "none"
                or (body.kind == "blade" and axial) or (body.kind == "drill" and off_axis)):
            zs = [z for _x, z in points]
            self._forget(min(zs) - UNKNOWN_REACH, max(zs) + UNKNOWN_REACH)
            return
        for start, end in zip(points, points[1:]):
            self.model.cut(start, end, body)
        # Only a cut that meets the bore, or the outside from within, can go
        # right through and leave something loose in front of it.
        reach = [x / 2.0 for x, _z in points]
        if body.kind in ("outer", "blade"):
            through = min(reach) <= max(self.model.inner) + self.margin
        else:
            reach.append(body.radius)
            wall = min((r for r in self.model.outer if r > 0.0), default=0.0)
            through = max(reach) >= wall - self.margin
        if through:
            self._drop_what_is_cut_off()

    def _forget(self, low, high):
        for i in self._cells(low, high):
            self.known[i] = False

    def _drop_what_is_cut_off(self):
        """A part cut off falls away: only what hangs on the chuck side stays.
        A web thinner than the margin holds nothing."""
        model = self.model
        held = [outer > inner + self.margin for outer, inner in zip(model.outer, model.inner)]
        if True not in held:
            return
        back = held.index(True)
        if False in held[back:]:
            gap = held.index(False, back)
            model.outer[gap:] = [0.0] * (len(held) - gap)

    # --- looking ---------------------------------------------------------

    def _cells(self, low, high):
        z = self.model.z
        return range(bisect.bisect_left(z, low), bisect.bisect_right(z, high))

    def _solid(self, i):
        return self.known[i] and self.model.outer[i] > self.model.inner[i] + 1e-9

    def _inside(self, i, r):
        """r lies in slice i, clear of its surfaces by the margin."""
        inner = self.model.inner[i]
        return (self._solid(i) and r < self.model.outer[i] - self.margin
                and (inner <= 0.0 or r > inner + self.margin))

    def path_inside(self, start, end, shift=0.0):
        """The first stretch of a straight path inside the material, or None."""
        (r0, z0), (r1, z1) = (start[0] / 2.0, start[1] + shift), (end[0] / 2.0, end[1] + shift)
        low, high = min(z0, z1), max(z0, z1)
        model, margin = self.model, self.margin
        if low >= model.z_front or high <= model.z_back:
            return None
        cells = self._cells(low - margin, high + margin)
        # Most rapids stay clear of all there is. Say so without a look at
        # every slice.
        if (not cells or min(abs(r0), abs(r1)) >= max(model.outer[cells.start:cells.stop]) and r0 * r1 > 0
                or max(abs(r0), abs(r1)) < min(model.inner[cells.start:cells.stop])):
            return None
        if high - low < 2.0 * margin:
            return self._across(r0, r1, low, high, shift)

        run = []                # in the order the tool gets there
        cells = self._cells(low, high)
        for i in cells if z1 > z0 else reversed(cells):
            r = r0 + (r1 - r0) * (model.z[i] - z0) / (z1 - z0)
            if self._inside(i, abs(r)):
                run.append((2.0 * r, model.z[i] - shift))
            elif len(run) * model.cell >= 2.0 * margin:
                break
            else:
                run = []
        return (run[0], run[-1]) if len(run) * model.cell >= 2.0 * margin else None

    def _across(self, r0, r1, low, high, shift):
        """The same for a path across the axis: the slices on both sides of it
        have to be solid, or it may be running down a shoulder."""
        model, margin = self.model, self.margin
        if low - margin < model.z_back or high + margin > model.z_front:
            return None
        cells = self._cells(low - margin, high + margin)
        if not all(self._solid(i) for i in cells):
            return None
        bore = max(model.inner[i] for i in cells)
        nearest = 0.0 if r0 * r1 < 0 else min(abs(r0), abs(r1))
        first = max(nearest, bore + margin if bore > 0.0 else 0.0)
        last = min(max(abs(r0), abs(r1)), min(model.outer[i] for i in cells) - margin)
        if first > last:
            return None
        z = (low + high) / 2.0 - shift
        span = (2.0 * first, z), (2.0 * last, z)
        return span if abs(r1) >= abs(r0) else span[::-1]

    def drill_inside(self, start, end, radius, point):
        """A round tool on the centre line sent deeper than its hole goes.
        point is how far its tip is from its full width, in mm."""
        tip = end[1]
        if tip >= start[1] and start != end:
            return None
        run = 0
        for i in self._cells(tip, self.model.z_front):
            reach = radius * min(1.0, (self.model.z[i] - tip) / point)
            if self._solid(i) and reach > self.model.inner[i] + self.margin:
                run += 1
                if run * self.model.cell >= 2.0 * self.margin:
                    return (0.0, max(tip, self.model.z_back)), (0.0, self.model.z[i])
            else:
                run = 0
        return None

    def narrowest(self, move):
        """(how far the tool's back is allowed to reach, tip X, tip Z) along a
        move, at the tightest place between the tip and the face: the bore's
        radius plus the radius the tip stands on. None outside the blank."""
        (x0, z0), (x1, z1) = move.start, move.end
        low, high = min(z0, z1), max(z0, z1)
        model = self.model
        if low >= model.z_front or low < model.z_back:
            return None
        found, bore = None, math.inf
        for i in range(len(model.z) - 1, bisect.bisect_left(model.z, low) - 1, -1):
            if self._solid(i):
                bore = min(bore, model.inner[i])
            if model.z[i] > high and i > 0 and model.z[i - 1] >= low:
                continue
            if abs(z1 - z0) < model.cell:
                x, z = min((x0, z0), (x1, z1))
            else:
                share = min(max((model.z[i] - z0) / (z1 - z0), 0.0), 1.0)
                x, z = x0 + (x1 - x0) * share, model.z[i]
            if bore < math.inf and (found is None or bore + x / 2.0 < found[0]):
                found = bore + x / 2.0, x, z, bore
        return found

    def hole_too_small(self, tip, top, needed):
        """(Z, diameter) of the first slice from the front a tap does not fit."""
        for i in reversed(self._cells(tip + self.margin, top)):
            if self._solid(i) and 2.0 * self.model.inner[i] < needed - 1e-6:
                return self.model.z[i], 2.0 * self.model.inner[i]
        return None


def material_hits(analysis) -> tuple[MaterialHit, ...]:
    """Everything found, in program order: one rapid per line, and one bar and
    one tap per tool call -- the next lines would only repeat it.

    Kept with the analysis. The plot marks the hits and the linter reports
    them, after every pause in the typing, and cutting the blank is by far the
    longest part of both.
    """
    known = vars(analysis)
    if "_material_hits" not in known:
        known["_material_hits"] = _find_hits(analysis)
    return known["_material_hits"]


def _find_hits(analysis) -> tuple[MaterialHit, ...]:
    path = analysis.toolpath
    if path.stock is None:
        return ()
    blank = _Blank(path.stock)
    changes = ToolChangeIndex(path)
    found, told = [], set()
    shapes = {}
    for move in path.moves:
        change = changes.change_at(move.line)
        number = change.tool if change else 0
        tool = analysis.tool_items.get(number)
        if number not in shapes:
            shapes[number] = body_for(tool), tap_thread(tool)
        body, tap = shapes[number]
        call = (change.line if change else 0, number)
        rapid = move.purpose == "rapid"
        if rapid and move.line not in told:
            hit = _rapid(blank, move, body, tap)
            if hit is not None:
                told.add(move.line)
                found.append(hit)
        if not rapid:
            if tap is not None and ("tap", call) not in told:
                hit = _tap(blank, move, tap, number)
                if hit is not None:
                    told.add(("tap", call))
                    found.append(hit)
            blank.apply(move, body, tap)
        if ("bar", call) not in told and not isinstance(move, Arc):
            hit = _bar(blank, move, tool, body, number)
            if hit is not None:
                told.add(("bar", call))
                found.append(hit)
    return tuple(found)


def _rapid(blank, move, body, tap):
    on_axis = abs(move.start[0]) <= ON_AXIS and abs(move.end[0]) <= ON_AXIS
    width = None
    if tap is not None and on_axis:
        width = tap[0]
        span = blank.drill_inside(move.start, move.end, width / 2.0, TAP_LEAD * tap[1])
    elif body.kind == "drill" and on_axis:
        width = 2.0 * body.radius
        point = body.radius / math.tan(math.radians(DRILL_POINT_DEG / 2.0))
        span = blank.drill_inside(move.start, move.end, body.radius, point)
    else:
        span = blank.path_inside(move.start, move.end)
        if span is None and body.kind == "blade":
            span = blank.path_inside(move.start, move.end, shift=body.width)
    if span is None:
        return None
    (x, z), _end = span
    where = (f"nothing is cut there yet at X{x:.4g} Z{z:.4g}" if width is None else
             f"there is no hole of Ø{width:g} down to Z{z:.4g} yet")
    return MaterialHit(*span, Diagnostic(
        move.line, ERROR, "RAPID_IN_MATERIAL",
        f"The rapid to X{move.end[0]:g} Z{move.end[1]:g} runs into the material: {where}.",
        hint="Go round the part, or cut the material away first. If the blank has a bore, say so "
             "in its comment, B for the diameter: (STOCK D60 L60 Z1 B20)."))


def _bar(blank, move, tool, body, number):
    kind = str((tool or {}).get("type") or "").lower()
    if body.kind != "inner" and kind != "thread_int":
        return None
    bar, stated = bar_diameter(tool.get("holder")), min_bore(tool)
    if bar is None and stated is None:
        return None
    place = blank.narrowest(move)
    if place is None:
        return None
    room, x, z, bore = place
    at = (x, z)
    if bar is not None and bar > room + blank.margin:
        return MaterialHit(at, at, Diagnostic(
            move.line, ERROR, "BAR_HITS_BORE",
            f"The {bar:g} mm bar of T{number:02d} does not fit: with the tip at X{x:.4g} Z{z:.4g} its back "
            f"meets the other side of the bore, which is Ø{2.0 * bore:.4g} there.",
            token=f"T{number:02d}", hint="Drill larger first, or take a thinner bar."))
    if stated is not None and stated > room + blank.margin:
        return MaterialHit(at, at, Diagnostic(
            move.line, WARNING, "BAR_TIGHT",
            f"T{number:02d} is made for bores from Ø{stated:g}. With the tip at X{x:.4g} Z{z:.4g} in a bore "
            f"of Ø{2.0 * bore:.4g} its back may touch the other side.",
            token=f"T{number:02d}", hint="Drill larger first, keep the tip closer to the wall, or take a "
                                         "smaller tool."))
    return None


def _tap(blank, move, tap, number):
    diameter, pitch = tap
    if abs(move.start[0]) > ON_AXIS or move.end[1] >= move.start[1]:
        return None
    small = blank.hole_too_small(move.end[1], blank.model.z_front, diameter - 1.5 * pitch)
    if small is None:
        return None
    z, hole = small
    there = f"the hole is only Ø{hole:.3g}" if hole > 0 else "there is no hole"
    return MaterialHit((0.0, z), move.end, Diagnostic(
        move.line, ERROR, "TAP_HOLE",
        f"T{number:02d} taps M{diameter:g}x{pitch:g} to Z{move.end[1]:g}, but at Z{z:.4g} {there}.",
        token=f"T{number:02d}",
        hint=f"Drill first, deep enough for the drill's point too: about Ø{diameter - pitch:g} for a "
             f"cutting tap, about Ø{diameter - 0.45 * pitch:g} for a thread former."))
