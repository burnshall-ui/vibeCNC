"""Arc direction (VC-02).

matplotlib is not installed for the GUI-free CI job, so arc_sweep models its
normalisation instead of calling it. tests/test_arc_rendering.py pins that
model against the real matplotlib.
"""
import os
import unittest
from dataclasses import replace

from vibe_cnc.arc_geometry import arc_sweep, arc_thetas
from vibe_cnc.gcode_parser import GCodeParser
from vibe_cnc.ir import Arc


def swept(arc):
    """Degrees matplotlib will actually sweep for this arc."""
    return arc_sweep(arc)


def quarter(cw):
    """Quarter circle, centre Ø30/Z-5, from (Ø30, Z0) to (Ø40, Z-5).

    Drawn the way a control draws it — Z across, X up — the start sits due
    right of the centre and the end due above it, so travelling from one to
    the other in a quarter turn is counter-clockwise: G03.
    """
    return Arc(1, start=(30.0, 0.0), end=(40.0, -5.0), centre=(30.0, -5.0), radius=5.0,
               clockwise=cw)


class ArcDirectionTests(unittest.TestCase):
    def test_g03_quarter_circle_stays_a_quarter_circle(self):
        self.assertAlmostEqual(swept(quarter(cw=False)), 90.0, places=9)

    def test_g02_over_the_same_endpoints_is_the_three_quarter_arc(self):
        # Same two points, opposite direction — the rest of the circle.
        self.assertAlmostEqual(swept(quarter(cw=True)), 270.0, places=9)

    def test_g02_quarter_circle_stays_a_quarter_circle(self):
        # The same quarter walked backwards: from above the centre round to
        # its right is clockwise.
        arc = Arc(1, start=(40.0, -5.0), end=(30.0, 0.0), centre=(30.0, -5.0), radius=5.0,
                  clockwise=True)
        self.assertAlmostEqual(swept(arc), 90.0, places=9)

    def test_direction_only_swaps_the_endpoints(self):
        cw = arc_thetas(quarter(cw=True))
        ccw = arc_thetas(quarter(cw=False))
        self.assertEqual(cw, tuple(reversed(ccw)))


class ArcDirectionFromProgramTests(unittest.TestCase):
    """The same check driven through the parser, in real G-code."""

    def test_programmed_quarter_circles_come_out_as_quarter_circles(self):
        toolpath = GCodeParser().parse("\n".join([
            "G00 X30. Z0.",
            "G02 X40. Z-5. R5.",   # fillet at the foot of a shoulder, concave
            "G03 X50. Z-10. R5.",  # rounded corner on the way out, convex
        ]))
        arcs = [move for move in toolpath.moves if isinstance(move, Arc)]

        self.assertEqual(len(arcs), 2)
        for arc in arcs:
            self.assertAlmostEqual(swept(arc), 90.0, places=6)


class NoSecondCopyTests(unittest.TestCase):
    """VC-02 was four copies of the same wrong formula. Keep it at one."""

    SOURCE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "vibe_cnc", "gcode_plotter.py")

    def test_plotter_builds_arcs_in_exactly_one_place(self):
        with open(self.SOURCE, "r", encoding="utf-8") as handle:
            source = handle.read()

        self.assertEqual(source.count("Path.arc("), 1)
        # It bends the angles of an ellipse while drawing, see _draw_arc.
        self.assertNotIn("patches.Arc(", source)
        self.assertNotIn("atan2", source)
        # Two kinds of arc (programmed and compensated), drawn by one call.
        # It was four while the full update and the live redraw each carried
        # their own copy of the drawing code. Counted by its calls, whatever
        # the arc is called there.
        self.assertEqual(source.count("self._draw_arc("), 1)


class FullCircleTests(unittest.TestCase):
    """VC-20: I/K with no X/Z is a full circle, not a zero-length arc."""

    CIRCLE = Arc(1, start=(50.0, -10.0), end=(50.0, -10.0), centre=(50.0, -20.0),
                 radius=10.0, clockwise=True)

    def test_a_full_circle_sweeps_a_whole_turn(self):
        self.assertAlmostEqual(swept(self.CIRCLE), 360.0, places=9)

    def test_direction_does_not_change_a_full_circle(self):
        self.assertEqual(swept(replace(self.CIRCLE, clockwise=False)), swept(self.CIRCLE))

    def test_thetas_span_a_turn_rather_than_repeating_one_angle(self):
        theta1, theta2 = arc_thetas(self.CIRCLE)

        self.assertAlmostEqual(theta2 - theta1, 360.0, places=9)

    def test_an_almost_closed_arc_keeps_its_real_sweep(self):
        # One degree apart, travelled the long way round: 359, not 1. Angles
        # here are the ones arc_thetas works in — measured in (radius, Z) with
        # the radius as the abscissa — where G03 is the direction that walks
        # them backwards, hence cw=False for the long way.
        import math
        cr, cz, radius = 25.0, -50.0, 10.0
        end = (2 * (cr + radius * math.cos(math.radians(91.0))),
               cz + radius * math.sin(math.radians(91.0)))
        arc = Arc(1, start=(2 * cr, cz + radius), end=end, centre=(2 * cr, cz),
                  radius=radius, clockwise=False)

        self.assertAlmostEqual(swept(arc), 359.0, places=6)
