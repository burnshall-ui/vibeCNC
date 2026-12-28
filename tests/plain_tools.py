"""The shop's tool table without its cutting limits.

The limits are the operator's to change. A program that is clean for every
other rule must not fail a test because a tool may cut less today.
"""
from unittest import mock

from vibe_cnc import tool_data


def _load():
    # Read every time: a test may put a table of its own in place of the file.
    tools, available = tool_data.load_parser_tools()
    return {number: {key: value for key, value in tool.items() if key != "limits"}
            for number, tool in tools.items()}, available


def without_limits():
    """A patch for the parsers that read the table themselves."""
    return mock.patch("vibe_cnc.gcode_parser.load_parser_tools", side_effect=_load)
