"""Format controller-normalized state for the lathe position display."""

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class ReadoutState:
    """Speed and feed in the programmed unit system, tool position in IR millimetres."""

    station: int = 0
    speed: float = 0
    rpm_limit: float = 0
    surface_speed: bool = False
    spindle_running: bool | None = None
    feed: float = 0
    feed_per_rev: bool = True
    rapid: bool = False
    unit: str = "mm"
    codes: tuple[str, ...] = ()
    motion_label: str = ""

    def rpm(self, diameter):
        if self.spindle_running is False or self.speed <= 0:
            return None
        if not self.surface_speed:
            return float(self.speed)
        diameter = abs(diameter or 0)
        if diameter <= 1e-9:
            return self.rpm_limit if self.rpm_limit > 0 else None
        # Surface speed is m/min for mm input or ft/min for inch input.
        factor = 304.8 if self.unit == "in" else 1000
        rpm = factor * self.speed / (math.pi * diameter)
        return min(rpm, self.rpm_limit) if self.rpm_limit > 0 else rpm

    def feed_per_minute(self, rpm):
        if self.feed <= 0:
            return None
        if self.feed_per_rev:
            return self.feed * rpm if rpm else None
        return self.feed


def format_readout(state, x, z, tool, tool_format):
    rpm = state.rpm(x)
    speed = ''
    if state.speed:
        speed_unit = '/min'
        if state.surface_speed:
            speed_unit = 'ft/min' if state.unit == 'in' else 'm/min'
        speed = f"{state.speed} {speed_unit}"
    speed_actual = ''
    if state.spindle_running is False:
        speed_actual = 'stopped'
    elif state.spindle_running and rpm:
        speed_actual = f"SACT {rpm:,.0f} /min".replace(",", " ")

    feed = feed_actual = ''
    if state.rapid:
        feed = 'rapid'
    elif state.feed > 0:
        feed = f"{state.feed:g} {state.unit}/{'rev' if state.feed_per_rev else 'min'}"
        minute = state.feed_per_minute(rpm)
        if state.feed_per_rev and minute is not None:
            feed_actual = f"ACT.F {minute:.0f} {state.unit}/min"

    return {
        'x': '' if x is None else f"{x:.3f}".replace('-', '−'),
        'z': '' if z is None else f"{z:.3f}".replace('-', '−'),
        'tool': tool_format.label(state.station) if state.station else '',
        'tool_name': str((tool or {}).get('name') or '') if state.station else '',
        'speed': speed, 'speed_actual': speed_actual,
        'feed': feed, 'feed_actual': feed_actual, 'codes': list(state.codes),
    }


# Historical entry points accept raw modal dictionaries from the default control.
def _default_state(modal, move=None):
    from .controls import DEFAULT_PROFILE
    return DEFAULT_PROFILE.readout_state(modal, move)


def spindle_rpm(modal, x):
    return _default_state(modal).rpm(x)


def feed_per_minute(modal, rpm):
    return _default_state(modal).feed_per_minute(rpm)


def active_codes(modal):
    return list(_default_state(modal).codes)


def readout(modal, x, z, tool=None, move=None, *, tool_format=None):
    from .controls import DEFAULT_TOOL_FORMAT
    return format_readout(_default_state(modal, move), x, z, tool, tool_format or DEFAULT_TOOL_FORMAT)
