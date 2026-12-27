"""FANUC completion contexts and suggestions, independent of the Qt popup."""

import re

from .fanuc_blocks import read_blocks
from .gcode_text import COMMENT_SPANS


class FanucCompletion:
    AXES = {
        "X": "X axis (diameter)", "Z": "Z axis (length)",
        "U": "U axis (incremental X)", "W": "W axis (incremental Z)",
        "I": "I axis (arc center X)", "K": "K axis (arc center Z)", "R": "R radius",
    }
    # Two-block G71 takes U for depth, so there is no D hint.
    PARAMS = {
        "F": "Feed rate", "S": "Spindle speed", "P": "Parameter P",
        "Q": "Parameter Q", "N": "Sequence number",
    }

    def __init__(self, specs, tool_format, macros):
        self.macros = macros
        dialect = specs.dialect
        self.tools = tool_format
        self.codes = dict(dialect.g_codes)
        for code, text in dialect.m_codes.items():
            if code in dialect.machine_specific:
                text += " — machine-specific, see the machine's manual"
            self.codes[code] = text

    @staticmethod
    def prefix(text):
        """Return the current word, including in compact blocks like N10G0."""
        match = re.search(r'[A-Za-z][+-]?[\d.]*$', text)
        return match.group().upper() if match else ""

    def suggest(self, text, tools=(), macros=()):
        """Return (word, description) pairs from the current library snapshots."""
        for comment in COMMENT_SPANS.finditer(text):
            if comment.end() == len(text) and (comment[0].startswith(';') or not text.endswith(')')):
                return []
        prefix = self.prefix(text)
        if not prefix:
            starters = ["N", "G00", "G01", "G71", self.tools.address, "M03", self.macros.call_types[0]]
            descriptions = {"N": "Block number", self.tools.address: "Tool", **self.codes}
            return [(key, descriptions[key]) for key in starters if key in descriptions]
        if prefix.startswith(("G", "M")):
            return [(key, desc) for key, desc in self.codes.items() if key.startswith(prefix)]
        if prefix.startswith(self.tools.address):
            return [(code, f"Tool {number}: {name}") for number, name, code in tools
                    if code and code.startswith(prefix)]
        if prefix.startswith(self.macros.address):
            calls = self.macros.calls_in(read_blocks(text)[-1])
            if len(calls) > 1:
                return []
            if calls:
                return [(arg, f"Macro {number}: {name}")
                        for number, name, kind in macros
                        if kind == calls[0] and (arg := self.macros.argument(number))
                        and arg.startswith(prefix)]
        if prefix in self.AXES:
            return [(prefix + "0.0", self.AXES[prefix])]
        if prefix in self.PARAMS:
            return [(prefix + "100", self.PARAMS[prefix])]
        return []
