"""The material a program leaves, for the playback.

GUI-free: what the operator sees of the part is worked out here, so it runs on
a bare interpreter with the parser and the lint engine.

Every expected value below is worked out by hand from the program text, not
recorded from a run. A slice is 0.025 mm long on these blanks, and `at` reads
the slice a Z falls in, so a value on a slope can be off by that much times
the slope: the tolerance is SLICE unless a test says otherwise.
"""
import math
from pathlib import Path
import unittest

from vibe_cnc.arc_geometry import sample_arc
from vibe_cnc.gcode_parser import GCodeParser
from vibe_cnc.ir import Arc, Stock
from vibe_cnc.stock_model import (MAX_CELLS, NO_BODY, Body, StockModel,
                                  StockPlayback, body_for, tool_at)

# programs/O0002_WELLE.nc as it stood on 2026-11-21. Kept here because
# programs/*.nc is not under version control: CI would not find the file.
WELLE = """\
(SHAFT D30 — O0002)
(Tools: T01 CNMG1204P-S External R0.8 / T05 Drill 8.2)
(Material: C45, Stock D40, Date: 2026-11-16, REV: A1)
(STOCK D40 L50)
N10 G18 G40 G80 G97 G99
N20 G21 G54
N30 G50 S2500
N40 G00 X100. Z50.
(--- Centre hole D8.2, 20 deep ---)
N50 T0505
N60 G97 S2000 M03
N70 G00 X0. Z2.
N80 G01 Z-20. F0.12
N90 G00 Z2.
N100 G00 X100. Z50.
(--- Rough turning: 1.5 mm depth of cut per side ---)
N110 T0101
N120 G96 S150 M03
N130 G00 X42. Z2.
N140 G71 U1.5 R0.5
N150 G71 P160 Q230 U0.4 W0.1 F0.25
N160 G00 X16.
N170 G01 X20. Z-2. F0.15
N180 Z-18.
N190 G02 X24. Z-20. R2.
N200 G01 X30.
N210 Z-35.
N220 X38.
N230 X40. Z-36.
(--- Finishing ---)
N240 G70 P160 Q230
N250 G00 Z50.
N260 G00 X100. M05
N270 M30
"""

OD = Body('outer')
BORE = Body('inner')
SLICE = 0.06

# The two tools the sample programs use, as tools.json has them, so the tests
# do not move when the shop edits its table.
TOOLS = {
    1: {"t": 1, "type": "turn_rough", "insert_radius_mm": 0.8, "nose_direction": 2},
    5: {"t": 5, "type": "drill", "d_mm": 8.2},
    7: {"t": 7, "type": "groove"},
    11: {"t": 11, "type": "turn_finish", "insert_radius_mm": 0.4, "nose_direction": 3},
}


def blank(diameter=40.0, length=50.0, z_front=0.0):
    return StockModel(Stock(diameter, length, z_front))


def toolpath_of(code):
    parser = GCodeParser()
    parser.parse(code)
    return parser.toolpath


def played(code, count=None, tools=TOOLS):
    return StockPlayback(toolpath_of(code), tools).at(count)


class BodyTests(unittest.TestCase):
    def test_the_od_tool_reaches_out_and_back_from_its_tip(self):
        self.assertEqual(body_for({"type": "turn_rough", "nose_direction": 2}),
                         Body('outer', towards=1))

    def test_the_boring_bar_reaches_in_and_back(self):
        self.assertEqual(body_for({"type": "boring", "nose_direction": 3}),
                         Body('inner', towards=1))

    def test_a_tool_that_cuts_away_from_the_chuck_reaches_the_other_way(self):
        self.assertEqual(body_for({"type": "other", "nose_direction": 1}),
                         Body('outer', towards=-1))
        self.assertEqual(body_for({"type": "other", "nose_direction": 4}),
                         Body('inner', towards=-1))

    def test_a_tip_square_to_an_axis_or_unset_says_nothing_about_the_body(self):
        for direction in (0, 5, 6, 7, 8, 9, None, "x"):
            with self.subTest(direction=direction):
                self.assertEqual(body_for({"type": "turn_rough",
                                           "nose_direction": direction}), NO_BODY)

    def test_a_drill_is_its_diameter(self):
        self.assertEqual(body_for({"type": "drill", "d_mm": 8.2}),
                         Body('drill', radius=4.1))

    def test_a_drill_without_a_usable_diameter_cuts_nothing(self):
        for value in (None, "", 0, -3, "nan"):
            with self.subTest(d_mm=value):
                self.assertEqual(body_for({"type": "drill", "d_mm": value}), NO_BODY)

    def test_a_grooving_or_parting_tool_is_a_blade_its_width_wide(self):
        # Set on its corner towards the chuck, without a tip number: the
        # blade reaches from there towards the face.
        for kind in ("groove", "parting"):
            with self.subTest(type=kind):
                self.assertEqual(body_for({"type": kind, "width_mm": 3.0}),
                                 Body('blade', towards=1, width=3.0))
                self.assertEqual(body_for({"type": kind, "width_mm": 3.0, "nose_direction": 0}),
                                 Body('blade', towards=1, width=3.0))

    def test_a_blade_without_a_usable_width_cuts_nothing(self):
        for value in (None, "", 0, -3, "nan", "inf"):
            with self.subTest(width_mm=value):
                self.assertEqual(body_for({"type": "groove", "width_mm": value}), NO_BODY)

    def test_a_form_insert_or_a_thread_tool_cuts_nothing(self):
        # A grooving insert set by its tip number is a form insert: its
        # profile is not in the table. Nor is a thread tool's.
        self.assertEqual(body_for({"type": "groove", "width_mm": 3.0, "nose_direction": 2}),
                         NO_BODY)
        self.assertEqual(body_for({"type": "thread_form", "nose_direction": 2}), NO_BODY)

    def test_no_tool_cuts_nothing(self):
        self.assertEqual(body_for(None), NO_BODY)
        self.assertEqual(body_for({}), NO_BODY)


class BlankTests(unittest.TestCase):
    def test_an_uncut_blank_is_solid_from_the_centre_to_its_diameter(self):
        model = blank()
        self.assertEqual(model.at(-25.0), (0.0, 40.0))

    def test_outside_the_blank_there_is_nothing(self):
        model = blank(z_front=0.5)
        self.assertIsNone(model.at(0.6))
        self.assertIsNone(model.at(-49.6))
        self.assertEqual(model.at(0.4), (0.0, 40.0))

    def test_the_slices_cover_the_blank_exactly(self):
        model = blank(length=50.0, z_front=0.5)
        self.assertAlmostEqual(model.z[0] - model.cell / 2, -49.5)
        self.assertAlmostEqual(model.z[-1] + model.cell / 2, 0.5)

    def test_a_long_bar_gets_coarser_slices_not_more_of_them(self):
        model = blank(length=1000.0)
        self.assertEqual(len(model.z), MAX_CELLS)
        self.assertAlmostEqual(model.cell, 0.5)

    def test_an_uncut_blank_is_one_rectangle(self):
        self.assertEqual(blank().outline(),
                         [[(40.0, -50.0), (40.0, 0.0), (0.0, 0.0), (0.0, -50.0)]])


class TurningTests(unittest.TestCase):
    def test_a_pass_leaves_its_diameter_from_its_end_to_the_face(self):
        model = blank()
        model.cut((30.0, 2.0), (30.0, -20.0), OD)

        self.assertEqual(model.at(-10.0), (0.0, 30.0))
        self.assertEqual(model.at(-19.9), (0.0, 30.0))
        self.assertEqual(model.at(-20.1), (0.0, 40.0))

    def test_the_outline_steps_down_at_the_shoulder(self):
        model = blank()
        model.cut((30.0, 2.0), (30.0, -20.0), OD)

        (outline,) = model.outline()
        top = outline[:4]
        self.assertEqual([x for x, _z in top], [40.0, 40.0, 30.0, 30.0])
        self.assertAlmostEqual(top[1][1], -20.0, delta=model.cell)
        self.assertEqual(top[1][1], top[2][1])
        self.assertEqual(top[3][1], 0.0)

    def test_a_face_cut_takes_the_allowance_in_front_of_it(self):
        # (STOCK .. Z0.5) leaves half a millimetre in front of Z0. The tip runs
        # down the face at Z0; the body behind it takes everything in front.
        model = blank(z_front=0.5)
        model.cut((42.0, 0.0), (-1.6, 0.0), OD)

        self.assertIsNone(model.at(0.25))
        self.assertEqual(model.at(-0.1), (0.0, 40.0))

    def test_a_chamfer_towards_the_chuck_follows_the_tip(self):
        # X16 Z0 to X20 Z-2: the diameter grows by 2 for every millimetre of Z,
        # so at Z-1 it is 18.
        model = blank()
        model.cut((16.0, 0.0), (20.0, -2.0), OD)

        self.assertAlmostEqual(model.at(-1.0)[1], 18.0, delta=SLICE * 2)

    def test_a_move_down_towards_the_chuck_takes_the_square_body_with_it(self):
        # X20 Z0 to X16 Z-4. The tip passes X18 at Z-2, but the body is a square
        # shoulder behind the tip, so where the tip ends at X16 it has taken
        # everything behind it down to X16 too. A real insert clears 5 degrees
        # or more and would gouge less; this errs towards showing the gouge.
        model = blank()
        model.cut((20.0, 0.0), (16.0, -4.0), OD)

        self.assertAlmostEqual(model.at(-2.0)[1], 16.0)

    def test_a_trailing_edge_angle_keeps_a_shallow_slope(self):
        # Same move, an insert that clears 45 degrees behind its tip. The slope
        # falls 0.5 of radius per millimetre, less than tan 45, so the edge
        # follows the tip: radius 10 + Z/2, diameter 18 at Z-2.
        model = blank()
        model.cut((20.0, 0.0), (16.0, -4.0), Body('outer', trailing_deg=45.0))

        self.assertAlmostEqual(model.at(-2.0)[1], 18.0, delta=SLICE)

    def test_a_body_that_reaches_the_other_way_cuts_towards_the_face(self):
        model = blank()
        model.cut((30.0, -50.5), (30.0, -30.0), Body('outer', towards=-1))

        self.assertEqual(model.at(-40.0), (0.0, 30.0))
        self.assertEqual(model.at(-29.9), (0.0, 40.0))

    def test_cutting_past_the_centre_leaves_nothing(self):
        model = blank()
        model.cut((42.0, -30.0), (-1.0, -30.0), OD)

        self.assertIsNone(model.at(-20.0))
        self.assertEqual(model.at(-30.1), (0.0, 40.0))
        self.assertEqual(len(model.outline()), 1)

    def test_everything_cut_away_has_no_outline(self):
        model = blank()
        model.cut((42.0, -51.0), (-1.0, -51.0), OD)

        self.assertEqual(model.outline(), [])
        self.assertEqual(model.pieces(), [])

    def test_a_piece_ends_where_the_cut_went_through(self):
        model = blank()
        self.assertEqual(model.pieces(), [(0, len(model.z))])

        model.cut((42.0, -30.0), (-1.0, -30.0), OD)

        ((first, stop),) = model.pieces()
        self.assertEqual(first, 0)
        self.assertAlmostEqual(model.z_back + stop * model.cell, -30.0, delta=model.cell)


class GrooveTests(unittest.TestCase):
    BLADE = Body('blade', towards=1, width=3.0)

    def test_a_plunge_cuts_the_blade_s_width_towards_the_face(self):
        model = blank()
        model.cut((42.0, -10.0), (30.0, -10.0), self.BLADE)

        # From the programmed corner at Z-10 to Z-7, down to D30.
        for z in (-9.9, -8.5, -7.1):
            self.assertEqual(model.at(z), (0.0, 30.0), z)
        for z in (-10.1, -6.9):
            self.assertEqual(model.at(z), (0.0, 40.0), z)

    def test_a_blade_moving_out_and_along_follows_its_lowest_point(self):
        # From D30 at Z-10 out to D40 at Z-15: the slice at Z-9 is covered
        # while the corner runs from Z-10 to Z-12, lowest at the start.
        model = blank()
        model.cut((30.0, -10.0), (40.0, -15.0), self.BLADE)

        self.assertAlmostEqual(model.at(-9.0)[1], 30.0, delta=SLICE)
        # At Z-12 the corner covers it from Z-12 to Z-15: D34 at its lowest.
        self.assertAlmostEqual(model.at(-12.0)[1], 34.0, delta=SLICE * 4)
        self.assertEqual(model.at(-16.0), (0.0, 40.0))

    def test_a_blade_going_in_towards_the_chuck_reaches_back_its_width(self):
        # From D40 at Z-10 in to D30 at Z-15: the slice at Z-9 is covered
        # while the corner runs from Z-10 to Z-12, deepest at Z-12, D36.
        model = blank()
        model.cut((40.0, -10.0), (30.0, -15.0), self.BLADE)

        self.assertAlmostEqual(model.at(-9.0)[1], 36.0, delta=SLICE * 4)
        self.assertAlmostEqual(model.at(-14.0)[1], 30.0, delta=SLICE * 4)

    def test_along_the_axis_alone_a_blade_cuts_nothing(self):
        # A face groove, or turning sideways: the slices hold neither.
        model = blank()
        model.cut((26.0, 2.0), (26.0, -2.0), self.BLADE)

        self.assertEqual(model.at(-1.0), (0.0, 40.0))

    def test_parting_off_leaves_two_pieces(self):
        model = blank()
        model.cut((42.0, -30.0), (-1.0, -30.0), self.BLADE)

        self.assertIsNone(model.at(-28.5))
        self.assertEqual(model.at(-30.1), (0.0, 40.0))
        self.assertEqual(model.at(-26.9), (0.0, 40.0))
        self.assertEqual(len(model.pieces()), 2)

    def test_g75_cuts_a_groove_from_its_plunges(self):
        # O0004: G75 from X32 Z-20 to X25 Z-25 in Z steps of 2.5, a 3 wide
        # blade set on its chuck side corner: Z-25 to Z-17 at D25.
        code = ("(STOCK D32 L50)\nT0707\nG00 X32. Z-20.\nG75 R0.3\n"
                "G75 X25. Z-25. P500 Q2500 F0.05\nG00 X100.")
        model = played(code, tools={7: {"t": 7, "type": "groove", "width_mm": 3.0}})

        for z in (-24.9, -21.0, -17.1):
            self.assertEqual(model.at(z), (0.0, 25.0), z)
        for z in (-25.1, -16.9):
            self.assertEqual(model.at(z), (0.0, 32.0), z)


class BoreTests(unittest.TestCase):
    def test_a_drill_bores_its_diameter_with_a_118_degree_point(self):
        model = blank()
        model.cut((0.0, 2.0), (0.0, -20.0), Body('drill', radius=4.1))

        self.assertEqual(model.at(-10.0), (8.2, 40.0))
        self.assertEqual(model.at(-20.1), (0.0, 40.0))
        # One millimetre back from the point the cone is tan(59) wide in
        # radius: 2 * 1.6643 = 3.329 in diameter.
        self.assertAlmostEqual(model.at(-19.0)[0], 2 * math.tan(math.radians(59)),
                               delta=SLICE * 2)

    def test_a_drill_off_the_centre_line_cuts_nothing(self):
        model = blank()
        model.cut((10.0, 2.0), (10.0, -20.0), Body('drill', radius=4.1))

        self.assertEqual(model.at(-10.0), (0.0, 40.0))

    def test_a_boring_bar_opens_the_bore_from_its_end_to_the_face(self):
        model = blank()
        model.cut((0.0, 2.0), (0.0, -30.0), Body('drill', radius=4.1))
        model.cut((20.0, 2.0), (20.0, -15.0), BORE)

        self.assertEqual(model.at(-10.0), (20.0, 40.0))
        self.assertEqual(model.at(-20.0), (8.2, 40.0))

    def test_the_outline_returns_along_the_bore(self):
        model = blank()
        model.cut((0.0, 2.0), (0.0, -30.0), Body('drill', radius=4.1))

        (outline,) = model.outline()
        self.assertEqual(outline[-1], (0.0, -50.0))
        self.assertIn((8.2, 0.0), outline)

    def test_the_inner_edge_runs_from_the_back_to_the_bore_at_the_face(self):
        model = blank()
        model.cut((0.0, 2.0), (0.0, -30.0), Body('drill', radius=4.1))

        ((first, stop),) = model.pieces()
        inner = model.edge('inner', first, stop)
        self.assertEqual(inner[0], (0.0, -50.0))
        self.assertEqual(inner[-1], (8.2, 0.0))
        self.assertEqual(model.edge('outer', first, stop), [(40.0, -50.0), (40.0, 0.0)])


class ToolAtTests(unittest.TestCase):
    def test_the_tool_is_the_last_one_changed_to(self):
        changes = [(10, 5), (17, 1)]
        self.assertEqual([tool_at(line, changes) for line in (5, 10, 16, 17, 99)],
                         [0, 5, 5, 1, 1])


class FanucSampleTests(unittest.TestCase):
    def sample(self, name):
        code = (Path(__file__).parent / "fixtures" / name).read_text(encoding="utf-8")
        parser = GCodeParser(chuck_z=-100.)
        parser.tool_items = TOOLS
        playback = StockPlayback(parser.parse(code), TOOLS)
        self.assertFalse(parser.warnings)
        self.assertFalse(parser.collisions)
        return parser, playback

    def test_face_allowance_and_stops(self):
        parser, playback = self.sample("fanuc_stops.nc")
        self.assertEqual([s.kind for s in parser.stops.values()], ["optional", "pause", "end"])
        self.assertEqual(playback.at(0).at(0.25), (0., 34.))
        self.assertIsNone(playback.at().at(0.25))
        self.assertEqual(playback.at().at(-0.25), (0., 34.))

    def test_two_diameters_survive_a_rewind(self):
        parser, playback = self.sample("fanuc_two_diameters.nc")
        # First turn to 32 over 28 mm. Then turn the front 12 mm to 30.
        def diameters(count):
            stock = playback.at(count)
            return [stock.at(z)[1] for z in (-6., -20., -35.)]

        first = next(i for i, move in enumerate(parser.toolpath.moves, 1)
                     if move.end == (32., -28.))
        self.assertEqual(diameters(None), [30., 32., 34.])
        self.assertEqual(diameters(first), [32., 32., 34.])
        self.assertEqual(diameters(0), [34., 34., 34.])
        self.assertEqual(diameters(None), [30., 32., 34.])


class PlaybackTests(unittest.TestCase):
    PROGRAM = ("(STOCK D40 L50)\n"
               "T0101\n"
               "G00 X36. Z2.\n"
               "G01 Z-20. F0.2\n"
               "G00 X38.\n"
               "Z2.\n"
               "X32.\n"
               "G01 Z-10.\n")

    def test_no_stock_comment_means_no_model(self):
        self.assertIsNone(played("T0101\nG00 X36. Z2.\nG01 Z-20. F0.2"))

    def test_it_plays_the_moves_in_the_order_the_control_runs_them(self):
        playback = StockPlayback(toolpath_of(self.PROGRAM), TOOLS)
        # Moves: rapid, cut X36, rapid, rapid, rapid, cut X32.
        self.assertEqual(len(playback), 6)

        self.assertEqual(playback.at(1).at(-5.0), (0.0, 40.0))
        self.assertEqual(playback.at(2).at(-5.0), (0.0, 36.0))
        self.assertEqual(playback.at(6).at(-5.0), (0.0, 32.0))
        self.assertEqual(playback.at(6).at(-15.0), (0.0, 36.0))

    def test_going_back_starts_again_from_the_blank(self):
        playback = StockPlayback(toolpath_of(self.PROGRAM), TOOLS)
        playback.at(6)

        self.assertEqual(playback.at(2).at(-5.0), (0.0, 36.0))
        self.assertEqual(playback.at(0).at(-5.0), (0.0, 40.0))

    def test_rapids_cut_nothing(self):
        model = played("(STOCK D40 L50)\nT0101\nG00 X30. Z2.\nG00 Z-20.")
        self.assertEqual(model.at(-10.0), (0.0, 40.0))

    def test_without_a_tool_nothing_is_cut(self):
        model = played("(STOCK D40 L50)\nG00 X30. Z2.\nG01 Z-20. F0.2")
        self.assertEqual(model.at(-10.0), (0.0, 40.0))

    def test_a_groove_tool_cuts_nothing_without_a_width(self):
        model = played("(STOCK D40 L50)\nT0707\nG00 X42. Z-10.\nG01 X30. F0.05")
        self.assertEqual(model.at(-10.0), (0.0, 40.0))

    def test_thread_passes_leave_the_crest(self):
        # G92 cuts down to X17.4 in passes; the thread is drawn as passes, the
        # part keeps its crest diameter of 20.
        model = played("(STOCK D20 L40)\nT0101\nG00 X24. Z4.\n"
                       "G92 X19.2 Z-30. F2.\nX18.6\nX18.\nX17.4\nG00 X100.")
        self.assertEqual(model.at(-15.0), (0.0, 20.0))

    def test_full_turn_from_an_oblique_start_cuts_the_opposite_side(self):
        # Centre X40 Z-20, radius 5. The 24 chords approach diameter 30
        # within 0.1 mm even when no vertex lands on the minimum.
        for direction in ('G02', 'G03'):
            with self.subTest(direction=direction):
                model = played(f"(STOCK D50 L50)\nT0101\nG00 X48. Z-17.\n{direction} I-4. K-3.")
                self.assertAlmostEqual(model.at(-20.)[1], 30., delta=0.1)

    def test_an_arc_is_followed_along_its_chords(self):
        # G02 from X20 Z-18 to X24 Z-20, R2: a fillet with its centre at X24
        # Z-18. Its middle sits 2 / sqrt(2) from the centre: radius
        # 12 - 1.4142 = 10.586, Z -19.414.
        code = ("(STOCK D40 L50)\nT0101\nG00 X20. Z2.\nG01 Z-18. F0.2\n"
                "G02 X24. Z-20. R2.\nG01 X42.")
        model = played(code)
        self.assertAlmostEqual(model.at(-19.414)[1], 2 * (12 - math.sqrt(2)),
                               delta=SLICE)


class SampleProgramTests(unittest.TestCase):
    """O0002_WELLE: a D8.2 hole 20 deep, then G71 and G70 to the contour
    X16 Z2 - X20 Z-2 - Z-18 - R2 to X24 Z-20 - X30 - Z-35 - X38 - X40 Z-36."""

    @classmethod
    def setUpClass(cls):
        cls.toolpath = toolpath_of(WELLE)
        cls.model = StockPlayback(cls.toolpath, TOOLS).at()

    def test_the_hole_is_the_drill(self):
        self.assertEqual(self.model.at(-10.0)[0], 8.2)
        self.assertEqual(self.model.at(-25.0)[0], 0.0)

    def test_the_front_chamfer(self):
        # X16 at Z2 to X20 at Z-2: diameter 18 - Z, 19 at Z-1.
        self.assertAlmostEqual(self.model.at(-1.0)[1], 19.0, delta=SLICE)

    def test_the_diameters_of_the_finished_contour(self):
        self.assertEqual(self.model.at(-10.0)[1], 20.0)
        self.assertEqual(self.model.at(-27.5)[1], 30.0)
        self.assertEqual(self.model.at(-45.0)[1], 40.0)

    def test_the_fillet_and_the_back_chamfer(self):
        # Fillet: centre X24 Z-18, R2. At Z-19 the radius is
        # 12 - sqrt(4 - 1) = 10.268.
        self.assertAlmostEqual(self.model.at(-19.0)[1], 2 * (12 - math.sqrt(3)),
                               delta=SLICE)
        # X38 Z-35 to X40 Z-36: diameter 38 + 2 * (-35 - Z), 39 at Z-35.5.
        self.assertAlmostEqual(self.model.at(-35.5)[1], 39.0, delta=SLICE * 2)

    def test_halfway_through_roughing_the_part_is_half_roughed(self):
        # Up to and including the pass at X27, the fifth: X27 from the face to
        # where the passes stop short of the shoulder at Z-20, and X33 behind.
        # A pass runs along Z; the escape after it, at feed too, does not.
        passes_of_g71 = [n for n, move in enumerate(self.toolpath.moves)
                         if move.purpose == 'cut' and move.line == 21
                         and move.start[0] == move.end[0]]
        model = StockPlayback(self.toolpath, TOOLS).at(passes_of_g71[4] + 1)

        self.assertEqual(model.at(-10.0)[1], 27.0)
        self.assertEqual(model.at(-27.5)[1], 33.0)
        self.assertEqual(model.at(-45.0)[1], 40.0)


class SampleArcTests(unittest.TestCase):
    def test_the_points_run_the_way_the_tool_does(self):
        for code, start, end in (("G00 X20. Z-18.\nG02 X24. Z-20. R2.", (20, -18), (24, -20)),
                                 ("G00 X24. Z-20.\nG03 X20. Z-18. R2.", (24, -20), (20, -18))):
            with self.subTest(code=code):
                arc = next(m for m in toolpath_of(code).moves if isinstance(m, Arc))
                points = sample_arc(arc, 8)
                self.assertEqual(len(points), 9)
                self.assertAlmostEqual(points[0][0], start[0])
                self.assertAlmostEqual(points[0][1], start[1])
                self.assertAlmostEqual(points[-1][0], end[0])
                self.assertAlmostEqual(points[-1][1], end[1])
                # The short way round: the middle lies 2 / sqrt(2) from the
                # centre at X24 Z-18, towards the chuck and the centre line.
                self.assertAlmostEqual(points[4][0], 2 * (12 - math.sqrt(2)))
                self.assertAlmostEqual(points[4][1], -18 - math.sqrt(2))



class TubeTests(unittest.TestCase):
    def stock(self, comment):
        from vibe_cnc.fanuc_blocks import read_stock
        return read_stock(f"({comment})")

    def test_the_comment_may_name_a_bore(self):
        self.assertEqual(self.stock("STOCK D60 L50 Z1 B20.5"), Stock(60.0, 50.0, 1.0, 20.5))
        for comment in ("STOCK D60 L50", "STOCK D60 L50 B0", "STOCK D60 L50 B60", "STOCK D60 L50 BAR"):
            self.assertEqual(self.stock(comment), Stock(60.0, 50.0, 0.0), comment)

    def test_a_tube_is_hollow_from_end_to_end(self):
        model = StockModel(Stock(60.0, 50.0, 0.0, 20.0))
        self.assertEqual((model.at(-1), model.at(-49)), ((20, 60), (20, 60)))


class SweepTests(unittest.TestCase):
    def test_every_way_round_gives_the_same_cut(self):
        # The edge behind the tip rises 5 degrees from the end nearer the chuck.
        for start, end in (((40.0, -10.0), (20.0, -30.0)), ((20.0, -30.0), (40.0, -10.0))):
            model = StockModel(Stock(60.0, 50.0, 0.0))
            model.cut(start, end, Body('outer', towards=1, trailing_deg=5.0))
            at = lambda z: model.at(z)[1]
            self.assertAlmostEqual(at(-31), 60, delta=1e-9)
            for z in (-25.0, -15.0, -5.0):
                self.assertAlmostEqual(at(z), 20 + 2 * (z + 30) * math.tan(math.radians(5)), delta=0.01)


if __name__ == "__main__":
    unittest.main()
