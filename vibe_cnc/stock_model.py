# stock_model.py — what is left of the blank after each move, free of GUI
# dependencies.
#
# The plotter drew the blank as it was before the first cut, all the way to
# M30. This works out what a program has cut away, so a playback can show the
# part taking shape. It decides what the operator sees, so it sits in the
# GUI-free suite with the parser.
#
# A turned part is the same all the way round, so it is described by one slice
# per cell along Z: material from an inner radius (the bore, 0 without one) out
# to an outer radius. That covers turning, facing, boring, drilling and a
# radial groove. A grooving or parting tool with a width in tools.json is a
# blade that wide, set on its corner towards the chuck, as the shop measures
# it. A face groove leaves material on both sides of the tool and does not fit
# in the slices, so a blade moving along the axis alone removes nothing: that
# is a face groove, or the blade turning sideways, and the table does not say
# which. A blade without a width, a form insert set by its tip number, and the
# thread tools remove nothing either. Their paths are still drawn, and so are
# the thread passes of G76 and G92, which would otherwise turn the thread down
# to its root diameter.
#
# A tool removes what its body passes through. Where the body is comes from the
# tip number in tools.json: it lies on the side of the programmed point that the
# nose radius centre is on (tool_data.NOSE_OFFSETS). Tip 2, the OD tool, reaches
# out and back from the tip; tip 3, the boring bar, in and back. Behind the
# tip the insert clears the finished surface by its trailing edge angle -- 5
# degrees for a CNMG in a 95 degree holder, more for a 35 degree VBMT -- which
# tool_shape works out from the ISO codes of the holder and the insert. Where
# the codes do not say, the body is the whole quadrant, a square shoulder
# behind the tip, and a move that runs down towards the chuck shows a gouge
# here sooner than it would on the machine.
#
# Rapids remove nothing. A rapid through material is a crash, and that is the
# collision check's business. This is a picture, not a check: the collision
# check does not read it, and a part that looks right here still has to be
# proven on the machine.
import bisect
import math
from dataclasses import dataclass

from .arc_geometry import sample_arc
from .ir import Arc, Stock, Toolpath
from .playback import ToolChangeIndex, tool_at as tool_at  # keep the original import path
from .tool_data import BLADE_TYPES, NOSE_OFFSETS, blade_width, nose_direction_of
from .tool_shape import turning_tool

# A twist drill's usual point. tools.json has no point angle.
DRILL_POINT_DEG = 118.0
# A drill only drills on the centre line; a move further out than this (in
# diameter) is not drilling, and a lathe drill does not cut sideways.
ON_AXIS = 1e-6
# The finest slice, and how many slices at most: a 50 mm blank gets 2000 of
# 0.025 mm, a 1 m bar 2000 of 0.5 mm.
MIN_CELL = 0.02
MAX_CELLS = 2000
# Chords per arc, as the parser samples them for its own contour work.
ARC_STEPS = 24
# Tool types whose cut depends on a profile the table does not have.
UNMODELLED_TYPES = ('thread',)
# The moves that cut, by purpose; an arc is a cut. Rapids and thread passes
# do not, see above.
CUTTING_PURPOSES = ('cut', 'finish')


@dataclass(frozen=True)
class Body:
    """Where a tool's body lies relative to its programmed point.

    kind is 'outer' for a body that reaches away from the centre line (an OD
    tool), 'inner' for one that reaches towards it (a boring bar), 'drill' for
    a drill on the centre line `radius` wide, 'blade' for a grooving or parting
    blade `width` wide that reaches away from the centre line, and 'none' when
    it is not known -- such a tool removes nothing here.

    towards is +1 when the body reaches back towards +Z, away from the chuck,
    which is the tool that cuts towards the chuck; -1 the other way round.

    trailing_deg is the edge behind the tip, measured up from the surface the
    tip leaves. 0 is a square shoulder.
    """
    kind: str
    towards: int = 1
    trailing_deg: float = 0.0
    radius: float = 0.0
    width: float = 0.0


NO_BODY = Body('none')


def body_for(tool) -> Body:
    """The body of one tool record from tools.json; NO_BODY for None."""
    if not tool:
        return NO_BODY
    kind = str(tool.get('type') or '').lower()
    if kind == 'drill':
        try:
            diameter = float(tool.get('d_mm'))
        except (TypeError, ValueError):
            return NO_BODY
        if not math.isfinite(diameter) or diameter <= 0:
            return NO_BODY
        return Body('drill', radius=diameter / 2.0)
    if kind.startswith(BLADE_TYPES):
        width = blade_width(tool)
        return NO_BODY if width is None else Body('blade', towards=1, width=width)
    if kind.startswith(UNMODELLED_TYPES):
        return NO_BODY
    out, back = NOSE_OFFSETS[nose_direction_of(tool)]
    if out == 0 or back == 0:
        # 0 and 9 say nothing, 5 to 8 sit square to an axis: a tool pointing
        # straight at the part, whose cut is its width -- unknown here.
        return NO_BODY
    shape = turning_tool(tool)
    return Body('outer' if out > 0 else 'inner', towards=1 if back > 0 else -1,
                trailing_deg=shape.trailing_deg if shape is not None else 0.0)


class StockModel:
    """The blank, sliced along Z, and what is left of each slice.

    Built from the toolpath's Stock. Each cell keeps an inner and an
    outer radius; a cell whose outer radius is not above its inner one is
    empty. Cut it with `cut`, read it with `at` and `outline`.
    """

    def __init__(self, stock: Stock):
        self.diameter = float(stock.diameter)
        length = float(stock.length)
        self.z_front = float(stock.z_front)
        self.z_back = self.z_front - length
        cells = max(1, min(MAX_CELLS, math.ceil(length / MIN_CELL)))
        self.cell = length / cells
        self.z = [self.z_back + (i + 0.5) * self.cell for i in range(cells)]
        self.outer = [self.diameter / 2.0] * cells
        self.inner = [float(stock.bore) / 2.0] * cells

    def cut(self, start, end, body: Body):
        """Removes what `body` sweeps through on a straight move.

        start and end are (X, Z) with X a diameter, as in the parsed paths.
        """
        if body.kind in ('outer', 'inner'):
            self._sweep(start, end, body)
        elif body.kind == 'blade':
            # Along the axis alone a blade cuts a face groove or turns
            # sideways; neither is modelled (see the top of this file).
            if abs(start[0] - end[0]) > 1e-9:
                self._sweep(start, end, body)
        elif body.kind == 'drill':
            self._drill(start, end, body.radius)

    def _cells_between(self, low, high, towards):
        """The cells at u = towards * Z from low to high."""
        if towards > 0:
            return range(bisect.bisect_left(self.z, low), bisect.bisect_right(self.z, high))
        return range(bisect.bisect_left(self.z, -high), bisect.bisect_right(self.z, -low))

    def _sweep(self, start, end, body):
        """A quadrant body, or a blade, along a straight move.

        Worked in a frame where the body reaches towards +u (u = towards * Z),
        so it covers a cell at u from every point of the move at or before u
        -- a blade only from those at most its width before. The edge it
        leaves there is the radius of such a point, moved by the trailing
        edge for every millimetre the cell lies behind it. That is linear
        along the move, so it is lowest (or, inside, highest) at one end of
        the part of the move that reaches the cell -- one of its two ends, or
        where it crosses u, or for a blade u less its width.
        """
        if body.kind != 'blade':
            self._sweep_quadrant(start, end, body)
            return
        s = body.towards
        ra, ua = start[0] / 2.0, s * start[1]
        rb, ub = end[0] / 2.0, s * end[1]
        slope = math.tan(math.radians(body.trailing_deg))
        width = body.width

        for i in self._cells_between(min(ua, ub), max(ua, ub) + width, s):
            u = s * self.z[i]
            low = u - width
            reach = [(r, up) for r, up in ((ra, ua), (rb, ub)) if low <= up <= u]
            for bound in (u, low):
                if (ua - bound) * (ub - bound) < 0:
                    reach.append((ra + (rb - ra) * (bound - ua) / (ub - ua), bound))
            if not reach:
                continue
            edge = min(r + (u - up) * slope for r, up in reach)
            if edge < self.outer[i]:
                self.outer[i] = edge

    def _sweep_quadrant(self, start, end, body):
        """The same for a body without a width, a stretch of slices at a time:
        most of a playback's work is here, on every change in the editor.

        A slice within the move is reached from the end nearer the chuck and
        from the point right at it, one behind the move from both ends. Each
        of these edges is a straight line along Z.
        """
        s = body.towards
        near, far = sorted(((s * start[1], start[0] / 2.0), (s * end[1], end[0] / 2.0)))
        (ua, ra), (ub, rb) = near, far
        slope = math.tan(math.radians(body.trailing_deg))
        if body.kind == 'inner':
            radii, slope, better = self.inner, -slope, max
        else:
            radii, better = self.outer, min

        within = self._cells_between(ua, math.nextafter(ub, -math.inf), s)
        a, b = within.start, within.stop
        if a < b:
            if ra == rb:
                radii[a:b] = [better(old, ra) for old in radii[a:b]]
            else:
                lean = (rb - ra) / (ub - ua)
                radii[a:b] = [better(old, ra + (s * z - ua) * slope, ra + (s * z - ua) * lean)
                              for old, z in zip(radii[a:b], self.z[a:b])]
        behind = self._cells_between(ub, math.inf, s)
        a, b = behind.start, behind.stop
        if a < b:
            radii[a:b] = [better(old, ra + (s * z - ua) * slope, rb + (s * z - ub) * slope)
                          for old, z in zip(radii[a:b], self.z[a:b])]

    def _drill(self, start, end, radius):
        """A drill entering from the front, its point at the deeper end."""
        if abs(start[0]) > ON_AXIS or abs(end[0]) > ON_AXIS:
            return
        tip = min(start[1], end[1])
        # Radius gained for every millimetre back from the point.
        rise = math.tan(math.radians(DRILL_POINT_DEG / 2.0))
        for i in range(bisect.bisect_left(self.z, tip), len(self.z)):
            r = min(radius, (self.z[i] - tip) * rise)
            if r > self.inner[i]:
                self.inner[i] = r

    def _solid(self, i) -> bool:
        return self.outer[i] > self.inner[i] + 1e-9

    def at(self, z):
        """(inner, outer) diameter of the slice at z, or None where there is none.

        None both outside the blank and where everything has been cut away.
        """
        if not self.z_back <= z <= self.z_front:
            return None
        i = min(int((z - self.z_back) / self.cell), len(self.z) - 1)
        if not self._solid(i):
            return None
        return 2.0 * self.inner[i], 2.0 * self.outer[i]

    def pieces(self) -> list:
        """(first, stop) slice ranges that still have material, back to front.

        One per stretch of Z the cuts have not gone right through.
        """
        found = []
        i, cells = 0, len(self.z)
        while i < cells:
            if not self._solid(i):
                i += 1
                continue
            j = i
            while j < cells and self._solid(j):
                j += 1
            found.append((i, j))
            i = j
        return found

    def outline(self) -> list:
        """What is left, as closed outlines of (X, Z) points with X a diameter.

        One outline per piece. Each runs along the outside from the back to
        the front and returns along the bore, with the slices as flat steps,
        so a shoulder stays square.
        """
        return [self.edge('outer', first, stop) + self.edge('inner', first, stop)[::-1]
                for first, stop in self.pieces()]

    def _boundary(self, i):
        """Z where slice i begins. Worked out from the index each time, and
        the last one is the face itself, so the ends come out exact."""
        if i >= len(self.z):
            return self.z_front
        return self.z_back + i * self.cell

    def edge(self, side, first, stop):
        """The 'outer' or 'inner' edge over slices first..stop-1, back to
        front, as (X, Z) points with X a diameter."""
        radii = self.outer if side == 'outer' else self.inner
        boundary = self._boundary
        points = []
        for i in range(first, stop):
            x = 2.0 * radii[i]
            if points and abs(points[-1][0] - x) < 1e-9:
                points[-1] = (x, boundary(i + 1))
            else:
                points.append((x, boundary(i)))
                points.append((x, boundary(i + 1)))
        return points


class StockPlayback:
    """The stock after the first n moves of a parsed program.

    n counts the toolpath's moves, the moves as the control runs
    them. A playback asks for n, n + 1, ... and gets the model brought forward
    a move at a time. Asking for fewer moves than last time starts again from
    the blank: a cut cannot be put back.

    The model handed out is the one this keeps cutting; read it before asking
    for another n.
    """

    def __init__(self, toolpath: Toolpath, tools: dict, *, changes: ToolChangeIndex | None = None):
        self.stock = toolpath.stock
        if changes is None:
            changes = ToolChangeIndex(toolpath)
        bodies = {number: body_for(tools.get(number))
                  for number in {0, *(change.tool for change in toolpath.tool_changes)}}
        self._moves = [self._move(move, bodies[changes.at(move.line)]) for move in toolpath.moves]
        self._model = None
        self._applied = 0

    @staticmethod
    def _move(move, body):
        """(body, points) of one move, or None for a move that cuts nothing."""
        if move.purpose not in CUTTING_PURPOSES or body.kind == 'none':
            return None
        if isinstance(move, Arc):
            return body, sample_arc(move, ARC_STEPS)
        return body, [move.start, move.end]

    def __len__(self):
        return len(self._moves)

    def at(self, count=None):
        """The model after the first `count` moves; all of them for None.

        None when the program names no stock.
        """
        if self.stock is None:
            return None
        count = len(self._moves) if count is None else max(0, min(count, len(self._moves)))
        if self._model is None or count < self._applied:
            self._model = StockModel(self.stock)
            self._applied = 0
        for move in self._moves[self._applied:count]:
            if move is not None:
                body, points = move
                for start, end in zip(points, points[1:]):
                    self._model.cut(start, end, body)
        self._applied = count
        return self._model
