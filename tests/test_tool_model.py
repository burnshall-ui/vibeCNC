"""Qt table model over the tool library (VC-06).

The split brain this covers: rows came from tools/tools.db via SQLite while the
detail pane came from tools/tools.json, and only the JSON was ever written. An
edit appeared in the details and nowhere else, and the two files had already
drifted apart in the repository.
"""
import os
import tempfile
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication, QMessageBox

from vibe_cnc import tool_data, tool_model

PAYLOAD = {
    "tool_table": [
        {"t": 7, "name": "Groove ORing"},
        {"t": 1, "name": "CNMG Außen", "insert_radius_mm": 0.8},
        {"t": 5, "name": "Bohrer 8.2", "d_mm": 8.2},
        {"t": "abc", "name": "unparsable"},
    ]
}


class ToolModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "tools.json")
        self._patch = patch.object(tool_data, "TOOLS_JSON", self.path)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        tool_data.save_tools_json(PAYLOAD)

    def test_rows_and_details_come_from_the_same_file(self):
        model = tool_model.ToolModel()

        self.assertEqual([row[0] for row in model.rows], sorted(model.tool_data))

    def test_rows_are_ordered_by_tool_number(self):
        model = tool_model.ToolModel()

        self.assertEqual([row[0] for row in model.rows], [1, 5, 7])

    def test_unparsable_tool_numbers_never_reach_the_table(self):
        model = tool_model.ToolModel()

        self.assertEqual(model.rowCount(), 3)

    def test_reload_picks_up_a_tool_added_on_disk(self):
        model = tool_model.ToolModel()
        self.assertEqual(model.rowCount(), 3)

        payload = tool_data.load_tools_json()
        payload["tool_table"].append({"t": 3, "name": "Neues Werkzeug",
                                      "insert_radius_mm": 0.4})
        tool_data.save_tools_json(payload)
        model.reload()

        self.assertEqual([row[0] for row in model.rows], [1, 3, 5, 7])
        self.assertEqual(model.get_tool_info(3)["name"], "Neues Werkzeug")

    def test_reload_picks_up_a_deleted_tool(self):
        model = tool_model.ToolModel()

        payload = tool_data.load_tools_json()
        payload["tool_table"] = [t for t in payload["tool_table"] if t.get("t") != 5]
        tool_data.save_tools_json(payload)
        model.reload()

        self.assertEqual([row[0] for row in model.rows], [1, 7])
        self.assertEqual(model.get_tool_info(5), {})

    def test_reload_resets_the_model_rather_than_relayouting(self):
        # A changed row count is not something layoutChanged covers; views keep
        # their old row count and read past the end.
        model = tool_model.ToolModel()
        resets = []
        model.modelReset.connect(lambda: resets.append(True))

        model.reload()

        self.assertEqual(len(resets), 1)

    def test_round_trip_through_the_model_keeps_the_content(self):
        model = tool_model.ToolModel()
        before = model.get_tool_info(1)

        tool_data.save_tools_json(tool_data.load_tools_json())
        model.reload()

        self.assertEqual(model.get_tool_info(1), before)

    def test_tool_code_is_built_from_the_number(self):
        model = tool_model.ToolModel()

        self.assertEqual(model.get_tool_code(model.rows[0][0]), "T0101")


class ToolEditorIntegrationTests(unittest.TestCase):
    """VC-06 acceptance: an edit must reach the table without a restart."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._patch = patch.object(tool_data, "TOOLS_JSON",
                                   os.path.join(self._tmp.name, "tools.json"))
        self._patch.start()
        self.addCleanup(self._patch.stop)
        tool_data.save_tools_json(PAYLOAD)
        self.model = tool_model.ToolModel()

    def _dialog(self, tool_num=None):
        from vibe_cnc.dialogs.tool_editor import ToolEditorDialog
        dialog = ToolEditorDialog(self.model, tool_num)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_a_library_that_cannot_be_read_is_never_written_over(self):
        # One missing comma, and saving a new tool left it the only one.
        path = tool_data.TOOLS_JSON
        existing, new = self._dialog(1), self._dialog()
        new.t_input.setValue(77)
        new.name_input.setText("NEW")
        for broken in ('{"tool_table": [{"a": 1 "b": 2}]}', '{"tool_table": {}}', "[]", ""):
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(broken)
            with self.subTest(broken=broken), \
                    patch("vibe_cnc.dialogs.tool_editor.QMessageBox.critical") as told, \
                    patch("vibe_cnc.dialogs.tool_editor.QMessageBox.question") as asked:
                asked.return_value = QMessageBox.StandardButton.Yes
                new.save_tool()
                existing.save_tool()
                existing.delete_tool()
                self.assertEqual(told.call_count, 3)
                self.assertIn("nothing was saved", told.call_args.args[2])
                with open(path, encoding="utf-8") as handle:
                    self.assertEqual(handle.read(), broken)
        os.remove(path)         # nothing to lose: the first tool starts a library
        new.save_tool()
        self.assertEqual(len(tool_data.load_tools_json()["tool_table"]), 1)

    def test_offset_round_trips_independently_of_the_station(self):
        tool_data.save_tools_json({"tool_table": [{"t": "05", "name": "Drill"}]})
        self.model.reload()
        dialog = self._dialog(tool_num=5)
        self.assertEqual(dialog.offset_input.value(), 1)
        dialog.offset_input.setValue(12)
        dialog.save_tool()
        self.assertEqual(self.model.rowCount(), 1)
        self.assertEqual(self.model.get_tool_code(5), "T0512")
        self.assertEqual(self.model.index(0, 3).data(), "12")
        self.assertEqual(self._dialog(5).offset_input.value(), 12)

    def test_the_smallest_bore_survives_an_edit(self):
        tool_data.save_tools_json({"tool_table": [
            {"t": 9, "name": "Bar", "type": "boring", "holder": "A12M-SCLCR06", "min_bore_mm": 16.0}]})
        self.model.reload()
        dialog = self._dialog(9)
        self.assertEqual(dialog.min_bore_input.value(), 16.0)
        dialog.name_input.setText("Boring bar")
        dialog.save_tool()
        self.assertEqual(self.model.get_tool_info(9)["min_bore_mm"], 16.0)
        dialog = self._dialog(9)
        dialog.min_bore_input.setValue(0)
        dialog.save_tool()
        self.assertNotIn("min_bore_mm", self.model.get_tool_info(9))

    def test_out_of_range_station_must_be_corrected_before_saving(self):
        record = {"t": 1000, "name": "Drill"}
        tool_data.save_tools_json({"tool_table": [record]})
        self.model.reload()
        self.assertIsNone(self.model.get_tool_code(1000))
        self.assertIsNone(self.model.get_tool_code(999))
        dialog = self._dialog(1000)
        with patch("vibe_cnc.dialogs.tool_editor.QMessageBox.warning") as warned:
            dialog.save_tool()
        warned.assert_called_once()
        self.assertEqual(tool_data.load_tools_json()["tool_table"], [record])
        dialog.t_input.setValue(8)
        dialog.save_tool()
        self.assertEqual(self.model.get_tool_code(8), "T0801")

    def test_profile_format_reaches_dialog_completion_and_parser(self):
        from dataclasses import replace
        from vibe_cnc.controls import load_control
        from vibe_cnc.gcode_completer import GCodeCompleter
        base = load_control()

        class TestParser(base.parser_type):
            tool_format = replace(base.tool_format, offset_digits=1, station_max=20,
                                  default_offset=3, address="H")

        control = replace(base, profile=replace(base.profile, parser_type=TestParser))
        self.model = tool_model.ToolModel(control=control)
        dialog = self._dialog()
        self.assertEqual(dialog.t_input.maximum(), 20)
        self.assertEqual(dialog.offset_input.maximum(), 9)
        self.assertEqual(dialog.offset_input.value(), 3)
        dialog.name_input.setText("Drill")
        dialog.t_input.setValue(8)
        dialog.save_tool()
        self.assertEqual(self.model.get_tool_code(8), "H083")
        self.assertEqual(self.model.index(3, 3).data(), "3")
        completer = GCodeCompleter(tool_model=self.model)
        self.assertEqual(completer.get_context_suggestions("H08")[0], ["H083"])
        analysis = control.new_parser(-5, None, tools={}).analyze("H083")
        self.assertEqual(analysis.toolpath.tool_changes[0].tool, 8)

    def test_bad_offset_is_not_silently_replaced(self):
        tool_data.save_tools_json({"tool_table": [{"t": 5, "name": "Drill", "offset": 100}]})
        self.model.reload()
        self.assertIsNone(self.model.get_tool_code(5))
        self.assertEqual(self.model.index(0, 3).data(), "?")
        dialog = self._dialog(tool_num=5)
        with patch("vibe_cnc.dialogs.tool_editor.QMessageBox.warning") as warned:
            dialog.save_tool()
        warned.assert_called_once()
        dialog.offset_input.setValue(0)
        dialog.save_tool()
        self.assertEqual(self.model.get_tool_code(5), "T0500")

    def test_new_tool_shows_up_in_the_table_immediately(self):
        dialog = self._dialog()
        dialog.t_input.setValue(3)
        dialog.name_input.setText("Neues Werkzeug")
        dialog.insert_radius_input.setValue(0.4)

        dialog.save_tool()

        self.assertEqual([row[0] for row in self.model.rows], [1, 3, 5, 7])
        self.assertEqual(self.model.rowCount(), 4)
        self.assertEqual(self.model.get_tool_info(3)["insert_radius_mm"], 0.4)

    def test_edited_tool_shows_up_in_the_table_immediately(self):
        dialog = self._dialog(tool_num=1)
        dialog.name_input.setText("Umbenannt")

        dialog.save_tool()

        names = {row[0]: row[2] for row in self.model.rows}
        self.assertEqual(names[1], "Umbenannt")
        self.assertEqual(self.model.get_tool_info(1)["name"], "Umbenannt")

    def test_the_table_survives_a_deletion(self):
        payload = tool_data.load_tools_json()
        payload["tool_table"] = [x for x in payload["tool_table"] if x.get("t") != 5]
        tool_data.save_tools_json(payload)

        self.model.reload()

        self.assertEqual([row[0] for row in self.model.rows], [1, 7])

    def test_a_taken_tool_number_is_refused_not_overwritten(self):
        # The check that was meant to do this sat behind an unreachable branch,
        # so a "new" tool with an existing number replaced the old record and
        # took its insert radius with it.
        before = self.model.get_tool_info(1)
        dialog = self._dialog()
        dialog.t_input.setValue(1)
        dialog.name_input.setText("VERSEHENTLICH")

        with patch("vibe_cnc.dialogs.tool_editor.QMessageBox.warning") as warned:
            dialog.save_tool()

        self.assertTrue(warned.called)
        self.assertEqual(self.model.get_tool_info(1), before)
        self.assertEqual(self.model.rowCount(), 3)

    def test_renumbering_onto_a_free_number_still_works(self):
        dialog = self._dialog(tool_num=5)
        dialog.t_input.setValue(6)
        dialog.name_input.setText("Bohrer 8.2")

        dialog.save_tool()

        self.assertEqual([row[0] for row in self.model.rows], [1, 6, 7])
        self.assertEqual(self.model.get_tool_info(5), {})


class ToolEditorNoseDirectionTests(unittest.TestCase):
    """VC-08 acceptance: the tip number is editable and stays unset until set."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._patch = patch.object(tool_data, "TOOLS_JSON",
                                   os.path.join(self._tmp.name, "tools.json"))
        self._patch.start()
        self.addCleanup(self._patch.stop)
        tool_data.save_tools_json(PAYLOAD)
        self.model = tool_model.ToolModel()

    def _dialog(self, tool_num=None):
        from vibe_cnc.dialogs.tool_editor import ToolEditorDialog
        dialog = ToolEditorDialog(self.model, tool_num)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_the_field_offers_every_tip_number(self):
        dialog = self._dialog()

        offered = [dialog.nose_dir_combo.itemData(i)
                   for i in range(dialog.nose_dir_combo.count())]
        self.assertEqual(offered, [None] + list(range(10)))

    def test_limits_a_record_does_not_have_are_not_made_up(self):
        # The program check compares with them, so 150 m/min out of nowhere
        # would be reported as the tool's.
        payload = tool_data.load_tools_json()
        payload["tool_table"][1].pop("limits", None)
        payload["tool_table"][0]["limits"] = {"vc_max": 90, "ap_max": 1.5, "f_max": 0.12}
        tool_data.save_tools_json(payload)
        self.model.reload()
        for row, wanted in ((1, (None, None, None)), (0, (90.0, 1.5, 0.12))):
            number = payload["tool_table"][row]["t"]
            dialog = self._dialog(tool_num=number)
            self.assertEqual(dialog.ap_max_input.text() == "(not checked)", row == 1)
            dialog.save_tool()
            record = self.model.get_tool_info(number)
            self.assertEqual(tuple(tool_data.cutting_limit(record, name)
                                   for name in ("vc_max", "ap_max", "f_max")), wanted)

    def test_a_chosen_tip_number_is_written_to_the_library(self):
        dialog = self._dialog(tool_num=1)
        dialog.nose_dir_combo.setCurrentIndex(dialog.nose_dir_combo.findData(2))

        dialog.save_tool()

        self.assertEqual(self.model.get_tool_info(1)["nose_direction"], 2)

    def test_leaving_it_unset_writes_no_field_at_all(self):
        # Not the same as writing 0: an absent field is what the lint engine
        # asks about, and guessing one for the operator would silence it.
        dialog = self._dialog(tool_num=1)
        dialog.name_input.setText("CNMG Außen")

        dialog.save_tool()

        self.assertNotIn("nose_direction", self.model.get_tool_info(1))

    def test_an_existing_tip_number_comes_back_into_the_field(self):
        payload = tool_data.load_tools_json()
        payload["tool_table"][1]["nose_direction"] = 2
        tool_data.save_tools_json(payload)
        self.model.reload()

        dialog = self._dialog(tool_num=1)

        self.assertEqual(dialog.nose_dir_combo.currentData(), 2)

    def test_an_unusable_stored_value_shows_as_unset(self):
        payload = tool_data.load_tools_json()
        payload["tool_table"][1]["nose_direction"] = 12
        tool_data.save_tools_json(payload)
        self.model.reload()

        dialog = self._dialog(tool_num=1)

        self.assertIsNone(dialog.nose_dir_combo.currentData())


class ToolEditorWidthTests(unittest.TestCase):
    """A grooving blade's width goes through the editor. The dialog builds
    the record from its fields, so a field it did not show was lost on Save."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._patch = patch.object(tool_data, "TOOLS_JSON",
                                   os.path.join(self._tmp.name, "tools.json"))
        self._patch.start()
        self.addCleanup(self._patch.stop)
        payload = {"tool_table": [{"t": 7, "name": "Groove ORing", "type": "groove",
                                   "width_mm": 3.0},
                                  {"t": 1, "name": "CNMG Außen", "insert_radius_mm": 0.8}]}
        tool_data.save_tools_json(payload)
        self.model = tool_model.ToolModel()

    def _dialog(self, tool_num):
        from vibe_cnc.dialogs.tool_editor import ToolEditorDialog
        dialog = ToolEditorDialog(self.model, tool_num)
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_a_stored_width_comes_back_and_is_saved_again(self):
        dialog = self._dialog(7)
        self.assertEqual(dialog.width_input.value(), 3.0)

        dialog.save_tool()

        self.assertEqual(self.model.get_tool_info(7)["width_mm"], 3.0)

    def test_a_width_is_written_and_none_writes_no_field(self):
        dialog = self._dialog(1)
        dialog.save_tool()
        self.assertNotIn("width_mm", self.model.get_tool_info(1))

        dialog = self._dialog(1)
        dialog.width_input.setValue(4.0)
        dialog.save_tool()
        self.assertEqual(self.model.get_tool_info(1)["width_mm"], 4.0)
