"""Translate between source lines, cycle steps and the timeline without Qt."""

from bisect import bisect_left, bisect_right

from .ir import Toolpath


class PlaybackIndex:
    """Moves are in source order. A cycle's moves all share its call line."""

    def __init__(self, path: Toolpath):
        self.lines = tuple(move.line for move in path.moves)

    def indices(self, line: int) -> range:
        """Zero-based indices of the moves in a one-based source line."""
        return range(bisect_left(self.lines, line), bisect_right(self.lines, line))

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
