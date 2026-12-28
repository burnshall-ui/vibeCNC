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
from .fanuc_corners import corner_words, is_cut
from .fanuc_macros import FANUC_MACROS
from .fanuc_modal import DRILLING, compensation_after, motion_after
from .ir import SimulationLimit


# Read by the parser: moves, cycles, offsets, compensation, speed and feed.
# G65 is reported with the calls, see simulation_limit.
SIMULATED = frozenset(
    {"0", "1", "2", "3", "4", "18", "21", "28", "30", "32", "40", "41", "42", "50",
     "54", "55", "56", "57", "58", "59", "65", "70", "71", "72", "73", "74", "75", "76",
     "83", "84", "90", "92", "94", "96", "97", "98", "99"})

# Safe to read past: they move nothing and shift no coordinates. Most switch
# something off, or change how the control follows the path, not where it is.
NO_EFFECT = frozenset(
    {"4.1", "5.1", "5.4", "8", "9", "11", "13.1", "113", "22", "23", "25", "26",
     "49", "49.1", "50.1", "50.2", "250", "50.4", "50.5", "50.6", "61", "62", "63", "64",
     "67", "69", "69.1", "80", "91.1", "96.1", "96.2", "96.3", "96.4"})

_DRILLING = "of the drilling and tapping cycles only G83 and G84 are simulated"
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
    **dict.fromkeys(("81", "82", "83.1", "83.5", "83.6", "84.2", "85",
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

# A comma starts a word of the corner: ,C1. ,R2. or ,A45. (fanuc_corners).
# X30,5 is a decimal written the German way: the ,5 was read past.
_COMMA_WORD = re.compile(r",\s*([A-Z])?\s*([-+]?\s*\.?\d)?", re.IGNORECASE)
_ANGLE = "a line given by its angle is not simulated"
_COMMA = "a comma only starts ,C ,R or ,A and decimals take a point"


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
    if any(letter.upper() == "A" and number for letter, number in _COMMA_WORD.findall(block.code)):
        found.append((",A", _ANGLE))
    return found


def stray_commas(block: Block) -> list[str]:
    """Commas that start no word of the control. Like a code it does not
    have, one of these is a mistake to correct, not an operation to keep."""
    return [match.group().strip() for match in _COMMA_WORD.finditer(block.code)
            if (match[1] or "").upper() not in ("A", "C", "R") or not match[2]]


# One address and what follows it up to the next. A slash before a word, with
# or without a switch number, skips the rest of the block.
_WORD_AND_REST = re.compile(r"(,?)\s*([A-Z]*)([^A-Z,]*)", re.IGNORECASE)
_BLOCK_SKIP = re.compile(r"(?:^|(?<=[\s\d.]))/[1-9]?(?=\s*[A-Z])", re.IGNORECASE)
_NUMBER = re.compile(r"\s*[-+]?\s*(?:[0-9]+\.?[0-9]*|\.[0-9]+)\s*")
_MALFORMED = "the control stops at a word like this"


def malformed_words(block: Block) -> list[tuple[str, str]]:
    """What is not an address and one number, as (text, what is wrong).

    These were read as far as they made sense: X3.6. as X3.6, Z-1-2. as Z-1
    and Z--12. not at all. FANUC's alarm lists have an alarm for each, no data
    after the address, two minus signs, two points, a character that is of no
    use there; the numbers differ between the controls.
    """
    code = re.sub(r"O?<[^>]*>", " ", block.code, flags=re.IGNORECASE)
    if code.startswith("%") or _MACRO.search(code):
        return []
    code = _BLOCK_SKIP.sub(" ", re.sub(r"^:(?=\s*\d)", "O", code))
    found = []
    for comma, letters, rest in _WORD_AND_REST.findall(code):
        text = (letters + rest).strip()
        if not text or len(letters) == 1 and _NUMBER.fullmatch(rest):
            continue
        if comma and (letters.upper() not in ("A", "C", "R") or not re.search("[0-9]", rest)):
            continue            # stray_commas names it
        if len(letters) > 2:    # a remark without its parentheses: once is enough
            return [(text, "this is no word of a program")]
        found.append((text, _what_is_wrong(letters, rest)))
    return found


def _what_is_wrong(letters: str, rest: str) -> str:
    odd = re.search(r"[^0-9.+\-\s]", rest)
    if odd:
        return f"\"{odd.group()}\" does not belong here"
    if not letters:
        return "a number without a letter"
    if len(letters) > 1 or not re.search("[0-9]", rest):
        return f"{letters[0].upper()} has no value"
    if rest.count(".") > 1:
        return "two decimal points in one number"
    if re.search(r"[-+]\s*[-+]|[0-9.]\s*[-+]", rest):
        return "a sign in the wrong place"
    return "a space inside the number"


def _corner_limit(block: Block, mode: str, comp: str) -> tuple[str, str] | None:
    """A corner word whose meaning is not certain, or that is not simulated."""
    if "," in block.code and not is_cut(block, mode):
        return ",", "corners are only simulated at the end of a G01 move"
    for word in corner_words(block, mode):
        if word.letter == "A":
            return "A", _ANGLE
        if word.letter == "C" and not word.comma:
            return "C", "without a comma this can be a chamfer or the C axis; write ,C for a chamfer"
        if word.letter in "IK" and not word.comma and compensation_after(block, comp) != "G40":
            return word.letter, "under G41 or G42 this can be a chamfer or a compensation direction"
    return None


def simulation_limit(block: Block, stop_before: int, mode: str,
                     comp: str = "G40") -> SimulationLimit | None:
    """The first thing on this block that cannot be followed, or None.

    mode and comp are the motion mode and the compensation before the block."""
    found = unsupported_words(block)
    found += [(word, UNKNOWN) for word in unknown_g_codes(block)]
    found += [(call, "macro and subprogram bodies are not simulated")
              for call in FANUC_MACROS.calls_in(block)]
    found += [(comma, _COMMA) for comma in stray_commas(block)]
    found += [(text, _MALFORMED) for text, _wrong in malformed_words(block)]
    cycle = next((g for g in block.g_codes if g in DRILLING), None)
    if cycle and motion_after(block, ""):
        # The control drops the cycle and keeps the words: Z is a move then.
        found.append((f"G{cycle}", f"{motion_after(block, '')} in the same block cancels it (4.4.1), "
                                   "and its Z becomes a plain move"))
    corner = _corner_limit(block, mode, comp)
    if corner:
        found.append(corner)
    if not found:
        return None
    word, reason = found[0]
    return SimulationLimit(block.line, stop_before, word, reason)
