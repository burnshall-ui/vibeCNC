"""Playback behaviour without Qt, timers or rendering."""
import unittest

from vibe_cnc.ir import ToolChange, Toolpath
from vibe_cnc.playback import PlaybackIndex, ToolChangeIndex


class ToolChangeIndexTests(unittest.TestCase):
    def test_empty_program_has_no_active_tool(self):
        self.assertEqual(ToolChangeIndex(Toolpath()).at(10), 0)

    def test_change_is_effective_on_its_line_in_either_seek_direction(self):
        path = Toolpath(tool_changes=(ToolChange(12, 1, (0., 0.)),
                                      ToolChange(3, 5, (0., 0.))))
        tools = PlaybackIndex(path).tools
        self.assertEqual([tools.at(line) for line in (1, 3, 11, 12, 25, 4, 0)],
                         [0, 5, 5, 1, 1, 5, 0])
