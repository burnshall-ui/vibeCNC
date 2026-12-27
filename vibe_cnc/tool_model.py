# tool_model.py — Qt table model over the tool library.
#
# The data itself lives in tool_data, which needs no GUI stack. This module only
# adapts it to QAbstractTableModel.
from PyQt6.QtCore import QAbstractTableModel, Qt, QVariant

from .controls import load_control
from .tool_data import (  # noqa: F401 - load_tools_json is re-exported on purpose
    load_tools_json,
    parse_tool_number,
    save_tools_json,
    tool_rows,
    tools_by_number,
)


class ToolModel(QAbstractTableModel):
    def __init__(self, *, control=None):
        super().__init__()
        self.control = control or load_control()
        self.tool_format = self.control.tool_format
        self.HEADERS = [self.tool_format.address, "D", "NAME", "OFFSET"]
        self.reload()

    def reload(self):
        """Re-reads tools.json and tells attached views to start over.

        Rows and details are built from the same payload. They used to come from
        two different files — the rows from tools.db, the details from
        tools.json — and only the JSON was ever written, so an edit showed up in
        the detail pane and nowhere else.

        beginResetModel rather than layoutChanged: adding or deleting a tool
        changes the row count, which layoutChanged does not cover.
        """
        self.beginResetModel()
        try:
            payload = load_tools_json(strict=True)
            self.tools_available = True
        except (OSError, ValueError):
            payload = {"tool_table": []}
            self.tools_available = False
        self.payload = payload
        self.rows = tool_rows(payload)
        self.tool_data = tools_by_number(payload)
        self.endResetModel()

    def get_tool_info(self, tool_num: int) -> dict:
        """Get detailed information about a specific tool"""
        return self.tool_data.get(tool_num, {})

    def get_tool_code(self, tool_num: int) -> str | None:
        if tool_num not in self.tool_data:
            return None
        return self.tool_format.word(tool_num, self.tool_data[tool_num])

    def rowCount(self, parent=None): return len(self.rows)
    def columnCount(self, parent=None): return len(self.HEADERS)

    def headerData(self, sec, orient, role):
        if role == Qt.ItemDataRole.DisplayRole and orient == Qt.Orientation.Horizontal:
            return self.HEADERS[sec]

    def data(self, index, role):
        if not index.isValid(): return QVariant()
        r, c = index.row(), index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if c == 3:
                offset = self.tool_format.offset(self.get_tool_info(self.rows[r][0]))
                return self.tool_format.offset_text(offset) if offset is not None else "?"
            return str(self.rows[r][c])
        return QVariant()
