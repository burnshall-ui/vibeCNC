"""Plot orientation (Z horizontal, X vertical).

Every lathe control draws Z along the horizontal with the chuck to the left and
X up the vertical, and a turned part is long in Z and small in X — which is
also the shape of the simulation panel. The plot used to be the other way
round, which squeezed the whole toolpath into a corner.

Transposing the axes reflects the plane, so the arc angles are mirrored as well
as swapped. These tests measure the patch matplotlib produces rather than
trusting that derivation.
"""
import math
import unittest

from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication
import matplotlib.lines as lines
from matplotlib.colors import to_hex

from tests.old_paths import paths_of
from tests.test_quick_picture import moves_drawn
from vibe_cnc.arc_geometry import arc_sweep
from vibe_cnc.gcode_parser import GCodeParser
from vibe_cnc.ir import Arc, Move, ProgramAnalysis, Stock, Toolpath
from vibe_cnc.gcode_plotter import GHOST_ALPHA, PATH_COLOURS, GCodePlotterWidget, ToolpathPlotWidget

COLORS = {'CRT_GREEN': '#6CFF6C', 'FANUC_YELLOW': '#FFC800', 'CYAN': '#56D6FF',
          'BG_DARK': '#1A1A1A', 'WHITE': '#EDEDED'}

ARCS = "G00 X30. Z0.\nG02 X40. Z-5. R5.\nG03 X50. Z-10. R5."


class PlotOrientationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def plotter(self, code, chuck_z=-1000.0, chuck_diameter=None):
        widget = GCodePlotterWidget(COLORS, chuck_z=chuck_z,
                                    chuck_diameter=chuck_diameter)
        self.addCleanup(widget.deleteLater)
        widget.set_gcode(code)
        widget._do_update()
        return widget

    def test_axes_are_labelled_z_across_and_x_up(self):
        widget = self.plotter(ARCS)

        self.assertIn("Z", widget.ax.get_xlabel())
        self.assertIn("X", widget.ax.get_ylabel())

    def test_origin_follows_the_program_and_playback(self):
        widget = self.plotter("G57\nG00 X30. Z0.")

        def labels():
            return [text.get_text().strip() for text in widget.ax.texts]

        self.assertIn('G57', labels())
        self.assertNotIn('G54', labels())
        widget.set_gcode("G57\nG00 X30. Z0.\nG59\nG01 Z-4. F0.2")
        self.assertIn('X0 Z0', labels())
        widget.set_live_max_line(3)
        self.assertIn('G59', labels())
        widget.set_live_max_line(2)
        self.assertIn('G57', labels())
        widget.clear_live_max_line()
        self.assertIn('X0 Z0', labels())

    def test_snapshot_view_accepts_geometry_without_a_text_parser(self):
        widget = ToolpathPlotWidget({})
        self.addCleanup(widget.deleteLater)
        move = Move(2, (24., 0.), (24., -10.), 'cut')
        analysis = ProgramAnalysis(source="DATUM A\nTURN", modal={2: {'wcs': 'Datum A'}},
                                   toolpath=Toolpath((move,), stock=Stock(30., 20., 0.)),
                                   collisions=(move,))
        snapshots, positions = [], []
        widget.parsed.connect(lambda: snapshots.append(widget.analysis))
        widget.motion.connect(lambda x, z, *_: positions.append((x, z)))
        widget.set_analysis(analysis)
        widget.set_mirror(False)
        self.assertEqual(snapshots, [analysis])
        self.assertIn('Datum A', [text.get_text().strip() for text in widget.ax.texts])
        self.assertTrue(any(line.get_label() == 'Collision!' for line in widget.ax.lines))
        self.assertTrue(PlotViewTests.stock_patches(widget))
        widget.set_live_max_line(0)
        widget.set_live_max_line(2)
        self.assertEqual(positions[-1], move.end)
        widget.set_live_max_line(0)
        widget.set_live_step(2, 1, glide_ms=10_000)
        widget.set_analysis(ProgramAnalysis())
        self.assertIsNone(widget.live_max_line)
        self.assertIsNone(widget.live_step)
        self.assertFalse(widget._glide_timer.isActive())
        self.assertFalse(PlotViewTests.stock_patches(widget))

    def test_external_snapshot_survives_pending_text_and_tool_refresh(self):
        widget = self.plotter(ARCS)
        widget.pending_code = 'G01 X14. Z-9.'
        widget.update_plot()
        move = Move(1, (20., 0.), (20., -2.), 'finish')
        analysis = ProgramAnalysis(source="TURN", toolpath=Toolpath((move,)))
        widget.set_analysis(analysis)
        self.assertFalse(widget.is_behind())
        widget.set_tools({})
        self.assertIs(widget.analysis, analysis)
        self.assertEqual(widget.toolpath.moves, (move,))
        widget.set_gcode(ARCS)
        self.assertIs(widget.analysis, widget.parser.analysis)
        self.assertEqual(widget.analysis.source, ARCS)

    def test_a_straight_move_is_drawn_with_z_on_the_horizontal(self):
        widget = self.plotter("G00 X30. Z0.\nG01 X30. Z-40. F0.2")

        drawn = [ln for ln in widget.ax.lines if isinstance(ln, lines.Line2D)
                 and len(ln.get_xdata()) == 2]
        cut = [ln for ln in drawn if list(ln.get_ydata()) == [30.0, 30.0]]

        self.assertTrue(cut, "no segment drawn at a constant diameter of 30")
        self.assertEqual(list(cut[0].get_xdata()), [0.0, -40.0])

    def test_arcs_land_on_their_programmed_endpoints(self):
        widget = self.plotter(ARCS)
        machine = paths_of(GCodeParser(chuck_z=-1000.0), ARCS)["arc"]
        drawn = [p for p in widget.ax.patches if p.get_gid() == 'arc']

        self.assertEqual(len(drawn), len(machine))
        for arc, patch in zip(machine, drawn):
            verts = patch.get_patch_transform().transform(patch.get_path().vertices)
            ends = {self._round(verts[0]), self._round(verts[-1])}
            # Plot coordinates are (Z, X). matplotlib always sweeps
            # counter-clockwise, so a G03 comes out drawn end-to-start.
            wanted = {self._round((arc["start"][1], arc["start"][0])),
                      self._round((arc["end"][1], arc["end"][0]))}
            self.assertEqual(ends, wanted)

    def test_arcs_keep_the_span_they_have_in_machine_space(self):
        widget = self.plotter(ARCS)
        machine = [move for move in GCodeParser(chuck_z=-1000.0).parse(ARCS).moves
                   if isinstance(move, Arc)]
        drawn = [p for p in widget.ax.patches if p.get_gid() == 'arc']

        for arc, patch in zip(machine, drawn):
            self.assertAlmostEqual(self._span(patch, arc), arc_sweep(arc), delta=0.5)

    def test_a_full_circle_still_covers_a_whole_turn(self):
        widget = self.plotter("G00 X50. Z-30.\nG02 I0. K-10.")
        drawn = [p for p in widget.ax.patches if p.get_gid() == 'arc']

        self.assertEqual(len(drawn), 1)
        self.assertAlmostEqual(self._span(drawn[0], widget.toolpath.moves[-1]), 360.0, delta=0.5)

    def test_full_circle_from_an_oblique_start_is_drawn_as_a_whole_turn(self):
        widget = self.plotter("G00 X48. Z-17.\nG02 I-4. K-3.")
        arc, = [p for p in widget.ax.patches if p.get_gid() == 'arc']
        self.assertAlmostEqual(self._span(arc, widget.toolpath.moves[-1]), 360., delta=0.5)

    def test_a_slanting_arc_ends_where_it_is_programmed_once_it_is_drawn(self):
        # matplotlib's own Arc patch passed the tests above and was then drawn
        # too long: it converts the angles again while drawing.
        for code in ("G00 X60. Z0.\nG03 X60. Z-20. R12.", "G00 X60. Z0.\nG02 X60. Z-20. R25.",
                     "G00 X40. Z0.\nG03 X52. Z-9. R11."):
            with self.subTest(code=code):
                widget = self.plotter(code)
                widget.resize(500, 400)
                widget.canvas.draw()
                arc = widget.toolpath.moves[-1]
                patch, = [p for p in widget.ax.patches if p.get_gid() == 'arc']
                drawn = patch.get_path().vertices
                for z, x in (drawn[0], drawn[-1]):
                    self.assertTrue(any(math.isclose(z, end[1], abs_tol=1e-6)
                                        and math.isclose(x, end[0], abs_tol=1e-6)
                                        for end in (arc.start, arc.end)), (z, x))
                self.assertLessEqual(self._span(patch, arc), 180.)

    def test_missing_face_has_a_notice_and_no_hatched_collision_zone(self):
        widget = self.plotter(ARCS, chuck_z=None, chuck_diameter=200.)
        self.assertFalse(widget.limit_label.isHidden())
        self.assertIn("Chuck collision check unavailable", widget.limit_label.text())
        self.assertFalse(any(p.get_hatch() == '//' for p in widget.ax.patches))
        self.assertFalse(widget.analysis.collisions)

    def test_the_chuck_stands_to_the_left_rather_than_lying_below(self):
        widget = self.plotter("G00 X30. Z0.\nG01 X30. Z-40. F0.2",
                              chuck_z=-100.0, chuck_diameter=200.0)
        hatched = [p for p in widget.ax.patches if p.get_hatch() == '//']

        self.assertEqual(len(hatched), 1)
        # get_extents() reports display pixels; the Rectangle's own accessors
        # are the data coordinates this is about.
        band = hatched[0]
        self.assertLessEqual(band.get_x() + band.get_width(), -100.0)  # left of the face
        self.assertAlmostEqual(band.get_y(), -200.0)                   # bounded by the jaws
        self.assertAlmostEqual(band.get_y() + band.get_height(), 200.0)
        self.assertGreater(band.get_height(), band.get_width())        # standing, not lying

    def test_the_view_fits_the_path_instead_of_the_chuck(self):
        # A short part with a distant chuck limit: forcing the chuck into view
        # is what squeezed the toolpath into a corner.
        widget = self.plotter("G00 X30. Z0.\nG01 X30. Z-40. F0.2", chuck_z=-500.0)

        self.assertGreater(widget.ax.get_xlim()[0], -100.0)

    @staticmethod
    def _round(point):
        return (round(float(point[0]), 4), round(float(point[1]), 4))

    @staticmethod
    def _span(patch, arc):
        """The turn of the drawn curve around the arc's centre, X halved."""
        (cx, cz), verts = arc.centre, patch.get_path().vertices
        angles = [math.degrees(math.atan2((x - cx) / 2, z - cz)) % 360 for z, x in verts]
        return sum((b - a) % 360 for a, b in zip(angles, angles[1:]))


class PlotViewTests(unittest.TestCase):
    """What the panel frames, and at what scale.

    X is a diameter, so a part drawn with equal units on both axes comes out
    twice as tall as it is. The panel has to be to scale, and has to stay so
    when it changes shape.
    """

    # The rapids run out to X100 Z50, the tool-change position; the cut is a
    # 22 mm stroke at diameter 30.
    PART = "G00 X100. Z50.\nG00 X30. Z2.\nG01 Z-20. F0.2\nG00 X100. Z50."

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def plotter(self, code, size=(900, 300), chuck_z=-1000.0):
        widget = GCodePlotterWidget(COLORS, chuck_z=chuck_z)
        self.addCleanup(widget.deleteLater)
        widget.resize(*size)
        # Shown, because an unshown widget never receives the resize event.
        widget.show()
        self.app.processEvents()
        widget.set_gcode(code)
        widget.canvas.draw()
        return widget

    @staticmethod
    def pixels_per_unit(widget):
        """Screen pixels per unit of Z, and per unit of X, as drawn."""
        box = widget.ax.get_window_extent()
        xlim, ylim = widget.ax.get_xlim(), widget.ax.get_ylim()
        return box.width / (xlim[1] - xlim[0]), box.height / (ylim[1] - ylim[0])

    @staticmethod
    def stock_patches(widget):
        return [p for p in widget.ax.patches if p.get_gid() == 'stock']

    def test_a_millimetre_of_radius_is_as_long_as_a_millimetre_of_z(self):
        per_z, per_x = self.pixels_per_unit(self.plotter(self.PART))

        # A unit of X is a diameter, so it is drawn half as long.
        self.assertAlmostEqual(per_x / per_z, 0.5, places=3)

    def test_the_scale_survives_the_panel_changing_shape(self):
        widget = self.plotter(self.PART, size=(900, 300))

        widget.resize(500, 450)
        self.app.processEvents()
        widget.canvas.draw()
        per_z, per_x = self.pixels_per_unit(widget)

        self.assertAlmostEqual(per_x / per_z, 0.5, places=3)

    def test_the_view_frames_the_cuts_and_not_the_tool_change_position(self):
        widget = self.plotter(self.PART)
        xlim, ylim = widget.ax.get_xlim(), widget.ax.get_ylim()

        # The cut is in view ...
        self.assertLessEqual(xlim[0], -20.0)
        self.assertGreaterEqual(xlim[1], 2.0)
        self.assertGreaterEqual(ylim[1], 30.0)
        # ... and the position the rapids run out to is not what sets the zoom.
        self.assertLess(xlim[1], 50.0)
        self.assertLess(ylim[1], 100.0)

    def test_full_circle_fits_in_both_directions(self):
        for direction in ("G02", "G03"):
            with self.subTest(direction=direction):
                widget = self.plotter(f"G00 X40. Z0.\n{direction} I0. K-20.", (800, 500))
                self.assertLessEqual(widget.ax.get_xlim()[0], -40.)
                self.assertGreaterEqual(widget.ax.get_ylim()[1], 80.)

    def test_a_shift_without_a_size_change_reframes_the_work(self):
        widget = self.plotter("G00 X40. Z0.\nG01 Z-100.", (800, 500))
        widget.set_gcode("G00 X40. Z0.\nG01 Z100.")
        self.assertGreaterEqual(widget.ax.get_xlim()[1], 100.)

    def test_opposite_wheel_steps_restore_the_view_around_the_pointer(self):
        from types import SimpleNamespace
        widget = self.plotter(self.PART)
        ax = widget.ax
        bounds = (*ax.get_xlim(), *ax.get_ylim())
        point = (-7., 25.)
        anchor = ax.transData.transform(point)
        for button in ('up', 'down'):
            widget._on_scroll(SimpleNamespace(inaxes=ax, button=button,
                                              xdata=point[0], ydata=point[1]))
            if button == 'up':
                self.assertLess(ax.get_xlim()[1] - ax.get_xlim()[0], bounds[1] - bounds[0])
            for value, expected in zip(ax.transData.transform(point), anchor):
                self.assertAlmostEqual(value, expected)
        for value, expected in zip((*ax.get_xlim(), *ax.get_ylim()), bounds):
            self.assertAlmostEqual(value, expected)

    def test_manual_zoom_survives_an_edit_until_fit_is_requested(self):
        from types import SimpleNamespace
        widget = self.plotter(self.PART)
        widget._on_scroll(SimpleNamespace(inaxes=widget.ax, button="up", xdata=0., ydata=0.))
        before = widget.ax.get_xlim()
        widget.set_gcode("G00 X40. Z0.\nG01 Z200.")
        for new, old in zip(widget.ax.get_xlim(), before):
            self.assertAlmostEqual(new, old)
        widget._fit_again()
        self.assertGreaterEqual(widget.ax.get_xlim()[1], 200.)

    def test_a_small_edit_leaves_the_view_alone(self):
        widget = self.plotter(self.PART)
        before = (widget.ax.get_xlim(), widget.ax.get_ylim())

        widget.set_gcode(self.PART.replace("Z-20.", "Z-21."))
        widget.canvas.draw()

        self.assertEqual((widget.ax.get_xlim(), widget.ax.get_ylim()), before)

    def test_a_stock_comment_draws_the_blank(self):
        widget = self.plotter("(STOCK D40 L50)\n" + self.PART)

        (blank,) = self.stock_patches(widget)

        self.assertEqual((blank.get_x(), blank.get_y(),
                          blank.get_width(), blank.get_height()),
                         (-50.0, 0.0, 50.0, 40.0))

    def test_a_blank_can_be_inspected_before_the_first_move_is_written(self):
        widget = self.plotter("(STOCK D40 L50)")
        self.assertEqual(len(self.stock_patches(widget)), 1)
        self.assertTrue(self.solid(widget, -25., 35.))
        self.assertLessEqual(widget.ax.get_xlim()[0], -50.)
        self.assertEqual(len(widget.ax.images), 1)
        widget.set_mirror(False)
        self.assertFalse(widget.ax.images)
        self.assertTrue(self.solid(widget, -25., 35.))
        widget.set_gcode("")
        self.assertFalse(self.stock_patches(widget))

    def test_short_blanks_keep_one_surface_column_per_model_slice(self):
        for length, cells in (("0.01", 1), ("0.03", 2), ("0.05", 3)):
            with self.subTest(length=length):
                widget = self.plotter(f"(STOCK D40 L{length})\nG00 X50. Z1.")
                surface, = widget.ax.images
                self.assertEqual(surface.get_array().shape[1], cells)

    def test_without_a_stock_comment_no_blank_is_drawn(self):
        self.assertEqual(self.stock_patches(self.plotter(self.PART)), [])

    # Line 4 cuts X30 from the face to Z-20 with an OD tool (tip 2).
    TURNED = ("(STOCK D40 L50)\nT0101\nG00 X30. Z2.\nG01 Z-20. F0.2\n"
              "G00 X100. Z50.")

    def turned(self):
        widget = GCodePlotterWidget(COLORS, chuck_z=-1000.0)
        self.addCleanup(widget.deleteLater)
        widget.parser.tool_items = {1: {"type": "turn_rough", "nose_direction": 2}}
        widget.set_gcode(self.TURNED)
        return widget

    @staticmethod
    def solid(widget, z, x):
        """Whether the material as drawn covers the point (Z, X)."""
        return any(p.get_path().contains_point((z, x))
                   for p in widget.ax.patches if p.get_gid() == 'material')

    def test_the_finished_part_is_drawn_over_the_blank(self):
        widget = self.turned()

        self.assertTrue(self.solid(widget, -10.0, 29.5))
        self.assertFalse(self.solid(widget, -10.0, 30.5))
        self.assertTrue(self.solid(widget, -30.0, 39.5))
        # The blank stays, as it was, for what has been cut away.
        (blank,) = self.stock_patches(widget)
        self.assertEqual(blank.get_height(), 40.0)

    def test_the_playback_cuts_the_material_when_it_reaches_the_cut(self):
        widget = self.turned()

        widget.set_live_max_line(3)
        self.assertTrue(self.solid(widget, -10.0, 35.0))

        widget.set_live_max_line(4)
        self.assertFalse(self.solid(widget, -10.0, 35.0))
        self.assertTrue(self.solid(widget, -10.0, 29.5))

    def test_forward_glides_never_rewind_the_stock(self):
        widget = self.turned()
        widget.set_live_max_line(3)
        playback = widget._stock_playback
        model = playback.at(widget._moves_reached())
        widget.set_live_max_line(4, glide_ms=10_000)
        self.assertIs(playback.at(widget._moves_reached()), model)
        self.assertEqual(model.at(-10.), (0., 40.))
        widget.set_live_max_line(5, glide_ms=10_000)
        self.assertIs(playback.at(widget._moves_reached()), model)
        self.assertEqual(model.at(-10.), (0., 30.))
        widget._finish_glide()
        widget.set_live_max_line(3)
        self.assertTrue(self.solid(widget, -10., 35.))

    def test_a_gliding_cut_takes_the_material_when_it_arrives(self):
        widget = self.turned()
        widget.set_live_max_line(3)

        widget.set_live_max_line(4, glide_ms=60)
        self.assertTrue(self.solid(widget, -10.0, 35.0))   # still on its way

        QTest.qWait(400)
        self.assertFalse(self.solid(widget, -10.0, 35.0))
        self.assertTrue(self.solid(widget, -10.0, 29.5))

    TOOLED = {1: {"type": "turn_rough", "nose_direction": 2, "holder": "PCLNR2525",
                  "name": "CNMG1204P-S External", "insert_radius_mm": 0.8},
              5: {"type": "drill", "d_mm": 8.2},
              7: {"type": "groove", "width_mm": 3.0},
              12: {"type": "thread_ext", "holder": "LSASR2525M16",
                   "name": "LT16ERAG60 KC5025 External Thread"}}

    def tooled(self, code):
        widget = GCodePlotterWidget(COLORS, chuck_z=-1000.0)
        self.addCleanup(widget.deleteLater)
        widget.parser.tool_items = self.TOOLED
        widget.set_gcode(code)
        return widget

    @staticmethod
    def drawn_with(widget, gid):
        return [p for p in widget.ax.patches if p.get_gid() == gid and p.get_visible()]

    @staticmethod
    def corner(patch):
        """The lowest Z and the lowest X the patch reaches, where it is drawn."""
        points = patch.get_transform().transform(patch.get_path().vertices)
        points = patch.axes.transData.inverted().transform(points)
        return min(points[:, 0]), min(points[:, 1])

    def test_the_insert_is_drawn_at_the_tip_while_the_program_runs(self):
        widget = self.tooled(self.TURNED)

        widget.set_live_max_line(4)

        (insert,) = self.drawn_with(widget, 'insert')
        z, x = self.corner(insert)
        # The pass ends at X30 Z-20; the nose touches both axes through it.
        self.assertAlmostEqual(z, -20.0, delta=0.01)
        self.assertAlmostEqual(x, 30.0, delta=0.02)
        self.assertTrue(self.drawn_with(widget, 'holder'))

    def test_outside_a_playback_no_tool_is_drawn(self):
        widget = self.tooled(self.TURNED)
        widget.set_live_max_line(4)

        widget.clear_live_max_line()

        self.assertEqual(self.drawn_with(widget, 'insert'), [])

    def test_a_tool_change_without_motion_updates_the_tool_in_both_directions(self):
        widget = self.tooled("T0101\nG00 X40. Z1.\nT0505\nM00\nG01 Z-4.")
        widget.set_live_max_line(1)     # called, but nobody knows where it is
        self.assertFalse(self.drawn_with(widget, 'insert'))
        self.assertIsNone(widget._tool_point())
        widget.set_live_max_line(2)
        self.assertTrue(self.drawn_with(widget, 'insert'))
        self.assertEqual(widget._tool_point(), (40., 1.))
        for line in (3, 4):
            widget.set_live_max_line(line)
            self.assertTrue(self.drawn_with(widget, 'drill'))
            self.assertFalse(self.drawn_with(widget, 'insert'))
            self.assertEqual(widget._tool_point(), (40., 1.))
        widget.set_live_max_line(2)
        self.assertTrue(self.drawn_with(widget, 'insert'))
        self.assertFalse(self.drawn_with(widget, 'drill'))

    def test_no_line_leads_from_the_zero_to_the_first_position(self):
        widget = self.tooled("T0101\nG00 X40. Z6.\nG01 Z-4. F0.1\nG28 U0 W0\nT0505\nG00 X0. Z5.\nG01 Z-9.")
        lengths = [len(widget._scene[('move', i)]) for i in range(4)]
        self.assertEqual(lengths, [0, 1, 0, 1])
        self.assertEqual([t.get_text().strip() for t in widget.ax.texts if t.get_text().strip().startswith('T')], [])
        widget.set_live_max_line(5)     # at the reference point, out of the picture
        self.assertFalse(self.drawn_with(widget, 'drill'))
        widget.set_live_max_line(6, glide_ms=50)
        self.assertTrue(self.drawn_with(widget, 'drill'))
        self.assertEqual(widget._tool_point(), (0., 5.))

    def red(self, widget):
        from vibe_cnc.gcode_plotter import PATH_COLOURS
        return [(list(line.get_ydata()), [round(z, 1) for z in line.get_xdata()]) for key, artists in widget._scene.items()
                if key[0] == 'collision' for line in artists if line.get_color() == PATH_COLOURS['collision']]

    def test_a_rapid_into_the_material_is_red_and_named(self):
        widget = self.tooled("(STOCK D50 L40 Z0)\nT0101\nG00 X40. Z5.\nZ-20.\nX60.")
        self.assertEqual(self.red(widget)[0], ([40.0, 40.0], [0.0, -20.0]))
        self.assertFalse(widget.limit_label.isHidden())
        self.assertIn("Line 4: The rapid to X40 Z-20 runs into the material", widget.limit_label.text())
        self.assertIn("1 more", widget.limit_label.text())
        widget.set_live_max_line(3)         # not there yet
        self.assertEqual(self.red(widget), [])
        widget.set_live_max_line(4)
        self.assertEqual(len(self.red(widget)), 1)

    def test_a_sound_program_shows_no_red(self):
        widget = self.tooled("(STOCK D50 L40 Z0)\nT0101\nG00 X40. Z5.\nG01 Z-20. F0.2\nG00 X60.")
        self.assertEqual(self.red(widget), [])
        self.assertNotIn("Line", widget.limit_label.text())

    def test_unknown_tool_clears_the_previous_insert_without_a_move(self):
        widget = self.tooled("T0101\nG00 X40. Z1.\nT9901")
        widget.set_live_max_line(2)
        widget.set_live_max_line(3)
        self.assertFalse(self.drawn_with(widget, 'insert'))
        self.assertFalse(self.drawn_with(widget, 'holder'))

    def test_a_drill_is_drawn_as_a_drill(self):
        widget = self.tooled("T0505\nG00 X0. Z2.\nG01 Z-20. F0.1\nG00 Z2.")

        widget.set_live_max_line(3)

        (drill,) = self.drawn_with(widget, 'drill')
        self.assertAlmostEqual(self.corner(drill)[0], -20.0)
        self.assertEqual(self.drawn_with(widget, 'insert'), [])

    def test_a_grooving_blade_is_drawn_from_its_chuck_side_corner(self):
        widget = self.tooled("T0707\nG00 X42. Z-10.\nG01 X30. F0.05\nG00 X42.")

        widget.set_live_max_line(3)

        (insert,) = self.drawn_with(widget, 'insert')
        z, x = self.corner(insert)
        self.assertAlmostEqual(z, -10.0, delta=0.01)
        self.assertAlmostEqual(x, 30.0, delta=0.01)
        self.assertTrue(self.drawn_with(widget, 'holder'))

    def test_a_threading_tool_draws_insert_and_holder_at_the_tip(self):
        widget = self.tooled(
            "T1201\nG00 X32. Z5.\nG76 P010060 Q100 R0.\n"
            "G76 X25.6 Z-19.5 P1200 Q1200 F2."
        )

        widget.set_live_step(4, 2)  # end of first thread pass at X25.6 Z-19.5

        (insert,) = self.drawn_with(widget, 'insert')
        z, x = self.corner(insert)
        self.assertAlmostEqual(x, 25.6, delta=0.02)
        self.assertLess(z, -19.5)  # left V-flank reaches slightly chuck-side of tip
        self.assertGreater(z, -21.0)  # stays clear of the Z-21 relief wall
        self.assertTrue(self.drawn_with(widget, 'holder'))

    def test_a_tool_whose_codes_say_too_little_is_not_drawn(self):
        widget = self.turned()          # tip number only, no holder

        widget.set_live_max_line(4)

        self.assertEqual(self.drawn_with(widget, 'insert'), [])

    def test_the_half_section_shows_the_part_below_the_centre_line_too(self):
        widget = self.turned()

        self.assertTrue([p for p in widget.ax.patches if p.get_gid() == 'stock_view'])
        self.assertTrue([im for im in widget.ax.images if im.get_gid() == 'view'])
        self.assertLessEqual(widget.ax.get_ylim()[0], -40.0)

    def test_without_the_half_section_only_the_upper_half_is_drawn(self):
        widget = self.turned()

        widget.set_mirror(False)

        self.assertEqual([p for p in widget.ax.patches if p.get_gid() == 'stock_view'], [])
        self.assertEqual(list(widget.ax.images), [])
        self.assertGreater(widget.ax.get_ylim()[0], -40.0)

    def test_a_diameter_below_the_centre_line_is_not_negative(self):
        formatter = self.turned().ax.yaxis.get_major_formatter()

        self.assertEqual(formatter(-20.0, 0), "20")
        self.assertEqual(formatter(20.0, 0), "20")

    def test_a_cut_made_by_a_drill_has_the_drill_colour(self):
        widget = GCodePlotterWidget(COLORS, chuck_z=-1000.0)
        self.addCleanup(widget.deleteLater)
        widget.parser.tool_items = {5: {"type": "drill", "d_mm": 8.2}}
        widget.set_gcode("T0505\nG00 X0. Z2.\nG01 Z-20. F0.1\nG00 Z2.")

        drilled = [ln for ln in widget.ax.lines if ln.get_color() == PATH_COLOURS['drill']]
        self.assertEqual(len(drilled), 1)

    def test_the_view_makes_room_for_the_stock(self):
        # A short cut on a long blank: the blank is what the part is made of.
        widget = self.plotter("(STOCK D40 L50)\nG00 X30. Z2.\nG01 Z-5. F0.2")

        self.assertLessEqual(widget.ax.get_xlim()[0], -50.0)
        self.assertGreaterEqual(widget.ax.get_ylim()[1], 40.0)

    def test_tool_changes_at_one_position_share_a_label(self):
        widget = self.plotter("G00 X100. Z50.\nT0505\nG00 X0. Z2.\n"
                              "G00 X100. Z50.\nT0101\nG01 X30. Z-5. F0.2")

        labels = [t.get_text().strip() for t in widget.ax.texts
                  if t.get_text().strip().startswith('T')]

        self.assertEqual(labels, ['T5, T1'])

    def test_data_labels_are_clipped_to_the_axes(self):
        # Tool-change positions sit outside the cut-framed view; without
        # clipping, their text floats into the figure margin above the axes.
        widget = self.plotter("(STOCK D40 L50)\nG00 X100. Z50.\nT0101\n"
                              "G00 X30. Z2.\nG01 Z-20. F0.2")

        data_texts = [t for t in widget.ax.texts if t.get_transform() == widget.ax.transData]
        self.assertTrue(data_texts)
        for label in data_texts:
            with self.subTest(text=label.get_text().strip()):
                self.assertTrue(label.get_clip_on())

    def test_the_cursor_marker_is_not_the_colour_of_a_collision(self):
        widget = self.plotter(self.PART)

        widget.highlight_line(3)

        self.assertEqual(widget.highlight_artist.get_color(), COLORS['WHITE'])

    def test_selecting_an_arc_or_thread_shows_its_endpoint(self):
        widget = self.plotter("G00 X30. Z0.\nG03 X40. Z-5. R5.\nG32 Z-20. F1.")
        self.assertEqual(widget._find_closest_line(38., -2.), 2)
        for line, z in ((2, -5.), (3, -20.)):
            widget.highlight_line(line)
            self.assertIsNotNone(widget.highlight_artist)
            self.assertTrue(widget.highlight_artist.get_visible())
            self.assertEqual(widget.highlight_artist.get_xdata()[0], z)
            self.assertEqual(widget.highlight_artist.get_ydata()[0], 40.)

    def test_dragging_keeps_the_grabbed_point_under_the_pointer(self):
        from matplotlib.backend_bases import MouseEvent
        widget = self.plotter(self.PART)
        canvas = widget.canvas
        start = widget.ax.transData.transform((-10., 20.))
        widget._on_mouse_press(MouseEvent('button_press_event', canvas, *start, button=1))
        for dx, dy in ((15, 10), (30, 20), (35, 18)):
            pointer = start + (dx, dy)
            event = MouseEvent('motion_notify_event', canvas, *pointer, button=1)
            widget._on_mouse_move(event)
            actual = widget.ax.transData.transform((-10., 20.))
            for expected, drawn in zip(pointer, actual):
                self.assertAlmostEqual(expected, drawn, delta=0.01)
        widget._on_mouse_release(MouseEvent('button_release_event', canvas, *pointer, button=1))

    def test_a_click_picks_the_nearest_point_as_it_is_drawn(self):
        widget = self.plotter("G00 X30. Z0.\nG01 X38. Z-5. F0.2")

        # From (30, -5) the end of line 1 is 5 mm away in Z. The end of line 2
        # is 8 away in diameter -- 4 mm of radius, so it is the nearer one on
        # screen even though its raw number is larger.
        self.assertEqual(widget._find_closest_line(30.0, -5.0), 2)


class PlotPlaybackTests(unittest.TestCase):
    """A cycle is one block that makes many moves; the playback shows them one by one."""

    # Line 4 is the cycle call. The blocks between P and Q (lines 5-8) only
    # describe the contour.
    CYCLE = "\n".join([
        "G00 X52. Z2.",
        "G01 Z0. F0.2",
        "G71 U1.0 R0.5",
        "G71 P100 Q200 U0.3 W0.1 F0.25",
        "N100 X20. F0.15",
        "Z-10.",
        "X50.",
        "N200 Z-30.",
        "G00 X100. Z50.",
    ])
    CALL = 4

    # The same, with the finishing cycle on line 9 and the retract after it.
    FINISHED = CYCLE.replace("G00 X100. Z50.", "G70 P100 Q200\nG00 X100. Z50.")
    FINISH_CALL = 9

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def plotter(self, chuck_z=-1000.0, code=None):
        widget = GCodePlotterWidget(COLORS, chuck_z=chuck_z)
        self.addCleanup(widget.deleteLater)
        widget.set_gcode(self.CYCLE if code is None else code)
        return widget

    def test_a_cycle_is_one_line_with_many_moves(self):
        widget = self.plotter()

        self.assertGreater(widget.steps_in_line(self.CALL), 1)
        self.assertEqual(widget.steps_in_line(1), 1)
        self.assertEqual(widget.steps_in_line(99), 0)

    def test_a_step_draws_that_many_moves_of_the_line_and_no_more(self):
        widget = self.plotter()
        total = widget.steps_in_line(self.CALL)

        widget.set_live_max_line(self.CALL - 1)
        before = moves_drawn(widget)

        widget.set_live_step(self.CALL, 0)
        self.assertEqual(moves_drawn(widget), before)
        widget.set_live_step(self.CALL, 1)
        self.assertEqual(moves_drawn(widget), before + 1)
        widget.set_live_step(self.CALL, 2)
        self.assertEqual(moves_drawn(widget), before + 2)

        # The last step is the whole line, which is what a line-by-line
        # playback shows for it.
        widget.set_live_step(self.CALL, total)
        self.assertEqual(moves_drawn(widget), before + total)
        widget.set_live_max_line(self.CALL)
        self.assertEqual(moves_drawn(widget), before + total)

    def test_step_end_is_where_the_move_ends(self):
        widget = self.plotter()
        total = widget.steps_in_line(self.CALL)

        self.assertEqual(widget.step_end(1, 1), (52.0, 2.0))
        # A cycle finishes where it started: at X52, Z0 after the G01.
        self.assertEqual(widget.step_end(self.CALL, total), (52.0, 0.0))
        self.assertIsNone(widget.step_end(self.CALL, 0))
        self.assertIsNone(widget.step_end(self.CALL, total + 1))

    def test_the_finishing_cycle_plays_back_move_by_move_too(self):
        widget = self.plotter(code=self.FINISHED)
        call = self.FINISH_CALL

        # Onto the contour, three cuts along it, and back to the start.
        self.assertEqual(widget.steps_in_line(call), 5)
        self.assertEqual(widget.step_end(call, 1), (20.0, 0.0))
        self.assertEqual(widget.step_end(call, 5), (52.0, 0.0))

        widget.set_live_max_line(call - 1)
        before = len(widget.ax.lines)
        widget.set_live_step(call, 2)
        self.assertEqual(len(widget.ax.lines), before + 2)
        widget.set_live_step(call, 5)
        self.assertEqual(len(widget.ax.lines), before + 5)

    def test_the_finishing_run_is_drawn_in_its_own_colour_over_the_roughing(self):
        # It lies a fraction of a millimetre from the roughed contour, so in the
        # roughing's green it would add nothing to the picture.
        widget = self.plotter(code=self.FINISHED)

        # So many moves are drawn in bundles, one for each colour.
        bundles = {to_hex(b.get_edgecolor()[0]).upper(): b for b in widget._scene['made']}
        run, roughing = bundles[PATH_COLOURS['finish']], bundles[PATH_COLOURS['cut']]

        self.assertEqual(len(run.get_paths()), 3)
        self.assertGreater(run.get_zorder(), roughing.get_zorder())

    def test_the_finishing_run_appears_with_its_moves(self):
        widget = self.plotter(code=self.FINISHED)
        call = self.FINISH_CALL

        def finishing():
            return [ln for ln in widget.ax.lines
                    if ln.get_color() == PATH_COLOURS['finish'] and len(ln.get_xdata()) == 2]

        widget.set_live_step(call, 1)       # only the rapid onto the contour
        self.assertEqual(finishing(), [])
        widget.set_live_step(call, 2)       # the first cut
        self.assertEqual(len(finishing()), 1)
        widget.set_live_step(call, 5)
        self.assertEqual(len(finishing()), 3)

    def test_the_threading_cycle_plays_back_pass_by_pass_too(self):
        # No allowance and a first cut of the whole height: one roughing pass
        # and one finishing pass, four moves each.
        widget = self.plotter(code="G00 X24. Z2.\nG76 P010060 Q100 R0.\n"
                                   "G76 X17.4 Z-30. P1300 Q1300 F2.")
        call = 3

        self.assertEqual(widget.steps_in_line(call), 8)
        self.assertEqual(widget.step_end(call, 1), (17.4, 2.0))     # fed in
        self.assertEqual(widget.step_end(call, 2), (17.4, -30.0))   # cut
        self.assertEqual(widget.step_end(call, 8), (24.0, 2.0))     # back at the start

        widget.set_live_max_line(call - 1)
        before = len(widget.ax.lines)
        widget.set_live_step(call, 2)
        self.assertEqual(len(widget.ax.lines), before + 2)
        widget.set_live_step(call, 8)
        self.assertEqual(len(widget.ax.lines), before + 8)

    # Every pass of a thread is a straight line along Z, which in the colour of
    # a cut reads as turning, so the passes have a colour of their own.
    G76_THREAD = "G00 X24. Z2.\nG76 P010060 Q100 R0.\nG76 X17.4 Z-30. P1300 Q1300 F2."
    G92_THREAD = "G00 X22. Z2.\nG92 X19.4 Z-20. F1.5\nX19.1"

    @staticmethod
    def lines_in(widget, colour):
        """The two-point lines of one colour; markers and crosses are single points."""
        return [ln for ln in widget.ax.lines
                if ln.get_color() == colour and len(ln.get_xdata()) == 2]

    def test_g76_passes_are_drawn_in_their_own_colour_and_not_as_cuts(self):
        widget = self.plotter(code=self.G76_THREAD)

        # One roughing and one finishing pass: two cutting legs.
        self.assertEqual(len(self.lines_in(widget, PATH_COLOURS['thread'])), 2)
        self.assertEqual(self.lines_in(widget, PATH_COLOURS['cut']), [])

    def test_g92_passes_get_the_same_colour(self):
        widget = self.plotter(code=self.G92_THREAD)

        self.assertEqual(len(self.lines_in(widget, PATH_COLOURS['thread'])), 2)
        self.assertEqual(self.lines_in(widget, PATH_COLOURS['cut']), [])

    def test_a_thread_pass_appears_with_its_cut_and_not_with_its_feed_in(self):
        widget = self.plotter(code=self.G76_THREAD)
        call = 3
        widget.set_live_max_line(call - 1)

        def passes():
            return len(self.lines_in(widget, PATH_COLOURS['thread']))

        widget.set_live_step(call, 1)      # feed in: a rapid
        self.assertEqual(passes(), 0)
        widget.set_live_step(call, 2)      # the cut of the first pass
        self.assertEqual(passes(), 1)
        widget.set_live_step(call, 5)      # the second pass's feed in
        self.assertEqual(passes(), 1)
        widget.set_live_step(call, 6)      # its cut
        self.assertEqual(passes(), 2)

    def test_a_thread_pass_is_drawn_above_an_ordinary_cut_and_below_a_finishing_run(self):
        widget = self.plotter(code=self.G76_THREAD)

        thread = self.lines_in(widget, PATH_COLOURS['thread'])[0].get_zorder()

        self.assertGreater(thread, 2)       # a cut
        self.assertLess(thread, 2.5)        # a finishing run

    def test_the_finishing_cycle_adds_no_lines_to_skip(self):
        # The contour blocks were stepped past by the G71 above it, and only
        # by that.
        self.assertEqual(self.plotter(code=self.FINISHED).skipped_lines(),
                         frozenset({5, 6, 7, 8}))

    def test_the_contour_blocks_are_the_lines_a_playback_goes_past(self):
        self.assertEqual(self.plotter().skipped_lines(), frozenset({5, 6, 7, 8}))

    def test_the_cursor_ring_follows_the_move_being_drawn(self):
        widget = self.plotter()
        widget.highlight_line(self.CALL)

        widget.set_live_step(self.CALL, 3)

        x, z = widget.step_end(self.CALL, 3)
        ring = widget.highlight_artist
        self.assertEqual((ring.get_xdata()[0], ring.get_ydata()[0]), (z, x))

    def test_a_collision_appears_with_its_move_not_with_the_line(self):
        # The chuck at Z-20 is crossed by the later passes, not by the first.
        widget = self.plotter(chuck_z=-20.0)
        total = widget.steps_in_line(self.CALL)

        def red():
            return [ln for ln in widget.ax.lines if ln.get_color() == PATH_COLOURS['collision']]

        widget.set_live_step(self.CALL, 1)
        self.assertEqual(red(), [])
        widget.set_live_step(self.CALL, total)
        self.assertTrue(red())

    def test_a_step_keeps_the_lines_already_drawn(self):
        # The scene is changed, not drawn again: the moves made stay the same
        # artists, and a step adds the line of the one it reached.
        widget = self.plotter()
        widget.set_live_step(self.CALL, 2)
        before = set(map(id, widget.ax.lines))

        widget.set_live_step(self.CALL, 3)

        after = set(map(id, widget.ax.lines))
        self.assertTrue(before < after)
        self.assertEqual(len(after - before), 1)

    @staticmethod
    def picture(widget):
        """What is drawn, as plain values: the lines, the faint moves, the arcs."""
        drawn = sorted((ln.get_color(), tuple(ln.get_xdata()), tuple(ln.get_ydata()))
                       for ln in widget.ax.lines if len(ln.get_xdata()) == 2)
        ahead = sorted(len(c.get_segments()) for c in widget.ax.collections
                       if c.get_alpha() == GHOST_ALPHA)
        arcs = len([p for p in widget.ax.patches if p.get_gid() == 'arc'])
        return drawn, ahead, arcs

    def test_stepping_there_draws_what_a_fresh_picture_would(self):
        widget = self.plotter(code=self.FINISHED)
        total = widget.steps_in_line(self.CALL)
        for step in range(1, total + 1):
            widget.set_live_step(self.CALL, step)
        widget.set_live_step(self.FINISH_CALL, 3)
        widget.set_live_step(self.CALL, 3)            # and back again

        fresh = self.plotter(code=self.FINISHED)
        fresh.set_live_step(self.CALL, 3)

        self.assertEqual(self.picture(widget), self.picture(fresh))

    def test_a_gliding_move_counts_as_made_when_it_arrives(self):
        widget = self.plotter()
        widget.set_live_step(self.CALL, 1)
        before = len(widget.ax.lines)

        widget.set_live_step(self.CALL, 2, glide_ms=60)
        self.assertEqual(len(widget.ax.lines), before)       # on its way

        QTest.qWait(400)
        self.assertEqual(len(widget.ax.lines), before + 1)   # arrived
        x, z = widget.step_end(self.CALL, 2)
        yellow = [c for c in widget.ax.collections
                  if to_hex(c.get_edgecolor()[0]) == COLORS['FANUC_YELLOW'].lower()]
        self.assertIn((z, x), {tuple(round(v, 6) for v in segment[-1])
                               for c in yellow for segment in c.get_segments()})

    def test_the_tool_glides_along_the_move(self):
        widget = self.plotter()
        widget.set_live_step(self.CALL, 1)
        widget.highlight_line(self.CALL)
        start = widget.step_end(self.CALL, 1)
        end = widget.step_end(self.CALL, 2)

        widget.set_live_step(self.CALL, 2, glide_ms=10_000)
        widget._place_glide(0.5)
        widget._update_motion()

        ring = widget.highlight_artist
        z, x = ring.get_xdata()[0], ring.get_ydata()[0]
        self.assertAlmostEqual(z, (start[1] + end[1]) / 2)
        self.assertAlmostEqual(x, (start[0] + end[0]) / 2)

    def test_seeking_to_the_glide_target_lands_immediately(self):
        widget = self.plotter()
        widget.set_live_max_line(1)
        widget.set_live_max_line(2, glide_ms=10_000)
        widget.set_live_max_line(2)
        self.assertEqual(widget._moves_reached(), 2)
        widget.set_live_step(self.CALL, 1, glide_ms=10_000)
        widget.set_live_step(self.CALL, 1)
        self.assertEqual(widget._tool_point(), widget.step_end(self.CALL, 1))
        self.assertFalse(widget._glide_timer.isActive())

    def test_the_next_step_lands_a_move_still_gliding(self):
        widget = self.plotter()
        widget.set_live_step(self.CALL, 1)
        before = len(widget.ax.lines)

        widget.set_live_step(self.CALL, 2, glide_ms=10_000)
        widget.set_live_step(self.CALL, 3)

        self.assertEqual(len(widget.ax.lines), before + 2)

    def test_going_back_does_not_glide(self):
        widget = self.plotter()
        widget.set_live_step(self.CALL, 5)

        widget.set_live_step(self.CALL, 2, glide_ms=10_000)

        self.assertIsNone(widget._glide)

    @staticmethod
    def faint(widget):
        return [c for c in widget.ax.collections if c.get_alpha() == GHOST_ALPHA]

    def test_the_moves_ahead_of_the_playback_are_drawn_faint(self):
        widget = self.plotter()

        widget.set_live_max_line(1)

        # Every move after line 1's, as one segment each: the cycle has no arcs.
        ahead = sum(len(c.get_segments()) for c in self.faint(widget))
        self.assertEqual(ahead, len(widget.toolpath.moves) - widget.steps_in_line(1))

    def test_outside_a_playback_nothing_is_faint(self):
        self.assertEqual(self.faint(self.plotter()), [])

    def test_the_move_just_made_is_drawn_in_fanuc_yellow(self):
        widget = self.plotter()

        widget.set_live_step(self.CALL, 2)

        yellow = [c for c in widget.ax.collections
                  if to_hex(c.get_edgecolor()[0]) == COLORS['FANUC_YELLOW'].lower()]
        self.assertTrue(yellow)
        x, z = widget.step_end(self.CALL, 2)
        ends = {tuple(round(v, 6) for v in segment[-1])
                for c in yellow for segment in c.get_segments()}
        self.assertEqual(ends, {(z, x)})
