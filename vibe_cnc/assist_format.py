"""Chat and verification output for the Assist panel, independent of Qt."""

import html
import re
from typing import Sequence

from . import verifier
from .analysis_prompt import Shown, cut_note
from .diagnostics import Diagnostic, blocking


class AssistFormatter:
    """Format messages with the configured palette, leaving display to the window."""

    def __init__(self, colors: dict):
        self.colors = colors

    def user_html(self, text: str) -> tuple[str, str]:
        """The separator and message are separate paragraphs in the chat."""
        color = self.colors['CYAN']
        return ("<hr style='border:1px solid #444; margin:8px 0;'>",
                f"<div style='background:#1A2530; padding:8px; border-left:3px solid {color}; margin:4px 0;'>"
                f"<span style='color:{color}; font-weight:bold;'>👤 You:</span> {text}</div>")

    def assistant_html(self, role: str, text: str, is_error: bool = False) -> str:
        """The body can contain HTML from a backend or a formatted verdict."""
        color = self.colors['FANUC_YELLOW' if is_error else 'CRT_GREEN']
        icon = "⚠️" if is_error else "🤖"
        return (f"<div style='background:#1A1A1A; padding:8px; border-left:3px solid {color}; margin:4px 0;'>"
                f"<span style='color:{color}; font-weight:bold;'>{icon} {role}:</span><br>{text}</div>")

    @staticmethod
    def system_html(text: str) -> str:
        return ("<div style='background:#0A0A0A; padding:6px; border-left:2px solid #555; margin:2px 0;'>"
                f"<span style='color:#888; font-size:0.9em;'>CNC:</span> <span style='color:#AAA;'>{text}</span></div>")

    @staticmethod
    def cut_note_html(shown: Shown) -> str:
        return html.escape(cut_note(shown))

    @staticmethod
    def verdict(outcome: verifier.Outcome) -> str:
        if outcome.best is None:
            blocks = outcome.draft.blocks
            return ("not checked: the answer has no code block" if blocks == 0 else
                    f"not checked: the answer has {blocks} code blocks, not one")
        if outcome.lint_clean and outcome.snippet:
            return ("Lint clean as a piece of a program – header, spindle start, retract "
                    "and program end not checked")
        if outcome.lint_clean:
            return "Lint clean – no known faults"
        left = len(blocking(outcome.best.findings))
        return "1 finding remains" if left == 1 else f"{left} findings remain"

    def verdict_html(self, outcome: verifier.Outcome) -> str:
        """Status line, what the loop did, the findings left, the diff from the draft."""
        parts = [f"<b>{html.escape(self.verdict(outcome))}</b>"]
        done = []
        if outcome.corrections:
            done.append(f"{outcome.corrections} correction(s) asked for")
        if outcome.rejections:
            done.append(f"{outcome.rejections} rejected for dropping a cycle, tool or M-code "
                        "of the draft")
        if outcome.stop == verifier.REPEATED:
            done.append("stopped: a correction came back with the findings of an earlier one")
        elif outcome.stop == verifier.NOT_SIMULATED:
            done.append("no correction asked for what is left: the simulator cannot follow it, "
                        "so check it by hand")
        elif outcome.stop == verifier.OUT_OF_ROUNDS:
            done.append(f"stopped after {verifier.MAX_CORRECTIONS} corrections")
        elif outcome.stop == verifier.NO_CODE and outcome.best is not None:
            done.append("stopped: a correction had no single code block")
        elif outcome.stop == verifier.FAILED:
            done.append(f"stopped: {outcome.error}")    # the client's messages are HTML already
        if done:
            parts.append("; ".join(done))
        if outcome.best is not None and outcome.best.findings:
            parts.append(self.findings_html(outcome.best.findings))
        diff = verifier.change(outcome)
        if diff:
            parts.append("<b>Changed from the draft:</b>" + self._diff_html(diff))
        parts.append("Not in the editor: read it, then put it there yourself.")
        return "<br>".join(parts)

    def _code_html(self, code: str) -> str:
        return (f"<pre style='color:{self.colors['CRT_GREEN']}; background:#0A0A0A; "
                f"padding:4px;'>{html.escape(code)}</pre>")

    def _diff_html(self, diff: str) -> str:
        colours = {"+": self.colors['CRT_GREEN'], "-": "#FF5555", "@": self.colors['CYAN']}
        rows = []
        for line in diff.splitlines():
            colour = None if line.startswith(("+++", "---")) else colours.get(line[:1])
            text = html.escape(line)
            rows.append(f"<span style='color:{colour}'>{text}</span>" if colour else text)
        return "<pre style='background:#0A0A0A; padding:4px;'>" + "\n".join(rows) + "</pre>"

    def answer_html(self, answer: str) -> str:
        """A model's answer for the chat: each code block as code, escaped; the
        text between kept as HTML with its line breaks, as the chat has always
        shown answers -- the client's own notes ("cut off at ...") are HTML."""
        pieces = verifier.FENCE.split(answer)
        out = []
        for index, piece in enumerate(pieces):
            if index % 2:
                out.append(self._code_html(piece.strip("\n")))
            elif piece.strip():
                text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", piece.strip("\n"))
                out.append(text.replace("\n", "<br>"))
        return "".join(out)

    def findings_html(self, findings: Sequence[Diagnostic]) -> str:
        """The findings for the chat, each with its severity in its own colour."""
        if not findings:
            return "✅ No issues found"
        colours = {"ERROR": "#FF5555", "WARNING": self.colors['FANUC_YELLOW'],
                   "INFO": self.colors['CYAN']}
        rows = [f"<span style='color:{colours.get(f.severity, self.colors['CRT_GREEN'])}'>"
                f"• Line {f.line}: {f.severity}</span> — {html.escape(f.message)}"
                + (f" <i>Fix: {html.escape(f.hint)}</i>" if f.hint else "")
                for f in findings]
        return f"<b>{len(findings)} finding(s):</b><br>" + "<br>".join(rows)
