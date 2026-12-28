# gcode_parser.py — Fanuc lathe G-code parsing, free of GUI dependencies.
#
# Kept separate from gcode_plotter so the parser can be imported — and tested —
# without PyQt6 or matplotlib present.
from operator import attrgetter
from typing import List

from .arc_geometry import ARC_SAMPLE_STEPS, sample_arc
from .chuck import Chuck
from .collision import chuck_collision, hits_chuck
from .compensation import ArcTooTight, CompStep, join_steps, offset_arc, offset_segment
from .fanuc_arcs import programmed_arc
from .fanuc_contours import ContourIndex, check_type_one_contour
from .fanuc_corners import blocks_to_next_move, corner_words, resolve_corner
from .fanuc_blocks import Block, read_blocks, read_stock
from .fanuc_support import simulation_limit
from .fanuc_cycle_calls import CycleCalls
from .fanuc_drilling import DrillCycle
from .fanuc_cycles import (PATTERN_PASS_LIMIT, ROUGHING_PASS_LIMIT, box_corners,
                           pattern_passes, roughing_levels, roughing_pass)
from .fanuc_tools import FANUC_TOOLS
from .fanuc_modal import BOX_MODES, DRILLING, ModalState, motion_after
from .ir import Arc, BlockStop, Move, ProgramAnalysis, ProgramEnd, SimulationLimit, ToolChange, Toolpath
from .tool_data import insert_radius, load_parser_tools, nose_direction_of, nose_offset

# G-codes whose X/Z/U/W/R words are dwell times, offsets or cycle parameters
# rather than a motion target. Reading them as a move draws a line that was
# never programmed — `G04 X1.0` is the worst of them, it aims the tool at Ø1 mm
# straight through the part. The canned cycles G70-G76 are in the same set:
# their U/W are stock allowances and their R is a retract, not an increment.
#
# G92 used to sit here too. Its words are cycle parameters, so reading them as
# one straight move was wrong -- but so is drawing nothing, because the cycle
# really does cut. It is a modal motion mode now, see _expand_box_cycle.
# G22 X Z I K is the zone the stored stroke check keeps clear, not a move.
NON_MOTION_CODES = frozenset({4, 10, 22, 28, 30, 50, 65, 70, 71, 72, 73, 74, 75, 76})

# Cycles recorded in self.cycle rather than self.mode. They are one-shot calls,
# not motion modes — leaving them modal made every following block invisible.
CYCLE_CODES = frozenset({70, 71, 72, 73, 74, 75, 76})

CONTOUR_CODES = frozenset({70, 71, 72, 73})

def _state_field(owner, name):
    """Expose an existing parser attribute without storing a second copy."""
    def assign(parser, value):
        setattr(getattr(parser, owner), name, value)

    return property(attrgetter(f"{owner}.{name}"), assign)


class GCodeParser:
    """Parser for Fanuc lathe G-code (X=diameter, Z=length)"""

    CONTROL_ID = "fanuc_0i_tf"
    tool_format = FANUC_TOOLS

    # Points an arc is sampled at. The collision check needs them because an
    # arc bulges away from its chord, and the roughing cycle needs them to know
    # where the contour actually runs.
    ARC_SAMPLE_STEPS = ARC_SAMPLE_STEPS

    def __init__(self, chuck_z: float | None = None, chuck_diameter: float | None = None, *,
                 tools=None, tools_available: bool | None = None):
        chuck = Chuck(chuck_z, chuck_diameter)
        self.chuck_z = chuck.face
        self.chuck_diameter = chuck.diameter
        available = True
        if tools is None:
            tools, available = load_parser_tools()
        self.tools_available = available if tools_available is None else tools_available
        self.tool_items = tools
        self.reset()

    # Existing callers can still inspect or seed the parser's state directly.
    mode = _state_field("state", "mode")
    comp = _state_field("state", "comp")
    plane = _state_field("state", "plane")
    units = _state_field("state", "units")
    feed_mode = _state_field("state", "feed_mode")
    css = _state_field("state", "css")
    wcs = _state_field("state", "wcs")
    spindle = _state_field("state", "spindle")
    tool = _state_field("state", "tool")
    s = _state_field("state", "s")
    s_max = _state_field("state", "s_max")
    f = _state_field("state", "f")
    cycle_x = _state_field("state", "cycle_x")
    cycle_z = _state_field("state", "cycle_z")
    cycle_taper = _state_field("state", "cycle_taper")
    thread_finishes = _state_field("_calls", "thread_finishes")
    thread_runout = _state_field("_calls", "thread_runout")
    thread_min_depth = _state_field("_calls", "thread_min_depth")
    thread_allowance = _state_field("_calls", "thread_allowance")
    groove_retract = _state_field("_calls", "groove_retract")

    def reset(self):
        self.state = ModalState()
        self._calls = CycleCalls()
        self._drill = DrillCycle()

        self.x = 0.0  # Diameter
        self.z = 0.0  # Longitudinal axis
        # x and z are the programmed point, which the next block counts from.
        # After a chamfer or a rounding the tool stands past it, here.
        self._past_corner = None
        # Axes whose position no block has named: both at the start, where the
        # tool was left by hand or by the last program, and those a G28 or G30
        # has sent home. x and z still hold a number for them.
        self._unknown = {'X', 'Z'}
        self._last_row = None   # of the contour a reader walks: a corner cannot reach beyond
        self.cycle = None  # Last canned cycle seen (G70-G76), informational
        # Where the program ended: line, the M-code, and the position there.
        # None when the code never ends -- a snippet, or a program that lost
        # its M30.
        self.program_end: ProgramEnd | None = None
        self.cycle_lines = set()  # Includes setups that emit no moves.
        self.stops: dict[int, BlockStop] = {}
        # G73: the relief and the number of passes from its first block. Modal;
        # without a first block they come from parameters 5135-5137, which are
        # not known here -- so no passes are drawn until a block sets R.
        self.pattern_relief_x = 0.0   # di, radius, signed
        self.pattern_relief_z = 0.0   # dk, signed
        self.pattern_passes = None    # d
        # Roughing cycle: depth of cut and retract come from the first G71/G72
        # block, the contour and the allowances from the second.
        self.cycle_depth = 0.0
        self.cycle_retract = 0.0
        self.source = None
        self.blocks = ()
        self._contours = ContourIndex(())
        self._skip = set()
        self.i = 0.0  # Arc parameter (X-offset center)
        self.k = 0.0  # Arc parameter (Z-offset center)
        self.tnr = 0.0      # Corner radius (mm)
        self.nose_direction = 0  # Imaginary tool nose position, Fanuc tip number 0-9
        self.warnings: List[dict] = []  # Geometry the parser could not make sense of
        # What the program does to the tool, recorded as the blocks are read
        # and typed at the end (ir.py): straight moves and arcs in the order
        # they happen, the compensated path beside them, the tool changes.
        self._moves = []
        self._compensated = []      # CompStep, joined into the path at the end
        self._comp_started = False  # the nose is on the offset path already
        self._tool_changes = []
        # Chuck collisions: findings about the moves, not moves, so not in the
        # IR. A straight move that collides is filed itself; for an arc it is
        # the sampled span that enters the chuck, as [start, end, line]. The
        # lint engine reports them.
        self.collisions = []
        # Independent snapshots of the executed rows for the position display.
        self.modal = {}
        self.toolpath = Toolpath()
        self.analysis: ProgramAnalysis | None = None

    def analyze(self, gcode: str) -> ProgramAnalysis:
        """Parse gcode and return the completed ProgramAnalysis snapshot."""
        self.parse(gcode)
        return self.analysis

    def parse(self, gcode: str) -> Toolpath:
        """Reads a program into its toolpath (ir.Toolpath), which is also kept
        as self.toolpath; the collisions, the warnings, the modal state and the
        program end are left on the parser."""
        self.reset()

        lines = read_blocks(gcode)
        # The roughing cycle needs to reach the contour blocks by their N
        # number, and then keep the main loop from running them a second time:
        # between P and Q they describe a shape, they are not moves of their
        # own. Fanuc jumps straight past them once the cycle is done.
        self.blocks = lines
        self._contours = ContourIndex(lines)
        stock = read_stock(gcode)

        limit = None
        datums = {}
        for block in lines:
            line_num = block.line
            if line_num in self._skip:
                continue
            previous_datum = self.wcs
            limit = self._parse_line(block)
            if limit is not None:
                break
            if self.wcs != previous_datum:
                datums[line_num] = self.wcs
            self.modal[line_num] = self.state.snapshot()
            stop = block.stop
            if stop is None:
                continue
            self.stops[line_num] = stop
            if stop.kind == "end":
                code = stop.code
                self.program_end = {'line': line_num, 'code': code, 'x': self.x, 'z': self.z}
                self._warn_code_after_end(lines, line_num, code)
                break

        # splitlines() omits the editor's last empty row. The position
        # display still needs the state there if execution reached it.
        if limit is None and self.program_end is None and (not gcode or gcode.endswith('\n')):
            self.modal[len(lines) + 1] = self.state.snapshot()

        self.toolpath = Toolpath(moves=tuple(self._moves),
                                 compensated=tuple(join_steps(self._compensated)),
                                 tool_changes=tuple(self._tool_changes),
                                 stock=stock, skipped=frozenset(self._skip))
        self.source = gcode
        self.analysis = ProgramAnalysis(
            source=gcode,
            control_id=self.CONTROL_ID,
            limit=limit,
            toolpath=self.toolpath,
            blocks=self.blocks,
            modal=dict(self.modal),
            datums=datums,
            stops=dict(self.stops),
            warnings=tuple(self.warnings),
            collisions=tuple(self.collisions),
            program_end=self.program_end.copy() if self.program_end is not None else None,
            cycle_lines=frozenset(self.cycle_lines),
            chuck_z=self.chuck_z,
            chuck_diameter=self.chuck_diameter,
            tool_items=dict(self.tool_items),
            tools_available=self.tools_available,
        )
        return self.toolpath

    def _warn_code_after_end(self, lines, end_line, code):
        """The first block after the program end, if there is one.

        The control stops at M30; what follows is never run, so it is not
        drawn either. Drawing it put a move into the plot that the machine
        never makes, and a chuck collision on a line that never runs. The
        tape end '%' closes the file: nothing after it is read at all.
        """
        for line_num in range(end_line + 1, len(lines) + 1):
            text = lines[line_num - 1].code
            if text.startswith('%'):
                return
            if text:
                self._warn(line_num, 'CODE_AFTER_END',
                           f'Code after the program end ({code} in line {end_line}): '
                           'the control never runs it, so it is not drawn')
                return

    def _warn(self, line_num: int, code: str, message: str, *, depth_word=None):
        """Records a geometry problem instead of silently drawing nothing.

        Once: a cycle contour is read by its roughing cycle, again by the G70
        after it, and by the main loop too when the cycle leaves it there, so
        one bad block would otherwise be reported two or three times.
        """
        warning = {'line': line_num, 'code': code, 'message': message}
        if depth_word:
            warning['depth_word'] = depth_word
        if warning not in self.warnings:
            self.warnings.append(warning)

    def _parse_line(self, line: Block) -> SimulationLimit | None:
        """Parse one block with its comments and surrounding spaces removed."""
        line_num = line.line
        if not line.code or line.code.startswith('%'):
            return

        # Validate before applying any words, including arguments on a macro call.
        motion = self.state.motion_for(line)
        limit = simulation_limit(line, line_num, motion, self.comp)
        if limit is None and corner_words(line, motion):
            # The corner depends on the next move. If that cannot be
            # followed, neither can this one.
            for ahead in blocks_to_next_move(self.blocks, line_num, self._last_row)[0]:
                limit = limit or simulation_limit(ahead, line_num, "G01", self.comp)
        if limit is not None:
            return limit

        rows = None
        if line.text("P") is not None and line.text("Q") is not None:
            for g in line.g_codes:
                if g in CONTOUR_CODES:
                    contour_warnings = []
                    rows = self._contours.resolve(
                        g, line, lambda *args: contour_warnings.append(args))
                    # A partial contour would turn a missing segment into an invented cut.
                    mode = self.mode
                    for row in rows or ():
                        limit = simulation_limit(self.blocks[row - 1], line_num, mode, self.comp)
                        drill = DRILLING.intersection(self.blocks[row - 1].g_codes)
                        if limit is None and drill:
                            limit = SimulationLimit(row, line_num, f"G{min(drill)}",
                                                    "a contour cannot hold a drilling cycle")
                        if limit is not None:
                            return limit
                        mode = motion_after(self.blocks[row - 1], mode)
                    for args in contour_warnings:
                        self._warn(*args)
                    break

        if self.state.apply_auxiliary(line, self.tool_format):
            self._tool_changes.append(ToolChange(
                line_num, self.tool, None if self._unknown else self._tool_at()))
            tool_info = self.tool_items.get(self.tool, {})
            self.tnr = insert_radius(tool_info)
            self.nose_direction = nose_direction_of(tool_info)

        # Process G words in source order so a contour reader inherits the
        # motion mode in force at the call.
        for g in line.g_codes:
            if g not in CYCLE_CODES:
                self.state.apply_g(g)
                continue
            self.cycle_lines.add(line_num)
            self.cycle = f'G{g:02d}'
            if g in CONTOUR_CODES:
                self._read_contour_cycle(line, g, rows)
            else:
                for kind, a, b in self._calls.moves(line, g, (self.x, self.z), self._warn):
                    self._record_move(kind, a, b, line_num)

        if self.comp == 'G40':
            self._comp_started = False

        if 28 in line.g_codes or 30 in line.g_codes:
            self._unknown |= {axis for axis, named in (('X', line.has_x), ('Z', line.has_z)) if named}

        if self.state.drill is None:
            self._drill = DrillCycle()

        if not NON_MOTION_CODES.isdisjoint(line.g_codes):
            return
        if self.state.drill:
            if self._drill.drills(line):
                self.cycle_lines.add(line_num)
                moves, x = self._drill.moves(self.state.drill, line, (self.x, self.z), self._warn)
                for kind, a, b in moves:
                    self._record_move(kind, a, b, line_num)
                self.x = x
            return
        if self.mode in BOX_MODES:
            if line.has_x or line.has_z:
                target = self.state.box_target(line, (self.x, self.z))
                self._expand_box_cycle(self.mode, target, line_num)
            return

        new_x, new_z = line.target((self.x, self.z))
        i, k, radius = (line.value(a) for a in 'IKR')
        self.i, self.k = i or 0.0, k or 0.0
        has_center = i is not None or k is not None

        # A circular block with I/K but no X/Z is a full circle: start and end
        # are the same point. Gating everything on "did the position change"
        # dropped the whole block -- no arc, and no collision check either.
        if (new_x == self.x and new_z == self.z
                and self.mode in ('G02', 'G03')
                and (has_center or radius is not None)):
            self._add_arc(new_x, new_z, has_center, radius, line_num)
            return

        if self.mode == 'G00' and self._unknown:
            self._arrive(line, (new_x, new_z))
            return

        # Record movement (if position changes)
        words = corner_words(line, self.mode)
        if new_x != self.x or new_z != self.z or words:
            start = self._tool_at()
            self._past_corner = None
            if self.mode == 'G00':
                self._record_move('rapid', start, (new_x, new_z), line_num)
            elif self.mode == 'G01':
                self._cut_to(line, words, start, (new_x, new_z))
            elif self.mode in ['G02', 'G03']:
                self._add_arc(new_x, new_z, has_center, radius, line_num)
            elif self.mode == 'G32':
                self._record_move('thread', (self.x, self.z), (new_x, new_z), line_num)

            self.x = new_x
            self.z = new_z
            # A rapid under G41 or G42 is the start-up as well.
            self._comp_started = self.comp != 'G40'

    def _arrive(self, line, target):
        """A rapid from a place the program does not name.

        It was drawn from X0 Z0 at the start, out of the middle of the part,
        and after a G28 from the last cut. No machine makes those moves. The
        tool turns up where it is sent once both axes are named; the chuck
        check still sees that point. A cut has to start somewhere, so for one
        the last numbers are taken, X0 Z0 at the start (see _append_motion).
        """
        self._unknown -= {axis for axis in 'XZ' if line.text(axis) is not None}
        self.x, self.z = target
        if (line.has_x or line.has_z) and not self._unknown:
            self._append_motion(Move(line.line, target, target, 'rapid'))
            self._comp_started = self.comp != 'G40'

    def _tool_at(self):
        """Where the tool stands: the programmed point, or past its corner."""
        return self._past_corner or (self.x, self.z)

    def _cut_to(self, line, words, start, target):
        """One G01, with the chamfer or the rounding at its end."""
        corner = None
        if words:
            _passed, following = blocks_to_next_move(self.blocks, line.line, self._last_row)
            corner = resolve_corner(line, words, start, target, following, self._warn)
        cut = self._record_move('cut', start, corner.start if corner else target, line.line)
        if cut is not None and self._compensating():
            self._compensate(cut)
        if corner is not None:
            self._append_motion(corner.piece)
            if self._compensating():
                self._compensate(corner.piece)
            self._past_corner = corner.end

    def _record_move(self, kind, start, end, line_num):
        """Files one straight move under `kind` and checks it against the chuck.

        Returns the segment so callers can hang more off it. Arcs go through
        _add_arc instead: their collision check has to sample the curve.
        """
        if start == end:
            # A cycle that starts where it retracts to produces these; drawing
            # them would put a dot on the plot and a zero-length leg in any
            # length the paths are later summed for.
            return None
        move = Move(line_num, start, end, kind)
        self._append_motion(move)
        return move

    def _append_motion(self, move):
        self._unknown.clear()
        self._moves.append(move)
        hit = chuck_collision(move, self.chuck_z, self.chuck_diameter, steps=self.ARC_SAMPLE_STEPS)
        if hit is not None:
            self.collisions.append(hit)

    def _add_arc(self, new_x, new_z, has_center, radius, line_num):
        """Appends one G02/G03 arc, from I/K or from an R word."""
        offsets = (self.i, self.k) if has_center else None
        arc = programmed_arc(line_num, (self.x, self.z), (new_x, new_z),
                             self.mode == 'G02', offsets, radius, self._warn)
        if arc is None:
            return
        self._append_motion(arc)

        if self._compensating():
            self._compensate(arc)

    # --- Canned cycles ----------------------------------------------------

    def _read_contour_cycle(self, line: Block, code: int, rows: range | None):
        """Resolve P/Q once. Only a block with neither word can be a setup."""
        line_num = line.line
        missing = [a for a in 'PQ' if line.text(a) is None]
        if len(missing) == 2 and code != 70:
            if code == 73:
                self._set_pattern_parameters(line)
            else:
                depth = line.value('U' if code == 71 else 'W')
                if depth is not None:
                    self.cycle_depth = abs(depth)
                retract = line.value('R')
                if retract is not None:
                    self.cycle_retract = abs(retract)
            return
        if missing:
            self._warn(line_num, 'CYCLE_REFERENCE_MISSING',
                       f"G{code} missing {' and '.join(missing)} — no cycle drawn. "
                       "The following path is uncertain without a contour range.")
            return

        if rows is None:
            return
        contour = self._contour_points(rows, line_num)
        if code in (71, 72) and self.cycle_depth <= 0.0:
            self._warn(line_num, 'CYCLE_NO_DEPTH',
                       f'G{code} without a depth of cut — no passes drawn')
            return
        if contour is None:
            # The contour defines a shape for G71–G73. Executing it as
            # ordinary blocks would still cut parts of a rejected cycle.
            if code != 70:
                self._skip.update(rows)
            return
        if code == 70:
            self._finish_contour(contour, line_num)
            return
        allowances = (line.value('U') or 0.0, line.value('W') or 0.0)
        if code == 73:
            self._expand_pattern_cycle(contour, rows, *allowances, line_num)
        else:
            self._expand_roughing_cycle(code, contour, rows, *allowances, line_num)

    def _finish_contour(self, contour, line_num):
        """G70 returns to its start without skipping any rows of its own."""
        start = (self.x, self.z)
        self._follow_contour(contour, line_num, kind='finish')
        self._record_move('rapid', (self.x, self.z), start, line_num)
        self.x, self.z = start

    # --- Pattern repeating (G73) --------------------------------------------
    #
    #     G73 U(di) W(dk) R(d)
    #     G73 P(ns) Q(nf) U(du) W(dw) F
    #
    # The contour between P and Q is cut d times, each time shifted along the
    # axes, from far outside it to the finishing allowance. Every pass starts
    # at the cycle start point, goes to the shifted contour, follows it and
    # comes back. What a G70 then takes off is the allowance.
    #
    # From the 0i-F lathe manual (B-64604EN-1/01, 4.2.3): di is a radius,
    # signed by the direction of the relief, dk the same along Z, d the
    # number of passes (rounded to a whole number), du and dw the allowance
    # as in G71; the first pass lies di/dk outside the allowance contour, the
    # last on it, and the cycle ends at the start point. The manual does not
    # say how the passes between are spaced; they are drawn evenly spaced,
    # di/(d-1) apart. The approach and the return are rapids, the return
    # straight back to the start point. Not checked on the machine.

    def _set_pattern_parameters(self, line):
        relief_x = line.value('U')
        relief_z = line.value('W')
        passes = line.value('R')
        if relief_x is not None:
            self.pattern_relief_x = relief_x
        if relief_z is not None:
            self.pattern_relief_z = relief_z
        if passes is not None:
            self.pattern_passes = int(round(passes))

    def _expand_pattern_cycle(self, contour, contour_lines,
                              allowance_x, allowance_z, line_num):
        """Turns one G73 call into the passes it cuts."""
        passes = self.pattern_passes
        if passes is None or passes < 1:
            # Leaving the contour lines to the main loop draws the shape at
            # least, as G71 does when it has no depth of cut.
            self._warn(line_num, 'CYCLE_NO_DEPTH',
                       'G73 without a number of passes (R of its first block) — '
                       'the contour is drawn, but no passes')
            return
        if passes > PATTERN_PASS_LIMIT:
            self._warn(line_num, 'CYCLE_TOO_MANY_PASSES',
                       f'G73 asks for {passes} passes — only the first '
                       f'{PATTERN_PASS_LIMIT} are drawn; check R')

        start = (self.x, self.z)
        for shifted in pattern_passes(contour, passes, self.pattern_relief_x,
                                      self.pattern_relief_z, allowance_x, allowance_z):
            self._follow_contour(shifted, line_num)
            self._record_move('rapid', (self.x, self.z), start, line_num)
            self.x, self.z = start

        # Past the contour blocks, as after G71: they are the shape.
        self._skip.update(contour_lines)

    def _expand_roughing_cycle(self, code, contour, contour_lines,
                               allowance_x, allowance_z, line_num):
        """Turns one G71/G72 call into the passes it actually cuts."""
        check_type_one_contour(code, contour, self.blocks[contour_lines.start - 1],
                               (self.x, self.z), line_num, self._warn)

        # The allowance is what is left standing for the finishing cut. Fanuc
        # shifts the contour along the axes by it rather than normal to it, so
        # a plain addition is the whole of it -- allowance_x is a diameter.
        rough = [(x + allowance_x, z + allowance_z) for (x, z) in contour]

        # G71 steps in X and cuts along Z; G72 the other way round. Everything
        # below works in (level, travel) so both fit through the same code.
        level, travel = (0, 1) if code == 71 else (1, 0)
        start = (self.x, self.z)

        # The contour runs the way the passes cut -- towards the chuck for
        # G71, towards the centre line for G72. Reading the direction off it
        # beats comparing against the start position, which says nothing when
        # the contour begins level with it.
        forward = 1.0 if rough[-1][travel] > rough[0][travel] else -1.0

        layers = roughing_levels(contour, rough, start, level, self.cycle_depth)
        if layers is None:
            self._warn(line_num, 'ROUGHING_LIMIT',
                       f'G{code} exceeds the simulator limit of {ROUGHING_PASS_LIMIT} '
                       'roughing layers or cannot advance. No passes drawn. Check depth.')
            self._skip.update(contour_lines)
            return
        for value in layers:
            entry, end, corner, back = roughing_pass(
                value, level, travel, start, rough, forward, self.cycle_retract)
            self._record_move('rapid', (self.x, self.z), entry, line_num)
            self._record_move('cut', entry, end, line_num)
            self._record_move('cut', end, corner, line_num)
            self._record_move('rapid', corner, back, line_num)
            self.x, self.z = back

        # The last thing the cycle does is follow the roughed contour once.
        self._follow_contour(rough, line_num)

        # Back to where the cycle started, and past the contour blocks: they
        # describe the shape, they are not moves of their own. Skipping them is
        # the last thing done, so a cycle that could not be expanded leaves
        # them to the main loop and the contour is still drawn.
        self._record_move('rapid', (self.x, self.z), start, line_num)
        self.x, self.z = start
        self._skip.update(contour_lines)

    def _follow_contour(self, rough, line_num, kind='cut'):
        """Runs the contour once: how a roughing cycle ends, and all a G70 does."""
        self._record_move('rapid', (self.x, self.z), rough[0], line_num)
        previous = rough[0]
        for current in rough[1:]:
            self._record_move(kind, previous, current, line_num)
            previous = current
        self.x, self.z = previous

    def _contour_points(self, rows, line_num):
        """Read a resolved contour in isolation and sample its arcs."""
        # Walked with a parser of its own so the contour blocks cannot leave
        # anything behind in the real paths -- they are a shape, not moves.
        reader = type(self)(chuck_z=self.chuck_z,
                             chuck_diameter=self.chuck_diameter, tools=self.tool_items)
        reader.x, reader.z = self.x, self.z
        reader._unknown = set()
        reader.mode = self.mode
        # A corner looks at the move after it, but not past the contour: Q
        # must not be in the middle of one (B-64604EN-1/01, 4.2.8).
        reader.blocks = self.blocks
        reader._last_row = rows[-1]

        # The first block only brings the tool from the cycle start onto the
        # contour, so the shape begins where that block ends. Counting the
        # approach as contour laid a wall right across the stock, and every
        # pass stopped against it after a tenth of a millimetre.
        points = []
        for offset in rows:
            seen = len(reader._moves)
            reader._parse_line(self.blocks[offset - 1])
            for move in reader._moves[seen:]:
                if isinstance(move, Arc):
                    points.extend(reader._sample_arc(move)[1:])
                elif reader._past_corner:       # the cut up to a chamfer, and the chamfer
                    points.append(move.end)
            at = reader._tool_at()
            if not points or at != points[-1]:
                points.append(at)

        # Invalid arcs still advance the reader to the programmed endpoint.
        # Joining those endpoints would substitute a straight cut for the arc.
        # A corner the control refuses is no shape to rough out either.
        for warning in reader.warnings:
            self._warn(warning['line'], warning['code'], warning['message'],
                       depth_word=warning.get('depth_word'))
        if any(w['code'].startswith(('ARC_', 'CORNER_')) for w in reader.warnings):
            return None

        if len(points) < 2:
            self._warn(line_num, 'CYCLE_NO_CONTOUR',
                       'The blocks between P and Q describe no contour')
            return None
        return points

    def _expand_box_cycle(self, mode, target, line_num):
        """G90, G92 or G94: one pass, drawn as the four moves it really makes.

        A Fanuc lathe cuts *one* pass per block -- the passes are the
        sequence of blocks that follows, each with a new X (or for G94 a new
        Z), not something hidden inside a single block. G90 and G92 feed in
        X and cut along Z; G94 the other way round:

            G90  rapid in X, cut along Z, cut back out in X, rapid back in Z
            G92  rapid in X, thread along Z, rapid out in X, rapid back in Z
            G94  rapid in Z, cut along X, cut back out in Z, rapid back in X

        Which legs are feeds is how the cycles are generally described, not
        checked against the 0i-TF manual. The tool ends the block where it
        began, which is what lets the next block carry only one word.
        Position therefore stays untouched.
        """
        start_x, start_z = self.x, self.z

        target_x, target_z = target
        entry, corner = box_corners(mode, (start_x, start_z), (target_x, target_z), self.cycle_taper)
        if (target_x, target_z) == (start_x, start_z) and entry == (start_x, start_z):
            self._warn(line_num, 'CYCLE_NO_PASS',
                       f'{mode} without a target — nothing to cut')
            return

        cut = 'thread' if mode == 'G92' else 'cut'
        back = 'rapid' if mode == 'G92' else 'cut'
        self._record_move('rapid', (start_x, start_z), entry, line_num)
        self._record_move(cut, entry, (target_x, target_z), line_num)
        self._record_move(back, (target_x, target_z), corner, line_num)
        self._record_move('rapid', corner, (start_x, start_z), line_num)

    # --- Tool nose radius compensation ----------------------------------
    #
    # Two vectors decide where a compensated path runs. The control keeps the
    # *centre* of the nose radius one radius off the contour, on the side
    # G41/G42 selects. The programmed point is not that centre but the
    # imaginary tool nose, and the tip number says where the one sits relative
    # to the other. What the axes move -- and what the position display shows
    # -- is the imaginary nose:
    #
    #     centre = contour + radius * normal
    #     path   = centre - nose vector
    #
    # With tip 0 the two points coincide, the second term drops out and the
    # result is what every program produced before the field existed.

    def _compensating(self) -> bool:
        return self.comp in ('G41', 'G42') and self.tnr > 0.0

    def _comp_side(self) -> float:
        """+1 with the tool left of the path (G41), -1 right of it (G42)."""
        return 1.0 if self.comp == 'G41' else -1.0

    def _nose_vector(self) -> tuple:
        """Imaginary tool nose -> centre of the nose radius, in radius space."""
        return nose_offset(self.nose_direction, self.tnr)

    def _compensate(self, move):
        offset = offset_arc if isinstance(move, Arc) else offset_segment
        try:
            path = offset(move, self._comp_side(), self.tnr, self._nose_vector())
        except ArcTooTight as error:
            self._warn(move.line, 'ARC_COMP_TOO_TIGHT', str(error))
            return
        if path is not None:
            setting = (self._comp_side(), self.tnr, self._nose_vector())
            self._compensated.append(CompStep(path, move, len(self._moves) - 1, setting,
                                              not self._comp_started))
        self._comp_started = True

    def _hits_chuck(self, x1, z1, x2, z2) -> bool:
        return hits_chuck(x1, z1, x2, z2, self.chuck_z, self.chuck_diameter)

    def _sample_arc(self, arc):
        """The arc as a list of points, both ends included, in travel order."""
        return sample_arc(arc, self.ARC_SAMPLE_STEPS)
