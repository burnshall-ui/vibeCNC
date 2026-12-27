"""Tool library without a GUI stack (VC-06, VC-17).

This file runs on a bare interpreter. That it imports at all is the VC-17 test:
load_tools_json used to live in tool_model, which imports PyQt6, so every
GUI-free caller silently fell back to an empty tool table.
"""
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from tests.old_paths import paths_of
from vibe_cnc import tool_data
from vibe_cnc.gcode_parser import GCodeParser

PAYLOAD = {
    "units": "metric",
    "tool_table": [
        {"t": 7, "name": "Groove ORing"},
        {"t": 1, "name": "CNMG Außen", "insert_radius_mm": 0.8},
        {"t": 5, "name": "Bohrer 8.2", "d_mm": 8.2},
        {"t": "abc", "name": "unparsable"},
        {"t": None, "name": "missing"},
    ],
}


class ToolFormatTests(unittest.TestCase):
    def test_inserted_words_round_trip_through_the_selected_parser(self):
        from vibe_cnc.controls import load_control
        control = load_control()
        parser = control.new_parser(-5, None, tools={})
        for station, record, expected in (
                (1, {}, "T0101"), (5, {"offset": "00"}, "T0500"),
                (5, {"offset": 12}, "T0512"), (999, {"offset": 99}, "T99999")):
            with self.subTest(word=expected):
                word = control.tool_format.word(station, record)
                self.assertEqual(word, expected)
                changes = parser.analyze("N10" + word + "\nT0000").toolpath.tool_changes
                self.assertEqual([change.tool for change in changes], [station, 0])

    def test_invalid_library_values_cannot_select_another_station(self):
        from vibe_cnc.controls import load_control
        fmt = load_control().tool_format
        for station in (0, -1, 1000, True, 5.9):
            self.assertIsNone(fmt.word(station, {}))
        for offset in (-1, 100, None, "001", "1.5", True):
            self.assertIsNone(fmt.word(5, {"offset": offset}))
        self.assertIsNone(tool_data.parse_tool_number(5.9))
        self.assertIsNone(tool_data.parse_tool_number(True))
        self.assertEqual(tool_data.parse_tool_number("05"), 5)


class ToolRowTests(unittest.TestCase):
    def test_rows_are_ordered_by_tool_number(self):
        self.assertEqual([r[0] for r in tool_data.tool_rows(PAYLOAD)], [1, 5, 7])

    def test_rows_and_details_cover_the_same_tools(self):
        # The drift this fixes: rows came from tools.db ordered by t, details
        # from tools.json in file order, so row N and detail N disagreed.
        rows = tool_data.tool_rows(PAYLOAD)
        details = tool_data.tools_by_number(PAYLOAD)

        self.assertEqual([r[0] for r in rows], sorted(details))

    def test_missing_diameter_renders_as_a_dash(self):
        rows = {r[0]: r[1] for r in tool_data.tool_rows(PAYLOAD)}

        self.assertEqual(rows[1], "-")
        self.assertEqual(rows[5], 8.2)

    def test_unparsable_tool_numbers_are_dropped(self):
        self.assertEqual(sorted(tool_data.tools_by_number(PAYLOAD)), [1, 5, 7])

    def test_string_tool_numbers_are_accepted(self):
        payload = {"tool_table": [{"t": "7", "name": "valid"}]}

        self.assertEqual(sorted(tool_data.tools_by_number(payload)), [7])

    def test_unreadable_file_yields_an_empty_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            broken = os.path.join(tmp, "tools.json")
            with open(broken, "w", encoding="utf-8") as handle:
                handle.write("{invalid-json")

            with patch.object(tool_data, "TOOLS_JSON", broken):
                self.assertEqual(tool_data.load_tools_json(), {"tool_table": []})

    def test_missing_file_yields_an_empty_table(self):
        with patch.object(tool_data, "TOOLS_JSON", "/nonexistent/tools.json"):
            self.assertEqual(tool_data.load_tools_json(), {"tool_table": []})


class ToolRoundTripTests(unittest.TestCase):
    def test_saved_library_reads_back_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tools", "tools.json")

            with patch.object(tool_data, "TOOLS_JSON", path):
                tool_data.save_tools_json(PAYLOAD)
                self.assertEqual(tool_data.load_tools_json(), PAYLOAD)

    def test_saved_library_stays_readable_utf8_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tools.json")

            with patch.object(tool_data, "TOOLS_JSON", path):
                tool_data.save_tools_json({"tool_table": [{"t": 1, "name": "Außen"}]})

            with open(path, "r", encoding="utf-8") as handle:
                self.assertIn("Außen", handle.read())   # not escaped to ß etc.
            with open(path, "r", encoding="utf-8") as handle:
                json.load(handle)


class NoseDirectionTests(unittest.TestCase):
    """VC-08: the tip number, and what it means as a vector."""

    def test_the_two_everyday_tips_point_where_the_tool_sits(self):
        # 2 is the right-hand OD tool: its centre is outboard of the turned
        # diameter (+X) and behind the face it is cutting (+Z). 3 is the boring
        # bar, cutting the other side of the material, so its centre is inboard.
        self.assertEqual(tool_data.nose_offset(2, 0.8), (0.8, 0.8))
        self.assertEqual(tool_data.nose_offset(3, 0.8), (-0.8, 0.8))

    def test_a_tip_on_an_axis_offsets_in_one_direction_only(self):
        self.assertEqual(tool_data.nose_offset(5, 0.4), (0.4, 0.0))
        self.assertEqual(tool_data.nose_offset(8, 0.4), (0.0, -0.4))

    def test_zero_and_nine_put_the_nose_point_on_the_centre(self):
        for direction in (0, 9):
            self.assertEqual(tool_data.nose_offset(direction, 0.8), (0.0, 0.0))

    def test_opposite_tips_cancel(self):
        for pair in ((1, 3), (2, 4), (5, 7), (6, 8)):
            with self.subTest(pair=pair):
                first = tool_data.nose_offset(pair[0], 0.8)
                second = tool_data.nose_offset(pair[1], 0.8)

                self.assertEqual((first[0] + second[0], first[1] + second[1]), (0.0, 0.0))

    def test_anything_unusable_reads_as_tip_zero(self):
        for record in ({}, {"nose_direction": None}, {"nose_direction": 12},
                       {"nose_direction": -1}, {"nose_direction": "drei"}):
            with self.subTest(record=record):
                self.assertEqual(tool_data.nose_direction_of(record), 0)

    def test_a_tip_number_written_as_a_string_still_counts(self):
        self.assertEqual(tool_data.nose_direction_of({"nose_direction": "3"}), 3)


class ParserReadsToolDataWithoutQtTests(unittest.TestCase):
    """VC-17: the nose radius has to arrive even with no GUI stack installed."""

    def test_nose_radius_is_picked_up_from_the_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tools.json")
            with patch.object(tool_data, "TOOLS_JSON", path):
                tool_data.save_tools_json(PAYLOAD)
                parser = GCodeParser(chuck_z=-100.0)
                paths = paths_of(parser, "T0101\nG42\nG01 X20. Z-5. F0.2")

        self.assertAlmostEqual(parser.tnr, 0.8)
        self.assertEqual(len(paths["comp_cut"]), 1)

    def test_the_tip_number_arrives_with_it(self):
        payload = {"tool_table": [{"t": 1, "name": "CNMG Außen",
                                   "insert_radius_mm": 0.8, "nose_direction": 3}]}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tools.json")
            with patch.object(tool_data, "TOOLS_JSON", path):
                tool_data.save_tools_json(payload)
                parser = GCodeParser(chuck_z=-100.0)
                paths_of(parser, "T0101\nG42\nG01 X20. Z-5. F0.2")

        self.assertEqual(parser.nose_direction, 3)

    def test_a_tool_without_the_field_leaves_the_parser_at_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tools.json")
            with patch.object(tool_data, "TOOLS_JSON", path):
                tool_data.save_tools_json(PAYLOAD)
                parser = GCodeParser(chuck_z=-100.0)
                paths_of(parser, "T0101\nG42\nG01 X20. Z-5. F0.2")

        self.assertEqual(parser.nose_direction, 0)
