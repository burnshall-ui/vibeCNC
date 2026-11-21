"""Arc direction against real matplotlib (VC-02).

tests/test_arc_geometry.py models matplotlib's rule as (theta2 - theta1) % 360
so it can run on a bare interpreter. This file checks that the model matches
what matplotlib actually draws, by measuring the patch it produces. It needs
matplotlib and therefore runs in the GUI-backed CI job.
"""
import math
import unittest

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.patches as patches
except ImportError:  # pragma: no cover - covered by the GUI-free suite instead
    patches = None

from vibe_cnc.arc_geometry import arc_sweep, arc_thetas
from vibe_cnc.ir import Arc


def drawn_span(theta1, theta2):
    """Degrees actually swept by the patch, measured from its own vertices."""
    path = patches.Arc((0, 0), 2, 2, angle=0, theta1=theta1, theta2=theta2).get_path()
    angles = [math.degrees(math.atan2(y, x)) % 360 for x, y in path.vertices]
    return sum((b - a) % 360 for a, b in zip(angles, angles[1:]))


@unittest.skipIf(patches is None, "matplotlib not installed")
class ArcRenderingTests(unittest.TestCase):
    @staticmethod
    def quarter(cw):
        return Arc(1, start=(30.0, 0.0), end=(40.0, -5.0), centre=(30.0, -5.0), radius=5.0,
                   clockwise=cw)

    CIRCLE = Arc(1, start=(50.0, -10.0), end=(50.0, -10.0), centre=(50.0, -20.0),
                 radius=10.0, clockwise=True)

    def test_g03_quarter_circle_is_drawn_as_a_quarter_circle(self):
        # Start due right of the centre, end due above it: a quarter turn
        # counter-clockwise in the picture the control draws.
        theta1, theta2 = arc_thetas(self.quarter(cw=False))

        self.assertAlmostEqual(drawn_span(theta1, theta2), 90.0, delta=0.5)

    def test_g02_over_the_same_endpoints_is_drawn_as_the_rest_of_the_circle(self):
        theta1, theta2 = arc_thetas(self.quarter(cw=True))

        self.assertAlmostEqual(drawn_span(theta1, theta2), 270.0, delta=0.5)

    def test_a_full_circle_is_drawn_as_a_full_circle(self):
        theta1, theta2 = arc_thetas(self.CIRCLE)

        self.assertAlmostEqual(drawn_span(theta1, theta2), 360.0, delta=0.5)

    def test_arc_sweep_matches_what_matplotlib_draws(self):
        for name, arc in (("quarter cw", self.quarter(cw=True)),
                          ("quarter ccw", self.quarter(cw=False)),
                          ("full circle", self.CIRCLE)):
            theta1, theta2 = arc_thetas(arc)
            with self.subTest(arc=name):
                self.assertAlmostEqual(drawn_span(theta1, theta2),
                                       arc_sweep(arc), delta=0.5)
