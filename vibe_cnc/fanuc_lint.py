"""FANUC program structure, policy defaults and execution diagnostics."""

from typing import List

from .diagnostics import ERROR, INFO, WARNING, Diagnostic
from .fanuc_blocks import PROGRAM_END_CODES, read_blocks, word
from .fanuc_support import malformed_words, stray_commas, unknown_g_codes
from .lint_cycles import card_findings, groove_step_findings
from .lint_cutting import cutting_findings
from .lint_machine import (clearance_findings, compensation_findings, drilling_findings, spindle_findings,
                           tapping_findings)


def is_snippet(code: str) -> bool:
    """Code that never ends the program is a piece of one, not a program.

    A generated "G71 for T1" has no header and no M30, and is not wrong for
    it: the program it goes into has them. Only the code words count; a
    comment that says M30 ends nothing.
    """
    return is_snippet_from_blocks(read_blocks(code))


def is_snippet_from_blocks(lines):
    return all(PROGRAM_END_CODES.isdisjoint(b.m_codes) for b in lines)


class FanucRules:
    is_snippet = staticmethod(is_snippet)
    clearance_findings = staticmethod(clearance_findings)

    # The parser's own codes are the rule ids. Their severity: what cannot be
    # cut as written is an ERROR -- the control alarms, or the cycle does
    # nothing that was meant. Too many passes is drawn short, not wrong.
    PARSER_SEVERITY = {
        "ARC_R_TOO_SMALL": ERROR,
        "ARC_R_ZERO_CHORD": ERROR,
        "ARC_NO_CENTER": ERROR,
        "ARC_INVALID_CENTER": ERROR,
        "ROUGHING_LIMIT": ERROR,
        "CYCLE_REFERENCE_INVALID": ERROR,
        "ARC_COMP_TOO_TIGHT": ERROR,
        # Chamfers and roundings (4.6 and 4.8): PS0050 to PS0055, PS0306
        "CORNER_WORDS": ERROR,
        "CORNER_NO_MOVE": ERROR,
        "CORNER_TOO_LARGE": ERROR,
        "CORNER_AXIS": ERROR,
        "CORNER_SIGN": ERROR,
        "BARE_CORNER_WORD": WARNING,
        "CYCLE_NO_PASS": ERROR,
        "CYCLE_NO_DEPTH": ERROR,
        "CYCLE_NO_CONTOUR": ERROR,
        "CYCLE_REFERENCE_MISSING": ERROR,
        "CYCLE_BLOCKS_MISSING": ERROR,
        "CYCLE_CONTOUR_TURNS_BACK": ERROR,
        # What the manual says the control stops on (B-64604EN-1/01, 4.2):
        "CONTOUR_FIRST_BLOCK": ERROR,       # PS0065
        "CONTOUR_START_AXIS": ERROR,        # PS0325
        "CONTOUR_COMPENSATION": ERROR,      # PS0325
        "BLOCK_NUMBER_TWICE": ERROR,        # the cycle may run the wrong blocks
        "THREAD_ALLOWANCE": ERROR,          # the whole thread height in one pass
        "CYCLE_TOO_MANY_PASSES": WARNING,
        "DRILL_STILL_ON": ERROR,
        "DRILL_R_AWAY": WARNING,
        "DRILL_Q_MISSING": WARNING,
        "CODE_AFTER_END": WARNING,
    }

    # Header codes whose absence can crash a machine rather than just break a
    # shop rule: compensation or inch input left over from the previous
    # program. G21 is checked as the units rule, an ERROR of its own.
    HEADER_ERRORS = frozenset({"G40"})

    # How many code-bearing lines count as "the header". Comments and the
    # tape-start '%' do not count: a program that explains itself in a comment
    # block up top still has a header, it just starts further down.
    HEADER_LINES = 5

    def __init__(self, policies):
        self.required = policies.get("require_header_codes", ["G18", "G40", "G80", "G97"])
        self.req_units = policies.get("require_units", "G21")
        self.req_origin = policies.get("require_origin", "G54")
        self.protected_m = set(policies.get("protected_m_codes", []))

    def findings(self, lines, analysis, snippet, cards):
        """Keep source checks available even when geometry failed."""
        finds = []
        # 1) Header presence.
        #
        # Whole words on stripped code only. A substring search over the raw
        # first five lines accepted "G18" inside "G180" and inside a comment
        # saying the opposite ("(kein G18 noetig)"), and it missed the header
        # entirely whenever a comment block pushed it past line five.
        header = "" if snippet else self._header(lines)
        for token in ([] if snippet else self.required):
            if not self._has_word(header, token):
                severity = ERROR if token.upper() in self.HEADER_ERRORS else WARNING
                finds.append(Diagnostic(1, severity, "HEADER_CODE", f"{token} expected in header.",
                                        token=token,
                                        hint=f"Add {token} to the safety block at the start."))
        if not snippet and self.req_units and not self._has_word(header, self.req_units):
            finds.append(Diagnostic(1, ERROR, "UNITS", f"{self.req_units} (mm) expected.",
                                    token=self.req_units,
                                    hint=f"Add {self.req_units} to the header, so no inch mode "
                                         "is left over from another program."))
        if not snippet and self.req_origin and not self._has_word(header, self.req_origin):
            finds.append(Diagnostic(1, WARNING, "ORIGIN", f"{self.req_origin} expected.",
                                    token=self.req_origin,
                                    hint=f"Add {self.req_origin} to the header, or say in a "
                                         "comment which work offset the program uses."))

        # 2) G50 before G96
        #
        # Code words only: a comment saying "(G50)" limits nothing. And only a
        # G50 with an S is the limit -- G50 X Z sets the coordinate system.
        first_g96 = next((i for i, b in enumerate(lines) if 96 in b.g_codes), -1)
        first_g50 = next((i for i, b in enumerate(lines)
                          if 50 in b.g_codes and b.speed is not None), -1)
        if not snippet and first_g96 != -1 and (first_g50 == -1 or first_g50 > first_g96):
            finds.append(Diagnostic(first_g96 + 1, ERROR, "G50_BEFORE_G96",
                                    "G50 S... must precede first G96.", token="G96",
                                    hint="Limit the spindle speed with G50 S... before the first "
                                         "G96, or constant surface speed can overspeed near "
                                         "the centre.",
                                    related_code="G96"))

        # 3) Protected M-codes must not be commented out.
        #
        # Whether one was *removed* cannot be decided from a single line; that
        # needs a before/after comparison. What can be decided is that one is
        # still in the file but commented out, which is the form removing it
        # usually takes. The old "override" rule fired on any line carrying more
        # than one M-code, so a perfectly normal "M62 M08" was reported.
        protected = [(m, word(f"M{m}")) for m in sorted(self.protected_m)]
        for i, ln in enumerate(lines):
            for m, pat in protected:
                if pat.search(ln.raw) and not pat.search(ln.code):
                    finds.append(Diagnostic(i+1, ERROR, "PROTECTED_M_CODE",
                                            f"M{m} is commented out (invariant).", token=f"M{m}",
                                            hint=f"Leave M{m} in the code as it was; it is "
                                                 "protected and must not be removed."))

        # 4) The program has an end. A whole program without M30 (or M02) is
        #    not finished, and the rule about the end -- the retract -- has
        #    nothing to look at, so a program that merely lost its M30 came
        #    through clean.
        if (not snippet and analysis is not None and analysis.program_end is None
                and (analysis.limit is None or is_snippet_from_blocks(lines))):
            finds.append(Diagnostic(max(len(lines), 1), ERROR, "PROGRAM_END",
                                    "No program end: M30 (or M02) is missing.",
                                    hint="End the program with M30, after the retract."))

        # 5) G-codes, commas and words the control does not have, up to the end. Said
        #    apart from the simulation limit they cause: that one is for a
        #    person to look at, this one can be corrected.
        for ln in lines:
            for g in unknown_g_codes(ln):
                finds.append(Diagnostic(ln.line, ERROR, "UNKNOWN_G_CODE",
                                        f"{g} is not a code of G-code system A: the control "
                                        "stops with alarm PS0010.", token=g,
                                        hint="Replace it with the code of this control. U and W "
                                             "are the incremental words, G98 and G99 the feed "
                                             "modes."))
            for comma in stray_commas(ln):
                finds.append(Diagnostic(ln.line, ERROR, "STRAY_COMMA",
                                        f"\"{comma}\" is no word of the control: a comma only starts "
                                        ",C ,R or ,A.", token=comma,
                                        hint="Write decimals with a point, X30.5, and give ,C and ,R "
                                             "a value."))
            for text, wrong in malformed_words(ln):
                finds.append(Diagnostic(ln.line, ERROR, "MALFORMED_WORD",
                                        f"\"{text}\": {wrong}. The control stops there with an alarm.",
                                        token=text,
                                        hint="A word is one letter and one number, such as X30.5 or "
                                             "Z-12. Text goes in parentheses."))
            if ln.stop is not None and ln.stop.kind == "end":
                break

        # 6) Cycle words, as the cycle cards in specs/ give them: which words
        #    take no decimal point, and the ranges of their values. Only the
        #    words a block carries are judged: a G71 is two blocks, and F is
        #    modal, so "no F here" says nothing.
        for i, ln in enumerate(lines):
            finds.extend(card_findings(ln, cards))
            if 76 in ln.g_codes:
                if not any(ln.text(a) for a in "FRS"):
                    finds.append(Diagnostic(i+1, INFO, "G76_CHECK",
                                            "Threading: Check F/S/R parameters (heuristic).",
                                            related_code="G76"))

        # Execution checks all refer to this parse, including the tool table.
        if analysis is not None:
            if not snippet:
                finds.extend(spindle_findings(analysis))
            finds.extend(compensation_findings(analysis, snippet))
            finds.extend(groove_step_findings(analysis))
            finds.extend(drilling_findings(analysis))
            finds.extend(tapping_findings(analysis))
            finds.extend(cutting_findings(analysis))
            finds.extend(self._parser_findings(analysis, finds))
        return finds

    def _header(self, lines) -> str:
        """The first HEADER_LINES lines that carry code, comments removed."""
        code_lines = []
        for ln in lines:
            stripped = ln.code.lstrip('%').strip()
            if not stripped:
                continue
            code_lines.append(stripped)
            if len(code_lines) >= self.HEADER_LINES:
                break
        return " ".join(code_lines)

    @staticmethod
    def _has_word(haystack: str, token: str) -> bool:
        return word(token).search(haystack) is not None

    def _parser_findings(self, analysis, existing) -> List[Diagnostic]:
        """Map parser warnings to severity, suppressing duplicate depth findings."""
        # Only a range failure on the very same depth explains the missing
        # pass. A bad feed or a depth on a setup line is a separate finding.
        named = {(f.line, (f.related_code, f.token[0])) for f in existing
                 if f.rule == "VALUE_RANGE" and f.token}
        finds = [Diagnostic(w["line"], self.PARSER_SEVERITY.get(w["code"], WARNING),
                            w["code"], w["message"])
                 for w in analysis.warnings
                 if (w["line"], w.get("depth_word")) not in named]
        return finds
