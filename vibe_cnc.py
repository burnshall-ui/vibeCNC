# vibe_cnc.py — Main program (UI + Wiring) — Vibe CNC
import os
import sys
from datetime import datetime
from functools import partial

from PyQt6.QtCore import Qt, QSize, QTimer, QSettings, QThreadPool
from PyQt6.QtGui import QAction, QKeySequence, QCloseEvent, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QSplitter,
    QTableView, QTextEdit, QLineEdit, QLabel, QPushButton,
    QHeaderView, QFileDialog, QAbstractItemView, QMessageBox, QStatusBar,
    QMenu, QGridLayout, QCheckBox
)

from vibe_cnc.settings_manager import SettingsManager
from vibe_cnc.tool_model import ToolModel
from vibe_cnc.macro_model import MacroModel
from vibe_cnc.gcode_highlighter import GCodeHighlighter, GCodeEditor, TitlePanel
from vibe_cnc.diagnostics import ERROR, Diagnostic, blocking, errors, summary
from vibe_cnc.lint_engine import LintEngine
from vibe_cnc.chuck import CHUCK_UNCONFIGURED, Chuck
from vibe_cnc.editor_analysis import EditorAnalysis
from vibe_cnc.controls import load_control
from vibe_cnc.specs import SpecError
from vibe_cnc import ui_styles, verifier
from vibe_cnc.analysis_prompt import build_analysis_prompt, code_for_review, read_policies
from vibe_cnc.assist_format import AssistFormatter
from vibe_cnc.ai_client import AIClient, backend_of
from vibe_cnc.ai_worker import AIWorker
from vibe_cnc.camotics_bridge import CamoticsBridge
from vibe_cnc.gcode_plotter import GCodePlotterWidget
from vibe_cnc.gcode_completer import install_completer
from vibe_cnc.fold_panel import FoldPanel, FoldSplitter
from vibe_cnc.findings_panel import FindingsPanel
from vibe_cnc.after_pause import AfterPause
from vibe_cnc.dro_panel import DroPanel
from vibe_cnc.timeline import Timeline
from vibe_cnc.playback import PlaybackController, PlaybackFrame
from vibe_cnc.program_file import NEW_ENCODING, FileFormat, read_program, write_program
from vibe_cnc.recovery import Recovery, default_folder
from vibe_cnc.dialogs import FindReplaceDialog, MacroEditorDialog, ToolEditorDialog, SettingsDialog

HERE = os.path.dirname(os.path.abspath(__file__))

CHECK_DELAY_MS = 600        # pause in the typing before the program is linted
RECOVERY_DELAY_MS = 3000    # how much typing a crash may cost
PROGRAM_FILES = "G-Code (*.nc *.txt *.tap *.gcode)"


class Main(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Vibe CNC")
        self.setMinimumSize(QSize(1100, 650))
        # The constructor that takes the format. QSettings("VibeCNC", "VibeCNC")
        # always uses the native store and ignores setDefaultFormat(), so the
        # tests that point the default at a temporary directory still read --
        # and once wrote -- the operator's own settings. In a normal run the
        # default format is the native one, so this is the same store as before.
        self.settings = QSettings(QSettings.defaultFormat(), QSettings.Scope.UserScope,
                                  "VibeCNC", "VibeCNC")
        self.current_file = None
        self.file_format = FileFormat()
        self._saved_text = ""       # what is on disk, capitalised as the editor does it
        self.recovery = None        # the copy of unsaved work; see use_recovery()
        self.recovery_timer = QTimer(self)
        self.recovery_timer.setSingleShot(True)
        self.recovery_timer.setInterval(RECOVERY_DELAY_MS)
        self.recovery_timer.timeout.connect(self._write_recovery)
        self._ai_busy = False

        # --- Simulation State ---
        self.playback = PlaybackController()
        self.sim_timer = QTimer(self)
        self.sim_timer.timeout.connect(self._sim_step)

        # --- Settings & Managers ---
        cfg_path = os.path.join(HERE, "config.yaml")
        self.cfg = SettingsManager(cfg_path)
        self.cfg_colors = self.cfg.colors()
        self.assist_format = AssistFormatter(self.cfg_colors)
        self.control = load_control(self.cfg)
        self.specs = self.control.specs
        self.ai = AIClient(self.cfg, control=self.control)
        chuck = Chuck.from_config(self.cfg)
        self.linter = LintEngine(self.cfg, control=self.control, chuck=chuck)
        self.camotics = CamoticsBridge(self.cfg)

        # --- LEFT: Tools/Macros with tabs ---
        self.table = QTableView()
        self.table.setModel(ToolModel(control=self.control))
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        # Column widths: T=5 chars, D=6 chars, Comment=Rest
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)  # T
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)  # D
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)  # NAME
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setColumnWidth(0, 50)   # T: 5 Zeichen
        self.table.setColumnWidth(1, 60)   # D: 6 Zeichen

        self.macroTable = QTableView()
        self.macroTable.setModel(MacroModel(control=self.control))
        self.macroTable.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.macroTable.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.macroTable.verticalHeader().hide()
        # Column widths: NR=8 chars, NAME=Rest, CATEGORY=normal
        macroHeader = self.macroTable.horizontalHeader()
        macroHeader.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)    # NR
        macroHeader.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)  # NAME
        macroHeader.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)    # CATEGORY
        self.macroTable.setColumnWidth(0, 80)   # NR: 8 Zeichen
        self.macroTable.setColumnWidth(2, 100)  # CATEGORY: normal

        # Tool-Panel with New-Button
        toolPanel = QWidget()
        toolPanelLayout = QVBoxLayout(toolPanel)
        toolPanelLayout.setContentsMargins(0, 0, 0, 0)
        toolPanelLayout.setSpacing(4)
        toolPanelLayout.addWidget(self.table)

        self.btnNewTool = QPushButton("+ NEW TOOL")
        self.btnNewTool.setObjectName("Softkey")
        toolPanelLayout.addWidget(self.btnNewTool)

        # Macro-Panel with New-Button
        macroPanel = QWidget()
        macroPanelLayout = QVBoxLayout(macroPanel)
        macroPanelLayout.setContentsMargins(0, 0, 0, 0)
        macroPanelLayout.setSpacing(4)
        macroPanelLayout.addWidget(self.macroTable)

        self.btnNewMacro = QPushButton("+ NEW MACRO")
        self.btnNewMacro.setObjectName("Softkey")
        macroPanelLayout.addWidget(self.btnNewMacro)

        # --- LEFT: Editor ---
        self.editor = GCodeEditor(self.cfg_colors, control=self.control)
        self.highlighter = GCodeHighlighter(self.editor.document(), self.cfg_colors, control=self.control)
        # What the linter finds in the program, right below it.
        self.findings = FindingsPanel(self.cfg_colors)
        self.findings.chosen.connect(self._go_to_finding)
        self.editor_split = FoldSplitter(self.editor, self.findings, smallest=100)
        self.title_center = TitlePanel("PROGRAM (EDIT) — Vibe CNC", self.editor_split, self.cfg_colors)
        
        # --- Autocomplete: Install after Editor + Models ---
        self.completer = install_completer(self.editor, self.table.model(),
                                           self.macroTable.model(), control=self.control)

        # --- Assist: chat ---
        self.chat = QTextEdit(); self.chat.setReadOnly(True)
        self.input = QLineEdit(); self.input.setPlaceholderText(self.control.profile.assist.PLACEHOLDER)
        # What AI GENERATE is asked for: a whole program, or a piece that goes
        # into one. The operator says it, not the model's answer -- read off
        # the answer, a "complete program" that came back without its M30 was
        # linted as a piece and passed clean. Off at every start: a piece
        # leaves the header and the program end unchecked.
        self.chkSnippet = QCheckBox("Generate a piece of a program (header and M30 not checked)")
        self.chkSnippet.setToolTip("On: AI GENERATE lints the answer as a piece that goes into a "
                                   "program; the header, the spindle start, the retract and the "
                                   "program end are not checked.\n"
                                   "Off: the answer is linted as a whole program.")
        rightBox = QWidget(); rv = QVBoxLayout(rightBox); rv.setContentsMargins(0,0,0,0); rv.setSpacing(6)
        rv.addWidget(self.chat); rv.addWidget(self.input); rv.addWidget(self.chkSnippet)

        # --- Under the simulation: tools, macros and the assist, folding away ---
        self.dock = FoldPanel()
        self.dock.add_page("TOOLS", toolPanel)
        self.dock.add_page("MACROS", macroPanel)
        self.ASSIST_PAGE = self.dock.add_page("ASSIST", rightBox)
        self.dock.show_page(0)

        # --- RIGHT: 2D Plotter ---
        model = self.table.model()
        self.editor_analysis = EditorAnalysis(self.control, chuck, tools=model.tool_data,
                                             tools_available=model.tools_available)
        self.plotter = GCodePlotterWidget(self.cfg_colors, session=self.editor_analysis)
        # The linter reads the program the plot was made from, so it waits for
        # it: by itself it would work out the same things a second time.
        self.live_check = AfterPause(
            self._lint, lambda: None if self.plotter.is_behind() else
            (self.editor.toPlainText(), self.editor_analysis.lint_input()),
            CHECK_DELAY_MS, self)
        self.live_check.done.connect(self._show_findings)
        self.plotter.caught_up.connect(self.live_check.ready)
        # The position display above the picture, the timeline below it.
        self.dro = DroPanel(self.cfg_colors, tool_format=self.control.tool_format,
                            readout_state=self.control.profile.readout_state)
        self.timeline = Timeline(self.cfg_colors)
        simBox = QWidget(); sv = QVBoxLayout(simBox); sv.setContentsMargins(0, 0, 0, 0); sv.setSpacing(0)
        sv.addWidget(self.dro); sv.addWidget(self.plotter, 1); sv.addWidget(self.timeline)
        bottom = TitlePanel("SIMULATION", simBox, self.cfg_colors)
        self.table.model().modelReset.connect(self._on_tools_changed)
        self.plotter.parsed.connect(self._on_program_parsed)
        self.plotter.motion.connect(self._on_tool_moved)
        self.timeline.seek.connect(self._sim_seek)
        self.timeline.speed_changed.connect(self._set_sim_speed)

        # --- SPLITTERS ---
        # The program and the simulation side by side, each the full height:
        # G-code lines are short and many, and the half section needs height
        # far more than width. The panel under the simulation folds away.
        self.vsplit = FoldSplitter(bottom, self.dock, smallest=160)
        self.vsplit.setStretchFactor(0, 3)
        self.vsplit.setStretchFactor(1, 1)
        self.editor_split.setStretchFactor(0, 4)
        self.editor_split.setStretchFactor(1, 1)
        self.split = QSplitter(Qt.Orientation.Horizontal)
        self.split.addWidget(self.title_center)
        self.split.addWidget(self.vsplit)
        # 2 : 3 -- a comment line of sixty characters fits without scrolling.
        # Stretch factors alone do not do it: the first split follows the
        # widgets' size hints, and the plot's is large. setSizes shares out
        # whatever width there is in these proportions; a saved layout,
        # restored later, replaces it.
        self.split.setStretchFactor(0, 2)
        self.split.setStretchFactor(1, 3)
        self.split.setSizes([2000, 3000])
        self.vsplit.setSizes([3000, 1000])
        self.editor_split.setSizes([4000, 1000])

        # --- Operator panel: machine keys on top, program softkeys below ---
        # One grid, so both rows share the same six columns and line up. The
        # machine row is five keys and the run-state display; the program row
        # is six softkeys. No emoji on the keys: some drew as colour emoji and
        # some as text, and a toggle showed the same glyph on and off.
        self.btnCycleStart = QPushButton("CYCLE START"); self.btnCycleStart.setObjectName("CycleStart")
        self.btnFeedHold = QPushButton("FEED HOLD"); self.btnFeedHold.setObjectName("FeedHold")
        self.btnReset = QPushButton("RESET"); self.btnReset.setObjectName("ControlReset")
        self.btnOptStop = QPushButton("○ OPT STOP"); self.btnOptStop.setObjectName("ControlToggle")
        self.btnOptStop.setCheckable(True)
        self.btnSingleBlock = QPushButton("○ SINGLE BLOCK"); self.btnSingleBlock.setObjectName("ControlToggle")
        self.btnSingleBlock.setCheckable(True)
        self.lblRunState = QLabel(); self.lblRunState.setObjectName("RunState")
        self.lblRunState.setAlignment(Qt.AlignmentFlag.AlignCenter)

        # "FILE ▾": new, open, save as and the recent files. Qt also draws an
        # arrow of its own for a button with a menu, which made it a double
        # one; the style sheet hides that one so the label says it once.
        self.btnFile = QPushButton("FILE ▾"); self.btnFile.setObjectName("Softkey")
        self.btnSave = QPushButton("SAVE"); self.btnSave.setObjectName("Softkey")
        self.actNew = QAction("New Program", self, shortcut=QKeySequence.StandardKey.New,
                              triggered=self.action_new)
        self.actOpen = QAction("Open File...", self, shortcut=QKeySequence.StandardKey.Open,
                               triggered=self.action_open)
        # Ctrl+Shift+S is taken: it copies the program to the simulation share.
        self.actSaveAs = QAction("Save As...", self, shortcut=QKeySequence("Ctrl+Alt+S"),
                                 triggered=self.action_save_as)
        self.addActions([self.actNew, self.actOpen, self.actSaveAs])
        self.file_menu = QMenu(self)
        self.btnFile.setMenu(self.file_menu)
        self._update_file_menu()
        # What it does is send the program to CAMotics, the 3D simulation --
        # not to the simulation panel in this window, which "SIM" suggested.
        self.btnSim = QPushButton("CAMOTICS 3D"); self.btnSim.setObjectName("Softkey")
        self.btnAna = QPushButton("AI ANALYZE"); self.btnAna.setObjectName("Softkey")
        self.btnGen = QPushButton("AI GENERATE"); self.btnGen.setObjectName("Softkey")
        self.btnSettings = QPushButton("SETTINGS"); self.btnSettings.setObjectName("Softkey")

        # The run state stands with the three keys that change it.
        machine_row = [self.btnCycleStart, self.btnFeedHold, self.lblRunState,
                       self.btnReset, self.btnOptStop, self.btnSingleBlock]
        program_row = [self.btnFile, self.btnSave, self.btnSim,
                       self.btnAna, self.btnGen, self.btnSettings]
        self._panel_buttons = [w for w in machine_row + program_row
                               if isinstance(w, QPushButton)]

        panel = QWidget(); grid = QGridLayout(panel)
        grid.setContentsMargins(0, 8, 0, 8); grid.setHorizontalSpacing(8); grid.setVerticalSpacing(8)
        for row, (caption, widgets) in enumerate((("MACHINE", machine_row),
                                                  ("PROGRAM", program_row))):
            label = QLabel(caption); label.setObjectName("RowLabel")
            grid.addWidget(label, row, 0)
            for column, widget in enumerate(widgets, start=1):
                grid.addWidget(widget, row, column)
        for column in range(1, 7):
            grid.setColumnStretch(column, 1)
        self._update_run_state()

        # Qt reads "Ctrl" as Cmd on a Mac, so one sequence is right everywhere.
        generate_key = QKeySequence("Ctrl+Return").toString(QKeySequence.SequenceFormat.NativeText)
        self.input.setToolTip(f"Enter: check the program (as AI ANALYZE); the text stays in the box\n"
                              f"{generate_key}: generate G-code from this text (as AI GENERATE)")
        for widget, tip in {
            self.btnCycleStart: "Start the program, or carry on after a hold (Space)",
            self.btnFeedHold: "Pause the program (F)",
            self.btnReset: "Stop and go back to the start of the program (Esc)",
            self.btnOptStop: "Pause playback at optional program stops",
            self.btnSingleBlock: "On: the program runs one block at a time",
            self.lblRunState: "STOP = not running, RUN = running, HOLD = paused",
            self.btnFile: "New program (Ctrl+N), open (Ctrl+O), save under another name (Ctrl+Alt+S), "
                          "or pick one of the recent ones",
            self.btnSave: "Save the program (Ctrl+S). To keep the old one: FILE, Save As...",
            self.btnSim: "Lint and preview in CAMotics (F5). If launch fails, ask before copying "
                         "the original text to the configured VM share.",
            self.btnAna: "Check the program against the policies and ask the AI to review it (Enter in the assist box; Ctrl+L: lint only)",
            self.btnGen: f"Generate G-code from the text in the assist box ({generate_key} in the assist box)",
            self.btnSettings: "Machine, AI, paths and font size",
        }.items():
            widget.setToolTip(tip)

        # --- Status Bar ---
        self.status = QStatusBar()
        self.setStatusBar(self.status)
        self.status.showMessage("Ready", 3000)

        # --- Root ---
        root = QWidget(); v = QVBoxLayout(root)
        v.setContentsMargins(10,10,10,10); v.setSpacing(0)
        v.addWidget(self.split, stretch=1)
        v.addWidget(panel, stretch=0)  # machine keys on top, program softkeys below
        v.setContentsMargins(10,10,10,10)
        self.setCentralWidget(root)

        # --- Style & Scaling ---
        self.setStyleSheet(ui_styles.stylesheet(self.cfg_colors))
        self.base_pt = self.cfg.data['ui'].get('font_base_pt', 12)
        self._apply_scaling()

        # --- Signals ---
        self.btnSave.clicked.connect(self.action_save)
        self.btnAna.clicked.connect(self.action_analyze)
        self.btnGen.clicked.connect(self.action_generate)
        self.btnSim.clicked.connect(self.quick_sim)
        self.btnSettings.clicked.connect(self.action_settings)
        self.input.returnPressed.connect(self.action_analyze)
        # Generating calls the AI on whatever is typed, so it is not the plain
        # Enter. Ctrl+Return is Cmd+Return on a Mac; the keypad's Enter is a
        # different key and gets its own. Only while the box has the focus: from
        # the editor it would run a prompt the user never looked at.
        for sequence in ("Ctrl+Return", "Ctrl+Enter"):
            shortcut = QShortcut(QKeySequence(sequence), self.input)
            shortcut.setContext(Qt.ShortcutContext.WidgetShortcut)
            shortcut.activated.connect(self.action_generate)

        # --- Control Signals ---
        self.btnCycleStart.clicked.connect(self.action_cycle_start)
        self.btnFeedHold.clicked.connect(self.action_feed_hold)
        self.btnOptStop.toggled.connect(self.action_opt_stop_toggled)
        self.btnSingleBlock.toggled.connect(self.action_single_block_toggled)
        self.btnReset.clicked.connect(self.action_reset)

        # --- Plotter Live-Update ---
        self.editor.textChanged.connect(self._on_editor_changed)
        self.editor.cursorPositionChanged.connect(self._on_cursor_changed)
        self.plotter.line_clicked.connect(self._on_plot_clicked)
        
        # --- Tool Integration ---
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.on_tool_right_click)
        self.table.doubleClicked.connect(self.on_tool_double_click)
        self.btnNewTool.clicked.connect(self.on_new_tool_clicked)

        # --- Macro Integration ---
        self.macroTable.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.macroTable.customContextMenuRequested.connect(self.on_macro_right_click)
        self.macroTable.doubleClicked.connect(self.on_macro_double_click)
        self.btnNewMacro.clicked.connect(self.on_new_macro_clicked)
        
        # --- Keyboard Shortcuts ---
        self.addAction(QAction(self, shortcut=Qt.Key.Key_F5, triggered=self.quick_sim))
        self.addAction(QAction(self, shortcut=QKeySequence("Ctrl+Shift+S"), triggered=self.save_and_vm))
        self.addAction(QAction(self, shortcut=QKeySequence("Ctrl+L"), triggered=self.lint_only))
        self.addAction(QAction(self, shortcut=QKeySequence("Ctrl+J"), triggered=self.dock.toggle_folded))
        self.addAction(QAction(self, shortcut=QKeySequence.StandardKey.Find, triggered=self.show_find_dialog))  # Ctrl+F
        self.addAction(QAction(self, shortcut=QKeySequence("Ctrl+H"), triggered=self.show_replace_dialog))  # Ctrl+H
        self.addAction(QAction(self, shortcut=QKeySequence.StandardKey.ZoomIn, triggered=self.zoom_in))
        self.addAction(QAction(self, shortcut=QKeySequence.StandardKey.ZoomOut, triggered=self.zoom_out))
        self.addAction(QAction(self, shortcut=QKeySequence.StandardKey.Save, triggered=self.action_save))

        # Find/Replace Dialog (created on demand)
        self.find_replace_dialog = None

        # --- Control Shortcuts ---
        self.addAction(QAction(self, shortcut=Qt.Key.Key_Space, triggered=self.action_cycle_start))
        self.addAction(QAction(self, shortcut=Qt.Key.Key_F, triggered=self.action_feed_hold))
        self.addAction(QAction(self, shortcut=Qt.Key.Key_Escape, triggered=self.action_reset))

        # UI state
        self._restore_state()

    def _apply_scaling(self):
        ui_styles.apply_scale(
            self, self.base_pt, editor=self.editor, assist=(self.chat, self.input),
            snippet=self.chkSnippet, libraries=(self.table, self.macroTable),
            controls=(*self._panel_buttons, self.lblRunState), dock=self.dock,
            findings=self.findings, dro=self.dro)

    def _set_ai_busy(self, busy: bool):
        self._ai_busy = busy
        for w in [self.btnAna, self.btnGen, self.input, self.chkSnippet]:
            w.setEnabled(not busy)

    def _start_ai_task(self, status_message: str, fn, args, completion_handler):
        if self._ai_busy:
            self.status.showMessage("⚠️ AI task already running", 5000)
            return

        self._set_ai_busy(True)
        self.status.showMessage(status_message, 0)

        worker = AIWorker(fn, args, lambda ok, resp, handler=completion_handler: self._on_ai_task_finished(ok, resp, handler))
        QThreadPool.globalInstance().start(worker)

    def _on_ai_task_finished(self, ok: bool, resp: object, handler):
        try:
            handler(ok, resp)
        finally:
            self._set_ai_busy(False)

    def _show_assist(self):
        """An answer to something the operator asked for opens the assist."""
        self.dock.show_page(self.ASSIST_PAGE)

    def _once_released(self, open_dialog):
        """Open a dialog from a right click, but not before the button is up.

        The click arrives with the press. A dialog opened then keeps the
        release from this window, which took the button for held from there on
        and gave every later click to the table: all keys were dead until the
        next start (macOS)."""
        if QApplication.mouseButtons() == Qt.MouseButton.NoButton:
            open_dialog()
        else:
            QTimer.singleShot(10, lambda: self._once_released(open_dialog))

    def on_macro_double_click(self, index):
        """Double click on Macro → Insert in Editor"""
        if not index.isValid():
            return
        model = self.macroTable.model()
        number = model.rows[index.row()][0]
        text = model.get_call(number)
        if text is None:
            self.status.showMessage("Check the number and call type in the macro editor.", 5000)
            return
        self.editor.textCursor().insertText(text)

    def on_macro_right_click(self, position):
        """Right click on Macro → Edit/Delete Dialog"""
        index = self.macroTable.indexAt(position)
        if not index.isValid():
            return

        row = index.row()
        nr_idx = self.macroTable.model().index(row, 0)
        try:
            nr = int(self.macroTable.model().data(nr_idx, Qt.ItemDataRole.DisplayRole))
        except Exception:
            return

        # Open Macro-Editor Dialog
        self._once_released(
            lambda: MacroEditorDialog(self.macroTable.model(), macro_nr=nr, parent=self).exec())

    def on_new_tool_clicked(self):
        """'+ NEW TOOL' Button - Open dialog for new tool"""
        dialog = ToolEditorDialog(self.table.model(), tool_num=None, parent=self)
        dialog.exec()

    def on_new_macro_clicked(self):
        """'+ NEW MACRO' Button - Open dialog for new macro"""
        dialog = MacroEditorDialog(self.macroTable.model(), macro_nr=None, parent=self)
        dialog.exec()

    def _append_user_message(self, text: str):
        self._show_assist()
        for paragraph in self.assist_format.user_html(text):
            self.chat.append(paragraph)

    def _append_assistant_message(self, role: str, text: str, is_error: bool = False):
        self._show_assist()
        self.chat.append(self.assist_format.assistant_html(role, text, is_error))

    def _append_system_message(self, text: str):
        self.chat.append(self.assist_format.system_html(text))

    def _append_findings(self, findings):
        self._append_lint_result(self.assist_format.findings_html(findings), bool(findings))

    def _append_lint_result(self, html, is_error):
        if self.linter.chuck.face is None:
            html += "<br>" + CHUCK_UNCONFIGURED
        self._append_assistant_message("Lint", html, is_error=is_error)

    def _handle_analyze_response(self, ok: bool, resp: str, role: str):
        if ok:
            self._append_assistant_message(role, resp)
            self.status.showMessage("✅ AI Analysis: Done", 5000)
        else:
            self._append_assistant_message("Error", resp, is_error=True)
            self.status.showMessage("❌ AI Error", 5000)

    def _generate(self, request: str, snippet: bool):
        """On the worker thread: draft, lint and correct, all of it, so the
        window gets one result. The linter only reads its config here."""
        return True, verifier.verify(self.ai, request, self.ai.generate_prompt(), self.linter,
                                     snippet=snippet, specs=self.specs)

    def _handle_generate_response(self, ok: bool, resp, who: str):
        """The answer the loop ended with, then what the linter says of it.
        Nothing goes into the editor: the operator reads it and puts it there."""
        outcome = resp if ok else None
        if not isinstance(outcome, verifier.Outcome) or not outcome.attempts:
            error = outcome.error if isinstance(outcome, verifier.Outcome) else resp
            self._append_assistant_message("Error", error, is_error=True)
            self.status.showMessage("❌ AI Error", 5000)
            return

        shown = outcome.best or outcome.draft
        self._append_assistant_message(who, self.assist_format.answer_html(shown.answer))
        self._append_lint_result(self.assist_format.verdict_html(outcome), not outcome.lint_clean)
        self.status.showMessage(f"{'✅' if outcome.lint_clean else '⚠️'} Code generated — "
                                f"{self.assist_format.verdict(outcome)}", 8000)

    def _on_tools_changed(self):
        """Rebuild the toolpath even when only the active tool's geometry changed."""
        if self.sim_state != "STOPPED":
            self._sim_stop()
        model = self.table.model()
        self.plotter.set_tools(model.tool_data, available=model.tools_available)
        self._check_soon()

    def _on_editor_changed(self):
        """A new program invalidates both the running and the held cursor."""
        code = self.editor.toPlainText()
        if self.sim_state != "STOPPED" and code != self.editor_analysis.source:
            self._sim_stop()
        self.editor_analysis.source = code
        self.plotter.update_plot()
        self._check_soon()
        if self.recovery is not None and not self.recovery_timer.isActive():
            self.recovery_timer.start()

    def _check_soon(self):
        """What the list says is of the program before this change."""
        self.findings.set_outdated()
        self.live_check.changed()

    def _on_cursor_changed(self):
        """Cursor position in editor → Highlight in plot"""
        cursor = self.editor.textCursor()
        line_num = cursor.blockNumber() + 1  # QTextEdit counts from 0
        self.plotter.highlight_line(line_num)

    def _on_plot_clicked(self, line_num: int):
        """Click in plot → Jump to line in editor"""
        self._go_to(line_num)

    def _go_to_finding(self, finding):
        """Click on a finding → Jump to the word it is about"""
        self._go_to(finding.line, finding.token)
        if finding.hint:
            self.status.showMessage(f"Line {finding.line}, fix: {finding.hint}", 30000)

    def _go_to(self, line_num: int, word: str | None = None):
        cursor = self.editor.textCursor()
        # Go to line (line_num is 1-based)
        block = self.editor.document().findBlockByLineNumber(line_num - 1)
        if block.isValid():
            before = block.text().partition(word)[0] if word and word in block.text() else ""
            # Qt counts UTF-16 units.
            cursor.setPosition(block.position() + len(before.encode("utf-16-le")) // 2)
            self.editor.setTextCursor(cursor)
            self.editor.centerCursor()
            self.editor.setFocus()

    # --- Control Actions ---
    def action_cycle_start(self):
        """CYCLE START Button → Starts/Resumes 2D simulation"""
        single_block = self.btnSingleBlock.isChecked()
        opt_stop = self.btnOptStop.isChecked()

        mode_info = []
        if single_block:
            mode_info.append("SINGLE BLOCK")
        if opt_stop:
            mode_info.append("OPT STOP")

        mode_str = f" ({', '.join(mode_info)})" if mode_info else ""
        self._append_system_message(f"CYCLE START{mode_str}")

        # Start 2D simulation
        self._sim_start()

    def action_feed_hold(self):
        """FEED HOLD Button → Pauses simulation"""
        self._append_system_message("FEED HOLD")
        self._sim_pause()

    def action_reset(self):
        """RESET Button / Esc → Stops the simulation and goes back to the start"""
        if self.sim_state == "STOPPED":
            return
        self._append_system_message("RESET")
        self._sim_stop()

    def action_opt_stop_toggled(self, checked: bool):
        """Enable or skip optional program stops."""
        state = "ON" if checked else "OFF"
        self.btnOptStop.setText(("● " if checked else "○ ") + "OPT STOP")
        self.status.showMessage(f"Optional stop: {state}", 2000)
        self._append_system_message(f"Optional stop → {state}")

    def action_single_block_toggled(self, checked: bool):
        """SINGLE BLOCK Toggle → Single block mode"""
        state = "ON" if checked else "OFF"
        self.btnSingleBlock.setText(("● " if checked else "○ ") + "SINGLE BLOCK")
        self.status.showMessage(f"Single block: {state}", 2000)
        self._append_system_message(f"Single block → {state}")

    def _update_run_state(self):
        """Shows STOP / RUN / HOLD, and the line it is at while the program is not stopped"""
        word, colour = ui_styles.RUN_STATES[self.sim_state]
        text = f"● {word}"
        if self.sim_state != "STOPPED" and self.sim_shown_line:
            text += f"  line {self.sim_shown_line}"
        self.lblRunState.setText(text)
        self.lblRunState.setStyleSheet(f"color:{colour};")

    # --- Playback controls and display ---
    @property
    def sim_state(self):
        return self.playback.state

    @property
    def sim_current_line(self):
        return self.playback.current_line

    @property
    def sim_shown_line(self):
        return self.playback.shown_line

    @property
    def sim_move(self):
        return self.playback.move

    def _sim_start(self):
        if self.sim_state == "RUNNING":
            return
        if not self.editor.toPlainText().strip():
            self.status.showMessage("No program to run. Open one with FILE, or type it.", 0)
            return
        fresh = self.sim_state == "STOPPED"
        if fresh:
            # Start can beat the editor's delayed redraw.
            self.plotter.set_gcode(self.editor.toPlainText())
        if self.editor_analysis.current.parse_error:
            self.status.showMessage(self.editor_analysis.current.parse_error, 0)
            return
        self.playback.start()
        if fresh:
            self.dro.clear()
            self.plotter.set_live_max_line(0)
            self.timeline.set_progress(0)
            self.editor.set_sim_line(1)
        # A single block answers to the press, without the pause between lines.
        self.sim_timer.start(0 if self.btnSingleBlock.isChecked() else self._sim_interval())
        self.status.showMessage("Simulation running" if fresh else "Simulation resumed", 0)
        self._append_system_message("Simulation started" if fresh else "Simulation resumed")
        self._update_run_state()

    def _sim_interval(self) -> int:
        return self.playback.interval(self.btnSingleBlock.isChecked())

    def _cycle_interval(self) -> int:
        return self.playback.cycle_interval()

    def _sim_step(self):
        frame = self.playback.step(single_block=self.btnSingleBlock.isChecked(),
                                   optional_stop=self.btnOptStop.isChecked())
        if frame is None:
            return
        if frame.line:
            block = self.editor.document().findBlockByLineNumber(frame.line - 1)
            if block.isValid():
                cursor = self.editor.textCursor()
                cursor.setPosition(block.position())
                self.editor.setTextCursor(cursor)
                self.editor.centerCursor()
            self._show_frame(frame)
        if self.sim_state == "STOPPED":
            self._clear_sim_display()
            if frame.reason == "incomplete":
                message = self.playback.analysis.limit.message
                self.status.showMessage(message, 0)
                self._append_system_message(message)
            else:
                self._append_system_message(f"Program finished ({frame.code})" if frame.code
                                            else "End of input")
        elif self.sim_state == "PAUSED":
            self.sim_timer.stop()
            if frame.code:
                label = "OPTIONAL STOP" if frame.reason == "optional" else "PROGRAM STOP"
                message = f"{frame.code} - {label} (line {frame.line})"
                self._append_system_message(message)
                self.status.showMessage(message, 0)
            else:
                self.status.showMessage(f"SINGLE BLOCK: line {frame.line} done. CYCLE START runs the next block; "
                                        "switch SINGLE BLOCK off to run through.", 0)
        else:
            self.sim_timer.setInterval(frame.interval_ms)
            text = self.playback.lines[frame.line - 1]
            self.status.showMessage(f"SIM line {frame.line}: {text[:30]}{'...' if len(text) > 30 else ''}", 0)

    def _sim_pause(self):
        if self.sim_state == "RUNNING":
            self.playback.pause()
            self.sim_timer.stop()
            self.status.showMessage("Simulation paused. CYCLE START carries on, RESET goes back to the start.", 0)
            self._update_run_state()
        elif self.sim_state == "PAUSED":
            self.status.showMessage("Already on hold. CYCLE START carries on, RESET goes back to the start.", 0)
        else:
            self.status.showMessage("Nothing is running. CYCLE START starts the program.", 5000)

    def _sim_stop(self):
        self.playback.reset()
        self._clear_sim_display()

    def _clear_sim_display(self):
        self.sim_timer.stop()
        self.status.showMessage("Simulation stopped", 3000)
        self._update_run_state()
        self.editor.clear_sim_line()
        self.dro.clear()
        self.timeline.clear_progress()
        self.plotter.clear_live_max_line()

    def _show_frame(self, frame: PlaybackFrame):
        """Keep the editor, tool, readout and playhead together on steps and seeks."""
        self.editor.set_sim_line(frame.line or 1)
        self.plotter.highlight_line(frame.line or 1)
        if frame.step is None:
            self.plotter.set_live_max_line(frame.line, glide_ms=frame.glide_ms)
        else:
            self.plotter.set_live_step(frame.line, frame.step, glide_ms=frame.glide_ms)
        if frame.line:
            modal = self.playback.modal_at(frame.line)
            self.dro.set_state(modal, tool_items=self.playback.analysis.tool_items)
            self.dro.set_block(self.playback.lines[frame.line - 1])
        else:
            self.dro.clear()
            self.timeline.set_progress(0)
        self._update_run_state()

    def _on_tool_moved(self, x: float, z: float, made: int, gliding: float, move: str):
        """The simulation moved the tool: the display and the playhead follow."""
        if self.sim_state == "STOPPED":
            return
        self.dro.set_position(x, z, move)
        self.timeline.set_progress(made, gliding)

    def _on_program_parsed(self):
        self.playback.load(self.editor_analysis.current, self.plotter.playback)
        self.timeline.set_moves(self.playback.index.weights(), self.plotter.move_colours())

    def _set_sim_speed(self, speed: float):
        self.playback.set_speed(speed)
        if self.sim_state == "RUNNING":
            self.sim_timer.setInterval(self._sim_interval())
        self.status.showMessage(f"Playback at {speed:g}x", 2000)

    def _sim_seek(self, made: int):
        fresh = self.sim_state == "STOPPED"
        if fresh:
            self.plotter.set_gcode(self.editor.toPlainText())
        if self.editor_analysis.current.parse_error:
            return
        frame = self.playback.seek(made)
        if frame is None:
            return
        if fresh:
            self.sim_timer.stop()
            self._append_system_message("Simulation held at the timeline position")
        if self.sim_state == "RUNNING":
            self.sim_timer.setInterval(self._sim_interval())
        self._show_frame(frame)

    def resizeEvent(self, e):
        super().resizeEvent(e); self._apply_scaling()

    def zoom_in(self):  self.base_pt = min(self.base_pt + 1, 24); self._apply_scaling()
    def zoom_out(self): self.base_pt = max(self.base_pt - 1, 8);  self._apply_scaling()

    # --- Find/Replace ---
    def show_find_dialog(self):
        """Ctrl+F: Open Find/Replace Dialog in Find mode"""
        if self.find_replace_dialog is None:
            self.find_replace_dialog = FindReplaceDialog(self.editor, self)

        # If text is selected, use it as search text
        cursor = self.editor.textCursor()
        if cursor.hasSelection():
            selected_text = cursor.selectedText()
            self.find_replace_dialog.find_input.setText(selected_text)

        self.find_replace_dialog.show()
        self.find_replace_dialog.raise_()
        self.find_replace_dialog.activateWindow()
        self.find_replace_dialog.find_input.setFocus()
        self.find_replace_dialog.find_input.selectAll()

    def show_replace_dialog(self):
        """Ctrl+H: Open Find/Replace Dialog in Replace mode"""
        if self.find_replace_dialog is None:
            self.find_replace_dialog = FindReplaceDialog(self.editor, self)

        # If text is selected, use it as search text
        cursor = self.editor.textCursor()
        if cursor.hasSelection():
            selected_text = cursor.selectedText()
            self.find_replace_dialog.find_input.setText(selected_text)

        self.find_replace_dialog.show()
        self.find_replace_dialog.raise_()
        self.find_replace_dialog.activateWindow()
        self.find_replace_dialog.replace_input.setFocus()  # Focus on Replace field

    # --- Recent Files ---
    def _get_recent_files(self):
        """Load Recent Files from Settings (max 5)"""
        recent = self.settings.value("recent_files", [])
        if not isinstance(recent, list):
            recent = []
        return recent[:5]  # Max 5

    def _add_to_recent_files(self, filepath):
        """Add file to Recent Files list"""
        recent = self._get_recent_files()

        # Remove duplicates
        if filepath in recent:
            recent.remove(filepath)

        # Insert at first position
        recent.insert(0, filepath)

        # Keep max 5
        recent = recent[:5]

        # Save
        self.settings.setValue("recent_files", recent)

        # Update UI
        self._update_file_menu()

    def _update_file_menu(self):
        """New, open and save as, then the recent files"""
        self.file_menu.clear()
        self.file_menu.addActions([self.actNew, self.actOpen, self.actSaveAs])

        recent = self._get_recent_files()

        if recent:
            self.file_menu.addSeparator()
            self.file_menu.addSection("Recently Opened:")

            for filepath in recent:
                # Check if file still exists
                if not os.path.exists(filepath):
                    continue

                filename = os.path.basename(filepath)
                action = self.file_menu.addAction(filename)
                # Lambda with default argument to capture filepath
                action.triggered.connect(lambda checked=False, p=filepath: self._open_recent_file(p))

    # --- Unsaved changes ---
    def _as_saved(self, text: str) -> str:
        """The text as the editor would leave it. It capitalises a loaded
        program by itself, and that alone is no change of the operator's."""
        return "\n".join(map(self.control.profile.syntax.uppercase, text.split("\n")))

    def has_unsaved_changes(self) -> bool:
        return self._as_saved(self.editor.toPlainText()) != self._saved_text

    def _may_replace_program(self) -> bool:
        """Ask before the program in the editor is lost. False: leave it there."""
        if not self.has_unsaved_changes():
            return True
        name = os.path.basename(self.current_file) if self.current_file else "The program"
        reply = QMessageBox.question(
            self, "Unsaved changes", f"{name} has unsaved changes. Save them?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
            | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Save)
        if reply == QMessageBox.StandardButton.Save:
            return self.action_save()
        return reply == QMessageBox.StandardButton.Discard

    def _open_recent_file(self, filepath):
        """Open a file from the Recent Files list"""
        if not os.path.exists(filepath):
            QMessageBox.warning(self, "File Not Found", f"File no longer exists:\n{filepath}")
            # Remove from Recent Files
            recent = self._get_recent_files()
            if filepath in recent:
                recent.remove(filepath)
                self.settings.setValue("recent_files", recent)
                self._update_file_menu()
            return

        if self._may_replace_program():
            self._load_file(filepath)

    def _load_file(self, path):
        """Load file into editor"""
        try:
            content, file_format = read_program(path)
        except OSError as e:
            msg = e.strerror if getattr(e, "strerror", None) else str(e)
            QMessageBox.warning(self, "Open Failed", f"{path}\n\n{msg}")
            self.status.showMessage("❌ Open failed", 5000)
            return

        self._show_program(content, path, file_format, on_disk=content)
        self._forget_recovery()
        self.status.showMessage(f"Loaded: {os.path.basename(path)}", 3000)

        # Add to Recent Files
        self._add_to_recent_files(path)

    def _show_program(self, text, path, file_format, *, on_disk):
        """Put another program into the editor. on_disk: what its file holds."""
        self.editor.setPlainText(text)
        self._saved_text = self._as_saved(on_disk)
        self.current_file = path
        self.file_format = file_format
        self._show_title()
        self.editor.clear_error_lines()

    def _show_title(self):
        name = f"{os.path.basename(self.current_file)} — " if self.current_file else ""
        self.title_center.header.setText(f"PROGRAM (EDIT) — {name}Vibe CNC")

    # --- File Ops ---
    def action_new(self):
        """An empty editor. Its first save asks for a name."""
        if not self._may_replace_program():
            return
        self._show_program("", None, FileFormat(), on_disk="")
        self._forget_recovery()
        self.editor.setFocus()
        self.status.showMessage("New program", 3000)

    def action_open(self):
        if not self._may_replace_program():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Open Program", "", f"{PROGRAM_FILES};;All Files (*)")
        if path:
            self._load_file(path)

    def action_save(self) -> bool:
        """Save the program the way its file had it. False when nothing was written."""
        path = self.current_file or self._ask_save_path("Save Program")
        return bool(path) and self._save_to(path)

    def action_save_as(self) -> bool:
        """Save under another name and go on with that file; the old one stays as it is."""
        path = self._ask_save_path("Save Program As")
        return bool(path) and self._save_to(path)

    def _ask_save_path(self, title: str) -> str:
        """Suggests the file itself; for a new program, the folder used last."""
        suggested = self.current_file
        if not suggested:
            recent = self._get_recent_files()
            suggested = os.path.join(os.path.dirname(recent[0]) if recent else "", "YOUR_PART.nc")
        return QFileDialog.getSaveFileName(self, title, suggested, PROGRAM_FILES)[0]

    def _save_to(self, target_path: str) -> bool:
        text = self.editor.toPlainText()
        try:
            written = write_program(target_path, text, self.file_format)
        except (OSError, UnicodeError) as e:
            msg = e.strerror if getattr(e, "strerror", None) else str(e)
            QMessageBox.warning(self, "Save Failed", f"{target_path}\n\n{msg}")
            self.status.showMessage("❌ Save failed", 5000)
            return False

        converted = written.encoding != self.file_format.encoding
        self.file_format = written
        self._saved_text = self._as_saved(text)
        self.current_file = target_path
        self._show_title()
        self._forget_recovery()
        note = (f" as {NEW_ENCODING.upper()}, its old encoding lacks a character"
                if converted else "")
        self.status.showMessage(f"Saved: {os.path.basename(target_path)}{note}", 3000)

        # Add to Recent Files
        self._add_to_recent_files(target_path)
        return True

    # --- Unsaved work, kept for the start after a crash ---
    def use_recovery(self, folder: str):
        """Keep a copy of unsaved work in the folder, and offer what an earlier
        run left there. main() asks for it: a window alone, as in the tests,
        touches no folder of the operator's."""
        try:
            self.recovery = Recovery(folder)
            leftovers = self.recovery.leftovers()
        except OSError as error:
            self.recovery = None
            self.status.showMessage(f"⚠️ No copy of unsaved work is kept: {error}", 0)
            return
        for index, leftover in enumerate(leftovers):
            if self._settle_leftover(leftover):
                for later in leftovers[index + 1:]:
                    later.keep()    # one editor: the next start offers them
                return

    def _settle_leftover(self, leftover) -> bool:
        """Restore, delete or keep it, as the operator says. True: restored."""
        work = leftover.work
        on_disk, newer = "", False
        if work.path:
            try:
                on_disk, _ = read_program(work.path)
                newer = os.path.getmtime(work.path) > work.saved_at
            except OSError:
                pass            # gone or out of reach; the copy still has it all
        if self._as_saved(work.text) == self._as_saved(on_disk):
            leftover.discard()  # it was saved after all
            return False
        answer = self._ask_about(work, newer)
        if answer == "delete":
            leftover.discard()
        elif answer == "restore":
            self._show_program(work.text, work.path, work.file_format, on_disk=on_disk)
            if self._write_recovery():
                leftover.discard()
            else:
                leftover.keep()
            self.status.showMessage("Unsaved changes restored. They are not in the file until you save.",
                                    15000)
            return True
        else:
            leftover.keep()
        return False

    def _ask_about(self, work, newer: bool) -> str:
        name = os.path.basename(work.path) if work.path else "a program that was never saved"
        when = datetime.fromtimestamp(work.saved_at).strftime("%Y-%m-%d %H:%M")
        box = QMessageBox(QMessageBox.Icon.Question, "Unsaved changes",
                          f"Vibe CNC was not closed properly. There are unsaved changes to {name} "
                          f"from {when}.", parent=self)
        if newer:
            box.setInformativeText("Careful: the file itself was changed after that. Restored and "
                                   "saved, the older changes would replace it.")
        restore = box.addButton("Restore", QMessageBox.ButtonRole.AcceptRole)
        delete = box.addButton("Delete", QMessageBox.ButtonRole.DestructiveRole)
        later = box.addButton("Ask Again Next Time", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(later if newer else restore)
        box.setEscapeButton(later)
        box.exec()
        return {restore: "restore", delete: "delete"}.get(box.clickedButton(), "later")

    def _write_recovery(self) -> bool:
        """Bring the copy up to date. False: it could not be written."""
        if self.recovery is None:
            return False
        text = self.editor.toPlainText()
        try:
            if text.strip() and self.has_unsaved_changes():
                self.recovery.write(text, self.current_file, self.file_format)
            else:
                self.recovery.clear()
        except OSError as error:
            self.status.showMessage(f"⚠️ Unsaved work could not be copied: {error}", 0)
            return False
        return True

    def _forget_recovery(self):
        """The program in the editor is the one on disk."""
        self.recovery_timer.stop()
        self._write_recovery()

    # --- Lint ---
    def _lint(self, code, parsed):
        """None for an empty editor: a missing header is no fault of no program."""
        if not code.strip():
            return None
        try:
            return self.linter.run_all(code, parsed=parsed)
        except Exception as error:
            # Half a word can be typed at any time. Whatever that does to a
            # rule, it must not look like a program without findings.
            return [Diagnostic(1, ERROR, "CHECK_FAILED",
                               f"The check stopped with an error ({type(error).__name__}: {error}). "
                               "This program is not checked.")]

    def _show_findings(self, findings):
        """In the list and at the line numbers; those are red for errors and warnings only."""
        self.findings.show_findings(findings)
        lines = [f.line for f in blocking(findings or ())]
        if lines:
            self.editor.set_error_lines(lines)
        else:
            self.editor.clear_error_lines()

    def _lint_editor(self):
        """Check the current text now, for an action that needs the result."""
        code = self.editor.toPlainText()
        findings = self.linter.run_all(code, parsed=self.editor_analysis.lint_input())
        self.live_check.settled()
        self._show_findings(findings)
        return code, findings

    def quick_sim(self):
        """One lint and preview path for F5 and the CAMotics button."""
        code, findings = self._lint_editor()
        prepare = self.control.profile.prepare_camotics
        blocked = next((f for f in findings if f.rule in ("PARSER_FAILED", "SIMULATION_INCOMPLETE")), None)
        if blocked or prepare is None:
            message = blocked.message if blocked else "This control has no CAMotics preview."
            QMessageBox.warning(self, "CAMotics unavailable", message)
            return
        try:
            preview = prepare(code)
        except ValueError as exc:
            QMessageBox.warning(self, "CAMotics unavailable", str(exc))
            return

        warnings = []
        stop = errors(findings)
        if stop:
            warnings.append(summary(findings) + "\n" +
                            "\n".join(f"• Line {f.line}: {f.message}" for f in stop[:5]))
        if preview.notice:
            warnings.append(preview.notice)
        if warnings:
            reply = QMessageBox.question(
                self, "CAMotics preview", "\n\n".join(warnings) + "\n\nStart CAMotics anyway?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if reply != QMessageBox.StandardButton.Yes:
                self.status.showMessage("CAMotics preview cancelled", 5000)
                return

        self.status.showMessage("Starting CAMotics...", 2000)
        ok, msg = self.camotics.quick_sim(preview.text)
        if ok:
            self.status.showMessage(msg, 5000)
            return

        self.status.showMessage("CAMotics failed to start", 5000)
        share = self.cfg.data.get("paths", {}).get("sim_share")
        if not share:
            QMessageBox.warning(self, "CAMotics Error", msg)
            return
        filename = datetime.now().strftime("sim_%Y%m%d_%H%M%S_%f.nc")
        reply = QMessageBox.question(
            self, "CAMotics failed to start",
            f"{msg}\n\nCopy the original editor text to the VM share?\n{share}\n{filename}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if reply == QMessageBox.StandardButton.Yes:
            self._copy_original_to_vm(code, filename)

    def save_and_vm(self):
        """Ctrl+Shift+S explicitly copies the original editor text, even with findings."""
        code, findings = self._lint_editor()
        if findings:
            self._append_findings(findings)
        filename = os.path.basename(self.current_file) if self.current_file else "live_test.nc"
        self._copy_original_to_vm(code, filename)

    def _copy_original_to_vm(self, code, filename):
        # Copy to VM
        self.status.showMessage("⚙️ Copying to VM...", 2000)
        ok, msg = self.camotics.save_and_copy_to_vm(code, filename)
        
        if ok:
            self.status.showMessage(f"✅ VM-Copy: {filename}", 5000)
            self._append_system_message(f"✅ File copied to VM: {msg}")
        else:
            self.status.showMessage("❌ VM Copy Error", 5000)
            QMessageBox.warning(self, "VM Copy Error", msg)

    # --- Lint Only (Ctrl+L) ---
    def lint_only(self):
        """Ctrl+L: Only linting, without AI"""
        _, findings = self._lint_editor()
        if findings:
            self.status.showMessage(f"⚠️ Lint: {summary(findings)}", 5000)
        else:
            self.status.showMessage("✅ Lint: OK", 3000)
        self._append_findings(findings)

    # --- Lint & AI ---
    def action_analyze(self):
        """AI: ANALYZE Button + Enter in Input"""
        # What is typed in the assist box is no part of an analysis -- the
        # program and the policies are. It used to be echoed into the chat and
        # cleared, so pressing Enter on "Write G71 ..." lost the text and
        # showed it as if it had been sent. It stays where it is, for AI
        # GENERATE.
        code, findings = self._lint_editor()
        self._append_findings(findings)

        if self.cfg.data['ai'].get('offline', False):
            self._append_assistant_message("VibeCNC", "Offline mode active — no AI queries.", is_error=True)
            self.status.showMessage("⚠️ Offline Mode", 3000)
            return

        # Build context
        selected = self.editor.textCursor().selectedText().replace('\u2029', '\n')
        if selected.strip():
            snippet, total = selected, 0
        else:
            # A long program is cut short. The operator is told how much the
            # AI reads, as the model is: the linter above read all of it.
            shown = code_for_review(code)
            snippet, total = shown.code, shown.total
            if shown.cut:
                self._append_assistant_message("VibeCNC", self.assist_format.cut_note_html(shown),
                                               is_error=True)
        # The same function builds the prompt for evals/review_eval.py, so
        # what the eval measures is what this button sends.
        prompt = build_analysis_prompt(snippet,
                                       read_policies(os.path.join(HERE, "policies.md")),
                                       self.table.model().payload, self.specs, total, control=self.control)
        # ask() picks the backend, as for a generation. Choosing it here sent
        # every mode but "claude" to Ollama, "anthropic" included.
        role = "Claude" if backend_of(self.cfg.data['ai']) == 'claude' else "LLM"
        self._start_ai_task("⚙️ AI analysis running...", self.ai.ask, (prompt, self.ai.review_prompt()), lambda ok, resp, role=role: self._handle_analyze_response(ok, resp, role))

    def action_generate(self):
        """KI: GEN-CODE Button"""
        user = self.input.text().strip()
        if not user:
            user = self.control.profile.assist.DEFAULT_REQUEST

        # Show user input and clear
        self._append_user_message(user)
        self.input.clear()

        if self.cfg.data['ai'].get('offline', False):
            self._append_assistant_message("VibeCNC", self.control.profile.assist.OFFLINE_GENERATION, is_error=True)
            self.status.showMessage("⚠️ Offline Mode", 3000)
            return

        # The answer format -- one code block, read out and linted -- is the
        # verifier's: the reader and the request must agree. It asked for HTML
        # with the code in a styled <pre> before; a fenced block is what every
        # model writes most reliably, and the chat renders it.
        who = "Claude" if backend_of(self.cfg.data['ai']) == 'claude' else "LLM"
        snippet = self.chkSnippet.isChecked()
        self._start_ai_task("⚙️ AI generating code, then linting it...", self._generate,
                            (user, snippet),
                            lambda ok, resp, who=who: self._handle_generate_response(ok, resp, who))

    # --- Settings ---
    def action_settings(self):
        """SETTINGS Button → Open Settings Dialog"""
        dialog = SettingsDialog(self.cfg, parent=self)
        dialog.exec()

    # --- Tool Integration Handlers ---
    def on_tool_right_click(self, position):
        """Right click: Open tool editor dialog"""
        index = self.table.indexAt(position)
        if not index.isValid():
            return

        row = index.row()
        tool_row = self.table.model().rows[row]
        tool_num = tool_row[0]

        # Open tool editor
        self._once_released(lambda: ToolEditorDialog(self.table.model(), tool_num, self).exec())
    
    def on_tool_double_click(self, index):
        """Insert the selected tool. Library limits are not cutting parameters."""
        if not index.isValid():
            return
        model = self.table.model()
        number, _, name = model.rows[index.row()]
        code = model.get_tool_code(number)
        if code is None:
            label = model.tool_format.label(number)
            self.status.showMessage(f"Check the station and offset for {label} in the tool editor.", 5000)
            return
        self.editor.textCursor().insertText(code)
        self.status.showMessage(f"Tool {code} loaded: {name}", 3000)

    # --- Persistence ---
    def closeEvent(self, e: QCloseEvent):
        if not self._may_replace_program():
            e.ignore()
            return
        self._save_state()
        self.live_check.settled()
        self.recovery_timer.stop()
        if self.recovery is not None:
            self.recovery.close()
            self.recovery = None
        # Stop the repeating timers before the widgets they fire into are torn
        # down. A timer that fires into a half-destroyed widget tree is the
        # cheap half of the shutdown problem; see main() for the other half.
        self.sim_timer.stop()
        self.plotter.shutdown()
        return super().closeEvent(e)
    
    def _save_state(self):
        self.settings.setValue("geometry", self.saveGeometry())
        # Under new keys: "splitter" and "vsplitter" hold the layout before the
        # program and the simulation stood side by side, and restoring those
        # into these splitters gave nonsense sizes.
        self.settings.setValue("layout2/split", self.split.saveState())
        self.settings.setValue("layout2/vsplit", self.vsplit.saveState())
        self.settings.setValue("layout2/dock_page", self.dock.current_index())
        self.settings.setValue("layout2/dock_folded", self.dock.is_folded())
        if self.vsplit.panel_height:
            self.settings.setValue("layout2/dock_height", self.vsplit.panel_height)
        self.settings.setValue("layout2/editor_split", self.editor_split.saveState())
        self.settings.setValue("layout2/findings_folded", self.findings.is_folded())
        if self.editor_split.panel_height:
            self.settings.setValue("layout2/findings_height", self.editor_split.panel_height)
        self.settings.setValue("base_pt", self.base_pt)
        self.settings.setValue("opt_stop", self.btnOptStop.isChecked())
        self.settings.setValue("single_block", self.btnSingleBlock.isChecked())

    def _restore_state(self):
        g = self.settings.value("geometry")
        if g is not None: self.restoreGeometry(g)
        s = self.settings.value("layout2/split")
        if s is not None: self.split.restoreState(s)
        vs = self.settings.value("layout2/vsplit")
        if vs is not None: self.vsplit.restoreState(vs)
        dh = self.settings.value("layout2/dock_height", 0, type=int)
        if dh > 0: self.vsplit.panel_height = dh
        page = self.settings.value("layout2/dock_page", 0, type=int)
        if 0 <= page < len(self.dock.tabs): self.dock.show_page(page)
        if self.settings.value("layout2/dock_folded", False, type=bool):
            self.dock.set_folded(True)
        es = self.settings.value("layout2/editor_split")
        if es is not None: self.editor_split.restoreState(es)
        fh = self.settings.value("layout2/findings_height", 0, type=int)
        if fh > 0: self.editor_split.panel_height = fh
        if self.settings.value("layout2/findings_folded", False, type=bool):
            self.findings.set_folded(True)
        bp = self.settings.value("base_pt")
        if bp is not None: self.base_pt = int(bp)
        opt = self.settings.value("opt_stop", False, type=bool)
        if opt: self.btnOptStop.setChecked(True)
        sb = self.settings.value("single_block", False, type=bool)
        if sb:
            self.btnSingleBlock.setChecked(True)
            self.status.showMessage("SINGLE BLOCK is on, as it was left: CYCLE START runs one block at a time.", 0)

def main() -> int:
    # High-DPI Support for Windows 11
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "1"
    os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "1"
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(sys.argv)
    try:
        win = Main()
    except SpecError as error:
        QMessageBox.critical(None, "Control configuration error", str(error))
        return 1
    win.show()
    # Once the window is drawn: it may ask a question.
    QTimer.singleShot(0, partial(win.use_recovery, default_folder()))
    rc = app.exec()

    # Tear Qt down here rather than leaving it to the interpreter.
    #
    # As module-level globals, app and win used to survive until _Py_Finalize,
    # where PyQt's atexit hook walks every sip wrapper it still knows about --
    # including ones whose C++ object Qt had already destroyed on its way out.
    # On macOS that showed up as an intermittent bus error inside
    # sip_api_visit_wrappers, after the program had otherwise finished its work.
    # Deleting in a known order while the interpreter is still healthy removes
    # the race rather than narrowing it.
    #
    # The wait is bounded and happens after the window is gone, so a slow AI
    # request delays only the exit, never the closing of the window.
    QThreadPool.globalInstance().waitForDone(5000)
    win.deleteLater()
    app.processEvents()
    del win
    del app
    return rc


if __name__ == "__main__":
    sys.exit(main())

