"""The front drilling and tapping cycles G83 and G84, without parser or tool state.

    G83 X(U)_ C(H)_ Z(W)_ R_ P_ Q_ F_ K_
    G84 X(U)_ C(H)_ Z(W)_ R_ P_ Q_ F_ K_
    X_ C90.                                  the next hole, same data
    G80                                      or G00, G01 ... end it

From B-64604EN-1/01, 4.3 to 4.4.2, for the 0i-F with G-code system A; not
checked on the machine. The drill goes to X at the level it stands on, at
rapid to point R, at feed to the bottom, and at rapid back to that level. A
tap comes back to point R at feed, turning the other way, and only then at
rapid.

- R is the way from the start level to point R, with its sign. It is no Z
  position: from Z5, R-3. is Z2 and R2. is Z7.
- Z is the bottom; W counts from point R.
- Z and R stay in force for the next hole. Q does not: a block without it
  drills in one go.
- K repeats, which with U makes a row of holes. K0 only stores the data.

Between two pecks the control backs off, either a little or right out to
point R. Bit 2 of parameter 5101 says which and other parameters how far, so
the pecks are drawn one after the other without it. The way is the same line.
The C axis turns the part under the drill and does not show in this view.
"""

import math
from dataclasses import dataclass

from .fanuc_blocks import Block
from .fanuc_cycle_calls import CycleCalls
from .ir import Point

# More pecks in one block than this is a slip, as for a groove.
PECK_LIMIT = 1000
# A block that carries one of these drills. M, S or F alone do not.
_TRIGGERS = "XUZWCHR"


@dataclass
class DrillCycle:
    """The data in force since the G83 or G84. Dropped when the cycle ends."""

    bottom: tuple[str, float] | None = None     # ('Z', position) or ('W', way from point R)
    retract: float = 0.0                        # start level to point R
    pecked: bool = False                        # a hole before this one had a Q
    way: float = 0.0                            # the hole before ran towards -Z or +Z

    @staticmethod
    def drills(line: Block) -> bool:
        return any(line.text(letter) is not None for letter in _TRIGGERS)

    def moves(self, code: str, line: Block, start: Point, warn) -> tuple[list, float]:
        """The moves of this block as (kind, start, end), and the X they end at."""
        feed = "thread" if code == "G84" else "cut"
        for letter in "WZ":                     # Z wins where a block has both
            value = line.value(letter)
            if value is not None:
                self.bottom = letter, value
        retract = line.value("R")
        if retract is not None:
            self.retract = retract

        x, level = start
        repeats = line.value("K")
        repeats = 1 if repeats is None else max(int(repeats), 0)
        if repeats == 0:
            return [], x
        if self.bottom is None:
            warn(line.line, "CYCLE_NO_PASS", f"{code} without the bottom of the hole (Z or W). Nothing drawn.")
            return [], line.target(start)[0]

        point_r = level + self.retract
        word, value = self.bottom
        bottom = value if word == "Z" else point_r + value
        depth = abs(bottom - point_r)
        down = bottom - level
        if depth < 1e-9 or (bottom - point_r) * down <= 0:
            warn(line.line, "CYCLE_NO_PASS",
                 f"{code}: R{self.retract:g} from Z{level:g} puts point R at Z{point_r:g}, which is not in "
                 f"front of the bottom at Z{bottom:g}. Nothing drawn.")
            return [], line.target(start)[0]
        if self.way * down < 0:
            warn(line.line, "DRILL_STILL_ON",
                 f"{code} is still in force: Z{bottom:g} is the bottom of another hole here, not a move away. "
                 "End the cycle with G80 or G00 first.")
        elif self.retract * down < 0:
            warn(line.line, "DRILL_R_AWAY",
                 f"{code}: R{self.retract:g} counts from the start level Z{level:g}, so point R is at "
                 f"Z{point_r:g}, further from the hole. R is the way to point R with its sign, not a "
                 "Z position.")
        self.way = down
        count, peck = self._pecks(code, line, depth, warn)
        step = math.copysign(peck, bottom - point_r)
        levels = [point_r + step * n for n in range(1, count)] + [bottom]
        drawn = min(repeats, max(PECK_LIMIT // len(levels), 1))
        if drawn < repeats:
            warn(line.line, "CYCLE_TOO_MANY_PASSES",
                 f"{code} repeats {repeats} times. Only the first {drawn} are drawn; check K.")

        absolute, along = line.value("X"), line.value("U") or 0.0
        found = []
        for n in range(drawn):
            hole = absolute if absolute is not None else start[0] + along * (n + 1)
            found.append(("rapid", (x, level), (hole, level)))
            found.append(("rapid", (hole, level), (hole, point_r)))
            for begin, end in zip([point_r] + levels, levels):
                found.append((feed, (hole, begin), (hole, end)))
            out = bottom
            if feed == "thread":
                found.append((feed, (hole, bottom), (hole, point_r)))
                out = point_r
            found.append(("rapid", (hole, out), (hole, level)))
            x = hole
        return found, absolute if absolute is not None else start[0] + along * repeats

    def _pecks(self, code, line, depth, warn) -> tuple[int, float]:
        """How many cuts make the hole, and how deep each of them is."""
        peck = CycleCalls._mm(line, "Q")
        if peck is None:
            if self.pecked:
                warn(line.line, "DRILL_Q_MISSING",
                     f"{code}: this hole has no Q, which does not carry over from the one before. The "
                     "control makes it in one go.")
            return 1, depth
        self.pecked = True
        if peck <= 0.0:
            warn(line.line, "CYCLE_NO_DEPTH", f"{code} with a peck (Q) of zero or below. Drawn in one go.")
            return 1, depth
        count = math.ceil(depth / peck - 1e-9)
        if count > PECK_LIMIT:
            warn(line.line, "CYCLE_TOO_MANY_PASSES",
                 f"{code} would take {count} pecks. Drawn in one go; check Q, which is in 0.001 mm "
                 "without a decimal point.")
            return 1, depth
        return count, peck
