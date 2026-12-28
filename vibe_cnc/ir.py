# ir.py — the parser's output, typed. GUI-free.
#
# The parser filed what it found in a dict of lists: segments as [start, end,
# line], arcs as dicts, and a list of (kind, index, line) to say in which order
# they came. Every reader had to know those shapes, and nothing checked them.
# GCodeParser.parse() returns the same information as frozen dataclasses.
# Tests that use the old shape get it from tests/old_paths.py.
#
# X is always a diameter, in mm, as on the control. Nothing in here is a G-code
# or an M-code -- those are the dialect, and the parser has read them already:
# a move says what it is for (purpose), not which word made it.
#
# Not in it, on purpose:
# - the modal state per block (G00, G96, M03 ...), which the position display
#   shows as the control writes it -- that is dialect, and stays on the parser;
# - chuck collisions, which are diagnostics about moves
# - feed and thread lead. The parser does not follow which F a cycle's moves
#   run at -- G71's own F for the roughing, the contour's for G70 -- and a
#   wrong number would be worse than none. They come with whatever first
#   needs them, a cycle time, and the tests that settle those rules.
from dataclasses import dataclass, field
from functools import cached_property
from typing import Any, FrozenSet, Literal, Mapping, Optional, Tuple, TypedDict, Union

Point = Tuple[float, float]             # (x diameter, z)

# rapid   positioning, G00 and every rapid a cycle makes
# cut     cutting feed: G01, G02/G03, and a cycle's passes and escapes
# finish  what a G70 cuts, the contour once as programmed
# thread  a thread pass: G32, and the passes of G92 and G76
# comp    the path of the nose centre under G41/G42, beside the programmed one
Purpose = Literal["rapid", "cut", "finish", "thread", "comp"]


@dataclass(frozen=True)
class Move:
    """A straight move. One that starts where it ends brings the tool into
    the picture: it came from somewhere the program does not say."""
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
    at: Optional[Point]                 # where the tool stood when it was called; None: not known


@dataclass(frozen=True)
class Stock:
    """The blank, from a (STOCK D.. L.. Z.. B..) comment."""
    diameter: float
    length: float
    z_front: float                      # the face; 0 when the comment names none
    bore: float = 0.0                   # diameter of a bore right through; 0 for solid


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

    def __post_init__(self):
        # Playback uses binary search by source line. Sorting here would
        # silently reorder cuts and change the material left on the part.
        previous = 1
        for move in self.moves:
            if move.line < 1:
                raise ValueError("Move source lines must start at 1 or higher")
            if move.line < previous:
                raise ValueError(f"Playback cannot follow a jump from line {previous} to line {move.line}")
            previous = move.line


@dataclass(frozen=True)
class BlockStop:
    """Action after the last move of a block, with the control's display label."""
    kind: Literal["pause", "optional", "end"]
    code: str


class ProgramEnd(TypedDict):
    line: int
    code: str
    x: float
    z: float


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
    than reaching into a parser instance. Blocks and modal snapshots belong
    to the selected control. Stops and datum labels work across controls.
    """
    source: Optional[str] = None
    toolpath: Toolpath = field(default_factory=Toolpath)
    blocks: Tuple[Any, ...] = ()
    modal: Mapping[int, dict] = field(default_factory=dict)
    stops: Mapping[int, BlockStop] = field(default_factory=dict)
    warnings: Tuple[dict, ...] = ()
    collisions: Tuple[Any, ...] = ()
    program_end: Optional[ProgramEnd] = None
    cycle_lines: FrozenSet[int] = field(default_factory=frozenset)
    chuck_z: Optional[float] = None
    chuck_diameter: Optional[float] = None
    tool_items: Mapping[int, dict] = field(default_factory=dict)
    tools_available: bool = True
    # Untagged snapshots may be displayed but cannot satisfy a lint cache lookup.
    control_id: Optional[str] = None
    limit: Optional[SimulationLimit] = None
    parse_error: Optional[str] = None
    # Sparse changes by executed line. A None label clears the previous datum.
    datums: Optional[Mapping[int, str | None]] = None

    @cached_property
    def datum_changes(self) -> tuple[tuple[int, str | None], ...]:
        if self.datums is not None:
            return tuple(sorted(self.datums.items()))
        # Older snapshots carried the label only in their modal dictionaries.
        return tuple((line, state.get("wcs")) for line, state in sorted(self.modal.items()))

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

