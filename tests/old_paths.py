"""The parser's output in the shape the tests were written against.

Until 2026-11-21 the parser returned a dict of lists: segments as
[start, end, line] under 'rapid', 'cut', 'finish' and 'thread', arcs as dicts
under 'arc', the compensated path under 'comp_cut' and 'comp_arc', and
'order' as (kind, index into that kind, line). The program reads the typed
toolpath now (vibe_cnc/ir.py). This derives the old shape for the tests
only, so that what they expect stayed word for
word what it was. tests/test_ir.py checks it against the toolpath. A test
can move to the toolpath itself whenever it is touched.
"""
from vibe_cnc.ir import Arc, Move

_KINDS = ("rapid", "cut", "finish", "thread")


def _arc_dict(arc: Arc) -> dict:
    return {'start': arc.start, 'end': arc.end, 'center': arc.centre,
            'radius': arc.radius, 'cw': arc.clockwise, 'line': arc.line}


def paths_of(parser, code=None) -> dict:
    """The old dict of the parser's last program; parsed first when code is
    given. A straight collision is the very list its move is filed as."""
    if code is not None:
        parser.parse(code)
    toolpath = parser.toolpath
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
        'tool_changes': [{'x': change.at and change.at[0], 'z': change.at and change.at[1],
                          'tool': change.tool, 'line': change.line}
                         for change in toolpath.tool_changes],
        'collisions': [segment_of[id(hit)] if isinstance(hit, Move) else hit
                       for hit in parser.collisions],
        'comp_cut': [[move.start, move.end, move.line] for move in toolpath.compensated
                     if isinstance(move, Move)],
        'comp_arc': [_arc_dict(arc) for arc in toolpath.compensated if isinstance(arc, Arc)],
        'stock': None if stock is None else {'diameter': stock.diameter, 'length': stock.length,
                                             'z_front': stock.z_front},
        'order': order,
        'skipped': toolpath.skipped,
        'modal': parser.modal,
    })
    return paths
