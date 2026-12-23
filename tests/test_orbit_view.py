"""Geometry and playback regression checks for the optional orbit view."""

import unittest
from unittest.mock import patch

import numpy as np
from PyQt6.QtWidgets import QApplication

from vibe_cnc.gcode_plotter import GCodePlotterWidget
from vibe_cnc.lathe_gl import edges, Renderer

CODE = "(STOCK D40 L60)\nT0101\nG00 X30. Z2.\nG01 Z-20. F0.2\nG00 X52."


class MeshTests(unittest.TestCase):
    def test_bore_and_separate_pieces(self):
        parts = [
            [(-60, 40), (-30, 40), (-30, 10), (-60, 10)],
            [(-25, 20), (0, 20), (0, 0), (-25, 0)],
        ]
        self.assertEqual(
            edges(parts),
            [
                (-60, 20, -30, 20),
                (-30, 20, -30, 5),
                (-30, 5, -60, 5),
                (-60, 5, -60, 20),
                (-25, 10, 0, 10),
                (0, 10, 0, 0),
                (-25, 0, -25, 10),
            ],
        )


class OrbitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.p = GCodePlotterWidget({"FANUC_YELLOW": "#ffce17"})
        self.addCleanup(self.p.close)
        self.addCleanup(self.p.shutdown)
        self.p.update_plot_immediate(CODE)
        self.p.mode_button.click()
        self.view = self.p.orbit
        self.view.resize(420, 260)

    def test_camera_and_return(self):
        self.view.reset(128, 97)
        m = self.view.basis()
        np.testing.assert_allclose(m @ m.T, np.eye(3), atol=1e-6)
        self.p.set_live_max_line(4)
        self.p.mode_button.click()
        self.assertFalse(self.p.canvas.isHidden())
        self.assertEqual(self.p._tool_point(), (30.0, -20.0))

    def test_no_gl(self):
        with patch("vibe_cnc.orbit_view.Renderer", side_effect=RuntimeError("No GL")):
            self.view.grab()
        self.assertIn("No GL", self.view.error)
        self.p.mode_button.click()
        self.assertFalse(self.p.canvas.isHidden())

    def test_render_and_rewind(self):
        try:
            self.view.renderer = Renderer()
        except Exception as exc:
            self.skipTest(f"No OpenGL context: {exc}")

        def image():
            frame = self.view.grab().toImage()
            self.assertFalse(self.view.error, self.view.error)
            return frame

        self.p.set_live_max_line(0)
        first = image()
        self.p.set_live_max_line(4)
        self.assertNotEqual(first, image())
        self.p.set_live_max_line(0)
        self.assertEqual(first, image())
        self.p.path_button.click()
        self.assertNotEqual(first, image())
        self.p.update_plot_immediate("G00 X20. Z0.\nG01 Z-10.")
        image()
        self.assertFalse(self.view.renderer.groups["stock"][1])
        self.assertTrue(self.view.renderer.groups["path"][1])
