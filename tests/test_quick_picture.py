"""Bundles, a static layer that is kept, and work in the thread pool: the
picture must not show which way it was made."""
import threading
import unittest
from unittest import mock

import numpy as np
from matplotlib.collections import LineCollection
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from vibe_cnc import gcode_plotter
from vibe_cnc.gcode_plotter import GCodePlotterWidget
from vibe_cnc.ir import ProgramAnalysis

COLORS = {'CRT_GREEN': '#6CFF6C', 'FANUC_YELLOW': '#FFC800', 'CYAN': '#56D6FF',
          'BG_DARK': '#1A1A1A', 'WHITE': '#EDEDED'}
BLANK = "(STOCK D50 L40 Z0)\n"
# Rapids, cuts, arcs both ways, a finishing run, a compensated path, a thread
# and the chuck in the way: more than enough moves for bundles.
PART = (BLANK + "G54\nT0101\nG00 X52. Z2.\nG71 U1. R0.5\nG71 P10 Q20 U0.4 W0.1 F0.2\n"
        "N10 G00 X20.\nG01 Z-8. F0.1\nG02 X28. Z-12. R4.\nG03 X36. Z-16. R4.\nG01 Z-34.\n"
        "N20 X52.\nG42 G01 X50. Z1. F0.2\nG70 P10 Q20\nG40 G00 X60. Z5.\nT0202\nG00 X24. Z2.\n"
        "G76 P010060 Q100 R0.\nG76 X17.4 Z-7. P1300 Q300 F2.\nG00 X60. Z5.\nM30")
CALL = 6        # the line of the G71 that cuts
TOOLS = {1: {"t": 1, "type": "turn_rough", "holder": "PCLNR2525", "name": "CNMG120408",
             "insert_radius_mm": 0.8, "nose_direction": 3},
         2: {"t": 2, "type": "thread_ext", "holder": "SER2525M16", "name": "16ER"}}


def moves_drawn(widget):
    """How many moves are drawn as made, on their own or in a bundle."""
    count = 0
    for key, artists in widget._scene.items():
        for artist in artists if key == 'made' or key[0] == 'move' else ():
            count += len(artist.get_paths()) if isinstance(artist, LineCollection) else 1
    return count


class QuickPictureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def plotter(self, code=None, shown=True):
        widget = GCodePlotterWidget(COLORS, chuck_z=-30.0, chuck_diameter=120.0, tools=TOOLS,
                                    tools_available=True)
        self.addCleanup(widget.deleteLater)
        self.addCleanup(widget.shutdown)
        widget.resize(480, 320)
        if shown:
            widget.show()
        if code is not None:
            widget.set_gcode(code)
        self.app.processEvents()
        return widget

    def pixels(self, widget):
        self.app.processEvents()
        return np.asarray(widget.canvas.buffer_rgba())[..., :3].astype(int)

    def assertSamePicture(self, one, other, tolerance=24):
        a, b = self.pixels(one), self.pixels(other)
        self.assertEqual(a.shape, b.shape)
        self.assertLessEqual(np.abs(a - b).max(), tolerance)

    def until(self, condition):
        for _ in range(500):
            if condition():
                return
            QTest.qWait(10)
        self.fail("it never happened")

    def test_a_bundle_looks_like_the_moves_one_by_one(self):
        bundled = self.plotter(PART)
        self.assertGreater(bundled._bundled, gcode_plotter.SINGLY)
        self.assertGreater(len(bundled._collisions), 3)
        self.assertTrue(bundled.toolpath.compensated)
        self.assertLess(len(bundled.ax.lines), 60)
        self.assertTrue(all(isinstance(artist, LineCollection) for artist in bundled._scene['made']))
        for limit in (10**6, 0):        # each on its own; everything in bundles
            with self.subTest(limit=limit), mock.patch.object(gcode_plotter, "SINGLY", limit):
                other = self.plotter(PART)
                self.assertEqual(other._bundled > 0, limit == 0)
                self.assertSamePicture(bundled, other, 40)
                for step in (50, 3):
                    for widget in (bundled, other):
                        widget.set_live_step(CALL, step)
                    self.assertSamePicture(bundled, other, 40)
                bundled.clear_live_max_line()

    # A ball race roughed to and fro: arcs that end at any angle.
    RACE = ("T0101\nG00 X110. Z-27.7\nG01 X105. F0.35\nG03 Z-8.3 R20.825\nG02 Z-27.7 R14.904\n"
            "G03 Z-8.3 R12.25\nG02 Z-27.7 R10.903\nG03 Z-8.3 R9.7\nG00 X130.")

    def test_slanting_arcs_are_the_same_curve_in_a_bundle_and_on_their_own(self):
        # The bundle goes through points of the arc, a move of its own is a
        # curve. They differed by several millimetres at the ends.
        singly = self.plotter(self.RACE)
        self.assertEqual(singly._bundled, 0)
        with mock.patch.object(gcode_plotter, "SINGLY", 0):
            bundled = self.plotter(self.RACE)
        self.assertGreater(bundled._bundled, 0)
        for widget in (singly, bundled):
            widget._last_xlim, widget._last_ylim = (-32., -4.), (80., 112.)
            widget._apply_view()
            widget.canvas.draw()
        self.assertSamePicture(singly, bundled, 60)

    def test_a_playback_through_the_bundles_shows_every_move_once(self):
        widget = self.plotter(PART, shown=False)
        total = widget.steps_in_line(CALL)
        # The first one only brings the tool into the picture.
        start = widget.playback.indices(CALL).start - 1
        self.assertEqual(widget.toolpath.moves[0].start, widget.toolpath.moves[0].end)
        self.assertGreater(total, 1.5 * gcode_plotter.SINGLY)
        for step in [*range(total + 1), *range(total, 0, -7)]:
            widget.set_live_step(CALL, step)
            self.assertEqual(moves_drawn(widget), start + step)
            self.assertLessEqual(sum(key[0] == 'move' for key in widget._scene), gcode_plotter.SINGLY)

    def test_a_program_drawn_over_the_last_one_looks_like_a_fresh_one(self):
        other = PART.replace("G01 Z-34.", "G01 Z-20.")
        programs = [PART, other, BLANK + "T0101\nG00 X40. Z2.\nG01 Z-5. F0.2", BLANK, PART, "", other,
                    other.replace("D50", "D54"), BLANK + "T0202\nG00 X52. Z2.\nM30"]
        widget = self.plotter(programs[0])
        widget.highlight_line(4)
        for number, code in enumerate(programs[1:], 1):
            with self.subTest(program=number):
                axes_made = widget._static_for
                widget.set_gcode(code)
                fresh = self.plotter(code)
                fresh.highlight_line(4)
                # The frame tolerates a small change, so a fresh one can sit elsewhere.
                fresh.ax.set_position(widget.ax.get_position())
                fresh._last_xlim, fresh._last_ylim = widget._last_xlim, widget._last_ylim
                if code:
                    fresh._apply_view()
                fresh.canvas.draw()
                self.assertSamePicture(widget, fresh)
                if number == 1:
                    self.assertIs(widget._static_for, axes_made, "the axes were drawn again")

    def test_a_tool_changed_in_the_table_is_drawn_as_it_is_now(self):
        widget = self.plotter(PART)
        widget.set_live_step(CALL, 5)
        before = self.pixels(widget)
        widget.set_tools({**TOOLS, 1: {"t": 1, "type": "drill", "d_mm": 12.0}}, available=True)
        widget.set_live_step(CALL, 5)
        self.assertGreater(np.abs(self.pixels(widget) - before).max(), 60)
        self.assertEqual([artist.get_gid() for artist in widget._tools.visible], ['drill'])

    def test_what_is_typed_is_worked_out_in_another_thread_and_drawn_in_this_one(self):
        widget = self.plotter(PART)
        threads, told = [], []
        real = gcode_plotter.PlotData

        def data(analysis):
            threads.append(threading.current_thread() is threading.main_thread())
            return real(analysis)

        widget.caught_up.connect(lambda: told.append(widget.analysis.source))
        with mock.patch.object(gcode_plotter, "PlotData", data):
            for end in ("(A", "(AB", "(ABC)"):
                widget.pending_code = PART + end
                widget.update_plot()
            self.assertTrue(widget.is_behind())
            self.assertEqual(widget.analysis.source, PART)
            self.until(lambda: not widget.is_behind())
        self.assertEqual(threads, [False])
        self.assertEqual(told, [PART + "(ABC)"])
        self.assertIs(widget.analysis, widget.session.current)
        self.assertIs(widget.parser.analysis, widget.analysis)
        self.assertSamePicture(widget, self.plotter(PART))

    def test_typing_that_changes_nothing_is_caught_up_with_too(self):
        widget = self.plotter(PART)
        analysis, told = widget.analysis, []
        widget.caught_up.connect(lambda: told.append(True))
        for widget.pending_code in (PART + " ", PART):
            widget.update_plot()
        self.until(lambda: told)
        self.assertIs(widget.analysis, analysis)

    def test_a_start_or_a_new_tool_table_does_not_wait_and_is_not_overtaken(self):
        widget = self.plotter(BLANK)
        gate, started = threading.Event(), threading.Event()
        self.addCleanup(gate.set)
        real = gcode_plotter.PlotData

        def slow(analysis):
            if threading.current_thread() is not threading.main_thread():
                started.set()
                gate.wait(5)
            return real(analysis)

        with mock.patch.object(gcode_plotter, "PlotData", slow):
            for now in (lambda: widget.set_gcode(PART),
                        lambda: widget.set_tools({1: {"t": 1, "name": "other"}}, available=True)):
                started.clear()
                gate.clear()
                widget.pending_code = PART
                widget.session.current = ProgramAnalysis()      # something is due
                widget.update_plot()
                self.until(started.is_set)
                now()
                shown = widget.analysis
                self.assertEqual(shown.source, PART)
                self.assertFalse(widget.is_behind())
                gate.set()
                self.until(lambda: widget._update._running is None)
                self.assertIs(widget.analysis, shown)
                self.assertIs(widget.session.current, shown)
        self.assertEqual(widget.analysis.tool_items[1]["name"], "other")

    def test_an_error_in_the_thread_is_said_and_leaves_no_old_picture(self):
        widget = self.plotter(PART)
        widget.pending_code = PART + "(A)"
        with mock.patch.object(gcode_plotter, "material_hits",
                               side_effect=[ValueError("half a word"), ()]):
            widget.update_plot()
            self.until(lambda: not widget.is_behind())
        self.assertIn("half a word", widget.limit_label.text())
        self.assertEqual(widget.toolpath.moves, ())
        widget.pending_code = PART + "(AB)"
        widget.update_plot()
        self.until(lambda: not widget.is_behind())
        self.assertTrue(widget.toolpath.moves)


if __name__ == "__main__":
    unittest.main()
