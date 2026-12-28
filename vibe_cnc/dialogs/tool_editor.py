"""Tool Editor Dialog"""

import os
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel,
    QLineEdit, QPushButton, QSpinBox, QComboBox, QMessageBox, QDoubleSpinBox
)

from vibe_cnc.tool_data import (
    cutting_limit,
    NOSE_DIRECTION_LABELS,
    parse_tool_number,
    save_tools_json,
    tools_json_to_edit,
)

# Get the base directory (parent of vibe_cnc/dialogs)
HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


TOOLS_UNREADABLE = ("tools/tools.json cannot be read, so nothing was saved. Saving now would "
                    "replace the whole library.\n\nRepair the file first:\n{}")


class ToolEditorDialog(QDialog):
    """Dialog for editing/creating Tools"""

    def __init__(self, tool_model, tool_num=None, parent=None):
        super().__init__(parent)
        self.tool_model = tool_model
        self.tool_format = fmt = tool_model.tool_format
        self.tool_num = tool_num
        self.is_new = (tool_num is None)

        self.setWindowTitle("Edit Tool" if not self.is_new else "New Tool")
        self.setModal(True)
        self.resize(500, 600)

        layout = QVBoxLayout(self)

        # --- Form Fields ---
        form = QFormLayout()

        self.t_input = QSpinBox()
        self.t_input.setRange(1, fmt.station_max)
        form.addRow(f"Tool Number ({fmt.address}):", self.t_input)

        self.offset_input = QSpinBox()
        self.offset_input.setRange(0, fmt.offset_max)
        self.offset_input.setValue(fmt.default_offset)
        self.offset_input.setToolTip("Check the offset against the control.")
        self.offset_range = f"{fmt.offset_text(0)}–{fmt.offset_text(fmt.offset_max)}"
        form.addRow(f"Offset number ({self.offset_range}):", self.offset_input)

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("e.g. CNMG1204P-S External")
        form.addRow("Name:", self.name_input)

        self.type_combo = QComboBox()
        self.type_combo.addItems([
            "turn_rough", "turn_finish", "groove", "drill",
            "thread_ext", "thread_int", "thread_form", "boring", "parting", "other"
        ])
        form.addRow("Type:", self.type_combo)

        self.d_mm_input = QDoubleSpinBox()
        self.d_mm_input.setRange(0, 999)
        self.d_mm_input.setDecimals(2)
        self.d_mm_input.setSuffix(" mm")
        self.d_mm_input.setSpecialValueText("(empty)")
        form.addRow("Diameter (d):", self.d_mm_input)

        # What a grooving or parting blade cuts; the simulation takes the
        # corner towards the chuck as the programmed point.
        self.width_input = QDoubleSpinBox()
        self.width_input.setRange(0, 99)
        self.width_input.setDecimals(2)
        self.width_input.setSuffix(" mm")
        self.width_input.setSpecialValueText("(empty)")
        form.addRow("Width (groove):", self.width_input)

        self.insert_radius_input = QDoubleSpinBox()
        self.insert_radius_input.setRange(0, 99)
        self.insert_radius_input.setDecimals(2)
        self.insert_radius_input.setSuffix(" mm")
        self.insert_radius_input.setSpecialValueText("(empty)")
        form.addRow("Insert Radius:", self.insert_radius_input)

        # Where the imaginary tool nose sits relative to the centre of the
        # nose radius. "Not set" stays a choice of its own: the tip number
        # moves the compensated path, so picking one for the operator would be
        # worse than the lint hint that asks them to.
        self.nose_dir_combo = QComboBox()
        self.nose_dir_combo.addItem("(not set)", None)
        for number in sorted(NOSE_DIRECTION_LABELS):
            self.nose_dir_combo.addItem(NOSE_DIRECTION_LABELS[number], number)
        form.addRow("Nose Direction:", self.nose_dir_combo)

        # The linter compares it with the bore a boring tool is sent into.
        self.min_bore_input = QDoubleSpinBox()
        self.min_bore_input.setRange(0, 999)
        self.min_bore_input.setDecimals(2)
        self.min_bore_input.setSuffix(" mm")
        self.min_bore_input.setSpecialValueText("(empty)")
        form.addRow("Min. bore (internal):", self.min_bore_input)

        self.holder_input = QLineEdit()
        self.holder_input.setPlaceholderText("e.g. PCLNR2525")
        form.addRow("Holder:", self.holder_input)

        layout.addLayout(form)

        # --- Limits Section ---
        layout.addWidget(QLabel("<b>Machining Limits</b> (the program check compares with them):"))
        limits_form = QFormLayout()

        self.vc_max_input = QDoubleSpinBox()
        self.vc_max_input.setRange(0, 9999)
        self.vc_max_input.setDecimals(0)
        self.vc_max_input.setSuffix(" m/min")
        self.vc_max_input.setValue(150)
        limits_form.addRow("Vc max:", self.vc_max_input)

        self.ap_max_input = QDoubleSpinBox()
        self.ap_max_input.setRange(0, 99)
        self.ap_max_input.setDecimals(2)
        self.ap_max_input.setSuffix(" mm")
        self.ap_max_input.setValue(2.0)
        self.ap_max_input.setToolTip("Depth of cut measured in diameter: 2 mm are 1 mm per side.\n"
                                     "Not used for drills, blades and threads.")
        limits_form.addRow("Ap max (in diameter):", self.ap_max_input)

        self.f_max_input = QDoubleSpinBox()
        self.f_max_input.setRange(0, 9.99)
        self.f_max_input.setDecimals(3)
        self.f_max_input.setSuffix(" mm/rev")
        self.f_max_input.setValue(0.25)
        self.f_max_input.setToolTip("For a threading tool or a tap, the largest lead.")
        limits_form.addRow("F max (Feed):", self.f_max_input)
        for limit in (self.vc_max_input, self.ap_max_input, self.f_max_input):
            limit.setSpecialValueText("(not checked)")

        layout.addLayout(limits_form)

        # --- Buttons ---
        btn_row = QHBoxLayout()
        self.btn_save = QPushButton("Save")
        self.btn_delete = QPushButton("Delete")
        self.btn_cancel = QPushButton("Cancel")

        self.btn_save.setObjectName("Softkey")
        self.btn_delete.setObjectName("Softkey")
        self.btn_cancel.setObjectName("Softkey")

        if self.is_new:
            self.btn_delete.hide()

        btn_row.addWidget(self.btn_save)
        btn_row.addWidget(self.btn_delete)
        btn_row.addStretch()
        btn_row.addWidget(self.btn_cancel)
        layout.addLayout(btn_row)

        # --- Signals ---
        self.btn_save.clicked.connect(self.save_tool)
        self.btn_delete.clicked.connect(self.delete_tool)
        self.btn_cancel.clicked.connect(self.reject)

        if not self.is_new:
            self._load_tool()

    def _load_tool(self):
        tool_data = self.tool_model.get_tool_info(self.tool_num)
        if not tool_data:
            QMessageBox.warning(self, "Error", f"Tool {self.tool_num} not found.")
            self.reject()
            return

        if 1 <= self.tool_num <= self.tool_format.station_max:
            self.t_input.setValue(self.tool_num)
        else:
            # Do not let QSpinBox silently clamp a library record to another station.
            self.t_input.setMinimum(0)
            self.t_input.setSpecialValueText("Check station")
            self.t_input.setValue(0)
        offset = self.tool_format.offset(tool_data)
        if offset is None:
            self.offset_input.setMinimum(-1)
            self.offset_input.setSpecialValueText("Check offset")
        self.offset_input.setValue(offset if offset is not None else -1)
        self.name_input.setText(tool_data.get('name', ''))

        tool_type = tool_data.get('type', 'other')
        index = self.type_combo.findText(tool_type)
        if index >= 0:
            self.type_combo.setCurrentIndex(index)

        self.d_mm_input.setValue(tool_data.get('d_mm', 0))
        self.width_input.setValue(tool_data.get('width_mm', 0))
        self.insert_radius_input.setValue(tool_data.get('insert_radius_mm', 0))
        self.min_bore_input.setValue(tool_data.get('min_bore_mm', 0))
        self.holder_input.setText(tool_data.get('holder', ''))

        # findData returns -1 for a missing or out-of-range tip number, and
        # index 0 is "(not set)" -- so both land on the same honest answer.
        nose = tool_data.get('nose_direction')
        self.nose_dir_combo.setCurrentIndex(max(self.nose_dir_combo.findData(nose), 0))

        # A limit the record does not have is not made up: the check would use it.
        for name, field in (("vc_max", self.vc_max_input), ("ap_max", self.ap_max_input),
                            ("f_max", self.f_max_input)):
            field.setValue(cutting_limit(tool_data, name) or 0.0)

    def save_tool(self):
        t = self.t_input.value()
        name = self.name_input.text().strip()

        if not name:
            QMessageBox.warning(self, "Validation", "Name must not be empty.")
            return

        if not 1 <= t <= self.tool_format.station_max:
            QMessageBox.warning(self, "Validation", f"Choose a station from 1 to {self.tool_format.station_max}.")
            return

        if self.offset_input.value() < 0:
            QMessageBox.warning(self, "Validation", f"Choose an offset in {self.offset_range}.")
            return

        # Build tool dict
        tool_data = {
            "t": t,
            "offset": self.offset_input.value(),
            "name": name,
            "type": self.type_combo.currentText(),
            "limits": {
                "vc_max": self.vc_max_input.value(),
                "ap_max": self.ap_max_input.value(),
                "f_max": self.f_max_input.value()
            }
        }

        # Optional fields
        if self.d_mm_input.value() > 0:
            tool_data["d_mm"] = self.d_mm_input.value()
        if self.width_input.value() > 0:
            tool_data["width_mm"] = self.width_input.value()
        if self.insert_radius_input.value() > 0:
            tool_data["insert_radius_mm"] = self.insert_radius_input.value()
        if self.min_bore_input.value() > 0:
            tool_data["min_bore_mm"] = self.min_bore_input.value()
        if self.holder_input.text().strip():
            tool_data["holder"] = self.holder_input.text().strip()
        if self.nose_dir_combo.currentData() is not None:
            tool_data["nose_direction"] = self.nose_dir_combo.currentData()

        # Load JSON
        try:
            j = tools_json_to_edit()

            tool_table = j.get("tool_table", [])

            # A number that is already taken must never be written over. The
            # old record would vanish silently, and with it the insert radius
            # that nose compensation depends on. self.tool_num is None for a
            # new tool, so this covers both creating and renumbering.
            if t != self.tool_num and any(parse_tool_number(item.get("t")) == t for item in tool_table):
                QMessageBox.warning(self, "Error", f"Tool number {t} already exists.")
                return

            for i, item in enumerate(tool_table):
                if not self.is_new and parse_tool_number(item.get("t")) == self.tool_num:
                    tool_table[i] = tool_data
                    break
            else:
                tool_table.append(tool_data)

            j["tool_table"] = tool_table

            save_tools_json(j)
            self.tool_model.reload()

            self.accept()

        except ValueError as e:
            QMessageBox.critical(self, "Error", TOOLS_UNREADABLE.format(e))
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Save failed:\n{e}")

    def delete_tool(self):
        if self.is_new:
            return

        reply = QMessageBox.question(
            self, "Confirm Delete",
            f"Really delete Tool {self.tool_num}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )

        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            j = tools_json_to_edit()

            tool_table = j.get("tool_table", [])
            tool_table = [item for item in tool_table
                          if parse_tool_number(item.get("t")) != self.tool_num]
            j["tool_table"] = tool_table

            save_tools_json(j)
            self.tool_model.reload()

            self.accept()

        except ValueError as e:
            QMessageBox.critical(self, "Error", TOOLS_UNREADABLE.format(e))
        except Exception as e:
            QMessageBox.critical(self, "Error", f"Delete failed:\n{e}")
