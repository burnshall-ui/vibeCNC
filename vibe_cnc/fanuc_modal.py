"""FANUC system A modal groups and repeated one-block cycle targets."""

from dataclasses import dataclass

from .fanuc_blocks import Block
from .ir import Point

BOX_MODES = ('G90', 'G92', 'G94')
_MOTION = frozenset({0, 1, 2, 3, 32, 90, 92, 94})
# The cycles of the drilling group that are simulated.
DRILLING = frozenset({83, 84})


def motion_after(block: Block, mode: str) -> str:
    """The motion mode this block runs in: its own last one, or the one in force."""
    return next((f'G{g:02d}' for g in reversed(block.g_codes) if g in _MOTION), mode)


def compensation_after(block: Block, comp: str) -> str:
    """The compensation this block runs with: its own last one, or the one in force."""
    return next((f'G{g}' for g in reversed(block.g_codes) if g in (40, 41, 42)), comp)


@dataclass
class ModalState:
    """One execution context. Unspecified display groups start unknown."""

    mode: str = 'G00'
    # The drilling cycle in force, or None. A group of its own: it runs beside
    # the motion mode, which is there again after G80. G00, G01 and the rest of
    # the motion modes end it too.
    drill: str | None = None
    comp: str = 'G40'
    plane: str | None = None
    units: str | None = None
    feed_mode: str | None = None
    css: str | None = None
    wcs: str | None = None
    spindle: str | None = None
    tool: int = 0
    s: int = 0
    s_max: int = 0
    f: float = 0.0
    cycle_x: float | None = None
    cycle_z: float | None = None
    cycle_taper: float = 0.0

    def apply_g(self, g: int):
        """One-shot calls leave group 01 in force."""
        if g in _MOTION or g == 80:
            self.drill = None
        elif g in DRILLING:
            self.drill = f'G{g}'
        if g in (0, 1, 2, 3, 32):
            self.mode = f'G{g:02d}'
        elif g in (90, 92, 94):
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
        elif g in (40, 41, 42):
            self.comp = f'G{g}'

    def motion_for(self, block: Block) -> str:
        """What the X and Z of this block mean before its own motion code:
        the cycle while drilling or tapping, else the motion mode."""
        codes = [g for g in block.g_codes if g in _MOTION or g == 80 or g in DRILLING]
        if not codes:
            return self.drill or self.mode
        return f'G{codes[-1]}' if codes[-1] in DRILLING else self.mode

    def apply_auxiliary(self, line: Block, tool_format) -> bool:
        """Apply F/S/M/T and report an explicit tool call, even a repeated one."""
        feed = line.value('F')
        if feed is not None:
            self.f = feed
        speed = line.speed
        if speed is not None:
            if 50 in line.g_codes:
                self.s_max = speed
            else:
                self.s = speed
        for m in line.m_codes:
            if m in (3, 4, 5):
                self.spindle = f'M{m:02d}'
        digits = line.text(tool_format.address)
        if not digits or not digits.isdigit():
            return False
        self.tool = tool_format.station(digits)
        return True

    def box_target(self, line: Block, start: Point) -> Point:
        """Retain omitted axes. Increments refer to the cycle start each time."""
        x, z = line.target(start)
        if line.has_x:
            self.cycle_x = x
        if line.has_z:
            self.cycle_z = z
        taper = line.value('R')
        if taper is not None:
            self.cycle_taper = taper
        return (x if self.cycle_x is None else self.cycle_x,
                z if self.cycle_z is None else self.cycle_z)

    def snapshot(self) -> dict:
        """Capture the display fields without retaining mutable cycle state."""
        return {'motion': self.mode, 'drill': self.drill, 'plane': self.plane, 'units': self.units,
                'comp': self.comp, 'feed_mode': self.feed_mode, 'css': self.css,
                'wcs': self.wcs, 'spindle': self.spindle, 'tool': self.tool,
                's': self.s, 's_max': self.s_max, 'f': self.f}
