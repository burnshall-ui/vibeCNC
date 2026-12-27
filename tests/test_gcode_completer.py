"""Autocomplete reads its G- and M-codes from specs/fanuc_0i_tf/dialect.toml.

Needs PyQt6, so it runs in the dependency-installing CI job.
"""
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QPlainTextEdit

from vibe_cnc.gcode_completer import GCodeCompleter, insert_completion
from vibe_cnc.macro_model import MacroModel
from vibe_cnc.specs import load_specs


class CompleterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def suggest(self, text):
        return dict(zip(*GCodeCompleter().get_context_suggestions(text)))

    def test_macro_address_matches_the_call_type(self):
        records = [{"nr": 1000, "call_type": "M98"}, {"nr": 9001, "call_type": "G65"}]
        with patch("vibe_cnc.macro_model.load_macros_json", return_value={"macro_table": records}):
            completer = GCodeCompleter(macro_model=MacroModel())
        for text, expected in (("M98 P", ["P1000"]), ("N20G65P9", ["P9001"]),
                               ("(M98) G65 P", ["P9001"]), ("M98 P9", []),
                               ("G65.1 P9", []), ("M98 G65 P", [])):
            with self.subTest(text=text):
                self.assertEqual(completer.get_context_suggestions(text)[0], expected)

    def test_completion_preserves_surrounding_words_and_lines(self):
        editor = QPlainTextEdit()
        self.addCleanup(editor.deleteLater)
        for before, after in (("N10G0", " X40. Z-123."), ("M03\n", " Z5."), ("G21 ", "")):
            editor.setPlainText(before + after)
            cursor = editor.textCursor()
            cursor.setPosition(len(before))
            editor.setTextCursor(cursor)
            insert_completion(editor, None, "G01")
            self.assertEqual(editor.toPlainText(), before.removesuffix("G0") + "G01" + after)

    def test_selected_completion_rules_drive_both_matching_and_insertion(self):
        from dataclasses import replace
        from vibe_cnc.controls import load_control
        base = load_control()

        class TestCompletion:
            def __init__(self, specs, tool_format, macros):
                pass

            def suggest(self, text, tools, macros):
                return [("CALL", "test")] if text.endswith("@c") else []

            def prefix(self, text):
                return "@c"

        control = replace(base, profile=replace(base.profile, completion_type=TestCompletion))
        completer = GCodeCompleter(control=control)
        editor = QPlainTextEdit()
        self.addCleanup(editor.deleteLater)
        editor.insertPlainText("N10@c")
        self.assertTrue(completer.update_for_context(editor.toPlainText()))
        insert_completion(editor, completer, completer.currentCompletion())
        self.assertEqual(editor.toPlainText(), "N10CALL")

    def test_g9_offers_the_cycles_of_system_a(self):
        offered = self.suggest("G9")

        self.assertIn("cycle", offered["G90"])
        self.assertIn("cycle", offered["G92"])
        self.assertIn("cycle", offered["G94"])
        # Absolute/incremental and the feed modes of another G-code system.
        self.assertNotIn("G91", offered)
        self.assertNotIn("G95", offered)
        self.assertEqual(offered["G99"], "Feed per revolution")

    def test_the_texts_are_the_dialect_files(self):
        dialect = load_specs().dialect
        self.assertEqual(self.suggest("G7")["G76"], dialect.g_codes["G76"])
        self.assertEqual(self.suggest("M3")["M30"], dialect.m_codes["M30"])

    def test_a_machine_builders_m_code_says_so(self):
        offered = self.suggest("M0")

        self.assertIn("machine-specific", offered["M06"])
        self.assertNotIn("machine-specific", offered["M03"])

    def test_d_is_offered_as_nothing_of_its_own(self):
        # The old one-block G71 took its depth as D; the 0i-TF takes U.
        offered = self.suggest("G71 U1.5 R0.5 D")
        self.assertFalse(any(code.startswith("D") for code in offered))
        self.assertFalse(any("Depth" in text for text in offered.values()))

    def test_every_code_the_completer_names_itself_is_in_the_dialect(self):
        # The start list and the fallback name codes by hand; a code missing
        # from the file would fail with a KeyError, or show without a text.
        for text in ("", "?"):
            with self.subTest(text=text):
                for code, description in self.suggest(text).items():
                    if code[:1] in "GM" and code[1:].isdigit():
                        self.assertTrue(description, code)

    def test_completer_uses_injected_specs_even_without_fanuc_cycles(self):
        from vibe_cnc.specs import Dialect, Source, Specs
        custom = Specs(
            Dialect(
                name="Custom Control",
                source=Source("test", False),
                g_codes={"G00": "Rapid", "G95": "Feed per rev"},
                m_codes={"M03": "Spindle CW"},
                machine_specific=(),
                notes=(),
                path="custom/dialect.toml",
            ),
            cycles={},
        )
        completer = GCodeCompleter(specs=custom)
        self.assertEqual(dict(zip(*completer.get_context_suggestions("G9"))),
                         {"G95": "Feed per rev"})
        # Empty and fallback lookups skip missing Fanuc codes instead of crashing.
        self.assertNotIn("G71", dict(zip(*completer.get_context_suggestions(""))))
        self.assertIn("G00", dict(zip(*completer.get_context_suggestions("?"))))


if __name__ == "__main__":
    unittest.main()
