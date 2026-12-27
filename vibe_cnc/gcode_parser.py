# gcode_parser.py — Fanuc lathe G-code parsing, free of GUI dependencies.
#
# Kept separate from gcode_plotter so the parser can be imported — and tested —
# without PyQt6 or matplotlib present.
import re
import math
from typing import List

from .arc_geometry import ARC_SAMPLE_STEPS, sample_arc
from .collision import first_collision_span, hits_chuck
from .compensation import ArcTooTight, intersect_corners, left_normal, offset_arc, offset_segment
from .fanuc_blocks import Block, BlockStop, read_blocks, tool_station
from .fanuc_cycles import (AXIS_SCALE, GROOVE_PECK_LIMIT, PATTERN_PASS_LIMIT, THREAD_PASS_LIMIT,
                           box_corners, pattern_passes, peck_moves, roughing_levels, roughing_pass,
                           thread_depths, thread_moves)
from .ir import Arc, Move, ProgramAnalysis, Stock, ToolChange, Toolpath
from .tool_data import insert_radius, nose_direction_of, nose_offset

# G-codes whose X/Z/U/W/R words are dwell times, offsets or cycle parameters
# rather than a motion target. Reading them as a move draws a line that was
# never programmed — `G04 X1.0` is the worst of them, it aims the tool at Ø1 mm
# straight through the part. The canned cycles G70-G76 are in the same set:
# their U/W are stock allowances and their R is a retract, not an increment.
#
# G92 used to sit here too. Its words are cycle parameters, so reading them as
# one straight move was wrong -- but so is drawing nothing, because the cycle
# really does cut. It is a modal motion mode now, see _expand_box_cycle.
NON_MOTION_CODES = frozenset({4, 10, 28, 30, 50, 65, 70, 71, 72, 73, 74, 75, 76})

# Cycles recorded in self.cycle rather than self.mode. They are one-shot calls,
# not motion modes — leaving them modal made every following block invisible.
CYCLE_CODES = frozenset({70, 71, 72, 73, 74, 75, 76})

# The two roughing cycles this parser expands into real passes. G71 feeds in X
# and cuts along Z, G72 the other way round.
ROUGHING_CODES = frozenset({71, 72})

# The finishing cycle: the contour the roughing cycles left material on, run
# once exactly as programmed. It names the same blocks by P and Q.
FINISHING_CODES = frozenset({70})

# The one-block cycles of G-code system A: turning (G90), threading (G92) and
# facing (G94). Modal in group 01 like G00-G03: a following block with only
# an X (or for G94 a Z) runs the cycle again, and G00-G03 cancel it.
BOX_CYCLE_CODES = frozenset({90, 92, 94})

# The multi-pass threading cycle. G92 cuts one pass per block and leaves the
# depth schedule to the program; G76 takes the whole thread from two blocks and
# works the passes out itself.
THREADING_CODES = frozenset({76})

# The pattern repeating cycle: the contour between P and Q, run again and
# again, each pass closer to it. Made for forgings and castings, whose
# material already follows the shape.
PATTERN_CODES = frozenset({73})

# The peck cycles. G75 pecks in X and steps along Z, a groove in the diameter;
# G74 pecks along Z and steps in X, a groove in the face or a deep hole.
GROOVING_CODES = frozenset({74, 75})


class GCodeParser:
    """Parser for Fanuc lathe G-code (X=diameter, Z=length)"""

    # Points an arc is sampled at. The collision check needs them because an
    # arc bulges away from its chord, and the roughing cycle needs them to know
    # where the contour actually runs.
    ARC_SAMPLE_STEPS = ARC_SAMPLE_STEPS

    def __init__(self, chuck_z: float = -5.0, chuck_diameter: float = None, *, tools=None):
        self.chuck_z = chuck_z  # Chuck face: anything behind it is inside the chuck
        # Outside diameter of the jaws. None or <= 0 means "not configured", and
        # then every diameter counts as blocked -- the check errs towards a false
        # alarm rather than towards a missed crash.
        self.chuck_diameter = chuck_diameter if (chuck_diameter or 0) > 0 else None
        self.tools_available = True
        if tools is None:
            from .tool_data import load_tools_json, tools_by_number
            try:
                tools = tools_by_number(load_tools_json(strict=True))
            except (OSError, ValueError):
                tools = {}
                self.tools_available = False
        self.tool_items = tools
        self.reset()

    def reset(self):
        self.x = 0.0  # Diameter
        self.z = 0.0  # Longitudinal axis
        self.tool = 0
        self.s = 0    # Spindle speed
        self.s_max = 0  # Spindle speed *limit* from G50 S.. (constant surface speed cap)
        self.f = 0.0  # Feed rate
        self.mode = 'G00'  # G00=rapid, G01=cut, G02=CW-arc, G03=CCW-arc
        self.cycle = None  # Last canned cycle seen (G70-G76), informational
        # Modal parameters of G90, G92 and G94. A repeat block carries only
        # the word that changes; the others come from the block before.
        self.cycle_x = None
        self.cycle_z = None
        self.cycle_taper = 0.0
        # Where the program ended: line, the M-code, and the position there.
        # None when the code never ends -- a snippet, or a program that lost
        # its M30.
        self.program_end = None
        self.cycle_lines = set()  # Includes setups that emit no moves.
        self.stops: dict[int, BlockStop] = {}
        # G76: what its first block sets holds until the next first block.
        self.thread_finishes = 1      # m: passes at full depth after the roughing
        self.thread_runout = 0        # r: 45-degree run-out, in tenths of the lead
        self.thread_min_depth = 0.0   # dmin: no pass shallower than this (mm of radius)
        self.thread_allowance = 0.0   # d: what the roughing leaves for the finishing
        # G75: the return after each peck, from its first block. Modal, and
        # without a first block it is whatever the control's parameter 5139
        # holds -- unknown here, so nothing is drawn for it.
        self.groove_retract = 0.0     # e, radius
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
        self._blocks = {}
        self._block_lines = {}
        self._skip = set()
        self.i = 0.0  # Arc parameter (X-offset center)
        self.k = 0.0  # Arc parameter (Z-offset center)
        # Tool Nose Radius Compensation (G40/G41/G42)
        self.comp = 'G40'   # current: G40=off, G41=left, G42=right (relative to movement direction)
        # Modal groups the control shows on its position screen. They change
        # nothing that is drawn. None until the program sets them: what the
        # machine powers up with is a parameter, not known here.
        self.plane = None      # G17 / G18 / G19
        self.units = None      # G20 / G21
        self.feed_mode = None  # G98 per minute / G99 per revolution
        self.css = None        # G96 constant surface speed / G97 fixed rpm
        self.wcs = None        # G54 - G59
        self.spindle = None    # M03 / M04 / M05
        self.tnr = 0.0      # Corner radius (mm)
        self.nose_direction = 0  # Imaginary tool nose position, Fanuc tip number 0-9
        self.warnings: List[dict] = []  # Geometry the parser could not make sense of
        # What the program does to the tool, recorded as the blocks are read
        # and typed at the end (ir.py): straight moves and arcs in the order
        # they happen, the compensated path beside them, the tool changes.
        self._moves = []
        self._compensated = []
        self._tool_changes = []
        # Chuck collisions: findings about the moves, not moves, so not in the
        # IR. A straight move that collides is filed itself; for an arc it is
        # the sampled span that enters the chuck, as [start, end, line]. The
        # lint engine reports them.
        self.collisions = []
        # The modal state after each block the program runs, by line: see
        # _modal(). For the position display, not for drawing -- and dialect,
        # G00 and M03 as the control shows them, so not in the IR either.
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
        self._block_lines = self._index_block_lines(lines)
        self._blocks = {number: found[0] for number, found in self._block_lines.items()}
        self._skip = set()
        stock = self._read_stock(gcode)

        for block in lines:
            line_num = block.line
            if line_num in self._skip:
                continue
            self._parse_line(block)
            self.modal[line_num] = self._modal()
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
        if self.program_end is None and (not gcode or gcode.endswith('\n')):
            self.modal[len(lines) + 1] = self._modal()

        # Post-processing: intersect corners (Lookahead Corner Handling)
        intersect_corners(self._compensated)

        self.toolpath = Toolpath(moves=tuple(self._moves),
                                 compensated=tuple(self._compensated),
                                 tool_changes=tuple(self._tool_changes),
                                 stock=stock, skipped=frozenset(self._skip))
        self.source = gcode
        self.analysis = ProgramAnalysis(
            source=gcode,
            toolpath=self.toolpath,
            blocks=self.blocks,
            modal=dict(self.modal),
            stops=dict(self.stops),
            warnings=tuple(self.warnings),
            collisions=tuple(self.collisions),
            program_end=dict(self.program_end) if self.program_end is not None else None,
            cycle_lines=frozenset(self.cycle_lines),
            chuck_z=self.chuck_z,
            chuck_diameter=self.chuck_diameter,
            tool_items=dict(self.tool_items),
            tools_available=self.tools_available,
        )
        return self.toolpath

    @staticmethod
    def _stock_word(line: str, letter: str):
        """The value of one address word, or None when the block has none."""
        match = re.search(rf'{letter}([-+]?\d*\.?\d+)', line, re.IGNORECASE)
        return float(match.group(1)) if match else None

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

    def _modal(self) -> dict:
        """The modal state as the position display shows it, after a block."""
        return {'motion': self.mode, 'plane': self.plane, 'units': self.units,
                'comp': self.comp, 'feed_mode': self.feed_mode, 'css': self.css,
                'wcs': self.wcs, 'spindle': self.spindle, 'tool': self.tool,
                's': self.s, 's_max': self.s_max, 'f': self.f}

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

    def _parse_line(self, line: Block):
        """Parse one block with its comments and surrounding spaces removed."""
        line_num = line.line
        if not line.code or line.code.startswith('%'):
            return

        # Extract modal codes. Compared as integers so that G1 and G01 — both
        # legal — cannot drift apart.
        g_codes = line.g_codes
        for g in g_codes:
            if g == 0:
                self.mode = 'G00'
            elif g == 1:
                self.mode = 'G01'
            elif g == 2:
                self.mode = 'G02'
            elif g == 3:
                self.mode = 'G03'
            elif g == 32:
                # Simple threading, one straight pass per block at the lead F.
                self.mode = 'G32'
            elif g in BOX_CYCLE_CODES:
                # A modal cycle, group 01 like G00-G03: the next block that
                # carries only an X repeats it, and the next G00/G01/G02/G03
                # cancels it. Keeping it in self.mode gets both for free.
                # Entering it from another mode starts afresh: what an earlier
                # cycle left in X, Z and R belongs to that one.
                mode = f'G{g}'
                if self.mode != mode:
                    self.cycle_x, self.cycle_z, self.cycle_taper = None, None, 0.0
                self.mode = mode
            elif g in (17, 18, 19):
                self.plane = f'G{g}'
            elif g in (20, 21):
                self.units = f'G{g}'
            elif g in (98, 99):
                self.feed_mode = f'G{g}'
            elif g in (96, 97):
                self.css = f'G{g}'
            elif 54 <= g <= 59:
                self.wcs = f'G{g}'
            elif g == 40:
                self.comp = 'G40'
            elif g == 41:
                self.comp = 'G41'
            elif g == 42:
                self.comp = 'G42'
            elif g in CYCLE_CODES:
                # A cycle call, not a motion mode: the previously active G00/G01
                # stays in force for the blocks that follow (Fanuc behaviour).
                self.cycle_lines.add(line_num)
                self.cycle = f'G{g:02d}'
                if g in (70, 71, 72, 73):
                    missing = [a for a in 'PQ' if line.text(a) is None]
                    # Only a block with neither address can set up G71-G73.
                    if missing and (g == 70 or len(missing) == 1):
                        self._warn(line_num, 'CYCLE_REFERENCE_MISSING',
                                   f"G{g} missing {' and '.join(missing)} — no cycle drawn. "
                                   "The following path is uncertain without a contour range.")
                        continue
                if g in ROUGHING_CODES:
                    self._read_roughing_cycle(line, g, line_num)
                elif g in FINISHING_CODES:
                    self._read_finishing_cycle(line, line_num)
                elif g in THREADING_CODES:
                    self._read_threading_cycle(line, line_num)
                elif g in GROOVING_CODES:
                    self._read_peck_cycle(line, g, line_num)
                elif g in PATTERN_CODES:
                    self._read_pattern_cycle(line, line_num)

        # Tool changes
        digits = line.text('T')
        if digits and digits.isdigit():
            self.tool = tool_station(digits)
            self._tool_changes.append(ToolChange(line_num, self.tool, (self.x, self.z)))
            # Load corner radius from cached tools
            tool_info = self.tool_items.get(self.tool, {})
            self.tnr = insert_radius(tool_info)
            self.nose_direction = nose_direction_of(tool_info)

        # Feed is meaningful on every block, cycle definitions included.
        feed = line.value('F')
        if feed is not None:
            self.f = feed

        speed = line.speed
        if speed is not None:
            if 50 in g_codes:
                self.s_max = speed
            else:
                self.s = speed

        for m in line.m_codes:
            if m in (3, 4, 5):
                self.spindle = f'M{m:02d}'

        if any(g in NON_MOTION_CODES for g in g_codes):
            # Position, mode and paths stay untouched — see NON_MOTION_CODES.
            return

        # Extract coordinates. X/Z are absolute, U/W the matching incremental
        # words; U is a diameter increment just like X.
        x, z, u, w = (line.value(a) for a in 'XZUW')
        i, k, radius = (line.value(a) for a in 'IKR')
        new_x = x if x is not None else self.x + (u or 0.0)
        new_z = z if z is not None else self.z + (w or 0.0)
        self.i, self.k = i or 0.0, k or 0.0
        has_center = i is not None or k is not None

        if self.mode in ('G90', 'G92', 'G94'):
            # The cycle returns to where it started, so it has to be handled
            # ahead of the gate below -- which asks whether the position
            # changed, and for a cycle it never does. A block with no axis
            # word at all (a bare F, say) does not repeat the cycle.
            if any(m is not None for m in (x, u, z, w)):
                self._expand_box_cycle(self.mode, new_x, new_z,
                                       x is not None or u is not None,
                                       z is not None or w is not None,
                                       radius, line_num)
            return

        # A circular block with I/K but no X/Z is a full circle: start and end
        # are the same point. Gating everything on "did the position change"
        # dropped the whole block -- no arc, and no collision check either.
        if (new_x == self.x and new_z == self.z
                and self.mode in ('G02', 'G03')
                and (has_center or radius is not None)):
            self._add_arc(new_x, new_z, has_center, radius, line_num)
            return

        # Record movement (if position changes)
        if new_x != self.x or new_z != self.z:
            if self.mode == 'G00':
                self._record_move('rapid', (self.x, self.z), (new_x, new_z), line_num)
            elif self.mode == 'G01':
                move = self._record_move('cut', (self.x, self.z), (new_x, new_z), line_num)
                if self._compensating():
                    self._compensate(move)
            elif self.mode in ['G02', 'G03']:
                self._add_arc(new_x, new_z, has_center, radius, line_num)
            elif self.mode == 'G32':
                self._record_move('thread', (self.x, self.z), (new_x, new_z), line_num)

            self.x = new_x
            self.z = new_z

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
        self._moves.append(move)
        if self._hits_chuck(*start, *end):
            self.collisions.append(move)
        return move

    def _add_arc(self, new_x, new_z, has_center, radius, line_num):
        """Appends one G02/G03 arc, from I/K or from an R word."""
        # Everything below is radius space: X and I are diameter values.
        r1 = self.x / 2.0
        r2 = new_x / 2.0
        z1 = self.z
        z2 = new_z
        clockwise = (self.mode == 'G02')

        if has_center:
            # I/K wins over R when a block carries both (Fanuc behaviour).
            cr = r1 + self.i
            cz = z1 + self.k
            radius = math.hypot(self.i, self.k)
        elif radius is not None:
            centre = self._center_from_r(r1, z1, r2, z2,
                                         radius, clockwise, line_num)
            if centre is None:
                return
            cr, cz, radius = centre
        else:
            self._warn(line_num, 'ARC_NO_CENTER',
                       'G02/G03 without I/K and without R — no arc can be drawn')
            return

        # The centre as a diameter, like every X.
        arc = Arc(line_num, (self.x, self.z), (new_x, new_z), (cr * 2.0, cz), radius, clockwise)
        self._moves.append(arc)

        hit = first_collision_span(self._sample_arc(arc), self.chuck_z, self.chuck_diameter)
        if hit is not None:
            self.collisions.append([hit[0], hit[1], line_num])

        if self._compensating():
            self._compensate(arc)

    # --- Stock ------------------------------------------------------------

    @staticmethod
    def _read_stock(gcode: str):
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
            diameter = GCodeParser._stock_word(words, 'D')
            length = GCodeParser._stock_word(words, 'L')
            if diameter is None or length is None or diameter <= 0 or length <= 0:
                continue
            front = GCodeParser._stock_word(words, 'Z')
            return Stock(diameter, length, 0.0 if front is None else front)
        return None

    # --- Canned cycles ----------------------------------------------------

    @staticmethod
    def _index_block_lines(lines) -> dict:
        """N number -> every line that carries it, for the P and Q words of a
        cycle. The first is the block a cycle runs; more than one is a
        mistake the manual forbids (B-64604EN-1/01, 4.2.8).

        Read as integers so N100 and N0100 are the same block, the way the
        control reads them.
        """
        blocks = {}
        for block in lines:
            if block.words and block.code.upper().startswith('N'):
                letter, digits = block.words[0]
                if letter == 'N' and digits.isdigit():
                    blocks.setdefault(int(digits), []).append(block.line)
        return blocks

    def _read_roughing_cycle(self, line, code, line_num):
        """G71/G72. The first block carries the parameters, the second cuts.

        Fanuc splits the call in two: `G71 U1.5 R0.5` sets depth of cut and
        retract, `G71 P.. Q.. U.. W..` names the contour and the allowances and
        runs it. The U of the first block is a depth, the U of the second an
        allowance -- same letter, different meaning, told apart by whether P
        and Q are present.
        """
        first_block = line.value('P')
        last_block = line.value('Q')

        if first_block is None and last_block is None:
            depth = line.value('U' if code == 71 else 'W')
            if depth is not None:
                self.cycle_depth = abs(depth)
            retract = line.value('R')
            if retract is not None:
                self.cycle_retract = abs(retract)
            return

        self._expand_roughing_cycle(code, int(first_block), int(last_block),
                                    line.value('U') or 0.0,
                                    line.value('W') or 0.0,
                                    line_num)

    def _read_finishing_cycle(self, line, line_num):
        """G70 P.. Q..: runs the contour once, as programmed, and comes back.

        The same blocks G71 or G72 roughed, now without the allowance: what the
        roughing left standing is what this takes off. The tool goes to the
        contour, follows it, and returns to where the cycle was called -- the
        start point -- before the next block is read.

        It skips no lines of its own. The contour blocks are normally the ones
        G71 already stepped past; where nothing did, they are ordinary blocks
        and run as such, as they would on the control.
        """
        first_block = line.value('P')
        last_block = line.value('Q')

        found = self._contour_points(int(first_block), int(last_block), line_num, 70)
        if found is None:
            return
        contour, _contour_lines = found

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

    def _read_pattern_cycle(self, line, line_num):
        """The block with P and Q cuts; the other sets relief and passes."""
        first_block = line.value('P')
        last_block = line.value('Q')
        if first_block is None and last_block is None:
            relief_x = line.value('U')
            relief_z = line.value('W')
            passes = line.value('R')
            if relief_x is not None:
                self.pattern_relief_x = relief_x
            if relief_z is not None:
                self.pattern_relief_z = relief_z
            if passes is not None:
                self.pattern_passes = int(round(passes))
            return

        self._expand_pattern_cycle(int(first_block), int(last_block),
                                   line.value('U') or 0.0,
                                   line.value('W') or 0.0,
                                   line_num)

    def _expand_pattern_cycle(self, first_block, last_block,
                              allowance_x, allowance_z, line_num):
        """Turns one G73 call into the passes it cuts."""
        found = self._contour_points(first_block, last_block, line_num, 73)
        if found is None:
            return
        contour, contour_lines = found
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

    def _expand_roughing_cycle(self, code, first_block, last_block,
                               allowance_x, allowance_z, line_num):
        """Turns one G71/G72 call into the passes it actually cuts."""
        found = self._contour_points(first_block, last_block, line_num, code)
        if found is None:
            return
        contour, contour_lines = found
        self._check_type_one_contour(code, contour, contour_lines, line_num)
        if self.cycle_depth <= 0.0:
            self._warn(line_num, 'CYCLE_NO_DEPTH',
                       f'G{code} without a depth of cut — '
                       'the contour is drawn, but no passes')
            return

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

        for value in roughing_levels(contour, rough, start, level, self.cycle_depth):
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

    def _check_type_one_contour(self, code, contour, contour_lines, line_num):
        """G71/G72 type I cannot cut a pocket.

        Type I is the usual form: the first contour block moves only the axis
        the passes step along -- X for G71, Z for G72. Its passes cut from the
        start side until the contour stops them, so the contour must only ever
        move towards the start point's side along that axis, and only one way
        along the other. A contour that turns back -- Ø40 first and then down
        to Ø30 further in -- leaves its passes running straight through the
        finished shape: drawn, they cut into the part. Type II, with both
        axes in the first contour block, is meant for pockets and is not
        judged here. The control stops with alarm PS0064 (first axis) or
        PS0329 (second axis): B-64604EN-1/01, 4.2.1 and 4.2.2, for the 0i-F;
        not checked on the machine.
        """
        first_line = self.blocks[contour_lines.start - 1]
        moves = [letter for letter in 'XUZW' if first_line.value(letter) is not None]
        if any(letter in moves for letter in ('ZW' if code == 71 else 'XU')):
            return                                  # type II
        level, travel = (0, 1) if code == 71 else (1, 0)
        steps = list(zip(contour, contour[1:]))

        def against(axis, allowed):
            """The first step along axis that goes against `allowed` (+1 or -1)."""
            return next(((a, b) for a, b in steps if (b[axis] - a[axis]) * allowed < -1e-6), None)

        # Along the stepping axis: towards the side the cycle starts on.
        side = (self.x, self.z)[level] - contour[0][level]
        turn, axis = (against(level, 1 if side > 0 else -1), level) if abs(side) > 1e-6 else (None, level)
        if turn is None:
            # Along the cutting axis: one way only, the way the contour first goes.
            first = next((b[travel] - a[travel] for a, b in steps
                          if abs(b[travel] - a[travel]) > 1e-6), 0.0)
            turn, axis = (against(travel, 1 if first > 0 else -1), travel) if first else (None, travel)
        if turn is None:
            return
        a, b = turn
        names = ('X', 'Z')
        self._warn(line_num, 'CYCLE_CONTOUR_TURNS_BACK',
                   f'G{code}: the contour turns back in {names[axis]} '
                   f'({names[axis]}{a[axis]:g} → {names[axis]}{b[axis]:g}). Type I, with only '
                   f'{names[level]} in the first contour block, cannot cut a pocket: the passes '
                   'run through the finished shape')

    def _follow_contour(self, rough, line_num, kind='cut'):
        """Runs the contour once: how a roughing cycle ends, and all a G70 does."""
        self._record_move('rapid', (self.x, self.z), rough[0], line_num)
        previous = rough[0]
        for current in rough[1:]:
            self._record_move(kind, previous, current, line_num)
            previous = current
        self.x, self.z = previous

    def _contour_points(self, first_block, last_block, line_num, code):
        """Contour between two N numbers plus its line range, arcs sampled.
        code: the cycle that reads it, 70 to 73."""
        start_line = self._blocks.get(first_block)
        end_line = self._blocks.get(last_block)
        if start_line is None or end_line is None or end_line < start_line:
            self._warn(line_num, 'CYCLE_BLOCKS_MISSING',
                       f'P{first_block}/Q{last_block} do not name a block range '
                       'in this program — the cycle cannot be expanded')
            return None
        self._check_contour_blocks(code, first_block, last_block, start_line, end_line)

        # Walked with a parser of its own so the contour blocks cannot leave
        # anything behind in the real paths -- they are a shape, not moves.
        reader = GCodeParser(chuck_z=self.chuck_z,
                             chuck_diameter=self.chuck_diameter, tools=self.tool_items)
        reader.x, reader.z = self.x, self.z
        reader.mode = self.mode
        reader.comp = 'G40'          # the cycle is not the place for compensation

        # The first block only brings the tool from the cycle start onto the
        # contour, so the shape begins where that block ends. Counting the
        # approach as contour laid a wall right across the stock, and every
        # pass stopped against it after a tenth of a millimetre.
        points = []
        for offset in range(start_line, end_line + 1):
            seen = len(reader._moves)
            reader._parse_line(self.blocks[offset - 1])
            for arc in reader._moves[seen:]:
                if isinstance(arc, Arc):
                    points.extend(reader._sample_arc(arc)[1:])
            if not points or (reader.x, reader.z) != points[-1]:
                points.append((reader.x, reader.z))

        # What the reader could not make sense of is the operator's problem as
        # much as anything outside a cycle. Its warnings used to stay with it,
        # so an impossible R in the contour was drawn as a straight line with
        # no word about it, and the linter, which reads only these warnings,
        # had nothing to report. Its line numbers are the program's.
        for w in reader.warnings:
            self._warn(w['line'], w['code'], w['message'], depth_word=w.get('depth_word'))

        if len(points) < 2:
            self._warn(line_num, 'CYCLE_NO_CONTOUR',
                       'The blocks between P and Q describe no contour')
            return None
        return points, range(start_line, end_line + 1)

    def _check_contour_blocks(self, code, first_block, last_block, start_line, end_line):
        """What the control refuses in the contour of G70 to G73.

        From B-64604EN-1/01, 4.2.1 to 4.2.4 and 4.2.8, for the 0i-F; not
        checked on the machine:
        - the first contour block of G71, G72 and G73 carries G00 or G01
          itself, a modal one from before does not count (PS0065);
        - it moves X for G71 and Z for G72 (PS0325);
        - no G40, G41 or G42 between P and Q (PS0325): compensation is
          switched on before the cycle and off after the contour;
        - the N numbers P and Q name occur once in the program.
        """
        first = self.blocks[start_line - 1]
        if code in (71, 72, 73) and not any(g in (0, 1) for g in first.g_codes):
            self._warn(start_line, 'CONTOUR_FIRST_BLOCK',
                       f'G{code}: the first contour block N{first_block} has no G00 or G01 of '
                       'its own — the control stops with alarm PS0065')
        if code in (71, 72):
            axis = 'X' if code == 71 else 'Z'
            incremental = 'U' if code == 71 else 'W'
            if first.value(axis) is None and first.value(incremental) is None:
                self._warn(start_line, 'CONTOUR_START_AXIS',
                           f'G{code}: the first contour block N{first_block} does not move '
                           f'{axis} — the control stops with alarm PS0325')
        for offset in range(start_line, end_line + 1):
            if any(g in (40, 41, 42) for g in self.blocks[offset - 1].g_codes):
                self._warn(offset, 'CONTOUR_COMPENSATION',
                           f'G40, G41 or G42 between P{first_block} and Q{last_block} — the '
                           'control stops with alarm PS0325; switch compensation on before '
                           'the cycle and off after the contour')
        for number in dict.fromkeys((first_block, last_block)):
            found = self._block_lines.get(number, [])
            for again in found[1:]:
                self._warn(again, 'BLOCK_NUMBER_TWICE',
                           f'N{number} is in line {found[0]} already, and a cycle names it '
                           'with P or Q: those numbers must occur once in the program')

    def _expand_box_cycle(self, mode, target_x, target_z, has_x, has_z, taper, line_num):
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

        # X, Z and the taper are modal within the cycle: a repeat block
        # carries only the next X (G94: the next Z), and the rest stays where
        # the block before put it. Reading the missing word off the current
        # position instead turned every repeat into a zero-length pass.
        if has_x:
            self.cycle_x = target_x
        elif self.cycle_x is not None:
            target_x = self.cycle_x
        if has_z:
            self.cycle_z = target_z
        elif self.cycle_z is not None:
            target_z = self.cycle_z
        if taper is not None:
            self.cycle_taper = taper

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

    # --- Multi-pass threading (G76) ---------------------------------------
    #
    #     G76 P(m)(r)(a) Q(dmin) R(d)
    #     G76 X(U) Z(W) R(i) P(k) Q(dd) F(lead)
    #
    # The first block says how the passes are made, the second says where the
    # thread is. Only the second moves anything. What is drawn follows the
    # 0i-F lathe manual (B-64604EN-1/01, 4.2.7): the depth after n passes is
    # the first cut * sqrt(n) (see thread_depths), and the control feeds in
    # along one flank. That shifts each pass a fraction of a millimetre along
    # Z; which flank is not something to guess at, so the in-feed is drawn
    # straight in. Not checked on the machine.

    @staticmethod
    def _mm(line: Block, letter: str):
        """A G76 word in millimetres, or None when the block has none.

        With a decimal point the value is millimetres; without one it is in the
        control's least input increment, 0.001 mm -- Q350 is 0.35 mm and P1226
        is 1.226 mm. G76 is the cycle where it matters: its depths are
        conventionally written as bare integers.

        A real control rejects a point in P and Q with an alarm; it is drawn
        as the millimetres that were meant, and the lint engine reports it.

        The point may come last, Fanuc style: Q3. is 3 mm.
        """
        text = line.text(letter)
        if text is None:
            return None
        return float(text) if '.' in text else float(text) / 1000.0

    def _read_threading_cycle(self, line, line_num):
        """The block with an end point cuts the thread; the other sets it up."""
        if any(line.value(letter) is not None for letter in 'XUZW'):
            self._expand_multipass_thread(line, line_num)
        else:
            self._read_thread_parameters(line)

    def _read_thread_parameters(self, line):
        """G76 P(m)(r)(a) Q(dmin) R(d): what the passes of the next thread are made of."""
        packed = line.value('P')
        if packed is not None:
            # Six digits with the leading zeros dropped on the way in, so
            # P011060 arrives as 11060: m finishing passes, r run-out in tenths
            # of the lead, a tool angle. The manual allows m from 1 to 99 and
            # the linter reports 00; it is drawn as one finishing pass.
            digits = f"{int(packed):06d}"[-6:]
            self.thread_finishes = max(int(digits[0:2]), 1)
            self.thread_runout = int(digits[2:4])
        minimum = self._mm(line, 'Q')
        if minimum is not None:
            self.thread_min_depth = minimum
        allowance = self._mm(line, 'R')
        if allowance is not None:
            self.thread_allowance = allowance

    def _expand_multipass_thread(self, line, line_num):
        """G76 X Z R P Q F: the thread, as every pass it takes.

        Each pass is what a G92 block is: feed in to its depth, cut the thread,
        retract, return. The tool ends where it began, so the position stays.
        """
        start_x, start_z = self.x, self.z
        x_word, u_word = line.value('X'), line.value('U')
        z_word, w_word = line.value('Z'), line.value('W')
        # X and Z are absolute, U and W are measured from where the cycle starts.
        end_x = x_word if x_word is not None else start_x + (u_word or 0.0)
        end_z = z_word if z_word is not None else start_z + (w_word or 0.0)

        height = self._mm(line, 'P')       # thread height, a radius
        first = self._mm(line, 'Q')        # depth of the first pass, a radius
        taper = self._mm(line, 'R') or 0.0  # radius difference start to end
        lead = line.value('F')

        bad_height = height is None or height <= 0.0
        bad_first = first is None or first <= 0.0
        if bad_height:
            self._warn(line_num, 'CYCLE_NO_DEPTH',
                       'G76 without a thread height (P) — nothing to cut', depth_word=('G76', 'P'))
        if bad_first:
            self._warn(line_num, 'CYCLE_NO_DEPTH',
                       'G76 without a first depth of cut (Q) — nothing to cut', depth_word=('G76', 'Q'))
        if bad_height or bad_first:
            return
        if end_x == start_x or end_z == start_z:
            self._warn(line_num, 'CYCLE_NO_PASS',
                       'G76 without a thread to cut — X and Z end where they start')
            return
        if self.thread_allowance >= height:
            # B-64604EN-1/01, 4.2.7: the allowance d must be smaller than the
            # height k. Otherwise nothing is left to rough, and the first pass
            # would cut the whole height at once.
            self._warn(line_num, 'THREAD_ALLOWANCE',
                       f'G76: the finishing allowance ({self.thread_allowance:g} mm, R of the '
                       f'first block) is not smaller than the thread height ({height:g} mm, P) '
                       '— the whole height would be cut in one pass')

        depths, complete = thread_depths(height, first, self.thread_allowance,
                                         self.thread_min_depth, self.thread_finishes)
        if not complete:
            self._warn(line_num, 'CYCLE_TOO_MANY_PASSES',
                       f'G76 would take more than {THREAD_PASS_LIMIT} passes — '
                       'only that many are drawn; check P and Q')

        for kind, start, end in thread_moves((start_x, start_z), (end_x, end_z), depths,
                                              height, taper, lead, self.thread_runout):
            self._record_move(kind, start, end, line_num)

    # --- Peck grooving and drilling (G74, G75) ---------------------------------
    #
    #     G75 R(e)                            G74 R(e)
    #     G75 X(U) Z(W) P(di) Q(dk) R(dd) F   G74 X(U) Z(W) P(di) Q(dk) R(dd) F
    #
    # G75 pecks in X: from the start point it feeds di at a time towards the
    # groove bottom, with a return of e after each peck to break the chip,
    # goes back out to the start diameter at the bottom, steps dk along Z and
    # pecks again, until it has cut at the end Z. G74 is the same turned
    # through 90 degrees: it pecks dk at a time along Z -- a groove in the
    # face, or without X a deep hole on the centre line -- and steps di in X.
    # Either way the tool ends where it began.
    #
    # From the 0i-F lathe manual (B-64604EN-1/01, 4.2.5 and 4.2.6): di and
    # dk are radii and take no decimal point, so they are in thousandths of a
    # millimetre; e is modal and comes from parameter 5139 when no first
    # block sets it -- one parameter for both cycles, so one value here too;
    # the return after a peck and the step to the next plunge are rapids, and
    # the last peck and the last step are shortened so they end on the
    # programmed point. Not drawn: the relief dd at the bottom, whose
    # direction the manual gives only for a hole on the centre line. The
    # width of the tool is not drawn either; like every other path this is
    # the path of the point the tool is set on. Not checked on the machine.

    # How each cycle lies on the axes (0 is X, 1 is Z): the axis it pecks
    # along, the word that is the peck and the word that is the step.
    _PECK_CYCLES = {
        75: {'along': 0, 'peck_word': 'P', 'step_word': 'Q', 'cut': 'groove'},
        74: {'along': 1, 'peck_word': 'Q', 'step_word': 'P', 'cut': 'hole or groove'},
    }
    _AXIS_NAMES = ('X', 'Z')

    def _read_peck_cycle(self, line, code, line_num):
        """The block with an end point cuts; the other sets the return."""
        if any(line.value(letter) is not None for letter in 'XUZW'):
            self._expand_peck_cycle(line, code, line_num)
        else:
            retract = self._mm(line, 'R')
            if retract is not None:
                self.groove_retract = abs(retract)

    def _expand_peck_cycle(self, line, code, line_num):
        """G74/G75 X Z P Q F: every peck and every step the cycle takes."""
        layout = self._PECK_CYCLES[code]
        name = f'G{code}'
        start = (self.x, self.z)
        x_word, u_word = line.value('X'), line.value('U')
        z_word, w_word = line.value('Z'), line.value('W')
        # X and Z are absolute, U and W are measured from where the cycle
        # starts. Without a word for the step axis it is one plunge where the
        # tool stands.
        end = (x_word if x_word is not None else start[0] + (u_word or 0.0),
               z_word if z_word is not None else start[1] + (w_word or 0.0))
        along = layout['along']           # the axis the pecks go along
        across = 1 - along                # the axis the steps go along
        peck = self._mm(line, layout['peck_word'])
        step = self._mm(line, layout['step_word'])

        if end[along] == start[along]:
            self._warn(line_num, 'CYCLE_NO_PASS',
                       f"{name} without a {layout['cut']} to cut — "
                       f"{self._AXIS_NAMES[along]} ends where it starts")
            return
        if peck is None or peck <= 0.0:
            self._warn(line_num, 'CYCLE_NO_DEPTH',
                       f"{name} without a depth of cut per peck ({layout['peck_word']}) "
                       "— nothing to cut", depth_word=(name, layout['peck_word']))
            return
        width = abs(end[across] - start[across]) / AXIS_SCALE[across]
        if width > 0.0 and (step is None or step <= 0.0):
            article = 'an' if across == 0 else 'a'
            self._warn(line_num, 'CYCLE_NO_PASS',
                       f"{name} with {article} {self._AXIS_NAMES[across]} move but no step "
                       f"along it ({layout['step_word']}) — nothing to cut")
            return

        depth = abs(end[along] - start[along]) / AXIS_SCALE[along]
        peck_count = math.ceil(depth / peck - 1e-9)
        plunge_count = math.ceil(width / step - 1e-9) + 1 if width > 0.0 else 1
        if peck_count * plunge_count > GROOVE_PECK_LIMIT:
            self._warn(line_num, 'CYCLE_TOO_MANY_PASSES',
                       f'{name} would take more than {GROOVE_PECK_LIMIT} pecks — '
                       'only that many are drawn; check P and Q')

        for kind, a, b in peck_moves(start, end, along, peck, step, self.groove_retract,
                                     peck_count, plunge_count):
            self._record_move(kind, a, b, line_num)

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
            self._compensated.append(path)

    def _center_from_r(self, r1, z1, r2, z2, r_word, clockwise, line_num):
        """Arc centre from an R word, in radius space.

        Fanuc convention: a positive R selects the arc of 180 degrees or less,
        a negative R the one greater than 180. Returns (cr, cz, radius), or
        None when no circle of that radius passes through both endpoints — in
        which case a warning has been recorded rather than a silent null arc.
        """
        radius = abs(r_word)
        dr = r2 - r1
        dz = z2 - z1
        chord = math.hypot(dr, dz)
        if chord < 1e-9:
            self._warn(line_num, 'ARC_R_ZERO_CHORD',
                       'R arc needs two distinct endpoints; a full circle needs I/K')
            return None

        half_chord = chord / 2.0
        if radius < half_chord - 1e-9:
            self._warn(line_num, 'ARC_R_TOO_SMALL',
                       f'R{r_word:g} is below half the chord ({half_chord:.4f} mm) — '
                       'no arc of that radius reaches both endpoints')
            return None

        # Distance from chord midpoint to centre.
        height = math.sqrt(max(radius * radius - half_chord * half_chord, 0.0))
        # Which of the two candidate centres. The centre of curvature lies to
        # the left of the direction of travel for a counter-clockwise arc and
        # to the right for a clockwise one; a negative R picks the other one,
        # which is the same circle traversed the long way round.
        #
        # Left is the left of the picture the control draws -- see
        # left_normal. Taking the normal in the (X, Z) plane instead mirrors
        # it, and mirroring puts every R arc on the wrong side of its chord:
        # a hemisphere on the face came out as a hollow, and the I/K form of
        # the same arc disagreed with the R form.
        nr, nz = left_normal(dr, dz, chord)
        side = (-1.0 if clockwise else 1.0) * (-1.0 if r_word < 0 else 1.0)

        cr = (r1 + r2) / 2.0 + side * height * nr
        cz = (z1 + z2) / 2.0 + side * height * nz
        return cr, cz, radius

    def _hits_chuck(self, x1, z1, x2, z2) -> bool:
        return hits_chuck(x1, z1, x2, z2, self.chuck_z, self.chuck_diameter)

    def _sample_arc(self, arc):
        """The arc as a list of points, both ends included, in travel order."""
        return sample_arc(arc, self.ARC_SAMPLE_STEPS)
