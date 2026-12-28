"""Shop rules that depend on the blocks and moves actually executed."""

from typing import List

from .arc_geometry import sample_arc
from .diagnostics import ERROR, WARNING, Diagnostic
from .fanuc_corners import OWN_WORDS
from .ir import Arc
from .tool_data import insert_radius, tap_thread, tip_number


def spindle_findings(analysis) -> List[Diagnostic]:
    """Report the first cut or cycle in each interval without a spindle start."""
    # A hole beside the centre line is drilled by a driven tool, with the main
    # spindle held. The M-code that starts one is the machine builder's.
    cuts = {move.line for move in analysis.toolpath.moves if move.purpose != "rapid"}
    driven = {move.line for move in analysis.toolpath.moves
              if move.purpose != "rapid" and move.start[0] and analysis.modal[move.line].get("drill")}
    # M29 S... hands the spindle to the tapping cycle: no M03 before it.
    rigid = False
    for block in analysis.blocks:
        state = analysis.modal.get(block.line)
        rigid = 29 in block.m_codes or rigid and bool(state) and 80 not in block.g_codes
        if rigid and state and state.get("drill") == "G84":
            driven.add(block.line)
    found = []
    reported = False
    for line, state in analysis.modal.items():
        if state["spindle"] in ("M03", "M04"):
            reported = False
        elif not reported and line not in driven and (line in cuts or line in analysis.cycle_lines):
            found.append(Diagnostic(line, ERROR, "SPINDLE_NOT_STARTED",
                                    "The tool cuts with the spindle not running: no M03 or M04 "
                                    "before this move, or an M05 since.",
                                    hint="Start the spindle (G97 S... M03, or G50 S... and G96 "
                                         "S... M03) before the first cutting move."))
            reported = True
    return found


def compensation_findings(analysis, snippet):
    """Check the selected tip and the first move under compensation."""
    finds = []
    lines = analysis.blocks
    changes = {c.line: c.tool for c in analysis.toolpath.tool_changes}
    first_moves = {}
    for move in analysis.toolpath.moves:
        first_moves.setdefault(move.line, move)
    pending_entry = False
    comp_active = False
    current_tool = None
    tool_map = analysis.tool_items
    library_reported = False
    incomplete = set()      # tools whose record was reported: once is enough

    for ln in lines:
        if ln.line not in analysis.modal:
            continue
        # Tool change
        if ln.line in changes:
            current_tool = changes[ln.line]
            if comp_active:
                finds.append(Diagnostic(ln.line, WARNING, "TNR_TOOL_CHANGE",
                                        "Cancel G40 before tool change.",
                                        hint="Put G40 on a move before the tool change."))

        # G74, G75 and G76 take no compensation (B-64604EN-1/01, 4.2.5 to
        # 4.2.7). What the control then does is not said, so a WARNING.
        enable = 41 in ln.g_codes or 42 in ln.g_codes
        if (ln.cycle in (74, 75, 76) and 40 not in ln.g_codes
                and (comp_active or enable)):
            cycle = f"G{ln.cycle}"
            finds.append(Diagnostic(ln.line, WARNING, "NOSE_COMP_IN_CYCLE",
                                    f"{cycle} with tool nose radius compensation on: the "
                                    "manual says this cycle cannot apply it.",
                                    hint=f"Cancel compensation with G40 before the {cycle}.",
                                    related_code=cycle))

        # Compensation on/off
        if enable:
            # G42 after G41 changes the side in offset mode, which the control
            # does on an arc too (B-64604EN-1/01, 5.4.3): only the way in from G40
            # has to be a straight line.
            pending_entry = pending_entry or not comp_active
            comp_active = True
            # Tool radius exists?
            if not analysis.tools_available:
                if not library_reported:
                    finds.append(Diagnostic(ln.line, WARNING, "TOOL_LIBRARY_UNAVAILABLE",
                                            "Cannot read tools.json. Tool compensation is unavailable."))
                    library_reported = True
            elif current_tool is not None and current_tool not in incomplete:
                tool = tool_map.get(current_tool, {})
                r = insert_radius(tool)
                if r <= 0.0:
                    incomplete.add(current_tool)
                    finds.append(Diagnostic(ln.line, WARNING, "TNR_NO_RADIUS",
                                            f"Tool T{current_tool:02d}: insert_radius_mm missing "
                                            "(tools.json).", token=f"T{current_tool:02d}"))
                elif tip_number(tool) is None:
                    # Only worth saying once there is a radius to
                    # compensate with -- without one nothing is offset and
                    # the tip number makes no difference either way.
                    incomplete.add(current_tool)
                    finds.append(Diagnostic(ln.line, WARNING, "TNR_NO_NOSE_DIRECTION",
                                            f"Tool T{current_tool:02d}: nose_direction missing (tools.json) "
                                            "— compensation assumes 0 (nose point = centre).",
                                            token=f"T{current_tool:02d}"))
        if 40 in ln.g_codes:
            comp_active = pending_entry = False
        # A rapid that names one axis while the other is unknown draws nothing.
        rapid = (analysis.modal[ln.line]["motion"] == "G00" and (ln.has_x or ln.has_z)
                 and OWN_WORDS.isdisjoint(ln.g_codes))
        if pending_entry and (rapid or ln.line in first_moves):
            pending_entry = False
            move = first_moves.get(ln.line)
            if move is None or move.purpose == "rapid":
                finds.append(Diagnostic(ln.line, WARNING, "TNR_LEADIN_RAPID",
                                        "Lead-in must not use G00 — use G01.",
                                        hint="Make the first move with G41/G42 a G01."))
            elif isinstance(move, Arc):
                finds.append(Diagnostic(move.line, WARNING, "TNR_LEADIN_ARC",
                                        "Avoid arcs directly after G41/G42 (use linear lead-in).",
                                        hint="Put a straight G01 move between G41/G42 "
                                             "and the first arc."))

    # Open compensation at program end. A snippet may leave it on: the
    # program it goes into cancels it.
    if comp_active and not snippet and analysis.limit is None:
        finds.append(Diagnostic(len(lines), WARNING, "TNR_OPEN_AT_END",
                                "Set G40 before program end.",
                                hint="Cancel compensation with G40 before the program ends."))

    return finds


def drilling_findings(analysis) -> List[Diagnostic]:
    """Point R of a G83 or G84 inside the material: the tool gets there at rapid.

    The front of the material at the hole is the face, STOCK or Z0, or
    further in where the program has cut across the hole or drilled it."""
    path = analysis.toolpath
    face = path.stock.z_front if path.stock else 0.0
    found, ends, before = [], [], None
    for move in path.moves:
        x, z = move.start
        if (move.purpose != "rapid" and before is not None and before.purpose == "rapid"
                and before.line == move.line and analysis.modal[move.line].get("drill")
                and move.end[1] < z):
            if path.stock and abs(x) < path.stock.bore:
                before = move
                continue
            front = min([face] + [cut_z for cut_x, cut_z in ends if cut_x <= x + 1e-6])
            if z < front - 1e-6:
                assumed = "" if path.stock else " (no STOCK comment, so the face is taken at Z0)"
                found.append(Diagnostic(
                    move.line, ERROR, "DRILL_R_IN_MATERIAL",
                    f"{analysis.modal[move.line]['drill']}: point R is at Z{z:g}, behind the material's front "
                    f"at Z{front:g}{assumed}. The tool gets there at rapid.",
                    hint="R is the way from the start level to point R. Shorten it so that point R "
                         "stays in front of the material."))
        if move.purpose != "rapid":
            ends.append(move.end)
        before = move
    return found


def tapping_findings(analysis) -> List[Diagnostic]:
    """What breaks a tap: a feed that is not its pitch, and G96.

    Under G99 F is the lead, under G98 F over the speed is (B-64604EN-1/01,
    4.4.1). At constant surface speed rigid tapping stops with an alarm, and on
    the centre line the spindle runs at its limit. The pitch is read from the
    tool's name, M10x1. A pair of tool and feed is reported once."""
    found, told = [], set()
    for line in dict.fromkeys(m.line for m in analysis.toolpath.moves if m.purpose == "thread"):
        state = analysis.modal[line]
        if state.get("drill") != "G84":
            continue
        if state["css"] == "G96" and "G96" not in told:
            told.add("G96")
            found.append(Diagnostic(
                line, ERROR, "TAP_SPEED_MODE",
                "G84 with G96 in force: rigid tapping stops with alarm PS0200, and the speed on the centre "
                "line would be the highest allowed.",
                token="G96", hint="Give the speed with G97 S... before the tapping cycle.", related_code="G84"))
        tap = tap_thread(analysis.tool_items.get(state["tool"]))
        feed, speed = state["f"], state["s"]
        per_minute = state["feed_mode"] == "G98"
        key = state["tool"], feed, speed if per_minute else None
        if tap is None or key in told or (per_minute and speed <= 0):
            continue
        told.add(key)
        lead = feed / speed if per_minute else feed
        if abs(lead - tap[1]) > 1e-3:
            wanted = f"F{tap[1] * speed:g} at S{speed:g}" if per_minute else f"F{tap[1]:g}"
            found.append(Diagnostic(
                line, ERROR, "TAP_LEAD",
                f"G84: the feed gives a lead of {lead:.4g} mm, but T{state['tool']:02d} is a tap "
                f"M{tap[0]:g}x{tap[1]:g}. The tap breaks or tears the thread.",
                token=f"F{feed:g}", hint=f"Write {wanted}.", related_code="G84"))
    return found


def _obstruction(stock, cut, home, z):
    """What the tool still needs to clear, or None when already clear."""
    if home or cut is None:
        return None
    face = stock.z_front if stock else 0.0
    cut_z, cut_line = cut
    if cut_z >= face - 1e-9:
        return None if z > cut_z + 1e-9 else f"the program cuts at Z{cut_z:g} (line {cut_line})"
    if z > face + 1e-9:
        return None
    if stock:
        return f"the face of the blank (STOCK comment) is at Z{face:g}"
    return "with no STOCK comment the face is taken at the work zero, Z0"


def clearance_findings(analysis, snippet):
    """Check before a T block and after the last move at M02 or M30.

    The turret can index before a move on the same line finishes. A G28
    or G30 on the T line itself cannot clear it either (B-64604EN-1/01,
    5.1.3 and 5.1.5). Actual turret swing clearance is machine specific.

    Track the furthest cut once in execution order. Count arc interiors
    and endpoints, excluding the approach point in air. A cycle returning
    in front of the face counts as clear. Z0 is assumed without STOCK.
    """
    path = analysis.toolpath
    changes = {c.line: c for c in path.tool_changes}
    moves = iter(path.moves)
    move = next(moves, None)
    cut = tool = None
    home = False
    finds = []
    for block in analysis.blocks:
        line = block.line
        if line not in analysis.modal:
            continue
        change = changes.get(line)
        if change and change.tool not in (0, tool):
            tool = change.tool
            # Without a position nothing has been cut yet, or the tool is home.
            z = change.at[1] if change.at is not None else None
            why = _obstruction(path.stock, cut, home, z) if z is not None else None
            if why:
                word = f"T{block.text('T')}"
                moving = move is not None and move.line == line
                also = (" The same block moves the tool, and the turret may index before that "
                        "move is done." if moving else "")
                finds.append(Diagnostic(
                    line, ERROR, "RETRACT_BEFORE_TOOL_CHANGE",
                    f"At the change to {word} the tool still stands at the part: "
                    f"it is at Z{z:g}, and {why}.{also}",
                    token=word,
                    hint=f"Before {word}, move Z to a safe plane in front of the "
                         "part, then X to the tool change position (or G28 U0 W0), "
                         "each in a block before the T."))

        if 28 in block.g_codes or 30 in block.g_codes:
            home = True
        while move is not None and move.line == line:
            home = False
            if move.purpose != "rapid":
                points = sample_arc(move)[1:] if isinstance(move, Arc) else [move.end]
                for _, z in points:
                    if cut is None or z > cut[0]:
                        cut = z, line
            move = next(moves, None)

    end = analysis.program_end
    if not snippet and end and end["code"] != "M99":
        why = _obstruction(path.stock, cut, home, end["z"])
        if why:
            code = end["code"]
            finds.append(Diagnostic(
                end["line"], ERROR, "RETRACT_BEFORE_M30",
                f"Before {code} the tool still stands at the part: it ends at "
                f"Z{end['z']:g}, and {why}.",
                hint=f"Before {code}, move Z to a safe plane in front of the part, "
                     "then retract X (or G28 U0 W0)."))
    return finds
