# ir.py — the parser's output, typed. GUI-free.
#
# The parser filed what it found in a dict of lists: segments as [start, end,
# line], arcs as dicts, and a list of (kind, index, line) to say in which order
# they came. Every reader had to know those shapes, and nothing checked them.
# This is the same information as frozen dataclasses, see docs/PLAN.md, step D.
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
from typing import Dict, FrozenSet, List, Literal, Optional, Tuple, Union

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


# --- The old shape -------------------------------------------------------------
#
# What the parser returned before, derived from the above for as long as
# anything still reads it. It goes when nothing does (docs/PLAN.md, step D).

_KINDS = ("rapid", "cut", "finish", "thread")


def _arc_dict(arc: Arc) -> dict:
    return {'start': arc.start, 'end': arc.end, 'center': arc.centre,
            'radius': arc.radius, 'cw': arc.clockwise, 'line': arc.line}


def as_paths(toolpath: Toolpath, collisions: List[Union[Move, list]],
             modal: Dict[int, dict]) -> dict:
    """The dict of lists the parser used to fill: segments as [start, end,
    line], arcs as dicts, and 'order' as (kind, index into that kind, line).

    collisions and modal are not part of the IR. A collision is a Move of
    the toolpath, or the [start, end, line] span of an arc; a Move comes back
    as the very list its move is filed as, which the plotter relies on to show
    the collision with its move."""
    paths = {kind: [] for kind in _KINDS}
    paths['arc'] = []
    order = []
    segment_of = {}
    for move in toolpath.moves:
        if isinstance(move, Arc):
            paths['arc'].append(_arc_dict(move))
            order.append(('arc', len(paths['arc']) - 1, move.line))
        else:
            segment = [move.start, move.end, move.line]
            segment_of[id(move)] = segment
            paths[move.purpose].append(segment)
            order.append((move.purpose, len(paths[move.purpose]) - 1, move.line))
    stock = toolpath.stock
    paths.update({
        'tool_changes': [{'x': change.at[0], 'z': change.at[1], 'tool': change.tool,
                          'line': change.line} for change in toolpath.tool_changes],
        'collisions': [segment_of[id(hit)] if isinstance(hit, Move) else hit
                       for hit in collisions],
        'comp_cut': [[move.start, move.end, move.line] for move in toolpath.compensated
                     if isinstance(move, Move)],
        'comp_arc': [_arc_dict(arc) for arc in toolpath.compensated if isinstance(arc, Arc)],
        'stock': None if stock is None else {'diameter': stock.diameter, 'length': stock.length,
                                             'z_front': stock.z_front},
        'order': order,
        'skipped': toolpath.skipped,
        'modal': modal,
    })
    return paths
