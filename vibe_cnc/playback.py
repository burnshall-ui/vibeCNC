"""Program playback, timing and tool lookup without Qt."""

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from itertools import groupby
from typing import Literal

from .ir import Point, ProgramAnalysis, ToolChange, Toolpath

LINE_MS = 200
SINGLE_BLOCK_MS = 500
CYCLE_MOVE_MS = 80
CYCLE_MAX_TICKS = 80
GLIDE_SHARE = 0.9


def tool_at(line, changes):
    """Last tool at or before line in sorted (line, tool) pairs, or 0."""
    end = bisect_right(changes, line, key=lambda pair: pair[0])
    return changes[end - 1][1] if end else 0


class ToolChangeIndex:
    """One tool lookup shared by the rendered tool, path colours and stock."""

    def __init__(self, path: Toolpath):
        self.changes = sorted(path.tool_changes, key=lambda change: change.line)
        self.lines = tuple(change.line for change in self.changes)

    def change_at(self, line: int) -> ToolChange | None:
        """The latest tool change, including blocks with no movement."""
        end = bisect_right(self.lines, line)
        return self.changes[end - 1] if end else None

    def at(self, line: int) -> int:
        change = self.change_at(line)
        return change.tool if change else 0


class PlaybackIndex:
    """Moves are in source order. A cycle's moves all share its call line."""

    def __init__(self, path: Toolpath):
        self.moves = path.moves
        self.lines = tuple(move.line for move in path.moves)
        self.tools = ToolChangeIndex(path)

    def indices(self, line: int) -> range:
        """Zero-based indices of the moves in a one-based source line."""
        return range(bisect_left(self.lines, line), bisect_right(self.lines, line))

    def line_end(self, line: int) -> Point | None:
        """Cursor position after this line, including arcs and entire cycles."""
        span = self.indices(line)
        if span:
            return self.moves[span.stop - 1].end
        change = self.tools.change_at(line)
        return change.at if change and change.line == line else None

    def reached(self, line: int | None, step: int | None = None) -> int:
        """Move count at the requested position, including any pending glide."""
        if line is None:
            return len(self.lines)
        if step is None:
            return bisect_right(self.lines, line)
        span = self.indices(line)
        return min(span.start + max(step, 0), span.stop)

    def position(self, count: int) -> tuple[int, int]:
        """Source line and step at a timeline boundary. Zero precedes line one."""
        if count <= 0 or not self.lines:
            return 0, 0
        count = min(count, len(self.lines))
        line = self.lines[count - 1]
        return line, count - bisect_left(self.lines, line)

    def weights(self) -> list[float]:
        """One timeline stretch per move, shorter for moves in a cycle."""
        weights = []
        for _, group in groupby(self.lines):
            count = sum(1 for _ in group)
            weights.extend([CYCLE_MOVE_MS / LINE_MS if count > 1 else 1.] * count)
        return weights


@dataclass(frozen=True)
class PlaybackFrame:
    """One display update. A missing step shows the entire source line."""
    line: int
    step: int | None = None
    interval_ms: int = 0
    glide_ms: int = 0
    reason: Literal['pause', 'optional', 'single', 'end', 'eof', 'incomplete'] | None = None
    code: str | None = None


class PlaybackController:
    """Advance through a completed parse without a clock or a rendering backend.

    current_line counts completed source rows. During a cycle, move counts
    movements already played in the next row. shown_line is one-based, or
    zero before playback. Pausing preserves all three.
    """

    def __init__(self):
        self.speed = 1.0
        self.load(ProgramAnalysis())

    def load(self, analysis: ProgramAnalysis, index: PlaybackIndex | None = None):
        self.analysis = analysis
        self.index = index if index is not None else PlaybackIndex(analysis.toolpath)
        # Keep the editor's last empty row even when splitlines() omits it.
        self.lines = tuple(line.strip() for line in (analysis.source or '').split('\n'))
        # Rows without a word of code: comments, empty ones and the tape mark.
        self._silent = frozenset(block.line for block in analysis.blocks
                                 if not getattr(block, 'code', '-').strip('% \t'))
        self.reset()

    def reset(self):
        self.state = 'STOPPED'
        self.current_line = 0
        self.move = 0
        self.shown_line = 0

    def start(self):
        self.state = 'RUNNING'

    def pause(self):
        if self.state == 'RUNNING':
            self.state = 'PAUSED'

    def set_speed(self, speed: float):
        if speed <= 0:
            raise ValueError('Playback speed must be positive')
        self.speed = speed

    def line_interval(self, single_block=False) -> int:
        return int((SINGLE_BLOCK_MS if single_block else LINE_MS) / self.speed)

    def cycle_interval(self) -> int:
        return int(CYCLE_MOVE_MS / self.speed)

    def interval(self, single_block=False) -> int:
        if self.move and not single_block:
            return self.cycle_interval()
        return self.line_interval(single_block)

    def modal_at(self, line: int):
        """Modal state of this row, falling back to the last executed row."""
        return self.analysis.modal_at(line)

    def seek(self, count: int) -> PlaybackFrame | None:
        """Land after count moves. The next tick continues from that boundary."""
        if not self.index.lines:
            return None
        if self.state == 'STOPPED':
            self.state = 'PAUSED'
        line, step = self.index.position(count)
        self.shown_line = line
        if step < len(self.index.indices(line)):
            self.current_line, self.move = line - 1, step
            return PlaybackFrame(line, step)
        self.current_line, self.move = line, 0
        return PlaybackFrame(line)

    def step(self, *, single_block=False, optional_stop=False) -> PlaybackFrame | None:
        """Play one tick. Only the last tick of a block can trigger its stop."""
        if self.state != 'RUNNING':
            return None

        # P/Q contour rows are already included in the cycle's own path.
        line = self.current_line + 1
        while (line in self.analysis.toolpath.skipped
               # One press, one block: stopping at every line of the heading
               # looked as if the keys did nothing.
               or single_block and line in self._silent):
            line += 1
        limit = self.analysis.limit
        if limit is not None and line >= limit.stop_before:
            self.reset()
            return PlaybackFrame(0, reason='incomplete')
        if line > len(self.lines):
            self.reset()
            return PlaybackFrame(0, reason='eof')

        self.shown_line = line
        self.current_line = line - 1
        moves = len(self.index.indices(line))
        step = None
        if moves > 1 and not single_block:
            # Group long cycles into at most CYCLE_MAX_TICKS display updates.
            stride = (moves + CYCLE_MAX_TICKS - 1) // CYCLE_MAX_TICKS
            step = min(self.move + stride, moves)
            if step < moves:
                self.move = step
                tick = self.cycle_interval()
                return PlaybackFrame(line, step, tick, int(tick * GLIDE_SHARE))

        self.current_line, self.move = line, 0
        tick = self.line_interval(single_block)
        stop = self.analysis.stops.get(line)
        reason = code = None
        if stop and stop.kind == 'end':
            reason, code = stop.kind, stop.code
            self.reset()
        elif stop and (stop.kind == 'pause' or optional_stop):
            reason, code = stop.kind, stop.code
            self.pause()
        elif single_block:
            reason = 'single'
            self.pause()
        return PlaybackFrame(line, step, tick, int(tick * GLIDE_SHARE), reason, code)
