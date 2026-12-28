"""Translate the FANUC modal snapshot into values for the position display."""

from .readout import ReadoutState


CODE_ORDER = ('motion', 'drill', 'plane', 'units', 'comp', 'feed_mode', 'css', 'wcs', 'spindle')
MOVE_CODES = {'rapid': 'G00', 'cut': 'G01', 'finish': 'G01', 'thread': 'G32'}
MOTION_CODES = {'G00', 'G01', 'G02', 'G03', 'G32', 'G90', 'G92', 'G94'}


def readout_state(modal, move=None):
    modal = dict(modal or {})
    if move in MOVE_CODES:
        modal['motion'] = MOVE_CODES[move]
    motion = modal.get('motion')
    spindle = modal.get('spindle')
    return ReadoutState(
        station=modal.get('tool') or 0,
        speed=modal.get('s') or 0,
        rpm_limit=modal.get('s_max') or 0,
        surface_speed=modal.get('css') == 'G96',
        spindle_running=(spindle != 'M05') if spindle else None,
        feed=modal.get('f') or 0,
        feed_per_rev=modal.get('feed_mode') != 'G98',
        rapid=motion == 'G00',
        unit='in' if modal.get('units') == 'G20' else 'mm',
        codes=tuple(modal[k] for k in CODE_ORDER if modal.get(k)),
        motion_label=motion if motion in MOTION_CODES else '',
    )
