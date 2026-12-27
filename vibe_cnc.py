# vibe_cnc.py — Main program (UI + Wiring) — Vibe CNC
import html, os, sys, re
from datetime import datetime

from PyQt6.QtCore import Qt, QSize, QTimer, QSettings, QObject, pyqtSignal, QRunnable, QThreadPool, pyqtSlot
from PyQt6.QtGui import QFont, QAction, QKeySequence, QCloseEvent, QShortcut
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
from vibe_cnc.diagnostics import blocking, errors, summary
from vibe_cnc.lint_engine import LintEngine
from vibe_cnc.specs import load_specs
from vibe_cnc import verifier
from vibe_cnc.analysis_prompt import build_analysis_prompt, code_for_review, cut_note, read_policies
from vibe_cnc.ai_client import AIClient, backend_of
from vibe_cnc.camotics_bridge import CamoticsBridge
from vibe_cnc.gcode_plotter import GCodePlotterWidget
from vibe_cnc.gcode_completer import install_completer
from vibe_cnc.fonts import mono_families, mono_css
from vibe_cnc.fold_panel import FoldPanel
from vibe_cnc.dro_panel import DroPanel
from vibe_cnc.timeline import Timeline

HERE = os.path.dirname(os.path.abspath(__file__))

class AIWorkerSignals(QObject):
    """Signals for AIWorker (QRunnable can't have signals directly)"""
    # object, not str: a generation hands back the verifier's whole outcome.
    finished = pyqtSignal(bool, object)

class AIWorker(QRunnable):
    def __init__(self, fn, args, callback):
        super().__init__()
        self.fn = fn
        self.args = args
        self.callback = callback
        self.signals = AIWorkerSignals()
        # Explicitly queued: run() executes on a QThreadPool thread, and the
        # callback touches widgets, so it has to be delivered on the thread that
        # owns them. AutoConnection happens to do the right thing here only
        # because this QObject is constructed on the main thread — that is where
        # the signals object gets its affinity from, and it is an accident of
        # the call site rather than something this class guarantees.
        self.signals.finished.connect(callback, Qt.ConnectionType.QueuedConnection)

    @pyqtSlot()
    def run(self):
        try:
            ok, resp = self.fn(*self.args)
        except Exception as e:
            ok, resp = False, f"❌ AI thread error: {type(e).__name__}: {e}"
        self.signals.finished.emit(ok, resp)


from vibe_cnc.dialogs import FindReplaceDialog, MacroEditorDialog, ToolEditorDialog, SettingsDialog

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
        self._ai_busy = False

        # --- Simulation State ---
        self.sim_state = "STOPPED"  # STOPPED, RUNNING, PAUSED
        self.sim_current_line = 0
        self.sim_move = 0  # Moves of the current line already played; a cycle makes many
        self.sim_shown_line = 0  # Last line the run state display was told about
        self.sim_lines = []
        self.sim_timer = QTimer()
        self.sim_timer.timeout.connect(self._sim_step)

        # Playback tempo, from the timeline's speed buttons: 1 is the normal pace.
        self.sim_speed = 1.0

        # --- Settings & Managers ---
        cfg_path = os.path.join(HERE, "config.yaml")
        self.cfg = SettingsManager(cfg_path)
        self.cfg_colors = self.cfg.colors()
        self.ai = AIClient(self.cfg)
        self.linter = LintEngine(self.cfg)
        self.camotics = CamoticsBridge(self.cfg)

        # --- LEFT: Tools/Macros with tabs ---
        self.table = QTableView()
        self.table.setModel(ToolModel())
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        # Column widths: T=5 chars, D=6 chars, Comment=Rest
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)  # T
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)  # D
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)  # NAME
        self.table.setColumnWidth(0, 50)   # T: 5 Zeichen
        self.table.setColumnWidth(1, 60)   # D: 6 Zeichen

        self.macroTable = QTableView()
        self.macroTable.setModel(MacroModel())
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
        self.editor = GCodeEditor(self.cfg_colors)
        self.highlighter = GCodeHighlighter(self.editor.document(), self.cfg_colors)
        self.title_center = TitlePanel("PROGRAM (EDIT) — Vibe CNC", self.editor, self.cfg_colors)
        
        # --- Autocomplete: Install after Editor + Models ---
        self.completer = install_completer(self.editor, self.table.model(), self.macroTable.model())

        # --- Assist: chat ---
        self.chat = QTextEdit(); self.chat.setReadOnly(True)
        self.input = QLineEdit(); self.input.setPlaceholderText("> Write G71 for T2, depth 5.0 ...")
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
        machine = self.cfg.data.get('machine', {})
        chuck_z = machine.get('chuck_z_limit', -5.0)
        chuck_diameter = machine.get('chuck_diameter')
        self.plotter = GCodePlotterWidget(self.cfg_colors, chuck_z=chuck_z,
                                          chuck_diameter=chuck_diameter,
                                          tools=self.table.model().tool_data)
        self.plotter.parser.tools_available = self.table.model().tools_available
        # The position display above the picture, the timeline below it.
        self.dro = DroPanel(self.cfg_colors)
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
        self.vsplit = QSplitter(Qt.Orientation.Vertical)
        self.vsplit.addWidget(bottom)
        self.vsplit.addWidget(self.dock)
        self.vsplit.setStretchFactor(0, 3)
        self.vsplit.setStretchFactor(1, 1)
        self.vsplit.setChildrenCollapsible(False)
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
        # Height of the open panel, so unfolding brings it back as it was.
        self._dock_height = None
        self.vsplit.splitterMoved.connect(self._remember_dock_height)
        self.dock.folded_changed.connect(self._dock_folded)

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

        # "OPEN ▾": the menu lists recent files. Qt also draws an arrow of its
        # own for a button with a menu, which made it a double one; the style
        # sheet hides that one so the label says it once.
        self.btnOpen = QPushButton("OPEN ▾"); self.btnOpen.setObjectName("Softkey")
        self.btnSave = QPushButton("SAVE"); self.btnSave.setObjectName("Softkey")
        self.recent_files_menu = QMenu(self)
        self.btnOpen.setMenu(self.recent_files_menu)
        self._update_recent_files_menu()
        # What it does is send the program to CAMotics, the 3D simulation --
        # not to the simulation panel in this window, which "SIM" suggested.
        self.btnSim = QPushButton("CAMOTICS 3D"); self.btnSim.setObjectName("Softkey")
        self.btnAna = QPushButton("AI ANALYZE"); self.btnAna.setObjectName("Softkey")
        self.btnGen = QPushButton("AI GENERATE"); self.btnGen.setObjectName("Softkey")
        self.btnSettings = QPushButton("SETTINGS"); self.btnSettings.setObjectName("Softkey")

        machine_row = [self.btnCycleStart, self.btnFeedHold, self.btnReset,
                       self.btnOptStop, self.btnSingleBlock, self.lblRunState]
        program_row = [self.btnOpen, self.btnSave, self.btnSim,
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
            self.btnOptStop: "On: the program stops at every M01",
            self.btnSingleBlock: "On: the program runs one block at a time",
            self.lblRunState: "STOP = not running, RUN = running, HOLD = paused",
            self.btnOpen: "Open a program (Ctrl+O), or pick one of the recent ones",
            self.btnSave: "Save the program (Ctrl+S)",
            self.btnSim: "Show the program in CAMotics (3D). If CAMotics cannot start, "
                         "it is copied to the VM share instead. F5 does the same with a lint check first.",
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
        self._apply_styles()
        self.base_pt = self.cfg.data['ui'].get('font_base_pt', 12)
        self._apply_scaling()

        # --- Signals ---
        self.btnOpen.clicked.connect(self.action_open)
        self.btnSave.clicked.connect(self.action_save)
        self.btnAna.clicked.connect(self.action_analyze)
        self.btnGen.clicked.connect(self.action_generate)
        self.btnSim.clicked.connect(self.action_send_to_sim)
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
        self.addAction(QAction(self, shortcut=QKeySequence.StandardKey.Open, triggered=self.action_open))

        # Find/Replace Dialog (created on demand)
        self.find_replace_dialog = None

        # --- Control Shortcuts ---
        self.addAction(QAction(self, shortcut=Qt.Key.Key_Space, triggered=self.action_cycle_start))
        self.addAction(QAction(self, shortcut=Qt.Key.Key_F, triggered=self.action_feed_hold))
        self.addAction(QAction(self, shortcut=Qt.Key.Key_Escape, triggered=self.action_reset))

        # UI state
        self._restore_state()

    # --- Style & Scaling ---
    def _apply_styles(self):
        c = self.cfg_colors
        self.setStyleSheet(f"""
            QWidget {{ background:{c['BG_DARK']}; color:{c['WHITE']}; font-family:{mono_css()}; }}
            QPlainTextEdit, QTextEdit {{ background:{c['BG_BLACK']}; color:{c['WHITE']}; border:1px solid #2A2A2A; }}
            QLineEdit {{ background:{c['BG_BLACK']}; color:{c['WHITE']}; border:1px solid #2A2A2A; padding:6px; }}
            QTableView {{ background:#111; gridline-color:#333; }}
            QHeaderView::section {{ background:#222; color:{c['WHITE']}; border:0; padding:6px; }}
            QTableView::item:selected {{ background: rgba(58,255,122,0.25); color:{c['WHITE']}; }}
            QLabel#PanelTitle {{ background:{c['FANUC_YELLOW']}; color:#000; font-weight:600; padding:6px 10px; }}
            QPushButton#Softkey {{ background:#2A2A2A; color:{c['WHITE']}; border:2px solid #444; border-radius:4px; padding:8px 10px; font-weight:bold; }}
            QPushButton#Softkey:hover {{ background:#333; border-color:#666; }}
            QPushButton#Softkey:pressed {{ background:#3A3A3A; }}
            QPushButton#Softkey::menu-indicator {{ image:none; width:0px; }}
            QPushButton:disabled {{ color:#666; background:#1E1E1E; border-color:#333; }}
            QLabel#RowLabel {{ color:#777; font-weight:bold; padding-right:8px; }}
            QLabel#RunState {{ background:#111; border:2px solid #333; border-radius:4px; font-weight:bold; padding:0px 8px; }}
            QStatusBar {{ background:#1A1A1A; color:{c['CRT_GREEN']}; border-top:1px solid #333; }}
            QPushButton#PanelTab {{ background:{c['FANUC_YELLOW']}; color:#000; font-weight:600; padding:6px 10px; border:0; }}
            QPushButton#PanelTab:checked {{ background:{c['FANUC_YELLOW']}; }}
            QPushButton#PanelTab:!checked {{ background:#E0B300; opacity:0.75; }}

            /* Control Buttons (Fanuc-Style) */
            QPushButton#CycleStart {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #00DD00, stop:1 #009900);
                color: #FFF;
                font-weight: bold;
                border: 2px solid #00FF00;
                border-radius: 4px;
                padding: 8px 10px;
            }}
            QPushButton#CycleStart:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #00FF00, stop:1 #00BB00); }}
            QPushButton#CycleStart:pressed {{ background: #006600; border-color: #00AA00; }}

            QPushButton#FeedHold {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #FF9900, stop:1 #CC6600);
                color: #000;
                font-weight: bold;
                border: 2px solid #FF8800;
                border-radius: 4px;
                padding: 8px 10px;
            }}
            QPushButton#FeedHold:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #FFAA00, stop:1 #DD7700); }}
            QPushButton#FeedHold:pressed {{ background: #AA5500; }}

            QPushButton#ControlReset {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #CC2222, stop:1 #881111);
                color: #FFF;
                font-weight: bold;
                border: 2px solid #FF3333;
                border-radius: 4px;
                padding: 8px 10px;
            }}
            QPushButton#ControlReset:hover {{ background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #EE3333, stop:1 #AA1515); }}
            QPushButton#ControlReset:pressed {{ background: #660C0C; border-color: #CC2222; }}

            QPushButton#ControlToggle {{
                background: #333;
                color: #AAA;
                border: 2px solid #555;
                border-radius: 4px;
                padding: 8px 10px;
                font-weight: bold;
            }}
            QPushButton#ControlToggle:hover {{ background: #444; border-color: #666; }}
            QPushButton#ControlToggle:checked {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 {c['FANUC_YELLOW']}, stop:1 #CC9900);
                color: #000;
                border-color: {c['FANUC_YELLOW']};
            }}
            QPushButton#ControlToggle:checked:hover {{
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #FFDD00, stop:1 #DDAA00);
            }}
        """)

    def _apply_scaling(self):
        w = max(self.width(), 1100)
        scale = max(0.9, min(1.6, w / 1600))
        def set_font(widget, mul=1.0):
            f = QFont()
            f.setFamilies(list(mono_families()))
            f.setStyleHint(QFont.StyleHint.Monospace)
            f.setPointSizeF(self.base_pt * scale * mul)
            widget.setFont(f)
        set_font(self.editor, 0.95)  # Editor: smaller
        set_font(self.chat, 0.9)     # Chat: smaller
        set_font(self.input, 0.9)    # Input: smaller
        set_font(self.chkSnippet, 0.85)
        # The libraries are read at a glance while the machine runs, so they get
        # the full base size rather than the 0.9 the code panes use.
        set_font(self.table, 1.0)
        set_font(self.macroTable, 1.0)
        # Every key of the operator panel in one size, so the two rows line up.
        # (The control buttons used to be left at Qt's own default, a third
        # larger than the rest, and the softkeys at 0.9 -- neither matched.)
        for b in self._panel_buttons:
            set_font(b, 0.95); b.setMinimumHeight(int(38 * scale))
        set_font(self.lblRunState, 0.95); self.lblRunState.setMinimumHeight(int(38 * scale))
        for l in self.findChildren(QLabel, "RowLabel"):
            set_font(l, 0.85)
        for l in self.findChildren(QLabel, "PanelTitle"):
            f = l.font(); f.setPointSizeF(self.base_pt * scale * 0.95); f.setBold(True); l.setFont(f)
        # Tabs (TOOLS/MACROS/ASSIST): normal size
        for tab in self.dock.tabs + [self.dock.toggle]:
            set_font(tab, 1.0)
        if self.dock.is_folded():
            self.dock.set_folded(True)  # the tab row's height follows the font
        self.dro.apply_scale(self.base_pt * scale)
        self.editor.setViewportMargins(self.editor.lineNumberAreaWidth(), 0, 0, 0)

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

    def _on_ai_task_finished(self, ok: bool, resp: str, handler):
        try:
            handler(ok, resp)
        finally:
            self._set_ai_busy(False)

    def _remember_dock_height(self, _pos=None, _index=None):
        if not self.dock.is_folded():
            self._dock_height = self.vsplit.sizes()[1]

    def _dock_folded(self, folded: bool):
        """Gives the panel its height back when it opens again."""
        if folded:
            return
        sizes = self.vsplit.sizes()
        total = sum(sizes)
        height = self._dock_height or max(total // 4, 160)
        self.vsplit.setSizes([max(total - height, 0), height])

    def _show_assist(self):
        """An answer to something the operator asked for opens the assist."""
        self.dock.show_page(self.ASSIST_PAGE)

    def on_macro_double_click(self, index):
        """Double click on Macro → Insert in Editor"""
        if not index.isValid():
            return
        row = index.row()
        nr_idx = self.macroTable.model().index(row, 0)
        try:
            nr = int(self.macroTable.model().data(nr_idx, Qt.ItemDataRole.DisplayRole))
        except Exception:
            return

        # get call_type from DB (M98 or G65)
        try:
            macro = self.macroTable.model().get_macro(nr)
            call_type = (macro or {}).get('call_type', 'M98').upper()
        except Exception:
            call_type = 'M98'

        # Insert in Editor
        text = f"{call_type} P{nr}"
        cursor = self.editor.textCursor()
        cursor.insertText(text)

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
        dialog = MacroEditorDialog(self.macroTable.model(), macro_nr=nr, parent=self)
        dialog.exec()

    def on_new_tool_clicked(self):
        """'+ NEW TOOL' Button - Open dialog for new tool"""
        dialog = ToolEditorDialog(self.table.model(), tool_num=None, parent=self)
        dialog.exec()

    def on_new_macro_clicked(self):
        """'+ NEW MACRO' Button - Open dialog for new macro"""
        dialog = MacroEditorDialog(self.macroTable.model(), macro_nr=None, parent=self)
        dialog.exec()

    def _append_user_message(self, text: str):
        """Shows user message in chat (with separator and blue style)"""
        self._show_assist()
        self.chat.append("<hr style='border:1px solid #444; margin:8px 0;'>")
        self.chat.append(f"<div style='background:#1A2530; padding:8px; border-left:3px solid {self.cfg_colors['CYAN']}; margin:4px 0;'>"
                        f"<span style='color:{self.cfg_colors['CYAN']}; font-weight:bold;'>👤 You:</span> {text}</div>")

    def _append_assistant_message(self, role: str, text: str, is_error: bool = False):
        """Shows assistant message in chat (with green/yellow style)"""
        self._show_assist()
        color = self.cfg_colors['FANUC_YELLOW'] if is_error else self.cfg_colors['CRT_GREEN']
        icon = "⚠️" if is_error else "🤖"
        self.chat.append(f"<div style='background:#1A1A1A; padding:8px; border-left:3px solid {color}; margin:4px 0;'>"
                        f"<span style='color:{color}; font-weight:bold;'>{icon} {role}:</span><br>{text}</div>")

    def _append_system_message(self, text: str):
        """Shows system message in chat (CNC/Simulation, neutral gray)"""
        self.chat.append(f"<div style='background:#0A0A0A; padding:6px; border-left:2px solid #555; margin:2px 0;'>"
                        f"<span style='color:#888; font-size:0.9em;'>CNC:</span> <span style='color:#AAA;'>{text}</span></div>")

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
                                     snippet=snippet, specs=load_specs())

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
        self._append_assistant_message(who, self._answer_html(shown.answer))
        self._append_assistant_message("Lint", self._verdict_html(outcome),
                                       is_error=not outcome.lint_clean)
        self.status.showMessage(f"{'✅' if outcome.lint_clean else '⚠️'} Code generated — "
                                f"{self._verdict(outcome)}", 8000)

    @staticmethod
    def _verdict(outcome) -> str:
        if outcome.best is None:
            blocks = outcome.draft.blocks
            return ("not checked: the answer has no code block" if blocks == 0 else
                    f"not checked: the answer has {blocks} code blocks, not one")
        if outcome.lint_clean and outcome.snippet:
            return ("Lint clean as a piece of a program – header, spindle start, retract "
                    "and program end not checked")
        if outcome.lint_clean:
            return "Lint clean – no known faults"
        left = len(blocking(outcome.best.findings))
        return "1 finding remains" if left == 1 else f"{left} findings remain"

    def _verdict_html(self, outcome) -> str:
        """Status line, what the loop did, the findings left, the diff from the draft."""
        parts = [f"<b>{html.escape(self._verdict(outcome))}</b>"]
        done = []
        if outcome.corrections:
            done.append(f"{outcome.corrections} correction(s) asked for")
        if outcome.rejections:
            done.append(f"{outcome.rejections} rejected for dropping a cycle, tool or M-code "
                        "of the draft")
        if outcome.stop == verifier.REPEATED:
            done.append("stopped: a correction came back with the findings of an earlier one")
        elif outcome.stop == verifier.OUT_OF_ROUNDS:
            done.append(f"stopped after {verifier.MAX_CORRECTIONS} corrections")
        elif outcome.stop == verifier.NO_CODE and outcome.best is not None:
            done.append("stopped: a correction had no single code block")
        elif outcome.stop == verifier.FAILED:
            done.append(f"stopped: {outcome.error}")    # the client's messages are HTML already
        if done:
            parts.append("; ".join(done))
        if outcome.best is not None and outcome.best.findings:
            parts.append(self._findings_html(outcome.best.findings))
        diff = verifier.change(outcome)
        if diff:
            parts.append("<b>Changed from the draft:</b>" + self._diff_html(diff))
        parts.append("Not in the editor: read it, then put it there yourself.")
        return "<br>".join(parts)

    def _code_html(self, code: str) -> str:
        return (f"<pre style='color:{self.cfg_colors['CRT_GREEN']}; background:#0A0A0A; "
                f"padding:4px;'>{html.escape(code)}</pre>")

    def _diff_html(self, diff: str) -> str:
        colours = {"+": self.cfg_colors['CRT_GREEN'], "-": "#FF5555", "@": self.cfg_colors['CYAN']}
        rows = []
        for line in diff.splitlines():
            colour = None if line.startswith(("+++", "---")) else colours.get(line[:1])
            text = html.escape(line)
            rows.append(f"<span style='color:{colour}'>{text}</span>" if colour else text)
        return "<pre style='background:#0A0A0A; padding:4px;'>" + "\n".join(rows) + "</pre>"

    def _answer_html(self, answer: str) -> str:
        """A model's answer for the chat: each code block as code, escaped; the
        text between kept as HTML with its line breaks, as the chat has always
        shown answers -- the client's own notes ("cut off at ...") are HTML."""
        pieces = verifier.FENCE.split(answer)
        out = []
        for index, piece in enumerate(pieces):
            if index % 2:
                out.append(self._code_html(piece.strip("\n")))
            elif piece.strip():
                text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", piece.strip("\n"))
                out.append(text.replace("\n", "<br>"))
        return "".join(out)

    def _on_tools_changed(self):
        """Rebuild the toolpath even when only the active tool's geometry changed."""
        if self.sim_state != "STOPPED":
            self._sim_stop()
        model = self.table.model()
        self.plotter.parser.tools_available = model.tools_available
        self.plotter.set_tools(model.tool_data)

    def _on_editor_changed(self):
        """A new program invalidates both the running and the held cursor."""
        code = self.editor.toPlainText()
        if self.sim_state != "STOPPED" and code != self.plotter.pending_code:
            self._sim_stop()
        self.plotter.pending_code = code
        self.plotter.update_plot()

    def _on_cursor_changed(self):
        """Cursor position in editor → Highlight in plot"""
        cursor = self.editor.textCursor()
        line_num = cursor.blockNumber() + 1  # QTextEdit counts from 0
        self.plotter.highlight_line(line_num)

    def _on_plot_clicked(self, line_num: int):
        """Click in plot → Jump to line in editor"""
        cursor = self.editor.textCursor()
        # Go to line (line_num is 1-based)
        block = self.editor.document().findBlockByLineNumber(line_num - 1)
        if block.isValid():
            cursor.setPosition(block.position())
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
        """OPTIONAL STOP Toggle → M01 active/inactive"""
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

    # State word and colour for the run-state display, by simulation state.
    RUN_STATES = {"STOPPED": ("STOP", "#888888"),
                  "RUNNING": ("RUN", "#4AFF4A"),
                  "PAUSED": ("HOLD", "#FF9900")}

    def _update_run_state(self):
        """Shows STOP / RUN / HOLD, and the line it is at while the program is not stopped"""
        word, colour = self.RUN_STATES[self.sim_state]
        text = f"● {word}"
        if self.sim_state != "STOPPED" and self.sim_shown_line:
            text += f"  line {self.sim_shown_line}"
        self.lblRunState.setText(text)
        self.lblRunState.setStyleSheet(f"color:{colour};")

    # --- Simulation Engine ---
    def _sim_start(self):
        """Starts or resumes the simulation"""
        if self.sim_state == "STOPPED":
            # A start can beat the editor's delayed redraw.
            code = self.editor.toPlainText()
            self.plotter.set_gcode(code)
            self.sim_lines = [line.strip() for line in code.split('\n')]
            self.sim_current_line = 0
            self.sim_move = 0
            self.sim_state = "RUNNING"
            self.dro.clear()

            # Live-Drawing: Start at line 0 (nothing drawn)
            self.plotter.set_live_max_line(0)
            self.timeline.set_progress(0)

            self.sim_timer.start(self._sim_interval())

            self.status.showMessage("Simulation running", 0)
            self._append_system_message("Simulation started")

            # Show yellow marker
            self.editor.set_sim_line(1)
            self.sim_shown_line = 0
            self._update_run_state()

        elif self.sim_state == "PAUSED":
            # Resume simulation
            self.sim_state = "RUNNING"
            self.sim_timer.start(self._sim_interval())
            self.status.showMessage("Simulation resumed", 0)
            self._append_system_message("Simulation resumed")
            self._update_run_state()

    # A cycle plays back quicker than a line: a roughing cycle is dozens of
    # moves and should not take a minute. A very long one shows several moves
    # per tick rather than one -- it never takes more than CYCLE_MAX_TICKS
    # ticks, however many passes it cuts.
    CYCLE_MOVE_MS = 80
    CYCLE_MAX_TICKS = 80
    # Each step glides for this share of its tick: the tool travels along the
    # move and arrives just before the next one starts.
    GLIDE_SHARE = 0.9

    def _sim_interval(self) -> int:
        """Milliseconds per G-Code line: 200, or 500 in SINGLE BLOCK, at 1x speed."""
        return int((500 if self.btnSingleBlock.isChecked() else 200) / self.sim_speed)

    def _cycle_interval(self) -> int:
        """Milliseconds per move of a cycle, at the timeline's speed."""
        return int(self.CYCLE_MOVE_MS / self.sim_speed)

    def _sim_step(self):
        """Executes one simulation step: one G-Code line, or one move of a cycle"""
        if self.sim_state != "RUNNING":
            return

        # The blocks between P and Q of a roughing cycle only describe the
        # contour. The cycle has already cut it, and the control carries on
        # after Q rather than running them as moves of their own.
        skipped = self.plotter.skipped_lines()
        while self.sim_current_line + 1 in skipped:
            self.sim_current_line += 1

        # Check if simulation is finished
        if self.sim_current_line >= len(self.sim_lines):
            self._sim_stop()
            self._append_system_message("End of input")
            return

        # Get current line
        line = self.sim_lines[self.sim_current_line]
        line_num = self.sim_current_line + 1  # 1-based
        self.sim_shown_line = line_num
        self._update_run_state()

        # Highlight line in editor + set yellow marker
        self.editor.set_sim_line(line_num)
        self.plotter.highlight_line(line_num)
        block = self.editor.document().findBlockByLineNumber(self.sim_current_line)
        if block.isValid():
            cursor = self.editor.textCursor()
            cursor.setPosition(block.position())
            self.editor.setTextCursor(cursor)
            self.editor.centerCursor()

        # Update status
        self.status.showMessage(f"SIM line {line_num}: {line[:30]}{'...' if len(line) > 30 else ''}", 0)

        # Live-Drawing: Draw only up to current line. A cycle is one block that
        # makes dozens of moves; one move per tick shows the passes being cut
        # instead of all of them appearing at once. SINGLE BLOCK keeps it a block.
        moves = self.plotter.steps_in_line(line_num)
        if moves > 1 and not self.btnSingleBlock.isChecked():
            stride = -(-moves // self.CYCLE_MAX_TICKS)  # ceiling division
            self.sim_move = min(self.sim_move + stride, moves)
            tick = self._cycle_interval() if self.sim_move < moves else self._sim_interval()
            self.plotter.set_live_step(line_num, self.sim_move,
                                       glide_ms=int(tick * self.GLIDE_SHARE))
            self._show_block(line_num)
            if self.sim_move < moves:
                self.sim_timer.setInterval(self._cycle_interval())
                return  # still on this line; the next tick plays the next move
        else:
            self.plotter.set_live_max_line(
                line_num, glide_ms=int(self._sim_interval() * self.GLIDE_SHARE))
            self._show_block(line_num)
        self.sim_move = 0
        self.sim_timer.setInterval(self._sim_interval())

        self.sim_current_line += 1
        stop = self.plotter.parser.stops.get(line_num)
        if stop and stop.kind == "end":
            self._sim_stop()
            self._append_system_message(f"Program finished ({stop.code})")
            return

        if stop and (stop.kind == "pause" or self.btnOptStop.isChecked()):
            self._sim_pause()
            label = "OPTIONAL STOP" if stop.kind == "optional" else "PROGRAM STOP"
            message = f"{stop.code} - {label} (line {line_num})"
            self._append_system_message(message)
            self.status.showMessage(message, 0)
            return

        # SINGLE BLOCK: Pause after one line
        if self.btnSingleBlock.isChecked():
            self._sim_pause()

    def _sim_pause(self):
        """Pauses the simulation"""
        if self.sim_state == "RUNNING":
            self.sim_state = "PAUSED"
            self.sim_timer.stop()
            self.status.showMessage("Simulation paused", 0)
            self._update_run_state()

    def _sim_stop(self):
        """Stops the simulation completely"""
        self.sim_state = "STOPPED"
        self.sim_timer.stop()
        self.sim_current_line = 0
        self.sim_move = 0
        self.sim_lines = []
        self.status.showMessage("Simulation stopped", 3000)
        self.sim_shown_line = 0
        self._update_run_state()

        # Remove yellow marker
        self.editor.clear_sim_line()

        # Clear the position display and the playhead
        self.dro.clear()
        self.timeline.clear_progress()

        # Reset live drawing (show all lines)
        self.plotter.clear_live_max_line()

    def _modal_at(self, line_num: int):
        """The parser's modal state after a line, or the nearest one before it."""
        modal = self.plotter.parser.modal
        for line in range(line_num, 0, -1):
            if line in modal:
                return modal[line]
        return None

    def _show_block(self, line_num: int):
        """Tells the position display which block runs: its modal state, its tool, its text."""
        modal = self._modal_at(line_num)
        tool = self.plotter.parser.tool_items.get((modal or {}).get('tool') or 0)
        self.dro.set_state(modal, tool)
        text = self.sim_lines[line_num - 1] if 0 < line_num <= len(self.sim_lines) else ''
        self.dro.set_block(text)

    def _on_tool_moved(self, x: float, z: float, made: int, gliding: float, move: str):
        """The simulation moved the tool: the display and the playhead follow."""
        if self.sim_state == "STOPPED":
            return
        self.dro.set_position(x, z, move)
        self.timeline.set_progress(made, gliding)

    def _on_program_parsed(self):
        """A program was drawn: the timeline gets its moves, each as long as it plays."""
        moves = self.plotter.parser.toolpath.moves
        if not moves:
            self.timeline.set_moves([], [])
            return
        share = self.CYCLE_MOVE_MS / 200.0
        weights = [share if self.plotter.steps_in_line(move.line) > 1 else 1.0
                   for move in moves]
        self.timeline.set_moves(weights, self.plotter.move_colours())

    def _set_sim_speed(self, speed: float):
        self.sim_speed = speed
        if self.sim_state == "RUNNING":
            self.sim_timer.setInterval(self._sim_interval())
        self.status.showMessage(f"Playback at {speed:g}x", 2000)

    def _sim_seek(self, made: int):
        """Jumps the playback to the point where `made` moves have been made.

        From a stopped simulation it starts one, held at that point; a running
        one carries on from there.
        """
        if self.sim_state == "STOPPED":
            code = self.editor.toPlainText()
            self.plotter.set_gcode(code)
            if not self.plotter.toolpath.moves:
                return
            self.sim_lines = [line.strip() for line in code.split('\n')]
            self.sim_state = "PAUSED"
            self.sim_timer.stop()
            self._append_system_message("Simulation held at the timeline position")
        line, step = self.plotter.playback.position(made)
        if line == 0:
            self.sim_current_line, self.sim_move = 0, 0
            self.plotter.set_live_max_line(0)
            self.dro.clear()
            self.timeline.set_progress(0)
        else:
            if step < self.plotter.steps_in_line(line):
                # Part way through a cycle: the next tick plays its next move.
                self.sim_current_line, self.sim_move = line - 1, step
                self.plotter.set_live_step(line, step)
            else:
                self.sim_current_line, self.sim_move = line, 0
                self.plotter.set_live_max_line(line)
            self._show_block(line)
        self.sim_shown_line = line
        self.editor.set_sim_line(line or 1)
        self.plotter.highlight_line(line or 1)
        self._update_run_state()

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
        self._update_recent_files_menu()

    def _update_recent_files_menu(self):
        """Update the Recent Files dropdown menu"""
        self.recent_files_menu.clear()

        open_action = self.recent_files_menu.addAction("Open File...")
        open_action.triggered.connect(self._open_file_dialog)

        recent = self._get_recent_files()

        if recent:
            self.recent_files_menu.addSeparator()
            self.recent_files_menu.addSection("Recently Opened:")

            for filepath in recent:
                # Check if file still exists
                if not os.path.exists(filepath):
                    continue

                filename = os.path.basename(filepath)
                action = self.recent_files_menu.addAction(filename)
                # Lambda with default argument to capture filepath
                action.triggered.connect(lambda checked=False, p=filepath: self._open_recent_file(p))

    def _open_file_dialog(self):
        """Open normal file dialog"""
        path, _ = QFileDialog.getOpenFileName(self, "Open Program", "", "G-Code (*.nc *.txt *.tap *.gcode);;All Files (*)")
        if path:
            self._load_file(path)

    def _open_recent_file(self, filepath):
        """Open a file from the Recent Files list"""
        if not os.path.exists(filepath):
            QMessageBox.warning(self, "File Not Found", f"File no longer exists:\n{filepath}")
            # Remove from Recent Files
            recent = self._get_recent_files()
            if filepath in recent:
                recent.remove(filepath)
                self.settings.setValue("recent_files", recent)
                self._update_recent_files_menu()
            return

        self._load_file(filepath)

    def _load_file(self, path):
        """Load file into editor"""
        try:
            with open(path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
        except OSError as e:
            msg = e.strerror if getattr(e, "strerror", None) else str(e)
            QMessageBox.warning(self, "Open Failed", f"{path}\n\n{msg}")
            self.status.showMessage("❌ Open failed", 5000)
            return

        self.editor.setPlainText(content)
        self.current_file = path
        title = f"PROGRAM (EDIT) — {os.path.basename(path)} — Vibe CNC"
        self.title_center.header.setText(title)
        self.editor.clear_error_lines()
        self.status.showMessage(f"Loaded: {os.path.basename(path)}", 3000)

        # Add to Recent Files
        self._add_to_recent_files(path)

    # --- File Ops ---
    def action_open(self):
        """Called by shortcut - open dialog"""
        self._open_file_dialog()

    def action_save(self):
        target_path = self.current_file
        if not target_path:
            target_path, _ = QFileDialog.getSaveFileName(self, "Save Program", "YOUR_PART.nc", "G-Code (*.nc *.txt *.tap *.gcode)")
            if not target_path:
                return

        try:
            with open(target_path, "w", encoding="utf-8") as f:
                f.write(self.editor.toPlainText())
        except OSError as e:
            msg = e.strerror if getattr(e, "strerror", None) else str(e)
            QMessageBox.warning(self, "Save Failed", f"{target_path}\n\n{msg}")
            self.status.showMessage("❌ Save failed", 5000)
            return

        self.current_file = target_path
        title = f"PROGRAM (EDIT) — {os.path.basename(target_path)} — Vibe CNC"
        self.title_center.header.setText(title)
        self.status.showMessage(f"Saved: {os.path.basename(target_path)}", 3000)

        # Add to Recent Files
        self._add_to_recent_files(target_path)

    # --- Quick Sim (F5) ---
    def _mark_findings(self, findings):
        """Marks the lines of ERROR and WARNING findings in the editor. A hint
        (INFO) is no fault and leaves its line alone."""
        lines = [f.line for f in blocking(findings)]
        if lines:
            self.editor.set_error_lines(lines)
        else:
            self.editor.clear_error_lines()

    def _findings_html(self, findings) -> str:
        """The findings for the chat, each with its severity in its own colour."""
        colours = {"ERROR": "#FF5555", "WARNING": self.cfg_colors['FANUC_YELLOW'],
                   "INFO": self.cfg_colors['CYAN']}
        rows = [f"<span style='color:{colours.get(f.severity, self.cfg_colors['CRT_GREEN'])}'>"
                f"• Line {f.line}: {f.severity}</span> — {html.escape(f.message)}"
                + (f" <i>Fix: {html.escape(f.hint)}</i>" if f.hint else "")
                for f in findings]
        return f"<b>{len(findings)} finding(s):</b><br>" + "<br>".join(rows)

    def quick_sim(self):
        """F5: Quick Sim with CAMotics (Hot-Reload)"""
        code = self.editor.toPlainText()
        
        # Auto-Lint before Sim
        findings = self.linter.run_all(code, parsed=self.plotter.parser)
        if findings:
            # Show error markers
            self._mark_findings(findings)

            # Ask only about an ERROR -- an alarm or a crash. Warnings and
            # notes are marked in the editor; the simulation is where they get
            # looked at. It asked from three findings on, whatever they were:
            # one or two errors went to CAMotics without a word, three notes
            # stopped it.
            stop = errors(findings)
            if stop:
                reply = QMessageBox.question(
                    self,
                    "Lint Errors",
                    f"{summary(findings)} found:\n\n" +
                    "\n".join([f"• Line {f.line}: {f.message}" for f in stop[:5]]) +
                    ("\n..." if len(stop) > 5 else "") +
                    "\n\nSimulate anyway?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
                )
                if reply != QMessageBox.StandardButton.Yes:
                    self.status.showMessage(f"❌ Sim cancelled: {summary(findings)}", 5000)
                    return
        else:
            self.editor.clear_error_lines()
        
        # Start CAMotics
        self.status.showMessage("⚙️ Starting CAMotics...", 2000)
        ok, msg = self.camotics.quick_sim(code)
        
        if ok:
            self.status.showMessage(f"✅ {msg}", 5000)
        else:
            self.status.showMessage(f"❌ {msg}", 5000)
            QMessageBox.warning(self, "CAMotics Error", msg)

    # --- Save + VM Copy (Ctrl+Shift+S) ---
    def save_and_vm(self):
        """Ctrl+Shift+S: Saves and copies to VM share"""
        code = self.editor.toPlainText()
        
        # Lint-Check
        findings = self.linter.run_all(code, parsed=self.plotter.parser)
        if findings:
            self._mark_findings(findings)
            self.status.showMessage(f"⚠️ {summary(findings)} — copied to VM anyway", 5000)
        else:
            self.editor.clear_error_lines()
        
        # Determine filename
        if self.current_file:
            filename = os.path.basename(self.current_file)
        else:
            filename = "live_test.nc"
        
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
        code = self.editor.toPlainText()
        findings = self.linter.run_all(code, parsed=self.plotter.parser)

        if findings:
            self._mark_findings(findings)
            self.status.showMessage(f"⚠️ Lint: {summary(findings)}", 5000)
            self._append_assistant_message("Lint", self._findings_html(findings), is_error=True)
        else:
            self.editor.clear_error_lines()
            self.status.showMessage("✅ Lint: OK", 3000)
            self._append_assistant_message("Lint", "✅ No issues found")

    # --- Lint & AI ---
    def action_analyze(self):
        """AI: ANALYZE Button + Enter in Input"""
        # What is typed in the assist box is no part of an analysis -- the
        # program and the policies are. It used to be echoed into the chat and
        # cleared, so pressing Enter on "Write G71 ..." lost the text and
        # showed it as if it had been sent. It stays where it is, for AI
        # GENERATE.
        code = self.editor.toPlainText()
        findings = self.linter.run_all(code, parsed=self.plotter.parser)
        
        if findings:
            self._mark_findings(findings)
            self._append_assistant_message("Lint", self._findings_html(findings), is_error=True)
        else:
            self.editor.clear_error_lines()
            self._append_assistant_message("Lint", "✅ No issues found")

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
                self._append_assistant_message("VibeCNC", html.escape(cut_note(shown)),
                                               is_error=True)
        # The same function builds the prompt for evals/review_eval.py, so
        # what the eval measures is what this button sends.
        prompt = build_analysis_prompt(snippet,
                                       read_policies(os.path.join(HERE, "policies.md")),
                                       self.table.model().payload, load_specs(), total)
        # ask() picks the backend, as for a generation. Choosing it here sent
        # every mode but "claude" to Ollama, "anthropic" included.
        role = "Claude" if backend_of(self.cfg.data['ai']) == 'claude' else "LLM"
        self._start_ai_task("⚙️ AI analysis running...", self.ai.ask, (prompt, self.ai.review_prompt()), lambda ok, resp, role=role: self._handle_analyze_response(ok, resp, role))

    def action_generate(self):
        """KI: GEN-CODE Button"""
        user = self.input.text().strip()
        if not user:
            user = "Generate G71 roughing cycle for T1, DOC 0.4, f0.25."

        # Show user input and clear
        self._append_user_message(user)
        self.input.clear()

        if self.cfg.data['ai'].get('offline', False):
            offline_msg = "Offline — Gen‑Stub: G00/G01 block suggested.<br><pre style='color:#6CFF6C;'>G00 X36. Z2.\nG01 Z0. F0.25\nG01 X-5.\nG00 X200.\n</pre>"
            self._append_assistant_message("VibeCNC", offline_msg, is_error=True)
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

    # --- Simulation Bridge (Legacy) ---
    def action_send_to_sim(self):
        """SEND 2 SIM Button (with File Dialog)"""
        # Save temp file and launch CAMotics OR copy to VM share
        tmp_dir = os.path.join(HERE, "_tmp")
        try:
            os.makedirs(tmp_dir, exist_ok=True)
        except OSError as e:
            msg = e.strerror if getattr(e, "strerror", None) else str(e)
            QMessageBox.warning(self, "SIM Export Failed", f"Could not create temp directory:\n\n{msg}")
            self.status.showMessage("❌ SIM export failed", 5000)
            return
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        path = os.path.join(tmp_dir, f"sim_{ts}.nc")
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.editor.toPlainText())
        except OSError as e:
            msg = e.strerror if getattr(e, "strerror", None) else str(e)
            QMessageBox.warning(self, "SIM Export Failed", f"Could not write file:\n{path}\n\n{msg}")
            self.status.showMessage("❌ SIM export failed", 5000)
            return
        
        ok, msg = self.camotics.launch(path)
        if not ok:
            # try share copy
            ok2, msg2 = self.camotics.copy_to_share(path)
            if ok2:
                self._append_system_message(f"✅ File copied to VM share: {msg2}")
                self.status.showMessage(f"✅ VM-Copy: {os.path.basename(msg2)}", 5000)
            else:
                self._append_assistant_message("VibeCNC", f"{msg} — Share failed: {msg2}", is_error=True)
                self.status.showMessage("❌ Sim Error", 5000)
        else:
            self._append_system_message(f"✅ CAMotics started ({msg})")
            self.status.showMessage("✅ CAMotics started", 5000)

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
        dlg = ToolEditorDialog(self.table.model(), tool_num, self)
        dlg.exec()
    
    def on_tool_double_click(self, index):
        """Double click: Insert tool code + S + F into editor"""
        if not index.isValid():
            return
        
        row = index.row()
        tool_row = self.table.model().rows[row]
        tool_num = tool_row[0]
        
        # Get tool details
        tool_model = self.table.model()
        tool_code = tool_model.get_tool_code(tool_num)
        S, F = tool_model.get_tool_speed_feed(tool_num)
        
        # Insert into editor at cursor position
        cursor = self.editor.textCursor()
        code = f"{tool_code} S{S} F{F}"
        cursor.insertText(code)
        
        # Update status
        tool_name = tool_model.get_tool_info(tool_num).get("name", "")
        self.status.showMessage(f"Tool T{tool_num:02d}01 loaded: {tool_name}", 3000)

    # --- Persistence ---
    def closeEvent(self, e: QCloseEvent):
        self._save_state()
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
        if self._dock_height:
            self.settings.setValue("layout2/dock_height", self._dock_height)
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
        if dh > 0: self._dock_height = dh
        page = self.settings.value("layout2/dock_page", 0, type=int)
        if 0 <= page < len(self.dock.tabs): self.dock.show_page(page)
        if self.settings.value("layout2/dock_folded", False, type=bool):
            self.dock.set_folded(True)
        bp = self.settings.value("base_pt")
        if bp is not None: self.base_pt = int(bp)
        opt = self.settings.value("opt_stop", False, type=bool)
        if opt: self.btnOptStop.setChecked(True)
        sb = self.settings.value("single_block", False, type=bool)
        if sb: self.btnSingleBlock.setChecked(True)

def main() -> int:
    # High-DPI Support for Windows 11
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "1"
    os.environ["QT_AUTO_SCREEN_SCALE_FACTOR"] = "1"
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(sys.argv)
    win = Main()
    win.show()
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

