"""The parser's output as typed moves (vibe_cnc/ir.py). GUI-free.

Most tests still read the old dict of lists, which tests/old_paths.py
derives from it for them, so that what they expect stayed word for word
what it was. These tests are about the IR itself -- what holds for every
program -- and about that view, which the other tests rely on.
"""
import dataclasses
import math
import os
import unittest

from tests.old_paths import paths_of
from vibe_cnc.gcode_parser import GCodeParser
from vibe_cnc.ir import Arc, Move, ProgramAnalysis, Stock, ToolChange, Toolpath
from vibe_cnc.playback import PlaybackIndex

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "reference.nc")

# Something of every kind: a STOCK comment, a tool change, rapids, cuts, an
# arc, compensation, a G71 with its G70, a G76 thread, a move into the chuck.
PROGRAM = """(STOCK D52 L80 Z0.5)
N10 G18 G21 G40 G80 G97 G99 G54
N20 T0101
N30 G50 S2500
N40 G96 S180 M03
N50 G00 X54. Z2.
N60 G71 U1.5 R0.5
N70 G71 P80 Q100 U0.4 W0.1 F0.25
N80 G01 X20. F0.15
N90 Z-10.
N100 X30. Z-15.
N110 G70 P80 Q100
N120 G00 X30. Z-15.
N130 G02 X40. Z-20. R5.
N140 G42 G01 X50. Z-25. F0.2
N150 G01 Z-60.
N160 G40 G00 X60.
N170 T0303
N180 G00 X24. Z5.
N190 G76 P010060 Q100 R0.
N200 G76 X18. Z-20. P1000 Q500 F2.
N210 G00 X100. Z50.
N220 M30
"""


def parse(code, chuck_z=-45.0):
    parser = GCodeParser(chuck_z=chuck_z)
    parser.tool_items = {1: {"insert_radius_mm": 0.8}}
    return parser, paths_of(parser, code)


class ProgramAnalysisTests(unittest.TestCase):
    def test_analyze_captures_an_independent_snapshot_of_the_parse(self):
        parser = GCodeParser(chuck_z=-45.0, chuck_diameter=80.0,
                             tools={1: {"insert_radius_mm": 0.8}})
        analysis = parser.analyze(PROGRAM)

        self.assertIsInstance(analysis, ProgramAnalysis)
        self.assertIs(parser.analysis, analysis)
        self.assertEqual(analysis.source, PROGRAM)
        self.assertIs(analysis.toolpath, parser.toolpath)
        self.assertEqual(analysis.chuck_z, -45.0)
        self.assertEqual(analysis.chuck_diameter, 80.0)
        self.assertEqual(analysis.program_end["code"], "M30")
        self.assertTrue(analysis.collisions)
        self.assertIn(len(PROGRAM.splitlines()), analysis.stops)

        # Mutating or reusing the parser later does not alter the captured snapshot.
        parser.parse("G00 X10. Z10.")
        self.assertEqual(analysis.source, PROGRAM)
        self.assertEqual(analysis.program_end["code"], "M30")
        self.assertIsNot(parser.analysis, analysis)


class PlaybackIndexTests(unittest.TestCase):
    def test_every_timeline_boundary_round_trips_including_cycle_steps(self):
        moves = GCodeParser().parse(PROGRAM)
        index = PlaybackIndex(moves)
        self.assertEqual(index.position(0), (0, 0))
        for count, move in enumerate(moves.moves, 1):
            line, step = index.position(count)
            self.assertEqual(line, move.line)
            self.assertEqual(index.reached(line, step), count)
            self.assertEqual(index.indices(line)[step - 1], count - 1)

    def test_a_step_never_leaks_into_the_next_block(self):
        index = PlaybackIndex(GCodeParser().parse(PROGRAM))
        cycle = index.indices(8)
        self.assertGreater(len(cycle), 1)
        self.assertEqual(index.reached(8, -1), cycle.start)
        self.assertEqual(index.reached(8, 9999), cycle.stop)
        self.assertEqual(index.reached(9), cycle.stop)  # contour definition
        self.assertEqual(index.reached(None), len(index.lines))
        self.assertEqual(PlaybackIndex(Toolpath()).position(1), (0, 0))


class WhatHoldsForEveryProgramTests(unittest.TestCase):

    def programs(self):
        with open(FIXTURE, encoding="utf-8") as f:
            yield "reference.nc", f.read()
        yield "PROGRAM", PROGRAM

    def test_the_tool_never_jumps(self):
        # Every move starts where the one before it ended, cycles included:
        # the moves are the tool's path, one piece after the other.
        for name, code in self.programs():
            with self.subTest(program=name):
                moves = parse(code)[0].toolpath.moves
                self.assertGreater(len(moves), 10)
                self.assertEqual(moves[0].start, moves[0].end)      # from nowhere known
                for before, after in zip(moves, moves[1:]):
                    self.assertAlmostEqual(before.end[0], after.start[0], places=9)
                    self.assertAlmostEqual(before.end[1], after.start[1], places=9)

    def test_the_moves_come_in_the_order_of_their_lines(self):
        # A cycle's moves carry the cycle's line, a G70 too, though it runs
        # contour blocks further up. So the moves before a line are the ones
        # the tool made before it: the tool change rule relies on that.
        for name, code in self.programs():
            with self.subTest(program=name):
                lines = [m.line for m in parse(code)[0].toolpath.moves]
                self.assertEqual(lines, sorted(lines))

    def test_an_arc_runs_on_its_circle(self):
        # The centre is absolute and X a diameter: both ends lie at the radius
        # from it, measured in radius space.
        for name, code in self.programs():
            with self.subTest(program=name):
                parser, _paths = parse(code)
                arcs = [m for m in parser.toolpath.moves + parser.toolpath.compensated
                        if isinstance(m, Arc)]
                self.assertTrue(arcs)
                for arc in arcs:
                    for x, z in (arc.start, arc.end):
                        self.assertAlmostEqual(
                            math.hypot(x / 2.0 - arc.centre[0] / 2.0, z - arc.centre[1]),
                            arc.radius, places=6)

    def test_a_move_says_what_it_is_for_not_which_word_made_it(self):
        for name, code in self.programs():
            with self.subTest(program=name):
                toolpath = parse(code)[0].toolpath
                self.assertLessEqual({m.purpose for m in toolpath.moves},
                                     {"rapid", "cut", "finish", "thread"})
                self.assertEqual({m.purpose for m in toolpath.compensated}, {"comp"})

    def test_it_cannot_be_changed_once_read(self):
        toolpath = parse(PROGRAM)[0].toolpath
        with self.assertRaises(dataclasses.FrozenInstanceError):
            toolpath.moves[0].end = (0.0, 0.0)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            toolpath.stock = None
        self.assertIsInstance(toolpath.moves, tuple)


class WhatAProgramBecomesTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.parser, cls.paths = parse(PROGRAM)
        cls.toolpath = cls.parser.toolpath

    def test_the_blank_and_the_tools(self):
        self.assertEqual(self.toolpath.stock, Stock(52.0, 80.0, 0.5))
        # T0101 before the program has placed the tool, T0303 where G40 G00 X60. left the tool.
        self.assertEqual(self.toolpath.tool_changes,
                         (ToolChange(3, 1, None), ToolChange(18, 3, (60.0, -60.0))))

    def test_every_kind_of_move_is_there(self):
        purposes = {m.purpose for m in self.toolpath.moves if isinstance(m, Move)}
        self.assertEqual(purposes, {"rapid", "cut", "finish", "thread"})
        arc = next(m for m in self.toolpath.moves if isinstance(m, Arc))
        # N130 G02 X40. Z-20. R5. from Ø30/Z-15: the centre at Ø40/Z-15.
        self.assertEqual((arc.line, arc.start, arc.end, arc.clockwise, arc.purpose),
                         (14, (30.0, -15.0), (40.0, -20.0), True, "cut"))
        self.assertAlmostEqual(arc.centre[0], 40.0, places=9)
        self.assertAlmostEqual(arc.centre[1], -15.0, places=9)
        self.assertEqual(arc.radius, 5.0)

    def test_the_roughing_contour_is_skipped_not_moved(self):
        self.assertEqual(self.toolpath.skipped, frozenset({9, 10, 11}))
        self.assertNotIn(9, {m.line for m in self.toolpath.moves if m.purpose == "rapid"})

    def test_the_compensated_path_is_beside_the_moves(self):
        # G42 from N140 to the G40 of N160: two straight moves, nose radius
        # 0.8, not part of the tool's run.
        compensated = self.toolpath.compensated
        self.assertEqual([m.line for m in compensated], [15, 16])
        self.assertNotIn("comp", {m.purpose for m in self.toolpath.moves})


class TheOldShapeTests(unittest.TestCase):
    """tests/old_paths.py gives back what the parser used to return, for the
    tests that read it."""

    @classmethod
    def setUpClass(cls):
        cls.parser, cls.paths = parse(PROGRAM)
        cls.toolpath = cls.parser.toolpath

    def test_order_points_at_each_move_where_it_is_filed(self):
        self.assertEqual(len(self.paths["order"]), len(self.toolpath.moves))
        for (kind, index, line), move in zip(self.paths["order"], self.toolpath.moves):
            if isinstance(move, Arc):
                self.assertEqual(kind, "arc")
                arc = self.paths["arc"][index]
                self.assertEqual((arc["start"], arc["end"], arc["center"], arc["radius"],
                                  arc["cw"], arc["line"]),
                                 (move.start, move.end, move.centre, move.radius,
                                  move.clockwise, move.line))
            else:
                self.assertEqual(kind, move.purpose)
                self.assertEqual(self.paths[kind][index], [move.start, move.end, move.line])
            self.assertEqual(line, move.line)

    def test_a_straight_collision_is_the_very_segment_of_its_move(self):
        # The plotter shows a collision with its move by identity.
        straight = [hit for hit in self.paths["collisions"]
                    if any(hit is segment for segment in self.paths["cut"])]
        self.assertTrue(straight)
        self.assertEqual({hit[2] for hit in straight}, {16})        # N150 G01 Z-60.

    def test_the_rest_of_the_shape(self):
        self.assertEqual(self.paths["stock"], {"diameter": 52.0, "length": 80.0, "z_front": 0.5})
        self.assertEqual(self.paths["tool_changes"][1], {"x": 60.0, "z": -60.0, "tool": 3,
                                                         "line": 18})
        self.assertEqual([s[2] for s in self.paths["comp_cut"]], [15, 16])
        self.assertIs(self.paths["skipped"], self.toolpath.skipped)
        self.assertIs(self.paths["modal"], self.parser.modal)

    def test_an_empty_program_gives_empty_lists(self):
        parser = GCodeParser()
        self.assertEqual(parser.parse(""), Toolpath())
        paths = paths_of(parser)
        for kind in ("rapid", "cut", "finish", "thread", "arc", "tool_changes",
                     "collisions", "comp_cut", "comp_arc", "order"):
            self.assertEqual(paths[kind], [], kind)
        self.assertIsNone(paths["stock"])


if __name__ == "__main__":
    unittest.main()
