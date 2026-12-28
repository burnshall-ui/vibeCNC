import math
import os
import unittest

from tests.old_paths import paths_of
from vibe_cnc.arc_geometry import arc_sweep
from vibe_cnc.gcode_parser import GCodeParser


def all_segments(paths):
    """Every path list flattened — used to assert that nothing was drawn."""
    return (paths["rapid"] + paths["cut"] + paths["arc"]
            + paths["comp_cut"] + paths["comp_arc"] + paths["collisions"])


class SimulationLimitTests(unittest.TestCase):
    def test_limit_preserves_only_the_known_path_and_tool_state(self):
        from vibe_cnc.stock_model import StockPlayback
        tools = {1: {"type": "drill", "d_mm": 8}}
        parser = GCodeParser(chuck_z=-100, tools=tools)
        prefix = "(STOCK D40 L50)\nT0101 G97 S800 M03\nG00 X0 Z2\nG01 Z-10 F0.1"
        for word in ("G020", "G017", "G019", "G065P9010", "M098P1000",
                     "G066P9010", "G066.1P9010", "G050X100.Z50.",
                     "G010L2P1", "G052Z-80", "G054.1P1", "G012.1", "M078P1000"):
            with self.subTest(word=word):
                code = prefix + f"\nN10{word}T0512F123S456X10Z-127\nG21 G18 G01 Z-200\nM30\n"
                a = parser.analyze(code)
                self.assertEqual((a.limit.line, a.limit.stop_before), (5, 5))
                self.assertEqual(len(a.blocks), 7)
                self.assertEqual(set(a.modal), {1, 2, 3, 4})
                self.assertEqual([m.line for m in a.toolpath.moves], [3, 4])
                self.assertEqual([t.tool for t in a.toolpath.tool_changes], [1])
                self.assertEqual((parser.tool, parser.f, parser.s), (1, 0.1, 800))
                self.assertEqual(a.collisions, ())
                self.assertIsNone(a.program_end)
                stock = StockPlayback(a.toolpath, tools).at()
                self.assertEqual(stock.at(-5), (8, 40))
                self.assertEqual(stock.at(-20), (0, 40))
        self.assertIsNone(parser.analyze("G21 G18 G50 S2500\nG00 X42").limit)

    def test_unsupported_words_in_comments_or_after_end_are_not_executed(self):
        a = GCodeParser(tools={}).analyze("(G20 M98) G00 X5 ; G17\nM30\nG65 P123")
        self.assertIsNone(a.limit)
        self.assertEqual(a.program_end["line"], 2)

    def test_unsupported_contour_stops_before_cycle_without_partial_passes(self):
        for word in ("G20", "G17", "G19", "M98 P123", "G65 P9000", "G66 P9000", "G50 X10"):
            code = ("G00 X40 Z2\nG71 U1\nG71 P10 Q20 T0512\nN10 X30\n"
                    f"{word}\nN20 G01 Z-20\nM30")
            a = GCodeParser(tools={}).analyze(code)
            self.assertEqual((a.limit.line, a.limit.stop_before), (5, 3))
            self.assertEqual([m.line for m in a.toolpath.moves], [1])
            self.assertEqual(a.toolpath.tool_changes, ())
            self.assertEqual(a.warnings, ())
            self.assertEqual(set(a.modal), {1, 2})

    def limit_word(self, code):
        limit = GCodeParser(tools={}).analyze(code).limit
        return limit and limit.word

    def test_every_code_is_simulated_harmless_or_stops(self):
        # Read past, G53 was drawn to the work zero, G84 as a rapid into the
        # part and G34 as whatever move came before it.
        for word in ("G53 X0 Z0", "G85 Z-30 F0.1", "G83.6 Z-9", "G84.2 Z-10", "G88 X10", "G87 X10", "G34 Z-20 F1.5",
                     "G68", "G112", "G07.1 C30", "G31 Z-5", "G29 X0", "G27 X0", "G28.2 U0", "G51.2"):
            with self.subTest(word=word):
                a = GCodeParser(tools={}).analyze(f"G00 X20 Z2\n{word}\nG01 Z-5")
                self.assertEqual((a.limit.line, len(a.toolpath.moves)), (2, 1))
        for word in ("G91", "G95", "G43 H1", "G33 Z-5", "G50.7", "G1."):
            with self.subTest(word=word):
                limit = GCodeParser(tools={}).analyze(word).limit
                self.assertEqual((limit.word, limit.reason),
                                 (word.split()[0], "not a code of G-code system A"))
        for word in ("G80", "G69", "G67", "G64", "G13.1", "G113", "G05.1 Q1", "G08 P1", "G61",
                     "G26 P100 Q50 R20", "G04.1", "G50.2", "G09"):
            with self.subTest(word=word):
                self.assertIsNone(self.limit_word(word + "\nG01 X5"))

    def test_the_stroke_check_zone_is_no_move(self):
        a = GCodeParser(tools={}).analyze("G01 X20 Z2\nG22 X200 Z100 I10 K-50\nZ-5")
        self.assertIsNone(a.limit)
        self.assertEqual([m.line for m in a.toolpath.moves], [1, 3])

    def test_every_code_of_the_dialect_is_classified(self):
        from vibe_cnc.fanuc_blocks import read_blocks
        from vibe_cnc.fanuc_support import NO_EFFECT, SIMULATED, UNSUPPORTED, unknown_g_codes
        from vibe_cnc.specs import load_specs
        for code in load_specs().dialect.g_codes:
            self.assertEqual(unknown_g_codes(read_blocks(code)[0]), [], code)
        self.assertFalse(SIMULATED & NO_EFFECT or SIMULATED & set(UNSUPPORTED)
                         or NO_EFFECT & set(UNSUPPORTED))

    def test_macro_statements_stop_but_a_program_name_does_not(self):
        for code, word in (("#100=30.", "#100"), ("G01 X#101 Z-20.", "#101"), ("G01 X[2*5]", "["),
                           ("N10 IF [#1 LT 5] GOTO 10", "IF"), ("GOTO20", "GOTO"),
                           ("WHILE[#1GT0]DO1", "WHILE"), ("END 1", "END"), ("G01 X-#5", "#5")):
            with self.subTest(code=code):
                self.assertEqual(self.limit_word("G00 X40\n" + code), word)
        for code in ("O<SHAFT_#1_DO>", "<WELLE-IF>", "O0001 (IF #1 GOTO)", "N10 G01 X5 ; #1"):
            with self.subTest(code=code):
                self.assertIsNone(self.limit_word(code))

    def test_corner_words_that_are_not_certain_or_not_simulated_stop(self):
        for code, word in (("G01 X50. ,A45.", ",A"), ("G01 X50. A45.", "A"),
                           ("G01 Z-20. C1.", "C"),              # or the C axis
                           ("G01 Z-5.\nZ-20. C1.", "C"),        # G01 from the block before
                           ("G42 G01 Z-20. I1.\nX50.", "I"),    # or a compensation direction
                           ("G41\nG01 X50. K-1.\nZ-9.", "K"),
                           ("G00 X30. ,C1.", ","), ("G02 X50. Z-5. R5. ,R1.", ","), (",R1.", ","),
                           ("G01 X30,5", ",5"), ("G01 X30. ,C", ",C"), ("G01 X30. ,B1.", ",B1")):
            with self.subTest(code=code):
                self.assertEqual(self.limit_word("G00 X40. Z2.\n" + code), word)
        for code in ("G02 X50. Z-5. R5.", "G01 X50.\nG03 X60. Z-5. I0. K-5.", "G01 F0.2\nG71 U2. R0.5",
                     "G01 F0.2\nG90 X30. Z-10. R-1.", "G01 F0.2\nM19 R90.", "G00 X50. C90.",
                     "G01 F0.2\nG40 X50. Z2. I1. K0.", "G01 F0.2\nG75 R0.5\nG04 X1."):
            with self.subTest(code=code):
                self.assertIsNone(self.limit_word("G00 X40. Z2.\n" + code))

    def test_an_uncertain_corner_inside_a_contour_stops_the_whole_cycle(self):
        # G01 carries over from one contour row to the next.
        a = GCodeParser(tools={}).analyze(
            "G00 X40 Z2\nG71 U1 R0.5\nG71 P10 Q20 U0.4 W0.1\nN10 G01 X20\nZ-10 C2\nN20 X40\nM30")
        self.assertEqual((a.limit.line, a.limit.stop_before, a.limit.word), (5, 3, "C"))
        self.assertEqual([m.line for m in a.toolpath.moves], [1])

    def test_spaces_inside_a_word_mean_nothing(self):
        spaced = GCodeParser(tools={}).analyze("G 01 X 30. Z - 5. F 0.2\nN 10 G00 X\t50.")
        plain = GCodeParser(tools={}).analyze("G01 X30. Z-5. F0.2\nN10 G00 X50.")
        self.assertEqual(spaced.toolpath, plain.toolpath)
        self.assertEqual(len(plain.toolpath.moves), 2)
        # An address without a number takes nothing from its neighbour, and the
        # simulation stops at it, as the control does.
        half_typed = GCodeParser(tools={}).analyze("G01 Z-2.\nG01 X Z-5.")
        self.assertEqual(half_typed.blocks[1].words, (("G", "01"), ("Z", "-5.")))
        self.assertEqual([move.end for move in half_typed.toolpath.moves], [(0.0, -2.0)])
        self.assertEqual((half_typed.limit.line, half_typed.limit.word), (2, "X"))

    def test_tool_change_on_cycle_line_updates_tool_before_cycle_moves(self):
        tools = {
            1: {"insert_radius_mm": 0.4, "nose_direction": 2},
            2: {"insert_radius_mm": 0.8, "nose_direction": 3},
        }
        parser = GCodeParser(chuck_z=-100, tools=tools)
        code = ("T0101\nG00 X40 Z-10\nG75 R1.0\n"
                "T0202 G75 X20 Z-10 P2000 F0.05\n")
        a = parser.analyze(code)
        self.assertEqual([(tc.line, tc.tool, tc.at) for tc in a.toolpath.tool_changes],
                         [(1, 1, None), (4, 2, (40.0, -10.0))])
        self.assertEqual((parser.tnr, parser.nose_direction), (0.8, 3))

    def test_negative_g76_allowance_never_cuts_deeper_than_thread_height(self):
        parser = GCodeParser(chuck_z=-100, tools={})
        a = parser.analyze("G00 X24. Z5.\nG76 P010060 Q100 R-0.5\nG76 X17. Z-20. P1500 Q500 F2.\n")
        self.assertEqual(parser.thread_allowance, 0.0)
        cut_xs = [p[0] for m in a.toolpath.moves if m.purpose == "thread" for p in (m.start, m.end)]
        self.assertTrue(cut_xs)
        self.assertGreaterEqual(min(cut_xs), 17.0 - 1e-9)


class FanucStateTests(unittest.TestCase):
    def test_setup_updates_display_without_overwriting_motion_or_speed(self):
        parser = GCodeParser(tools={})
        snapshot = parser.analyze("G01 X40 G97 S800 M03 T0101\n"
                                  "G50 S2500\nG75 R0.5 F0.12 T0102\nW-2")
        self.assertEqual(snapshot.modal[1]["f"], 0.)
        self.assertEqual(snapshot.modal[3]["f"], 0.12)
        self.assertEqual(snapshot.modal[3]["s"], 800)
        self.assertEqual(snapshot.modal[3]["s_max"], 2500)
        self.assertEqual(snapshot.modal[3]["motion"], "G01")
        self.assertEqual([c.line for c in snapshot.toolpath.tool_changes], [1, 3])
        self.assertEqual(snapshot.toolpath.moves[-1].end, (40., -2.))
        self.assertEqual(snapshot.cycle_lines, {3})

    def test_reuse_resets_cycle_parameters_and_preserves_old_snapshot(self):
        parser = GCodeParser(tools={})
        before = parser.analyze("G57 G99 G96 S180 M04\nG75 R0.5\n"
                                "G76 P021060 Q100 R0.05\nG90 X10 Z-5 R1")
        self.assertEqual((parser.thread_finishes, parser.thread_runout), (2, 10))
        self.assertEqual((parser.groove_retract, parser.cycle_taper), (0.5, 1.))
        after = parser.analyze("G00 X20")
        self.assertEqual((parser.thread_finishes, parser.thread_runout), (1, 0))
        self.assertEqual((parser.groove_retract, parser.cycle_taper), (0., 0.))
        self.assertIsNone(after.modal[1]["wcs"])
        self.assertEqual(before.modal[4]["wcs"], "G57")
        self.assertEqual(before.modal[4]["motion"], "G90")

    def test_absolute_and_incremental_cycle_calls_have_the_same_path(self):
        for setup, call in (("G74 R0.5", "G74 P1000 Q2000"),
                            ("G75 R0.5", "G75 P1000 Q2000"),
                            ("G76 P010060 Q100 R0.", "G76 P1000 Q500 F2."),
                            ("G99", "G90")):
            with self.subTest(call=call):
                parser = GCodeParser(tools={})
                program = f"G00 X24 Z2\n{setup}\n{call} "
                absolute = parser.parse(program + "X20 Z-6")
                incremental = parser.parse(program + "U-4 W-8")
                self.assertGreater(len(absolute.moves), 1)
                self.assertEqual(incremental, absolute)


class ParserGeometryGuardTests(unittest.TestCase):
    def test_fractional_labels_never_select_a_neighbouring_contour(self):
        for cycle in (70, 71, 72, 73):
            for words in ("P10.5 Q20", "P10 Q20.01"):
                with self.subTest(cycle=cycle, words=words):
                    code = (f"G00 X40 Z2\nG{cycle} {words}\n"
                            "N10 G01 X20\nN20 Z-10")
                    analysis = GCodeParser().analyze(code)
                    self.assertEqual([m.line for m in analysis.toolpath.moves], [1, 3, 4])
                    self.assertFalse(analysis.toolpath.skipped)
                    self.assertEqual(analysis.warnings[0]['code'], 'CYCLE_REFERENCE_INVALID')

    def test_label_lookup_preserves_digits_beyond_float_precision(self):
        code = ("G00 X40 Z2\nG70 P9007199254740993 Q20\n"
                "N9007199254740993 G01 X20\nN20 Z-10")
        analysis = GCodeParser().analyze(code)
        self.assertFalse(analysis.warnings)
        self.assertTrue(any(m.purpose == 'finish' for m in analysis.toolpath.moves))

    def test_inconsistent_centres_do_not_create_impossible_arcs(self):
        for words in ("I0 K0", "I0 K-1", "I2 K0 R5"):
            with self.subTest(words=words):
                analysis = GCodeParser().analyze(f"G00 X20 Z0\nG02 X30 Z-5 {words}")
                self.assertEqual([m.line for m in analysis.toolpath.moves], [1])
                self.assertEqual(analysis.warnings[0]['code'], 'ARC_INVALID_CENTER')

    def test_broken_contour_cannot_cut_a_straight_replacement(self):
        from vibe_cnc.stock_model import StockPlayback
        tools = {1: {"nose_direction": 2}}
        for centre in ("I0 K-1", "R1", ""):
            with self.subTest(centre=centre):
                code = ("(STOCK D40 L30)\nT0101\nG00 X42 Z2\nG71 U2 R1\n"
                        "G71 P10 Q20\nN10 G01 X20\nZ-5\n"
                        f"N20 G02 X30 Z-10 {centre}\nG70 P10 Q20")
                a = GCodeParser(tools=tools).analyze(code)
                self.assertEqual([w['line'] for w in a.warnings], [8])
                self.assertEqual([m.line for m in a.toolpath.moves], [3])
                self.assertEqual(StockPlayback(a.toolpath, tools).at().at(-7.), (0., 40.))

    def test_roughing_layer_limit_is_inclusive(self):
        from vibe_cnc.fanuc_cycles import ROUGHING_PASS_LIMIT, roughing_levels
        contour = [(0., 0.)]
        for step in (1., 0.1, 0.01):
            start = (0., (ROUGHING_PASS_LIMIT + 1) * step)
            layers = roughing_levels(contour, contour, start, 1, step)
            self.assertEqual(len(layers), ROUGHING_PASS_LIMIT)
            self.assertAlmostEqual(layers[-1], step)

    def test_oversized_roughing_does_not_invent_a_final_cut(self):
        for cycle, setup, contour in (
            (71, "U0.000000000000000001", "N10 G01 X20\nN20 Z-10"),
            (72, "W0.0001", "N10 G01 Z-10\nN20 X20"),
        ):
            with self.subTest(cycle=cycle):
                code = (f"G00 X40 Z2\nG{cycle} {setup}\nG{cycle} P10 Q20\n"
                        f"{contour}\nG00 X50")
                a = GCodeParser().analyze(code)
                self.assertEqual([m.line for m in a.toolpath.moves], [1, 6])
                self.assertEqual(a.toolpath.moves[-1].start, (40., 2.))
                self.assertEqual(a.toolpath.skipped, {4, 5})
                self.assertEqual(a.warnings[0]['code'], 'ROUGHING_LIMIT')


class GCodeParserCommentTests(unittest.TestCase):
    def test_semicolon_comment_lines_are_ignored(self):
        parser = GCodeParser()

        paths = paths_of(parser, "   ; G01 X10 Z-2")

        self.assertEqual(paths["rapid"], [])
        self.assertEqual(paths["cut"], [])
        self.assertEqual(paths["tool_changes"], [])

    def test_inline_semicolon_comments_do_not_change_mode_or_axes(self):
        parser = GCodeParser()

        paths = paths_of(parser, "G00 X20 Z0 ; G01 X40 Z-2")

        self.assertEqual(paths["rapid"], [[(20.0, 0.0), (20.0, 0.0), 1]])
        self.assertEqual(paths["cut"], [])


class GCodeParserCycleTests(unittest.TestCase):
    """VC-01: G71/G72 are cycle calls, not motion modes."""

    # The contour blocks carry no G word on purpose: they rely on the modal
    # G01 from before the cycle. That is exactly what a sticky G71 swallowed.
    ROUGHING = "\n".join([
        "G00 X52. Z2.",
        "G01 Z0. F0.2",
        "G71 U1.0 R0.5",
        "G71 P100 Q200 U0.3 W0.1 F0.25",
        "N100 X20. F0.15",
        "Z-10.",
        "X50.",
        "N200 Z-30.",
    ])

    def test_contour_between_p_and_q_reaches_the_paths(self):
        parser = GCodeParser(chuck_z=-100.0)

        paths = paths_of(parser, self.ROUGHING)

        # VC-01 asked only that the contour stop vanishing, and counted the
        # four blocks as moves. VC-13 expands the cycle instead, so they are a
        # shape now -- what has to arrive is the run along the roughed contour
        # at the end of it, U0.3 and W0.1 clear of the finished shape.
        self.assertTrue(paths["cut"])
        self.assertEqual(paths["cut"][-1][1], (50.3, -29.9))

    def test_mode_never_becomes_a_cycle(self):
        parser = GCodeParser(chuck_z=-100.0)

        paths_of(parser, self.ROUGHING)

        self.assertNotEqual(parser.mode, "G71")
        self.assertIn(parser.mode, ("G00", "G01", "G02", "G03"))
        self.assertEqual(parser.cycle, "G71")

    def test_cycle_parameters_are_not_a_movement(self):
        parser = GCodeParser(chuck_z=-100.0)

        paths = paths_of(parser, "G00 X52. Z0.\nG71 U1.0 R0.5\nG71 P100 Q200 U0.3 W0.1 F0.25")

        # Only the G00 approach may appear; the U/W of the cycle are allowances.
        self.assertEqual(paths["rapid"], [[(52.0, 0.0), (52.0, 0.0), 1]])
        self.assertEqual(paths["cut"], [])
        self.assertEqual(parser.f, 0.25)

    def test_g72_is_also_a_cycle(self):
        parser = GCodeParser(chuck_z=-100.0)

        paths_of(parser, "G01 X20. Z0.\nG72 W1.0 R0.5\nG72 P100 Q200 U0.3 W0.1 F0.25")

        self.assertEqual(parser.mode, "G01")
        self.assertEqual(parser.cycle, "G72")


class GCodeParserRadiusWordTests(unittest.TestCase):
    """VC-03: R arcs must produce the same geometry as the I/K form."""

    def test_r_arc_matches_equivalent_ik_arc(self):
        # I5. K0. is the centre of *this* arc: clockwise from (Ø30, Z0) up to
        # (Ø40, Z-5) curves around a centre at (Ø40, Z0), the fillet at the
        # foot of a shoulder. I0. K-5. is the other candidate circle, which
        # G02 would traverse the long way round -- see the R-sign tests below.
        ik = paths_of(GCodeParser(), "G00 X30. Z0.\nG02 X40. Z-5. I5. K0.")
        r = paths_of(GCodeParser(), "G00 X30. Z0.\nG02 X40. Z-5. R5.")

        self.assertEqual(len(r["arc"]), 1)
        self.assertAlmostEqual(r["arc"][0]["center"][0], ik["arc"][0]["center"][0], delta=1e-6)
        self.assertAlmostEqual(r["arc"][0]["center"][1], ik["arc"][0]["center"][1], delta=1e-6)
        self.assertAlmostEqual(r["arc"][0]["radius"], ik["arc"][0]["radius"], delta=1e-6)

    def test_endpoints_lie_on_the_computed_circle(self):
        import math

        paths = paths_of(GCodeParser(), "G00 X30. Z0.\nG02 X40. Z-5. R5.")
        arc = paths["arc"][0]
        cr, cz = arc["center"][0] / 2.0, arc["center"][1]

        for (x, z) in (arc["start"], arc["end"]):
            self.assertAlmostEqual(math.hypot(x / 2.0 - cr, z - cz), arc["radius"], delta=1e-6)

    def test_negative_r_selects_the_major_arc(self):
        # Asserted on the swept angle rather than on a centre coordinate: the
        # sign of R is defined as "180 degrees or less" against "more than
        # that", and the centre only follows from it.
        minor = GCodeParser().parse("G00 X30. Z0.\nG02 X40. Z-5. R5.").moves[-1]
        major = GCodeParser().parse("G00 X30. Z0.\nG02 X40. Z-5. R-5.").moves[-1]

        self.assertAlmostEqual(arc_sweep(minor), 90.0, delta=1e-6)
        self.assertAlmostEqual(arc_sweep(major), 270.0, delta=1e-6)
        self.assertAlmostEqual(major.centre[0], 30.0, delta=1e-6)
        self.assertAlmostEqual(major.centre[1], -5.0, delta=1e-6)

    def test_ik_wins_over_r(self):
        both = paths_of(GCodeParser(), "G00 X30. Z0.\nG02 X40. Z-5. I0. K-5. R99.")["arc"][0]

        self.assertAlmostEqual(both["radius"], 5.0, delta=1e-6)

    def test_impossible_radius_is_reported_not_silently_drawn(self):
        parser = GCodeParser()

        paths = paths_of(parser, "G00 X30. Z0.\nG02 X40. Z-5. R1.")

        self.assertEqual(paths["arc"], [])
        self.assertEqual([w["code"] for w in parser.warnings], ["ARC_R_TOO_SMALL"])

    def test_arc_without_centre_is_reported(self):
        parser = GCodeParser()

        paths = paths_of(parser, "G00 X30. Z0.\nG02 X40. Z-5.")

        self.assertEqual(paths["arc"], [])
        self.assertEqual([w["code"] for w in parser.warnings], ["ARC_NO_CENTER"])


class GCodeParserIncrementalWordTests(unittest.TestCase):
    """VC-04: U and W are the incremental words, U in diameter."""

    def test_w_moves_along_z(self):
        parser = GCodeParser(chuck_z=-100.0)

        paths_of(parser, "G00 X50. Z0.\nG01 W-20.")

        self.assertAlmostEqual(parser.x, 50.0)
        self.assertAlmostEqual(parser.z, -20.0)

    def test_u_is_a_diameter_increment(self):
        parser = GCodeParser(chuck_z=-100.0)

        paths_of(parser, "G00 X50. Z0.\nG01 U-4. W-10.")

        self.assertAlmostEqual(parser.x, 46.0)
        self.assertAlmostEqual(parser.z, -10.0)

    def test_absolute_and_incremental_mix_in_one_block(self):
        parser = GCodeParser(chuck_z=-100.0)

        paths = paths_of(parser, "G00 X50. Z0.\nG01 X30. W-5.")

        self.assertEqual(paths["cut"], [[(50.0, 0.0), (30.0, -5.0), 2]])


class GCodeParserNonMotionTests(unittest.TestCase):
    """VC-05: X/Z/U/W are parameters, not targets, on these codes."""

    def test_dwell_does_not_move_the_tool(self):
        parser = GCodeParser()

        paths = paths_of(parser, "G00 X50. Z0.\nG04 X1.0")

        self.assertEqual(paths["cut"], [])
        self.assertEqual(len(paths["rapid"]), 1)
        self.assertAlmostEqual(parser.x, 50.0)

    def test_g50_s_is_a_speed_limit_not_a_speed(self):
        parser = GCodeParser()

        paths_of(parser, "G50 S3000")

        self.assertEqual(parser.s, 0)
        self.assertEqual(parser.s_max, 3000)

    def test_g50_offset_does_not_move_the_tool(self):
        parser = GCodeParser()

        paths = paths_of(parser, "G50 X100. Z50.")

        self.assertEqual(all_segments(paths), [])

    def test_g28_reference_run_leaves_mode_alone(self):
        parser = GCodeParser()

        paths = paths_of(parser, "G01 X20. Z-5.\nG28 U0 W0")

        self.assertEqual(parser.mode, "G01")
        self.assertEqual(len(paths["cut"]), 1)


class GCodeParserFullCircleTests(unittest.TestCase):
    """VC-20: a block with I/K and no X/Z is a full circle."""

    def test_full_circle_produces_an_arc(self):
        parser = GCodeParser(chuck_z=-1000.0)

        paths = paths_of(parser, "G00 X50. Z-10.\nG02 I0. K-10.")

        self.assertEqual(len(paths["arc"]), 1)
        arc = paths["arc"][0]
        self.assertEqual(arc["start"], arc["end"])
        self.assertAlmostEqual(arc["radius"], 10.0)
        self.assertEqual(arc["center"], (50.0, -20.0))

    def test_full_circle_leaves_the_position_alone(self):
        parser = GCodeParser(chuck_z=-1000.0)

        paths_of(parser, "G00 X50. Z-10.\nG02 I0. K-10.")

        self.assertAlmostEqual(parser.x, 50.0)
        self.assertAlmostEqual(parser.z, -10.0)

    def test_counter_clockwise_full_circle_too(self):
        paths = paths_of(GCodeParser(chuck_z=-1000.0), "G00 X50. Z-10.\nG03 I0. K-10.")

        self.assertEqual(len(paths["arc"]), 1)
        self.assertFalse(paths["arc"][0]["cw"])

    def test_a_repeated_position_without_ik_stays_nothing(self):
        # G01 to where the tool already is is not a move and not an arc.
        parser = GCodeParser(chuck_z=-1000.0)

        paths = paths_of(parser, "G01 X50. Z-10. F0.2\nG01 X50. Z-10.")

        self.assertEqual(len(paths["cut"]), 1)
        self.assertEqual(paths["arc"], [])

    def test_r_cannot_describe_a_full_circle_and_says_so(self):
        # Previously unreachable: the warning sat behind a movement check that
        # a zero-length block could never pass.
        parser = GCodeParser(chuck_z=-1000.0)

        paths = paths_of(parser, "G00 X50. Z-10.\nG02 R5.")

        self.assertEqual(paths["arc"], [])
        self.assertEqual([w["code"] for w in parser.warnings], ["ARC_R_ZERO_CHORD"])


class GCodeParserArcSideTests(unittest.TestCase):
    """VC-23: an R word names two possible circles, and which one is meant
    follows from the direction of travel."""

    @staticmethod
    def _side_of_centre(arc):
        """Cross product of chord and centre offset, as the control draws it.

        Positive means the centre lies left of the direction of travel, which
        is where the centre of curvature of a counter-clockwise arc belongs.
        Z is the abscissa of that picture and X the ordinate, so the cross
        product is taken in that order rather than in the parser's.
        """
        (x1, z1), (x2, z2) = arc["start"], arc["end"]
        cx, cz = arc["center"]
        dz, dr = z2 - z1, (x2 - x1) / 2.0
        mz, mr = cz - z1, (cx - x1) / 2.0
        return dz * mr - dr * mz

    def test_a_hemisphere_on_the_face_is_not_drawn_as_a_hollow(self):
        # The everyday way to write a spherical cap: out of the centre of the
        # face, counter-clockwise, R equal to half the diameter. Its centre is
        # on the axis. The mirrored side put it at (Ø20, Z0) and turned the
        # cap into the hollow that is left when you cut it away.
        arc = paths_of(GCodeParser(), "G03 X20. Z-10. R10.")["arc"][0]

        self.assertAlmostEqual(arc["center"][0], 0.0, delta=1e-6)
        self.assertAlmostEqual(arc["center"][1], -10.0, delta=1e-6)

    def test_r_and_ik_agree_on_the_hemisphere_too(self):
        r = paths_of(GCodeParser(), "G03 X20. Z-10. R10.")["arc"][0]
        ik = paths_of(GCodeParser(), "G03 X20. Z-10. I0. K-10.")["arc"][0]

        self.assertAlmostEqual(r["center"][0], ik["center"][0], delta=1e-6)
        self.assertAlmostEqual(r["center"][1], ik["center"][1], delta=1e-6)

    def test_the_centre_of_curvature_follows_the_direction_of_travel(self):
        ccw = paths_of(GCodeParser(), "G00 X30. Z0.\nG03 X40. Z-5. R5.")["arc"][0]
        cw = paths_of(GCodeParser(), "G00 X30. Z0.\nG02 X40. Z-5. R5.")["arc"][0]

        self.assertGreater(self._side_of_centre(ccw), 0.0)   # left of travel
        self.assertLess(self._side_of_centre(cw), 0.0)        # right of it


class UnknownStartTests(unittest.TestCase):
    """Where the tool stands before the program places it, nobody knows.

    The first rapid was drawn from X0 Z0, out of the middle of the part, and
    the one after a G28 from the last cut, straight through it.
    """

    def moves(self, source, **kwargs):
        return [(m.line, m.start, m.end) for m in
                GCodeParser(tools={}, **kwargs).analyze(source).toolpath.moves]

    def test_the_tool_turns_up_where_the_first_rapid_sends_it(self):
        self.assertEqual(self.moves("T0101\nG00 X52. Z2.\nZ-5."),
                         [(2, (52.0, 2.0), (52.0, 2.0)), (3, (52.0, 2.0), (52.0, -5.0))])

    def test_it_takes_both_axes(self):
        for first, second in (("X52.", "Z2."), ("Z2.", "X52.")):
            with self.subTest(first):
                self.assertEqual(self.moves(f"G00 {first}\nM08\n{second}\nX60."),
                                 [(3, (52.0, 2.0), (52.0, 2.0)), (4, (52.0, 2.0), (60.0, 2.0))])

    def test_an_increment_from_an_unknown_place_leads_to_an_unknown_place(self):
        self.assertEqual(self.moves("G00 U10. W5.\nU-2.\nX30. W1.\nX52. Z2."),
                         [(4, (52.0, 2.0), (52.0, 2.0))])

    def test_after_a_reference_run_the_axes_it_moved_are_unknown_again(self):
        start = "G00 X52. Z2.\nG01 X20. Z-30. F0.2\n"
        for home in ("G28 U0 W0", "G30 P2 U0 W0", "G28 X60. Z5."):
            with self.subTest(home):
                self.assertEqual(self.moves(start + home + "\nT0303\nG00 X24.\nZ3.\nZ1.")[2:],
                                 [(6, (24.0, 3.0), (24.0, 3.0)), (7, (24.0, 3.0), (24.0, 1.0))])
        # X alone: the tool comes down at the Z it still has.
        self.assertEqual(self.moves(start + "G28 U0\nG00 X60.\nZ3.")[2:],
                         [(4, (60.0, -30.0), (60.0, -30.0)), (5, (60.0, -30.0), (60.0, 3.0))])
        self.assertEqual(self.moves(start + "G28 U0\nG00 Z3.\nX24.")[2:], [(5, (24.0, 3.0), (24.0, 3.0))])

    def test_a_tool_called_at_an_unknown_place_has_none(self):
        a = GCodeParser(tools={}).analyze(
            "T0101\nG00 X52. Z2.\nT0202\nG28 U0 W0\nT0303\nG00 X40. Z1.\nT0404")
        self.assertEqual([(c.tool, c.at) for c in a.toolpath.tool_changes],
                         [(1, None), (2, (52.0, 2.0)), (3, None), (4, (40.0, 1.0))])

    def test_turning_up_inside_the_chuck_is_still_a_collision(self):
        hits = GCodeParser(chuck_z=-50.0, chuck_diameter=100.0, tools={}).analyze
        self.assertEqual([h.line for h in hits("G00 X60. Z-60.\nX200.").collisions], [1, 2])
        self.assertEqual(hits("G00 X60. Z2.\nX200.").collisions, ())

    def test_a_cut_without_a_position_still_starts_at_the_last_numbers(self):
        # A fragment such as G01 X30. has to be drawn from somewhere.
        self.assertEqual(self.moves("G01 X30. Z-5.\nG00 Z2."),
                         [(1, (0.0, 0.0), (30.0, -5.0)), (2, (30.0, -5.0), (30.0, 2.0))])


class GCodeParserCompensationTests(unittest.TestCase):
    """VC-07/VC-08: tool nose radius compensation.

    Contours are written the way they are turned: the fillet at the foot of a
    shoulder runs clockwise, the rounded corner at the front of the part runs
    counter-clockwise. Which way the compensated radius goes has to follow
    from that, not from the G-code alone.
    """

    NOSE = 0.8
    FILLET = "G00 X30. Z0.\n{comp}\nG02 X40. Z-5. R5. F0.2"      # concave, R5
    CORNER = "G00 X36. Z0.\n{comp}\nG03 X40. Z-2. R2. F0.2"      # convex, R2

    def _parse(self, source, nose_direction=None, radius=NOSE):
        parser = GCodeParser(chuck_z=-1000.0)
        tool = {"insert_radius_mm": radius}
        if nose_direction is not None:
            tool["nose_direction"] = nose_direction
        parser.tool_items = {1: tool}
        return parser, paths_of(parser, "T0101\n" + source)

    def test_the_four_offset_directions(self):
        # Outside corner with the tool on the outside of it: the centre of the
        # insert runs on the larger radius. Inside fillet with the same tool:
        # the smaller one. Swapping the compensation side swaps both.
        cases = [
            (self.CORNER, "G42", 2.0 + self.NOSE),
            (self.CORNER, "G41", 2.0 - self.NOSE),
            (self.FILLET, "G42", 5.0 - self.NOSE),
            (self.FILLET, "G41", 5.0 + self.NOSE),
        ]
        for contour, comp, expected in cases:
            with self.subTest(comp=comp, contour=contour.splitlines()[2]):
                _parser, paths = self._parse(contour.format(comp=comp))

                self.assertEqual(len(paths["comp_arc"]), 1)
                self.assertAlmostEqual(paths["comp_arc"][0]["radius"], expected, delta=1e-9)

    def test_every_compensated_arc_closes_on_its_own_endpoints(self):
        # The old code kept the programmed endpoints and changed the radius
        # underneath them, leaving an arc that could not pass through them.
        for contour in (self.CORNER, self.FILLET):
            for comp in ("G41", "G42"):
                for nose_direction in (None, 2):
                    with self.subTest(comp=comp, nose=nose_direction):
                        _parser, paths = self._parse(contour.format(comp=comp),
                                                     nose_direction=nose_direction)
                        arc = paths["comp_arc"][0]
                        cr, cz = arc["center"][0] / 2.0, arc["center"][1]

                        for (x, z) in (arc["start"], arc["end"]):
                            self.assertAlmostEqual(math.hypot(x / 2.0 - cr, z - cz),
                                                   arc["radius"], delta=1e-6)

    def test_the_compensated_path_stays_joined_across_a_tangent_corner(self):
        # Facing outwards, then the rounded corner onto the diameter. The two
        # contour elements meet tangentially, so their compensated paths have
        # to meet as well -- they did not while the arc offset ignored the
        # direction of travel.
        _parser, paths = self._parse("G42\nG01 X36. Z0. F0.2\nG03 X40. Z-2. R2.")

        end = paths["comp_cut"][-1][1]
        start = paths["comp_arc"][0]["start"]
        self.assertAlmostEqual(end[0], start[0], delta=1e-6)
        self.assertAlmostEqual(end[1], start[1], delta=1e-6)

    def comp_points(self, source, **kwargs):
        _parser, paths = self._parse(source, **kwargs)
        return [[tuple(round(v, 6) for v in p) for p in (start, end)]
                for start, end, _line in paths["comp_cut"]]

    def test_a_square_shoulder_is_followed_to_its_corners(self):
        # Tip 2 and G42 along a diameter and a face: the imaginary nose runs
        # on the programmed lines, so it turns exactly at Z-20 and X50. Left
        # open, the path ran 0.8 mm past the shoulder and began again beside it.
        self.assertEqual(self.comp_points(
            "G00 X62. Z2.\nG42 G01 X30. Z0. F0.2\nZ-20.\nX50.\nZ-30.\nG40 G01 X70.", nose_direction=2),
            [[(62.0, 2.0), (30.0, -0.8)],       # start-up, square to the next move
             [(30.0, -0.8), (30.0, -20.0)], [(30.0, -20.0), (50.0, -20.0)],
             [(50.0, -20.0), (50.0, -30.8)]])

    def test_the_corner_of_a_taper_lies_on_both_offset_lines(self):
        path = self.comp_points("G00 X62. Z2.\nG42 G01 X30. Z0. F0.2\nX40. Z-20.\nZ-30.")
        (x, z), _end = path[2]
        self.assertEqual(path[1][1], (x, z))
        self.assertAlmostEqual(x, 41.6, delta=1e-6)             # one radius off the diameter
        # and one radius off the taper from (15, 0) to (20, -20)
        self.assertAlmostEqual(((x / 2 - 15) * 20 + z * 5) / math.hypot(20, 5), 0.8, delta=1e-5)

    def test_corners_the_control_treats_otherwise_stay_open(self):
        start = "G00 X62. Z2.\nG42 G01 X30. Z0. F0.2\nZ-20.\n"
        for name, tail in (("sharper than a right angle, outside", "X20. Z-10."),
                           ("compensation switched off and on again", "G40\nG42\nX50."),
                           ("the other side from here on", "G41\nX50."),
                           ("a rapid away and back between", "G00 X70.\nX30.\nG01 X50."),
                           ("too short for the nose", "X30.4\nZ-30.")):
            with self.subTest(name):
                path = self.comp_points(start + tail)
                self.assertEqual(path[1], [(31.6, 0.0), (31.6, -20.0)])

    def test_after_a_rapid_under_compensation_the_next_cut_is_no_start_up(self):
        path = self.comp_points("G42 G00 X30. Z0.\nG01 Z-20. F0.2\nX50.")
        self.assertEqual(path, [[(31.6, 0.0), (31.6, -19.2)], [(31.6, -19.2), (50.0, -19.2)]])

    def test_turning_towards_the_chuck_offsets_away_from_the_axis(self):
        # G42 along a diameter is ordinary OD turning on a rear tool post: the
        # insert centre sits one nose radius outboard of the turned surface,
        # which is +0.8 mm in radius and so +1.6 mm in diameter.
        _parser, paths = self._parse("G01 X40. Z0. F0.2\nG42\nG01 Z-10.")

        (x1, z1), (x2, z2), _line = paths["comp_cut"][-1]
        self.assertAlmostEqual(x1, 41.6, delta=1e-9)
        self.assertAlmostEqual(x2, 41.6, delta=1e-9)
        self.assertEqual((z1, z2), (0.0, -10.0))

    def test_g41_along_the_same_move_offsets_towards_the_axis(self):
        _parser, paths = self._parse("G01 X40. Z0. F0.2\nG41\nG01 Z-10.")

        self.assertAlmostEqual(paths["comp_cut"][-1][0][0], 38.4, delta=1e-9)

    def test_the_od_tip_shifts_the_path_by_a_radius_in_both_axes(self):
        # Tip 2 is the ordinary OD turning tool here: the programmed point sits
        # one radius below and one radius in front of the centre of the insert.
        # Along a diameter that puts the axis back on the programmed X -- which
        # is why cylindrical turning works without compensation at all -- and
        # moves Z by the nose radius.
        _parser, plain = self._parse("G01 X40. Z0. F0.2\nG42\nG01 Z-10.")
        _parser, tipped = self._parse("G01 X40. Z0. F0.2\nG42\nG01 Z-10.",
                                      nose_direction=2)

        (px, pz), _end, _line = plain["comp_cut"][-1]
        (tx, tz), _end, _line = tipped["comp_cut"][-1]
        self.assertAlmostEqual(tx, px - 2 * self.NOSE, delta=1e-9)   # diameter
        self.assertAlmostEqual(tz, pz - self.NOSE, delta=1e-9)

    def test_the_od_tip_moves_the_compensated_arc_with_its_centre(self):
        _parser, plain = self._parse(self.CORNER.format(comp="G42"))
        _parser, tipped = self._parse(self.CORNER.format(comp="G42"), nose_direction=2)

        self.assertAlmostEqual(tipped["comp_arc"][0]["radius"],
                               plain["comp_arc"][0]["radius"], delta=1e-9)
        self.assertAlmostEqual(tipped["comp_arc"][0]["center"][0],
                               plain["comp_arc"][0]["center"][0] - 2 * self.NOSE, delta=1e-9)
        self.assertAlmostEqual(tipped["comp_arc"][0]["center"][1],
                               plain["comp_arc"][0]["center"][1] - self.NOSE, delta=1e-9)

    def test_a_missing_or_unusable_tip_number_reads_as_zero(self):
        _parser, assumed = self._parse(self.CORNER.format(comp="G42"))
        for value in (None, 0, 12, "drei"):
            with self.subTest(value=value):
                parser = GCodeParser(chuck_z=-1000.0)
                parser.tool_items = {1: {"insert_radius_mm": self.NOSE,
                                         "nose_direction": value}}
                paths = paths_of(parser, "T0101\n" + self.CORNER.format(comp="G42"))

                self.assertEqual(parser.nose_direction, 0)
                self.assertEqual(paths["comp_arc"][0]["center"],
                                 assumed["comp_arc"][0]["center"])

    def test_an_arc_tighter_than_the_insert_is_reported_not_drawn(self):
        # A hollow of R0.5 cannot be cut with a 0.8 mm nose. Saying so is more
        # use to the operator than a compensated path that quietly disappears.
        parser, paths = self._parse("G00 X30. Z0.\nG42\nG02 X31. Z-0.5 I0.5 K0. F0.2")

        self.assertEqual(paths["comp_arc"], [])
        self.assertEqual([w["code"] for w in parser.warnings], ["ARC_COMP_TOO_TIGHT"])

    def test_no_compensation_without_a_nose_radius(self):
        _parser, paths = self._parse(self.CORNER.format(comp="G42"), radius=0.0)

        self.assertEqual(paths["comp_arc"], [])
        self.assertEqual(paths["comp_cut"], [])


class GCodeParserThreadCycleTests(unittest.TestCase):
    """VC-15: G92 really cuts, so it has to draw -- one pass per block."""

    THREAD = "\n".join([
        "G00 X22. Z2.",
        "G92 X19.4 Z-20. F1.5",
        "X19.1",
        "X18.9",
    ])

    def _parse(self, source=None, chuck_z=-100.0):
        parser = GCodeParser(chuck_z=chuck_z)
        return parser, paths_of(parser, self.THREAD if source is None else source)

    def test_every_block_cuts_one_pass_at_its_own_diameter(self):
        _parser, paths = self._parse()

        self.assertEqual([segment[0][0] for segment in paths["thread"]],
                         [19.4, 19.1, 18.9])

    def test_the_end_of_the_thread_stays_modal_across_repeats(self):
        # The repeat blocks carry no Z. Reading it off the current position
        # instead of off the opening block made every repeat zero-length.
        _parser, paths = self._parse()

        for segment in paths["thread"]:
            self.assertEqual((segment[0][1], segment[1][1]), (2.0, -20.0))

    def test_the_tool_ends_each_pass_where_it_started(self):
        parser, _paths = self._parse()

        self.assertAlmostEqual(parser.x, 22.0)
        self.assertAlmostEqual(parser.z, 2.0)

    def test_infeed_retract_and_return_are_rapids(self):
        _parser, paths = self._parse()

        # The approach, plus three moves around each of the three passes.
        self.assertEqual(len(paths["rapid"]), 1 + 3 * 3)

    def test_the_passes_are_thread_passes_and_not_ordinary_cuts(self):
        # Each pass is a straight line along Z, which in the colour of a cut
        # reads as turning. They are their own kind, as a G70's run is.
        _parser, paths = self._parse()

        self.assertEqual(len(paths["thread"]), 3)
        self.assertEqual(paths["cut"], [])

    def test_a_motion_code_cancels_the_cycle(self):
        parser, paths = self._parse(self.THREAD + "\nG01 X30. Z-5. F0.2")

        self.assertEqual(parser.mode, "G01")
        self.assertEqual(paths["cut"][-1], [(22.0, 2.0), (30.0, -5.0), 5])

    def test_a_block_without_an_axis_word_does_not_repeat_it(self):
        _parser, paths = self._parse("G00 X22. Z2.\nG92 X19.4 Z-20. F1.5\nF1.2")

        self.assertEqual(len(paths["thread"]), 1)

    def test_incremental_words_reach_the_cycle_too(self):
        _parser, paths = self._parse("G00 X22. Z2.\nG92 U-2.6 W-22. F1.5")

        self.assertEqual(paths["thread"], [[(19.4, 2.0), (19.4, -20.0), 2]])

    def test_a_taper_moves_the_entry_diameter_not_the_target(self):
        # R is the difference in radius over the taper, so it widens the entry
        # by twice itself in diameter and leaves the programmed end alone.
        _parser, paths = self._parse("G00 X22. Z2.\nG92 X19.4 Z-20. R-1. F1.5")

        self.assertEqual(paths["thread"], [[(17.4, 2.0), (19.4, -20.0), 2]])

    def test_the_taper_stays_modal_as_well(self):
        _parser, paths = self._parse(
            "G00 X22. Z2.\nG92 X19.4 Z-20. R-1. F1.5\nX19.1")

        self.assertEqual([segment[0][0] for segment in paths["thread"]], [17.4, 17.1])

    def test_a_thread_that_runs_into_the_chuck_is_flagged(self):
        # The whole point of drawing the cycle: every leg is a real move and
        # gets checked like one. Drawing nothing checked nothing.
        #
        # Three per pass, not one: the thread ends at Z-20, so the retract in X
        # and the return in Z both happen behind the face at Z-15 as well.
        _parser, paths = self._parse(chuck_z=-15.0)

        self.assertEqual(len(paths["collisions"]), 9)
        for segment in paths["thread"]:
            self.assertIn(segment, paths["collisions"])

    def test_a_cycle_with_nowhere_to_go_is_reported(self):
        parser, paths = self._parse("G00 X22. Z2.\nG92 X22. Z2. F1.5")

        self.assertEqual(paths["thread"], [])
        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_PASS"])


class GCodeParserBoxCycleTests(unittest.TestCase):
    """G90 and G94, the one-block turning and facing cycles of G-code system
    A. They were drawn as one rapid straight to the target, and the tool left
    standing there. Which legs are feeds is the usual description of the
    cycles, not checked against the 0i-TF manual."""

    def moves(self, code):
        parser = GCodeParser()
        paths = paths_of(parser, code)
        return parser, [(kind, paths[kind][index][:2]) for kind, index, _line in paths["order"]]

    def test_g90_is_rapid_in_cut_along_z_cut_out_and_rapid_back(self):
        parser, moves = self.moves("G00 X40. Z5.\nG90 X30. Z-20. F0.2")

        self.assertEqual(moves[1:], [
            ("rapid", [(40.0, 5.0), (30.0, 5.0)]),
            ("cut", [(30.0, 5.0), (30.0, -20.0)]),
            ("cut", [(30.0, -20.0), (40.0, -20.0)]),
            ("rapid", [(40.0, -20.0), (40.0, 5.0)]),
        ])
        self.assertEqual((parser.x, parser.z), (40.0, 5.0))     # back where it began
        self.assertEqual(parser.warnings, [])

    def test_a_g90_repeat_block_carries_only_the_next_x(self):
        _parser, moves = self.moves("G00 X40. Z5.\nG90 X36. Z-20. F0.2\nX32.\nX28.")

        cuts_along_z = [m[1] for m in moves if m[0] == "cut" and m[1][0][0] == m[1][1][0]]
        self.assertEqual(cuts_along_z, [[(36.0, 5.0), (36.0, -20.0)],
                                        [(32.0, 5.0), (32.0, -20.0)],
                                        [(28.0, 5.0), (28.0, -20.0)]])

    def test_g90_r_is_the_taper_in_radius(self):
        _parser, moves = self.moves("G00 X40. Z5.\nG90 X30. Z-20. R-2. F0.2")

        self.assertEqual(moves[2], ("cut", [(26.0, 5.0), (30.0, -20.0)]))

    def test_g94_is_rapid_in_z_cut_along_x_cut_out_and_rapid_back(self):
        parser, moves = self.moves("G00 X52. Z2.\nG94 X20. Z-2. F0.2\nZ-4.")

        self.assertEqual(moves[1:5], [
            ("rapid", [(52.0, 2.0), (52.0, -2.0)]),
            ("cut", [(52.0, -2.0), (20.0, -2.0)]),
            ("cut", [(20.0, -2.0), (20.0, 2.0)]),
            ("rapid", [(20.0, 2.0), (52.0, 2.0)]),
        ])
        # The repeat block carries only the next Z; X stays at Ø20.
        self.assertEqual(moves[6], ("cut", [(52.0, -4.0), (20.0, -4.0)]))
        self.assertEqual((parser.x, parser.z), (52.0, 2.0))

    def test_g00_cancels_the_cycle(self):
        _parser, moves = self.moves("G00 X40. Z5.\nG90 X30. Z-20. F0.2\nG00 X100.")

        self.assertEqual(moves[-1], ("rapid", [(40.0, 5.0), (100.0, 5.0)]))

    def test_a_cycle_entered_afresh_does_not_keep_the_last_ones_z(self):
        _parser, moves = self.moves("G00 X40. Z5.\nG90 X30. Z-20. F0.2\nG00 X40.\n"
                                    "G94 X20. Z-1. F0.2\nG00 X40. Z5.\nG90 X35.")

        # Without a Z of its own the last G90 has nowhere to go along Z: in
        # to Ø35 and out again, not down to the first cycle's Z-20.
        self.assertEqual(moves[-2:], [("rapid", [(40.0, 5.0), (35.0, 5.0)]),
                                      ("cut", [(35.0, 5.0), (40.0, 5.0)])])

    def test_a_cycle_with_nowhere_to_go_is_reported(self):
        parser, _moves = self.moves("G00 X40. Z5.\nG90 X40. Z5. F0.2")

        self.assertEqual([(w["code"], w["message"]) for w in parser.warnings],
                         [("CYCLE_NO_PASS", "G90 without a target — nothing to cut")])

    def test_g32_is_one_threading_pass_and_moves_the_tool(self):
        parser, moves = self.moves("G00 X19.4 Z3.\nG32 Z-20. F1.5\nG00 X25.")

        self.assertEqual(moves[1], ("thread", [(19.4, 3.0), (19.4, -20.0)]))
        self.assertEqual(moves[2], ("rapid", [(19.4, -20.0), (25.0, -20.0)]))
        self.assertEqual((parser.x, parser.z), (25.0, -20.0))


class GCodeParserProgramEndTests(unittest.TestCase):
    """The control stops at M30; the parser drew what followed, and a move
    behind M30 was reported as a chuck collision."""

    def test_only_executable_pause_words_reach_playback(self):
        parser = GCodeParser()
        parser.parse("(M00) ; M01\nM010\nN30M1\nm000\nM030\nM01")
        self.assertEqual({line: (stop.kind, stop.code) for line, stop in parser.stops.items()},
                         {3: ("optional", "M01"), 4: ("pause", "M00"), 5: ("end", "M30")})
        parser.parse("G00 X40.")
        self.assertFalse(parser.stops)

    def test_nothing_after_m30_is_drawn(self):
        parser = GCodeParser(chuck_z=-100.0)
        paths = paths_of(parser, "G00 X40. Z5.\nM30\nG01 X20. Z-150. F0.2")

        self.assertEqual(paths["cut"], [])
        self.assertEqual(paths["collisions"], [])
        self.assertEqual(parser.program_end, {"line": 2, "code": "M30", "x": 40.0, "z": 5.0})
        self.assertEqual([(w["line"], w["code"]) for w in parser.warnings],
                         [(3, "CODE_AFTER_END")])

    def test_the_tape_end_a_comment_or_a_blank_line_is_no_code(self):
        for ending in ("M30\n%", "M30\n\n", "M30\n(END)", "M30\n%\nG01 X1."):
            with self.subTest(ending=ending):
                parser = GCodeParser()
                paths_of(parser, "G00 X40. Z5.\n" + ending)

                self.assertEqual(parser.warnings, [])

    def test_m02_m99_and_run_together_words_end_it_too(self):
        for end, code in (("M02", "M02"), ("M2", "M02"), ("N100M30", "M30"), ("M030", "M30"),
                          ("M99", "M99")):
            with self.subTest(end=end):
                parser = GCodeParser()
                paths_of(parser, f"G00 X40. Z5.\n{end}\nG00 X60.")

                self.assertEqual(parser.program_end["code"], code)
                self.assertEqual(paths_of(parser)["rapid"], [[(40.0, 5.0), (40.0, 5.0), 1]])

    def test_what_only_looks_like_an_end_is_none(self):
        for text in ("M300", "M20", "(M30)", "G00 X40. ; M30"):
            with self.subTest(text=text):
                parser = GCodeParser()
                paths_of(parser, f"{text}\nG00 X60. Z5.")

                self.assertIsNone(parser.program_end)
                self.assertEqual(paths_of(parser)["rapid"][-1][1][0], 60.0)    # drawn on

    def test_a_move_on_the_m30_block_is_made_first(self):
        parser = GCodeParser()
        paths_of(parser, "G00 X100. Z100. M30")

        self.assertEqual(parser.program_end["z"], 100.0)


class GCodeParserRoughingExpansionTests(unittest.TestCase):
    """VC-13: G71/G72 expand into the passes they really cut."""

    # Ø52 stock, contour Ø20 to Z-10, a taper out to Ø30 and on to Z-30.
    ROUGHING = "\n".join([
        "G00 X52. Z2.",
        "G71 U1.5 R0.5",
        "G71 P100 Q200 U0.4 W0.1 F0.25",
        "N100 G01 X20. F0.15",
        "N110 Z-10.",
        "N120 X30. Z-15.",
        "N200 Z-30.",
    ])
    CYCLE_LINE = 3          # the block carrying P and Q

    def _parse(self, source=None):
        parser = GCodeParser(chuck_z=-100.0)
        return parser, paths_of(parser, self.ROUGHING if source is None else source)

    def _layers(self, paths):
        """Diameter of each roughing pass, in the order they are cut."""
        return [segment[0][0] for segment in paths["cut"]
                if segment[0][0] == segment[1][0]]

    def test_layers_step_down_by_twice_the_programmed_depth(self):
        # U1.5 on the first block is a depth in radius, so the diameter drops
        # by 3.0 a pass, starting one step below the Ø52 the tool sits at.
        _parser, paths = self._parse()

        self.assertEqual(self._layers(paths)[:4], [49.0, 46.0, 43.0, 40.0])

    def test_no_pass_cuts_into_the_finishing_allowance(self):
        _parser, paths = self._parse()

        for segment in paths["cut"]:
            for (x, _z) in segment[:2]:
                self.assertGreaterEqual(x, 20.4 - 1e-9)

    def test_a_pass_clear_of_the_contour_runs_its_whole_length(self):
        # Ø49 is wider than anything the contour reaches, so nothing stops it
        # before the far end -- Z-30 plus the W0.1 allowance.
        _parser, paths = self._parse()

        first = paths["cut"][0]
        self.assertEqual(first[0], (49.0, 2.0))
        self.assertAlmostEqual(first[1][1], -29.9, places=9)

    def test_a_pass_inside_the_contour_stops_on_it(self):
        # Ø28 meets the taper between (Ø20.4, Z-9.9) and (Ø30.4, Z-14.9):
        # 7.6 of the 10 mm rise, so 3.8 of the 5 mm run.
        _parser, paths = self._parse()

        stopped = [s for s in paths["cut"] if s[0][0] == 28.0][0]
        self.assertAlmostEqual(stopped[1][1], -13.7, places=9)

    def test_the_contour_blocks_stop_being_moves_of_their_own(self):
        # Between P and Q they describe a shape. Fanuc jumps past them once the
        # cycle is done, so every segment here belongs to the cycle block.
        _parser, paths = self._parse()

        lines = {segment[2] for segment in paths["cut"]}
        self.assertEqual(lines, {self.CYCLE_LINE})

    def test_the_cycle_ends_where_it_started(self):
        parser, _paths = self._parse()

        self.assertAlmostEqual(parser.x, 52.0)
        self.assertAlmostEqual(parser.z, 2.0)

    def test_the_cycle_finishes_along_the_roughed_contour(self):
        # Last three cuts: down the Ø20.4 face, out along the taper, then on
        # to the far end -- the finished shape with the allowance still on it.
        _parser, paths = self._parse()

        self.assertEqual(paths["cut"][-3:], [
            [(20.4, 2.1), (20.4, -9.9), self.CYCLE_LINE],
            [(20.4, -9.9), (30.4, -14.9), self.CYCLE_LINE],
            [(30.4, -14.9), (30.4, -29.9), self.CYCLE_LINE],
        ])

    def test_without_an_allowance_the_cycle_runs_onto_the_contour(self):
        _parser, paths = self._parse(
            self.ROUGHING.replace("U0.4 W0.1", "U0. W0."))

        self.assertEqual(paths["cut"][-1], [(30.0, -15.0), (30.0, -30.0),
                                            self.CYCLE_LINE])

    def test_an_arc_in_the_contour_stops_the_pass_on_the_curve(self):
        # Quarter circle from (Ø20, Z-10) to (Ø30, Z-15), centre (Ø20, Z-15).
        # At Ø28 the arc is sqrt(5^2 - 4^2) = 3 short of the centre in Z, so
        # the pass stops at Z-12, not at the Z-13 of the chord.
        source = "\n".join([
            "G00 X52. Z2.",
            "G71 U1.5 R0.5",
            "G71 P100 Q200 U0. W0. F0.25",
            "N100 G01 X20. F0.15",
            "N110 Z-10.",
            "N200 G03 X30. Z-15. R5.",
        ])
        _parser, paths = self._parse(source)

        stopped = [s for s in paths["cut"] if s[0][0] == 28.0][0]
        self.assertAlmostEqual(stopped[1][1], -12.0, places=2)

    def test_g72_steps_along_z_and_cuts_along_x(self):
        # Facing cycle: W1.0 is the depth, so the layers are 1 mm apart in Z
        # and each pass runs in X.
        # Like G71, the contour is written in the direction the cycle cuts --
        # for facing that is outside in, so the first block feeds to depth in Z
        # and the next one runs to the smallest diameter.
        source = "\n".join([
            "G00 X52. Z2.",
            "G72 W1.0 R0.5",
            "G72 P100 Q200 U0. W0. F0.25",
            "N100 G01 Z-4. F0.15",
            "N200 X20.",
        ])
        _parser, paths = self._parse(source)

        passes = [s for s in paths["cut"] if s[0][1] == s[1][1]]
        self.assertEqual([s[0][1] for s in passes[:3]], [1.0, 0.0, -1.0])
        for segment in passes[:3]:
            self.assertEqual(segment[0][0], 52.0)      # each pass runs in X
            self.assertEqual(segment[1][0], 20.0)

    def test_g72_escapes_at_45_degrees_at_feed(self):
        # R0.5, a radius: 0.5 back along Z, away from the face just cut, and
        # 0.5 out in X, which is 1.0 on the diameter. It went 0.5 on the
        # diameter, 0.25 of radius: 63 degrees, and as a rapid.
        source = "\n".join([
            "G00 X52. Z2.",
            "G72 W1.0 R0.5",
            "G72 P100 Q200 U0. W0. F0.25",
            "N100 G01 Z-4. F0.15",
            "N200 X20.",
        ])
        _parser, paths = self._parse(source)

        cuts = paths["cut"]
        self.assertEqual(cuts[0][:2], [(52.0, 1.0), (20.0, 1.0)])
        self.assertEqual(cuts[1][:2], [(20.0, 1.0), (21.0, 1.5)])
        self.assertNotIn([(20.0, 1.0), (21.0, 1.5)], [s[:2] for s in paths["rapid"]])

    def test_a_bore_that_ends_at_the_start_diameter_is_roughed(self):
        # Issue #4: U-0.4 moves the last contour point from Ø20 to Ø19.6, below
        # the start, and the bore was taken for outside turning: no passes.
        source = "\n".join([
            "G00 X20. Z2.",
            "G71 U1.5 R0.5",
            "G71 P10 Q20 U-0.4 W0.1 F0.2",
            "N10 G00 X40.",
            "G01 Z-15.",
            "X30. Z-20.",
            "Z-30.",
            "N20 X20.",
        ])
        parser, paths = self._parse(source)

        # Six passes outwards, then the two diameters of the contour itself.
        self.assertEqual(self._layers(paths),
                         [23.0, 26.0, 29.0, 32.0, 35.0, 38.0, 39.6, 29.6])
        # Ø32 meets the taper between (Ø39.6, Z-14.9) and (Ø29.6, Z-19.9):
        # 7.6 of the 10 mm fall, so 3.8 of the 5 mm run.
        stopped = [s for s in paths["cut"] if s[0][0] == 32.0][0]
        self.assertAlmostEqual(stopped[1][1], -18.7, places=9)
        self.assertEqual(parser.warnings, [])

    def test_a_groove_that_begins_at_the_stock_diameter_is_roughed_inwards(self):
        # Type II. U0.4 puts the first contour point at Ø50.4, above the start:
        # the direction must not be read off the shifted contour. At Ø50 the
        # first point is level with the start, and the next one decides.
        for start, layers in ((50.2, [47.2, 44.2, 41.2]), (50.0, [47.0, 44.0, 41.0])):
            with self.subTest(start=start):
                _parser, paths = self._parse("\n".join([
                    f"G00 X{start} Z2.",
                    "G71 U1.5 R0.5",
                    "G71 P10 Q20 U0.4 W0.1 F0.2",
                    "N10 G00 X50. Z-10.",
                    "G01 X40. Z-15.",
                    "Z-25.",
                    "N20 X50. Z-30.",
                ]))

                found = self._layers(paths)
                self.assertEqual(len(found), 4)      # and the groove's bottom
                for diameter, expected in zip(found, layers + [40.4]):
                    self.assertAlmostEqual(diameter, expected, places=9)

    def test_g72_towards_the_face_is_roughed_when_it_ends_at_the_start(self):
        # The same in Z: the cycle starts behind the shoulder at Z-50 and steps
        # towards the face, and W-0.1 moves the last contour point to Z-50.1.
        _parser, paths = self._parse("\n".join([
            "G00 X52. Z-50.",
            "G72 W2.0 R0.5",
            "G72 P10 Q20 U0.4 W-0.1 F0.2",
            "N10 G00 Z-20.",
            "G01 X40.",
            "Z-30.",
            "X20.",
            "N20 Z-50.",
        ]))

        levels = [s[0][1] for s in paths["cut"] if s[0][1] == s[1][1]]
        self.assertEqual(levels, [float(z) for z in range(-48, -20, 2)] + [-20.1, -30.1])

    def test_a_cycle_without_a_depth_of_cut_is_reported(self):
        parser, paths = self._parse(
            self.ROUGHING.replace("G71 U1.5 R0.5\n", ""))

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_DEPTH"])
        # ...and the contour is still drawn, rather than vanishing with it.
        self.assertEqual(len(paths["cut"]), 4)

    def test_block_numbers_that_name_nothing_are_reported(self):
        parser, paths = self._parse(
            self.ROUGHING.replace("P100 Q200", "P900 Q950"))

        self.assertEqual([w["code"] for w in parser.warnings],
                         ["CYCLE_BLOCKS_MISSING"])
        self.assertEqual(len(paths["cut"]), 4)

    def test_the_cycle_is_checked_against_the_chuck(self):
        parser = GCodeParser(chuck_z=-20.0)

        paths = paths_of(parser, self.ROUGHING)

        self.assertTrue(paths["collisions"])
        for segment in paths["collisions"]:
            self.assertLess(min(segment[0][1], segment[1][1]), -20.0)


class GCodeParserStockTests(unittest.TestCase):
    """The blank is stated in a comment, never inferred from the toolpath."""

    def stock(self, code):
        return paths_of(GCodeParser(), code)["stock"]

    def test_a_stock_comment_gives_diameter_and_length(self):
        self.assertEqual(self.stock("(STOCK D40 L50)\nG00 X10. Z2."),
                         {'diameter': 40.0, 'length': 50.0, 'z_front': 0.0})

    def test_z_moves_the_front_face(self):
        self.assertEqual(self.stock("(STOCK D40 L50 Z0.5)")['z_front'], 0.5)

    def test_the_words_may_come_in_any_order_and_any_case(self):
        stock = self.stock("(stock l50 d40.5)")

        self.assertEqual((stock['diameter'], stock['length']), (40.5, 50.0))

    def test_no_comment_means_no_stock(self):
        self.assertIsNone(self.stock("G00 X10. Z2."))

    def test_a_toolpath_does_not_conjure_a_stock(self):
        # Cutting at diameter 40 says nothing about the blank it came from.
        self.assertIsNone(self.stock("G00 X40. Z2.\nG01 Z-30. F0.2"))

    def test_a_comment_that_merely_mentions_stock_is_not_a_definition(self):
        self.assertIsNone(self.stock("(Material C45, STOCK D40 L50, REV A)"))

    def test_a_missing_or_non_positive_size_is_no_stock(self):
        for body in ("(STOCK)", "(STOCK D40)", "(STOCK L50)",
                     "(STOCK D0 L50)", "(STOCK D40 L-5)"):
            with self.subTest(body):
                self.assertIsNone(self.stock(body))

    def test_the_first_valid_definition_wins(self):
        stock = self.stock("(STOCK D40)\n(STOCK D30 L20)\n(STOCK D99 L99)")

        self.assertEqual((stock['diameter'], stock['length']), (30.0, 20.0))

    def test_the_comment_moves_nothing(self):
        self.assertEqual(all_segments(paths_of(GCodeParser(), "(STOCK D40 L50 Z0.5)")), [])


class GCodeParserOrderTests(unittest.TestCase):
    """A playback needs the moves in the order they happened.

    The path lists keep the order within a kind and lose it across kinds, and a
    cycle files dozens of moves under one line.
    """

    REFERENCE = os.path.join(os.path.dirname(__file__), "fixtures", "reference.nc")

    def test_moves_are_listed_in_program_order_across_kinds(self):
        paths = paths_of(GCodeParser(), "\n".join([
            "G00 X30. Z0.",
            "G01 X30. Z-5. F0.2",
            "G02 X40. Z-10. R5.",
            "G00 X50.",
        ]))

        self.assertEqual(paths["order"], [("rapid", 0, 1), ("cut", 0, 2),
                                          ("arc", 0, 3), ("rapid", 1, 4)])

    def test_every_recorded_move_is_listed_once_under_its_own_line(self):
        with open(self.REFERENCE, "r", encoding="utf-8") as handle:
            paths = paths_of(GCodeParser(chuck_z=-45.0), handle.read())

        for kind in ("rapid", "cut", "arc"):
            listed = [(index, line) for k, index, line in paths["order"] if k == kind]
            own = [(index, item["line"] if kind == "arc" else item[2])
                   for index, item in enumerate(paths[kind])]
            self.assertEqual(listed, own, kind)

    def test_a_cycle_files_its_moves_under_the_cycle_line_in_order(self):
        paths = paths_of(GCodeParser(chuck_z=-100.0), GCodeParserCycleTests.ROUGHING)

        in_cycle = [kind for kind, _index, line in paths["order"] if line == 4]

        self.assertGreater(len(in_cycle), 2)
        # A pass starts with a rapid onto the layer, then cuts.
        self.assertEqual(in_cycle[:2], ["rapid", "cut"])

    def test_the_contour_blocks_of_a_cycle_are_listed_as_skipped(self):
        paths = paths_of(GCodeParser(chuck_z=-100.0), GCodeParserCycleTests.ROUGHING)

        self.assertEqual(paths["skipped"], frozenset({5, 6, 7, 8}))

    def test_a_program_without_a_cycle_skips_nothing(self):
        self.assertEqual(paths_of(GCodeParser(), "G00 X10. Z2.")["skipped"], frozenset())

    def test_a_cycle_that_cannot_be_expanded_skips_nothing(self):
        # Its contour blocks are then all there is to draw.
        paths = paths_of(GCodeParser(), "G00 X52. Z2.\nG71 U1.0 R0.5\n"
                                    "G71 P100 Q200 U0.3 W0.1 F0.25")

        self.assertEqual(paths["skipped"], frozenset())


class GCodeParserFinishingCycleTests(unittest.TestCase):
    """G70 runs the roughed contour once more, exactly as programmed."""

    # ROUGHING is lines 1-8; the cycle is on line 4 and G70 is line 9. The tool
    # is back at X52 Z0 when G70 is called -- where the G71 started.
    FINISHING = GCodeParserCycleTests.ROUGHING + "\nG70 P100 Q200"
    CALL = 9

    def parse(self, code=None, chuck_z=-100.0):
        parser = GCodeParser(chuck_z=chuck_z)
        paths = paths_of(parser, self.FINISHING if code is None else code)
        return parser, paths

    @staticmethod
    def moves_of(paths, line):
        """(kind, start, end) of every move filed under `line`, in order."""
        return [(kind, paths[kind][index][0], paths[kind][index][1])
                for kind, index, filed in paths["order"] if filed == line]

    def test_it_goes_to_the_contour_follows_it_and_comes_back(self):
        _parser, paths = self.parse()

        self.assertEqual(self.moves_of(paths, self.CALL), [
            ("rapid", (52.0, 0.0), (20.0, 0.0)),
            ("finish", (20.0, 0.0), (20.0, -10.0)),
            ("finish", (20.0, -10.0), (50.0, -10.0)),
            ("finish", (50.0, -10.0), (50.0, -30.0)),
            ("rapid", (50.0, -30.0), (52.0, 0.0)),
        ])

    def test_the_contour_is_run_without_the_roughing_allowance(self):
        # The G71 above has U0.3 W0.1. What it left standing is what G70 cuts,
        # so G70 itself must not offset the contour by it.
        _parser, paths = self.parse()

        run = [m for m in self.moves_of(paths, self.CALL) if m[0] == "finish"]

        self.assertEqual(run[0][2], (20.0, -10.0))
        self.assertEqual(run[-1][2], (50.0, -30.0))

    def test_the_tool_ends_where_the_cycle_was_called(self):
        parser, _paths = self.parse()

        self.assertEqual((parser.x, parser.z), (52.0, 0.0))

    def test_the_block_after_it_is_measured_from_the_start_point(self):
        _parser, paths = self.parse(self.FINISHING + "\nG00 X100.")

        last = paths["rapid"][-1]

        self.assertEqual((last[0], last[1], last[2]), ((52.0, 0.0), (100.0, 0.0), 10))

    def test_it_is_a_cycle_call_and_not_a_motion_mode(self):
        parser, _paths = self.parse(self.FINISHING + "\nX60.")

        self.assertEqual(parser.cycle, "G70")
        # X60. after the cycle is an ordinary rapid or cut again, not a G70 move.
        self.assertEqual(parser.mode, "G01")

    def test_it_skips_no_lines_of_its_own(self):
        # G71 already stepped past the contour blocks; G70 adds none.
        _parser, paths = self.parse()

        self.assertEqual(paths["skipped"], frozenset({5, 6, 7, 8}))

    def test_where_no_roughing_cycle_ran_the_contour_blocks_are_ordinary_blocks(self):
        # Without a G71 nothing steps past them, so they run as they would on
        # the control -- and G70 runs them once more.
        code = "\n".join([
            "G00 X52. Z0.",
            "G70 P10 Q20",
            "N10 G01 X20. F0.15",
            "N20 Z-10.",
        ])

        _parser, paths = self.parse(code)

        self.assertEqual(paths["skipped"], frozenset())
        self.assertTrue([m for m in self.moves_of(paths, 3) if m[0] == "cut"])
        self.assertTrue([m for m in self.moves_of(paths, 2) if m[0] == "finish"])

    def test_an_arc_in_the_contour_is_followed_along_the_curve(self):
        code = "\n".join([
            "G00 X40. Z2.",
            "G70 P10 Q30",
            "N10 G00 X30. Z0.",
            "N20 G02 X40. Z-5. R5.",
            "N30 G01 Z-10.",
        ])

        _parser, paths = self.parse(code)
        cuts = [m for m in self.moves_of(paths, 2) if m[0] == "finish"]

        # Chorded it would be the arc's single straight line plus the Z move.
        self.assertGreater(len(cuts), 3)
        # And the run ends where the contour does.
        self.assertEqual(cuts[-1][2], (40.0, -10.0))

    def test_it_is_checked_against_the_chuck(self):
        _parser, paths = self.parse(chuck_z=-20.0)

        self.assertIn(self.CALL, [segment[2] for segment in paths["collisions"]])

    def test_blocks_that_are_not_in_the_program_draw_nothing_and_warn(self):
        parser, paths = self.parse("G00 X52. Z2.\nG70 P100 Q200")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_BLOCKS_MISSING"])
        self.assertEqual(paths["finish"], [])
        self.assertEqual((parser.x, parser.z), (52.0, 2.0))

    def test_without_p_and_q_there_is_nothing_to_run(self):
        parser, paths = self.parse("G00 X52. Z2.\nG70")

        self.assertEqual(paths["finish"], [])
        self.assertEqual(len(paths["rapid"]), 1)
        self.assertEqual(parser.cycle, "G70")

    def test_calling_it_twice_runs_the_contour_twice_from_the_same_start(self):
        _parser, paths = self.parse(self.FINISHING + "\nG70 P100 Q200")

        first, second = self.moves_of(paths, 9), self.moves_of(paths, 10)

        self.assertEqual(len(first), 5)
        # The cycle returned to its start, so the second call begins there too
        # and makes exactly the same moves.
        self.assertEqual(second, first)

    def test_its_moves_are_filed_in_order_under_the_call(self):
        _parser, paths = self.parse()

        kinds = [kind for kind, _index, line in paths["order"] if line == self.CALL]

        self.assertEqual(kinds, ["rapid", "finish", "finish", "finish", "rapid"])


class GCodeParserMultiPassThreadTests(unittest.TestCase):
    """G76: two blocks, and the control works the passes out itself.

    The depths are worked out here from the rule, not read back from a run:
    the depth after n passes is first * sqrt(n), no pass adds less than dmin,
    the roughing stops short of the full height by the allowance, and the
    finishing passes cut the full height.
    """

    # M20x2, external: crest Ø20, root Ø17.4, so a thread height of 1.3 (radius).
    # First cut 0.4, never less than 0.1 a pass, 0.05 left for the finishing.
    SETUP = "G00 X24. Z2.\nG76 P010060 Q100 R0.05\n"
    THREAD = "G76 X17.4 Z-30. P1300 Q400 F2."
    SECOND_BLOCK = 3   # the block that cuts

    def parse(self, code=None, chuck_z=-100.0):
        parser = GCodeParser(chuck_z=chuck_z)
        paths = paths_of(parser, self.SETUP + self.THREAD if code is None else code)
        return parser, paths

    @staticmethod
    def passes(paths, line=3):
        """The cut of every pass, in order."""
        return [s for s in paths["thread"] if s[2] == line]

    @staticmethod
    def depth_of(cut, crest=20.0):
        """How deep a pass goes, measured from the crest, as a radius."""
        return (crest - cut[1][0]) / 2.0

    def test_the_passes_get_shallower_and_then_settle_at_the_minimum(self):
        _parser, paths = self.parse()

        depths = [self.depth_of(c) for c in self.passes(paths)]

        expected = [
            0.4,                          # first * sqrt(1)
            0.4 * math.sqrt(2),           # 0.5657
            0.4 * math.sqrt(3),           # 0.6928
            0.4 * math.sqrt(4),           # 0.8
            # The next step would be 0.4*(sqrt(5)-2) = 0.094, under the 0.1
            # minimum, so from here it is 0.1 a pass.
            0.9, 1.0, 1.1, 1.2,
            1.25,                         # height 1.3 less the 0.05 allowance
            1.3,                          # the finishing pass, full height
        ]
        self.assertEqual(len(depths), len(expected))
        for got, want in zip(depths, expected):
            self.assertAlmostEqual(got, want, places=9)

    def test_the_finishing_passes_are_cut_at_the_full_height(self):
        _parser, paths = self.parse("G00 X24. Z2.\nG76 P030060 Q100 R0.05\n" + self.THREAD)

        last_three = [c[1][0] for c in self.passes(paths)[-3:]]

        for got in last_three:
            self.assertAlmostEqual(got, 17.4, places=9)       # the root diameter

    def test_the_roughing_leaves_the_allowance(self):
        _parser, paths = self.parse("G00 X24. Z2.\nG76 P010060 Q100 R0.2\n" + self.THREAD)

        depths = [self.depth_of(c) for c in self.passes(paths)]

        self.assertAlmostEqual(depths[-2], 1.3 - 0.2, places=9)   # last roughing pass
        self.assertAlmostEqual(depths[-1], 1.3, places=9)         # finishing

    def test_each_pass_is_four_moves_and_only_the_second_cuts(self):
        # No allowance here, so Q1300 -- the whole height -- is one cut.
        _parser, paths = self.parse("G00 X24. Z2.\nG76 P010060 Q100 R0.\n"
                                    "G76 X17.4 Z-30. P1300 Q1300 F2.")

        first_pass = [(kind, paths[kind][i][0], paths[kind][i][1])
                      for kind, i, line in paths["order"] if line == 3][:4]

        # X = 20 - 2*1.3 = 17.4.
        self.assertEqual(first_pass, [
            ("rapid", (24.0, 2.0), (17.4, 2.0)),       # feed in
            ("thread", (17.4, 2.0), (17.4, -30.0)),       # the thread
            ("rapid", (17.4, -30.0), (24.0, -30.0)),   # retract
            ("rapid", (24.0, -30.0), (24.0, 2.0)),     # back to the start
        ])

    def test_the_passes_are_thread_passes_and_not_ordinary_cuts(self):
        # Every pass is a straight line along Z, which in the colour of a cut
        # reads as turning. They are their own kind, as a G70's run is.
        _parser, paths = self.parse()

        self.assertEqual(len(paths["thread"]), 10)
        self.assertEqual(paths["cut"], [])

    def test_the_tool_ends_where_the_cycle_began(self):
        parser, _paths = self.parse()

        self.assertEqual((parser.x, parser.z), (24.0, 2.0))

    def test_the_first_block_moves_nothing_and_skips_nothing(self):
        _parser, paths = self.parse()

        self.assertEqual([m for m in paths["order"] if m[2] == 2], [])
        self.assertEqual(paths["skipped"], frozenset())

    def test_all_the_moves_are_filed_under_the_cutting_block_in_order(self):
        _parser, paths = self.parse()

        kinds = [kind for kind, _i, line in paths["order"] if line == self.SECOND_BLOCK]

        self.assertEqual(kinds, ["rapid", "thread", "rapid", "rapid"] * 10)

    def test_a_value_without_a_decimal_point_is_in_thousandths_of_a_millimetre(self):
        # Q350 is 0.35 mm and P1226 is 1.226 mm; with a point they are millimetres.
        bare = self.parse("G00 X24. Z2.\nG76 P010060 Q100 R0.05\nG76 X17.4 Z-30. P1226 Q350 F2.")[1]
        pointed = self.parse("G00 X24. Z2.\nG76 P010060 Q0.1 R0.05\nG76 X17.4 Z-30. P1.226 Q0.35 F2.")[1]

        self.assertEqual(self.passes(bare), self.passes(pointed))
        self.assertAlmostEqual(self.depth_of(self.passes(bare)[0], crest=17.4 + 2 * 1.226), 0.35, places=9)

    def test_a_point_at_the_end_still_means_millimetres(self):
        # Q1. is 1 mm, as Q1000 is. Read as Q1 -- a thousandth -- it asked for
        # the pass limit instead of a two-pass thread.
        trailing = self.parse("G00 X24. Z2.\nG76 P010060 Q100 R0.\nG76 X17.4 Z-30. P1300 Q1. F2.")
        bare = self.parse("G00 X24. Z2.\nG76 P010060 Q100 R0.\nG76 X17.4 Z-30. P1300 Q1000 F2.")

        self.assertEqual(trailing[0].warnings, [])
        self.assertEqual(self.passes(trailing[1]), self.passes(bare[1]))

    def test_the_first_block_stays_in_force_for_the_next_thread(self):
        two_threads = (self.SETUP + self.THREAD + "\n"
                       "G76 X17.4 Z-30. P1300 Q400 F2.")

        _parser, paths = self.parse(two_threads)

        self.assertEqual([self.depth_of(c) for c in self.passes(paths, 4)],
                         [self.depth_of(c) for c in self.passes(paths, 3)])

    def test_without_a_first_block_the_passes_follow_the_rule_alone(self):
        # No minimum, no allowance, one finishing pass: depth first*sqrt(n) up
        # to 1.3 -- n = 11, since 0.4*sqrt(10) = 1.265 is still short of it --
        # and then the finishing pass.
        _parser, paths = self.parse("G00 X24. Z2.\n" + self.THREAD)

        depths = [self.depth_of(c) for c in self.passes(paths, 2)]

        self.assertEqual(len(depths), 12)
        self.assertAlmostEqual(depths[9], 0.4 * math.sqrt(10), places=9)
        self.assertAlmostEqual(depths[-2], 1.3, places=9)
        self.assertAlmostEqual(depths[-1], 1.3, places=9)

    def test_the_run_out_leaves_the_thread_at_45_degrees(self):
        # r = 10 is one lead, 2 mm: the cut stops 2 mm short of the end and the
        # last stretch climbs 2 mm of radius while it moves 2 mm along Z.
        _parser, paths = self.parse("G00 X24. Z2.\nG76 P011060 Q100 R0.\n"
                                    "G76 X17.4 Z-30. P1300 Q1300 F2.")

        first_pass = [paths["thread"][0], paths["thread"][1]]

        self.assertEqual(first_pass[0][:2], [(17.4, 2.0), (17.4, -28.0)])
        self.assertEqual(first_pass[1][:2], [(17.4, -28.0), (21.4, -30.0)])

    def test_the_run_out_never_climbs_past_the_start(self):
        # A huge run-out is cut down to the thread's own length, and the climb
        # stops at the start diameter rather than going beyond it.
        _parser, paths = self.parse("G00 X24. Z2.\nG76 P019960 Q100 R0.\n"
                                    "G76 X17.4 Z-30. P1300 Q1300 F5.")

        for cut in paths["thread"]:
            self.assertLessEqual(max(cut[0][0], cut[1][0]), 24.0 + 1e-9)

    def test_an_internal_thread_feeds_outwards(self):
        # Start Ø12, root Ø16: a bore. The crest is a full height inside the
        # root, 16 - 2*0.6 = 14.8, and each pass goes deeper = larger.
        _parser, paths = self.parse("G00 X12. Z2.\nG76 P010060 Q100 R0.\n"
                                    "G76 X16. Z-20. P600 Q300 F1.")

        ends = [c[1][0] for c in self.passes(paths)]

        expected = [
            14.8 + 2 * 0.3,                       # first * sqrt(1)
            14.8 + 2 * 0.3 * math.sqrt(2),
            14.8 + 2 * (0.3 * math.sqrt(2) + 0.1),  # 0.3*(sqrt(3)-sqrt(2)) = 0.095 < 0.1
            16.0,                                 # 0.6 reached, capped
            16.0,                                 # finishing
        ]
        self.assertEqual(len(ends), len(expected))
        for got, want in zip(ends, expected):
            self.assertAlmostEqual(got, want, places=9)

    def test_a_taper_makes_the_start_of_the_thread_wider(self):
        # R is the difference in radius from start to end, as in G92.
        _parser, paths = self.parse("G00 X24. Z2.\nG76 P010060 Q100 R0.\n"
                                    "G76 X17.4 Z-30. R1.5 P1300 Q1300 F2.")

        start, end = paths["thread"][0][0], paths["thread"][0][1]

        self.assertAlmostEqual(start[0], 17.4 + 2 * 1.5, places=9)
        self.assertEqual(start[1], 2.0)
        self.assertEqual(end, (17.4, -30.0))

    def test_u_and_w_are_measured_from_the_start(self):
        absolute = self.parse(self.SETUP + self.THREAD)[1]
        relative = self.parse(self.SETUP + "G76 U-6.6 W-32. P1300 Q400 F2.")[1]

        for got, want in zip(self.passes(relative), self.passes(absolute)):
            self.assertAlmostEqual(got[1][0], want[1][0], places=9)
            self.assertEqual(got[1][1], want[1][1])

    def test_it_is_checked_against_the_chuck(self):
        _parser, paths = self.parse(chuck_z=-20.0)

        self.assertIn(self.SECOND_BLOCK, [s[2] for s in paths["collisions"]])

    def test_without_a_thread_height_nothing_is_cut(self):
        parser, paths = self.parse(self.SETUP + "G76 X17.4 Z-30. Q400 F2.")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_DEPTH"])
        self.assertEqual(paths["thread"], [])

    def test_without_a_first_depth_nothing_is_cut(self):
        parser, paths = self.parse(self.SETUP + "G76 X17.4 Z-30. P1300 F2.")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_DEPTH"])
        self.assertEqual(paths["thread"], [])

    def test_a_thread_that_ends_where_it_starts_is_a_warning(self):
        parser, paths = self.parse(self.SETUP + "G76 X24. Z-30. P1300 Q400 F2.")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_PASS"])
        self.assertEqual(paths["thread"], [])

    def test_a_first_cut_of_one_micron_stops_at_the_limit_and_says_so(self):
        parser, paths = self.parse("G00 X24. Z2.\nG76 P010060 Q0 R0.\n"
                                   "G76 X17.4 Z-30. P1300 Q1 F2.")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_TOO_MANY_PASSES"])
        self.assertEqual(len(paths["thread"]), 200)

    def test_a_minimum_cut_keeps_the_pass_count_down(self):
        # The same one-micron first cut as above, but the first block sets 0.1
        # as the least a pass may add: roughing to 1.25 is then 13 passes of at
        # most 0.1, and one finishing pass makes 14 -- no limit is reached.
        parser, paths = self.parse(self.SETUP + "G76 X17.4 Z-30. P1300 Q1 F2.")

        self.assertEqual(parser.warnings, [])
        self.assertEqual(len(self.passes(paths)), 14)

    def test_it_is_a_cycle_call_and_not_a_motion_mode(self):
        parser, paths = self.parse(self.SETUP + self.THREAD + "\nG00 X30.")

        self.assertEqual(parser.cycle, "G76")
        # The block after it is an ordinary rapid again, from the start point.
        self.assertEqual(paths["rapid"][-1][:2], [(24.0, 2.0), (30.0, 2.0)])


class GCodeParserGroovingTests(unittest.TestCase):
    """G75: peck in X to the groove bottom, step along Z, peck again.

    Every expected position is worked out here from the program text. P and Q
    without a decimal point are thousandths of a millimetre, P is a radius,
    and the return e from the first block is drawn as a radius as well.
    """

    # From Ø32 at Z-10 down to Ø26: 3.0 of radius, 1.0 a peck, 0.5 back
    # after each peck -- 1.0 on the diameter.
    SINGLE = "G00 X32. Z-10.\nG75 R0.5\nG75 X26. P1000 F0.05"
    CUTTING_BLOCK = 3

    def parse(self, code=None, chuck_z=-100.0):
        parser = GCodeParser(chuck_z=chuck_z)
        paths = paths_of(parser, self.SINGLE if code is None else code)
        return parser, paths

    @staticmethod
    def moves(paths, line=3):
        """Every move of the cycle, in order, as (kind, start, end)."""
        return [(kind, paths[kind][i][0], paths[kind][i][1])
                for kind, i, at in paths["order"] if at == line]

    def test_a_single_groove_pecks_to_the_bottom_and_goes_back_out(self):
        _parser, paths = self.parse()

        self.assertEqual(self.moves(paths), [
            ("cut", (32.0, -10.0), (30.0, -10.0)),     # first peck, 1.0 deep
            ("rapid", (30.0, -10.0), (31.0, -10.0)),   # back 0.5
            ("cut", (31.0, -10.0), (28.0, -10.0)),     # through the 0.5, then 1.0
            ("rapid", (28.0, -10.0), (29.0, -10.0)),
            ("cut", (29.0, -10.0), (26.0, -10.0)),     # the bottom
            ("rapid", (26.0, -10.0), (32.0, -10.0)),   # out to the start
        ])

    def test_a_wide_groove_steps_along_z_and_the_last_step_is_shorter(self):
        # Z-20 to Z-27 in steps of 3.0: plunges at -20, -23, -26, and the last
        # at -27, one millimetre on. P1.5 reaches Ø26 in two pecks.
        _parser, paths = self.parse("G00 X32. Z-20.\nG75 R0.5\nG75 X26. Z-27. P1500 Q3000 F0.05")

        bottoms = [end[1] for kind, _start, end in self.moves(paths)
                   if kind == "cut" and end[0] == 26.0]
        steps = [(start, end) for kind, start, end in self.moves(paths)
                 if kind == "rapid" and start[0] == end[0] == 32.0]

        self.assertEqual(bottoms, [-20.0, -23.0, -26.0, -27.0])
        self.assertEqual(steps, [
            ((32.0, -20.0), (32.0, -23.0)),
            ((32.0, -23.0), (32.0, -26.0)),
            ((32.0, -26.0), (32.0, -27.0)),
            ((32.0, -27.0), (32.0, -20.0)),   # and back to the start
        ])

    def test_the_tool_ends_where_the_cycle_began(self):
        parser, _paths = self.parse("G00 X32. Z-20.\nG75 R0.5\nG75 X26. Z-27. P1500 Q3000 F0.05")

        self.assertEqual((parser.x, parser.z), (32.0, -20.0))

    def test_the_pecks_are_cuts_and_everything_else_is_rapid(self):
        _parser, paths = self.parse()

        self.assertEqual([kind for kind, _s, _e in self.moves(paths)],
                         ["cut", "rapid", "cut", "rapid", "cut", "rapid"])
        self.assertEqual(paths["thread"], [])
        self.assertEqual(paths["finish"], [])

    def test_the_return_never_goes_past_the_start(self):
        # A 5 mm return after a 1 mm peck would leave the work; it stops at Ø32.
        _parser, paths = self.parse("G00 X32. Z-10.\nG75 R5.\nG75 X26. P1000 F0.05")

        for _kind, start, end in self.moves(paths):
            self.assertLessEqual(max(start[0], end[0]), 32.0)
        self.assertEqual(self.moves(paths)[1], ("rapid", (30.0, -10.0), (32.0, -10.0)))

    def test_without_a_first_block_the_pecks_follow_on_without_a_return(self):
        # The return then comes from a machine parameter that is not known
        # here, so none is drawn: the pecks run one into the next.
        _parser, paths = self.parse("G00 X32. Z-10.\nG75 X26. P1000 F0.05", )

        self.assertEqual(self.moves(paths, 2), [
            ("cut", (32.0, -10.0), (30.0, -10.0)),
            ("cut", (30.0, -10.0), (28.0, -10.0)),
            ("cut", (28.0, -10.0), (26.0, -10.0)),
            ("rapid", (26.0, -10.0), (32.0, -10.0)),
        ])

    def test_the_first_block_stays_in_force_for_the_next_groove(self):
        _parser, paths = self.parse(self.SINGLE + "\nG75 X26. P1000 F0.05")

        self.assertEqual([m[1:] for m in self.moves(paths, 4)],
                         [m[1:] for m in self.moves(paths, 3)])

    def test_a_value_without_a_decimal_point_is_in_thousandths_of_a_millimetre(self):
        bare = self.parse("G00 X32. Z-20.\nG75 R500\nG75 X26. Z-27. P1500 Q3000 F0.05")[1]
        pointed = self.parse("G00 X32. Z-20.\nG75 R0.5\nG75 X26. Z-27. P1.5 Q3. F0.05")[1]

        self.assertEqual(self.moves(bare), self.moves(pointed))

    def test_an_internal_groove_pecks_outwards(self):
        # A bore at Ø20, groove bottom Ø24: two pecks of 1.0, a return of 0.5
        # between them that goes back towards the centre line.
        _parser, paths = self.parse("G00 X20. Z-5.\nG75 R0.5\nG75 X24. P1000 F0.05")

        self.assertEqual(self.moves(paths), [
            ("cut", (20.0, -5.0), (22.0, -5.0)),
            ("rapid", (22.0, -5.0), (21.0, -5.0)),
            ("cut", (21.0, -5.0), (24.0, -5.0)),
            ("rapid", (24.0, -5.0), (20.0, -5.0)),
        ])

    def test_u_and_w_are_measured_from_the_start(self):
        absolute = self.parse("G00 X32. Z-20.\nG75 R0.5\nG75 X26. Z-27. P1500 Q3000 F0.05")[1]
        relative = self.parse("G00 X32. Z-20.\nG75 R0.5\nG75 U-6. W-7. P1500 Q3000 F0.05")[1]

        self.assertEqual(self.moves(relative), self.moves(absolute))

    def test_the_relief_at_the_bottom_is_not_drawn(self):
        # Its direction is not settled by the sources this was built from, so
        # it changes nothing -- and the README says so.
        without = self.parse()[1]
        with_relief = self.parse("G00 X32. Z-10.\nG75 R0.5\nG75 X26. P1000 R0.2 F0.05")[1]

        self.assertEqual(self.moves(with_relief), self.moves(without))

    def test_it_is_checked_against_the_chuck(self):
        _parser, paths = self.parse("G00 X32. Z-20.\nG75 R0.5\nG75 X26. Z-27. P1500 Q3000 F0.05",
                                    chuck_z=-25.0)

        self.assertIn(self.CUTTING_BLOCK, [s[2] for s in paths["collisions"]])

    def test_without_a_peck_depth_nothing_is_cut(self):
        parser, paths = self.parse("G00 X32. Z-10.\nG75 R0.5\nG75 X26. F0.05")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_DEPTH"])
        self.assertEqual(paths["cut"], [])

    def test_a_z_move_without_a_step_cuts_nothing(self):
        parser, paths = self.parse("G00 X32. Z-20.\nG75 R0.5\nG75 X26. Z-27. P1500 F0.05")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_PASS"])
        self.assertEqual(paths["cut"], [])

    def test_a_groove_without_depth_is_a_warning(self):
        parser, paths = self.parse("G00 X32. Z-20.\nG75 R0.5\nG75 X32. Z-27. P1500 Q3000 F0.05")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_PASS"])
        self.assertEqual(paths["cut"], [])

    def test_a_peck_of_one_micron_stops_at_the_limit_and_says_so(self):
        # 3 mm of radius in pecks of 0.001 is 3000 pecks. The first 1000 are
        # drawn, which reach Ø32 - 2*1.0 = Ø30 -- and not the bottom.
        parser, paths = self.parse("G00 X32. Z-10.\nG75 X26. P1 F0.05")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_TOO_MANY_PASSES"])
        self.assertEqual(len(paths["cut"]), 1000)
        self.assertAlmostEqual(paths["cut"][-1][1][0], 30.0, places=9)
        self.assertEqual(paths["rapid"][-1][1], (32.0, -10.0))

    def test_the_first_block_moves_nothing(self):
        _parser, paths = self.parse()

        self.assertEqual(self.moves(paths, 2), [])

    def test_it_is_a_cycle_call_and_not_a_motion_mode(self):
        parser, paths = self.parse(self.SINGLE + "\nG00 X40.")

        self.assertEqual(parser.cycle, "G75")
        self.assertEqual(paths["rapid"][-1][:2], [(32.0, -10.0), (40.0, -10.0)])


class GCodeParserFaceGroovingTests(unittest.TestCase):
    """G74: G75 turned through 90 degrees -- pecks along Z, steps in X.

    Q is the peck along Z, P the step in X as a radius, and the return e of
    the first block is a distance along Z. Positions are worked out by hand.
    """

    # A deep hole on the centre line: no X, so one plunge. From Z2 to Z-12 is
    # 14 mm in pecks of 5: to Z-3, Z-8 and the bottom at Z-12, with 0.5 back
    # after the first two.
    DRILL = "G00 X0. Z2.\nG74 R0.5\nG74 Z-12. Q5000 F0.1"

    def parse(self, code=None, chuck_z=-100.0):
        parser = GCodeParser(chuck_z=chuck_z)
        paths = paths_of(parser, self.DRILL if code is None else code)
        return parser, paths

    moves = staticmethod(GCodeParserGroovingTests.moves)

    def test_a_deep_hole_is_pecked_along_the_centre_line(self):
        _parser, paths = self.parse()

        self.assertEqual(self.moves(paths), [
            ("cut", (0.0, 2.0), (0.0, -3.0)),
            ("rapid", (0.0, -3.0), (0.0, -2.5)),
            ("cut", (0.0, -2.5), (0.0, -8.0)),
            ("rapid", (0.0, -8.0), (0.0, -7.5)),
            ("cut", (0.0, -7.5), (0.0, -12.0)),
            ("rapid", (0.0, -12.0), (0.0, 2.0)),
        ])

    def test_a_face_groove_steps_inwards_by_a_radius(self):
        # Ø52 to Ø46 is 3.0 of radius, P1.0 a step: plunges at Ø52, 50, 48
        # and 46, each pecked to Z-3 in 1.5 with 0.5 back between.
        _parser, paths = self.parse("G00 X52. Z0.\nG74 R0.5\nG74 X46. Z-3. P1000 Q1500 F0.1")

        bottoms = [end[0] for kind, _start, end in self.moves(paths)
                   if kind == "cut" and end[1] == -3.0]
        first_plunge = self.moves(paths)[:4]

        self.assertEqual(bottoms, [52.0, 50.0, 48.0, 46.0])
        self.assertEqual(first_plunge, [
            ("cut", (52.0, 0.0), (52.0, -1.5)),
            ("rapid", (52.0, -1.5), (52.0, -1.0)),
            ("cut", (52.0, -1.0), (52.0, -3.0)),
            ("rapid", (52.0, -3.0), (52.0, 0.0)),
        ])

    def test_the_last_step_in_x_is_shorter(self):
        # 3.5 of radius in steps of 1.5: Ø52, 49, 46 and then Ø45.
        _parser, paths = self.parse("G00 X52. Z0.\nG74 X45. Z-3. P1500 Q3000 F0.1")

        self.assertEqual([end[0] for kind, _start, end in self.moves(paths, 2) if kind == "cut"],
                         [52.0, 49.0, 46.0, 45.0])

    def test_the_tool_ends_where_the_cycle_began(self):
        parser, _paths = self.parse("G00 X52. Z0.\nG74 R0.5\nG74 X46. Z-3. P1000 Q1500 F0.1")

        self.assertEqual((parser.x, parser.z), (52.0, 0.0))

    def test_the_return_never_goes_back_past_the_start(self):
        _parser, paths = self.parse("G00 X0. Z2.\nG74 R5.\nG74 Z-12. Q5000 F0.1")

        self.assertEqual(self.moves(paths)[1], ("rapid", (0.0, -3.0), (0.0, 2.0)))

    def test_g74_and_g75_share_the_return(self):
        # One machine parameter holds it for both cycles, so a G75 first block
        # sets it for the G74 that follows.
        _parser, paths = self.parse("G00 X0. Z2.\nG75 R0.5\nG74 Z-12. Q5000 F0.1")

        self.assertEqual(self.moves(paths)[1], ("rapid", (0.0, -3.0), (0.0, -2.5)))

    def test_u_and_w_are_measured_from_the_start(self):
        absolute = self.parse("G00 X52. Z0.\nG74 R0.5\nG74 X46. Z-3. P1000 Q1500 F0.1")[1]
        relative = self.parse("G00 X52. Z0.\nG74 R0.5\nG74 U-6. W-3. P1000 Q1500 F0.1")[1]

        self.assertEqual(self.moves(relative), self.moves(absolute))

    def test_it_is_checked_against_the_chuck(self):
        _parser, paths = self.parse(chuck_z=-10.0)

        self.assertIn(3, [s[2] for s in paths["collisions"]])

    def test_without_a_peck_depth_nothing_is_cut(self):
        parser, paths = self.parse("G00 X0. Z2.\nG74 R0.5\nG74 Z-12. F0.1")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_DEPTH"])
        self.assertIn("(Q)", parser.warnings[0]["message"])
        self.assertEqual(paths["cut"], [])

    def test_an_x_move_without_a_step_cuts_nothing(self):
        parser, paths = self.parse("G00 X52. Z0.\nG74 X46. Z-3. Q1500 F0.1")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_PASS"])
        self.assertIn("an X move", parser.warnings[0]["message"])
        self.assertIn("(P)", parser.warnings[0]["message"])
        self.assertEqual(paths["cut"], [])

    def test_a_hole_without_depth_is_a_warning(self):
        parser, paths = self.parse("G00 X0. Z2.\nG74 X0. Z2. Q5000 F0.1")

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_PASS"])
        self.assertEqual(paths["cut"], [])

    def test_it_is_a_cycle_call_and_not_a_motion_mode(self):
        parser, paths = self.parse(self.DRILL + "\nG00 Z50.")

        self.assertEqual(parser.cycle, "G74")
        self.assertEqual(paths["rapid"][-1][:2], [(0.0, 2.0), (0.0, 50.0)])


class GCodeParserPatternCycleTests(unittest.TestCase):
    """G73: the contour between P and Q, cut again and again, closer each time.

    Worked out by hand from the rule drawn here: the first pass lies the
    relief (a radius, so twice that on X) outside the allowance contour, the
    last on it, the passes between evenly spaced.
    """

    # The contour is Ø20 from Z2 to Z-10, then up to Ø30 at Z-15. A relief of
    # 3.0 in X over three passes: 6.0, 3.0 and 0 on the diameter, plus the
    # 0.4 allowance -- the contour shifted by 6.4, 3.4 and 0.4 in X, and by
    # the 0.1 allowance in Z.
    SETUP = "G00 X40. Z2.\nG73 U3. W0. R3\n"
    CALL = "G73 P10 Q20 U0.4 W0.1 F0.2\n"
    CONTOUR = "N10 G00 X20.\nG01 Z-10.\nN20 X30. Z-15."
    CUTTING_BLOCK = 3

    def parse(self, code=None, chuck_z=-100.0):
        parser = GCodeParser(chuck_z=chuck_z)
        paths = paths_of(parser, self.SETUP + self.CALL + self.CONTOUR if code is None else code)
        return parser, paths

    moves = staticmethod(GCodeParserGroovingTests.moves)

    @staticmethod
    def pass_starts(paths, line=3):
        """Where each pass meets the contour: the end of every approach."""
        return [end for kind, start, end in GCodeParserGroovingTests.moves(paths, line)
                if kind == "rapid" and start == (40.0, 2.0)]

    def assertPoints(self, got, want):
        self.assertEqual(len(got), len(want))
        for (gx, gz), (wx, wz) in zip(got, want):
            self.assertAlmostEqual(gx, wx, places=9)
            self.assertAlmostEqual(gz, wz, places=9)

    def test_the_passes_close_in_evenly_on_the_allowance(self):
        _parser, paths = self.parse()

        self.assertPoints(self.pass_starts(paths), [(26.4, 2.1), (23.4, 2.1), (20.4, 2.1)])

    def test_every_pass_follows_the_whole_contour_and_comes_back(self):
        _parser, paths = self.parse()

        last_pass = self.moves(paths)[-4:]

        self.assertEqual([kind for kind, _s, _e in self.moves(paths)],
                         ["rapid", "cut", "cut", "rapid"] * 3)
        self.assertPoints([p for _kind, start, end in last_pass for p in (start, end)], [
            (40.0, 2.0), (20.4, 2.1),       # onto the allowance contour
            (20.4, 2.1), (20.4, -9.9),      # along Ø20.4
            (20.4, -9.9), (30.4, -14.9),    # up the taper
            (30.4, -14.9), (40.0, 2.0),     # straight back to the start
        ])

    def test_the_tool_ends_where_the_cycle_began(self):
        parser, _paths = self.parse()

        self.assertEqual((parser.x, parser.z), (40.0, 2.0))

    def test_the_contour_blocks_are_a_shape_and_not_moves(self):
        _parser, paths = self.parse()

        self.assertEqual(paths["skipped"], frozenset({4, 5, 6}))
        self.assertEqual([m for m in paths["order"] if m[2] in (4, 5, 6)], [])

    def test_a_relief_along_z_shifts_the_passes_along_z(self):
        # W2. over two passes: 2.0 and then 0 along Z, plus the 0.1.
        _parser, paths = self.parse("G00 X40. Z2.\nG73 U0. W2. R2\n" + self.CALL + self.CONTOUR)

        self.assertPoints(self.pass_starts(paths), [(20.4, 4.1), (20.4, 2.1)])

    def test_a_single_pass_lies_on_the_allowance(self):
        _parser, paths = self.parse("G00 X40. Z2.\nG73 U3. W0. R1\n" + self.CALL + self.CONTOUR)

        self.assertPoints(self.pass_starts(paths), [(20.4, 2.1)])

    def test_a_negative_relief_moves_the_passes_inwards(self):
        # A bore: relief and allowance both point towards the centre line.
        _parser, paths = self.parse("G00 X10. Z2.\nG73 U-2. W0. R2\n"
                                    "G73 P10 Q20 U-0.4 W0.1 F0.2\n"
                                    "N10 G00 X20.\nG01 Z-10.\nN20 X16. Z-15.")

        starts = [end for kind, start, end in self.moves(paths)
                  if kind == "rapid" and start == (10.0, 2.0)]

        self.assertPoints(starts, [(15.6, 2.1), (19.6, 2.1)])

    def test_a_g70_after_it_finishes_on_the_contour_itself(self):
        _parser, paths = self.parse(self.SETUP + self.CALL + self.CONTOUR + "\nG70 P10 Q20")

        self.assertEqual([s[:2] for s in paths["finish"]], [
            [(20.0, 2.0), (20.0, -10.0)],
            [(20.0, -10.0), (30.0, -15.0)],
        ])

    def test_the_first_block_stays_in_force_for_the_next_call(self):
        _parser, paths = self.parse(self.SETUP + self.CALL + self.CONTOUR + "\n" + self.CALL)

        self.assertPoints(self.pass_starts(paths, 7), self.pass_starts(paths, 3))

    def test_without_a_number_of_passes_the_contour_is_drawn_as_it_stands(self):
        parser, paths = self.parse("G00 X40. Z2.\n" + self.CALL + self.CONTOUR)

        # Line 2 is the call, lines 3-5 the contour, which now runs as blocks.
        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_NO_DEPTH"])
        self.assertEqual(self.moves(paths, 2), [])
        self.assertEqual(self.moves(paths, 4), [("cut", (20.0, 2.0), (20.0, -10.0))])

    def test_block_numbers_that_name_nothing_are_a_warning(self):
        parser, _paths = self.parse(self.SETUP + "G73 P90 Q95 U0.4 W0.1 F0.2\n" + self.CONTOUR)

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_BLOCKS_MISSING"])

    def test_a_runaway_pass_count_stops_at_the_limit_and_says_so(self):
        parser, paths = self.parse("G00 X40. Z2.\nG73 U3. W0. R1000\n" + self.CALL + self.CONTOUR)

        self.assertEqual([w["code"] for w in parser.warnings], ["CYCLE_TOO_MANY_PASSES"])
        self.assertEqual(len(self.pass_starts(paths)), 200)

    def test_it_is_checked_against_the_chuck(self):
        _parser, paths = self.parse(chuck_z=-12.0)

        self.assertIn(self.CUTTING_BLOCK, [s[2] for s in paths["collisions"]])

    def test_it_is_a_cycle_call_and_not_a_motion_mode(self):
        parser, _paths = self.parse()

        # The contour blocks are skipped, so the mode is the one from before
        # the cycle -- as after G71.
        self.assertEqual(parser.cycle, "G73")
        self.assertEqual(parser.mode, "G00")


class GCodeParserContourWarningTests(unittest.TestCase):
    """What is wrong inside a cycle contour reaches the warnings, once.

    The contour is read by a parser of its own. Its warnings used to stay
    there, so an impossible R in the contour was drawn as a straight line and
    nothing said why.
    """

    # From (r10, z-10) to (r15, z-15) the chord is 7.0711, half of it 3.5355:
    # an R1 cannot reach.
    PROGRAM = "\n".join([
        "G00 X52. Z2.",
        "G71 U1.5 R0.5",
        "G71 P100 Q200 U0.4 W0.1 F0.25",
        "N100 G01 X20. F0.15",
        "N110 Z-10.",
        "N120 G02 X30. Z-15. R1.",
        "N200 G01 Z-30.",
        "G70 P100 Q200",
    ])
    ARC_LINE = 6
    TOO_SMALL = {"line": ARC_LINE, "code": "ARC_R_TOO_SMALL",
                 "message": "R1 is below half the chord (3.5355 mm) — "
                            "no arc of that radius reaches both endpoints"}

    def warnings(self, code):
        parser = GCodeParser(chuck_z=-100.0)
        paths_of(parser, code)
        return parser.warnings

    def test_an_impossible_arc_in_the_contour_is_reported_once(self):
        # Read by the G71 and again by the G70; one warning all the same.
        self.assertEqual(self.warnings(self.PROGRAM), [self.TOO_SMALL])

    def test_once_also_when_the_main_loop_reads_the_contour_too(self):
        # Without a depth of cut the cycle leaves the contour blocks to the
        # main loop, which reads the arc a third time.
        warnings = self.warnings(self.PROGRAM.replace("G71 U1.5", "G71 U0"))
        self.assertEqual([w for w in warnings if w["code"] == "ARC_R_TOO_SMALL"],
                         [self.TOO_SMALL])
        self.assertIn("CYCLE_NO_DEPTH", [w["code"] for w in warnings])

    def test_an_arc_without_a_centre_in_a_g73_contour(self):
        warnings = self.warnings("\n".join([
            "G00 X40. Z2.",
            "G73 U3. W0. R3",
            "G73 P10 Q20 U0.4 W0.1 F0.2",
            "N10 G00 X20.",
            "G01 Z-10.",
            "N20 G02 X30. Z-15.",
        ]))
        self.assertEqual([(w["line"], w["code"]) for w in warnings], [(6, "ARC_NO_CENTER")])

    def test_a_good_contour_reports_nothing(self):
        # R10 is above half the chord.
        self.assertEqual(self.warnings(self.PROGRAM.replace("R1.", "R10.")), [])

    def test_the_same_warning_is_recorded_once(self):
        parser = GCodeParser()
        parser._warn(3, "ARC_NO_CENTER", "no centre")
        parser._warn(3, "ARC_NO_CENTER", "no centre")
        parser._warn(4, "ARC_NO_CENTER", "no centre")
        self.assertEqual([w["line"] for w in parser.warnings], [3, 4])


class GCodeParserContourDirectionTests(unittest.TestCase):
    """G71/G72 type I cannot cut a pocket: a contour that turns back is reported.

    The rule is general Fanuc knowledge, not checked on the machine; the G71
    and G72 cards say so."""

    RULE = 'CYCLE_CONTOUR_TURNS_BACK'

    def warned(self, contour, start="G00 X52. Z2.", cycle="G71 U2. R0.5\nG71 P10 Q20 U0.4 W0.1 F0.25"):
        parser = GCodeParser(chuck_z=-500.0)
        paths_of(parser, f"{start}\n{cycle}\n{contour}")
        return [w for w in parser.warnings if w['code'] == self.RULE]

    def test_the_generated_shaft_that_steps_down_further_in(self):
        # tencent/hy4-flash, 2026-11-21: Ø40 first, then Ø30 behind it. Drawn,
        # its passes at Ø36 and Ø32 ran straight through the Ø40 section.
        found = self.warned("N10 G00 X40.\nG01 Z0.\nZ-30.\nX30.\nN20 Z-45.")

        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['line'], 3)               # the cycle block
        self.assertIn('X40 → X30', found[0]['message'])

    def test_a_shaft_that_steps_up_is_fine(self):
        self.assertEqual(self.warned("N10 G00 X30.\nG01 Z-15. F0.1\nX40.\nZ-30.\nN20 X52."), [])

    def test_a_bore_that_gets_narrower_further_in_is_fine(self):
        # Boring: the cycle starts inside, so X goes down along the contour.
        self.assertEqual(self.warned("N10 G00 X40.\nG01 Z-10. F0.1\nX30.\nN20 Z-25.",
                                     start="G00 X20. Z2.",
                                     cycle="G71 U1. R0.5\nG71 P10 Q20 U-0.4 W0.1 F0.2"), [])

    def test_a_contour_that_turns_back_along_z(self):
        found = self.warned("N10 G00 X30.\nG01 Z-20. F0.1\nX40.\nZ-10.\nN20 X52.")

        self.assertEqual(len(found), 1)
        self.assertIn('Z-20 → Z-10', found[0]['message'])

    def test_type_two_is_left_to_the_operator(self):
        # X and Z in the first contour block: the pocket form, not judged.
        self.assertEqual(self.warned("N10 G00 X40. Z2.\nG01 Z0.\nZ-30.\nX30.\nN20 Z-45."), [])

    def test_a_rounded_corner_is_no_turn(self):
        self.assertEqual(self.warned("N10 G00 X30.\nG01 Z-13. F0.1\nG02 X34. Z-15. R2.\n"
                                     "G01 X40.\nZ-30.\nN20 X52."), [])

    def test_a_face_contour_that_turns_back_in_z(self):
        found = self.warned("N10 G00 Z-5.\nG01 X40. F0.1\nZ-10.\nN20 X0.", start="G00 X82. Z2.",
                            cycle="G72 W1.5 R0.5\nG72 P10 Q20 U0.2 W0.1 F0.2")

        self.assertEqual(len(found), 1)
        self.assertIn('Z-5 → Z-10', found[0]['message'])

    def test_the_sample_programs_and_the_reference_have_none(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        paths = [os.path.join(root, "programs", name)
                 for name in sorted(os.listdir(os.path.join(root, "programs")))]
        paths.append(os.path.join(root, "tests", "fixtures", "reference.nc"))
        for path in paths:
            with self.subTest(program=os.path.basename(path)), open(path, encoding="utf-8") as handle:
                parser = GCodeParser()
                paths_of(parser, handle.read())
                self.assertEqual([w for w in parser.warnings if w['code'] == self.RULE], [])


class ModalStateTests(unittest.TestCase):
    """The modal state after each block, for the position display."""

    PROGRAM = ("N10 G18 G40 G80 G97 G99\n"
               "N20 G21 G54\n"
               "N30 G50 S2500\n"
               "N40 T0101\n"
               "N50 G96 S150 M03\n"
               "N60 G00 X42. Z2.\n"
               "N70 G01 Z-20. F0.25\n"
               "N80 G00 X100. M05\n")

    def setUp(self):
        self.modal = paths_of(GCodeParser(), self.PROGRAM)['modal']

    def test_every_line_leaves_its_state(self):
        # The text ends in a newline, so its last line is an empty ninth.
        lines = len(self.PROGRAM.split("\n"))
        self.assertEqual(sorted(self.modal), list(range(1, lines + 1)))

    def test_the_header_sets_the_groups_it_names(self):
        first = self.modal[1]
        self.assertEqual((first['plane'], first['comp'], first['css'], first['feed_mode']),
                         ('G18', 'G40', 'G97', 'G99'))
        self.assertIsNone(first['units'])     # not set yet: not guessed
        self.assertEqual((self.modal[2]['units'], self.modal[2]['wcs']), ('G21', 'G54'))

    def test_g50_s_is_the_cap_and_not_the_speed(self):
        self.assertEqual((self.modal[3]['s'], self.modal[3]['s_max']), (0, 2500))
        self.assertEqual((self.modal[5]['s'], self.modal[5]['css']), (150, 'G96'))

    def test_the_spindle_tool_feed_and_motion_follow_the_program(self):
        self.assertEqual(self.modal[5]['spindle'], 'M03')
        self.assertEqual(self.modal[4]['tool'], 1)
        self.assertEqual((self.modal[7]['motion'], self.modal[7]['f']), ('G01', 0.25))
        self.assertEqual((self.modal[8]['motion'], self.modal[8]['spindle']), ('G00', 'M05'))
