# tool_data.py — the tool library, free of GUI dependencies.
#
# tools/tools.json is the single source for tool data. These functions used to
# live in tool_model, which imports PyQt6 at module level, so every GUI-free
# caller — the parser and the lint engine — silently fell back to an empty tool
# table whenever Qt was absent. The parser then compensated with a nose radius
# of zero and the lint engine reported every tool's radius as missing.
import json
import math
import os
import re

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS_JSON = os.path.join(HERE, "tools", "tools.json")


def load_tools_json(*, strict=False) -> dict:
    """The tool library as stored. An unreadable file yields an empty table unless strict."""
    try:
        with open(TOOLS_JSON, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        rows = data.get("tool_table") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Invalid tool table")
        return data
    except (OSError, ValueError):
        if strict:
            raise
        return {"tool_table": []}


def tools_json_to_edit() -> dict:
    """The library to change and save back. An unreadable file raises: saving
    what was read of it, nothing, would wipe every tool in it. A missing one
    has nothing to lose and starts empty."""
    try:
        return load_tools_json(strict=True)
    except FileNotFoundError:
        return {"tool_table": []}


def save_tools_json(payload: dict) -> None:
    """Writes the tool library back. The only place that writes it."""
    os.makedirs(os.path.dirname(TOOLS_JSON), exist_ok=True)
    with open(TOOLS_JSON, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)


def parse_tool_number(value):
    """Tool numbers arrive as int or str depending on who wrote the file."""
    # Truncation could assign a different tool's geometry to a real station.
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def tool_rows(payload: dict) -> list:
    """(T, D, comment) rows for the tool table, in tool-number order.

    Sorted here because the table used to come from SQLite with an ORDER BY
    while the details came from the JSON in file order — the two drifted apart
    and showed different tools under the same row.
    """
    rows = []
    for item in payload.get("tool_table", []):
        number = parse_tool_number(item.get("t"))
        if number is None:
            continue
        diameter = item.get("d_mm")
        rows.append((number, "-" if diameter is None else diameter, item.get("name")))
    rows.sort(key=lambda row: row[0])
    return rows


def tools_by_number(payload: dict) -> dict:
    """Full tool records keyed by tool number. Unparsable numbers are dropped."""
    tools = {}
    for item in payload.get("tool_table", []):
        number = parse_tool_number(item.get("t"))
        if number is not None:
            tools[number] = item
    return tools


def load_parser_tools():
    """Return tool records and whether the library could be read, even when empty."""
    try:
        return tools_by_number(load_tools_json(strict=True)), True
    except (OSError, ValueError):
        return {}, False


# Imaginary tool nose direction (Fanuc "tool nose radius compensation" tip
# number, 0-9). The programmed point is the imaginary tool nose -- the corner
# where the two tangents of the insert meet -- while compensation is computed
# around the centre of the nose radius. The tip number says where the one sits
# relative to the other.
#
# Values below are the vector from the imaginary nose to the radius centre, in
# units of the nose radius and in (X, Z) machine directions: X away from the
# spindle centre line (radius, not diameter), Z away from the chuck. On a 90
# degree corner both components are a full radius, not r/sqrt(2) -- the nose
# point is the intersection of the tangents, not a point on the circle.
#
# 2 is the ordinary right-hand OD turning tool (centre sits outboard of the
# turned surface and behind the face), 3 the ordinary boring bar. 0 and 9 mean
# the nose point *is* the centre, which is what an unset field falls back to.
#
# Fanuc prints two of these figures, one per tool post position, and they are
# mirrored in X against each other. This is the one that matches the machine
# the shop runs -- checked against how its tools are actually set. Get it the
# wrong way round and every tip lands on the far side of the insert, so verify
# against a tool on the machine rather than against a catalogue.
NOSE_OFFSETS = {
    0: (0.0, 0.0),
    1: (1.0, -1.0),    # nose towards -X/+Z
    2: (1.0, 1.0),     # nose towards -X/-Z  -- OD turning
    3: (-1.0, 1.0),    # nose towards +X/-Z  -- boring
    4: (-1.0, -1.0),   # nose towards +X/+Z
    5: (1.0, 0.0),     # nose towards -X
    6: (0.0, 1.0),     # nose towards -Z
    7: (-1.0, 0.0),    # nose towards +X
    8: (0.0, -1.0),    # nose towards +Z
    9: (0.0, 0.0),
}

# What the tool editor offers, in the order it offers it.
NOSE_DIRECTION_LABELS = {
    0: "0 - nose point = centre",
    1: "1 - nose towards -X/+Z",
    2: "2 - nose towards -X/-Z (OD turning)",
    3: "3 - nose towards +X/-Z (boring)",
    4: "4 - nose towards +X/+Z",
    5: "5 - nose towards -X",
    6: "6 - nose towards -Z",
    7: "7 - nose towards +X",
    8: "8 - nose towards +Z",
    9: "9 - nose point = centre",
}


def tip_number(tool: dict) -> int | None:
    """An explicit 0 is valid. Missing and unusable numbers remain unknown."""
    value = tool.get("nose_direction") if tool else None
    if isinstance(value, bool) or isinstance(value, float) and not value.is_integer():
        return None
    try:
        direction = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return direction if direction in NOSE_OFFSETS else None


def nose_direction_of(tool: dict) -> int:
    """Geometry uses the centre when the operator has set no usable tip."""
    return tip_number(tool) or 0


def insert_radius(tool: dict) -> float:
    """A missing or invalid nose radius leaves compensation off."""
    try:
        radius = float(tool.get("insert_radius_mm"))
    except (AttributeError, TypeError, ValueError, OverflowError):
        return 0.0
    return radius if math.isfinite(radius) and radius > 0 else 0.0


# Tool types that cut a blade's width, width_mm in the record.
BLADE_TYPES = ("groove", "parting")


def blade_width(tool):
    """The width in mm of a simple grooving or parting blade, or None.

    None for any other tool, for one without a usable width_mm, and for one
    set by a tip number: the shop sets a simple blade without one, on its
    corner towards the chuck, so a tip number means a form insert.
    """
    if not tool or not str(tool.get("type") or "").lower().startswith(BLADE_TYPES):
        return None
    if nose_direction_of(tool) != 0:
        return None
    try:
        width = float(tool.get("width_mm"))
    except (TypeError, ValueError):
        return None
    return width if math.isfinite(width) and width > 0 else None


def _positive(tool, field):
    try:
        value = float((tool or {}).get(field))
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def cutting_limit(tool, name):
    """vc_max (m/min), f_max (mm per revolution) or ap_max (mm in diameter) of a
    record, or None where it is not set: missing, 0, or not a number."""
    limits = (tool or {}).get("limits")
    return _positive(limits, name) if isinstance(limits, dict) else None


def min_bore(tool):
    """The smallest bore in mm an internal tool is made for, min_bore_mm in
    the record, or None when it does not say."""
    return _positive(tool, "min_bore_mm")


_THREAD = re.compile(r"(?<![A-Z0-9])M(\d+(?:\.\d+)?)\s*[Xx]\s*(\d+(?:\.\d+)?)")


def tap_thread(tool):
    """(diameter, pitch) in mm of a tap or thread former, from the M10x1 in
    its name, or None. Only type thread_form: a turning tool cuts any pitch."""
    if not tool or str(tool.get("type") or "").lower() != "thread_form":
        return None
    match = _THREAD.search(str(tool.get("name") or ""))
    if match is None or not float(match[1]) or not float(match[2]):
        return None
    return float(match[1]), float(match[2])


def nose_offset(direction: int, radius: float) -> tuple:
    """Vector from the imaginary tool nose to the radius centre, in mm.

    Returned as (X, Z) in radius space -- the parser converts to diameter
    where it needs to.
    """
    ox, oz = NOSE_OFFSETS.get(direction, (0.0, 0.0))
    return ox * radius, oz * radius
