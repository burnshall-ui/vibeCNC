"""Depth of cut, feed and cutting speed against the limits of the tool table.

Depths, speeds and feeds are worked out by hand from the programs.
"""
import math
import random
import unittest

from vibe_cnc.diagnostics import WARNING
from vibe_cnc.gcode_parser import GCodeParser
from vibe_cnc.lint_cutting import cutting_findings
from vibe_cnc.material_check import material_cuts
from vibe_cnc.tool_data import cutting_limit

TOOLS = {
    1: {"t": 1, "name": "CNMG120408", "type": "turn_rough", "holder": "PCLNR2525",
        "insert_radius_mm": 0.8, "nose_direction": 2,
        "limits": {"vc_max": 180, "ap_max": 2.0, "f_max": 0.35}},
    2: {"t": 2, "name": "DCMT11T304", "type": "turn_finish", "holder": "SDJCR2020",
        "insert_radius_mm": 0.4, "nose_direction": 2,
        "limits": {"vc_max": 220, "ap_max": 0.8, "f_max": 0.15}},
    3: {"t": 3, "name": "No limits", "type": "turn_rough", "holder": "PCLNR2525", "nose_direction": 2},
    7: {"t": 7, "name": "Groove", "type": "groove", "width_mm": 3.0,
        "limits": {"vc_max": 120, "ap_max": 0.6, "f_max": 0.2}},
    8: {"t": 8, "name": "Drill 20", "type": "drill", "d_mm": 20.0,
        "limits": {"vc_max": 100, "ap_max": 20.0, "f_max": 0.3}},
    9: {"t": 9, "name": "CCMT060204", "type": "boring", "holder": "A12M-SCLCR06",
        "insert_radius_mm": 0.4, "nose_direction": 3,
        "limits": {"vc_max": 200, "ap_max": 2.0, "f_max": 0.15}},
    12: {"t": 12, "name": "Thread", "type": "thread_ext", "holder": "SER2525M16",
         "limits": {"vc_max": 140, "ap_max": 0.4, "f_max": 3.0}},
    30: {"t": 30, "name": "Thread Former M10x1", "type": "thread_form",
         "limits": {"vc_max": 25, "ap_max": 0.0, "f_max": 0.0}},
}
BLANK = "(STOCK D60 L60 Z0)\n"


def run(body, blank=BLANK):
    return GCodeParser(tools=TOOLS).analyze(blank + body)


def found(body, blank=BLANK):
    """(line without the blank's, rule, token) of everything found."""
    ahead = blank.count("\n")
    return [(d.line - ahead, d.rule, d.token) for d in cutting_findings(run(body, blank))]


def depths(body, blank=BLANK):
    ahead = blank.count("\n")
    return {cut.line - ahead: cut.depth for cut in material_cuts(run(body, blank))}


class DepthTests(unittest.TestCase):
    RULE = "DEPTH_LIMIT"

    def test_the_limit_is_a_diameter(self):
        turn = "T0101\nG97 S500 M03\nG00 X{}. Z2.\nG01 Z-20. F0.2"
        # Ø60 to Ø58 is 1 mm per side, which is what ap_max 2 allows.
        self.assertEqual(found(turn.format(58)), [])
        self.assertEqual(found(turn.format(57)), [(4, self.RULE, None)])
        (finding,) = cutting_findings(run(turn.format(57)))
        self.assertIn("1.5 mm deep per side, 3 mm in diameter", finding.message)
        self.assertIn("T01 allows 2 mm in diameter", finding.message)
        self.assertEqual(finding.severity, WARNING)

    def test_a_cut_is_as_deep_as_what_the_cuts_before_left(self):
        body = ("T0101\nG00 X58. Z2.\nG01 Z-20. F0.2\nG00 X62.\nZ2.\nX56.\nG01 Z-30. F0.2\n"
                "G00 X62.\nZ2.\nX54.\nG01 Z-10. F0.2")
        measured = depths(body)
        self.assertAlmostEqual(measured[3], 1.0)
        # Z-20 to Z-30 was never at Ø58: from Ø60 to Ø56.
        self.assertAlmostEqual(measured[7], 2.0)
        self.assertAlmostEqual(measured[11], 1.0)
        self.assertEqual(found(body), [(7, self.RULE, None)])

    def test_a_boring_bar_in_a_hole_that_is_too_small(self):
        # Ø20 drilled, then the bar goes in at Ø31: 5.5 mm per side.
        body = "T0801\nG00 X0. Z5.\nG01 Z-40. F0.2\nG00 Z5.\nT0901\nG00 X{}. Z2.\nG01 Z-20. F0.1"
        self.assertAlmostEqual(depths(body.format(22))[7], 1.0)
        self.assertEqual(found(body.format(22)), [])
        self.assertAlmostEqual(depths(body.format(31))[7], 5.5)
        self.assertEqual(found(body.format(31)), [(7, self.RULE, None)])

    def test_facing_is_measured_along_z(self):
        face = "T0101\nG00 X64. Z{}\nG01 X-1.6 F0.2"
        blank = "(STOCK D60 L60 Z3)\n"
        self.assertEqual(found(face.format("2."), blank), [])
        self.assertAlmostEqual(depths(face.format("1."), blank)[3], 2.0, delta=0.1)
        (finding,) = cutting_findings(run(face.format("1."), blank))
        self.assertIn("mm deep in Z", finding.message)

    def test_a_slant_is_measured_across_the_cut(self):
        # Parallel to a 30 degree cone, 2 mm further in on the radius: the
        # layer is 2 * cos 30 thick.
        run_z, rise = -20.0, 20.0 * math.tan(math.radians(30.0))
        body = ("T0101\nG00 X{0:.4f} Z0.\nG01 X{1:.4f} Z-20. F0.2\nG00 X70.\nZ0.\nX{2:.4f}\n"
                "G01 X{3:.4f} Z-20. F0.2")
        start = 60.0 - 2.0 * rise
        measured = depths(body.format(start, 60.0, start - 4.0, 56.0))
        self.assertAlmostEqual(measured[7], 2.0 * math.cos(math.atan2(rise, -run_z)), delta=0.03)

    def test_the_shoulder_at_the_end_of_a_pass_is_no_depth(self):
        # The finishing pass takes 0.1 off the shoulder with its whole height.
        body = ("T0101\nG00 X58. Z2.\nG01 Z-19.9 F0.2\nG00 X62.\nZ2.\nX56.\nG01 Z-19.9 F0.2\nG00 X62.\n"
                "Z2.\nX54.\nG01 Z-19.9 F0.2\nG00 X62.\nZ2.\nX53.6\nG01 Z-20. F0.1\nX62.")
        self.assertAlmostEqual(depths(body)[15], 0.2)
        self.assertEqual(found(body), [])

    def test_g71_is_judged_by_its_first_block_and_only_once(self):
        cycle = ("T0101\nG00 X62. Z2.\nG71 U{} R0.5\nG71 P10 Q20 U0.4 W0.1 F0.25\n"
                 "N10 G00 X30.\nG01 Z-20. F0.1\nN20 X62.\nG70 P10 Q20")
        self.assertEqual(found(cycle.format("1.")), [])
        self.assertEqual(found(cycle.format("1.5")), [(3, self.RULE, "U1.5")])
        self.assertEqual(found(cycle.format("1.5"), ""), [(3, self.RULE, "U1.5")])
        (finding,) = cutting_findings(run(cycle.format("1.5")))
        self.assertIn("Write U1 or less", finding.hint)

    def test_a_cycle_that_meets_more_than_it_was_told_is_found_by_the_material(self):
        # The first pass of G73 on a bar: X30 + 2*4 + 0.4 against Ø60.
        body = ("T0101\nG00 X64. Z4.\nG73 U4. W0. R3\nG73 P10 Q20 U0.4 W0. F0.25\nN10 G00 X30.\n"
                "G01 Z-20. F0.1\nN20 X62.")
        self.assertAlmostEqual(depths(body)[4], 10.8, delta=0.03)
        self.assertEqual(found(body), [(4, self.RULE, None)])

    def test_drills_blades_threads_and_tools_without_a_limit_are_not_judged(self):
        body = ("T0801\nG00 X0. Z5.\nG01 Z-40. F0.2\nG00 Z5.\nT0701\nG00 X62. Z-10.\nG01 X40. F0.1\n"
                "G00 X62.\nZ5.\nT0301\nG00 X40. Z2.\nG01 Z-5. F9.\nG00 X62.\nZ5.")
        self.assertEqual(found(body), [])
        measured = depths(body)
        self.assertEqual((measured[3], measured[7]), (None, None))
        self.assertAlmostEqual(measured[12], 10.0)

    def test_without_a_blank_nothing_is_said_about_single_cuts(self):
        body = "T0101\nG97 S500 M03\nG00 X30. Z2.\nG01 Z-20. F2."
        self.assertIsNone(material_cuts(run(body, "")))
        self.assertEqual(found(body, ""), [])

    def test_random_passes_are_as_deep_as_the_steps_between_them(self):
        rng = random.Random(4)
        for _ in range(25):
            x, lines, wanted = 60.0, ["T0101", "G00 X62. Z2."], {}
            for _pass in range(rng.randint(2, 6)):
                step = rng.randint(1, 60) / 10.0
                x -= step
                lines += [f"G00 X{x:.1f}", "G01 Z-30. F0.2", "G00 X62.", "Z2."]
                wanted[len(lines) - 2] = step / 2.0
            measured = depths("\n".join(lines))
            for line, depth in wanted.items():
                self.assertAlmostEqual(measured[line], depth, places=6)


class FeedTests(unittest.TestCase):
    RULE = "FEED_LIMIT"

    def test_a_feed_above_the_limit_is_named_where_it_is_written(self):
        body = "T0101\nG97 S500 M03\nG00 X58. Z2.\nG01 Z-20. F{}\nX62."
        self.assertEqual(found(body.format("0.35")), [])
        self.assertEqual(found(body.format("0.4")), [(4, self.RULE, "F0.4")])
        # A forgotten point: F2 instead of F0.2.
        (finding,) = cutting_findings(run(body.format("2")))
        self.assertIn("F2 is more than T01 allows: 0.35 mm per revolution", finding.message)

    def test_a_fast_feed_through_the_air_is_no_mistake(self):
        body = ("T0101\nG97 S500 M03\nG00 X58. Z5.\nG01 Z0.5 F2.\nZ-20. F0.2\nX62. F0.3\nZ5. F2.\n"
                "G00 X100.")
        self.assertEqual(found(body), [])

    def test_a_feed_left_over_from_the_tool_before(self):
        body = ("T0101\nG97 S500 M03\nG00 X58. Z2.\nG01 Z-20. F0.3\nG00 X62.\nZ5.\nT0801\nG00 X0.\n"
                "G01 Z-30. F0.3\nG00 Z5.\nT0901\nG00 X22. Z2.\nG01 Z-5.")
        self.assertEqual(found(body), [(13, self.RULE, None)])

    def test_mm_per_minute_is_turned_into_mm_per_revolution(self):
        # 200 mm/min at 500 rpm are 0.4 mm per revolution.
        body = "T0101\nG98 G97 S500 M03\nG00 X58. Z2.\nG01 Z-20. F{}"
        self.assertEqual(found(body.format(175)), [])
        (finding,) = cutting_findings(run(body.format(200)))
        self.assertEqual((finding.rule, finding.token), (self.RULE, "F200"))
        self.assertIn("0.4 mm per revolution", finding.message)
        self.assertIn("Write F175 or less", finding.hint)

    def test_the_contour_gives_the_feed_of_g70_and_not_of_the_roughing(self):
        cycle = ("T0101\nG97 S500 M03\nG00 X62. Z2.\nG71 U1. R0.5\nG71 P10 Q20 U0.4 W0.1 F{}\n"
                 "N10 G00 X30.\nG01 Z-20. F{}\nN20 X62.\nG70 P10 Q20")
        self.assertEqual(found(cycle.format("0.3", "0.1")), [])
        self.assertEqual(found(cycle.format("0.5", "0.1")), [(5, self.RULE, "F0.5")])
        self.assertEqual(found(cycle.format("0.3", "0.5")), [(7, self.RULE, "F0.5")])
        self.assertEqual(found(cycle.format("0.3", "0.5").rsplit("\n", 1)[0]), [], "only G70 reads it")

    def test_the_feed_of_the_roughing_is_none_of_the_finishing_tool(self):
        body = ("T0101\nG97 S500 M03\nG00 X62. Z2.\nG71 U1. R0.5\nG71 P10 Q20 U0.4 W0.1 F0.3\n"
                "N10 G00 X30.\nG01 Z-20. F0.1\nN20 X62.\nG00 Z5.\nT0201\nG00 X62. Z2.\nG70 P10 Q20")
        self.assertEqual(found(body), [])
        self.assertEqual(found(body.replace("F0.1", "F0.2")), [(7, self.RULE, "F0.2")])

    def test_a_cycle_is_judged_without_a_blank_too(self):
        self.assertEqual(found("T0101\nG97 S500 M03\nG00 X62. Z2.\nG90 X58. Z-20. F0.5", ""),
                         [(4, self.RULE, "F0.5")])
        self.assertEqual(found("T0801\nG97 S500 M03\nG00 X0. Z5.\nG83 Z-20. R-3. F0.5", ""),
                         [(4, self.RULE, "F0.5")])

    def test_a_lead_is_compared_with_a_threading_tool_only(self):
        thread = "T{}\nG97 S400 M03\nG00 X62. Z5.\nG92 X59. Z-20. F{}"
        self.assertEqual(found(thread.format("1201", 2)), [])
        self.assertEqual(found(thread.format("1201", 3.5)), [(4, self.RULE, "F3.5")])
        self.assertEqual(found(thread.format("0101", 2)), [])


class SpeedTests(unittest.TestCase):
    RULE = "SPEED_LIMIT"

    def test_surface_speed_and_revolutions(self):
        turn = "T0101\nG50 S2500\nG{} S{} M03\nG00 X58. Z2.\nG01 Z-20. F0.2"
        self.assertEqual(found(turn.format(96, 180)), [])
        self.assertEqual(len(found(turn.format(96, 200))), 1)
        # 180 m/min at Ø58 are 987 rpm.
        self.assertEqual(found(turn.format(97, 987)), [])
        (finding,) = cutting_findings(run(turn.format(97, 1200)))
        self.assertEqual(finding.rule, self.RULE)
        self.assertIn("1200 rpm at Ø58 are 219 m/min", finding.message)
        self.assertIn("Write S987 or less", finding.hint)

    def test_the_limit_of_the_spindle_counts(self):
        # S300 at Ø58 would be 1646 rpm; held at 900 it is 164 m/min.
        self.assertEqual(found("T0101\nG50 S900\nG96 S300 M03\nG00 X58. Z2.\nG01 Z-20. F0.2"), [])

    def test_a_drill_cuts_at_its_own_diameter(self):
        # 100 m/min at Ø20 are 1591 rpm.
        drill = "T0801\nG50 S3000\nG{} S{} M03\nG00 X0. Z5.\nG01 Z-20. F0.2"
        self.assertEqual(found(drill.format(97, 1592)), [])
        self.assertEqual(found(drill.format(97, 2000)), [(5, self.RULE, None)])
        # With G96 it turns at the limit there, whatever S says.
        (finding,) = cutting_findings(run(drill.format(96, 60)))
        self.assertIn("3000 rpm at Ø20 are 188 m/min", finding.message)
        self.assertIn("Drill with G97 S1591 or less", finding.hint)

    def test_a_tap_by_the_size_in_its_name(self):
        # 25 m/min at M10 are 795 rpm.
        tap = "T3001\nG97 S{} M03\nG00 X0. Z5.\nG84 Z-10. R-2. F1."
        self.assertEqual(found(tap.format(790)), [])
        self.assertEqual(found(tap.format(1000)), [(4, self.RULE, None)])

    def test_a_standing_spindle_is_for_another_rule(self):
        self.assertEqual(found("T0101\nG97 S5000 M05\nG00 X58. Z2.\nG01 Z-20. F2."), [])

    def test_each_limit_is_said_once_per_tool_call(self):
        body = ("T0101\nG97 S1500 M03\nG00 X54. Z2.\nG01 Z-20. F0.5\nX62.\nG00 Z2.\nX50.\nG01 Z-20.\n"
                "X62.\nG00 Z5.\n")
        rules = [rule for _line, rule, _token in found(body + body.replace("54.", "46.").replace("50.", "42."))]
        self.assertEqual(sorted(rules), ["DEPTH_LIMIT"] * 2 + ["FEED_LIMIT"] * 2 + ["SPEED_LIMIT"] * 2)


class LimitTests(unittest.TestCase):
    def test_a_limit_that_is_not_set_is_none(self):
        for record in (None, {}, {"limits": None}, {"limits": []}, {"limits": {}},
                       {"limits": {"ap_max": 0}}, {"limits": {"ap_max": "x"}}, {"limits": {"ap_max": -1}},
                       {"limits": {"ap_max": float("nan")}}):
            with self.subTest(record=record):
                self.assertIsNone(cutting_limit(record, "ap_max"))
        self.assertEqual(cutting_limit({"limits": {"ap_max": "2.5"}}, "ap_max"), 2.5)


if __name__ == "__main__":
    unittest.main()
