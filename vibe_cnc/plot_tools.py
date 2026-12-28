"""Tool-change markers and reusable tool artists in the lathe view."""

import matplotlib.patches as patches
from matplotlib.transforms import Affine2D

from .stock_model import body_for
from .tool_data import tap_thread
from .tool_shape import (
    blade_outline, drill_outline, thread_outline, threading_tool,
    turning_outline, turning_tool,
)

# The tool, where the playback has it: holder, insert with a yellow edge, the
# screw that holds it; a grooving blade in its holder; or the drill.
HOLDER_FILL = '#343B45'
HOLDER_EDGE = '#6A7482'
INSERT_FILL = '#20242B'
SCREW_FILL = '#14171B'
SCREW_EDGE = '#5A626D'
DRILL_FILL = '#3A414B'


def draw_tool_changes(ax, shown, marker, label_color, tool_format) -> list:
    """Marks where each tool change happens, one label per position.

    Changes usually start from the same safe point, so labelling each one
    printed T5 and T1 on top of each other.
    """
    at_position = {}
    for tc in shown:
        if tc.at is None:
            continue        # called at a place the program does not name
        key = (round(tc.at[1], 3), round(tc.at[0], 3))
        at_position.setdefault(key, []).append(tc.tool)

    artists = []
    for (z, x), tools in at_position.items():
        label = ", ".join(tool_format.label(t, compact=True) for t in dict.fromkeys(tools))
        artists += ax.plot(z, x, marker='D', color=marker, markersize=5, zorder=3)
        # Tool-change positions often sit outside the cut-framed view; clip
        # the label with its marker instead of letting it float in the margin.
        artists.append(ax.text(z, x, f"  {label}", color=label_color, fontsize=8,
                               va='center', clip_on=True))
    return artists


def _plotted(points):
    """The outlines use radius offsets. The vertical plot axis uses diameter."""
    return [(dz, 2.0 * dr) for dz, dr in points]


def _patches(record, accent):
    shape = turning_tool(record)
    if shape is not None:
        outline = turning_outline(shape)
    elif thread := threading_tool(record):
        outline = thread_outline(thread)
    elif tap := tap_thread(record):
        yield patches.Polygon(_plotted(drill_outline(tap[0])), closed=True, facecolor=DRILL_FILL,
                              edgecolor=accent, linewidth=1.3, joinstyle='round', zorder=8, gid='tap')
        return
    else:
        body = body_for(record)
        if body.kind == 'drill':
            yield patches.Polygon(_plotted(drill_outline(2.0 * body.radius)),
                                  closed=True, facecolor=DRILL_FILL, edgecolor=accent,
                                  linewidth=1.3, joinstyle='round', zorder=8, gid='drill')
            return
        if body.kind != 'blade':
            return
        outline = blade_outline(body.width)

    insert = _plotted(outline['insert'])
    yield patches.Polygon(_plotted(outline['holder']), closed=True, facecolor=HOLDER_FILL,
                          edgecolor=HOLDER_EDGE, linewidth=1.0, zorder=7.8, gid='holder')
    if 'hole' in outline:
        for width, alpha in ((6.0, 0.08), (3.0, 0.18)):
            yield patches.Polygon(insert, closed=True, facecolor='none', edgecolor=accent,
                                  linewidth=width, alpha=alpha, joinstyle='round', zorder=7.9)
    yield patches.Polygon(insert, closed=True, facecolor=INSERT_FILL, edgecolor=accent,
                          linewidth=1.3, joinstyle='round', zorder=8, gid='insert')
    if 'hole' in outline:
        (hz, hr), radius = outline['hole']
        yield patches.Ellipse((hz, 2.0 * hr), 2.0 * radius, 4.0 * radius,
                              facecolor=SCREW_FILL, edgecolor=SCREW_EDGE,
                              linewidth=1.0, zorder=8.1)


class ToolLayer:
    """One cache per axes reset. Only the active tool participates in blitting."""

    def __init__(self, ax, tools, accent):
        self.ax = ax
        self.tools = tools
        self.accent = accent
        self._cache = {}
        self.visible = []

    def remove(self):
        for artists in self._cache.values():
            for artist in artists:
                artist.remove()
        self._cache, self.visible = {}, []

    def place(self, number, point):
        if point is None or number is None:
            active = []
        else:
            if number not in self._cache:
                self._cache[number] = list(_patches(self.tools.get(number), self.accent))
                for artist in self._cache[number]:
                    self.ax.add_artist(artist)
                    artist.set_animated(True)
            active = self._cache[number]
        if active is not self.visible:
            for artist in self.visible:
                artist.set_visible(False)
            self.visible = active
        if active:
            x, z = point
            at_tip = Affine2D().translate(z, x) + self.ax.transData
            for artist in active:
                artist.set_transform(at_tip)
                artist.set_visible(True)
