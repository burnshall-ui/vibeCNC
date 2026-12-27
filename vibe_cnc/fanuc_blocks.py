"""FANUC block syntax shared by the parser, policy checks and AI context."""

import re
from dataclasses import dataclass
from typing import Literal

from .ir import Point, Stock


PROGRAM_END_CODES = frozenset({30, 2, 99})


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


@dataclass(frozen=True)
class BlockStop:
    kind: Literal["pause", "optional", "end"]
    code: str


# Keep the digits as written. A point, even a trailing one, changes the
# units of a depth. Only code numbers are compared as integers.
_WORD = re.compile(r'(?<![A-Z])([A-Z])([-+]?(?:\d+\.?\d*|\.\d+))', re.IGNORECASE)


@dataclass(frozen=True)
class Block:
    line: int
    raw: str
    code: str
    words: tuple[tuple[str, str], ...]
    g_codes: tuple[int, ...]
    m_codes: tuple[int, ...]

    def text(self, letter: str) -> str | None:
        return next((text for key, text in self.words if key == letter), None)

    def value(self, letter: str) -> float | None:
        text = self.text(letter)
        return float(text) if text is not None else None

    @property
    def has_x(self) -> bool:
        return self.text('X') is not None or self.text('U') is not None

    @property
    def has_z(self) -> bool:
        return self.text('Z') is not None or self.text('W') is not None

    def target(self, start: Point) -> Point:
        """Absolute X/Z take precedence over U/W. X and U are diameters."""
        x, z = self.value('X'), self.value('Z')
        return (x if x is not None else start[0] + (self.value('U') or 0.0),
                z if z is not None else start[1] + (self.value('W') or 0.0))

    @property
    def speed(self) -> int | None:
        """The simulator reads the unsigned integer part of an S word."""
        text = self.text("S")
        if text and text[0].isdigit():
            try:
                return int(text.partition(".")[0])
            except ValueError:
                return None
        return None

    @property
    def cycle(self) -> int | None:
        return next((g for g in self.g_codes if 70 <= g <= 76), None)

    @property
    def stop(self) -> BlockStop | None:
        # A program end takes priority over a pause in the same block.
        for m in self.m_codes:
            if m in PROGRAM_END_CODES:
                return BlockStop("end", f"M{m:02d}")
        for m in self.m_codes:
            if m in (0, 1):
                return BlockStop("optional" if m else "pause", f"M{m:02d}")
        return None


def read_blocks(source: str) -> tuple[Block, ...]:
    blocks = []
    for line, raw in enumerate(source.splitlines(), 1):
        code = code_only(raw).strip()
        words = tuple((key.upper(), text) for key, text in _WORD.findall(code))
        gs = tuple(int(text) for key, text in words if key == "G" and text.isdigit())
        ms = tuple(int(text) for key, text in words if key == "M" and text.isdigit())
        blocks.append(Block(line, raw, code, words, gs, ms))
    return tuple(blocks)


def _stock_word(line: str, letter: str):
    """The value of one address word, or None when the block has none."""
    match = re.search(rf'{letter}([-+]?\d*\.?\d+)', line, re.IGNORECASE)
    return float(match.group(1)) if match else None


def read_stock(gcode: str) -> Stock | None:
    """The blank, from a comment such as `(STOCK D40 L50 Z0.5)`.

    NC code does not say what the blank looks like -- the control never
    needed to know -- so this is stated rather than guessed: D is the
    diameter, L the length, and Z the front face (default 0, the
    programmed zero). Without a valid comment there is no stock, and the
    plotter draws none, because a silhouette inferred from the toolpath
    would look authoritative while being a guess.
    """
    for body in re.findall(r'\(([^)]*)\)', gcode):
        match = re.match(r'\s*STOCK\b(.*)$', body, re.IGNORECASE)
        if not match:
            continue
        words = match.group(1)
        diameter = _stock_word(words, 'D')
        length = _stock_word(words, 'L')
        if diameter is None or length is None or diameter <= 0 or length <= 0:
            continue
        front = _stock_word(words, 'Z')
        return Stock(diameter, length, 0.0 if front is None else front)
    return None
