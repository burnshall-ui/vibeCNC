"""The editor's auto-uppercase.

Code is capitals, a comment is not, and the replacement must not cost the user
their undo history or their cursor -- the first version swapped in the whole
text with setPlainText and did all three wrong.

Typing is capitalised before it reaches the document. Changing the document
from inside textChanged instead leaves Qt's undo unable to undo anything, so
whatever else needs fixing -- a loaded file, a paste -- is fixed just after it.
"""
import unittest
from unittest.mock import patch

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QTextCursor, QTextDocument
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from vibe_cnc.gcode_highlighter import GCodeEditor, GCodeHighlighter

COLORS = {'CRT_GREEN': '#6CFF6C', 'CRT_GREEN_DIM': '#4ACF4A', 'FANUC_YELLOW': '#FFC800',
          'CYAN': '#56D6FF', 'BG_DARK': '#1A1A1A', 'WHITE': '#EDEDED'}


class ReplaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def replace(self, program, search, new, times, *, case=False, whole=False):
        from vibe_cnc.dialogs.find_replace import FindReplaceDialog
        editor = GCodeEditor(COLORS)
        self.addCleanup(editor.deleteLater)
        editor.setPlainText(program)
        dialog = FindReplaceDialog(editor)
        self.addCleanup(dialog.deleteLater)
        dialog.find_input.setText(search)
        dialog.replace_input.setText(new)
        dialog.case_sensitive.setChecked(case)
        dialog.whole_words.setChecked(whole)
        with patch("vibe_cnc.dialogs.find_replace.QMessageBox.information"):
            for _ in range(times):
                dialog.replace_current()
        return editor.toPlainText()

    def test_what_the_search_finds_is_replaced(self):
        # The first press finds, every further one replaces and finds the next.
        for search in ("g01", "G01"):
            with self.subTest(search=search):
                self.assertEqual(self.replace("G01 X1.\nG01 X2.\nG01 X3.", search, "G00", 3),
                                 "G00 X1.\nG00 X2.\nG01 X3.")

    def test_the_options_still_hold(self):
        self.assertEqual(self.replace("(g01) G01", "g01", "G00", 5, case=True), "(G00) G01")
        self.assertEqual(self.replace("G010 G01", "G01", "G00", 5, whole=True), "G010 G00")


class AutoUppercaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def editor(self):
        widget = GCodeEditor(COLORS)
        self.addCleanup(widget.deleteLater)
        return widget

    def test_profile_controls_casing_enter_and_highlighting(self):
        from dataclasses import replace
        from vibe_cnc.controls import load_control
        from vibe_cnc.gcode_text import EditorSyntax

        base = load_control()
        syntax = EditorSyntax(lambda text: [(0, len(text), "comment")], str, "")
        control = replace(base, profile=replace(base.profile, syntax=syntax))
        widget = GCodeEditor(COLORS, control=control)
        self.addCleanup(widget.deleteLater)
        highlighter = GCodeHighlighter(widget.document(), COLORS, control=control)
        QTest.keyClicks(widget, "g01")
        QTest.keyClick(widget, Qt.Key.Key_Return)
        self.app.processEvents()
        self.assertEqual(widget.toPlainText(), "g01\n")
        highlighter.rehighlight()
        span, = widget.document().begin().layout().formats()
        self.assertEqual(span.format.foreground().color().name().upper(), COLORS["CRT_GREEN_DIM"])

    def test_non_bmp_comment_preserves_following_code_and_format_positions(self):
        widget = self.editor()
        highlighter = GCodeHighlighter(widget.document(), COLORS)
        widget.setPlainText("(🦾 ok)g01")
        self.app.processEvents()
        self.assertEqual(widget.toPlainText(), "(🦾 ok)G01")
        highlighter.rehighlight()
        spans = widget.document().begin().layout().formats()
        self.assertEqual([(r.start, r.length) for r in spans], [(0, 7), (7, 3)])

    def test_typed_code_becomes_upper_case(self):
        widget = self.editor()

        QTest.keyClicks(widget, "g01 x10. z-5.")

        self.assertEqual(widget.toPlainText(), "G01 X10. Z-5.")

    def test_a_comment_keeps_the_case_it_was_typed_in(self):
        widget = self.editor()

        QTest.keyClicks(widget, "g0 (rapid, 10 mm) x1")

        self.assertEqual(widget.toPlainText(), "G0 (rapid, 10 mm) X1")

    def test_the_cursor_stays_where_the_typing_is(self):
        widget = self.editor()

        QTest.keyClicks(widget, "g01 x10.")

        self.assertEqual(widget.textCursor().position(), len("G01 X10."))

    def test_a_loaded_program_is_upper_cased_except_for_its_comments(self):
        widget = self.editor()

        widget.setPlainText("(Material: C45, 40 mm)\ng00 x10. z2.\ng01 z-5. f0.2 ; feed in")
        QTest.qWait(20)  # the fix runs just after the signal, not inside it

        self.assertEqual(widget.toPlainText(),
                         "(Material: C45, 40 mm)\nG00 X10. Z2.\nG01 Z-5. F0.2 ; feed in")

    def test_the_undo_history_survives(self):
        widget = self.editor()

        QTest.keyClicks(widget, "g")

        self.assertTrue(widget.document().isUndoAvailable())

    def test_one_undo_takes_back_the_letter_and_its_capital_together(self):
        widget = self.editor()
        QTest.keyClicks(widget, "g")

        widget.undo()

        self.assertEqual(widget.toPlainText(), "")

    def test_a_word_typed_is_one_undo_step(self):
        widget = self.editor()
        QTest.keyClicks(widget, "g01")

        widget.undo()

        self.assertEqual(widget.toPlainText(), "")

    def test_a_comment_typed_is_undone_like_any_typing(self):
        widget = self.editor()
        QTest.keyClicks(widget, "(mm in a comment)")

        widget.undo()

        self.assertEqual(widget.toPlainText(), "")

    def test_a_shortcut_is_not_typed_as_a_letter(self):
        widget = self.editor()
        QTest.keyClicks(widget, "g01")

        QTest.keyClick(widget, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)

        # Ctrl+A selects all; it must not insert an "A".
        self.assertEqual(widget.toPlainText(), "G01")

    def test_text_put_in_by_other_means_is_fixed_just_after(self):
        widget = self.editor()

        widget.insertPlainText("g00 x10. (a mm note)")
        QTest.qWait(20)

        self.assertEqual(widget.toPlainText(), "G00 X10. (a mm note)")

    def test_a_fix_made_after_the_fact_leaves_later_typing_undoable(self):
        widget = self.editor()
        widget.setPlainText("g00")
        QTest.qWait(20)

        widget.moveCursor(QTextCursor.MoveOperation.End)
        QTest.keyClicks(widget, " x1")
        self.assertEqual(widget.toPlainText(), "G00 X1")
        widget.undo()

        # Qt may fold the capitalisation into the same step; what matters is
        # that undo is alive and the typing is gone.
        self.assertNotIn("X1", widget.toPlainText())

    def test_a_fix_made_after_the_fact_leaves_the_caret_where_it_was(self):
        # A caret standing exactly where a changed letter is gets pushed past it
        # by the replacement, although the user did nothing.
        widget = self.editor()
        widget.setPlainText("g00 x10.")
        for caret in (0, 1, 4, 8):
            with self.subTest(caret=caret):
                cursor = widget.textCursor()
                cursor.setPosition(caret)
                widget.setTextCursor(cursor)
                widget.setPlainText("g00 x10.")
                cursor = widget.textCursor()
                cursor.setPosition(caret)
                widget.setTextCursor(cursor)

                QTest.qWait(20)

                self.assertEqual(widget.toPlainText(), "G00 X10.")
                self.assertEqual(widget.textCursor().position(), caret)

    def test_a_selection_survives_the_fix_too(self):
        widget = self.editor()
        widget.setPlainText("g00 x10.")
        cursor = widget.textCursor()
        cursor.setPosition(0)
        cursor.setPosition(3, QTextCursor.MoveMode.KeepAnchor)
        widget.setTextCursor(cursor)

        QTest.qWait(20)

        self.assertEqual(widget.textCursor().selectedText(), "G00")

    def test_other_listeners_hear_of_one_change_and_see_the_capitals(self):
        widget = self.editor()
        seen = []
        widget.textChanged.connect(lambda: seen.append(widget.toPlainText()))

        QTest.keyClicks(widget, "g")

        self.assertEqual(seen, ["G"])


class HighlighterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def spans(self, line: str) -> list[tuple[str, str]]:
        doc = QTextDocument()
        highlighter = GCodeHighlighter(doc, COLORS)
        doc.setPlainText(line)
        highlighter.rehighlight()
        block = doc.begin()
        return [(line[r.start:r.start + r.length],
                 r.format.foreground().color().name().upper())
                for r in sorted(block.layout().formats(), key=lambda r: r.start)]

    def test_compact_block_highlights_every_word_and_trailing_decimal(self):
        self.assertEqual(self.spans("N620G075X24.P500F0.05"), [
            ("N620", COLORS['WHITE']),
            ("G075", COLORS['CRT_GREEN']),
            ("X24.", COLORS['FANUC_YELLOW']),
            ("F0.05", COLORS['FANUC_YELLOW']),
        ])

    def test_lathe_incremental_and_arc_words_and_leading_decimal(self):
        self.assertEqual(self.spans("N380 G42 G01 U2. W-2. R.5 F.10 T0101 M03"), [
            ("N380", COLORS['WHITE']),
            ("G42", COLORS['CRT_GREEN']),
            ("G01", COLORS['CRT_GREEN']),
            ("U2.", COLORS['FANUC_YELLOW']),
            ("W-2.", COLORS['FANUC_YELLOW']),
            ("R.5", COLORS['FANUC_YELLOW']),
            ("F.10", COLORS['FANUC_YELLOW']),
            ("T0101", COLORS['CYAN']),
            ("M03", COLORS['CYAN']),
        ])

    def test_comments_mask_code_including_unclosed_parentheses_and_inline_notes(self):
        self.assertEqual(self.spans("G01(G00 ; X10)X20. ; M03"), [
            ("G01", COLORS['CRT_GREEN']),
            ("(G00 ; X10)", COLORS['CRT_GREEN_DIM']),
            ("X20.", COLORS['FANUC_YELLOW']),
            ("; M03", COLORS['CRT_GREEN_DIM']),
        ])
        self.assertEqual(self.spans("(unclosed G00 X10."), [
            ("(unclosed G00 X10.", COLORS['CRT_GREEN_DIM']),
        ])


if __name__ == "__main__":
    unittest.main()
