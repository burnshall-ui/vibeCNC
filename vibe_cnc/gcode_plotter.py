"""Lathe toolpath rendering and the editor's configured text adapter."""

import math
import time
from dataclasses import replace
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QSizePolicy, QMenu, QLabel
from PyQt6.QtCore import QTimer, pyqtSignal, Qt
from PyQt6.QtGui import QCursor
import matplotlib
matplotlib.use('QtAgg')
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from matplotlib.collections import LineCollection
from matplotlib.colors import to_rgba
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter
from matplotlib.path import Path
import matplotlib.patches as patches


# GCodeParser lives in gcode_parser so it stays importable without a GUI stack.
# Re-exported here because this module has always been its import site.
from vibe_cnc.gcode_parser import GCodeParser as GCodeParser
from vibe_cnc.after_pause import AfterPause
from vibe_cnc.chuck import CHUCK_UNCONFIGURED, Chuck
from vibe_cnc.editor_analysis import EditorAnalysis
from vibe_cnc.controls import DEFAULT_TOOL_FORMAT, Control, load_control
from vibe_cnc.arc_geometry import arc_thetas, is_full_circle, sample_arc
from vibe_cnc.diagnostics import ERROR
from vibe_cnc.ir import Arc, Move, ProgramAnalysis, Toolpath
from vibe_cnc.material_check import material_hits
from vibe_cnc.playback import PlaybackIndex
from vibe_cnc.plot_stock import draw_blank, draw_material
from vibe_cnc.plot_geometry import closest_line, fit_bounds, fit_limits, origin_label
from vibe_cnc.stock_model import StockPlayback, body_for
from vibe_cnc.plot_tools import ToolLayer, draw_tool_changes

# The look: graphite under the part, and Fanuc yellow (`ui.fanuc_yellow` in
# config.yaml) for the move being made and nothing else, so it stays a signal.
BACKGROUND = '#14161A'
GRID = '#24272D'
SPINE = '#3A3F47'
AXIS_TEXT = '#8A929E'
LABEL = '#6B7380'
MARKER = '#C9CED6'
CENTRE_LINE = '#566070'
# The chuck zone: red like a collision, but darker, so its boundary line is
# never taken for one.
CHUCK = '#B23A48'

# One colour per kind of move. The tests read them from here.
PATH_COLOURS = {
    'rapid': '#8C95A3',
    'cut': '#3FA7FF',
    'finish': '#58E86A',
    'thread': '#F472B6',
    'drill': '#B48CFF',
    'comp': '#56D6FF',
    'collision': '#FF5468',
}
# The moves a playback has not reached yet.
GHOST_ALPHA = 0.28
# Chords an arc ahead of the playback is drawn with, and one made in a bundle.
ARC_CHORDS = 24
MADE_ARC_CHORDS = 96
# This many moves made are artists of their own, so a playback step only adds
# one. A roughed part has hundreds of moves; beyond this they are drawn as one
# collection per style, which is ten times as fast.
SINGLY = 40
# Pause in the typing before the picture follows.
REDRAW_DELAY_MS = 150

# A datum mark: a circle with two opposite quarters filled.
ORIGIN_MARK = Path.make_compound_path(Path.wedge(0, 90), Path.wedge(180, 270))


class PlotData:
    """What the picture of a program needs worked out: seconds for a long one,
    and nothing in here touches a widget, so it can be done in another thread."""

    def __init__(self, analysis: ProgramAnalysis):
        path = analysis.toolpath
        self.hits = material_hits(analysis)
        self.playback = PlaybackIndex(path)
        self.stock = StockPlayback(path, analysis.tool_items, changes=self.playback.tools)
        self.stock.at()     # the picture starts with everything cut


class ToolpathPlotWidget(QWidget):
    """Render a completed ProgramAnalysis in millimetres, with X as diameter."""

    line_clicked = pyqtSignal(int)  # Signal: Line was clicked
    # A program was parsed and drawn: its moves are in toolpath and its full
    # snapshot (modal state, stops, tool snapshot) in analysis.
    parsed = pyqtSignal()
    # Where the playback has the tool: x (diameter), z, how many moves have
    # been made, how far the next one has come (0 to 1) while it glides, and
    # the kind of the move being made: its purpose ('rapid', 'cut', ...), or 'arc'.
    motion = pyqtSignal(float, float, int, float, str)

    def __init__(self, colors: dict, parent=None, *, tool_format=DEFAULT_TOOL_FORMAT):
        super().__init__(parent)
        self.tool_format = tool_format
        self.colors = colors
        self.accent = colors.get('ACCENT', colors.get('FANUC_YELLOW', '#FFC800'))
        self.analysis = ProgramAnalysis()
        self.current_line = None
        self.toolpath = None
        self._collisions = ()
        self._last_xlim = None  # Last X-limits for zoom stabilization
        self._last_ylim = None  # Last Y-limits for zoom stabilization
        self._manual_zoom = False  # Flag: User zoomed manually
        self._pan_start = None  # Start position for pan
        self._is_panning = False  # Flag: Pan mode active
        self._click_start = None  # Start position for click detection

        # Live-Drawing (only draw up to this line, None = all)
        self.live_max_line = None
        # How many of that line's moves are drawn, None = all of them. A cycle
        # is one block that makes many moves; this is what lets it be played
        # back one at a time.
        self.live_step = None
        self.playback = PlaybackIndex(Toolpath())
        self._move_of = {}  # id() of a straight Move -> its order index
        # What is left of the blank, move by move. Rebuilt after every parse.
        self._stock_playback = None
        self._drill_lines = frozenset()  # Lines whose cuts a drill makes
        # Half section: the part's view drawn below the centre line too. It
        # doubles the height the part needs; the right-click menu turns it off.
        self.mirror = True
        # A move running its course: see _start_glide. 50 frames a second at most.
        self._glide = None
        self._glide_timer = QTimer(self)
        self._glide_timer.setInterval(20)
        self._glide_timer.timeout.connect(self._glide_frame)

        # Matplotlib Figure
        self.fig = Figure(figsize=(6, 4), dpi=100, facecolor=colors.get('BG_DARK', '#1A1A1A'))
        self.canvas = FigureCanvasQTAgg(self.fig)
        self.canvas.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.ax = self.fig.add_subplot(111)
        self._layout_size = None

        # Mouse Events
        self.canvas.mpl_connect('scroll_event', self._on_scroll)
        self.canvas.mpl_connect('button_press_event', self._on_mouse_press)
        self.canvas.mpl_connect('button_release_event', self._on_mouse_release)
        self.canvas.mpl_connect('motion_notify_event', self._on_mouse_move)
        self.canvas.mpl_connect('resize_event', self._on_resize)
        self.canvas.mpl_connect('draw_event', self._on_draw)

        # Layout
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.limit_label = QLabel()
        self.limit_label.setTextFormat(Qt.TextFormat.PlainText)
        self.limit_label.setWordWrap(True)
        self.limit_label.setStyleSheet("color: #FFCC88; background: #422516; padding: 5px;")
        self.limit_label.hide()
        layout.addWidget(self.limit_label)
        layout.addWidget(self.canvas)

        self._draw_empty()

    def _setup_plot(self):
        """Configures the plot layout: graphite, quiet axes, grid underneath."""
        self.ax.set_facecolor(BACKGROUND)
        # Z along the horizontal with the chuck to the left, X up the vertical.
        # That is how every lathe control draws it, and it matches the shape of
        # both the part (long in Z, small in X) and this panel (wide and short).
        self.ax.set_xlabel('Z (mm)', color=AXIS_TEXT, fontsize=9)
        self.ax.set_ylabel('X (Ø mm)', color=AXIS_TEXT, fontsize=9)
        self.ax.tick_params(colors=AXIS_TEXT, labelsize=8)
        # Below the centre line the half section mirrors the part, and a
        # diameter is not negative there either.
        self.ax.yaxis.set_major_formatter(FuncFormatter(lambda value, _pos: f"{abs(value):g}"))
        self.ax.set_axisbelow(True)
        self.ax.grid(True, color=GRID, linestyle='-', linewidth=0.6)
        self.ax.spines['bottom'].set_color(SPINE)
        self.ax.spines['left'].set_color(SPINE)
        self.ax.spines['top'].set_visible(False)
        self.ax.spines['right'].set_visible(False)
        # Repeated tight_layout calls can shift the axes even for identical
        # limits. Labels are fixed, so only a new canvas size needs a layout.
        size = tuple(self.fig.bbox.size)
        if self._layout_size != size:
            self.fig.tight_layout()
            self._layout_size = size

    def _clear_axes(self):
        """Discard all artists and caches together when rebuilding the view."""
        self._stop_glide()
        self.ax.clear()
        self._scene = {}
        self._static_for = None     # what the static layer was drawn from
        self._forget_moves()
        self._stock_drawn = None
        self._glow = []
        self._tools = ToolLayer(self.ax, self.analysis.tool_items, self.accent)
        self.highlight_artist = None
        self._origin_text = None
        self._invalidate()
        self._setup_plot()

    def _forget_moves(self):
        """Nothing of the path is drawn any more."""
        self._made = 0              # moves drawn as made, counted from the first
        self._bundled = 0           # those of them that are in the bundle
        self._ahead_for = None
        self._tools_shown = None
        self._several = {}          # see _sync_several

    def _clear_path(self):
        """Take the path out of the picture, for the next one over the same
        blank. The axes and the material stay; drawing them again took longer
        than the path itself."""
        self._stop_glide()
        for key in list(self._scene):
            if key not in ('centre', 'origin', 'stock'):
                self._drop(key)
        self._forget_moves()
        self._tools.remove()
        self._tools = ToolLayer(self.ax, self.analysis.tool_items, self.accent)

    def _draw_empty(self):
        self._clear_axes()
        self.ax.text(0.5, 0.5, 'No toolpath or stock',
                     ha='center', va='center', color='#555', fontsize=10,
                     transform=self.ax.transAxes)
        self.ax.set_xlim(-50, 10)
        self.ax.set_ylim(-10, 50)
        self._match_aspect()
        self.canvas.draw_idle()

    def _match_aspect(self):
        """Widens the view until a millimetre of radius is as long as one of Z.

        X is a diameter, so a unit of it is drawn half as long as a unit of Z.
        Without this the part came out several times flatter than it is.
        matplotlib can enforce it (set_aspect with adjustable='datalim'), but
        it logs a warning on every draw when the limits were set by hand, as
        they are here. This does the same widening once, when the limits are
        set and when the panel changes shape.
        """
        box = self.ax.get_window_extent()
        if box.width < 1 or box.height < 1:
            return
        x0, x1 = self.ax.get_xlim()
        y0, y1 = self.ax.get_ylim()
        # The Y range that makes the scales 2:1 for this X range, and this
        # panel's shape. If the Y range already asked for is smaller, widen Y;
        # otherwise it is X that is too tight.
        y_needed = 2.0 * (x1 - x0) * box.height / box.width
        if y_needed >= y1 - y0:
            centre = 0.5 * (y0 + y1)
            self.ax.set_ylim(centre - y_needed / 2.0, centre + y_needed / 2.0)
        else:
            x_needed = (y1 - y0) * box.width / (2.0 * box.height)
            centre = 0.5 * (x0 + x1)
            self.ax.set_xlim(centre - x_needed / 2.0, centre + x_needed / 2.0)

    def _apply_view(self):
        """Puts the stored limits on the axes, widened to scale.

        clear() throws the old limits away, so every redraw has to set them
        again.
        """
        before = self.ax.get_xlim(), self.ax.get_ylim()
        if self._last_xlim and self._last_ylim:
            self.ax.set_xlim(self._last_xlim)
            self.ax.set_ylim(self._last_ylim)
        self._match_aspect()
        if (self.ax.get_xlim(), self.ax.get_ylim()) != before:
            self._invalidate()

    def _on_resize(self, _event):
        """Keeps the picture to scale when the panel changes shape."""
        self._apply_view()
        self._invalidate()

    def shutdown(self):
        """Stop the motion timer before the view goes away."""
        self._stop_glide()

    def _draw_chuck(self):
        """Draws the chuck zone the collision check actually uses.

        Bounded by the jaw diameter when one is configured, so the picture and
        the check agree. Without a diameter the check treats every diameter as
        blocked, and the hatching spans the full width to say so.
        """
        if self.analysis.chuck_z is None:
            return
        diameter = self.analysis.chuck_diameter
        colour = CHUCK
        # Faint: it is a boundary to stay out of, and it can fill half the
        # picture when the view is zoomed out.
        style = dict(linewidth=0.8, edgecolor=to_rgba(colour, 0.30),
                     facecolor=to_rgba(colour, 0.05), hatch='//', zorder=0)

        if diameter is None:
            # Every diameter is blocked, so span the whole height. axvspan works
            # in axes coordinates: reading the limits here returned the default
            # (0, 1) because the axes were just cleared and the paths that set
            # the real limits are drawn after this, which left the hatching a
            # one-millimetre sliver at the centre line.
            self.ax.axvspan(self.analysis.chuck_z - 50, self.analysis.chuck_z, **style)
        else:
            self.ax.add_patch(patches.Rectangle(
                (self.analysis.chuck_z - 50, -diameter), 50, 2 * diameter, **style))
        self.ax.axvline(x=self.analysis.chuck_z, color=colour, linestyle=':',
                        linewidth=1, alpha=0.5, zorder=0, label='Chuck Limit')

    def _draw_arc(self, arc, **style):
        """Draws one parsed G02/G03 arc onto the current axes.

        A circle in radius space, twice as high as wide because X is a diameter
        and Z is not: the points of the round arc are moved, and its angles stay
        what arc_thetas returns. matplotlib's Arc patch is no help here. For
        an ellipse it converts the angles once more while drawing, and every
        arc that did not end at a quarter turn ran past its end point.
        """
        # A full turn can start at zero. At an oblique angle, subtracting 360
        # again can leave a tiny positive sweep instead.
        theta1, theta2 = (0., 360.) if is_full_circle(arc) else arc_thetas(arc)
        radius = arc.radius
        cx, cz = arc.centre
        # Transposing the axes reflects the plane, which reverses the sense of
        # rotation: a point at angle t in (radius, Z) sits at 90 - t in (Z,
        # diameter). Hence the swapped, mirrored pair -- matplotlib always
        # sweeps counter-clockwise from the first angle to the second.
        round_arc = Path.arc(90.0 - theta2, 90.0 - theta1)
        points = round_arc.vertices * (radius, 2 * radius) + (cz, cx)
        return self.ax.add_patch(patches.PathPatch(Path(points, round_arc.codes), fill=False,
                                                   gid='arc', **style))

    @staticmethod
    def _kind_of(move) -> str:
        """What a move is drawn as: its purpose, or 'arc'."""
        return 'arc' if isinstance(move, Arc) else move.purpose

    def _colour_of(self, move):
        """The colour of a move: its kind, and for a cut, whether a drill makes it."""
        if move.purpose == 'cut' and move.line in self._drill_lines:
            return PATH_COLOURS['drill']
        return PATH_COLOURS[move.purpose]

    def move_colours(self) -> list:
        """The colour of every move of the program, in the order they run."""
        if self.toolpath is None:
            return []
        return [self._colour_of(move) for move in self.toolpath.moves]

    @staticmethod
    def _points_of(move):
        """One move as the (X, Z) points it runs through, an arc along its chords."""
        if isinstance(move, Arc):
            return sample_arc(move, ARC_CHORDS)
        return [move.start, move.end]

    def _segments_of(self, move):
        """One move as ((z, x), (z, x)) segments, an arc along its chords."""
        points = self._points_of(move)
        return [((z0, x0), (z1, x1)) for (x0, z0), (x1, z1) in zip(points, points[1:])]

    # --- the picture in three layers ---------------------------------------
    #
    # A playback step used to clear the axes and draw everything again: 170 ms
    # on the machine this was written on, for a timer that wants a step every
    # 80. Now the picture has three layers:
    #
    #   static  axes, grid, chuck zone, the blank. canvas.draw() renders it,
    #           and only that, when the view or the program changes.
    #   scene   the material, the moves made and the moves ahead, markers.
    #           Animated artists, drawn over a copy of the static layer when
    #           the playback reaches a move, and changed one move at a time.
    #   motion  the move being made, the cursor ring, the live position. Drawn
    #           over a copy of the scene many times a second while a move
    #           glides.

    def _draw_scene(self):
        """Build the static, scene and motion layers for this snapshot."""
        static_for = (self.toolpath.stock, self.analysis.chuck_z, self.analysis.chuck_diameter,
                      self.mirror, tuple(self.fig.bbox.size))
        if self._static_for == static_for:
            self._clear_path()
            self._sync_scene()
            return
        self._clear_axes()
        self._static_for = static_for
        draw_blank(self.ax, self.toolpath.stock, self.mirror, LABEL)
        self._draw_chuck()
        self._put('centre', [self.ax.axhline(0.0, color=CENTRE_LINE, linewidth=0.8,
                                             linestyle=(0, (14, 3, 2, 3)), zorder=0.8)])
        self._put('origin', self._draw_origin())
        self._glow = [self.ax.add_collection(
            LineCollection([], colors=self.accent, alpha=alpha,
                           linewidths=width, zorder=6, capstyle='round'), autolim=False)
            for width, alpha in ((7.0, 0.16), (2.2, 1.0))]
        for collection in self._glow:
            collection.set_animated(True)
        self._sync_scene()

    def _put(self, key, artists):
        """Files artists in the scene layer under `key`."""
        artists = list(artists)
        for artist in artists:
            artist.set_animated(True)
        self._scene.setdefault(key, []).extend(artists)
        return artists

    def _drop(self, key):
        for artist in self._scene.pop(key, ()):
            artist.remove()

    def _sync_scene(self):
        """Brings the scene layer to the playback's position.

        Only what changed is touched: a step adds the line of the move it
        reached and takes it out of the moves ahead. The material is redrawn
        when the cut changed it.
        """
        toolpath = self.toolpath
        if self._origin_text is not None:
            self._origin_text.set_text('   ' + origin_label(self.analysis, self.live_max_line))
        reached = self._moves_reached()
        self._sync_made(reached)
        if self._ahead_for != reached:
            self._sync_ahead(reached)

        # Compensated paths (G41/G42): where the nose centre runs. Dashed, and
        # filed under their line only.
        comp = dict(color=PATH_COLOURS['comp'], linewidth=1.2, linestyle='--', alpha=0.9, zorder=3)
        self._sync_several('comp', toolpath.compensated,
                           [self._shown(item.line) for item in toolpath.compensated],
                           lambda item: self._draw_one(item, comp),
                           lambda items: [self._draw_many(items, comp)])

        # Collisions. A straight one is a move of the toolpath itself, so it
        # appears with that move; on an arc it is the span that enters the
        # chuck, [start, end, line], shown with its line.
        shown = []
        for hit in self._collisions:
            move = self._move_of.get(id(hit))
            line = hit.line if isinstance(hit, Move) else hit[2]
            shown.append(move < reached if move is not None else self._shown(line))
        self._sync_several('collision', self._collisions, shown,
                           self._draw_collision, self._draw_collisions)

        shown = [tc for tc in toolpath.tool_changes if self._shown(tc.line)]
        if self._tools_shown != [tc.line for tc in shown]:
            self._drop('tools')
            self._put('tools', draw_tool_changes(self.ax, shown, MARKER, AXIS_TEXT, self.tool_format))
            self._tools_shown = [tc.line for tc in shown]

        self._sync_stock()

    def _sync_made(self, reached):
        """The moves made: a bundle of the many, and the last few on their own."""
        if not self._bundled <= reached <= self._bundled + SINGLY:
            for i in range(self._bundled, self._made):
                self._drop(('move', i))
            self._drop('made')
            self._bundled = self._made = reached if reached > SINGLY else 0
            self._put('made', self._draw_bundle(self.toolpath.moves[:self._bundled]))
        for i in range(reached, self._made):
            self._drop(('move', i))
        for i in range(self._made, reached):
            self._put(('move', i), self._draw_move(self.toolpath.moves[i]))
        self._made = reached

    def _sync_several(self, name, items, shown, draw, draw_many):
        """Shows the items of a list that the playback has reached, each on its
        own, or all in one where there are many."""
        shown = [i for i, is_shown in enumerate(shown) if is_shown]
        before = self._several.get(name, [])
        if shown == before:
            return
        self._several[name] = shown
        if len(shown) > SINGLY or len(before) > SINGLY:
            for key in [(name, i) for i in before] + [name]:
                self._drop(key)
            before = []
        if len(shown) > SINGLY:
            self._put(name, draw_many([items[i] for i in shown]))
            return
        for i in set(before).difference(shown):
            self._drop((name, i))
        for i in sorted(set(shown).difference(before)):
            self._put((name, i), draw(items[i]))

    def _style_of(self, move) -> dict:
        """How a move made is drawn, on its own and in a bundle alike."""
        colour = self._colour_of(move)
        if isinstance(move, Arc):
            return dict(color=colour, linewidth=1.6, zorder=2)
        if move.purpose == 'rapid':
            return dict(color=colour, linewidth=0.9, linestyle=(0, (1.5, 2.5)), alpha=0.8, zorder=1)
        # Thread passes run along Z like turning; the colour is what makes
        # them read as a thread. The finishing run lies a fraction of a
        # millimetre off the roughing, so it is drawn over it in a colour of
        # its own.
        zorder = {'cut': 2, 'thread': 2.4, 'finish': 2.5}[move.purpose]
        return dict(color=colour, linewidth=1.6, zorder=zorder, capstyle='round')

    def _draw_one(self, move, style) -> list:
        """The artists of one move: a line of its own, or an arc."""
        if isinstance(move, Arc):
            return [self._draw_arc(move, **style)]
        if move.start == move.end:
            return []       # the tool turns up here; where it came from is not known
        style = dict(style)
        cap = style.pop('capstyle', None)
        (x1, z1), (x2, z2) = move.start, move.end
        return self.ax.plot([z1, z2], [x1, x2], **style,
                            **({'solid_capstyle': cap} if cap else {}))

    def _draw_many(self, moves, style):
        """The same moves as one artist."""
        paths = [[(z, x) for x, z in (sample_arc(move, MADE_ARC_CHORDS) if isinstance(move, Arc)
                                      else (move.start, move.end))]
                 for move in moves if isinstance(move, Arc) or move.start != move.end]
        style = {'colors' if name == 'color' else name: value for name, value in style.items()}
        return self.ax.add_collection(LineCollection(paths, **style), autolim=False)

    def _draw_move(self, move) -> list:
        return self._draw_one(move, self._style_of(move))

    def _draw_bundle(self, moves) -> list:
        """One collection for all the moves that are drawn alike."""
        groups = {}
        for move in moves:
            key = self._colour_of(move), 'arc' if isinstance(move, Arc) else move.purpose
            groups.setdefault(key, []).append(move)
        return [self._draw_many(group, self._style_of(group[0])) for group in groups.values()]

    COLLISION = dict(color=PATH_COLOURS['collision'], alpha=0.85, zorder=5)

    def _draw_collision(self, hit) -> list:
        whole = isinstance(hit, Move)
        (x1, z1), (x2, z2) = (hit.start, hit.end) if whole else hit[:2]
        return self.ax.plot([z1, z2], [x1, x2], linewidth=3, marker=None if whole else 'x',
                            markersize=9, markeredgewidth=2.5, markevery=[0],
                            label='Collision!', **self.COLLISION)

    def _draw_collisions(self, hits) -> list:
        """The same as one collection, and the crosses where a span starts."""
        ends = [(hit.start, hit.end) if isinstance(hit, Move) else hit[:2] for hit in hits]
        crosses = [hit[0] for hit in hits if not isinstance(hit, Move)]
        style = dict(self.COLLISION)
        drawn = [self.ax.add_collection(LineCollection(
            [((z1, x1), (z2, x2)) for (x1, z1), (x2, z2) in ends], colors=style.pop('color'),
            linewidths=3, capstyle='projecting', label='Collision!', **style), autolim=False)]
        if crosses:
            drawn += self.ax.plot([z for _x, z in crosses], [x for x, _z in crosses],
                                  linestyle='none', marker='x', markersize=9,
                                  markeredgewidth=2.5, **self.COLLISION)
        return drawn

    def _sync_ahead(self, reached):
        """The moves not made yet, faint, so the program ahead stays in view."""
        self._drop('ahead')
        styles = {'solid': ([], []), 'dotted': ([], [])}  # segments, colours
        for move in self.toolpath.moves[reached:]:
            segments = self._segments_of(move)
            target = styles['dotted' if move.purpose == 'rapid' else 'solid']
            target[0].extend(segments)
            target[1].extend([self._colour_of(move)] * len(segments))
        for style, (segments, colours) in styles.items():
            if segments:
                self._put('ahead', [self.ax.add_collection(LineCollection(
                    segments, colors=colours, alpha=GHOST_ALPHA, zorder=0.9,
                    linewidths=0.8 if style == 'dotted' else 1.0,
                    linestyles=(0, (1.5, 2.5)) if style == 'dotted' else 'solid'),
                    autolim=False)])
        self._ahead_for = reached

    def _sync_stock(self):
        """The material left at this point of the playback, redrawn when it changed."""
        if not self.toolpath.stock or self._stock_playback is None:
            return
        model = self._stock_playback.at(self._moves_reached())
        if model is None:
            return
        # The model changes in place, and most moves leave it untouched.
        # Compare actual profiles so a cache hit cannot hide a cut.
        profile = (tuple(model.outer), tuple(model.inner))
        if profile == self._stock_drawn:
            return
        self._drop('stock')
        self._put('stock', draw_material(self.ax, model, self.mirror))
        self._stock_drawn = profile

    def _draw_origin(self) -> list:
        """The programmed zero, as a drawing marks a datum."""
        artists = self.ax.plot(0, 0, marker='o', markersize=9, markerfacecolor=BACKGROUND,
                               markeredgecolor=MARKER, markeredgewidth=1.1, zorder=7)
        artists += self.ax.plot(0, 0, marker=ORIGIN_MARK, markersize=9, color=MARKER,
                                markeredgewidth=0, zorder=7.1)
        self._origin_text = self.ax.text(0, 0, '', color=AXIS_TEXT, fontsize=8, va='top',
                                         zorder=7, clip_on=True)
        artists.append(self._origin_text)
        return artists

    def _fit_view(self):
        """Restore the view after clearing the axes, respecting manual zoom."""
        if not self._manual_zoom:
            bounds = fit_bounds(self.toolpath, self._collisions, self.mirror)
            if bounds is not None:
                self._last_xlim, self._last_ylim = fit_limits(
                    bounds, self._last_xlim, self._last_ylim)
        self._apply_view()

    def set_analysis(self, analysis: ProgramAnalysis, data: PlotData | None = None):
        """Load a completed snapshot and start with the entire path visible.
        data: what was worked out for it already."""
        data = data or PlotData(analysis)
        self.live_max_line = None
        self.live_step = None
        self.analysis = analysis
        notices = []
        if analysis.parse_error:
            notices.append(f"Simulation unavailable. {analysis.parse_error}")
        if analysis.limit:
            notices.append(analysis.limit.message)
        if analysis.chuck_z is None:
            notices.append(CHUCK_UNCONFIGURED)
        hits = data.hits
        if hits:
            first = hits[0].diagnostic
            more = f" ({len(hits) - 1} more, Ctrl+L lists them.)" if len(hits) > 1 else ""
            notices.append(f"Line {first.line}: {first.message}{more}")
        self.limit_label.setText("\n".join(notices))
        self.limit_label.setVisible(bool(notices))
        self.toolpath = analysis.toolpath
        self._collisions = (*analysis.collisions, *([hit.start, hit.end, hit.line] for hit in hits
                                                    if hit.diagnostic.severity == ERROR))
        self.playback = data.playback
        # Straight collisions refer to the original move by identity.
        self._move_of = {id(move): i for i, move in enumerate(self.toolpath.moves)
                         if isinstance(move, Move)}
        self._stock_playback = data.stock
        self._drill_lines = self._lines_drilled()

        self._redraw()
        self.parsed.emit()

    def _redraw(self):
        """Refresh the picture without rebuilding the active playback index."""
        path = self.toolpath
        if not (path.moves or path.compensated or path.stock):
            self._draw_empty()
            return
        self._draw_scene()
        self._fit_view()
        self._update_motion()
        self._render_scene()    # a full draw where the static layer is gone

    # --- rendering the layers ----------------------------------------------

    def _invalidate(self):
        """The saved layers no longer match the view; the next full draw renews them."""
        self._static_bg = None
        self._scene_bg = None

    def _on_draw(self, _event):
        """After a full draw, which rendered the static layer: keep a copy of
        it, then draw the scene and the motion over it."""
        try:
            self._static_bg = self.canvas.copy_from_bbox(self.fig.bbox)
            self._draw_layer(self._scene_artists())
            self._scene_bg = self.canvas.copy_from_bbox(self.fig.bbox)
            self._draw_layer(self._motion_artists())
        except Exception:
            # A canvas without a renderer yet, or one being torn down: the next
            # full draw tries again.
            self._invalidate()

    def _scene_artists(self):
        return [artist for artists in self._scene.values() for artist in artists]

    def _motion_artists(self):
        artists = list(self._glow)
        artists += self._tools.visible
        if self.highlight_artist is not None and self.highlight_artist.axes is self.ax:
            artists.append(self.highlight_artist)
        return artists

    def _draw_layer(self, artists):
        for artist in sorted(artists, key=lambda a: a.get_zorder()):
            if artist.get_visible():
                self.fig.draw_artist(artist)

    def _render_scene(self):
        """Redraws the scene and the motion over the saved static layer."""
        if self._static_bg is None or not self.canvas.isVisible():
            self.canvas.draw_idle()
            return
        self.canvas.restore_region(self._static_bg)
        self._draw_layer(self._scene_artists())
        self._scene_bg = self.canvas.copy_from_bbox(self.fig.bbox)
        self._draw_layer(self._motion_artists())
        self.canvas.blit(self.fig.bbox)

    def _render_motion(self):
        """Redraws only the motion over the saved scene."""
        if self._scene_bg is None or not self.canvas.isVisible():
            self.canvas.draw_idle()
            return
        self.canvas.restore_region(self._scene_bg)
        self._draw_layer(self._motion_artists())
        self.canvas.blit(self.fig.bbox)

    # --- the move being made -------------------------------------------------

    def _current_move(self):
        """The order index of the move the playback is on, or None."""
        if self.live_max_line is None or self.toolpath is None:
            return None
        if self._glide is not None:
            return self._glide['index']
        i = self._moves_reached() - 1
        return i if i >= 0 else None

    def _tool_point(self):
        """Where the tool is, (x, z): along the gliding move, or at the end of
        the move just made. None outside a playback."""
        if self._glide is not None:
            return self._glide['at']
        current = self._current_move()
        if self.live_max_line is None:
            return None
        change = self.playback.tools.change_at(self.live_max_line)
        if change and (current is None or change.line > self.toolpath.moves[current].line):
            return change.at
        return self.toolpath.moves[current].end if current is not None else None

    def _update_motion(self):
        """Puts the motion layer where the playback is."""
        segments = []
        current = self._current_move()
        if current is not None:
            if self._glide is not None:
                segments = self._glide['done']
            else:
                segments = self._segments_of(self.toolpath.moves[current])
        for collection in self._glow:
            collection.set_segments(segments)
        # A tool change can follow the last movement on a line of its own.
        point = self._tool_point()
        number = self.playback.tools.at(self.live_max_line) if point is not None else None
        self._tools.place(number, point)
        self._draw_highlight()
        if point is not None:
            gliding = self._glide['progress'] if self._glide is not None else 0.0
            # A stationary block can change the motion mode at the previous endpoint.
            move = self.toolpath.moves[current] if current is not None else None
            kind = self._kind_of(move) if move and move.line == self.live_max_line else ''
            self.motion.emit(float(point[0]), float(point[1]), self._moves_reached(),
                             gliding, kind)

    def _start_glide(self, glide_ms):
        """Mark the incoming move before asking the scene to apply any cuts."""
        if glide_ms <= 0:
            return
        i = self._current_move()
        if i is None or i < self._made or self.toolpath.moves[i].line != self.live_max_line:
            return
        points = self._points_of(self.toolpath.moves[i])
        # Length as drawn on a lathe: X is a diameter, so it counts half.
        steps = [math.hypot((x1 - x0) / 2.0, z1 - z0)
                 for (x0, z0), (x1, z1) in zip(points, points[1:])]
        self._glide = {'index': i, 'points': points, 'steps': steps,
                       'length': sum(steps), 'start': time.monotonic(),
                       'duration': glide_ms / 1000.0, 'at': points[0], 'done': [],
                       'progress': 0.0}
        self._place_glide(0.0)
        self._glide_timer.start()

    def _place_glide(self, progress):
        """Moves the gliding tool to `progress` (0 to 1) of its move."""
        glide = self._glide
        points, steps = glide['points'], glide['steps']
        left = progress * glide['length']
        done = []
        at = points[0]
        for (p0, p1), step in zip(zip(points, points[1:]), steps):
            if step <= 0.0:
                continue
            if left >= step:
                done.append(((p0[1], p0[0]), (p1[1], p1[0])))
                left -= step
                at = p1
                continue
            t = left / step
            at = (p0[0] + (p1[0] - p0[0]) * t, p0[1] + (p1[1] - p0[1]) * t)
            done.append(((p0[1], p0[0]), (at[1], at[0])))
            break
        glide['at'] = at
        glide['done'] = done
        glide['progress'] = progress

    def _glide_frame(self):
        glide = self._glide
        if glide is None:
            self._glide_timer.stop()
            return
        progress = (time.monotonic() - glide['start']) / max(glide['duration'], 1e-6)
        if progress >= 1.0:
            self._finish_glide()
            return
        self._place_glide(progress)
        self._update_motion()
        self._render_motion()

    def _finish_glide(self):
        """The gliding move arrives: it counts as made, and the material follows."""
        if self._glide is None:
            return
        self._stop_glide()
        if self.toolpath is not None:
            self._sync_scene()
            self._update_motion()
            self._render_scene()

    def _stop_glide(self):
        self._glide_timer.stop()
        self._glide = None

    def _draw_highlight(self):
        """The white ring: at the end of the cursor's line, or on the tool
        while a playback runs."""
        if self.current_line is None or self.toolpath is None:
            if self.highlight_artist:
                self.highlight_artist.set_visible(False)
            return

        if self.live_max_line == 0:
            target_pos = None
        elif self.current_line == self.live_max_line:
            target_pos = self._tool_point()
        else:
            target_pos = self.playback.line_end(self.current_line)

        if target_pos:
            # Create marker or update position
            if self.highlight_artist is None:
                # White, not red: red already means a collision here.
                self.highlight_artist = self.ax.plot(target_pos[1], target_pos[0],
                                                     marker='o',
                                                     color=self.colors.get('WHITE', '#EDEDED'),
                                                     markersize=10, markeredgewidth=2,
                                                     markerfacecolor='none', zorder=10)[0]
                self.highlight_artist.set_animated(True)
            else:
                self.highlight_artist.set_data([target_pos[1]], [target_pos[0]])
                self.highlight_artist.set_visible(True)
        else:
            # No position found - hide marker
            if self.highlight_artist:
                self.highlight_artist.set_visible(False)

    def _find_closest_line(self, click_x, click_z):
        """Finds the closest G-code line to the click position"""
        if self.toolpath is None:
            return None

        return closest_line(self.toolpath, (click_x, click_z), self.live_max_line)

    def _on_scroll(self, event):
        """Scale both axes around the pointer with mutually inverse steps."""
        if event.inaxes != self.ax or event.button not in ('up', 'down'):
            return
        scale = 1. / 1.2 if event.button == 'up' else 1.2
        z, x = event.xdata, event.ydata
        self._last_xlim = tuple(z + (edge - z) * scale for edge in self.ax.get_xlim())
        self._last_ylim = tuple(x + (edge - x) * scale for edge in self.ax.get_ylim())
        self.ax.set_xlim(self._last_xlim)
        self.ax.set_ylim(self._last_ylim)
        self._manual_zoom = True
        self._invalidate()
        self.canvas.draw_idle()

    def _on_mouse_press(self, event):
        """Mouse press event"""
        if event.inaxes != self.ax:
            return

        # Double click: reactivate auto-zoom
        if event.dblclick and event.button == 1:
            self._fit_again()
            return

        # Right click: what the picture shows
        if event.button == 3:
            self._show_view_menu()
            return

        # Left click: store start position for click/drag detection
        if event.button == 1:
            self._click_start = (event.x, event.y)  # Pixel coordinates
            self._pan_start = (event.xdata, event.ydata)  # Data coordinates
            self._is_panning = False

    def _fit_again(self):
        """Frames the work again and forgets any zoom of the user's."""
        self._manual_zoom = False
        # Forget the view too: a small zoom is within the 20% the fit
        # tolerates, so the old limits would otherwise survive the reset.
        self._last_xlim = None
        self._last_ylim = None
        if self.toolpath is not None:
            self._redraw()

    def _show_view_menu(self):
        menu = QMenu(self)
        half = menu.addAction("Half section: the part's view below the centre line")
        half.setCheckable(True)
        half.setChecked(self.mirror)
        fit = menu.addAction("Fit the view (double-click)")
        chosen = menu.exec(QCursor.pos())
        if chosen is half:
            self.set_mirror(not self.mirror)
        elif chosen is fit:
            self._fit_again()

    def set_mirror(self, on: bool):
        """Turns the half section on or off and frames the picture for it."""
        if self.mirror == bool(on):
            return
        self.mirror = bool(on)
        self._fit_again()

    def _lines_drilled(self) -> frozenset:
        """The lines whose cuts a drill makes, so they get the drill's colour."""
        tools = self.analysis.tool_items
        lines = {move.line for move in self.toolpath.moves
                 if isinstance(move, Move) and move.purpose == 'cut'}
        return frozenset(line for line in lines
                         if body_for(tools.get(self.playback.tools.at(line))).kind == 'drill')

    def _on_mouse_release(self, event):
        """Mouse release event"""
        if event.button != 1:
            return

        # Reset cursor
        self.canvas.setCursor(Qt.CursorShape.ArrowCursor)

        # If no panning occurred -> jump to line
        if not self._is_panning and event.inaxes == self.ax and self._click_start:
            closest_line = self._find_closest_line(event.ydata, event.xdata)
            if closest_line is not None:
                self.line_clicked.emit(closest_line)

        # Reset
        self._pan_start = None
        self._is_panning = False
        self._click_start = None

    def _on_mouse_move(self, event):
        """Mouse move event for pan"""
        if self._pan_start is None or event.inaxes != self.ax:
            return

        # Check if mouse moved enough (threshold: 5 pixels)
        if not self._is_panning and self._click_start:
            dx_pixel = abs(event.x - self._click_start[0])
            dy_pixel = abs(event.y - self._click_start[1])
            if dx_pixel > 5 or dy_pixel > 5:
                # Activate pan mode
                self._is_panning = True
                self.canvas.setCursor(Qt.CursorShape.ClosedHandCursor)

        # Perform pan (only if pan mode active)
        if self._is_panning:
            # Keep the original data point anchored to the cursor. Each new
            # event already uses the shifted axes from the previous event.
            dz = event.xdata - self._pan_start[0]
            dx = event.ydata - self._pan_start[1]
            self._last_xlim = tuple(z - dz for z in self.ax.get_xlim())
            self._last_ylim = tuple(x - dx for x in self.ax.get_ylim())
            self.ax.set_xlim(self._last_xlim)
            self.ax.set_ylim(self._last_ylim)
            self._manual_zoom = True

            self._invalidate()
            self.canvas.draw_idle()

    def highlight_line(self, line_num: int):
        """Highlights the current line in the plot (cursor sync)"""
        # Optimization: Only update on line change
        if self.current_line == line_num:
            return

        self.current_line = line_num

        if self.toolpath is None:
            return

        self._draw_highlight()
        self._render_motion()

    def set_live_max_line(self, line_num: int, glide_ms: int = 0):
        """Sets the maximum line for live drawing (only draws up to this line)

        Every move of that line is drawn; set_live_step shows fewer of them.
        With glide_ms the last of them runs its course over that time, the
        tool travelling along it, before it counts as made.
        """
        if self.live_max_line != line_num or self.live_step is not None:
            self.live_max_line = line_num
            self.live_step = None
            self._advance(glide_ms)
        elif glide_ms == 0:
            self._finish_glide()

    def clear_live_max_line(self):
        """Removes the live drawing limit (all lines will be drawn again)"""
        if self.live_max_line is not None or self.live_step is not None:
            self.live_max_line = None
            self.live_step = None
            self._advance(0)

    def set_live_step(self, line_num: int, step: int, glide_ms: int = 0):
        """Draws everything before `line_num`, and the first `step` moves of it.

        For playing a cycle back move by move: a G71 is one block, but the
        passes it cuts are what the operator is watching. glide_ms as for
        set_live_max_line.
        """
        if self.live_max_line != line_num or self.live_step != step:
            self.live_max_line = line_num
            self.live_step = step
            self._advance(glide_ms)
        elif glide_ms == 0:
            self._finish_glide()

    def _advance(self, glide_ms=0):
        """The playback moved: the scene follows, one move at a time.

        A move still gliding arrives at once, so the scene never falls behind
        the playback; the move reached now glides in its place.
        """
        if self.toolpath is None:
            return
        self._stop_glide()
        # Advancing stock and then undoing the incoming cut would replay
        # the entire program from the blank on every animated step.
        self._start_glide(glide_ms)
        self._sync_scene()
        self._update_motion()
        self._render_scene()

    def steps_in_line(self, line_num: int) -> int:
        """How many moves the line makes: 1 for an ordinary block, many for a cycle."""
        return len(self.playback.indices(line_num))

    def step_end(self, line_num: int, step: int):
        """Where the `step`-th move (counting from 1) of the line ends, as (x, z)."""
        moves = self.playback.indices(line_num)
        if not 1 <= step <= len(moves):
            return None
        return self.toolpath.moves[moves[step - 1]].end

    def skipped_lines(self):
        """Lines that only describe a roughing contour; a playback goes past them."""
        return self.toolpath.skipped if self.toolpath is not None else frozenset()

    def _moves_reached(self) -> int:
        """A cut in progress only changes the stock when it arrives."""
        if self._glide is not None:
            return self._glide['index']
        return self.playback.reached(self.live_max_line, self.live_step)

    def _shown(self, line: int) -> bool:
        """Whether the playback has reached this line's markers."""
        return self.live_max_line is None or line <= self.live_max_line


class GCodePlotterWidget(ToolpathPlotWidget):
    """Adapt the editor's configured source and tool library to the snapshot view."""

    # An update that was asked for is done, or turned out to change nothing.
    caught_up = pyqtSignal()

    def __init__(self, colors: dict, chuck_z: float | None = None,
                 chuck_diameter: float = None, parent=None, *,
                 tools=None, tools_available: bool | None = None, control: Control | None = None,
                 session: EditorAnalysis | None = None):
        control = session.control if session is not None else control or load_control()
        super().__init__(colors, parent, tool_format=control.tool_format)
        self.control = control
        self.session = session or EditorAnalysis(control, Chuck(chuck_z, chuck_diameter),
                                                 tools=tools, tools_available=tools_available)
        super().set_analysis(self.session.current)
        self._update = AfterPause(self._work_out, lambda: (self.session.work(),),
                                  REDRAW_DELAY_MS, self)
        self._update.done.connect(self._take_over)

    @property
    def parser(self):
        return self.session.parser

    @property
    def pending_code(self):
        return self.session.source

    @pending_code.setter
    def pending_code(self, code):
        self.session.source = code

    def update_plot(self):
        """Follow the editor once the typing pauses, without holding it up."""
        self._update.changed()

    def is_behind(self) -> bool:
        """The picture is of the program before a change."""
        return self._update.behind

    @staticmethod
    def _work_out(work):
        """In the thread pool: the program read, and what its picture needs."""
        if work is None:
            return None
        analysis, parser = work()
        try:
            return analysis, parser, PlotData(analysis)
        except Exception as error:
            analysis = replace(analysis, toolpath=Toolpath(), collisions=(),
                               parse_error=f"{type(error).__name__}: {error}")
            return analysis, parser, PlotData(analysis)

    def _take_over(self, result):
        if result is not None:
            analysis, parser, data = result
            self.session.adopt(analysis, parser)
            super().set_analysis(analysis, data)
        self.caught_up.emit()

    def shutdown(self):
        self._update.settled()
        super().shutdown()

    def set_analysis(self, analysis: ProgramAnalysis, data: PlotData | None = None):
        """A supplied snapshot owns its tool data and may use a different dialect."""
        self._update.settled()
        self.session.load(analysis)
        super().set_analysis(analysis, data)
        self.caught_up.emit()

    def _show(self, analysis):
        """Here and now, instead of what the thread pool may be working on."""
        self._update.settled()
        if self.analysis is not analysis:
            super().set_analysis(analysis)
        self.caught_up.emit()

    def _do_update(self):
        self._show(self.session.refresh())

    def set_tools(self, tools: dict, *, available: bool | None = None):
        self._show(self.session.set_tools(tools, available))

    def set_gcode(self, gcode: str):
        """Set source and refresh immediately."""
        self.pending_code = gcode
        self._do_update()

    update_plot_immediate = set_gcode
