"""FANUC block syntax shared by the parser, policy checks and AI context."""

import re
from dataclasses import dataclass
from typing import Literal


TOOL_WORD = re.compile(r'(?<![A-Z])T(\d+)', re.IGNORECASE)


def tool_station(digits: str) -> int:
    """The station precedes the two offset digits in this machine profile."""
    return int(digits) // 100


def offset_number(tool: dict) -> int | None:
    """The two offset digits. Only legacy entries without a field default to 01."""
    value = str(tool.get("offset", 1)).strip()
    return int(value) if re.fullmatch(r"[0-9]{1,2}", value) else None


def tool_word(number: int, tool: dict) -> str | None:
    """Format the station and its selected offset for the editor."""
    offset = offset_number(tool)
    if offset is None:
        return None
    return f"T{number:02d}{offset:02d}"


def word(text: str):
    """A code word as the control reads it: G96 also as G096, and run
    together with its neighbours as in N10G96S180M03; not G960, and not the
    96 of X96. The word boundaries these rules used before missed the
    run-together form: a digit and a letter are both word characters, so
    there is no boundary between them."""
    match = re.fullmatch(r'([A-Z])0*(\d+)', text.strip(), re.IGNORECASE)
    if match is None:
        return re.compile(rf'(?<![A-Z]){re.escape(text.strip())}(?!\d)', re.IGNORECASE)
    letter, number = match.groups()
    return re.compile(rf'(?<![A-Z]){letter}0*{int(number)}(?!\d)', re.IGNORECASE)


def code_only(line: str) -> str:
    """One line without its comments: parentheses, and everything after ';'."""
    return re.sub(r';.*', '', re.sub(r'\([^)]*(?:\)|$)', '', line))


# What ends the program: M30, M02, and M99 at the end of a subprogram. Also
# written M030 or run together as N100M30; not M300 or M20. The control never
# runs a block after it.
PROGRAM_END = re.compile(r'(?<![A-Z])M0*(30|2|99)(?!\d)', re.IGNORECASE)

_PAUSE = re.compile(r'(?<![A-Z])M0*([01])(?!\d)', re.IGNORECASE)


@dataclass(frozen=True)
class BlockStop:
    kind: Literal["pause", "optional", "end"]
    code: str


def block_stop(code: str) -> BlockStop | None:
    """Read an executable block after comment removal. Program end takes priority."""
    end = PROGRAM_END.search(code)
    if end:
        return BlockStop("end", f"M{int(end.group(1)):02d}")
    pause = _PAUSE.search(code)
    if pause:
        return BlockStop("optional", "M01") if pause.group(1) == "1" else BlockStop("pause", "M00")
    return None
