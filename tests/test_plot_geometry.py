"""Hand-computed limits for the turned part and the movements around it."""
import unittest
from dataclasses import replace

from vibe_cnc.arc_geometry import arc_extrema
from vibe_cnc.ir import Arc, Move, Stock, Toolpath
from vibe_cnc.plot_geometry import fit_bounds, fit_limits, stock_profile
from vibe_cnc.stock_model import StockModel


class PlotGeometryTests(unittest.TestCase):
    quarter = Arc(1, (30., 0.), (40., -5.), (30., -5.), 5., False)

    def test_short_arc_excludes_the_rest_of_the_circle(self):
        self.assertEqual(set(arc_extrema(self.quarter)), {(30., 0.), (40., -5.)})

    def test_long_compensated_arc_includes_the_far_side(self):
        arc = replace(self.quarter, clockwise=True, purpose='comp')
        self.assertEqual(fit_bounds(Toolpath(compensated=(arc,)), (), False),
                         (-10., 0., 0., 40.))
        self.assertIn((20., -5.), set(arc_extrema(arc)))

    def test_arc_crossing_zero_degrees_in_radius_space(self):
        arc = Arc(1, (38., -8.), (38., -2.), (30., -5.), 5., True)
        self.assertEqual(set(arc_extrema(arc)), {arc.start, arc.end, (40., -5.)})

    def test_full_circle_from_an_oblique_start(self):
        for cw in (True, False):
            circle = Arc(1, (48., -17.), (48., -17.), (40., -20.), 5., cw)
            points = set(arc_extrema(circle))
            self.assertEqual(points, {circle.start, (50., -20.), (30., -20.),
                                      (40., -15.), (40., -25.)})

    def test_stock_mirror_collisions_and_rapid_fallback(self):
        rapid = Move(1, (10., 0.), (200., 100.), 'rapid')
        path = Toolpath(moves=(rapid,))
        self.assertIsNone(fit_bounds(Toolpath(), (), False))
        self.assertEqual(fit_bounds(path, (), False), (0., 100., 0., 200.))
        path = replace(path, stock=Stock(40., 50., 2.))
        self.assertEqual(fit_bounds(path, (), False), (-48., 2., 0., 40.))
        self.assertEqual(fit_bounds(path, (), True), (-48., 2., -40., 40.))
        hits = (rapid, [(1., -55.), (2., -54.), 3])
        self.assertEqual(fit_bounds(path, hits, False), (-55., 100., 0., 200.))

    def test_small_edits_stay_stable_until_the_cut_leaves_the_view(self):
        old = fit_limits((-100., 0., 0., 40.), None, None)
        self.assertEqual(fit_limits((-101., 0., 0., 40.), *old), old)
        self.assertEqual(fit_limits((0., 100., 0., 40.), *old)[0], (-10., 110.))
        self.assertEqual(fit_limits((-10., 0., 0., 40.), *old)[0], (-15., 5.))


class StockProfileTests(unittest.TestCase):
    def test_bore_and_shoulder_use_diameters_on_both_sides_of_the_axis(self):
        model = StockModel(Stock(40., 0.04, 0.))
        model.outer[:] = [20., 15.]
        model.inner[:] = [4., 4.]
        profile = stock_profile(model)
        self.assertIn(((-0.04, 8.), (0., 8.)), profile.section)
        self.assertEqual(profile.hidden, [((-0.04, -8.), (0., -8.))])
        self.assertIn(((-0.02, 0.), (-0.02, -40.)), profile.view)
        self.assertIn((0., 30.), profile.outlines[0])

    def test_removed_slice_separates_pieces(self):
        model = StockModel(Stock(40., 0.06, 0.))
        model.outer[1] = 0.
        profile = stock_profile(model)
        self.assertEqual(len(profile.outlines), 2)
        self.assertEqual(profile.hidden, [])
