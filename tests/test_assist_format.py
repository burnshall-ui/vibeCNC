"""Assist messages and verifier reports, with no GUI or backend."""
import unittest
from dataclasses import replace

from vibe_cnc import verifier
from vibe_cnc.analysis_prompt import Shown
from vibe_cnc.assist_format import AssistFormatter
from vibe_cnc.diagnostics import Diagnostic

COLORS = {'CYAN': '#ABCDEF', 'CRT_GREEN': '#00CC00', 'FANUC_YELLOW': '#FFDF00'}


class AssistFormatTests(unittest.TestCase):
    def setUp(self):
        self.fmt = AssistFormatter(COLORS)

    def test_user_separator_and_message_use_separate_paragraphs(self):
        separator, message = self.fmt.user_html("Review T0101")
        self.assertIn("<hr ", separator)
        self.assertIn(COLORS['CYAN'], message)
        self.assertIn("You:</span> Review T0101", message)

    def test_assistant_preserves_backend_html_and_marks_errors(self):
        text = "<b>Review</b><br>Complete"
        for error, color in ((False, 'CRT_GREEN'), (True, 'FANUC_YELLOW')):
            with self.subTest(error=error):
                message = self.fmt.assistant_html("LLM", text, is_error=error)
                self.assertIn(COLORS[color], message)
                self.assertIn("LLM:</span><br>" + text, message)
        self.assertIn("CNC:</span>", self.fmt.system_html("Simulation started"))

    def test_only_the_text_outside_code_is_formatted(self):
        answer = ("**Draft**\nFirst line\n```gcode\n(X < Z & Y > 2)\n(**literal**)\n```\n"
                  "<i>Another</i>\n```\nM30\n```")
        result = self.fmt.answer_html(answer)
        self.assertEqual(result.count('<pre '), 2)
        self.assertIn('<b>Draft</b><br>First line', result)
        self.assertIn('(X &lt; Z &amp; Y &gt; 2)\n(**literal**)', result)
        self.assertIn('<i>Another</i>', result)
        self.assertNotIn('```', result)
        self.assertIn('M30</pre>', result)

    def test_cut_note_identifies_the_part_reviewed(self):
        self.assertEqual(self.fmt.cut_note_html(Shown('', 1, 1)), '')
        self.assertIn('1–3 of 10', self.fmt.cut_note_html(Shown('', 3, 10)))

    def test_findings_show_severity_and_escape_messages_and_hints(self):
        findings = (Diagnostic(1, "ERROR", "A", "X < 0", hint="Use X > 0"),
                    Diagnostic(2, "WARNING", "B", "A & B"),
                    Diagnostic(3, "INFO", "C", "note"))
        html = self.fmt.findings_html(findings)
        for finding, color in zip(findings, ('#FF5555', COLORS['FANUC_YELLOW'], COLORS['CYAN'])):
            self.assertIn(f"color:{color}'>• Line {finding.line}: {finding.severity}", html)
        self.assertIn("X &lt; 0", html)
        self.assertIn("Fix: Use X &gt; 0", html)
        self.assertIn("A &amp; B", html)
        self.assertEqual(html.count("Fix:"), 1)
        self.assertIn("No issues found", self.fmt.findings_html(()))


class VerdictTests(unittest.TestCase):
    def setUp(self):
        self.fmt = AssistFormatter(COLORS)
        self.draft = verifier.Attempt("draft", "(<old>)", 1,
                                      (Diagnostic(1, 'ERROR', 'A', 'missing tool'),))
        self.best = verifier.Attempt("corrected", "(A & B)", 1)
        self.clean = verifier.Outcome((self.draft, self.best), self.best, False, verifier.CLEAN)

    def test_diff_marks_only_changed_lines_and_hunks(self):
        html = self.fmt.verdict_html(self.clean)
        self.assertIn('1 correction(s) asked for', html)
        self.assertIn('--- draft\n+++ result', html)
        self.assertIn("color:#ABCDEF'>@@", html)
        self.assertIn("color:#FF5555'>-(&lt;old&gt;)</span>", html)
        self.assertIn("color:#00CC00'>+(A &amp; B)</span>", html)
        self.assertNotIn("missing tool", html)

    def test_snippets_report_omitted_checks(self):
        self.assertEqual(self.fmt.verdict(self.clean), 'Lint clean – no known faults')
        snippet = self.fmt.verdict_html(replace(self.clean, snippet=True))
        self.assertIn('program end not checked', snippet)
        self.assertIn('Not in the editor', snippet)

    def test_ambiguous_or_missing_code_is_unchecked(self):
        for count, text in ((0, "no code block"), (2, "2 code blocks")):
            attempt = verifier.Attempt("reply", None, count)
            result = verifier.Outcome((attempt,), None, False, verifier.NO_CODE)
            self.assertIn(text, self.fmt.verdict(result))
            self.assertNotIn('Lint clean', self.fmt.verdict_html(result))

    def test_rejected_correction_keeps_draft_and_lists_remaining_faults(self):
        rejected = replace(self.best, dropped=('M30',))
        result = verifier.Outcome((self.draft, rejected), self.draft, False, verifier.OUT_OF_ROUNDS)
        html = self.fmt.verdict_html(result)
        self.assertIn('1 finding remains', html)
        self.assertIn('1 rejected', html)
        self.assertIn('missing tool', html)
        self.assertIn(f'stopped after {verifier.MAX_CORRECTIONS} corrections', html)
        self.assertNotIn('Changed from the draft', html)

    def test_stop_reasons_retain_the_last_accepted_result(self):
        result = verifier.Outcome((self.draft,), self.draft, True, verifier.FAILED, '<b>Timeout</b>')
        for stop, text in ((verifier.FAILED, '<b>Timeout</b>'),
                           (verifier.REPEATED, 'findings of an earlier one'),
                           (verifier.NOT_SIMULATED, 'check it by hand'),
                           (verifier.NO_CODE, 'no single code block')):
            with self.subTest(stop=stop):
                html = self.fmt.verdict_html(replace(result, stop=stop))
                self.assertIn(text, html)
                self.assertIn('1 finding remains', html)
