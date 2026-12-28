"""The front drilling cycle G83 (fanuc_drilling.py).

The expected levels are worked out by hand from B-64604EN-1/01, 4.3: R is the
way from the start level to point R, Z the bottom, W the way from point R.
"""
import unittest
from types import SimpleNamespace

from vibe_cnc.fanuc_export import prepare_camotics
from vibe_cnc.gcode_parser import GCodeParser
from vibe_cnc.lint_engine import LintEngine
from vibe_cnc.stock_model import StockPlayback

START = "G00 X0. Z5.\n"
DRILL = {5: {"type": "drill", "d_mm": 10.0}}


def analyze(source, **kwargs):
    return GCodeParser(tools=kwargs.pop("tools", {}), **kwargs).analyze(source)


def levels(source, line):
    """(kind, Z it ends at) of every move of one line."""
    return [(m.purpose, m.end[1]) for m in analyze(source).toolpath.moves if m.line == line]


def codes(source):
    return [(w["line"], w["code"]) for w in analyze(source).warnings]


class CycleTests(unittest.TestCase):
    def test_one_hole_in_one_go(self):
        # From Z5, R-3 is Z2. In system A the drill comes back to Z5.
        for bottom in ("Z-18.", "W-20."):
            with self.subTest(bottom):
                source = START + f"G83 {bottom} R-3. P500 F0.1\nG80"
                self.assertEqual(levels(source, 2), [("rapid", 2), ("cut", -18), ("rapid", 5)])
                self.assertEqual(codes(source), [])

    def test_the_pecks_end_on_the_bottom(self):
        for q in ("Q7000", "Q7.", "Q7.0"):          # 0.001 mm without a point
            with self.subTest(q):
                self.assertEqual(levels(START + f"G83 Z-18. R-3. {q} F0.1", 2),
                                 [("rapid", 2), ("cut", -5), ("cut", -12), ("cut", -18), ("rapid", 5)])
        self.assertEqual(levels(START + "G83 Z-18. R-3. Q10000 F0.1", 2),
                         [("rapid", 2), ("cut", -8), ("cut", -18), ("rapid", 5)])

    def test_without_r_the_feed_starts_at_the_start_level(self):
        self.assertEqual(levels(START + "G83 Z-18. F0.1", 2), [("cut", -18), ("rapid", 5)])

    def test_the_data_carries_over_but_for_q(self):
        # The example of the manual: four holes round the C axis.
        source = "G00 X50. Z5.\nG83 Z-10. R-3. Q6000 F0.1 M31\nC90. Q6000 M31\nC180. M31\nM08\nG80"
        self.assertEqual(levels(source, 3), levels(source, 2))
        self.assertEqual(levels(source, 4), [("rapid", 2), ("cut", -10), ("rapid", 5)])
        self.assertEqual(levels(source, 5), [])         # M alone drills nothing
        self.assertEqual(codes(source), [(4, "DRILL_Q_MISSING")])
        self.assertEqual(codes(source.replace("C180.", "C180. Q6000")), [])

    def test_the_next_hole_goes_across_at_the_start_level(self):
        a = analyze("G00 X20. Z5.\nG83 Z-9. R-3.\nX40.\nU10. Z-4.")
        across = [(m.line, m.start, m.end) for m in a.toolpath.moves if m.start[0] != m.end[0]]
        self.assertEqual(across, [(3, (20, 5), (40, 5)), (4, (40, 5), (50, 5))])
        self.assertEqual([m.end for m in a.toolpath.moves if m.purpose == "cut"],
                         [(20, -9), (40, -9), (50, -4)])

    def test_repeats(self):
        row = analyze("G00 X10. Z5.\nG83 U10. Z-9. R-3. K3\nG00 Z9.")
        self.assertEqual([m.end for m in row.toolpath.moves if m.purpose == "cut"], [(20, -9), (30, -9), (40, -9)])
        self.assertEqual(row.toolpath.moves[-1].start, (40, 5))
        # K0 stores the data and drills nothing.
        stored = START + "G83 Z-9. R-3. K0\nX20."
        self.assertEqual(levels(stored, 2), [])
        self.assertEqual(levels(stored, 3)[-3:], [("rapid", 2), ("cut", -9), ("rapid", 5)])

    def test_what_ends_the_cycle(self):
        for end in ("G80", "G00", "G01", "G80 G01"):
            with self.subTest(end):
                a = analyze(START + f"G83 Z-9. R-3.\n{end}\nX30.\nG83 Z-9.")
                self.assertEqual([m.end for m in a.toolpath.moves if m.line == 4], [(30, 5)])
                # Nothing of the old cycle is left for the next one.
                self.assertEqual([m.end[1] for m in a.toolpath.moves if m.line == 5], [-9, 5])
        # The motion mode from before is there again after G80.
        a = analyze(START + "G01 Z4. F0.2\nG83 Z-9. R-3.\nG80\nX30.")
        self.assertEqual(a.toolpath.moves[-1].purpose, "cut")

    def test_r_in_the_cycle_is_no_rounding(self):
        a = analyze(START + "G01 Z4. F0.2\nG83 Z-9. R-3.\nX20. R-2. C90.\nG80")
        self.assertEqual((a.limit, a.warnings), (None, ()))
        self.assertEqual([m.end[1] for m in a.toolpath.moves if m.line == 4], [4, 2, -9, 4])

    def test_a_contour_cannot_hold_one(self):
        a = analyze("G00 X40 Z2\nG71 U1\nG71 P10 Q20\nN10 G00 X20\nG83 Z-9\nN20 G01 Z-20")
        self.assertEqual((a.limit.line, a.limit.stop_before, a.limit.word), (5, 3, "G83"))

    def test_the_display_names_the_cycle_while_it_is_in_force(self):
        from vibe_cnc.fanuc_readout import readout_state
        a = analyze(START + "G83 Z-9. R-3.\nX20.\nG80")
        self.assertEqual([("G83" in readout_state(a.modal[n]).codes) for n in (1, 2, 3, 4)],
                         [False, True, True, False])


class DrillRuleTests(unittest.TestCase):
    def test_what_cannot_be_drilled_draws_nothing(self):
        for code in ("G83 R-3.", "G83 Z-9. R-14.", "G83 Z-9. R-20.", "G83 Z5."):
            with self.subTest(code):
                self.assertEqual(codes(START + code), [(2, "CYCLE_NO_PASS")])
                self.assertEqual(levels(START + code, 2), [])

    def test_r_as_a_z_position_is_pointed_out(self):
        # R2. from Z5 is Z7, not Z2.
        self.assertEqual(codes(START + "G83 Z-9. R2."), [(2, "DRILL_R_AWAY")])
        self.assertEqual(levels(START + "G83 Z-9. R2.", 2), [("rapid", 7), ("cut", -9), ("rapid", 5)])

    def test_a_move_away_without_g80_is_another_hole(self):
        source = START + "G83 Z-9. R-3.\nZ50."
        self.assertEqual(codes(source), [(3, "DRILL_STILL_ON")])
        self.assertEqual(levels(source, 3), [("rapid", 2), ("cut", 50), ("rapid", 5)])
        self.assertEqual(codes(source.replace("\nZ50", "\nG80 Z50")), [])

    def test_a_slip_in_q_or_k_is_not_drawn_out(self):
        for code, rule in (("Q1", "CYCLE_TOO_MANY_PASSES"), ("Q0", "CYCLE_NO_DEPTH"), ("Q-5.", "CYCLE_NO_DEPTH"),
                           ("Q100 K9999", "CYCLE_TOO_MANY_PASSES")):
            with self.subTest(code):
                source = START + f"G83 Z-9. R-3. {code}"
                self.assertEqual(codes(source), [(2, rule)])
                self.assertLess(len(analyze(source).toolpath.moves), 1200)


class LintTests(unittest.TestCase):
    def found(self, body, head="G97 S800 M03\n"):
        engine = LintEngine(SimpleNamespace(data={"policies": {}}))
        first = head.count("\n")
        return [(f.line - first, f.rule, f.severity) for f in engine.run_all(head + body, snippet=True)]

    def test_a_sound_hole_is_clean(self):
        self.assertEqual(self.found(START + "G83 Z-18. R-3. Q5000 F0.1\nG80\nG00 Z50."), [])

    def test_point_r_inside_the_material(self):
        bad = [(2, "DRILL_R_IN_MATERIAL", "ERROR")]
        self.assertEqual(self.found(START + "G83 Z-18. R-6. F0.1"), bad)
        self.assertEqual(self.found(START + "G83 Z-18. R-5. F0.1"), [])
        # The blank reaches Z3: Z2 is inside it, until it has been faced to Z0.
        blank = "(STOCK D40 L50 Z3)\n"
        self.assertEqual(self.found(blank + START + "G83 Z-18. R-3. F0.1"), [(3, "DRILL_R_IN_MATERIAL", "ERROR")])
        self.assertEqual(self.found(blank + "G00 X42. Z0.\nG01 X-1. F0.1\n" + START + "G83 Z-18. R-3. F0.1"), [])
        self.assertEqual(self.found(blank + "G00 X42. Z0.\nG01 X20. F0.1\n" + START + "G83 Z-18. R-3. F0.1"),
                         [(5, "DRILL_R_IN_MATERIAL", "ERROR")])

    def test_drilling_deeper_may_start_in_the_hole(self):
        deeper = START + "G83 Z-18. R-3. F0.1\nG83 Z-30. R-{}. F0.1"
        self.assertEqual(self.found(deeper.format(22)), [])
        self.assertEqual(self.found(deeper.format(24)), [(3, "DRILL_R_IN_MATERIAL", "ERROR")])

    def test_the_spindle_is_only_asked_for_on_the_centre_line(self):
        # Beside it a driven tool drills, started by a code of the builder's.
        engine = LintEngine(SimpleNamespace(data={"policies": {}}))
        for x, lines in (("0", [3]), ("50.", [])):
            with self.subTest(x):
                found = engine.run_all(f"M05\nG00 X{x} Z5.\nG83 Z-9. R-3. F0.1\nG80\nG00 Z50.\nM30")
                self.assertEqual([f.line for f in found if f.rule == "SPINDLE_NOT_STARTED"], lines)

    def test_the_ai_may_not_drop_it(self):
        from vibe_cnc.verifier import dropped
        self.assertEqual(dropped("G83 Z-9. R-3.\nX20.\nG80", "G01 Z-9.", True), ("G83",))


class ElsewhereTests(unittest.TestCase):
    def test_the_material_shows_the_hole(self):
        a = analyze("(STOCK D40 L50 Z0)\nT0505\n" + START + "G83 Z-18. R-3. Q5000 F0.1\nG80", tools=DRILL)
        stock = StockPlayback(a.toolpath, DRILL).at()
        self.assertEqual(stock.at(-5), (10, 40))
        self.assertEqual(stock.at(-19), (0, 40))

    def test_the_hole_is_checked_against_the_chuck(self):
        a = analyze(START + "G83 Z-60. R-3.", chuck_z=-50.0, chuck_diameter=100.0)
        self.assertEqual({hit.line for hit in a.collisions}, {2})
        self.assertEqual(analyze(START + "G83 Z-49. R-3.", chuck_z=-50.0).collisions, ())

    def test_camotics_is_not_sent_one(self):
        with self.assertRaisesRegex(ValueError, "Line 2: CAMotics"):
            prepare_camotics(START + "G83 Z-9. R-3. Q5000")

    def test_a_retract_after_it_counts_from_the_start_level(self):
        engine = LintEngine(SimpleNamespace(data={"policies": {}}))
        for level, rules in (("5.", []), ("-2.", ["RETRACT_BEFORE_TOOL_CHANGE"])):
            source = f"G97 S800 M03\nT0505\nG00 X0. Z{level}\nG83 Z-18. R-1.\nG80\nT0303"
            with self.subTest(level):
                self.assertEqual([f.rule for f in engine.run_all(source, snippet=True)
                                  if f.rule.startswith("RETRACT")], rules)



TAP = {30: {"t": 30, "name": "Thread Former M10x1", "type": "thread_form"}}


class TappingTests(unittest.TestCase):
    """G84, after B-64604EN-1/01, 4.3.2 and 4.4.1."""

    HEAD = "G99 G97 S300 M03\nT3030\n" + START

    def found(self, body, head=None):
        parser = GCodeParser(tools=TAP)
        source = (self.HEAD if head is None else head) + body
        parser.parse(source)
        engine = LintEngine(SimpleNamespace(data={"policies": {}}))
        return [(f.rule, f.hint) for f in engine.run_all(source, parsed=parser)
                if f.rule.startswith(("TAP", "SPINDLE", "SIMULATION", "DRILL"))]

    def test_it_feeds_in_and_out_again(self):
        # Out to point R at feed with the spindle reversed, then at rapid.
        self.assertEqual(levels(START + "G84 Z-20. R-2. F1.", 2),
                         [("rapid", 3), ("thread", -20), ("thread", 3), ("rapid", 5)])
        self.assertEqual(levels(START + "G84 Z-20. R-2. Q10000 F1.", 2),
                         [("rapid", 3), ("thread", -7), ("thread", -17), ("thread", -20), ("thread", 3), ("rapid", 5)])

    def test_it_stays_in_force_like_g83(self):
        a = analyze("G00 X20. Z5.\nG84 Z-9. R-3. F1.\nX40.\nG80\nX50.")
        self.assertEqual([m.end for m in a.toolpath.moves if m.line == 3], [(40, 5), (40, 2), (40, -9), (40, 2), (40, 5)])
        self.assertEqual([m.purpose for m in a.toolpath.moves if m.line == 5], ["rapid"])
        self.assertEqual(codes(START + "G84 Z-9. R-3.\nZ50."), [(3, "DRILL_STILL_ON")])

    def test_the_feed_must_be_the_pitch(self):
        self.assertEqual(self.found("G84 Z-20. R-2. F1.\nG80"), [])
        self.assertEqual(self.found("G84 Z-20. R-2. F1.5\nG80"), [("TAP_LEAD", "Write F1.")])
        # Feed per minute: 1 mm at 300 turns is 300 mm.
        self.assertEqual(self.found("G98\nG84 Z-20. R-2. F300\nG80"), [])
        self.assertEqual(self.found("G98\nG84 Z-20. R-2. F1.\nG80"), [("TAP_LEAD", "Write F300 at S300.")])
        # A second hole with the same mistake is not a second finding.
        self.assertEqual(len(self.found("G84 Z-20. R-2. F1.5\nX20.\nX30.\nG80")), 1)

    def test_not_at_constant_surface_speed(self):
        head = self.HEAD.replace("G97 S300", "G96 S100")
        self.assertEqual([rule for rule, _hint in self.found("G84 Z-20. R-2. F1.\nG80", head)], ["TAP_SPEED_MODE"])

    def test_m29_takes_the_place_of_m03(self):
        off = self.HEAD.replace(" M03", "")
        self.assertEqual([rule for rule, _hint in self.found("G84 Z-20. R-2. F1.\nG80", off)], ["SPINDLE_NOT_STARTED"])
        self.assertEqual(self.found("M29 S300\nG84 Z-20. R-2. F1.\nG80", off), [])
        # Not for what comes after the cycle.
        after = "M29 S300\nG84 Z-20. R-2. F1.\nG80\nG01 Z4. F0.1"
        self.assertEqual([rule for rule, _hint in self.found(after, off)], ["SPINDLE_NOT_STARTED"])

    def test_a_motion_code_in_the_same_block_stops_the_simulation(self):
        # The control drops the cycle and keeps the Z (4.4.1).
        for code in ("G00 G84 Z-20. R-2. F1.", "G83 G01 Z-20. R-2. F1."):
            with self.subTest(code):
                a = analyze(START + code)
                self.assertEqual((a.limit.line, len(a.toolpath.moves)), (2, 1))
                self.assertIn("cancels it", a.limit.reason)

    def test_elsewhere(self):
        from vibe_cnc.verifier import dropped
        self.assertEqual(dropped("G84 Z-9. R-3. F1.\nG80", "G01 Z-9.", True), ("G84",))
        with self.assertRaisesRegex(ValueError, "G84"):
            prepare_camotics("G84 Z-9. R-3. F1.")

    def test_the_thread_is_read_from_the_name(self):
        from vibe_cnc.tool_data import tap_thread
        for name, thread in (("Thread Former M10x1", (10, 1)), ("Tap M8 X 1.25 HSS", (8, 1.25)), ("M12x1.75", (12, 1.75)),
                             ("Tap M10", None), ("CM10x1", None), ("", None)):
            self.assertEqual(tap_thread({"type": "thread_form", "name": name}), thread, name)
        self.assertIsNone(tap_thread({"type": "thread_ext", "name": "M10x1"}))
        self.assertIsNone(tap_thread(None))


if __name__ == "__main__":
    unittest.main()
