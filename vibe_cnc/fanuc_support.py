"""What this profile can follow, and where the simulation has to stop.

A G-code is simulated, has no effect on the path, or stops the simulation.
It used to be the other way round: a short list of codes stopped it and every
other one was read past. G53 X0 Z0 was then drawn as a move to the work zero
and G83 Z-30. as a rapid into the part, both lint clean.

The codes are those of G-code system A in B-64604EN-1/01, table 2 (a), for
the 0i-F; not checked on the machine. M-codes are the machine builder's, so
an unknown one cannot be told from a harmless one and does not stop anything.
"""

import re

from .fanuc_blocks import Block
from .fanuc_macros import FANUC_MACROS
from .fanuc_modal import motion_after
from .ir import SimulationLimit


# Read by the parser: moves, cycles, offsets, compensation, speed and feed.
# G65 is reported with the calls, see simulation_limit.
SIMULATED = frozenset(
    {"0", "1", "2", "3", "4", "18", "21", "28", "30", "32", "40", "41", "42", "50",
     "54", "55", "56", "57", "58", "59", "65", "70", "71", "72", "73", "74", "75", "76",
     "90", "92", "94", "96", "97", "98", "99"})

# Safe to read past: they move nothing and shift no coordinates. Most switch
# something off, or change how the control follows the path, not where it is.
NO_EFFECT = frozenset(
    {"4.1", "5.1", "5.4", "8", "9", "11", "13.1", "113", "22", "23", "25", "26",
     "49", "49.1", "50.1", "50.2", "250", "50.4", "50.5", "50.6", "61", "62", "63", "64",
     "67", "69", "69.1", "80", "91.1", "96.1", "96.2", "96.3", "96.4"})

_DRILLING = "drilling and tapping cycles are not simulated"
_POLAR = "polar coordinate interpolation is not simulated"
_CYLINDER = "cylindrical interpolation is not simulated"
_PLANE = "only the X/Z plane is supported"
_REFERENCE = "the machine's reference position is not known here"
_MEASURING = "a measuring move ends where the machine says"
_THREAD = "only threads of constant lead are simulated"
_MULTI_PATH = "moves of more than one tool post or spindle are not simulated"
_MIRROR = "mirror image is not simulated"
_MODAL_CALL = "modal macro calls are not simulated"

UNSUPPORTED = {
    "7.1": _CYLINDER, "107": _CYLINDER,
    "10": "programmable data input is not simulated",
    "10.6": "tool retract and recover is not simulated",
    "12.1": _POLAR, "112": _POLAR,
    "17": _PLANE, "19": _PLANE,
    "20": "inch input is unsupported",
    "27": _REFERENCE, "28.2": _REFERENCE, "29": _REFERENCE, "30.2": _REFERENCE,
    "31": _MEASURING, "36": _MEASURING, "37": _MEASURING, "37.1": _MEASURING, "37.2": _MEASURING,
    "34": _THREAD, "35": _THREAD,
    "38": "compensation with the vector held is not simulated",
    "39": "compensation with corner rounding is not simulated",
    "43.7": "tool offsets by G-code are not simulated",
    "44.7": "tool offsets by G-code are not simulated",
    "50.3": "coordinate system shifts are not simulated",
    "51.1": _MIRROR, "68": _MIRROR,
    "51.2": "polygon turning is not simulated", "251": "polygon turning is not simulated",
    "51.4": _MULTI_PATH, "51.5": _MULTI_PATH, "51.6": _MULTI_PATH,
    "52": "local coordinate system shifts are not simulated",
    "53": "machine coordinates are not known here",
    "54.1": "extended work offsets are not simulated",
    "66": _MODAL_CALL, "66.1": _MODAL_CALL,
    "68.1": "coordinate system rotation is not simulated",
    "81.1": "oscillation is not simulated",
    **dict.fromkeys(("81", "82", "83", "83.1", "83.5", "83.6", "84", "84.2", "85",
                     "87", "87.5", "87.6", "88", "89"), _DRILLING),
}

UNKNOWN = "not a code of G-code system A"

UNSUPPORTED_M_CODES = {
    78: "external program calls are not simulated",
    198: "external program calls are not simulated",
}

# #100, [#1+2.] and the statements around them. A program name in angle
# brackets, O<SHAFT_1>, is no expression.
_PROGRAM_NAME = re.compile(r"<[^>]*>")
_MACRO = re.compile(
    r"#\d*|\[|(?<![A-Z])(?:IF|THEN|WHILE|DO|END|GOTO|POPEN|PCLOS)(?![A-Z])", re.IGNORECASE)
_MACRO_REASON = "macro variables and statements are not evaluated"

# ,A45. ,C1. and ,R2. (B-64604EN-1/01, 4.8), and the same without the comma
# in a G01 block (4.6), where I and K are chamfers too.
_COMMA_WORD = re.compile(r",\s*([A-Z])", re.IGNORECASE)
_CORNER = {"A": "a line given by its angle is not simulated",
           "R": "corner rounding is not simulated"}
_CHAMFER = "chamfers written as a word are not simulated"
_CORNER_WORDS = "ACIKR"
# Blocks whose words mean something else even while G01 is in force.
_OWN_WORDS = frozenset({4, 10, 22, 26, 28, 30, 50, 65, 70, 71, 72, 73, 74, 75, 76})


def _g_code(text: str) -> str:
    """The code as the table writes it: 054.10 is 54.1, 01 is 1."""
    whole, dot, frac = text.partition(".")
    if not whole.isdigit() or (dot and not frac.isdigit()):
        return text
    frac = frac.rstrip("0")
    return f"{int(whole)}.{frac}" if frac else (f"{int(whole)}" if not dot else text)


def unknown_g_codes(block: Block) -> list[str]:
    """G-codes the control has no entry for. It stops on them with PS0010."""
    codes = ((text, _g_code(text)) for letter, text in block.words if letter == "G")
    return [f"G{text}" for text, code in codes
            if code not in SIMULATED and code not in NO_EFFECT and code not in UNSUPPORTED]


def unsupported_words(block: Block) -> list[tuple[str, str]]:
    """Every operation of the control on this block that is not simulated, as
    (canonical word, reason). Codes the control does not have are not among
    them: deleting one is a correction, deleting one of these is not."""
    found = []
    macro = _MACRO.search(_PROGRAM_NAME.sub("", block.code))
    if macro:
        found.append((macro.group().upper(), _MACRO_REASON))
    for letter, text in block.words:
        if letter == "G":
            code = _g_code(text)
            if code in UNSUPPORTED:
                found.append((f"G{code}", UNSUPPORTED[code]))
            elif code == "50" and (block.has_x or block.has_z):
                found.append(("G50", UNSUPPORTED["50.3"]))
        elif letter == "M" and text.isdigit() and int(text) in UNSUPPORTED_M_CODES:
            found.append((f"M{int(text):02d}", UNSUPPORTED_M_CODES[int(text)]))
    for letter in _COMMA_WORD.findall(block.code):
        found.append((f",{letter.upper()}", _CORNER.get(letter.upper(), _CHAMFER)))
    return found


def _corner_word(block: Block, mode: str) -> tuple[str, str] | None:
    """A chamfer, a rounding or an angle in a G01 block, written without the
    comma. Read past, it leaves a sharp corner the machine does not cut."""
    if (motion_after(block, mode) != "G01" or not (block.has_x or block.has_z)
            or not _OWN_WORDS.isdisjoint(block.g_codes)):
        return None
    for letter in _CORNER_WORDS:
        # G40 X Z I K names the side of the workpiece (5.2.4), not a chamfer.
        if block.text(letter) is not None and not (letter in "IK" and 40 in block.g_codes):
            return letter, _CORNER.get(letter, _CHAMFER)
    return None


def simulation_limit(block: Block, stop_before: int, mode: str) -> SimulationLimit | None:
    """The first thing on this block that cannot be followed, or None.

    mode is the motion mode in force before the block."""
    found = unsupported_words(block)
    found += [(word, UNKNOWN) for word in unknown_g_codes(block)]
    found += [(call, "macro and subprogram bodies are not simulated")
              for call in FANUC_MACROS.calls_in(block)]
    corner = _corner_word(block, mode)
    if corner:
        found.append(corner)
    if not found:
        return None
    word, reason = found[0]
    return SimulationLimit(block.line, stop_before, word, reason)
