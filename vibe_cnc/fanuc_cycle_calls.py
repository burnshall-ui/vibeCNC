"""Decode FANUC two-block drilling, grooving and threading cycles."""

import math
from dataclasses import dataclass

from .fanuc_blocks import Block
from .fanuc_cycles import (
    AXIS_SCALE,
    GROOVE_PECK_LIMIT,
    THREAD_PASS_LIMIT,
    peck_moves,
    thread_depths,
    thread_moves,
)
from .ir import Point


@dataclass
class CycleCalls:
    """G74/G75 share a retract. G76 keeps its own setup until changed."""

    thread_finishes: int = 1
    thread_runout: int = 0
    thread_min_depth: float = 0.0
    thread_allowance: float = 0.0
    groove_retract: float = 0.0

    def moves(self, line: Block, code: int, start: Point, warn):
        """Setup blocks change parameters. Cutting blocks return to start."""
        if code not in (74, 75, 76):
            raise ValueError(f"Unsupported cycle G{code}")
        if line.has_x or line.has_z:
            if code == 76:
                return self._thread(line, start, warn)
            return self._peck(line, code, start, warn)
        if code == 76:
            self._read_thread_parameters(line)
        else:
            retract = self._mm(line, "R")
            if retract is not None:
                self.groove_retract = abs(retract)
        return ()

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
        return float(text) if "." in text else float(text) / 1000.0

    def _read_thread_parameters(self, line):
        """G76 P(m)(r)(a) Q(dmin) R(d): what the passes of the next thread are made of."""
        packed = line.value("P")
        if packed is not None:
            # Six digits with the leading zeros dropped on the way in, so
            # P011060 arrives as 11060: m finishing passes, r run-out in tenths
            # of the lead, a tool angle. The manual allows m from 1 to 99 and
            # the linter reports 00; it is drawn as one finishing pass.
            digits = f"{int(packed):06d}"[-6:]
            self.thread_finishes = max(int(digits[0:2]), 1)
            self.thread_runout = int(digits[2:4])
        minimum = self._mm(line, "Q")
        if minimum is not None:
            self.thread_min_depth = max(minimum, 0.0)
        allowance = self._mm(line, "R")
        if allowance is not None:
            self.thread_allowance = max(allowance, 0.0)

    def _thread(self, line, start, warn):
        line_num = line.line
        start_x, start_z = start
        end_x, end_z = line.target(start)
        height = self._mm(line, "P")  # thread height, a radius
        first = self._mm(line, "Q")  # depth of the first pass, a radius
        taper = self._mm(line, "R") or 0.0  # radius difference start to end
        lead = line.value("F")

        bad_height = height is None or height <= 0.0
        bad_first = first is None or first <= 0.0
        if bad_height:
            warn(
                line_num,
                "CYCLE_NO_DEPTH",
                "G76 without a thread height (P) — nothing to cut",
                depth_word=("G76", "P"),
            )
        if bad_first:
            warn(
                line_num,
                "CYCLE_NO_DEPTH",
                "G76 without a first depth of cut (Q) — nothing to cut",
                depth_word=("G76", "Q"),
            )
        if bad_height or bad_first:
            return
        if end_x == start_x or end_z == start_z:
            warn(
                line_num,
                "CYCLE_NO_PASS",
                "G76 without a thread to cut — X and Z end where they start",
            )
            return
        if self.thread_allowance >= height:
            # B-64604EN-1/01, 4.2.7: the allowance d must be smaller than the
            # height k. Otherwise nothing is left to rough, and the first pass
            # would cut the whole height at once.
            warn(
                line_num,
                "THREAD_ALLOWANCE",
                f"G76: the finishing allowance ({self.thread_allowance:g} mm, R of the "
                f"first block) is not smaller than the thread height ({height:g} mm, P) "
                "— the whole height would be cut in one pass",
            )

        depths, complete = thread_depths(
            height, first, self.thread_allowance, self.thread_min_depth, self.thread_finishes
        )
        if not complete:
            warn(
                line_num,
                "CYCLE_TOO_MANY_PASSES",
                f"G76 would take more than {THREAD_PASS_LIMIT} passes — "
                "only that many are drawn; check P and Q",
            )

        yield from thread_moves(
            start, (end_x, end_z), depths, height, taper, lead, self.thread_runout
        )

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
        75: {"along": 0, "peck_word": "P", "step_word": "Q", "cut": "groove"},
        74: {"along": 1, "peck_word": "Q", "step_word": "P", "cut": "hole or groove"},
    }
    _AXIS_NAMES = ("X", "Z")

    def _peck(self, line, code, start, warn):
        line_num = line.line
        layout = self._PECK_CYCLES[code]
        name = f"G{code}"
        end = line.target(start)
        along = layout["along"]  # the axis the pecks go along
        across = 1 - along  # the axis the steps go along
        peck = self._mm(line, layout["peck_word"])
        step = self._mm(line, layout["step_word"])

        if end[along] == start[along]:
            warn(
                line_num,
                "CYCLE_NO_PASS",
                f"{name} without a {layout['cut']} to cut — "
                f"{self._AXIS_NAMES[along]} ends where it starts",
            )
            return
        if peck is None or peck <= 0.0:
            warn(
                line_num,
                "CYCLE_NO_DEPTH",
                f"{name} without a depth of cut per peck ({layout['peck_word']}) — nothing to cut",
                depth_word=(name, layout["peck_word"]),
            )
            return
        width = abs(end[across] - start[across]) / AXIS_SCALE[across]
        if width > 0.0 and (step is None or step <= 0.0):
            article = "an" if across == 0 else "a"
            warn(
                line_num,
                "CYCLE_NO_PASS",
                f"{name} with {article} {self._AXIS_NAMES[across]} move but no step "
                f"along it ({layout['step_word']}) — nothing to cut",
            )
            return

        depth = abs(end[along] - start[along]) / AXIS_SCALE[along]
        peck_count = math.ceil(depth / peck - 1e-9)
        plunge_count = math.ceil(width / step - 1e-9) + 1 if width > 0.0 else 1
        if peck_count * plunge_count > GROOVE_PECK_LIMIT:
            warn(
                line_num,
                "CYCLE_TOO_MANY_PASSES",
                f"{name} would take more than {GROOVE_PECK_LIMIT} pecks — "
                "only that many are drawn; check P and Q",
            )

        yield from peck_moves(
            start, end, along, peck, step, self.groove_retract, peck_count, plunge_count
        )
