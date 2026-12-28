"""Prepare the optional CAMotics preview. Never use this text for VM copies."""

import re

from .camotics_bridge import CamoticsPreview
from .fanuc_blocks import read_blocks
from .fanuc_corners import corner_words
from .fanuc_modal import DRILLING, motion_after
from .gcode_text import COMMENT_SPANS


# The preview can omit a standalone speed limit. Mixed blocks need a real
# translation, as G50 can also change the coordinate system.
_LIMIT = re.compile(r"\s*(?:N\d+\s*)?(G0*50\s*S\d+(?:\.0*)?)\s*", re.IGNORECASE)
_CSS = re.compile(r"(?<![A-Z])G0*96(?![\d.])", re.IGNORECASE)


def prepare_camotics(source: str) -> CamoticsPreview:
    """Preserve comments, block numbers and newlines. Refuse ambiguous rewrites."""
    output = []
    removed_limit = changed_speed = False
    mode = "G00"
    for block, original in zip(read_blocks(source), source.splitlines(keepends=True)):
        corner = corner_words(block, mode)
        if corner:
            raise ValueError(f"Line {block.line}: CAMotics would read past {corner[0]} and cut a sharp corner.")
        mode = motion_after(block, mode)
        cycle = next((g for g in block.g_codes if g in DRILLING), None)
        if cycle:
            raise ValueError(f"Line {block.line}: CAMotics takes R and Q of a G{cycle} for something else.")
        if 50 not in block.g_codes and 96 not in block.g_codes:
            output.append(original)
            continue
        # Mask comments without moving any word offsets in the original line.
        code = COMMENT_SPANS.sub(lambda m: " " * len(m[0]), block.raw)
        if 50 in block.g_codes:
            limit = _LIMIT.fullmatch(code)
            if not limit:
                raise ValueError(f"Line {block.line}: CAMotics preview needs a standalone G50 S limit.")
            removed_limit = True
            start, end = limit.span(1)
            # Remove only executable characters, retaining interleaved comments.
            original = (original[:start] + "".join(original[i] for i in range(start, end)
                                                    if code[i].isspace()) + original[end:])
        else:
            matches = list(_CSS.finditer(code))
            if len(matches) != block.g_codes.count(96):
                raise ValueError(f"Line {block.line}: cannot isolate G96 for CAMotics.")
            changed_speed = True
            for match in reversed(matches):
                original = original[:match.start()] + "G97" + original[match.end():]
        output.append(original)
    changes = []
    if removed_limit:
        changes.append("Standalone G50 speed limits are removed.")
    if changed_speed:
        changes.append("G96 becomes G97. The same S number now means RPM.")
    notice = "Approximate spindle preview only. " + " ".join(changes) if changes else ""
    return CamoticsPreview("".join(output), notice)
