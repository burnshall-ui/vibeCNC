# findings_panel.py — what the linter says of the program, under the editor.
#
# The findings used to appear in the chat, and only when asked for. Here they
# stand below the program they are about: one line that is always in view and
# says how many there are, and the list, where a click goes to the line.
from html import escape

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QAbstractItemView, QHeaderView, QTableWidget, QTableWidgetItem

from .diagnostics import ERROR, INFO, WARNING, summary
from .fold_panel import FoldPanel

OUTDATED = "#888888"


class FindingsPanel(FoldPanel):
    """The state of the program check, over the list of its findings."""

    chosen = pyqtSignal(object)     # the Diagnostic clicked on

    fold_text, unfold_text = "▼ HIDE LIST", "▲ SHOW LIST"
    fold_tip = "Fold the list away; the program gets the room"
    unfold_tip = "Show what the check found"

    def __init__(self, colors: dict, parent=None):
        super().__init__(parent)
        self.colours = {ERROR: "#FF5555", WARNING: colors['FANUC_YELLOW'], INFO: colors['CYAN']}
        self._clean = colors['CRT_GREEN']
        self._colour = OUTDATED
        self._text_colour = colors['WHITE']
        self.findings = []

        self.list = QTableWidget(0, 2)
        self.list.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.list.setShowGrid(False)
        self.list.setWordWrap(True)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.list.horizontalHeader().hide()
        self.list.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.list.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.list.verticalHeader().hide()
        self.list.verticalHeader().setMinimumSectionSize(1)     # as high as the text
        self.list.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.list.setMinimumHeight(40)
        self.list.setCursor(Qt.CursorShape.PointingHandCursor)
        self.list.cellClicked.connect(self._choose)
        self.list.cellActivated.connect(self._choose)

        self.add_page("", self.list)
        self.state = self.tabs[0]
        self.state.setObjectName("CheckState")
        self.show_page(0)
        self.show_findings(None)

    def show_findings(self, findings):
        """The result of a check. None: there is no program to check."""
        if findings is None:
            text, self._colour = "no program", OUTDATED
        else:
            text = summary(findings)
            self._colour = next((self.colours[severity] for severity in (ERROR, WARNING, INFO)
                                 if any(f.severity == severity for f in findings)), self._clean)
        self.state.setText(f"● CHECK: {text}")
        self.state.setToolTip("The program is checked while you type. The check knows many "
                              "faults, not all of them.")
        self.set_outdated(False)

        found = list(findings or ())
        if found == self.findings:
            return      # the selection and the scroll position stay
        self.findings = found
        position = self.list.verticalScrollBar().value()
        self.list.setRowCount(len(found))
        for row, finding in enumerate(found):
            where = QTableWidgetItem(f"● {finding.line}")
            where.setForeground(QColor(self.colours[finding.severity]))
            where.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            message = QTableWidgetItem(finding.message)
            message.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
            message.setForeground(QColor(self._text_colour))
            fix = f"<br><i>Fix: {escape(finding.hint)}</i>" if finding.hint else ""
            for column, item in enumerate((where, message)):
                item.setToolTip(f"<b>Line {finding.line}: {finding.severity}</b><br>"
                                f"{escape(finding.message)}{fix}")
                self.list.setItem(row, column, item)
        self.list.clearSelection()
        self.list.verticalScrollBar().setValue(position)

    def set_outdated(self, outdated: bool = True):
        """Grey while the program has changed and the check has not caught up."""
        self.state.setStyleSheet(f"color:{OUTDATED if outdated else self._colour};")

    def _choose(self, row, _column):
        if 0 <= row < len(self.findings):
            self.chosen.emit(self.findings[row])
