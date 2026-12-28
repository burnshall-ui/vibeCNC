# gcode_text.py — text rules for G-code as it is typed, free of GUI dependencies.
#
# Kept apart from the editor so they can be tested without PyQt6 present.


import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class EditorSyntax:
    # Each span contains Python start and end indices and a theme role.
    spans: Callable[[str], Iterable[tuple[int, int, str]]]
    uppercase: Callable[[str], str]
    line_suffix: str


def uppercase_code(line: str) -> str:
    """Upper-cases one block of G-code and leaves its comments alone.

    Fanuc code is capitals, but a comment is prose: `(Material: C45, 40 mm)`
    must stay readable, and `mm` is not `MM`. A comment is a parenthesised span
    -- possibly unclosed, because it is being typed -- or everything after a
    semicolon, which is how the parser reads it too.

    The result is always exactly as long as the input and differs only in
    letter case, so a caller can apply it character by character without
    moving a cursor.
    """
    out = []
    in_parentheses = False
    for index, char in enumerate(line):
        if in_parentheses:
            out.append(char)
            if char == ')':
                in_parentheses = False
        elif char == '(':
            in_parentheses = True
            out.append(char)
        elif char == ';':
            out.append(line[index:])
            break
        else:
            upper = char.upper()
            # 'ß'.upper() is 'SS': keep the original rather than change the length.
            out.append(upper if len(upper) == 1 else char)
    return "".join(out)


# Match comment spans (parenthesized, including unclosed while typing, or
# trailing ';') and Fanuc address words even in compact blocks like
# N620G075X24.P500F0.05 without spaces between words.
COMMENT_SPANS = re.compile(r'\([^)]*(?:\)|$)|;[^\n]*')
_WORD = re.compile(r'(?<![A-Z])([A-Z])\s*([-+]?\s*(?:\d+\.?\d*|\.\d+))', re.IGNORECASE)
_G_NUM = re.compile(r'\d+(?:\.\d+)?')
_AXIS_LETTERS = frozenset('XYZUWABCIKR')


def _words(segment, offset):
    for match in _WORD.finditer(segment):
        letter, value = match.groups()
        letter, value = letter.upper(), "".join(value.split())
        if letter == 'N' and value.isdigit():
            role = 'sequence'
        elif letter == 'G' and _G_NUM.fullmatch(value):
            role = 'command'
        elif letter in ('T', 'M') and value.isdigit():
            role = 'auxiliary'
        elif letter in _AXIS_LETTERS or letter in ('F', 'S'):
            role = 'parameter'
        else:
            continue
        yield offset + match.start(), offset + match.end(), role


def fanuc_spans(text):
    pos = 0
    for comment in COMMENT_SPANS.finditer(text):
        yield from _words(text[pos:comment.start()], pos)
        yield comment.start(), comment.end(), 'comment'
        pos = comment.end()
    yield from _words(text[pos:], pos)


FANUC_SYNTAX = EditorSyntax(fanuc_spans, uppercase_code, ' ;')
