"""Editor source, tools and failure recovery without a GUI or a running machine."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from vibe_cnc.chuck import Chuck
from vibe_cnc.controls import load_control
from vibe_cnc.editor_analysis import EditorAnalysis
from vibe_cnc.ir import Move, ProgramAnalysis
from vibe_cnc.lint_engine import LintEngine
from vibe_cnc.specs import SpecError


class EditorAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.control = load_control()
        self.tools = {7: {"name": "original insert"}}
        self.session = EditorAnalysis(self.control, Chuck(-20, None), tools=self.tools)
        self.session.source = "G00 X40 Z-25"

    def test_analysis_is_reused_until_text_or_tools_change(self):
        first = self.session.refresh()
        self.assertIs(self.session.refresh(), first)
        self.tools[7]["name"] = "replacement"
        second = self.session.set_tools(self.tools, available=False)
        self.assertEqual(second.source, first.source)
        self.assertEqual(first.tool_items[7]["name"], "original insert")
        self.assertEqual(second.tool_items[7]["name"], "replacement")
        self.assertFalse(second.tools_available)
        self.assertIs(self.session.refresh(), second)
        self.session.source = ""
        cleared = self.session.refresh()
        self.assertEqual((cleared.source, cleared.toolpath.moves), ("", ()))

    def test_failed_edit_discards_previous_blocks_and_path_and_can_be_retried(self):
        first = self.session.refresh()
        self.assertTrue(first.collisions)
        self.session.source = "G00 X20 Z0"
        with patch.object(self.session.parser, "analyze", side_effect=ValueError("broken input")):
            failed = self.session.refresh()
        self.assertEqual(failed.source, self.session.source)
        self.assertEqual((failed.blocks, failed.toolpath.moves, failed.collisions), ((), (), ()))
        self.assertIn("broken input", failed.parse_error)
        engine = LintEngine(SimpleNamespace(data={}), control=self.control, chuck=self.session.chuck)
        findings = engine.run_all(failed.source, snippet=True, parsed=self.session.lint_input())
        self.assertIn("PARSER_FAILED", [f.rule for f in findings])
        recovered = self.session.refresh()
        self.assertIsNone(recovered.parse_error)
        self.assertEqual(recovered.toolpath.moves[-1].end, (20, 0))

    def test_work_for_another_thread_changes_nothing_until_it_is_adopted(self):
        first = self.session.refresh()
        self.assertIsNone(self.session.work(), "nothing is due")
        self.session.source = "G00 X20 Z0"
        parser, work = self.session.parser, self.session.work()
        self.session.source = "G00 X10 Z0"      # typed while it works
        analysis, its_parser = work()
        self.assertEqual(analysis.source, "G00 X20 Z0")
        self.assertIsNot(its_parser, parser)
        self.assertIs(self.session.current, first)
        self.session.source = "G00 X20 Z0"
        self.session.adopt(analysis, its_parser)
        self.assertIs(self.session.refresh(), analysis)
        self.assertIs(self.session.parser, its_parser)
        with patch.object(self.control.parser_type, "analyze", side_effect=ValueError("broken input")):
            self.session.source = "G00 X30"
            failed, _parser = self.session.work()()
        self.assertEqual((failed.source, failed.toolpath.moves), ("G00 X30", ()))
        self.assertIn("broken input", failed.parse_error)

    def test_lint_handles_a_profile_returning_a_failed_snapshot_directly(self):
        failed = ProgramAnalysis(source="?", parse_error="unreadable block")
        engine = LintEngine(SimpleNamespace(data={}), control=self.control, chuck=self.session.chuck)
        with patch.object(self.control.parser_type, "analyze", return_value=failed):
            found = engine.run_all(failed.source, snippet=True)
        self.assertIn("PARSER_FAILED", [finding.rule for finding in found])

    def test_external_display_never_supplies_editor_tools_or_a_cache_hit(self):
        original = self.session.refresh()
        external = ProgramAnalysis(source=original.source, tool_items={1: {"name": "foreign"}})
        self.session.load(external)
        self.assertIs(self.session.set_tools({2: {"name": "new"}}), external)
        self.assertEqual(set(self.session.lint_input().tool_items), {2})
        self.session.source = original.source
        result = self.session.refresh()
        self.assertIsNot(result, external)
        self.assertEqual(set(result.tool_items), {2})
        self.assertTrue(result.collisions)


class ChuckSetupTests(unittest.TestCase):
    def test_line_and_arc_collisions_agree_with_lint_for_each_setup(self):
        code = "G00 X30 Z2\nG02 X70 Z2 I10 K0\nG01 Z-4"
        for machine, lines in [
            ({}, []),
            ({"chuck_z_limit": None, "chuck_diameter": 80}, []),
            ({"chuck_z_limit": "0", "chuck_diameter": "80"}, [2, 3]),
            ({"chuck_z_limit": 0, "chuck_diameter": 10}, []),
            ({"chuck_z_limit": 0}, [2, 3]),
            ({"chuck_z_limit": 0, "chuck_diameter": 0}, [2, 3]),
        ]:
            with self.subTest(machine=machine):
                cfg = SimpleNamespace(data={"machine": machine})
                engine = LintEngine(cfg)
                session = EditorAnalysis(engine.control, engine.chuck, tools={})
                session.source = code
                analysis = session.refresh()
                self.assertIsNone(analysis.parse_error)
                hit_lines = [hit.line if isinstance(hit, Move) else hit[2] for hit in analysis.collisions]
                self.assertEqual(hit_lines, lines)
                for cached in (None, analysis):
                    found = engine.run_all(code, snippet=True, parsed=cached)
                    self.assertEqual([f.line for f in found if f.rule == "CHUCK_COLLISION"], lines)

    def test_invalid_measurements_name_the_config_key(self):
        for key in ("chuck_z_limit", "chuck_diameter"):
            for value in ("bad", True, float("nan"), float("inf")):
                with self.subTest(key=key, value=value), self.assertRaisesRegex(SpecError, key):
                    Chuck.from_config(SimpleNamespace(data={"machine": {key: value}}))
