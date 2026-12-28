"""Chamfers and roundings written as words of a G01 block (fanuc_corners.py).

The expected points are worked out by hand from the drawings the words stand
for, not recorded from a run.
"""
import math
import unittest
from types import SimpleNamespace

from vibe_cnc.diagnostics import is_lint_clean
from vibe_cnc.fanuc_export import prepare_camotics
from vibe_cnc.gcode_parser import GCodeParser
from vibe_cnc.ir import Arc
from vibe_cnc.lint_engine import LintEngine
from vibe_cnc.stock_model import StockPlayback

START = "G00 X20. Z2.\n"


def analyze(source, **kwargs):
    return GCodeParser(tools=kwargs.pop("tools", {}), **kwargs).analyze(source)


def shape(source, **kwargs):
    """Every move after the first: (kind, end X, end Z), rounded."""
    moves = analyze(source, **kwargs).toolpath.moves[1:]
    return [("arc" if isinstance(m, Arc) else m.purpose, round(m.end[0], 4), round(m.end[1], 4))
            for m in moves]


def codes(source):
    return [(w["line"], w["code"]) for w in analyze(source).warnings]


class CornerShapeTests(unittest.TestCase):
    def assertJoined(self, moves):
        for a, b in zip(moves, moves[1:]):
            self.assertAlmostEqual(math.dist(a.end, b.start), 0.0, delta=1e-9)

    def test_the_example_of_the_manual(self):
        # B-64604EN-1/01, 4.6: R6 into a face at Z270, then a 3 mm chamfer
        # onto the diameter 860. Radii count twice along X.
        for rounding, chamfer in (("R6.0", "K-3.0"), (",R6.0", ",C3.0")):
            with self.subTest(rounding):
                source = f"G18\nG00 X268.0 Z530.0\nG01 Z270.0 {rounding}\nX860.0 {chamfer}\nZ0"
                a = analyze(source)
                self.assertEqual((a.warnings, a.limit), ((), None))
                self.assertEqual(shape(source), [
                    ("cut", 268, 276), ("arc", 280, 270), ("cut", 854, 270), ("cut", 860, 267),
                    ("cut", 860, 0)])
                arc = a.toolpath.moves[2]
                self.assertEqual((arc.centre, arc.radius, arc.clockwise), ((280.0, 276.0), 6.0, True))
                self.assertJoined(a.toolpath.moves)

    def test_every_direction_of_a_rounding_is_tangent_to_both_moves(self):
        for dx, dz in ((1, 1), (1, -1), (-1, 1), (-1, -1)):
            for source in (f"G01 X{100 + 20 * dx}. ,R3.\nZ{20 * dz}.", f"G01 Z{20 * dz}. ,R3.\nX{100 + 20 * dx}."):
                with self.subTest(source):
                    a = analyze("G00 X100. Z0.\n" + source)
                    _rapid, before, arc, after = a.toolpath.moves
                    self.assertIsInstance(arc, Arc)
                    self.assertJoined(a.toolpath.moves)
                    self.assertEqual(after.end, (100.0 + 20 * dx, 20.0 * dz))
                    for move, point in ((before, arc.start), (after, arc.end)):
                        radius = ((point[0] - arc.centre[0]) / 2, point[1] - arc.centre[1])
                        self.assertAlmostEqual(math.hypot(*radius), 3.0, delta=1e-9)
                        way = ((move.end[0] - move.start[0]) / 2, move.end[1] - move.start[1])
                        self.assertAlmostEqual(radius[0] * way[0] + radius[1] * way[1], 0.0, delta=1e-9)
                    # A quarter turn, not the three quarters left over.
                    from vibe_cnc.arc_geometry import arc_sweep
                    self.assertAlmostEqual(arc_sweep(arc), 90.0, delta=1e-6)

    def test_increments_count_from_the_corner_not_from_the_end_of_the_arc(self):
        self.assertEqual(shape(START + "G01 Z-10. ,R2.\nU10. ,C1.\nW-5."),
                         [("cut", 20, -8), ("arc", 24, -10), ("cut", 28, -10), ("cut", 30, -11),
                          ("cut", 30, -15)])

    def test_a_corner_on_a_taper(self):
        # 45 degrees down onto the diameter: the turn is 45 degrees, so the
        # rounding takes 3 * tan(22.5) = 1.2426 mm of either move.
        source = "G00 X20. Z0.\nG01 X40. Z-10. ,R3.\nZ-30."
        self.assertEqual(shape(source), [("cut", 38.2426, -9.1213), ("arc", 40, -11.2426), ("cut", 40, -30)])
        self.assertAlmostEqual(analyze(source).toolpath.moves[2].centre[0], 34.0, delta=1e-9)
        # A chamfer takes its size off either move, whatever the angle.
        self.assertEqual(shape("G00 X20. Z0.\nG01 X40. Z-10. ,C2.\nZ-30.")[:2],
                         [("cut", 37.1716, -8.5858), ("cut", 40, -12)])

    def test_a_corner_that_uses_up_the_whole_move(self):
        self.assertEqual(shape("G00 X20. Z0.\nG01 X24. ,C2.\nZ-2."), [("cut", 24, -2)])
        self.assertEqual(codes("G00 X20. Z0.\nG01 X24. ,C2.\nZ-2."), [])

    def test_a_rapid_may_follow_the_comma_form(self):
        self.assertEqual(shape(START + "G01 Z-10. ,C1.\nG00 X60."),
                         [("cut", 20, -9), ("cut", 22, -10), ("rapid", 60, -10)])

    def test_blocks_that_move_nothing_may_stand_between(self):
        for between in ("(NOTE)", "", "M08", "G04 X1.", "G97 S500", "F0.1"):
            with self.subTest(between):
                self.assertEqual(shape(START + f"G01 Z-10. ,C1.\n{between}\nX40."),
                                 [("cut", 20, -9), ("cut", 22, -10), ("cut", 40, -10)])

    def test_lines_that_run_on_straight_have_no_corner(self):
        # Ignored by the control within one degree (4.8, note 8).
        for following in ("Z-20.", "X20.2 Z-20."):
            with self.subTest(following):
                source = START + f"G01 Z-10. ,R2.\n{following}"
                self.assertEqual(shape(source)[0], ("cut", 20, -10))
                self.assertEqual(codes(source), [])
        self.assertEqual(shape(START + "G01 Z-10. ,C0\nX40.")[0], ("cut", 20, -10))


class CornerRuleTests(unittest.TestCase):
    def test_what_the_control_refuses_is_reported_and_no_corner_drawn(self):
        for code, rule in (
                ("Z-10. ,R2.\nG03 X30. Z-15. R5.", "CORNER_NO_MOVE"),
                ("Z-10. ,R2.\nT0202\nX40.", "CORNER_NO_MOVE"),
                ("Z-10. ,R2.\nM30\nX40.", "CORNER_NO_MOVE"),
                ("Z-10. ,R2.", "CORNER_NO_MOVE"),
                ("Z-10. R2.\nG00 X40.", "CORNER_NO_MOVE"),
                ("Z-1. ,R4.\nX40.", "CORNER_TOO_LARGE"),
                ("Z-10. ,R4.\nX22.", "CORNER_TOO_LARGE"),
                ("Z2. ,R4.\nX40.", "CORNER_TOO_LARGE"),
                ("Z-10. ,R-2.\nX40.", "CORNER_SIGN"),
                ("Z-10. I-2.\nX40.", "CORNER_SIGN"),
                ("Z-10. R-2.\nX40.", "CORNER_SIGN"),
                ("Z-10. K2.\nX40.", "CORNER_AXIS"),
                ("X40. Z-10. K-2.\nZ-20.", "CORNER_AXIS"),
                ("X40. Z-10. R-2.\nZ-20.", "CORNER_AXIS"),
                ("Z-10. I2. R2.\nX40.", "CORNER_WORDS"),
                ("Z-10. ,C2. ,R2.\nX40.", "CORNER_WORDS")):
            with self.subTest(code):
                a = analyze(START + "G01 " + code)
                found = [(w["line"], w["code"]) for w in a.warnings if w["code"] != "CODE_AFTER_END"]
                self.assertEqual(found, [(2, rule)])
                self.assertLessEqual(len([m for m in a.toolpath.moves if m.line == 2]), 1)

    def test_a_refused_corner_leaves_the_programmed_path(self):
        self.assertEqual(shape(START + "G01 Z-10. ,R-2.\nX40."), [("cut", 20, -10), ("cut", 40, -10)])

    def test_two_corners_must_share_the_move_between_them(self):
        source = "G00 X20. Z0.\nG01 X40. ,C2.\nZ-5. ,R{}.\nX60."
        self.assertEqual(codes(source.format(3)), [])
        self.assertEqual(codes(source.format(4)), [(3, "CORNER_TOO_LARGE")])

    def test_the_sign_of_the_plain_words_follows_the_next_move(self):
        for code in ("Z-10. R2.\nX40.", "Z-10. R-2.\nX4.", "X40. R-2.\nZ-10.", "X40. K2.\nZ20.",
                     "Z-10. I2.\nX40.", "X40. K-2.\nZ-10."):
            with self.subTest(code):
                self.assertEqual(codes(START + "G01 " + code), [])
                self.assertEqual(len(analyze(START + "G01 " + code).toolpath.moves), 4)

    def test_a_plain_r_that_needs_a_parameter_is_drawn_with_a_warning(self):
        for code in ("X40. R2.\nZ-10.", "X40. Z-5. R2.\nZ-20."):
            with self.subTest(code):
                a = analyze(START + "G01 " + code)
                self.assertEqual([w["code"] for w in a.warnings], ["BARE_CORNER_WORD"])
                self.assertIsInstance(a.toolpath.moves[2], Arc)

    def test_severities(self):
        engine = LintEngine(SimpleNamespace(data={"policies": {}}))
        head = "G97 S500 M03\n" + START + "G01 F0.2 "
        self.assertTrue(is_lint_clean(engine.run_all(head + "Z-10. ,R2.\nX40. ,C1.\nZ-20.", snippet=True)))
        for code, severity in (("X40. R2.\nZ-10.", "WARNING"), ("X40. ,R-2.\nZ-10.", "ERROR")):
            self.assertEqual([d.severity for d in engine.run_all(head + code, snippet=True)], [severity])

    def test_the_simulation_stops_before_a_corner_whose_next_move_it_cannot_follow(self):
        a = analyze(START + "G01 Z-10. ,R2.\nX#100\nM30")
        self.assertEqual((a.limit.line, a.limit.stop_before, a.limit.word), (3, 2, "#100"))
        self.assertEqual(len(a.toolpath.moves), 1)

    def test_camotics_is_not_sent_what_it_would_read_past(self):
        for code in ("G01 Z-10. ,R2.\nX40.", "G01 X30.\nZ-10. R2.\nX40."):
            with self.assertRaisesRegex(ValueError, r"Line \d: CAMotics .*R2\."):
                prepare_camotics(code)
        for code in ("G02 X30. Z-5. R5.", "G01 X30.\nG90 X20. Z-5. R1.", "G00 X30."):
            self.assertEqual(prepare_camotics(code).text, code)


class CornersElsewhereTests(unittest.TestCase):
    CONTOUR = "N10 G00 X20.\nG01 Z-10. ,R2.\nX40. ,C1.\nZ-30.\nN20 X60."

    def test_a_finishing_cycle_follows_the_corners(self):
        source = f"G00 X62. Z2.\nG71 U3. R0.5\nG71 P10 Q20 U0 W0\n{self.CONTOUR}\nG70 P10 Q20"
        a = analyze(source)
        self.assertEqual((a.warnings, a.limit), ((), None))
        ends = [tuple(round(v, 4) for v in m.end) for m in a.toolpath.moves if m.purpose == "finish"]
        self.assertEqual((ends[0], ends[-4:]),
                         ((20, -8), [(38, -10), (40, -11), (40, -30), (60, -30)]))
        self.assertIn((24, -10), ends)                      # where the rounding ends
        self.assertNotIn((20, -10), ends)                   # the corner itself is never reached
        self.assertNotIn((40, -10), ends)

    def test_no_roughing_pass_cuts_into_a_corner(self):
        a = analyze(f"G00 X62. Z2.\nG71 U0.5 R0.1\nG71 P10 Q20 U0 W0\n{self.CONTOUR}")
        for move in a.toolpath.moves:
            x, z = move.end
            if move.purpose == "cut" and -10 <= z <= -8 and x < 24:
                self.assertGreaterEqual(4 - math.hypot((x - 24) / 2, z + 8) ** 2, -1e-6)

    def test_a_contour_with_a_refused_corner_is_not_roughed(self):
        # Q in the middle of a corner: the manual forbids it (4.2.8).
        for contour in (self.CONTOUR + " ,C1.", self.CONTOUR.replace(",R2.", ",R20.")):
            with self.subTest(contour):
                a = analyze(f"G00 X62. Z2.\nG71 U3. R0.5\nG71 P10 Q20\n{contour}\nG01 Z-50.")
                self.assertEqual([m.line for m in a.toolpath.moves], [1, 9])
                self.assertTrue(a.warnings[0]["code"].startswith("CORNER_"))

    def test_the_compensated_path_is_joined_along_chamfer_and_rounding(self):
        # Outside chamfer and inside rounding with the nose on the outside:
        # the rounding shrinks by the nose radius.
        tools = {1: {"insert_radius_mm": 0.8, "nose_direction": 2}}
        a = analyze("T0101\nG00 X44. Z2.\nG42 G01 X20. F0.2\nZ-10. ,R2.\nX40. ,C1.\nZ-30.\nG40 X60.",
                    tools=tools)
        path = a.toolpath.compensated
        self.assertEqual(len(path), 6)
        for before, after in zip(path, path[1:]):
            self.assertAlmostEqual(math.dist(before.end, after.start), 0.0, delta=1e-6)
        self.assertAlmostEqual(next(m.radius for m in path if isinstance(m, Arc)), 1.2, delta=1e-9)

    def test_a_rounding_smaller_than_the_nose_is_reported(self):
        tools = {1: {"insert_radius_mm": 0.8, "nose_direction": 2}}
        a = analyze("T0101\nG00 X20. Z2.\nG42 G01 Z0. F0.2\nZ-10. ,R0.5\nX40.", tools=tools)
        self.assertEqual([w["code"] for w in a.warnings], ["ARC_COMP_TOO_TIGHT"])

    def test_the_corner_is_checked_against_the_chuck(self):
        source = "G00 X20. Z2.\nG01 Z-10.4 ,R2.\nX40."
        self.assertEqual([hit.line if hasattr(hit, "line") else hit[2]
                          for hit in analyze(source, chuck_z=-10.0, chuck_diameter=23.0).collisions], [2])
        self.assertEqual(analyze(source, chuck_z=-10.0, chuck_diameter=20.0).collisions, ())

    def test_the_material_shows_the_corner(self):
        tools = {1: {"type": "turn_rough", "insert_radius_mm": 0.8, "nose_direction": 2}}
        a = analyze("(STOCK D40 L30 Z0)\nT0101\nG00 X30. Z1.\nG01 Z-10. ,C2. F0.2\nX44.", tools=tools)
        model = StockPlayback(a.toolpath, tools).at()
        self.assertAlmostEqual(model.at(-5)[1], 30.0, delta=1e-6)
        self.assertAlmostEqual(model.at(-9)[1], 32.0, delta=0.1)     # half way up the chamfer
        self.assertAlmostEqual(model.at(-11)[1], 40.0, delta=1e-6)

    def test_a_tool_called_after_a_corner_is_marked_where_the_tool_stands(self):
        a = analyze(START + "G01 Z-10. ,C1.\nT0202 X40.")
        self.assertEqual(a.toolpath.tool_changes[0].at, (22.0, -10.0))


if __name__ == "__main__":
    unittest.main()
