"""Moves that run into the material (material_check.py).

Positions and sizes are worked out by hand from the programs. The check was
also run against a raster model that shares no code with it.
"""
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest import mock

from vibe_cnc.gcode_parser import GCodeParser
from vibe_cnc.lint_engine import LintEngine
from vibe_cnc.ir import Toolpath
from vibe_cnc.material_check import _walk, material_cuts, material_hits

TOOLS = {
    1: {"t": 1, "name": "CNMG120408", "type": "turn_rough", "holder": "PCLNR2525",
        "insert_radius_mm": 0.8, "nose_direction": 2},
    2: {"t": 2, "name": "No tip number", "type": "turn_rough", "holder": "PCLNR2525"},
    5: {"t": 5, "name": "Drill 8", "type": "drill", "d_mm": 8.0},
    6: {"t": 6, "name": "Drill 9.5", "type": "drill", "d_mm": 9.5},
    7: {"t": 7, "name": "Groove", "type": "groove", "width_mm": 3.0},
    8: {"t": 8, "name": "Drill 20", "type": "drill", "d_mm": 20.0},
    9: {"t": 9, "name": "CCMT060204", "type": "boring", "holder": "A12M-SCLCR06",
        "insert_radius_mm": 0.4, "nose_direction": 3, "min_bore_mm": 16.0},
    12: {"t": 12, "name": "Thread", "type": "thread_ext", "holder": "SER2525M16"},
    30: {"t": 30, "name": "Thread Former M10x1", "type": "thread_form"},
}
BLANK = "(STOCK D60 L60 Z0)\n"


def hits(body, blank=BLANK):
    return material_hits(GCodeParser(tools=TOOLS).analyze(blank + body))


def found(body, blank=BLANK):
    """(line without the blank's, rule) of everything found."""
    return [(h.line - 1, h.diagnostic.rule) for h in hits(body, blank)]


class OnceTests(unittest.TestCase):
    def test_the_plot_and_the_linter_share_one_pass_over_a_program(self):
        analysis = GCodeParser(tools=TOOLS).analyze(BLANK + "T0101\nG00 X40. Z5.\nZ-20.")
        with mock.patch("vibe_cnc.material_check._walk", wraps=_walk) as find:
            first = material_hits(analysis)
            self.assertEqual(len(first), 1)
            self.assertIs(material_hits(analysis), first)
            self.assertEqual(material_cuts(analysis), ())
            find.assert_called_once()
            # Another tool, another analysis: nothing is carried over.
            self.assertEqual(material_hits(replace(analysis, toolpath=Toolpath())), ())
            self.assertEqual(find.call_count, 2)


class RapidTests(unittest.TestCase):
    RAPID = "RAPID_IN_MATERIAL"

    def test_a_rapid_into_the_blank_is_found_where_it_goes_in(self):
        hit, = hits("T0101\nG00 X40. Z5.\nZ-20.")
        self.assertEqual((hit.line, hit.diagnostic.rule, hit.diagnostic.severity), (4, self.RAPID, "ERROR"))
        for value, wanted in zip((*hit.start, *hit.end), (40, 0, 40, -20)):
            self.assertAlmostEqual(value, wanted, delta=0.05)
        # Across the axis it goes in at the outside, Ø60, not at Z.
        hit, = hits("T0101\nG00 X70. Z-20.\nX40.")
        self.assertAlmostEqual(hit.start[0], 60, delta=0.5)
        self.assertAlmostEqual(hit.end[0], 40, delta=0.05)
        # Slanting, from X70 Z-30 to X20 Z5: at Ø60 it is at Z-23.
        hit, = hits("T0101\nG00 X70. Z-30.\nX20. Z5.")
        self.assertAlmostEqual(hit.start[1], -23, delta=0.3)

    def test_the_first_position_counts_too(self):
        self.assertEqual(found("T0101\nG00 X40. Z-20."), [(2, self.RAPID)])
        self.assertEqual(found("T0101\nG00 X70. Z-20."), [])

    def test_what_has_been_cut_away_is_free(self):
        turned = "T0101\nG00 X62. Z2.\nG01 X50. F0.2\nZ-20.\nG00 X62.\nZ2.\nX{}\nZ-{}"
        self.assertEqual(found(turned.format("50.", "19.")), [])
        self.assertEqual(found(turned.format("50.", "20.")), [])
        self.assertEqual(found(turned.format("50.", "21.")), [(8, self.RAPID)])
        self.assertEqual(found(turned.format("48.", "19.")), [(8, self.RAPID)])

    def test_running_along_a_shoulder_is_no_hit(self):
        self.assertEqual(found("T0101\nG00 X30. Z2.\nG01 Z-20. F0.2\nG00 X64."), [])
        self.assertEqual(found("T0101\nG00 X64. Z0.\nX-1.6\nX64."), [])      # along the face

    def test_cycles_position_at_rapid_as_well(self):
        contour = "T0101\nG00 X{} Z{}\nG71 U2. R0.5\nG71 P10 Q20 U0.4 W0.1\nN10 G00 X20.\nG01 Z-20.\nN20 X{}\nG70 P10 Q20"
        self.assertEqual(found(contour.format("62.", "2.", "62.")), [])
        self.assertEqual(found(contour.format("62.", "-5.", "62.")), [(4, self.RAPID), (8, self.RAPID)])

    def test_a_drill_is_as_wide_as_it_is(self):
        hole = "T0505\nG00 X0. Z5.\nG83 Z-20. R-3. F0.1\nG80\nG00 Z-{}\nZ50."
        self.assertEqual(found(hole.format("19.5")), [])
        self.assertEqual(found(hole.format("22.")), [(5, self.RAPID)])
        wider = "T0505\nG00 X0. Z5.\nG83 Z-20. R-3. F0.1\nG80\nG00 Z50.\nT0808\nG00 Z{}"
        self.assertEqual(found(wider.format("2.")), [])
        self.assertEqual(found(wider.format("-10.")), [(7, self.RAPID)])

    def test_both_corners_of_a_blade_count(self):
        # Its 3 mm reach from the programmed corner away from the chuck.
        groove = "T0101\nG00 X62. Z2.\nG01 X40. F0.2\nZ-20.\nG00 X62.\nZ50.\nT0707\nG00 X62. Z{}\nX42."
        self.assertEqual(found(groove.format("-19.")), [])
        self.assertEqual(found(groove.format("-22.")), [(9, self.RAPID)])
        self.assertEqual(found("T0707\nG00 X62. Z-2.\nX50."), [(3, self.RAPID)])
        self.assertEqual(found("T0707\nG00 X62. Z-2.9\nG01 X50. F0.1\nG00 X62.\nX50."), [])

    def test_a_part_cut_off_is_gone(self):
        off = "T0707\nG00 X62. Z-20.\nG01 X{} F0.05\nG00 X62.\nZ-5.\nX20."
        self.assertEqual(found(off.format("0")), [])
        self.assertEqual(found(off.format("10.")), [(6, self.RAPID)])

    def test_nothing_is_said_about_material_that_is_not_known(self):
        # The thread, and a tool without a tip number: what they left is open.
        for tool in ("T1212", "T0202"):
            with self.subTest(tool):
                cut = "G92 X56. Z-15. F1.5\nG00 X62." if tool == "T1212" else "G01 X56. F0.1\nZ-15.\nG00 X62."
                self.assertEqual(found(f"{tool}\nG00 X62. Z2.\n{cut}\nX50. Z-10."), [])
        self.assertEqual(found("T1212\nG00 X62. Z2.\nG92 X56. Z-15. F1.5\nG00 X62.\nZ-40.\nX50."), [(6, self.RAPID)])

    def test_a_tube_has_a_bore(self):
        body = "T0909\nG00 X29. Z2.\nZ-20.\nX27.\nZ2."
        self.assertEqual(found(body, "(STOCK D60 L60 Z0 B30)\n"), [])
        self.assertEqual(found(body)[0], (3, self.RAPID))
        self.assertIn("B for the diameter", hits(body)[0].diagnostic.hint)

    def test_without_a_blank_there_is_nothing_to_say(self):
        self.assertEqual(found("T0101\nG00 X40. Z-20.", "(NO BLANK)\n"), [])

    def test_the_linter_reports_it_and_g83_only_once(self):
        engine = LintEngine(SimpleNamespace(data={"policies": {}}))
        rules = [f.rule for f in engine.run_all(BLANK + "T0101\nG00 X62. Z2.\nX40.\nZ-20.", snippet=True)]
        self.assertEqual(rules, [self.RAPID])
        parsed = GCodeParser(tools=TOOLS)
        parsed.parse(BLANK + "G97 S500 M03\nT0505\nG00 X0. Z5.\nG83 Z-20. R-9. F0.1\nG80")
        self.assertEqual([f.rule for f in engine.run_all(parsed.source, snippet=True, parsed=parsed)],
                         ["DRILL_R_IN_MATERIAL"])


class BoringBarTests(unittest.TestCase):
    def drilled(self, tool, body):
        return f"{tool}\nG00 X0. Z5.\nG83 Z-50. R-3. F0.1\nG80\nG00 Z50.\nT0909\n{body}"

    def test_a_bar_thicker_than_the_hole(self):
        hit, = hits(self.drilled("T0505", "G00 X7. Z2.\nG01 Z-10. F0.1\nZ-20."))
        self.assertEqual((hit.line - 1, hit.diagnostic.rule, hit.diagnostic.severity), (8, "BAR_HITS_BORE", "ERROR"))
        self.assertIn("12 mm bar", hit.diagnostic.message)
        self.assertIn("Ø8 there", hit.diagnostic.message)

    def test_the_bar_fits_the_bore_it_is_made_for(self):
        # In Ø20 with the tip at Ø19: 16 mm back from 9.5 is 6.5, short of 10.
        self.assertEqual(found(self.drilled("T0808", "G00 X19. Z2.\nZ-30.\nG01 X22. F0.1\nZ2.")), [])

    def test_backing_off_too_far_meets_the_other_side(self):
        # Ø20 leaves 10 on the far side: the tip may go in to 16 - 10 = 6, Ø12.
        for x, wanted in (("12.4", []), ("11.", [(9, "BAR_TIGHT")]), ("5.", [(9, "BAR_TIGHT")]),
                          ("3.", [(9, "BAR_HITS_BORE")])):     # the bar itself: 12 - 10 = 2, Ø4
            with self.subTest(x):
                self.assertEqual(found(self.drilled("T0808", f"G00 X19. Z2.\nZ-30.\nX{x}")), wanted)

    def test_a_bore_below_the_stated_size_is_a_warning(self):
        # A tube of Ø14: too narrow for the 16 mm, wide enough for the bar.
        self.assertEqual(found("T0909\nG00 X13.8 Z2.\nG01 Z-10. F0.1", "(STOCK D60 L60 Z0 B14)\n"), [(3, "BAR_TIGHT")])

    def test_outside_the_bore_the_bar_has_room(self):
        self.assertEqual(found(self.drilled("T0505", "G00 X3. Z2.\nX80.")), [])

    def test_a_tool_that_does_not_say_its_size_is_not_judged(self):
        record = {**TOOLS[9], "holder": "SCLCR2020"}
        del record["min_bore_mm"]
        tools = {**TOOLS, 9: record}
        a = GCodeParser(tools=tools).analyze(BLANK + self.drilled("T0505", "G00 X7. Z2.\nG01 Z-10. F0.1"))
        self.assertEqual(material_hits(a), ())


class TapHoleTests(unittest.TestCase):
    def tapped(self, drill, depth, tap):
        return (f"{drill}\nG00 X0. Z5.\nG83 Z-{depth} R-3. F0.1\nG80\nG00 Z50.\nT3030\nG00 X0. Z5.\n"
                f"G84 Z-{tap} R-2. F1.\nG80\nG00 Z50.")

    def test_a_hole_of_the_right_size_and_depth(self):
        self.assertEqual(found(self.tapped("T0606", "26.", "20.")), [])

    def test_too_deep_too_small_or_not_there(self):
        # The point of the 9.5 mm drill takes 4.75 / tan(59°) = 2.85 mm.
        self.assertEqual(found(self.tapped("T0606", "22.", "20.")), [(8, "TAP_HOLE")])
        self.assertEqual(found(self.tapped("T0505", "26.", "20.")), [(8, "TAP_HOLE")])
        hit, = hits("T3030\nG00 X0. Z5.\nG84 Z-20. R-2. F1.\nG80")
        self.assertIn("there is no hole", hit.diagnostic.message)
        self.assertIn("Ø9.55 for a thread former", hit.diagnostic.hint)

    def test_a_tap_may_not_be_sent_in_at_rapid(self):
        body = self.tapped("T0606", "26.", "20.") + "\nZ-15."
        self.assertEqual(found(body), [(11, "RAPID_IN_MATERIAL")])


if __name__ == "__main__":
    unittest.main()
