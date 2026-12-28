# tool_shape.py — what a tool looks like, from the ISO codes in tools.json,
# free of GUI dependencies.
#
# The simulation draws the insert and its holder where the tool is, and the
# stock model wants to know how far the insert clears the surface behind its
# tip. Neither is in the tool table as such, but most turning tools carry
# their ISO codes there:
#
#   holder  ISO 5608, e.g. PCLNR2525: clamping (P lever), insert shape (C),
#           holder style, which fixes the approach angle (L = 95 degrees),
#           clearance (N), hand (R), shank height and width (25 x 25).
#           A boring bar carries its size in front instead, ISO 6261:
#           A12M-SCLCR06 is a steel bar of 12 mm, 150 long (M), for an
#           insert of size 06.
#   insert  ISO 1832, the start of the tool's name, e.g. CNMG12...: shape
#           (C, an 80 degree rhombus), clearance, tolerance, type, then the
#           cutting edge length in mm (12).
#
# Only the letters whose angle is certain are listed. Anything else -- a
# facing style, a round insert, no codes at all -- gives no shape, and the
# simulation falls back on a ring for the tool and a square shoulder for the
# stock: drawing a guess would look like knowledge.
#
# A simple grooving or parting tool has no ISO code to read; its width in
# tools.json is what it cuts, and stock_model says how it is set. Its blade is
# drawn that wide; how far it reaches and the holder are only a picture.
#
# Geometry is in millimetres, (dz, dr) from the programmed point: Z along the
# axis, r the radius (not the diameter). The programmed point is the
# imaginary tool nose, where the tangents along Z and along X to the nose
# radius meet; tool_data.NOSE_OFFSETS says on which side of it the insert
# lies, and that side is where everything here is drawn.
import math
import re
from dataclasses import dataclass

from .tool_data import NOSE_OFFSETS, nose_direction_of

# ISO 5608 holder styles for turning along Z, by approach angle (kappa r): the
# angle between the main cutting edge and the direction of feed.
APPROACH_DEG = {'A': 90.0, 'B': 75.0, 'D': 45.0, 'G': 90.0, 'J': 93.0,
                'L': 95.0, 'N': 62.5, 'S': 45.0, 'V': 72.5}
# ISO 1832 insert shapes by corner angle (epsilon r). Rhombi, the square and
# the triangle; the trigon W, round R and the parallelograms are left out.
CORNER_DEG = {'C': 80.0, 'D': 55.0, 'E': 75.0, 'M': 86.0, 'S': 90.0,
              'T': 60.0, 'V': 35.0}
TRIANGLES = ('T',)

DEFAULT_EDGE_MM = 12.0
DEFAULT_SHANK_MM = 20.0
# A drill's usual point, as stock_model assumes it.
DRILL_POINT_DEG = 118.0
# Standard ISO metric/UN thread profile angle and laydown insert edge length.
DEFAULT_THREAD_ANGLE_DEG = 60.0
DEFAULT_THREAD_EDGE_MM = 16.0
THREAD_TURNING_TYPES = ('thread_ext', 'thread_int', 'thread_turn', 'thread')

_HOLDER = re.compile(r'(?:^|[-\s])([CMPSD])([A-Z])([A-Z])([A-Z])([RLN])(\d{2})?(\d{2})?')
_BAR = re.compile(r'(?:^|\s)[A-Z](\d{2})[A-Z][-\s]?(?=[CMPSD][A-Z]{3}[RLN])')
_INSERT = re.compile(r'\b([A-Z])[A-Z]{3}(\d{2})')
_THREAD_INSERT = re.compile(r'(?:^|[^A-Z0-9])(?:LT|TS)?(11|16|22|27)(E|I)(R|L)', re.IGNORECASE)
_THREAD_SHANK = re.compile(r'(?:SER|SEL|SIR|SIL|SNR|SNL|LSAS[RL]|LSS[RL]|LSAI[RL]|T\d{4}-)0*(\d{2})',
                           re.IGNORECASE)
_THREAD_HOLDER_SIZE = re.compile(r'(?:[-MNPQRSTX]|TS)(11|16|22|27)(?:$|[^0-9])', re.IGNORECASE)


def holder_code(text):
    """(clamping, shape, style, clearance, hand, shank) from an ISO 5608
    holder code, or None. shank is the height in mm, None when not given."""
    match = _HOLDER.search(str(text or '').upper())
    if not match:
        return None
    clamp, shape, style, clearance, hand, height, _width = match.groups()
    return clamp, shape, style, clearance, hand, (float(height) if height else None)


def bar_diameter(text):
    """The diameter in mm of a boring bar from its ISO 6261 code, or None."""
    match = _BAR.search(str(text or '').upper())
    return float(match.group(1)) if match else None


def insert_code(text):
    """(shape, edge length in mm) from the ISO 1832 code a name starts with, or None."""
    match = _INSERT.search(str(text or '').upper())
    if not match:
        return None
    return match.group(1), float(match.group(2))


@dataclass(frozen=True)
class TurningTool:
    """An insert in a holder, as far as the drawing and the stock need it."""
    corner_deg: float      # the insert's corner at the tip (epsilon r)
    approach_deg: float    # the holder's approach angle (kappa r)
    edge_mm: float         # cutting edge length
    nose_mm: float         # nose radius
    shank_mm: float        # shank height, drawn as its width
    out: int               # +1: the insert lies away from the centre line (OD)
    back: int              # +1: it lies towards +Z, the tool cuts towards the chuck
    triangle: bool = False
    bar_mm: float | None = None     # diameter of a boring bar, None for a square shank

    @property
    def trailing_deg(self) -> float:
        """How far the edge behind the tip rises from the surface it leaves."""
        return 180.0 - self.approach_deg - self.corner_deg


def turning_tool(tool):
    """The TurningTool of one tools.json record, or None when the codes do
    not say enough."""
    if not tool:
        return None
    holder = holder_code(tool.get('holder'))
    insert = insert_code(tool.get('name'))
    if holder is None:
        return None
    _clamp, shape, style, _clearance, _hand, shank = holder
    bar = bar_diameter(tool.get('holder'))
    if bar is not None:
        shank = None        # what follows the hand is the insert's size there
    corner = CORNER_DEG.get(shape)
    approach = APPROACH_DEG.get(style)
    if corner is None or approach is None or approach + corner > 180.0:
        return None
    out, back = NOSE_OFFSETS[nose_direction_of(tool)]
    if out == 0 or back == 0:
        return None
    edge = insert[1] if insert is not None and insert[0] == shape else DEFAULT_EDGE_MM
    try:
        nose = max(0.0, float(tool.get('insert_radius_mm') or 0.0))
    except (TypeError, ValueError):
        nose = 0.0
    return TurningTool(corner_deg=corner, approach_deg=approach, edge_mm=edge,
                       nose_mm=min(nose, edge / 4.0), shank_mm=shank or DEFAULT_SHANK_MM,
                       out=1 if out > 0 else -1, back=1 if back > 0 else -1,
                       triangle=shape in TRIANGLES, bar_mm=bar)


def _unit(degrees):
    return math.cos(math.radians(degrees)), math.sin(math.radians(degrees))


def turning_outline(tool: TurningTool, arc_points=12) -> dict:
    """The insert, its screw hole and its holder, as (dz, dr) polygons.

    Drawn for the ordinary case -- the insert above and behind the tip, the
    tool cutting towards the chuck -- and mirrored into the tool's own
    quadrant at the end. The leading edge leans back from square by the
    approach angle; the trailing edge rises from the surface by the trailing
    angle; the nose radius is tangent to both axes through the tip.
    """
    lead = _unit(180.0 - tool.approach_deg)
    trail = _unit(tool.trailing_deg)
    rn = tool.nose_mm
    half = math.radians(tool.corner_deg / 2.0)
    centre = (rn, rn)
    bisector = (lead[0] + trail[0], lead[1] + trail[1])
    norm = math.hypot(*bisector)
    bisector = (bisector[0] / norm, bisector[1] / norm)
    corner = (centre[0] - bisector[0] * rn / math.sin(half),
              centre[1] - bisector[1] * rn / math.sin(half))

    # The nose: from the tangent on the leading edge round to the one on the
    # trailing edge, the outside way.
    start = math.degrees(math.atan2(lead[1], lead[0])) + 90.0
    stop = math.degrees(math.atan2(trail[1], trail[0])) - 90.0 + 360.0
    if rn > 0.0:
        nose = [(centre[0] + rn * math.cos(math.radians(a)),
                 centre[1] + rn * math.sin(math.radians(a)))
                for a in (start + (stop - start) * k / arc_points for k in range(arc_points + 1))]
    else:
        nose = [corner]

    length = tool.edge_mm
    on_lead = (corner[0] + lead[0] * length, corner[1] + lead[1] * length)
    on_trail = (corner[0] + trail[0] * length, corner[1] + trail[1] * length)
    if tool.triangle:
        insert = nose + [on_trail, on_lead]
        middle = ((corner[0] + on_lead[0] + on_trail[0]) / 3.0,
                  (corner[1] + on_lead[1] + on_trail[1]) / 3.0)
    else:
        far = (on_lead[0] + trail[0] * length, on_lead[1] + trail[1] * length)
        insert = nose + [on_trail, far, on_lead]
        middle = ((corner[0] + far[0]) / 2.0, (corner[1] + far[1]) / 2.0)

    # The holder: a head that seats the insert's back half, and a shank
    # running out square to the axis. Its edges stay clear of the cutting
    # edges by a millimetre.
    clear = 1.0
    head_lead = (corner[0] + lead[0] * 0.5 * length + clear, corner[1] + lead[1] * 0.5 * length)
    neck = (corner[0] + lead[0] * 1.25 * length + clear, corner[1] + lead[1] * 1.25 * length)
    head_trail = (corner[0] + trail[0] * 0.47 * length, corner[1] + trail[1] * 0.47 * length + clear)
    heel = (corner[0] + trail[0] * 1.2 * length, corner[1] + trail[1] * 1.2 * length + clear)
    shank = tool.shank_mm
    reach = 6.0 * shank
    if tool.out > 0:
        holder = [head_lead, head_trail, heel,
                  (neck[0] + shank, max(heel[1], neck[1] - shank) + 0.55 * length),
                  (neck[0] + shank, neck[1] + reach), (neck[0], neck[1] + reach), neck]
    else:
        # A boring bar runs out of the bore along the axis, not across it.
        # Its own size where the code gives it, so the picture shows whether
        # it fits the hole.
        bar = tool.bar_mm or 0.8 * shank
        holder = [head_lead, head_trail, heel, (heel[0] + reach, heel[1]),
                  (heel[0] + reach, heel[1] + bar), (head_lead[0], heel[1] + bar)]

    def place(points):
        return [(tool.back * dz, tool.out * dr) for dz, dr in points]

    hole = (place([middle])[0], 0.2 * length)
    return {'insert': place(insert), 'holder': place(holder), 'hole': hole}


@dataclass(frozen=True)
class ThreadingTool:
    """A laydown single-point threading insert in its holder."""
    angle_deg: float       # included flank angle (60 metric/UN, 55 Whitworth)
    edge_mm: float         # laydown insert size (11, 16, 22, 27 mm)
    shank_mm: float        # shank height/width (or boring bar diameter)
    out: int               # +1 external (OD), -1 internal (ID)
    back: int              # +1 right-hand (cuts towards chuck), -1 left-hand


def threading_tool(tool):
    """The ThreadingTool of one tools.json record, or None if not single-point threading.

    Recognises ISO (SER/SEL/SIR), Kennametal (LSASR/LSSR/LT16ER...) and Walter
    (NTS-SER/T1011-...-TS16) designations. Thread formers/taps (thread_form)
    are not laydown inserts and return None.
    """
    if not tool:
        return None
    kind = str(tool.get('type') or '').strip().lower()
    if kind not in THREAD_TURNING_TYPES:
        return None
    name = str(tool.get('name') or '')
    holder = str(tool.get('holder') or '')
    ins_match = _THREAD_INSERT.search(name)

    # Size (11/16/22/27) from insert designation first, then holder pocket code.
    size_match = ins_match or _THREAD_HOLDER_SIZE.search(holder)
    edge = float(size_match.group(1)) if size_match else DEFAULT_THREAD_EDGE_MM

    # Shank height/diameter from holder designation, else default 20 mm.
    shank_match = _THREAD_SHANK.search(holder)
    shank = float(shank_match.group(1)) if shank_match else DEFAULT_SHANK_MM

    # Profile angle: 55 deg for Whitworth/BSPT markings, otherwise ISO 60 deg.
    upper_name = name.upper()
    angle = 55.0 if re.search(r'(?:AG55|55°?|BSPT|\bG55\b)', upper_name) else DEFAULT_THREAD_ANGLE_DEG

    # External vs internal, right-hand vs left-hand.
    upper_holder = holder.upper()
    if kind == 'thread_int':
        out = -1
    elif kind == 'thread_ext':
        out = 1
    elif ins_match and ins_match.group(2).upper() == 'I':
        out = -1
    elif re.search(r'(?:SIR|SIL|SNR|SNL|LSAI)', upper_holder):
        out = -1
    else:
        out = 1

    if ins_match and ins_match.group(3).upper() == 'L':
        back = -1
    elif re.search(r'(?:SEL|SIL|SNL|LSASL|LSSL|LSAIL|\d{4}L\b)', upper_holder):
        back = -1
    else:
        back = 1

    return ThreadingTool(angle_deg=angle, edge_mm=edge, shank_mm=shank, out=out, back=back)


def thread_outline(tool: ThreadingTool) -> dict:
    """A laydown threading insert, its clamping screw and its holder, as (dz, dr)
    polygons relative to the programmed thread tip at (0, 0).

    The V-tooth flanks rise symmetrically at +/- angle/2 from radial so the
    tooth seats cleanly inside a relief groove, while the triangular body and
    holder shank sit behind the tip towards +Z (for right-hand tools) to stay
    clear of a shoulder on the chuck side.
    """
    length = tool.edge_mm
    half = math.radians(tool.angle_deg / 2.0)
    tooth_r = 0.15 * length
    tooth_w = tooth_r * math.tan(half)

    tip = (0.0, 0.0)
    flank_l = (-tooth_w, tooth_r)
    flank_r = (tooth_w, tooth_r)
    top_l = (0.10 * length, 0.78 * length)
    top_r = (0.82 * length, 0.48 * length)
    insert = [tip, flank_l, top_l, top_r, flank_r]

    middle = ((flank_l[0] + top_l[0] + top_r[0] + flank_r[0]) / 4.0,
              (flank_l[1] + top_l[1] + top_r[1] + flank_r[1]) / 4.0)

    shank = tool.shank_mm
    reach = 6.0 * shank
    head_base = tooth_r + 1.5
    head_top = top_l[1] + 1.5
    if tool.out > 0:
        width = max(shank, top_r[0] + 1.5)
        holder = [
            (0.0, head_base),
            (top_r[0] + 1.0, head_base),
            (width, head_top),
            (width, head_top + reach),
            (0.0, head_top + reach),
        ]
    else:
        bar = 0.8 * shank
        holder = [
            (0.0, head_base),
            (top_r[0] + 1.0, head_base),
            (top_r[0] + 1.0 + reach, head_base),
            (top_r[0] + 1.0 + reach, head_base + bar),
            (0.0, head_base + bar),
        ]

    def place(points):
        return [(tool.back * dz, tool.out * dr) for dz, dr in points]

    hole = (place([middle])[0], 0.15 * length)
    return {'insert': place(insert), 'holder': place(holder), 'hole': hole}


def blade_outline(width: float, shank: float = DEFAULT_SHANK_MM) -> dict:
    """A grooving blade `width` wide on the outside, programmed on its corner
    towards the chuck: the insert from that corner towards the face and out,
    and the holder above it, its shank running out square to the axis on the
    side away from the chuck. (dz, dr) polygons, like turning_outline's."""
    reach = min(max(4.0 * width, 8.0), 20.0)
    blade = 0.8 * width
    edge = (width - blade) / 2.0
    insert = [(0.0, 0.0), (width, 0.0), (width, reach), (0.0, reach)]
    holder = [(edge, 0.5 * reach), (edge + blade, 0.5 * reach), (edge + blade, reach + 2.0),
              (edge + shank, reach + 2.0 + shank - blade), (edge + shank, 6.0 * shank),
              (edge, 6.0 * shank)]
    return {'insert': insert, 'holder': holder}


def drill_outline(diameter: float, length: float = None) -> list:
    """A twist drill entering from the front, its point at the programmed
    point: a (dz, dr) polygon across the centre line."""
    radius = diameter / 2.0
    point = radius / math.tan(math.radians(DRILL_POINT_DEG / 2.0))
    length = length if length is not None else max(8.0 * diameter, 40.0)
    return [(0.0, 0.0), (point, radius), (length, radius),
            (length, -radius), (point, -radius)]
