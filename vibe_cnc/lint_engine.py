from typing import List

from .diagnostics import ERROR, INFO, WARNING, Diagnostic
from .fanuc_blocks import PROGRAM_END_CODES, read_blocks, word
from .ir import Move, ProgramAnalysis
from .lint_cycles import card_findings, groove_step_findings
from .lint_machine import clearance_findings, compensation_findings, spindle_findings
from .controls import Control, load_control
from .specs import SpecError, control_of


def is_snippet(code: str) -> bool:
    """Code that never ends the program is a piece of one, not a program.

    A generated "G71 for T1" has no header and no M30, and is not wrong for
    it: the program it goes into has them. Only the code words count; a
    comment that says M30 ends nothing.
    """
    return all(PROGRAM_END_CODES.isdisjoint(b.m_codes) for b in read_blocks(code))


class LintEngine:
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

    def __init__(self, cfg, *, control: Control | None = None, specs=None):
        p = cfg.data.get("policies", {})
        self.required = p.get("require_header_codes", ["G18","G40","G80","G97"])
        self.req_units = p.get("require_units", "G21")
        self.req_origin = p.get("require_origin", "G54")
        self.protected_m = set(p.get("protected_m_codes", []))
        # Where the chuck is, as the plot has it. Without a configured face
        # there are no collision findings: a guessed chuck would report moves
        # that are fine, and the app's own config always names one.
        machine = cfg.data.get("machine") or {}
        self.chuck_z = machine.get("chuck_z_limit")
        self.chuck_diameter = machine.get("chuck_diameter")
        # What the cycles take, from specs/. A broken card raises here and
        # names its file and key: linting with half the rules would look clean.
        self.control = control if control is not None else load_control(cfg)
        if self.control.id != control_of(cfg):
            raise SpecError("machine.control does not match the selected lint profile")
        if specs is not None and specs != self.control.specs:
            raise SpecError("Lint specs do not match the selected control")
        self.specs = self.control.specs
        self.cards = self.specs.cycles

    def run_all(self, code: str, snippet: bool = False, *, parsed=None) -> List[Diagnostic]:
        """Every finding, in program order.

        snippet: the code is a piece of a program (see is_snippet), so the
        rules about a whole program -- the header, G50 before the first G96,
        the retract before M30, compensation left on at the end -- do not
        apply. The caller decides; an analysis of the editor is always of a
        program, so one that merely lost its M30 still has its header checked.
        """
        analysis, lines, failure = self._parse(code, parsed)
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
        if not snippet and analysis is not None and analysis.program_end is None:
            finds.append(Diagnostic(len(lines), ERROR, "PROGRAM_END",
                                    "No program end: M30 (or M02) is missing.",
                                    hint="End the program with M30, after the retract."))

        # 5) Cycle words, as the cycle cards in specs/ give them: which words
        #    take no decimal point, and the ranges of their values. Only the
        #    words a block carries are judged: a G71 is two blocks, and F is
        #    modal, so "no F here" says nothing.
        for i, ln in enumerate(lines):
            finds.extend(card_findings(ln, self.cards))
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
            finds.extend(self._parser_findings(analysis, finds))
            finds.extend(clearance_findings(analysis, snippet))
        else:
            # The checks that need the toolpaths did not run. Saying nothing
            # let such a program come out lint clean -- "no known faults"
            # after the geometry, chuck and retract checks were skipped.
            finds.append(Diagnostic(1, ERROR, "PARSER_FAILED",
                                    f"The simulator could not read the program ({failure}), so "
                                    "the geometry, chuck and retract checks did not run.",
                                    hint="Check the program by hand; the other findings are "
                                         "not all there could be."))

        # One list, in program order, without exact repeats -- several
        # protected M-codes on one line used to yield the same text twice.
        # Sorting is stable, so findings sharing a line keep the order the
        # rules above produced them in.
        finds = self._dedupe(finds)
        finds.sort(key=lambda f: f.line)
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

    @staticmethod
    def _dedupe(finds: List[Diagnostic]) -> List[Diagnostic]:
        seen, unique = set(), []
        for f in finds:
            key = (f.line, f.rule, f.message)
            if key not in seen:
                seen.add(key)
                unique.append(f)
        return unique

    def _parse(self, code: str, parsed):
        """Reuse only a completed plot of this input on the same machine.

        Accepts either a ProgramAnalysis snapshot or a GCodeParser instance.
        An edit can beat the redraw timer. Read that edit with the editor's
        tool snapshot without mutating its plot. AI drafts pass no plot.
        """
        parser = None
        try:
            z = float(self.chuck_z) if self.chuck_z is not None else -5.0
            diameter = self.chuck_diameter if (self.chuck_diameter or 0) > 0 else None
            existing = tools = tools_available = None
            if isinstance(parsed, ProgramAnalysis):
                if parsed.control_id == self.control.id:
                    existing = parsed
                    tools, tools_available = parsed.tool_items, parsed.tools_available
            elif isinstance(parsed, self.control.parser_type):
                existing = parsed.analysis if parsed.source is not None else None
                tools, tools_available = parsed.tool_items, parsed.tools_available
            if (existing is not None and existing.control_id == self.control.id
                    and existing.source == code
                    and existing.chuck_z == z and existing.chuck_diameter == diameter):
                return existing, existing.blocks, None
            parser = self.control.new_parser(z, diameter, tools=tools,
                                             tools_available=tools_available)
            analysis = parser.analyze(code)
        except Exception as e:
            # Linting must never fail because the parser choked on something,
            # but the caller has to say that it did.
            # Source checks can still read blocks collected before geometry
            # failed. Never call a failing word reader a second time.
            failure = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            return None, parser.blocks if parser else (), failure
        return analysis, analysis.blocks, None

    def _parser_findings(self, analysis, existing) -> List[Diagnostic]:
        """Warnings the parser records while building the toolpaths, and the
        moves it found running into the chuck.

        Impossible R geometry, arcs without a centre. The parser has always
        known about these; until they were routed here nothing read the list,
        so the operator saw a missing arc and no explanation for it. The
        collisions were drawn in the plot and nowhere else, so a program that
        ran into the chuck came through the linter without a word.
        """
        # Only a range failure on the very same depth explains the missing
        # pass. A bad feed or a depth on a setup line is a separate finding.
        named = {(f.line, (f.related_code, f.token[0])) for f in existing
                 if f.rule == "VALUE_RANGE" and f.token}
        finds = [Diagnostic(w["line"], self.PARSER_SEVERITY.get(w["code"], WARNING),
                            w["code"], w["message"])
                 for w in analysis.warnings
                 if (w["line"], w.get("depth_word")) not in named]
        if self.chuck_z is not None:
            finds.extend(self._collisions(analysis))
        return finds

    def _collisions(self, analysis) -> List[Diagnostic]:
        """One finding per line that moves into the chuck zone."""
        face = analysis.chuck_z
        diameter = analysis.chuck_diameter
        where = (f"behind the chuck face at Z{face:g} and inside Ø{diameter:g}" if diameter
                 else f"behind the chuck face at Z{face:g} (no chuck diameter is set, so "
                      "every diameter there counts)")
        lines = sorted({hit.line if isinstance(hit, Move) else hit[2]
                        for hit in analysis.collisions})
        return [Diagnostic(line, ERROR, "CHUCK_COLLISION", f"The move runs into the chuck: {where}.",
                           hint="Keep the tool in front of the chuck face or outside the jaws; "
                                "if the chuck values are wrong, correct them in Settings → Machine.")
                for line in lines]
