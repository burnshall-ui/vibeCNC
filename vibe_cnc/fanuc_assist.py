"""Prompt examples, cycle recognition and correction checks for the FANUC profile."""

import re
from collections import Counter

from .fanuc_support import unsupported_words
from .fanuc_blocks import PROGRAM_END_CODES, code_only, read_blocks

PLACEHOLDER = "> Write G71 for T2, depth 5.0 ..."
DEFAULT_REQUEST = "Generate G71 roughing cycle for T1, DOC 0.4, f0.25."

DEFAULT_GENERATE_PROMPT = (
    "You write Fanuc-style CNC lathe G-code for a FANUC 0i-TF control: metric, "
    "diameter programming on X, G18 plane. Give the code and a short explanation "
    "in the format the user asks for. Never invent tool numbers, work offsets or "
    "stock sizes the user did not give; say what you assumed. A person reads "
    "every line before it reaches a machine."
)

ANSWER_FORMAT = """

Answer format -- the code is read out of your answer and checked by a linter:
- Exactly one code block holding all the G-code, with a line of three backticks before and after it.
- Inside it nothing but G-code, and comments in parentheses.
- After it a short explanation in plain text: what the blocks do, and what you assumed.
- No second code block, not even for one line in the explanation; name the word instead (for example Q400).

Example:
```
G71 U1.0 R0.5
G71 P10 Q20 U0.4 W0.1 F0.25
```
U1.0 R0.5: depth of cut per pass (radius) and retract.
P10 Q20: first and last block of the contour.
U0.4 W0.1: finishing allowance in X (diameter) and Z.
F0.25: feed.
"""

FORMAT_RULES = """
IMPORTANT - Formatting:
- Use HTML tags for structure (displayed in HTML widget)
- Headings: <b>Heading</b>
- Paragraphs: Double line breaks <br><br>
- Lists: Bullet points with • or numbered (1., 2., ...)
- Code blocks: <pre style='color:#6CFF6C; background:#0A0A0A; padding:4px;'>code</pre>
- NO Markdown (**, ##, etc.) - HTML only!

Example good response:
<b>Analysis Result:</b><br><br>
• Line 5: G21 missing in header<br>
• Line 12: Set G40 before tool change<br><br>
<b>Recommended Fixes:</b><br>
1. Extend header with G21<br>
2. Insert G40 before T-code
"""


OFFLINE_GENERATION = (
    "Offline — Gen‑Stub: G00/G01 block suggested.<br><pre style='color:#6CFF6C;'>"
    "G00 X36. Z2.\nG01 Z0. F0.25\nG01 X-5.\nG00 X200.\n</pre>"
)

# A G-code word, also as G071 and run together as in N10G71; not the 71 of X71.
_G_WORD = re.compile(r"(?<![A-Z])G0*(\d+)(?!\d)", re.IGNORECASE)


def cycle_codes(text, specs, *, program=False):
    """The cycles with a card that the text names, in the order it first names them."""
    if program:
        text = "\n".join(code_only(line) for line in text.splitlines())
    found = []
    for match in _G_WORD.finditer(text):
        code = f"G{int(match.group(1)):02d}"
        if code in specs.cycles and code not in found:
            found.append(code)
    return found


def _inventory(code, macros, tool_format):
    """Count written cycles, M codes and calls, retaining distinct full tool words."""
    cycles, tools, m_codes = Counter(), {}, Counter()
    calls = Counter()
    for block in read_blocks(code):
        for kind in macros.calls_in(block):
            number = block.text(macros.address)
            # Retain the whole written argument, including any packed repeat count.
            if number and number.isdigit():
                argument = number.lstrip("0") or "0"
                calls[f"{kind} {macros.address}{argument}"] += 1
            else:
                calls[kind] += 1
        # An unsupported operation cannot be made safe by silently dropping its word.
        calls.update(word for word, _reason in unsupported_words(block))
        # A bare G90 or G92 S2500 from another system is no box cycle.
        target = any(block.text(a) for a in "XZUW")
        cycles.update(f"G{g}" for g in block.g_codes
                      if 70 <= g <= 76 or (g in (83, 84, 90, 92, 94) and target))
        for letter, digits in block.words:
            if letter == tool_format.address and digits.isdigit():
                tools.setdefault(int(digits), f"{letter}{digits}")
        m_codes.update(block.m_codes)
    return cycles, tools, m_codes, calls


def dropped(draft: str, correction: str, snippet: bool, protected, macros, tool_format):
    """What the draft had and the correction no longer has: cycle blocks,
    tools, macro calls, protected M-codes, and the program end of a program. A correction
    that fixes a finding by deleting the cycle it is in has fixed nothing.
    A draft that never had an M30 cannot lose it; the linter asks for one."""
    had_cycles, had_tools, had_m, had_calls = _inventory(draft, macros, tool_format)
    has_cycles, has_tools, has_m, has_calls = _inventory(correction, macros, tool_format)
    gone = []
    for code in sorted(had_cycles):
        need, have = had_cycles[code], has_cycles[code]
        if have == 0:
            gone.append(code)
        elif have < need:
            gone.append(f"{need - have} of its {need} {code} blocks")
    gone.extend(word for number, word in sorted(had_tools.items()) if number not in has_tools)
    gone.extend(sorted(had_calls - has_calls))
    for m in sorted({int(code) for code in protected}):
        if has_m[m] < had_m[m]:
            gone.append(f"M{m}")
    if not snippet and PROGRAM_END_CODES.intersection(had_m) and PROGRAM_END_CODES.isdisjoint(has_m):
        gone.append("the program end (M30)")
    return tuple(gone)
