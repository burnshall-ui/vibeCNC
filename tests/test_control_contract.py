"""Interpreter-independent checks for a second control using only in-memory fixtures."""
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch

from tests.fixture_control import CONTROL, CONTROL_ID, PROGRAM, TOOLS
from vibe_cnc.arc_geometry import sample_arc
from vibe_cnc.controls import load_control
from vibe_cnc.diagnostics import errors
from vibe_cnc.editor_analysis import EditorAnalysis
from vibe_cnc.ir import Move, Toolpath
from vibe_cnc.lint_engine import LintEngine, is_snippet
from vibe_cnc.macro_data import macros_by_number
from vibe_cnc.playback import PlaybackController
from vibe_cnc.plot_geometry import origin_label
from vibe_cnc.specs import SpecError
from vibe_cnc.stock_model import StockPlayback


class ControlContractTests(unittest.TestCase):
    def setUp(self):
        machine = {"control": CONTROL_ID, "chuck_z_limit": -5, "chuck_diameter": 40}
        self.cfg = SimpleNamespace(data={"machine": machine})
        self.engine = LintEngine(self.cfg, control=CONTROL)
        self.session = EditorAnalysis(CONTROL, self.engine.chuck, tools=TOOLS)
        self.session.source = PROGRAM
        self.analysis = self.session.refresh()
        self.assertIsNone(self.analysis.parse_error)

    def test_fixture_cannot_be_enabled_by_config(self):
        with self.assertRaisesRegex(SpecError, "no parser registered"):
            load_control(self.cfg)

    def test_radius_input_arc_sweeps_and_stock_survive_backward_seek(self):
        path = self.analysis.toolpath
        self.assertEqual([move.line for move in path.moves], [4, 5, 8, 9])
        self.assertEqual([move.end for move in path.moves], [(20, 2), (20, -4), (28, -4), (36, -4)])
        # Two semicircles of radius 2 with both endpoints on Z-4.
        self.assertEqual(sample_arc(path.moves[2], 2)[1], (24, -6))
        self.assertEqual(sample_arc(path.moves[3], 2)[1], (32, -2))
        stock = StockPlayback(path, self.analysis.tool_items)
        self.assertEqual(stock.at(1).at(-3), (0, 42))
        self.assertEqual(stock.at(2).at(-3), (0, 20))
        self.assertEqual(stock.at(1).at(-3), (0, 42))

    def test_shared_lint_finds_only_the_arc_that_reaches_behind_the_face(self):
        for cached in (None, self.analysis, self.session.parser):
            findings = self.engine.run_all(PROGRAM, parsed=cached)
            self.assertEqual([(f.line, f.rule) for f in findings], [(8, "CHUCK_COLLISION")])
        self.assertEqual(self.analysis.program_end, {"line": 11, "code": "DONE", "x": 36, "z": -4})

    def test_optional_and_mandatory_stops_use_profile_labels(self):
        for enabled in (True, False):
            player = PlaybackController()
            player.load(self.analysis)
            player.start()
            for line in range(1, 12):
                frame = player.step(optional_stop=enabled)
                self.assertEqual(frame.line, line)
                if enabled and line == 6:
                    self.assertEqual((frame.reason, frame.code), ("optional", "CHECK"))
                elif line == 10:
                    self.assertEqual((frame.reason, frame.code), ("pause", "HOLD"))
                elif line == 11:
                    self.assertEqual((frame.reason, frame.code), ("end", "DONE"))
                    break
                else:
                    self.assertIsNone(frame.reason)
                    continue
                self.assertEqual(player.state, "PAUSED")
                player.start()
            self.assertEqual(player.state, "STOPPED")

    def test_datums_are_independent_of_modal_keys_and_support_cancellation(self):
        analysis = replace(self.analysis, modal={1: {"wcs": "wrong"}},
                           datums={7: "Back", 2: "Front", 9: None})
        self.assertEqual([origin_label(analysis, n) for n in (1, 6, 8, 10, 4, None)],
                         ["X0 Z0", "Front", "Back", "X0 Z0", "Front", "X0 Z0"])
        self.assertEqual(origin_label(replace(analysis, datums={})), "X0 Z0")

    def test_unknown_operation_blocks_lint_and_playback_before_later_moves(self):
        self.session.source = "FAST 10 2\nUNKNOWN\nTURN 10 -20\nDONE"
        result = self.session.refresh()
        self.assertEqual([move.line for move in result.toolpath.moves], [1])
        self.assertIsNone(result.program_end)
        found = self.engine.run_all(result.source, parsed=result)
        self.assertEqual([(f.line, f.rule) for f in errors(found)], [(2, "SIMULATION_INCOMPLETE")])
        player = PlaybackController()
        player.load(result)
        player.start()
        self.assertEqual(player.step().line, 1)
        self.assertEqual(player.step().reason, "incomplete")
        self.assertEqual(player.state, "STOPPED")

    def test_profile_rules_run_on_pending_edits_without_replacing_the_view(self):
        self.assertFalse(is_snippet(PROGRAM, control=CONTROL))
        self.assertTrue(is_snippet("FAST 10 2", control=CONTROL))
        found = self.engine.run_all("FAST 10 2", parsed=self.session.lint_input())
        self.assertEqual([f.rule for f in found], ["MISSING_DONE"])
        self.assertIs(self.session.current, self.analysis)

    def test_backward_jump_is_reported_instead_of_reordering_the_path(self):
        def jump(parser, source):
            return Toolpath(tuple(Move(line, (20, 1), (20, 0), "cut") for line in (1, 3, 2)))

        self.session.source = "FIRST\nNEXT\nJUMP"
        with patch.object(CONTROL.parser_type, "analyze", jump):
            result = self.session.refresh()
            found = self.engine.run_all(result.source, parsed=result)
        self.assertIn("from line 3 to line 2", result.parse_error)
        self.assertFalse(result.toolpath.moves)
        self.assertEqual([f.rule for f in errors(found)], ["PARSER_FAILED"])

    def test_move_lines_are_one_based_and_can_repeat_within_a_block(self):
        first = Move(1, (20, 1), (20, 0), "cut")
        second = Move(1, (20, 0), (20, -1), "cut")
        self.assertEqual(Toolpath((first, second)).moves, (first, second))
        with self.assertRaisesRegex(ValueError, "source lines"):
            Toolpath((replace(first, line=0),))

    def test_library_uses_the_selected_call_format(self):
        calls = CONTROL.profile.macros
        records = macros_by_number({"macro_table": [{"nr": 42}]}, calls=calls)
        self.assertEqual(calls.format_call(records[42]["call_type"], 42), "RUN(#42)")
        self.assertIsNone(calls.format_call("M98", 42))
