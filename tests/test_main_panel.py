"""The operator panel of the main window: machine keys on top, softkeys below.

vibe_cnc.py is a script next to a package of the same name, so it is loaded by
path. The window's QSettings are pointed at a temporary directory first: the
window restores the operator's own settings on start, and a test must neither
read nor overwrite them.
"""
import importlib.util
import os
import re
import tempfile
import unittest
from unittest import mock

from PyQt6.QtCore import QSettings, Qt, QTimer
from PyQt6.QtGui import QKeySequence
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from vibe_cnc import ai_client
from vibe_cnc.diagnostics import Diagnostic

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROGRAM = "G00 X10. Z2.\nG01 Z-5. F0.2\nG00 X50.\nM30"


def load_main_module():
    spec = importlib.util.spec_from_file_location(
        "vibe_cnc_main", os.path.join(ROOT, "vibe_cnc.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PanelCase(unittest.TestCase):
    """What every test here needs: a window, a way to run it, its log."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        # An INI file can be redirected; the native store (a plist on macOS) cannot.
        cls.settings_dir = tempfile.TemporaryDirectory()
        cls.previous_format = QSettings.defaultFormat()
        QSettings.setDefaultFormat(QSettings.Format.IniFormat)
        QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope,
                          cls.settings_dir.name)
        cls.module = load_main_module()
        # The check while typing runs in a thread of its own. The tests of it
        # turn it on; in the others it would only come at a moment of its own.
        cls.module.CHECK_DELAY_MS = 3_600_000
        # No test here may reach a server. The window reads the operator's own
        # config.yaml, whose backend may be a paid one; a test that stubbed the
        # wrong method once sent a request to it.
        def offline(*_args, **_kwargs):
            raise AssertionError("a test reached for the network")
        cls.offline = [mock.patch.object(ai_client.requests, "post", side_effect=offline),
                       mock.patch.object(ai_client.requests, "get", side_effect=offline),
                       mock.patch.object(ai_client, "_anthropic", side_effect=offline)]
        for patch in cls.offline:
            patch.start()

    @classmethod
    def tearDownClass(cls):
        for patch in cls.offline:
            patch.stop()
        QSettings.setDefaultFormat(cls.previous_format)
        cls.settings_dir.cleanup()

    def window(self, program=PROGRAM):
        win = self.module.Main()
        self.addCleanup(win.deleteLater)
        win.resize(1100, 830)
        win.editor.setPlainText(program)
        win.show()
        QTest.qWait(50)
        win.plotter.set_gcode(program)
        return win

    @staticmethod
    def start(win):
        """Starts the simulation but ticks it by hand, not on the timer."""
        win._sim_start()
        win.sim_timer.stop()

    def log(self, win):
        return [line.strip() for line in win.chat.toPlainText().split("\n") if line.strip()]



class OperatorPanelTests(PanelCase):
    # --- run state ---

    def test_editor_lint_and_generation_use_the_same_control(self):
        from dataclasses import replace
        from vibe_cnc.controls import _PROFILES
        from vibe_cnc.gcode_parser import GCodeParser

        class RecordingParser(GCodeParser):
            calls = []

            def analyze(self, code):
                self.calls.append((self, code))
                return super().analyze(code)

        name = RecordingParser.CONTROL_ID
        with mock.patch.dict(_PROFILES, {name: replace(_PROFILES[name], parser_type=RecordingParser)}):
            win = self.window()
            self.assertIs(win.control, win.editor.control)
            self.assertIs(win.control, win.highlighter.control)
            self.assertIs(win.control, win.plotter.control)
            self.assertIs(win.control, win.linter.control)
            self.assertIs(win.linter.chuck, win.editor_analysis.chuck)
            self.assertIs(win.editor_analysis, win.plotter.session)
            self.assertIs(win.control, win.ai.control)
            self.assertIs(win.control, win.macroTable.model().control)
            self.assertIs(win.control, win.completer.control)
            self.assertIs(win.control, win.table.model().control)
            self.assertIs(win.control.tool_format, win.plotter.tool_format)
            self.assertIs(win.control.tool_format, win.dro.tool_format)
            self.assertIs(win.control.specs, win.completer.specs)
            self.assertIsInstance(win.plotter.parser, RecordingParser)
            self.assertEqual(win.plotter.analysis.control_id, win.control.id)
            RecordingParser.calls.clear()
            win.lint_only()
            self.assertEqual(RecordingParser.calls, [])
            win.editor.setPlainText("G00 X42")
            win.lint_only()
            self.assertEqual(RecordingParser.calls[-1][1], "G00 X42")
            self.assertIsNot(RecordingParser.calls[-1][0], win.plotter.parser)
            with mock.patch.object(win.ai, "chat", return_value=(True, "```nc\nG00 X44\n```")):
                win._generate("Move to X44", snippet=True)
            self.assertEqual(RecordingParser.calls[-1][1].strip(), "G00 X44")
            self.assertIsNot(RecordingParser.calls[-1][0], win.plotter.parser)
            self.assertEqual(win.plotter.analysis.source, PROGRAM)

    def test_lint_uses_the_plot_only_while_it_matches_the_editor(self):
        win = self.window()
        parser = win.plotter.parser
        with mock.patch("vibe_cnc.tool_data.load_tools_json", side_effect=AssertionError("reload")):
            with mock.patch.object(type(parser), "parse", side_effect=AssertionError("reparse")):
                win.lint_only()
            win.editor.setPlainText("G70 P10")
            win.lint_only()
        self.assertIn("G70 missing Q", win.chat.toPlainText())

    def test_all_lint_actions_mark_warnings_and_clear_obsolete_markers(self):
        win = self.window()
        warning = Diagnostic(2, "WARNING", "TEST", "warning")
        note = Diagnostic(3, "INFO", "TEST", "note")
        with mock.patch.dict(win.cfg.data["ai"], offline=True), \
                mock.patch.object(win.camotics, "quick_sim", return_value=(True, "ok")) as sim, \
                mock.patch.object(win.camotics, "save_and_copy_to_vm", return_value=(True, "ok")) as vm, \
                mock.patch.object(self.module.QMessageBox, "question") as question, \
                mock.patch.object(win.linter, "run_all") as lint:
            for action in (win.quick_sim, win.save_and_vm, win.lint_only, win.action_analyze):
                with self.subTest(action=action.__name__):
                    lint.reset_mock()
                    lint.return_value = [warning, note]
                    action()
                    lint.assert_called_once_with(PROGRAM, parsed=win.plotter.analysis)
                    self.assertEqual(win.editor.error_lines, [2])
                    lint.return_value = []
                    action()
                    self.assertEqual(win.editor.error_lines, [])
            question.assert_not_called()
            sim.assert_called_with(PROGRAM)
            vm.assert_called_with(PROGRAM, "live_test.nc")

    def test_button_and_f5_ask_before_copying_original_on_launch_failure(self):
        win = self.window()
        dialog = self.module.QMessageBox
        yes, no = dialog.StandardButton.Yes, dialog.StandardButton.No
        original = "N10G50S2500\nN20G96S150 (G96)\nM30"
        win.editor.setPlainText(original)
        with mock.patch.dict(win.cfg.data, paths={"sim_share": "mock-share"}), \
                mock.patch.object(win.camotics, "quick_sim", return_value=(False, "no executable")) as launch, \
                mock.patch.object(win.camotics, "save_and_copy_to_vm", return_value=(True, "ok")) as copy, \
                mock.patch.object(win.linter, "run_all", return_value=[]) as lint, \
                mock.patch.object(dialog, "question", side_effect=[yes, no, yes, yes]) as ask:
            win.btnSim.click()
            copy.assert_not_called()
            win.quick_sim()
            self.assertEqual(lint.call_count, 2)
            self.assertEqual(launch.call_args_list, [mock.call("N10\nN20G97S150 (G96)\nM30")] * 2)
            self.assertEqual(ask.call_count, 4)
            self.assertIn("Approximate", ask.call_args_list[0].args[2])
            self.assertIn("mock-share", ask.call_args_list[1].args[2])
            self.assertTrue(all(call.args[-1] == no for call in ask.call_args_list))
            copy.assert_called_once()
            self.assertEqual(copy.call_args.args[0], original)
            self.assertTrue(copy.call_args.args[1].endswith(".nc"))
            self.assertEqual(win.editor.toPlainText(), original)

    def test_preview_cancellation_or_incomplete_simulation_never_copies(self):
        win = self.window()
        dialog = self.module.QMessageBox
        with mock.patch.object(win.camotics, "quick_sim") as launch, \
                mock.patch.object(win.camotics, "save_and_copy_to_vm") as copy, \
                mock.patch.object(dialog, "question", return_value=dialog.StandardButton.No) as ask, \
                mock.patch.object(dialog, "warning") as warn:
            win.editor.setPlainText("G96 S100")
            win.quick_sim()
            ask.assert_called_once()
            for code in ("G20", "G17", "M98 P1", "G65 P9010", "G50 X50"):
                win.editor.setPlainText(code)
                win.btnSim.click()
            self.assertEqual(warn.call_count, 5)
            ask.assert_called_once()
            launch.assert_not_called()
            copy.assert_not_called()

    def test_no_launch_fallback_without_configured_share(self):
        win = self.window()
        with mock.patch.dict(win.cfg.data, paths={"sim_share": ""}), \
                mock.patch.object(win.camotics, "quick_sim", return_value=(False, "no executable")), \
                mock.patch.object(win.camotics, "save_and_copy_to_vm") as copy, \
                mock.patch.object(win.linter, "run_all", return_value=[]), \
                mock.patch.object(self.module.QMessageBox, "question") as ask, \
                mock.patch.object(self.module.QMessageBox, "warning") as warn:
            win.quick_sim()
            warn.assert_called_once()
            ask.assert_not_called()
            copy.assert_not_called()

    def test_declining_a_lint_error_cancels_only_quick_sim(self):
        win = self.window()
        dialog = self.module.QMessageBox
        error = Diagnostic(1, "ERROR", "TEST", "error")
        with mock.patch.object(win.linter, "run_all", return_value=[error]), \
                mock.patch.object(dialog, "question", return_value=dialog.StandardButton.No) as ask, \
                mock.patch.object(win.camotics, "quick_sim") as sim, \
                mock.patch.object(win.camotics, "save_and_copy_to_vm", return_value=(True, "ok")) as vm:
            win.quick_sim()
            self.assertEqual(win.editor.error_lines, [1])
            sim.assert_not_called()
            win.save_and_vm()
            vm.assert_called_once_with(PROGRAM, "live_test.nc")
            ask.assert_called_once()

    def test_edited_tip_is_shared_by_the_plot_and_the_linter(self):
        win = self.window()
        code = "T0101\nG42 G01 X20\nG40\nM30"
        win.editor.setPlainText(code)
        win.plotter.set_gcode(code)
        for radius in (0, 0.8):
            tool = {"t": 1, "insert_radius_mm": radius, "nose_direction": "2"}
            with mock.patch("vibe_cnc.tool_model.load_tools_json", return_value={"tool_table": [tool]}):
                win.table.model().reload()
            self.assertEqual(bool(win.plotter.toolpath.compensated), bool(radius))
            found = win.linter.run_all(code, parsed=win.plotter.parser)
            self.assertEqual(any(f.rule == "TNR_NO_RADIUS" for f in found), not radius)

    def test_the_display_starts_at_stop(self):
        self.assertEqual(self.window().lblRunState.text(), "● STOP")

    def test_it_shows_run_and_the_line_while_the_program_runs(self):
        win = self.window()
        self.start(win)

        win._sim_step()

        self.assertEqual(win.lblRunState.text(), "● RUN  line 1")

    def test_feed_hold_shows_hold_and_keeps_the_line(self):
        win = self.window()
        self.start(win)
        win._sim_step()
        win._sim_step()

        win.action_feed_hold()

        self.assertEqual(win.lblRunState.text(), "● HOLD  line 2")

    def test_cycle_start_after_a_hold_runs_again(self):
        win = self.window()
        self.start(win)
        win._sim_step()
        win.action_feed_hold()

        win._sim_start()
        win.sim_timer.stop()

        self.assertEqual(win.lblRunState.text(), "● RUN  line 1")

    # --- reset ---

    def test_reset_stops_the_program_and_clears_the_display(self):
        win = self.window()
        self.start(win)
        win._sim_step()

        win.btnReset.click()

        self.assertEqual(win.sim_state, "STOPPED")
        self.assertEqual(win.lblRunState.text(), "● STOP")

    def test_reset_is_logged(self):
        win = self.window()
        self.start(win)

        win.action_reset()

        self.assertIn("CNC: RESET", self.log(win))

    def test_reset_with_nothing_running_does_nothing_and_logs_nothing(self):
        win = self.window()

        win.action_reset()

        self.assertNotIn("CNC: RESET", self.log(win))

    HEADED = "(SHAFT)\n(STOCK D40 L50)\n\n" + PROGRAM

    def press(self, win, key, wait=60):
        QTest.mouseClick(key, Qt.MouseButton.LeftButton)
        QTest.qWait(wait)

    def test_every_press_in_single_block_does_something_to_see_at_once(self):
        win = self.window(self.HEADED)
        win.btnSingleBlock.setChecked(True)
        for line in (4, 5, 6):
            self.press(win, win.btnCycleStart)
            self.assertEqual((win.sim_state, win.sim_shown_line), ("PAUSED", line))
            self.assertIn(f"line {line}", win.lblRunState.text())
            self.assertIn("switch SINGLE BLOCK off", win.status.currentMessage())
        self.press(win, win.btnSingleBlock)
        self.press(win, win.btnCycleStart, 0)
        self.assertEqual(win.sim_state, "RUNNING")

    def test_a_right_click_opens_the_editor_once_the_button_is_up(self):
        # Opened with the button down, the dialog kept the release from the
        # window, and every click after it went to the table.
        win = self.window()
        for table, name, open_it in ((win.table, "ToolEditorDialog", win.on_tool_right_click),
                                     (win.macroTable, "MacroEditorDialog", win.on_macro_right_click)):
            with self.subTest(dialog=name), mock.patch.object(self.module, name) as dialog, \
                    mock.patch.object(self.module.QApplication, "mouseButtons",
                                      return_value=Qt.MouseButton.RightButton) as held:
                open_it(table.visualRect(table.model().index(0, 0)).center())
                QTest.qWait(50)
                dialog.assert_not_called()
                held.return_value = Qt.MouseButton.NoButton
                QTest.qWait(50)
                dialog.return_value.exec.assert_called_once_with()
                open_it(table.visualRect(table.model().index(0, 0)).center())
                self.assertEqual(dialog.return_value.exec.call_count, 2, "from the keyboard, at once")

    def test_a_key_that_has_nothing_to_do_says_so(self):
        win = self.window("")
        self.press(win, win.btnCycleStart)
        self.assertEqual(win.sim_state, "STOPPED")
        self.assertIn("No program", win.status.currentMessage())
        self.press(win, win.btnFeedHold)
        self.assertIn("Nothing is running", win.status.currentMessage())
        win = self.window(self.HEADED)
        self.press(win, win.btnCycleStart, 0)
        self.press(win, win.btnFeedHold)
        self.assertIn("CYCLE START carries on", win.status.currentMessage())
        self.press(win, win.btnFeedHold)
        self.assertIn("Already on hold", win.status.currentMessage())

    def test_single_block_left_on_is_said_at_the_next_start(self):
        win = self.window()
        self.assertNotIn("SINGLE BLOCK", win.status.currentMessage())
        win.btnSingleBlock.setChecked(True)
        win._save_state()
        again = self.module.Main()
        self.addCleanup(again.deleteLater)
        self.assertTrue(again.btnSingleBlock.isChecked())
        self.assertIn("SINGLE BLOCK is on", again.status.currentMessage())
        again.btnSingleBlock.setChecked(False)
        again._save_state()

    def test_the_program_running_to_its_end_returns_to_stop(self):
        win = self.window()
        self.start(win)

        for _ in range(60):
            win._sim_step()

        self.assertEqual(win.lblRunState.text(), "● STOP")

    # --- the two toggles show their state as a lamp ---

    def test_the_toggles_show_a_lit_lamp_when_on(self):
        win = self.window()
        self.assertEqual(win.btnOptStop.text(), "○ OPT STOP")
        self.assertEqual(win.btnSingleBlock.text(), "○ SINGLE BLOCK")

        win.btnOptStop.setChecked(True)
        win.btnSingleBlock.setChecked(True)

        self.assertEqual(win.btnOptStop.text(), "● OPT STOP")
        self.assertEqual(win.btnSingleBlock.text(), "● SINGLE BLOCK")

        win.btnOptStop.setChecked(False)
        self.assertEqual(win.btnOptStop.text(), "○ OPT STOP")

    # --- layout ---

    def test_the_two_rows_share_their_columns(self):
        win = self.window()
        machine = [win.btnCycleStart, win.btnFeedHold, win.lblRunState,
                   win.btnReset, win.btnOptStop, win.btnSingleBlock]
        program = [win.btnFile, win.btnSave, win.btnSim,
                   win.btnAna, win.btnGen, win.btnSettings]

        for above, below in zip(machine, program):
            self.assertEqual(above.geometry().x(), below.geometry().x())
            self.assertEqual(above.geometry().width(), below.geometry().width())
        self.assertEqual(machine, sorted(machine, key=lambda key: key.geometry().x()))

    def test_the_fold_button_stands_out_from_the_tabs_and_keeps_its_size(self):
        win = self.window()
        def colour_and_place():
            picture = win.dock.toggle.grab().toImage()
            return picture.pixelColor(6, picture.height() // 2).name(), win.dock.toggle.geometry()

        tab = win.dock.tabs[1].grab().toImage()
        opened = colour_and_place()
        win.dock.set_folded(True)
        self.app.processEvents()
        self.assertEqual(colour_and_place(), opened)
        self.assertNotEqual(opened[0], tab.pixelColor(6, tab.height() // 2).name())
        self.assertIn("SHOW", win.dock.toggle.text())

    def test_the_machine_row_sits_above_the_program_row(self):
        win = self.window()

        self.assertLess(win.btnCycleStart.geometry().y(), win.btnFile.geometry().y())

    def test_every_key_is_the_same_height(self):
        win = self.window()
        heights = {w.geometry().height() for w in win._panel_buttons}

        self.assertEqual(len(heights), 1, heights)

    def test_resize_scales_editor_libraries_dro_and_both_panel_rows(self):
        win = self.window()
        for width, height, scale in ((1100, 650, 0.9), (1600, 900, 1.0)):
            with self.subTest(width=width):
                win.resize(width, height)
                self.app.processEvents()
                points = win.base_pt * scale
                for widget, factor in ((win.editor, 0.95), (win.input, 0.9),
                                       (win.chat, 0.9), (win.chkSnippet, 0.85),
                                       (win.table, 1.), (win.macroTable, 1.),
                                       (win.dro.x_value, 2.), (win.dro.z_value, 2.)):
                    self.assertAlmostEqual(widget.font().pointSizeF(), points * factor)
                for key in (*win._panel_buttons, win.lblRunState):
                    self.assertAlmostEqual(key.font().pointSizeF(), points * 0.95)
                    self.assertEqual(key.minimumHeight(), int(38 * scale))
                self.assertEqual(win.editor.viewportMargins().left(), win.editor.lineNumberAreaWidth())

    def test_zoom_preserves_the_folded_tabs_and_updates_their_height(self):
        win = self.window()
        win.dock.set_folded(True)
        win.base_pt = 12
        for zoom, base in ((win.zoom_in, 13), (win.zoom_out, 12)):
            zoom()
            self.app.processEvents()
            self.assertTrue(win.dock.is_folded())
            self.assertEqual(win.dock.maximumHeight(), win.dock.bar.sizeHint().height())
            for tab in (*win.dock.tabs, win.dock.toggle):
                self.assertAlmostEqual(tab.font().pointSizeF(), base * 0.9)

    # --- the labels ---

    def test_no_key_carries_an_emoji(self):
        # Emoji start at U+2600. The lamps and the menu arrow sit below it.
        win = self.window()

        for button in win._panel_buttons:
            for char in button.text():
                self.assertLess(ord(char), 0x2600, f"{button.text()!r} has {char!r}")

    def test_the_open_menu_has_no_emoji_either(self):
        win = self.window()

        for action in win.file_menu.actions():
            for char in action.text():
                self.assertLess(ord(char), 0x2600, action.text())

    def test_every_key_has_a_tooltip(self):
        win = self.window()

        for widget in win._panel_buttons + [win.lblRunState]:
            self.assertTrue(widget.toolTip(), widget.text())

    def test_the_key_that_sends_to_camotics_says_so(self):
        win = self.window()

        self.assertIn("CAMOTICS", win.btnSim.text())


class AssistBoxKeyTests(PanelCase):
    """Enter checks the program; generating code takes Cmd/Ctrl+Enter.

    Generating calls the AI on whatever is typed, so it must be deliberate.
    """
    CTRL = Qt.KeyboardModifier.ControlModifier  # Cmd on a Mac

    def assist(self):
        win = self.window()
        # Offline, so generating answers with a stub and nothing reaches a
        # backend. Only this window's copy of the settings is touched.
        win.cfg.data['ai']['offline'] = True
        # The box is on the ASSIST tab under the simulation; typing into it
        # means that tab is open.
        win.dock.show_page(win.ASSIST_PAGE)
        win.activateWindow()
        win.input.setFocus()
        QTest.qWait(50)
        return win

    def test_ctrl_enter_in_the_assist_box_generates(self):
        win = self.assist()

        QTest.keyClick(win.input, Qt.Key.Key_Return, self.CTRL)

        text = win.chat.toPlainText()
        self.assertIn("G00 X36", text)            # the offline generator's stub
        self.assertNotIn("Lint", text)            # and the program was not checked

    def test_the_keypad_enter_generates_too(self):
        win = self.assist()

        QTest.keyClick(win.input, Qt.Key.Key_Enter, self.CTRL)

        self.assertIn("G00 X36", win.chat.toPlainText())

    def test_plain_enter_still_checks_the_program_and_does_not_generate(self):
        win = self.assist()

        QTest.keyClick(win.input, Qt.Key.Key_Return)

        text = win.chat.toPlainText()
        self.assertIn("Lint", text)
        self.assertNotIn("G00 X36", text)

    def test_enter_leaves_the_text_in_the_box(self):
        # The text is for AI GENERATE. Checking the program must not eat it
        # or show it in the chat as if it had been sent.
        win = self.assist()
        win.input.setText("Write G71 for T2, depth 5.0")

        QTest.keyClick(win.input, Qt.Key.Key_Return)

        self.assertEqual(win.input.text(), "Write G71 for T2, depth 5.0")
        self.assertNotIn("Write G71", win.chat.toPlainText())
        self.assertIn("Lint", win.chat.toPlainText())

    def test_the_analyze_button_leaves_the_text_in_the_box_too(self):
        win = self.assist()
        win.input.setText("Write G71 for T2, depth 5.0")

        win.btnAna.click()

        self.assertEqual(win.input.text(), "Write G71 for T2, depth 5.0")
        self.assertIn("Lint", win.chat.toPlainText())

    def test_generating_still_takes_the_text_and_shows_it(self):
        win = self.assist()
        win.input.setText("Write G71 for T2, depth 5.0")

        QTest.keyClick(win.input, Qt.Key.Key_Return, self.CTRL)

        self.assertEqual(win.input.text(), "")
        self.assertIn("Write G71 for T2, depth 5.0", win.chat.toPlainText())
        self.assertIn("G00 X36", win.chat.toPlainText())

    def test_ctrl_enter_does_nothing_from_the_editor(self):
        # From there it would run a prompt the user never looked at.
        win = self.assist()
        win.editor.setFocus()
        QTest.qWait(50)

        QTest.keyClick(win.editor, Qt.Key.Key_Return, self.CTRL)

        self.assertNotIn("G00 X36", win.chat.toPlainText())

    # --- what is sent along: a review and a generation are told different things ---

    def wait_for_chat(self, win, text, seconds=5.0):
        """The AI call runs on a worker thread; its answer arrives as a queued signal."""
        for _ in range(int(seconds * 20)):
            if text in win.chat.toPlainText():
                return True
            QTest.qWait(50)
        return False

    def test_a_review_is_sent_with_the_review_instructions(self):
        win = self.window()
        win.cfg.data["ai"].update({"offline": False, "mode": "ollama"})
        calls = []
        win.ai.chat_ollama = lambda messages, system=None: calls.append((messages, system)) or (True, "REVIEW-REPLY")

        win.action_analyze()

        self.assertTrue(self.wait_for_chat(win, "REVIEW-REPLY"))
        self.assertEqual(calls[0][1], win.ai.review_prompt())

    def test_a_review_in_anthropic_mode_goes_to_claude(self):
        # The window chose the backend itself and sent every mode but
        # "claude" to Ollama -- "anthropic", which the template offered, too.
        win = self.window()
        win.cfg.data["ai"].update({"offline": False, "mode": "anthropic"})
        calls = []
        win.ai.chat_claude = lambda messages, system=None: calls.append("claude") or (True, "CLAUDE-REPLY")
        win.ai.chat_ollama = lambda messages, system=None: calls.append("ollama") or (True, "OLLAMA-REPLY")

        win.action_analyze()

        self.assertTrue(self.wait_for_chat(win, "CLAUDE-REPLY"))
        self.assertEqual(calls, ["claude"])

    def test_a_review_in_openai_mode_goes_to_the_openai_compatible_server(self):
        win = self.window()
        win.cfg.data["ai"].update({"offline": False, "mode": "openai"})
        calls = []
        win.ai.chat_openai = lambda messages, system=None: calls.append("openai") or (True, "OPENAI-REPLY")
        win.ai.chat_claude = lambda messages, system=None: calls.append("claude") or (True, "CLAUDE-REPLY")
        win.ai.chat_ollama = lambda messages, system=None: calls.append("ollama") or (True, "OLLAMA-REPLY")

        win.action_analyze()

        self.assertTrue(self.wait_for_chat(win, "OPENAI-REPLY"))
        self.assertEqual(calls, ["openai"])

    def test_a_generation_is_sent_with_the_generation_instructions_not_the_review_ones(self):
        # It used to go out with the review prompt, so asking for G-code was
        # answered with a list of rule violations.
        win = self.window()
        win.cfg.data["ai"].update({"offline": False, "mode": "ollama"})
        win.input.setText("Write a G71 for T1")
        calls = []
        win.ai.chat = lambda messages, system=None: calls.append((messages, system)) or (True, "GENERATE-REPLY")

        win.action_generate()

        self.assertTrue(self.wait_for_chat(win, "GENERATE-REPLY"))
        messages, system = calls[0]
        self.assertIn("Write a G71 for T1", messages[0]["content"])
        self.assertEqual(system, win.ai.generate_prompt())
        self.assertNotEqual(system, win.ai.review_prompt())

    def test_the_example_in_a_generation_teaches_no_d_word_in_a_cycle(self):
        # It showed "G71 P10 Q20 U0.4 W0.1 D500 F0.25" and called D500 the
        # spindle speed: every generation was taught a word the 0i-TF's
        # two-block G71 does not take, with a wrong meaning.
        win = self.window()
        win.cfg.data["ai"].update({"offline": False, "mode": "ollama"})
        win.input.setText("Write a G71 for T1")
        calls = []
        win.ai.chat = (lambda messages, system=None:
                       calls.append(messages[0]["content"]) or (True, "GENERATE-REPLY"))

        win.action_generate()

        self.assertTrue(self.wait_for_chat(win, "GENERATE-REPLY"))
        cycle_lines = [ln for ln in calls[0].splitlines() if re.match(r"\s*G7[0-6]\b", ln)]
        self.assertTrue(cycle_lines)
        for line in cycle_lines:
            self.assertNotRegex(line, r"\bD\d", line)
        self.assertNotIn("RPM", calls[0])

    # --- the verifier loop, as the chat shows it ---

    G76_POINT = "G00 X24. Z5.\nG76 P020060 Q0.4 R0.05\nG76 X16.93 Z-30. P1534 Q400 F2.5"
    G76_RIGHT = "G00 X24. Z5.\nG76 P020060 Q100 R0.05\nG76 X16.93 Z-30. P1534 Q400 F2.5"

    PIECE_CLEAN = "Lint clean as a piece of a program"

    def generate(self, *answers, snippet=True):
        """Asks for a thread, the model answering from a script; returns the
        window and the conversations it was sent. A piece of a program, as
        the switch in the assist box says, unless snippet=False."""
        win = self.window()
        win.cfg.data["ai"].update({"offline": False, "mode": "ollama"})
        win.input.setText("Cut an M20x2.5 thread")
        win.chkSnippet.setChecked(snippet)
        script, sent = list(answers), []
        win.ai.chat = lambda messages, system=None: sent.append(messages) or script.pop(0)
        win.action_generate()
        return win, sent

    def test_a_clean_answer_is_shown_with_its_code_and_said_to_be_lint_clean(self):
        win, sent = self.generate((True, f"```\n{self.G76_RIGHT}\n```\nM20x2.5, **30 long**."))

        self.assertTrue(self.wait_for_chat(win, self.PIECE_CLEAN))
        self.assertIn("program end not checked", win.chat.toPlainText())
        shown = win.chat.toPlainText()
        self.assertIn("G76 P020060 Q100 R0.05", shown)
        self.assertNotIn("```", shown)
        self.assertIn("30 long", shown)
        self.assertNotIn("**", shown)
        self.assertEqual(len(sent), 1)

    def test_unset_chuck_face_is_visible_in_plot_lint_and_generated_results(self):
        from vibe_cnc.chuck import CHUCK_UNCONFIGURED
        cfg = self.module.SettingsManager(os.path.join(ROOT, "config.example.yaml"))
        del cfg.data["machine"]["chuck_z_limit"]
        with mock.patch.object(self.module, "SettingsManager", return_value=cfg):
            win, _sent = self.generate((True, f"```\n{self.G76_RIGHT}\n```"))
        self.assertIn(CHUCK_UNCONFIGURED, win.plotter.limit_label.text())
        self.assertTrue(self.wait_for_chat(win, self.PIECE_CLEAN))
        self.assertIn(CHUCK_UNCONFIGURED, win.chat.toPlainText())
        win.chat.clear()
        win.lint_only()
        self.assertIn(CHUCK_UNCONFIGURED, win.chat.toPlainText())

    def test_chat_displays_literal_code_and_restores_the_input_after_generation(self):
        code = self.G76_RIGHT + "\n(<b> & **literal**)"
        win, _sent = self.generate((True, f"```gcode\n{code}\n```"))

        self.assertTrue(self.wait_for_chat(win, self.PIECE_CLEAN))
        self.assertIn("(<b> & **literal**)", win.chat.toPlainText())
        self.assertTrue(win.input.isEnabled())
        self.assertTrue(win.btnGen.isEnabled())
        self.assertEqual(win.editor.toPlainText(), PROGRAM)

    def test_nothing_is_put_into_the_editor(self):
        win, _sent = self.generate((True, f"```\n{self.G76_RIGHT}\n```"))

        self.assertTrue(self.wait_for_chat(win, "Lint clean"))
        self.assertEqual(win.editor.toPlainText(), PROGRAM)

    def test_a_corrected_draft_shows_the_change_from_the_draft(self):
        win, sent = self.generate((True, f"```\n{self.G76_POINT}\n```"),
                                  (True, f"```\n{self.G76_RIGHT}\n```\nQ written as Q100."))

        self.assertTrue(self.wait_for_chat(win, self.PIECE_CLEAN))
        shown = win.chat.toPlainText()
        self.assertIn("1 correction(s) asked for", shown)
        self.assertIn("-G76 P020060 Q0.4 R0.05", shown)
        self.assertIn("+G76 P020060 Q100 R0.05", shown)
        self.assertEqual(len(sent), 2)

    def test_findings_that_remain_are_counted_and_listed(self):
        repeat = (True, f"```\n{self.G76_POINT}\n```")
        win, _sent = self.generate(repeat, repeat)

        self.assertTrue(self.wait_for_chat(win, "1 finding remains"))
        shown = win.chat.toPlainText()
        self.assertIn("Line 2: ERROR", shown)
        self.assertIn("Q0.4", shown)
        self.assertIn("Fix: Write Q400.", shown)
        self.assertIn("came back with the findings of an earlier one", shown)

    def test_a_whole_program_is_asked_for_unless_the_switch_says_a_piece(self):
        # The switch is off at the start. The same thread is then judged as a
        # program: no header, no spindle, no M30 -- not clean.
        self.assertFalse(self.window().chkSnippet.isChecked())
        repeat = (True, f"```\n{self.G76_RIGHT}\n```")
        win, _sent = self.generate(repeat, repeat, snippet=False)

        self.assertTrue(self.wait_for_chat(win, "findings remain"))
        shown = win.chat.toPlainText()
        self.assertIn("No program end", shown)
        self.assertNotIn("Lint clean", shown)

    def test_an_answer_without_a_code_block_is_shown_and_not_checked(self):
        win, _sent = self.generate((True, "G76 P020060 Q100 R0.05 should do it."))

        self.assertTrue(self.wait_for_chat(win, "not checked: the answer has no code block"))
        self.assertIn("should do it.", win.chat.toPlainText())

    def test_a_backend_error_is_shown_as_one(self):
        win, _sent = self.generate((False, "❌ No credit left"))

        self.assertTrue(self.wait_for_chat(win, "❌ No credit left"))
        self.assertNotIn("Lint clean", win.chat.toPlainText())

    def test_the_tooltips_name_the_key_as_this_platform_writes_it(self):
        win = self.window()
        key = QKeySequence("Ctrl+Return").toString(QKeySequence.SequenceFormat.NativeText)

        self.assertIn(key, win.input.toolTip())
        self.assertIn(key, win.btnGen.toolTip())
        self.assertIn("Enter", win.input.toolTip())



class LayoutTests(PanelCase):
    """The program and the simulation side by side, the rest folding away below."""

    def test_the_program_and_the_simulation_stand_side_by_side(self):
        win = self.window()

        self.assertIs(win.split.widget(0), win.title_center)
        self.assertIs(win.split.widget(1), win.vsplit)
        self.assertIs(win.vsplit.widget(1), win.dock)
        self.assertTrue(win.vsplit.widget(0).isAncestorOf(win.plotter))

    def test_tools_macros_and_the_assist_share_the_panel_below(self):
        win = self.window()

        self.assertEqual([tab.text() for tab in win.dock.tabs], ["TOOLS", "MACROS", "ASSIST"])
        self.assertTrue(win.dock.isAncestorOf(win.table))
        self.assertTrue(win.dock.isAncestorOf(win.macroTable))
        self.assertTrue(win.dock.isAncestorOf(win.chat))

    def test_an_answer_opens_the_assist(self):
        win = self.window()
        win.dock.set_folded(True)

        win._append_assistant_message("Lint", "No issues found")

        self.assertFalse(win.dock.is_folded())
        self.assertEqual(win.dock.current_index(), win.ASSIST_PAGE)

    def test_a_message_from_the_simulation_leaves_it_folded(self):
        win = self.window()
        win.dock.set_folded(True)

        win._append_system_message("Simulation started")

        self.assertTrue(win.dock.is_folded())

    def test_ctrl_j_folds_the_panel(self):
        win = self.window()

        (action,) = [a for a in win.actions() if a.shortcut() == QKeySequence("Ctrl+J")]
        action.trigger()
        self.assertTrue(win.dock.is_folded())
        action.trigger()
        self.assertFalse(win.dock.is_folded())

    def test_the_panel_comes_back_as_it_was_left(self):
        win = self.window()
        win.dock.show_page(1)
        win.dock.set_folded(True)
        win._save_state()

        again = self.window()

        self.assertTrue(again.dock.is_folded())
        self.assertEqual(again.dock.current_index(), 1)



class PlaybackPanelTests(PanelCase):
    """The position display and the timeline, as the playback drives them."""

    # Line 5 is a G71: one block, several moves.
    CYCLE = "\n".join([
        "G18 G21 G99",
        "G00 X52. Z2.",
        "G01 Z0. F0.2",
        "G71 U1.0 R0.5",
        "G71 P100 Q200 U0.3 W0.1 F0.25",
        "N100 X20. F0.15",
        "Z-10.",
        "X50.",
        "N200 Z-30.",
        "G00 X100. Z50.",
        "M30",
    ])

    def cycle_window(self):
        win = self.window()
        win.editor.setPlainText(self.CYCLE)
        win.plotter.set_gcode(self.CYCLE)
        return win

    def step(self, win):
        win._sim_step()
        win.plotter._finish_glide()

    def test_fixture_profile_drives_the_editor_plot_readout_and_stops(self):
        from tests import fixture_control as fixture
        from vibe_cnc.controls import _PROFILES

        cfg = self.module.SettingsManager(os.path.join(ROOT, "config.example.yaml"))
        cfg.data["machine"].update(control=fixture.CONTROL_ID, chuck_z_limit=-5, chuck_diameter=40)
        library = {"tool_table": list(fixture.TOOLS.values())}
        macros = {"macro_table": [{"nr": 42, "name": "Fixture call"}]}
        with mock.patch.object(self.module, "SettingsManager", return_value=cfg), \
                mock.patch.dict(_PROFILES, {fixture.CONTROL_ID: fixture.PROFILE}), \
                mock.patch("vibe_cnc.controls.load_specs", return_value=fixture.CONTROL.specs), \
                mock.patch("vibe_cnc.tool_model.load_tools_json", return_value=library), \
                mock.patch("vibe_cnc.macro_model.load_macros_json", return_value=macros):
            win = self.window(fixture.PROGRAM)
        self.assertEqual(win.control.id, fixture.CONTROL_ID)
        self.assertEqual(win.completer.get_context_suggestions("RU")[0], ["RUN(#42)"])
        self.assertEqual(win.macroTable.model().get_call(42), "RUN(#42)")
        self.assertEqual(win.table.model().get_tool_code(7), "SLOT 7")
        self.assertEqual(win.plotter.steps_in_line(8), 1)
        self.assertEqual(len(win.timeline.weights), 4)
        self.assertEqual([f.rule for f in win._lint_editor()[1]], ["CHUCK_COLLISION"])
        win.btnOptStop.setChecked(True)
        self.start(win)
        for _ in range(5):
            self.step(win)
        self.assertEqual(win.plotter._origin_text.get_text().strip(), "Front")
        self.assertEqual(win.dro.tool.text(), "SLOT 7")
        self.assertEqual(win.dro.tool_name.text(), "Fixture cutter")
        self.assertEqual(win.dro.speed_actual.text(), "SACT 600 /min")
        self.assertEqual(win.dro.feed_actual.text(), "ACT.F 150 mm/min")
        self.assertEqual([(chip.text(), chip.objectName()) for chip in win.dro._chips],
                         [("TURN", "DroCodeLit"), ("RPM", "DroCode")])
        self.step(win)
        self.assertEqual(win.sim_state, "PAUSED")
        self.assertIn("CHECK", win.status.currentMessage())
        win._sim_seek(3)
        self.assertEqual(win.plotter._origin_text.get_text().strip(), "Back")
        self.assertEqual(win.plotter._tool_point(), (28., -4.))
        self.assertEqual(win.dro.codes()[0], "CW")
        self.start(win)
        self.step(win)
        self.assertEqual(win.dro.codes()[0], "CCW")
        self.step(win)
        self.assertIn("HOLD", win.status.currentMessage())
        self.start(win)
        self.step(win)
        self.assertEqual(win.sim_state, "STOPPED")
        self.assertIn("DONE", self.log(win)[-1])

    def test_motion_mode_can_change_without_moving_the_tool(self):
        win = self.window()
        win.editor.setPlainText("G00 X40 Z5\nG01 F0.3\nM30")
        self.start(win)
        self.step(win)
        self.assertEqual(win.dro.feed.text(), "rapid")
        self.step(win)
        self.assertEqual(win.dro.codes()[0], "G01")
        self.assertEqual(win.dro.feed.text(), "0.3 mm/rev")
        self.assertEqual(win.plotter._tool_point(), (40., 5.))

    def test_failed_parse_clears_timeline_blocks_start_and_recovers(self):
        win = self.window()
        self.assertTrue(win.timeline.weights)
        win.editor.setPlainText("G00 X36")
        with mock.patch.object(win.editor_analysis.parser, "analyze", side_effect=ValueError("bad input")):
            self.start(win)
            self.assertEqual(win.sim_state, "STOPPED")
            self.assertFalse(win.plotter.toolpath.moves)
            self.assertFalse(win.timeline.weights)
            self.assertIn("bad input", win.plotter.limit_label.text())
            win.lint_only()
            self.assertIn("bad input", win.chat.toPlainText())
        self.start(win)
        self.assertEqual(win.sim_state, "RUNNING")
        self.assertNotIn("bad input", win.plotter.limit_label.text())

    def test_incomplete_playback_shows_a_persistent_plot_limit_until_reparse(self):
        win = self.window()
        for code in ("G20", "G00 X40\nG65 P42\nG00 X100"):
            win.editor.setPlainText(code)
            self.start(win)
            self.assertFalse(win.plotter.limit_label.isHidden())
            self.assertIn("Simulation incomplete", win.plotter.limit_label.text())
            for _ in range(win.plotter.analysis.limit.stop_before):
                self.step(win)
            self.assertEqual(win.sim_state, "STOPPED")
            self.assertIn("Simulation incomplete", win.status.currentMessage())
            self.assertIn("Simulation incomplete", self.log(win)[-1])
        win.plotter.set_gcode("G18 G21 G00 X42")
        self.assertTrue(win.plotter.limit_label.isHidden())

    def test_macro_double_click_skips_invalid_calls_and_inserts_only_valid_words(self):
        win = self.window()
        model = win.macroTable.model()
        records = [{"nr": 42, "call_type": "bad"}, {"nr": 43, "call_type": "g65"}]
        with mock.patch("vibe_cnc.macro_model.load_macros_json", return_value={"macro_table": records}):
            model.reload()
        win.editor.clear()
        win.on_macro_double_click(model.index(0, 0))
        self.assertEqual(win.editor.toPlainText(), "")
        win.on_macro_double_click(model.index(1, 0))
        self.assertEqual(win.editor.toPlainText(), "G65 P43")

    def test_a_tool_edit_updates_the_stock_and_both_insertion_paths(self):
        win = self.window()
        win.editor.setPlainText("(STOCK D40 L50)\nT0505\nG00 X0. Z2.\nG01 Z-20. F0.1")
        win.plotter.set_gcode(win.editor.toPlainText())
        model = win.table.model()
        for d in (6., 9.):
            record = {"t": 5, "type": "drill", "d_mm": d, "name": "Drill", "offset": 12}
            with mock.patch("vibe_cnc.tool_model.load_tools_json",
                            return_value={"tool_table": [record]}):
                model.reload()
            self.assertEqual(win.plotter._stock_playback.at().at(-10.), (d, 40.))
        win.editor.clear()
        win.on_tool_double_click(model.index(0, 0))
        self.assertEqual(win.editor.toPlainText(), "T0512")
        self.assertEqual(win.completer.get_context_suggestions("T05")[0], ["T0512"])

    def test_only_executable_stops_interrupt_playback(self):
        win = self.window()
        win.btnOptStop.setChecked(True)
        win.editor.setPlainText("(M30)\nG00 X40. ; M01\nM010\nM300\nN50M1\nM00\nM99\nG00 X90.")
        self.start(win)
        for _ in range(4):
            self.step(win)
            self.assertEqual(win.sim_state, "RUNNING")
        self.step(win)
        self.assertEqual((win.sim_state, win.sim_shown_line), ("PAUSED", 5))
        win.btnOptStop.setChecked(False)
        self.start(win)
        self.step(win)
        self.assertEqual((win.sim_state, win.sim_shown_line), ("PAUSED", 6))
        self.start(win)
        self.step(win)
        self.assertEqual(win.sim_state, "STOPPED")
        self.assertIn("M99", self.log(win)[-1])

    def test_start_uses_the_edit_even_before_the_plot_timer_fires(self):
        win = self.window()
        win.editor.setPlainText("G00 X66. Z4.\nM01\nM2")
        self.start(win)
        self.step(win)
        self.assertEqual(win.plotter._tool_point(), (66., 4.))
        self.step(win)
        self.assertEqual(win.sim_state, "RUNNING")
        self.step(win)
        self.assertEqual(win.sim_state, "STOPPED")

    def test_editing_a_held_program_discards_the_old_position(self):
        win = self.window()
        win._sim_seek(2)
        win.editor.clear()
        self.assertEqual(win.sim_state, "STOPPED")
        self.assertIsNone(win.timeline.made)
        win.plotter._do_update()
        self.assertFalse(win.timeline.weights)
        self.assertFalse(win.plotter.toolpath.moves)

    def test_seeking_to_zero_resets_the_readout_and_the_playhead(self):
        win = self.window()
        win._sim_seek(2)
        win._sim_seek(0)
        self.assertEqual(win.timeline.made, 0)
        self.assertEqual(win.dro.text()['x'], '')
        self.assertEqual(win.sim_current_line, 0)

    def test_the_display_follows_the_playback(self):
        win = self.window()
        self.start(win)

        self.step(win)       # G00 X10. Z2.
        self.step(win)       # G01 Z-5. F0.2

        shown = win.dro.text()
        self.assertEqual((shown['x'], shown['z']), ("10.000", "\u22125.000"))
        self.assertEqual(shown['feed'], "0.2 mm/rev")
        self.assertEqual(shown['codes'][0], 'G01')

    def test_stopping_clears_the_display_and_the_playhead(self):
        win = self.window()
        self.start(win)
        self.step(win)

        win.action_reset()

        self.assertEqual(win.dro.text()['x'], '')
        self.assertIsNone(win.timeline.made)

    def test_the_timeline_holds_one_stretch_per_move(self):
        win = self.cycle_window()

        self.assertEqual(len(win.timeline.weights), len(win.plotter.toolpath.moves))

    def test_seeking_from_a_stopped_simulation_holds_it_there(self):
        win = self.window()

        win._sim_seek(2)        # after G01 Z-5.

        self.assertEqual(win.sim_state, "PAUSED")
        self.assertEqual((win.sim_current_line, win.sim_move), (2, 0))
        self.assertEqual(win.plotter._moves_reached(), 2)

        win.action_cycle_start()
        win.sim_timer.stop()
        self.step(win)          # carries on with line 3
        self.assertEqual(win.sim_shown_line, 3)

    def test_seeking_into_a_cycle_carries_on_with_its_next_move(self):
        win = self.cycle_window()
        moves = win.plotter.toolpath.moves
        first = next(i for i, move in enumerate(moves) if move.line == 5)

        win._sim_seek(first + 3)    # three moves into the G71

        self.assertEqual((win.sim_current_line, win.sim_move), (4, 3))
        self.assertEqual(win.plotter._moves_reached(), first + 3)

    def test_running_seek_refit_and_speed_change_preserve_the_cycle(self):
        win = self.cycle_window()
        self.start(win)
        first = win.plotter.playback.indices(5).start
        win._sim_seek(first + 3)
        win.plotter.set_mirror(False)
        win.timeline.set_speed(2.)
        self.assertIs(win.playback.index, win.plotter.playback)
        self.assertIs(win.playback.analysis, win.plotter.analysis)
        self.assertEqual(win.sim_timer.interval(), 40)
        self.assertEqual((win.sim_state, win.sim_move), ("RUNNING", 3))
        self.step(win)
        self.assertEqual(win.plotter._moves_reached(), first + 4)
        win.btnSingleBlock.setChecked(True)
        self.step(win)
        self.assertEqual((win.sim_state, win.sim_shown_line), ("PAUSED", 5))
        self.assertEqual(win.plotter._moves_reached(), win.plotter.playback.indices(5).stop)
        self.start(win)
        self.step(win)
        self.assertEqual(win.sim_shown_line, 10)

    def test_reloading_tools_discards_a_held_cycle_position(self):
        win = self.cycle_window()
        win._sim_seek(4)
        win._on_tools_changed()
        self.assertEqual((win.sim_state, win.sim_move), ("STOPPED", 0))
        self.assertIsNone(win.timeline.made)
        self.assertIs(win.playback.analysis, win.plotter.analysis)

    def test_the_speed_buttons_set_the_tempo(self):
        win = self.window()

        win.timeline.buttons[2.0].click()

        self.assertEqual(win._sim_interval(), 100)
        self.assertEqual(win._cycle_interval(), 40)



class UnsavedChangesTests(PanelCase):
    """Neither closing nor opening another file may lose what was typed."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.first = self.file("first.nc", "(für Müller)\r\ng00 x10.\r\n".encode("cp1252"))
        self.other = self.file("other.nc", b"G00 X99.\n")
        self.win = self.module.Main()
        self.addCleanup(self.win.deleteLater)

    def file(self, name, data):
        path = os.path.join(self.folder.name, name)
        with open(path, "wb") as f:
            f.write(data)
        return path

    def content(self, path):
        with open(path, "rb") as f:
            return f.read()

    def asked(self, action, reply=None):
        """How often the action asked, answering with reply."""
        with mock.patch.object(self.module.QMessageBox, "question", return_value=reply) as ask:
            self.result = action()
        return ask.call_count

    def test_a_program_nobody_changed_is_not_asked_about(self):
        self.assertEqual(self.asked(self.win.close), 0)
        self.win._load_file(self.first)
        QTest.qWait(20)     # the editor capitalises the file by itself
        self.assertEqual(self.win.editor.toPlainText(), "(für Müller)\nG00 X10.\n")
        self.assertEqual(self.asked(lambda: self.win._open_recent_file(self.other)), 0)
        self.assertEqual(self.win.editor.toPlainText(), "G00 X99.\n")

    def test_undoing_the_change_makes_it_unchanged_again(self):
        self.win._load_file(self.other)
        QTest.keyClicks(self.win.editor, "M8")
        self.assertTrue(self.win.has_unsaved_changes())
        while self.win.has_unsaved_changes() and self.win.editor.document().isUndoAvailable():
            self.win.editor.undo()
        self.assertFalse(self.win.has_unsaved_changes())

    def test_cancel_keeps_the_window_and_the_program(self):
        Button = self.module.QMessageBox.StandardButton
        self.win._load_file(self.first)
        self.win.editor.setPlainText("G00 X11.")
        self.win.show()
        self.assertEqual(self.asked(self.win.close, Button.Cancel), 1)
        self.assertTrue(self.win.isVisible())
        self.assertEqual(self.asked(lambda: self.win._open_recent_file(self.other), Button.Cancel), 1)
        with mock.patch.object(self.module.QFileDialog, "getOpenFileName") as dialog:
            self.assertEqual(self.asked(self.win.action_open, Button.Cancel), 1)
        dialog.assert_not_called()
        self.assertEqual(self.win.editor.toPlainText(), "G00 X11.")

    def test_save_writes_the_file_as_it_was_stored_and_discard_leaves_it(self):
        Button = self.module.QMessageBox.StandardButton
        before = self.content(self.first)
        self.win._load_file(self.first)
        self.win.editor.setPlainText("(für Müller)\nG00 X11.\n")
        self.asked(lambda: self.win._open_recent_file(self.other), Button.Discard)
        self.assertEqual(self.content(self.first), before)
        self.assertEqual(self.win.editor.toPlainText(), "G00 X99.\n")

        self.win._load_file(self.first)
        self.win.editor.setPlainText("(für Müller)\nG00 X11.\n")
        self.win.show()
        self.assertEqual(self.asked(self.win.close, Button.Save), 1)
        self.assertFalse(self.win.isVisible())
        self.assertEqual(self.content(self.first), "(für Müller)\r\nG00 X11.\r\n".encode("cp1252"))

    def test_a_save_that_fails_or_is_cancelled_keeps_the_window(self):
        Button = self.module.QMessageBox.StandardButton
        self.win.editor.setPlainText("G00 X11.")
        self.win.show()
        with mock.patch.object(self.module.QFileDialog, "getSaveFileName", return_value=("", "")):
            self.asked(self.win.close, Button.Save)
        self.assertTrue(self.win.isVisible())
        self.win.current_file = os.path.join(self.folder.name, "missing", "x.nc")
        with mock.patch.object(self.module.QMessageBox, "warning") as told:
            self.asked(self.win.close, Button.Save)
        told.assert_called_once()
        self.assertTrue(self.win.isVisible())

    def menu(self, text):
        (action,) = [a for a in self.win.file_menu.actions() if a.text().startswith(text)]
        return action

    def save_under(self, path, action):
        with mock.patch.object(self.module.QFileDialog, "getSaveFileName",
                               return_value=(path, "")) as dialog:
            result = action()
        self.suggested = dialog.call_args.args[2]
        return result

    def test_save_as_goes_on_with_the_new_file_and_leaves_the_old_one(self):
        before = self.content(self.first)
        self.win._load_file(self.first)
        self.win.editor.setPlainText("(für Müller)\nG00 X12.\n")
        variant = os.path.join(self.folder.name, "variant.nc")

        self.save_under(variant, self.menu("Save As").trigger)

        self.assertEqual(self.suggested, self.first)
        self.assertEqual(self.content(self.first), before)
        self.assertEqual(self.content(variant), "(für Müller)\r\nG00 X12.\r\n".encode("cp1252"))
        self.assertEqual(self.win.current_file, variant)
        self.assertIn("variant.nc", self.win.title_center.header.text())
        self.assertFalse(self.win.has_unsaved_changes())
        self.win.editor.setPlainText("G00 X13.\n")
        self.assertTrue(self.win.action_save())
        self.assertEqual(self.content(self.first), before)
        self.assertEqual(self.content(variant), b"G00 X13.\r\n")

    def test_a_cancelled_or_failed_save_as_stays_with_the_old_file(self):
        self.win._load_file(self.first)
        self.win.editor.setPlainText("G00 X12.\n")
        self.assertFalse(self.save_under("", self.win.action_save_as))
        with mock.patch.object(self.module.QMessageBox, "warning") as told:
            missing = os.path.join(self.folder.name, "missing", "x.nc")
            self.assertFalse(self.save_under(missing, self.win.action_save_as))
        told.assert_called_once()
        self.assertEqual(self.win.current_file, self.first)
        self.assertTrue(self.win.has_unsaved_changes())
        self.assertIn("first.nc", self.win.title_center.header.text())

    def test_a_new_program_is_empty_and_never_saved_over_the_old_one(self):
        before = self.content(self.first)
        self.win._load_file(self.first)
        QTest.qWait(20)

        self.assertEqual(self.asked(self.menu("New").trigger), 0)

        self.assertEqual(self.win.editor.toPlainText(), "")
        self.assertNotIn("first.nc", self.win.title_center.header.text())
        self.assertFalse(self.win.has_unsaved_changes())
        self.win.editor.setPlainText("G00 X1.\n")
        path = os.path.join(self.folder.name, "new.nc")
        self.assertTrue(self.save_under(path, self.win.action_save))
        # Next to the program used last, not in the folder the app runs in.
        self.assertEqual(os.path.dirname(self.suggested), self.folder.name)
        self.assertEqual(self.content(path).splitlines(), [b"G00 X1."])
        self.assertEqual(self.win.file_format, self.module.FileFormat())
        self.assertEqual(self.content(self.first), before)

    def test_a_new_program_asks_before_unsaved_work_is_lost(self):
        Button = self.module.QMessageBox.StandardButton
        self.win._load_file(self.first)
        self.win.editor.setPlainText("G00 X11.")
        self.assertEqual(self.asked(self.win.action_new, Button.Cancel), 1)
        self.assertEqual(self.win.editor.toPlainText(), "G00 X11.")
        self.assertEqual(self.win.current_file, self.first)
        self.assertEqual(self.asked(self.win.action_new, Button.Discard), 1)
        self.assertEqual(self.win.editor.toPlainText(), "")

    def test_every_shortcut_belongs_to_one_action(self):
        # Two actions with one key: Qt calls the key ambiguous and runs neither.
        actions = {a for a in self.win.actions() + self.win.file_menu.actions()}
        keys = [key.toString() for a in actions for key in a.shortcuts()]
        self.assertEqual(len(keys), len(set(keys)), sorted(keys))
        for sequence in ("Ctrl+N", "Ctrl+O", "Ctrl+Alt+S", "Ctrl+S", "Ctrl+Shift+S"):
            self.assertIn(sequence, keys)


class LiveCheckTests(PanelCase):
    """The list under the editor follows the program without being asked."""

    def setUp(self):
        with open(os.path.join(ROOT, "programs", "O0001_DEMO.nc"), encoding="utf-8") as f:
            self.CLEAN = f.read()
        patch = mock.patch.object(self.module, "CHECK_DELAY_MS", 30)
        patch.start()
        self.addCleanup(patch.stop)
        self.win = self.window("")
        self.settle()

    def settle(self):
        """Until the check has caught up with the program."""
        for _ in range(500):
            QTest.qWait(10)
            if not self.win.live_check.behind:
                return
        self.fail("the check never came to an end")

    def put(self, program):
        self.win.editor.setPlainText(program)
        self.settle()

    def test_it_says_what_is_wrong_and_takes_it_back_when_it_is_put_right(self):
        self.assertIn("no program", self.win.findings.state.text())
        self.put(self.CLEAN)
        self.assertIn("no findings", self.win.findings.state.text())
        self.assertEqual(self.win.findings.list.rowCount(), 0)

        self.put(self.CLEAN.replace("M30", ""))

        rules = [f.rule for f in self.win.findings.findings]
        self.assertIn("PROGRAM_END", rules)
        self.assertEqual(self.win.findings.list.rowCount(), len(rules))
        self.assertIn("error", self.win.findings.state.text())
        self.assertTrue(self.win.editor.error_lines)
        self.assertEqual(self.log(self.win), [], "the chat is for what was asked")

        self.put(self.CLEAN)
        self.assertEqual(self.win.findings.list.rowCount(), 0)
        self.assertEqual(self.win.editor.error_lines, [])
        self.put("")
        self.assertIn("no program", self.win.findings.state.text())

    def test_it_finds_what_the_lint_key_finds(self):
        bad = self.CLEAN.replace("G21", "").replace("M30", "")
        self.put(bad)
        live = self.win.findings.findings
        self.win.lint_only()
        self.assertEqual(self.win.findings.findings, live)
        self.assertEqual(live, self.win.linter.run_all(bad.upper()))
        # Asked for before the pause is over, it is not done a second time.
        self.win.editor.setPlainText(self.CLEAN)
        self.win.lint_only()
        self.assertIn("no findings", self.win.findings.state.text())
        with mock.patch.object(self.win.linter, "run_all") as lint:
            QTest.qWait(100)
        lint.assert_not_called()

    def test_it_reads_the_program_the_plot_was_made_from(self):
        # By itself it would work out the path and the material a second time.
        self.put(self.CLEAN)
        with mock.patch.object(self.win.linter, "run_all", wraps=self.win.linter.run_all) as lint, \
                mock.patch.object(self.module, "CHECK_DELAY_MS", 0):
            for end in ("(A)", "(AB)", "(ABC)"):
                self.win.editor.setPlainText(self.CLEAN + end)
                self.assertTrue(self.win.plotter.is_behind())
                self.settle()
                (code,), given = lint.call_args
                self.assertEqual(code, self.CLEAN + end)
                self.assertIs(given["parsed"], self.win.plotter.analysis)
                self.assertEqual(given["parsed"].source, code)
        self.assertEqual(lint.call_count, 3)

    def test_an_error_in_a_rule_is_a_finding_and_not_a_clean_program(self):
        with mock.patch.object(self.win.linter, "run_all", side_effect=ValueError("half a word")):
            self.put(self.CLEAN)
        (finding,) = self.win.findings.findings
        self.assertEqual((finding.severity, finding.rule), ("ERROR", "CHECK_FAILED"))
        self.assertIn("half a word", finding.message)
        self.put(self.CLEAN + "(AGAIN)")
        self.assertIn("no findings", self.win.findings.state.text())

    def test_a_click_goes_to_the_word_in_the_program(self):
        lines = ["(ü😀)", "N10 G00 X10. Z2."]
        self.win.editor.setPlainText("\n".join(lines))
        self.win.findings.show_findings([Diagnostic(2, "ERROR", "TEST", "wrong", token="Z2.",
                                                    hint="Use another.")])
        item = self.win.findings.list.visualItemRect(self.win.findings.list.item(0, 1))
        QTest.mouseClick(self.win.findings.list.viewport(), Qt.MouseButton.LeftButton,
                         pos=item.center())
        cursor = self.win.editor.textCursor()
        self.assertEqual((cursor.blockNumber(), cursor.positionInBlock()), (1, 13))
        self.assertFalse(cursor.hasSelection())
        self.assertIn("Use another.", self.win.status.currentMessage())

        self.win._go_to_finding(Diagnostic(1, "ERROR", "TEST", "wrong", token=")"))
        self.assertEqual(self.win.editor.textCursor().positionInBlock(), 4)     # 😀 is two to Qt
        self.win._go_to_finding(Diagnostic(99, "ERROR", "TEST", "past the end"))
        self.assertEqual(self.win.editor.textCursor().blockNumber(), 0)

    def test_it_is_grey_until_the_check_has_caught_up(self):
        self.put(self.CLEAN)
        checked = self.win.findings.state.styleSheet()
        self.win.editor.setPlainText(self.CLEAN + "\n")
        self.assertNotEqual(self.win.findings.state.styleSheet(), checked)
        self.settle()
        self.assertEqual(self.win.findings.state.styleSheet(), checked)

    def test_a_changed_tool_library_is_checked_again(self):
        self.put(self.CLEAN)
        with mock.patch.object(self.win.linter, "run_all",
                               return_value=[Diagnostic(1, "INFO", "TEST", "note")]):
            self.win.table.model().modelReset.emit()
            self.settle()
        self.assertIn("1 note", self.win.findings.state.text())
        self.assertEqual(self.win.editor.error_lines, [])

    def test_the_simulation_running_does_not_set_it_off(self):
        self.put(self.CLEAN)
        with mock.patch.object(self.win.linter, "run_all") as lint:
            self.start(self.win)
            for _ in range(6):
                self.win._sim_step()
                QTest.qWait(20)
            self.win.action_reset()
            self.settle()
        lint.assert_not_called()

    def test_the_list_comes_back_as_it_was_left(self):
        self.assertFalse(self.win.findings.is_folded())
        self.win.findings.set_folded(True)
        self.assertLess(self.win.findings.height(), 60)
        self.win._save_state()
        again = self.window("")
        self.assertTrue(again.findings.is_folded())
        again.findings.set_folded(False)
        again._save_state()

    def test_the_program_gets_most_of_the_height(self):
        editor, below = self.win.editor_split.sizes()
        self.assertGreater(editor, 2 * below)


class RecoveryTests(PanelCase):
    """Work that was not saved when the app went down is offered at the next start."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.copies = os.path.join(self.folder.name, "recovery")
        self.path = os.path.join(self.folder.name, "part.nc")
        with open(self.path, "wb") as f:
            f.write("(für)\r\nG00 X10.\r\n".encode("cp1252"))

    def start_app(self, answer=None):
        """A window as main() makes it; answer: what the operator says when asked."""
        win = self.module.Main()
        self.addCleanup(win.deleteLater)
        self.addCleanup(lambda: win.recovery and win.recovery.close())
        with mock.patch.object(win, "_ask_about", return_value=answer) as asked:
            win.use_recovery(self.copies)
        self.asked = asked
        return win

    def work(self, win, text):
        win._load_file(self.path)
        win.editor.setPlainText(text)
        self.assertTrue(win.recovery_timer.isActive())
        win.recovery_timer.stop()
        win._write_recovery()

    def crash(self, win):
        """The process is gone: its lock is free, its copy still there."""
        win.recovery._lock.unlock()
        win.recovery = None

    def stored(self):
        with open(self.path, "rb") as f:
            return f.read()

    def kept(self):
        return [name for name in os.listdir(self.copies) if name.endswith(".json")]

    def crashed(self, text="(für)\nG00 X11.\n"):
        win = self.start_app()
        self.work(win, text)
        self.crash(win)

    def test_the_typing_starts_the_copy_and_does_not_keep_putting_it_off(self):
        win = self.start_app()
        with mock.patch.object(win.recovery_timer, "start", wraps=win.recovery_timer.start) as start:
            win.editor.setPlainText("G00 X1.")
            win.editor.setPlainText("G00 X12.")
        start.assert_called_once()
        self.assertLessEqual(win.recovery_timer.interval(), 5000)
        win.recovery_timer.setInterval(10)
        win.recovery_timer.start()
        QTest.qWait(60)
        self.assertEqual(len(self.kept()), 1)

    def test_restored_work_is_the_program_with_its_file_and_not_yet_saved(self):
        self.crashed()
        before = self.stored()
        win = self.start_app("restore")
        self.assertEqual(self.asked.call_count, 1)
        self.assertEqual(win.editor.toPlainText(), "(für)\nG00 X11.\n")
        self.assertEqual(win.current_file, self.path)
        self.assertIn("part.nc", win.title_center.header.text())
        self.assertTrue(win.has_unsaved_changes())
        self.assertEqual(self.stored(), before)
        self.assertEqual(len(self.kept()), 1, "restored, still not saved: one copy")
        # It goes down again before anything is typed.
        self.crash(win)
        win = self.start_app("restore")
        self.assertTrue(win.action_save())
        self.assertEqual(self.stored(), "(für)\r\nG00 X11.\r\n".encode("cp1252"))
        self.assertEqual(self.kept(), [])
        self.start_app("restore")
        self.asked.assert_not_called()

    def test_deleted_is_gone_and_later_asks_again(self):
        self.crashed()
        win = self.start_app("later")
        self.assertEqual(self.asked.call_count, 1)
        self.assertEqual(win.editor.toPlainText(), "")
        win.close()
        win = self.start_app("delete")
        self.assertEqual(self.asked.call_count, 1)
        win.close()
        self.assertEqual(self.kept(), [])

    def test_saved_or_given_up_work_leaves_no_copy(self):
        Button = self.module.QMessageBox.StandardButton
        win = self.start_app()
        self.work(win, "G00 X11.")
        self.assertEqual(len(self.kept()), 1)
        win.action_save()
        self.assertEqual(self.kept(), [])
        for give_up in (win.action_new, lambda: win._open_recent_file(self.path), win.close):
            self.work(win, "G00 X12.")
            self.assertEqual(len(self.kept()), 1)
            with mock.patch.object(self.module.QMessageBox, "question", return_value=Button.Discard):
                give_up()
            self.assertEqual(self.kept(), [])
        self.assertEqual(os.listdir(self.copies), [], "no lock is left either")

    def test_a_copy_of_what_was_saved_after_all_is_not_offered(self):
        self.crashed("(für)\nG00 X11.\n")
        with open(self.path, "wb") as f:
            f.write("(für)\r\nG00 X11.\r\n".encode("cp1252"))
        self.start_app("restore")
        self.asked.assert_not_called()
        self.assertEqual(self.kept(), [])

    def test_a_file_changed_since_is_pointed_out(self):
        self.crashed()
        self.start_app("later")
        self.assertFalse(self.asked.call_args.args[1])
        os.utime(self.path, (4e9, 4e9))
        self.start_app("later")
        self.assertTrue(self.asked.call_args.args[1])

    def test_a_program_never_saved_and_one_whose_file_is_gone_come_back_too(self):
        win = self.start_app()
        win.editor.setPlainText("G00 X7.")
        win._write_recovery()
        self.crash(win)
        win = self.start_app("restore")
        self.assertEqual(win.editor.toPlainText(), "G00 X7.")
        self.assertIsNone(win.current_file)
        win.recovery.close()
        self.crashed()
        os.remove(self.path)
        win = self.start_app("restore")
        self.assertEqual(win.editor.toPlainText(), "(für)\nG00 X11.\n")

    def test_one_of_several_is_restored_and_the_others_wait(self):
        self.crashed("G00 X1.")
        self.crashed("G00 X2.")
        win = self.start_app("restore")
        self.assertEqual(self.asked.call_count, 1)
        self.assertEqual(win.editor.toPlainText(), "G00 X2.")
        self.assertEqual(len(self.kept()), 2)
        other = self.start_app("restore")
        self.assertEqual(other.editor.toPlainText(), "G00 X1.", "not the work of the open window")

    def test_a_folder_that_cannot_be_used_is_said_and_does_no_harm(self):
        with open(self.copies, "w"):
            pass
        win = self.start_app()
        self.assertIsNone(win.recovery)
        self.assertIn("No copy", win.status.currentMessage())
        win.editor.setPlainText("G00 X1.")
        win._load_file(self.path)

    def test_a_copy_that_cannot_be_written_is_said(self):
        win = self.start_app()
        win.editor.setPlainText("G00 X1.")
        with mock.patch.object(win.recovery, "write", side_effect=OSError("disk full")):
            self.assertFalse(win._write_recovery())
        self.assertIn("disk full", win.status.currentMessage())

    def test_the_question_names_the_file_and_each_button_does_what_it_says(self):
        from vibe_cnc.recovery import SavedWork
        win = self.module.Main()
        self.addCleanup(win.deleteLater)
        work = SavedWork("G00", self.path, self.module.FileFormat(), 0.0)
        seen = []

        def press(name):
            (box,) = [w for w in self.app.topLevelWidgets()
                      if isinstance(w, self.module.QMessageBox) and w.isVisible()]
            seen.append((box.text(), box.informativeText(), box.defaultButton().text()))
            if name is None:
                QTest.keyClick(box, Qt.Key.Key_Escape)
            else:
                (button,) = [b for b in box.buttons() if b.text() == name]
                button.click()

        for name, newer, expected in (("Restore", False, "restore"), ("Delete", False, "delete"),
                                      ("Ask Again Next Time", True, "later"), (None, True, "later")):
            with self.subTest(button=name):
                QTimer.singleShot(50, lambda name=name: press(name))
                self.assertEqual(win._ask_about(work, newer), expected)
                text, more, default = seen[-1]
                self.assertIn("part.nc", text)
                self.assertEqual("changed after that" in more, newer)
                self.assertEqual(default, "Ask Again Next Time" if newer else "Restore")


if __name__ == "__main__":
    unittest.main()
