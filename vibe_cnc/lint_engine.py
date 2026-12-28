from typing import List

from .chuck import Chuck
from .diagnostics import ERROR, SIMULATION_INCOMPLETE, Diagnostic
from .ir import Move, ProgramAnalysis
from .material_check import material_hits
from .controls import Control, load_control
from .specs import SpecError, control_of


def is_snippet(code: str, *, control: Control | None = None) -> bool:
    """Classify a fragment using the selected control's program ends."""
    return (control or load_control()).profile.lint_type.is_snippet(code)


class LintEngine:
    def __init__(self, cfg, *, control: Control | None = None, specs=None, chuck=None):
        p = cfg.data.get("policies", {})
        self.chuck = chuck if chuck is not None else Chuck.from_config(cfg)
        # What the cycles take, from specs/. A broken card raises here and
        # names its file and key: linting with half the rules would look clean.
        self.control = control if control is not None else load_control(cfg)
        if self.control.id != control_of(cfg):
            raise SpecError("machine.control does not match the selected lint profile")
        if specs is not None and specs != self.control.specs:
            raise SpecError("Lint specs do not match the selected control")
        self.specs = self.control.specs
        self.cards = self.specs.cycles
        self.rules = self.control.profile.lint_type(p)

    @property
    def protected_m(self):
        """Share the active shop rules with the verifier's deletion check."""
        return self.rules.protected_m

    def run_all(self, code: str, snippet: bool = False, *, parsed=None) -> List[Diagnostic]:
        """Run the selected rules in source order. The editor always checks a full program."""
        analysis, lines, failure = self._parse(code, parsed)
        finds = self.rules.findings(lines, analysis, snippet, self.cards)
        if analysis is not None:
            if analysis.limit is not None:
                limit = analysis.limit
                finds.append(Diagnostic(limit.line, ERROR, SIMULATION_INCOMPLETE,
                                        limit.message, token=limit.word,
                                        hint="Stock and collision checks cover only earlier moves. "
                                             "Review the unsupported operation manually."))
            if self.chuck.face is not None:
                finds.extend(self._collisions(analysis))
            finds.extend(self.rules.clearance_findings(analysis, snippet))
            # A cycle's own rule says more about the same rapid.
            named = {f.line for f in finds if f.rule == "DRILL_R_IN_MATERIAL"}
            finds.extend(hit.diagnostic for hit in material_hits(analysis)
                         if hit.diagnostic.rule != "RAPID_IN_MATERIAL" or hit.line not in named)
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
            existing = tools = tools_available = None
            if isinstance(parsed, ProgramAnalysis):
                if parsed.control_id == self.control.id:
                    existing = parsed
                    tools, tools_available = parsed.tool_items, parsed.tools_available
            elif isinstance(parsed, self.control.parser_type):
                # Legacy callers pass a stateful parser. A snapshot-only
                # parser may expose none of these attributes.
                if getattr(parsed, "source", None) is not None:
                    existing = getattr(parsed, "analysis", None)
                tools = getattr(parsed, "tool_items", None)
                tools_available = getattr(parsed, "tools_available", None)
            if existing is not None and existing.matches(code, self.control.id, self.chuck):
                analysis = existing
            else:
                parser = self.control.new_parser(self.chuck.face, self.chuck.diameter,
                                                 tools=tools, tools_available=tools_available)
                analysis = parser.analyze(code)
        except Exception as e:
            # Linting must never fail because the parser choked on something,
            # but the caller has to say that it did.
            # Source checks can still read blocks collected before geometry
            # failed. Never call a failing word reader a second time.
            failure = f"{type(e).__name__}: {e}" if str(e) else type(e).__name__
            return None, getattr(parser, "blocks", ()), failure
        if analysis.parse_error:
            return None, analysis.blocks, analysis.parse_error
        return analysis, analysis.blocks, None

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
