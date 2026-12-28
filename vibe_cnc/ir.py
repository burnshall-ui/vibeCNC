# ir.py — the parser's output, typed. GUI-free.
#
# The parser filed what it found in a dict of lists: segments as [start, end,
# line], arcs as dicts, and a list of (kind, index, line) to say in which order
# they came. Every reader had to know those shapes, and nothing checked them.
# This is the same information as frozen dataclasses, see docs/PLAN.md, step D;
# GCodeParser.parse() returns it. (The tests that were written against the old
# shape get it from tests/old_paths.py.)
#
# X is always a diameter, in mm, as on the control. Nothing in here is a G-code
# or an M-code -- those are the dialect, and the parser has read them already:
# a move says what it is for (purpose), not which word made it.
#
# Not in it, on purpose:
# - the modal state per block (G00, G96, M03 ...), which the position display
#   shows as the control writes it -- that is dialect, and stays on the parser;
# - chuck collisions, which are findings about the moves, not moves
#   (docs/PLAN.md: "collisions are diagnostics");
# - feed and thread lead. The parser does not follow which F a cycle's moves
#   run at -- G71's own F for the roughing, the contour's for G70 -- and a
#   wrong number would be worse than none. They come with whatever first
#   needs them, a cycle time, and the tests that settle those rules.
from dataclasses import dataclass, field
from typing import Any, FrozenSet, Literal, Mapping, Optional, Tuple, Union

Point = Tuple[float, float]             # (x diameter, z)

# rapid   positioning, G00 and every rapid a cycle makes
# cut     cutting feed: G01, G02/G03, and a cycle's passes and escapes
# finish  what a G70 cuts, the contour once as programmed
# thread  a thread pass: G32, and the passes of G92 and G76
# comp    the path of the nose centre under G41/G42, beside the programmed one
Purpose = Literal["rapid", "cut", "finish", "thread", "comp"]


@dataclass(frozen=True)
class Move:
    """A straight move."""
    line: int                           # 1-based line of the block that made it
    start: Point
    end: Point
    purpose: Purpose


@dataclass(frozen=True)
class Arc:
    """A circular move. The centre is absolute: I/K or R is only how the
    block wrote it."""
    line: int
    start: Point
    end: Point
    centre: Point
    radius: float                       # mm, of the radius -- not a diameter
    clockwise: bool                     # as the control draws it, Z right and X up
    purpose: Purpose = "cut"


@dataclass(frozen=True)
class ToolChange:
    line: int
    tool: int                           # T0303 is tool 3
    at: Point                           # where the tool stood when it was called


@dataclass(frozen=True)
class Stock:
    """The blank, from a (STOCK D.. L.. Z..) comment."""
    diameter: float
    length: float
    z_front: float                      # the face; 0 when the comment names none


@dataclass(frozen=True)
class Toolpath:
    """What a program does to the tool, in the order it does it."""
    moves: Tuple[Union[Move, Arc], ...] = ()
    # The compensated path under G41/G42: drawn beside the programmed one,
    # not a second run of the tool, so not among the moves.
    compensated: Tuple[Union[Move, Arc], ...] = ()
    tool_changes: Tuple[ToolChange, ...] = ()
    stock: Optional[Stock] = None
    # Lines that describe a roughing cycle's contour instead of moving the
    # tool: the cycle has cut them already, the control steps past them.
    skipped: FrozenSet[int] = field(default_factory=frozenset)


@dataclass(frozen=True)
class SimulationLimit:
    """First unmodelled operation. Its source may belong to a called contour."""
    line: int
    stop_before: int
    word: str
    reason: str

    @property
    def message(self):
        origin = f" on line {self.line}" if self.line != self.stop_before else ""
        return (f"Simulation incomplete. Stopped before line {self.stop_before}. "
                f"{self.word}{origin} — {self.reason}.")


@dataclass(frozen=True)
class ProgramAnalysis:
    """One completed parse of a program: dialect-free geometry plus execution state.

    Downstream readers (plotter, playback, linter) take this snapshot rather
    than reaching into a parser instance. Dialect-specific fields (blocks,
    modal, stops) travel alongside Toolpath so ir.py stays independent of any
    one control.
    """
    source: Optional[str] = None
    toolpath: Toolpath = field(default_factory=Toolpath)
    blocks: Tuple[Any, ...] = ()
    modal: Mapping[int, dict] = field(default_factory=dict)
    stops: Mapping[int, Any] = field(default_factory=dict)
    warnings: Tuple[dict, ...] = ()
    collisions: Tuple[Any, ...] = ()
    program_end: Optional[dict] = None
    cycle_lines: FrozenSet[int] = field(default_factory=frozenset)
    chuck_z: Optional[float] = None
    chuck_diameter: Optional[float] = None
    tool_items: Mapping[int, dict] = field(default_factory=dict)
    tools_available: bool = True
    # Untagged snapshots may be displayed but cannot satisfy a lint cache lookup.
    control_id: Optional[str] = None
    limit: Optional[SimulationLimit] = None
    parse_error: Optional[str] = None

    def matches(self, source, control_id, chuck):
        """Check the inputs shared between editor and isolated lint analyses."""
        return (self.source == source and self.control_id == control_id
                and self.chuck_z == chuck.face and self.chuck_diameter == chuck.diameter)

    def modal_at(self, line: int) -> dict | None:
        """Return the last executed row's state, including across skipped rows."""
        if self.modal:
            for number in range(line, 0, -1):
                if number in self.modal:
                    return self.modal[number]
        return None

