"""FANUC cycle syntax from the cards and blade width from the executed program."""

from typing import List, Optional

from .diagnostics import ERROR, WARNING, Diagnostic
from .tool_data import blade_width


def groove_step_findings(analysis) -> List[Diagnostic]:
    """A grooving cycle that steps further than its blade is wide.

    G75 plunges, steps Q along Z and plunges again; G74 does the same into
    the face, stepping P in X. A step wider than the blade leaves a ring
    standing between two plunges. Judged where the tool is a blade with a
    width in tools.json (tool_data.blade_width), on the block that steps:
    a G75 with Z or W, a G74 with X or U. A WARNING, not an ERROR: grooves
    set apart at that pitch on purpose are a use of the cycle too.
    """
    found = []
    for ln in analysis.blocks:
        if ln.line not in analysis.modal:
            continue
        tool = analysis.modal[ln.line]["tool"]
        if ln.cycle not in (74, 75):
            continue
        g = f"G{ln.cycle}"
        letter, along, axis = ("Q", "ZW", "Z") if g == "G75" else ("P", "XU", "X, a radius,")
        text = ln.text(letter)
        # A pointed step is the decimal point rule's.
        if text is None or "." in text or not any(ln.text(a) for a in along):
            continue
        width = blade_width(analysis.tool_items.get(tool))
        step = float(text) / 1000.0
        if width is None or step <= width + 1e-9:
            continue
        found.append(Diagnostic(
            ln.line, WARNING, "GROOVE_STEP_TOO_WIDE",
            f"{g}: {letter}{text} steps {step:g} mm in {axis}, more than the {width:g} mm "
            f"blade of T{tool:02d}: {step - width:g} mm is left standing between two "
            "plunges.",
            token=f"{letter}{text}", related_code=g,
            hint=f"Step at most the blade's width ({letter}{round(width * 1000)}), a "
                 "little less to overlap; if separate grooves are meant, leave it."))
    return found


def card_findings(line, cards) -> List[Diagnostic]:
    """The words of one G70-G76 block, against the card of its cycle.

    A word the card marks decimal_point = false and that has one is an
    ERROR: the control stops with an alarm, while the parser draws P1.5
    as the 1.5 mm that was meant, so the plot looks fine. A value outside
    the card's range is an ERROR too -- a depth, peck or feed of zero or
    below, which policies.md forbids. A pointed value is not also judged
    for its range: the point is the mistake.
    """
    line_no = line.line
    card = cards.get(f"G{line.cycle}") if line.cycle is not None else None
    if card is None:
        return []
    words = line.words
    block = card.block_of({letter for letter, _text in words})
    found = []
    for letter, text in words:
        word = block.words.get(letter)
        if word is None:
            continue
        token = f"{letter}{text}"
        if not word.decimal_point and "." in text:
            meant = _without_point(text, word.unit)
            why = {"block number": f"block numbers take no point (N100 is {letter}100)",
                   "0.001 mm": f"it is written in 0.001 mm ({letter}1500 = 1.5 mm)"}.get(
                word.unit, f"it is packed digits ({word.form})" if word.form else "it takes none")
            found.append(Diagnostic(
                line_no, ERROR, "DECIMAL_POINT",
                f"{card.code}: {token} has a decimal point. {letter} is the {word.meaning}; "
                f"{why}. The control stops with an alarm.",
                token=token, hint=f"Write {letter}{meant}." if meant is not None else None,
                related_code=card.code))
            continue
        wanted = word.out_of_range(float(text))
        if wanted:
            found.append(Diagnostic(
                line_no, ERROR, "VALUE_RANGE",
                f"{card.code}: {token} — {letter} is the {word.meaning}, and must be {wanted}.",
                token=token, hint=f"Give {letter} a value {wanted}.", related_code=card.code))
        elif word.parts:
            found.extend(_packed_findings(line_no, card, word, token, text))
    return found


def _packed_findings(line_no, card, word, token, text) -> List[Diagnostic]:
    """The fields of a packed word -- the m, r and a of G76 P(mmrraa) --
    against the card's ranges for them. An ERROR like any other value
    the control does not take."""
    fields = word.unpack(int(float(text)))
    if fields is None:
        return [Diagnostic(line_no, ERROR, "VALUE_RANGE",
                           f"{card.code}: {token} has more digits than {word.form}.",
                           token=token, hint=f"Write {word.letter} as {word.form}.",
                           related_code=card.code)]
    found = []
    for part in word.parts:
        wanted = part.out_of_range(fields[part.letter])
        if wanted:
            name = part.letter * word.form.count(part.letter)
            found.append(Diagnostic(
                line_no, ERROR, "VALUE_RANGE",
                f"{card.code}: {token} — {name} is the {part.meaning} "
                f"({fields[part.letter]:02d}) and must be {wanted}.",
                token=token, hint=f"Give {name} a value {wanted}.", related_code=card.code))
    return found


def _without_point(text: str, unit: str) -> Optional[str]:
    """What a pointed word most likely meant: the block number, or the
    amount in 0.001 mm. None when the unit says neither, or the number
    does not read as one."""
    number = float(text)
    if unit == "block number":
        return str(int(number)) if number == int(number) else None
    if unit == "0.001 mm":
        return str(int(round(number * 1000)))
    return None
