"""Chamfers and corner roundings that FANUC writes as a word of the G01 block.

Two functions of the control do this, both read in B-64604EN-1/01 for the
0i-F and not checked on the machine:

    G01 Z-20. ,R2.     direct drawing dimension programming, 4.8: between any
    G01 Z-20. ,C1.     two straight lines, the value always positive
    G01 Z-20. R2.      chamfering and corner R, 4.6: from a move along one
    G01 Z-20. I1.      axis to a move along the other. The sign says which way
    G01 X50. K-1.      the next move goes

The block names the corner itself. The control stops short of it, cuts the
chamfer or the arc, and carries on along the next move, whose increments
still count from the corner. All values are radii, along X too.
"""

import math
import re
from dataclasses import dataclass

from .compensation import left_normal
from .fanuc_blocks import Block
from .fanuc_modal import motion_after
from .ir import Arc, Move, Point

_WORDS = re.compile(r"(?<![A-Z])(,?)\s*([ACIKR])\s*([-+]?\s*(?:\d+\.?\d*|\.\d+))", re.IGNORECASE)
# Blocks whose words mean something else even while G01 is in force.
OWN_WORDS = frozenset({4, 10, 22, 26, 28, 30, 50, 65, 70, 71, 72, 73, 74, 75, 76, 83, 84})
# What may stand between the two moves: a dwell, and modes that move nothing.
_BETWEEN = frozenset({4, 96, 97, 98, 99})
# The control ignores a corner between lines closer together than this (4.8).
_STRAIGHT = math.cos(math.radians(1.0))


@dataclass(frozen=True)
class CornerWord:
    letter: str
    text: str
    comma: bool

    @property
    def value(self) -> float:
        return float(self.text)

    def __str__(self):
        return f"{',' if self.comma else ''}{self.letter}{self.text}"


@dataclass(frozen=True)
class Corner:
    """What replaces the sharp corner. The cut before it ends where it starts."""
    piece: Move | Arc

    @property
    def start(self) -> Point:
        return self.piece.start

    @property
    def end(self) -> Point:
        return self.piece.end


def is_cut(block: Block, mode: str) -> bool:
    """A straight cut along X or Z, given the motion mode before the block."""
    return (motion_after(block, mode) == "G01" and (block.has_x or block.has_z)
            and OWN_WORDS.isdisjoint(block.g_codes))


def corner_words(block: Block, mode: str) -> tuple[CornerWord, ...]:
    """The words of a G01 block that shape its corner, angles included."""
    if not is_cut(block, mode):
        return ()
    words = (CornerWord(letter.upper(), "".join(text.split()), bool(comma))
             for comma, letter, text in _WORDS.findall(block.code))
    # G40 X Z I K names the side of the workpiece (5.2.4), not a chamfer.
    return tuple(w for w in words if w.comma or not (w.letter in "IK" and 40 in block.g_codes))


def blocks_to_next_move(blocks, line: int, until: int | None = None) -> tuple[list, Block | None]:
    """The blocks after `line` up to the next move, and that move's block.

    None when something comes first that is no move and may not stand between
    the two: the program end, a cycle, a tool change. until is the last line
    that belongs to the same contour."""
    passed = []
    for block in blocks[line:until]:
        if block.code.startswith("%") or (block.stop and block.stop.kind == "end"):
            break
        passed.append(block)
        moves = (block.has_x or block.has_z) and OWN_WORDS.isdisjoint(block.g_codes)
        if moves:
            return passed, block
        if block.text("T") is not None or not _BETWEEN.issuperset(block.g_codes):
            break
    return passed, None


def _step(start: Point, end: Point) -> tuple[float, float, float]:
    """Length and direction (X, Z) of a straight move, in radius space."""
    dr, dz = (end[0] - start[0]) / 2.0, end[1] - start[1]
    length = math.hypot(dr, dz)
    return (length, dr / length, dz / length) if length > 1e-9 else (0.0, 0.0, 0.0)


def _axis(dr: float, dz: float) -> str | None:
    """The one axis a direction runs along, or None for a taper."""
    if abs(dr) < 1e-9:
        return "Z"
    return "X" if abs(dz) < 1e-9 else None


def resolve_corner(line: Block, words, start: Point, corner: Point,
                   following: Block | None, warn) -> Corner | None:
    """The chamfer or arc at the end of a cut, or None for a sharp corner.

    start is where the tool stands, which is past the programmed point when
    the block before had a corner too. warn takes line, rule and message;
    whatever the control would stop at is reported, and no corner drawn."""
    def refuse(rule, message):
        warn(line.line, rule, f"{message} No corner is drawn.")

    if len(words) > 1:
        return refuse("CORNER_WORDS", f"{' and '.join(map(str, words))} in one block: a corner takes "
                                      "one of them (alarm PS0053).")
    word = words[0]
    size = abs(word.value)
    if not size:
        return None
    modes = ("G00", "G01") if word.comma else ("G01",)
    if following is None or motion_after(following, "G01") not in modes:
        return refuse("CORNER_NO_MOVE", f"{word} needs a G01 move right after it (alarm PS0051 or PS0052).")

    length, r1, z1 = _step(start, corner)
    next_length, r2, z2 = _step(corner, following.target(corner))
    if not length or not next_length:
        return refuse("CORNER_TOO_LARGE", f"{word}: one of the two moves at this corner has no length "
                                          "(alarm PS0055).")
    if not _accepted(line, word, (r1, z1), (r2, z2), refuse, warn):
        return None

    along = r1 * r2 + z1 * z2           # cosine of the turn
    turn = z1 * r2 - r1 * z2            # its sine, positive to the left as drawn
    if abs(along) > _STRAIGHT:
        return None
    # How much of either move the corner takes away.
    cut = size if word.letter != "R" else size * abs(turn) / (1.0 + along)
    if cut > length + 1e-9:
        return refuse("CORNER_TOO_LARGE", f"{word} takes {cut:.4g} mm of this move, and only "
                                          f"{length:.4g} mm are left of it (alarm PS0055).")
    if cut > next_length + 1e-9:
        return refuse("CORNER_TOO_LARGE", f"{word} takes {cut:.4g} mm of the next move, which is only "
                                          f"{next_length:.4g} mm long.")
    first = (corner[0] - 2.0 * cut * r1, corner[1] - cut * z1)
    last = (corner[0] + 2.0 * cut * r2, corner[1] + cut * z2)
    if word.letter != "R":
        return Corner(Move(line.line, first, last, "cut"))
    side = 1.0 if turn > 0 else -1.0
    nr, nz = left_normal(r1, z1, 1.0)
    centre = (first[0] + 2.0 * side * size * nr, first[1] + side * size * nz)
    return Corner(Arc(line.line, first, last, centre, size, clockwise=turn < 0))


def _accepted(line, word, before, after, refuse, warn) -> bool:
    """Whether the control takes this form of the word at this corner."""
    if word.comma:
        if word.value < 0:
            refuse("CORNER_SIGN", f"{word} is negative (alarm PS0055).")
            return False
        return True

    axis, next_axis = _axis(*before), _axis(*after)
    square = axis is not None and next_axis is not None and axis != next_axis
    if word.letter in "IK":
        wanted = "Z" if word.letter == "I" else "X"
        if not square:
            refuse("CORNER_AXIS", f"{word} joins a move along X to one along Z or the other way round, "
                                  "not a taper (alarm PS0054).")
            return False
        if axis != wanted:
            refuse("CORNER_AXIS", f"{word} belongs in a block that moves {wanted}; this one moves {axis} "
                                  "(alarm PS0306).")
            return False
    forward = sum(after) > 0            # square: one of the two is zero
    if square and (word.value > 0) == forward:
        return True
    way = f"the next move goes in {'+' if forward else '-'}{next_axis}" if square else "this corner has a taper"
    if word.letter in "IK" or word.value < 0:
        refuse("CORNER_SIGN" if square else "CORNER_AXIS",
               f"{word}: {way} (alarm {'PS0051' if square else 'PS0054'}).")
        return False
    # R is taken without its comma as well, when bit 4 of parameter 3405 is
    # set (4.8). Then the sign and the taper do not matter.
    signed = f"R-{word.text.lstrip('+')} or " if square else ""
    warn(line.line, "BARE_CORNER_WORD",
         f"{word} without a comma: {way}, so the control stops with alarm "
         f"{'PS0051' if square else 'PS0054'} unless bit 4 of parameter 3405 is set. "
         f"Write {signed},R{word.text.lstrip('+')} instead.")
    return True
