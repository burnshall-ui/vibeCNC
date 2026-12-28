"""Feed, cutting speed and depth of cut against the limits in the tool table.

The limits are the shop's: vc_max in m/min, f_max in mm per revolution, for a
threading tool the lead, and ap_max in mm IN DIAMETER, so 2 is 1 mm per side.
A limit of 0 is not set and not checked.

With a (STOCK ...) comment only what touches the material is judged: a fast
approach in the air is no mistake. Without one the material is not known; then
the cycles are judged by their words, and single moves are not.
"""

import math
from typing import List

from .diagnostics import WARNING, Diagnostic
from .fanuc_contours import ContourIndex
from .fanuc_modal import BOX_MODES
from .fanuc_readout import readout_state
from .material_check import Cut, material_cuts
from .tool_data import cutting_limit, tap_thread

# Speeds are rounded when they are written, and slices have a width.
SPEED_ROUNDING = 1.01
DEPTH_ROUNDING = 0.02


def cutting_findings(analysis) -> List[Diagnostic]:
    """Each limit once per tool call: the next lines would only repeat it."""
    cuts = material_cuts(analysis)
    if cuts is None:
        cuts = _cycle_cuts(analysis)
    return _depths(analysis, cuts) + _feeds_and_speeds(analysis, cuts)


def _cycle_cuts(analysis):
    """What the cycles cut, from their moves alone: the depth is not known."""
    cuts, call, tool = {}, 0, 0
    changes = {change.line: change.tool for change in analysis.toolpath.tool_changes}
    for move in analysis.toolpath.moves:
        for line in [line for line in changes if line <= move.line]:
            call, tool = line, changes.pop(line)
        state, block = analysis.modal.get(move.line, {}), analysis.blocks[move.line - 1]
        if (move.purpose == "rapid"
                or not (block.cycle or state.get("drill") or state.get("motion") in BOX_MODES)):
            continue
        record = analysis.tool_items.get(tool) or {}
        across = max(abs(move.start[0]), abs(move.end[0])) or float(record.get("d_mm") or 0)
        known = cuts.get(move.line)
        cuts[move.line] = Cut(move.line, tool, call, max(across, known.diameter if known else 0.0), None)
    return tuple(cuts.values())


def _depths(analysis, cuts):
    told, found = _cycle_depths(analysis)
    deepest = {}
    for cut in cuts:
        limit = cutting_limit(analysis.tool_items.get(cut.tool), "ap_max")
        if (limit is None or cut.depth is None or cut.depth <= limit / 2.0 + DEPTH_ROUNDING
                or cut.depth <= told.get(cut.line, 0.0) + DEPTH_ROUNDING):
            continue
        if cut.call not in deepest or cut.depth > deepest[cut.call][0].depth:
            deepest[cut.call] = cut, limit
    for cut, limit in deepest.values():
        found.append(Diagnostic(
            cut.line, WARNING, "DEPTH_LIMIT",
            f"The cut is {cut.depth:.3g} mm deep {'in Z' if cut.axial else 'per side'}, "
            f"{2.0 * cut.depth:.3g} mm in diameter. T{cut.tool:02d} allows {limit:g} mm in diameter.",
            hint=f"Take it in more passes, or correct ap_max of T{cut.tool:02d} in the tool table. What "
                 "stands there is worked out from the STOCK comment and the cuts before."))
    return found


def _cycle_depths(analysis):
    """({line of a G71 or G72 call: the depth it was told}, findings).

    The depth is U or W of the first block, U per side and W along Z, and holds
    for the calls after it. It is there without a blank too."""
    told, found, judged = {}, [], set()
    changed = {change.line for change in analysis.toolpath.tool_changes}
    call, setup = 0, None
    for block in analysis.blocks:
        if block.line not in analysis.modal:
            continue
        call = block.line if block.line in changed else call
        if block.cycle not in (71, 72):
            continue
        if block.text("P") is None and block.text("Q") is None:
            letter = "U" if block.cycle == 71 else "W"
            setup = (block, letter) if block.value(letter) is not None else setup
            continue
        if setup is None:
            continue
        first, letter = setup
        depth = told[block.line] = abs(first.value(letter))
        tool = analysis.modal[block.line]["tool"]
        limit = cutting_limit(analysis.tool_items.get(tool), "ap_max")
        if limit is None or 2.0 * depth <= limit + 1e-6 or call in judged:
            continue
        judged.add(call)
        most = math.floor(limit / 2.0 * 1000.0 + 1e-6) / 1000.0
        found.append(Diagnostic(
            first.line, WARNING, "DEPTH_LIMIT",
            f"G{first.cycle} cuts {depth:g} mm deep {'per side' if letter == 'U' else 'in Z'}, "
            f"{2.0 * depth:g} mm in diameter. T{tool:02d} allows {limit:g} mm in diameter.",
            token=_word(first, letter),
            hint=f"Write {letter}{most:g} or less, or correct ap_max of T{tool:02d} in the tool table.",
            related_code=f"G{first.cycle}"))
    return told, found


def _feeds_and_speeds(analysis, cuts):
    found, told = [], set()
    contours = ContourIndex(analysis.blocks)
    thread_lines = {move.line for move in analysis.toolpath.moves if move.purpose == "thread"}
    for cut in cuts:
        tool = analysis.tool_items.get(cut.tool)
        kind = str((tool or {}).get("type") or "").lower()
        # f_max of a threading tool is a lead, of any other a feed.
        compares = (cut.line in thread_lines) == kind.startswith("thread")
        for block, state in _states(analysis, contours, cut.line):
            reads = readout_state(state)
            if reads.spindle_running is False or reads.unit != "mm":
                continue
            # A drill turns as fast as the control lets it on the centre line.
            centre = kind == "drill" or tap_thread(tool) is not None
            rpm = reads.rpm(0.0 if centre else cut.diameter)
            for rule, finding in (("vc", _speed(cut, tool, reads, rpm, centre, block)),
                                  ("f", _feed(cut, tool, reads, rpm, block) if compares else None)):
                if finding is not None and (cut.call, rule) not in told:
                    told.add((cut.call, rule))
                    found.append(finding)
    return found


def _speed(cut, tool, reads, rpm, centre, block):
    limit, name = cutting_limit(tool, "vc_max"), f"T{cut.tool:02d}"
    if limit is None or not rpm or cut.diameter <= 0.0:
        return None
    speed = math.pi * cut.diameter * rpm / 1000.0
    if speed <= limit * SPEED_ROUNDING:
        return None
    most = math.floor(1000.0 * limit / (math.pi * cut.diameter))
    if reads.surface_speed and not centre:
        what, hint = f"G96 S{reads.speed:g} is", f"Write S{limit:g} or less"
    else:
        what = f"{rpm:.0f} rpm at Ø{cut.diameter:.4g} are {speed:.0f} m/min,"
        hint = f"Write S{most} or less"
        if reads.surface_speed:
            what = f"With G96 the spindle runs at its limit on the centre line: {what}"
            hint = f"Drill with G97 S{most} or less"
    return Diagnostic(block.line, WARNING, "SPEED_LIMIT",
                      f"{what} more than {name} allows: {limit:g} m/min.", token=_word(block, "S"),
                      hint=f"{hint}, or correct vc_max of {name} in the tool table.")


def _feed(cut, tool, reads, rpm, block):
    limit, name = cutting_limit(tool, "f_max"), f"T{cut.tool:02d}"
    if limit is None or reads.feed <= 0:
        return None
    if reads.feed_per_rev:
        feed, what, most = reads.feed, f"F{reads.feed:g} is", f"{limit:g}"
    elif rpm:
        feed = reads.feed / rpm / SPEED_ROUNDING
        what = f"F{reads.feed:g} mm/min at {rpm:.0f} rpm is {reads.feed / rpm:.3g} mm per revolution,"
        most = f"{math.floor(limit * rpm)}"
    else:
        return None
    if feed <= limit + 1e-9:
        return None
    return Diagnostic(block.line, WARNING, "FEED_LIMIT",
                      f"{what} more than {name} allows: {limit:g} mm per revolution.",
                      token=_word(block, "F"),
                      hint=f"Write F{most} or less, or correct f_max of {name} in the tool table.")


def _states(analysis, contours, line):
    """The feed and speed a line cuts with, and the block that says so.

    For G70 they are in its contour, where G71 to G73 do not read them, and the
    F of the roughing does not count any more (B-64604EN-1/01, 4.2.4)."""
    block, state = analysis.blocks[line - 1], analysis.modal.get(line)
    if state is None:
        return
    rows = (contours.resolve(70, block, lambda *_: None)
            if block.cycle == 70 and block.text("P") and block.text("Q") else None)
    if rows is None:
        yield block, state
        return
    state, source = {**state, "f": 0.0}, block
    for number in rows:
        row = analysis.blocks[number - 1]
        if row.value("F") is not None or row.speed:
            state = {**state, "f": row.value("F") or state["f"], "s": row.speed or state["s"]}
            source = row
        yield source, state


def _word(block, letter):
    text = block.text(letter)
    return f"{letter}{text}" if text is not None else None
