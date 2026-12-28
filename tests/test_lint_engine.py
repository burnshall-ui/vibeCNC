import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from tests.plain_tools import without_limits
from vibe_cnc import tool_data
from vibe_cnc.diagnostics import Diagnostic, blocking, errors, is_lint_clean, summary, weight
from vibe_cnc.lint_engine import LintEngine, is_snippet

# Shared so a rename in the engine breaks the positive tests below loudly,
# instead of quietly emptying the filters and turning these tests green.
M_RULE = "PROTECTED_M_CODE"

FIXTURE = os.path.join(os.path.dirname(__file__), "fixtures", "reference.nc")

# What config.yaml actually asks for, so the header tests match the shop rules.
SHOP_HEADER = {
    "require_header_codes": ["G18", "G40", "G80", "G97"],
    "require_units": "G21",
    "require_origin": "G54",
}


def setUpModule():
    patch_tools = without_limits()
    patch_tools.start()
    unittest.addModuleCleanup(patch_tools.stop)


def make_cfg(**policy_overrides):
    policies = {
        "require_header_codes": [],
        "require_units": None,
        "require_origin": None,
        "protected_m_codes": [],
    }
    policies.update(policy_overrides)
    return SimpleNamespace(data={"policies": policies})


def rules(findings, rule):
    """The findings of one rule; a name ending in "_" takes every rule it begins."""
    if rule.endswith("_"):
        return [f for f in findings if f.rule.startswith(rule)]
    return [f for f in findings if f.rule == rule]


class IncompleteAnalysisTests(unittest.TestCase):
    def test_metric_header_cannot_hide_unsupported_execution(self):
        cfg = make_cfg(**SHOP_HEADER, protected_m_codes=[62])
        cfg.data["machine"] = {"chuck_z_limit": -100}
        engine = LintEngine(cfg)
        prefix = "G18 G21 G40 G80 G97 G54\nG99 S800 M03\nG00 X40 Z2\n"
        for word in ("G20 G01 Z-5 F0.1", "G17 G02 X44 Z2 I1 K0", "G19 G02 X44 Z2 I1 K0",
                     "G65 P9010 T0512 F123 S456", "M98 P1000",
                     "G66 P9010 T0512 F123 S456 X20 Z-10", "G66.1 P9010",
                     "G50 X100 Z50", "G10 L2 P1 Z-90", "G52 Z-80",
                     "G54.1 P1", "G12.1", "M78 P1000"):
            for snippet in (False, True):
                with self.subTest(word=word, snippet=snippet):
                    code = prefix + word + "\nG00 X200 Z200\n(M62)\nM30"
                    found = engine.run_all(code, snippet=snippet)
                    self.assertEqual([(d.line, d.rule, d.severity) for d in found],
                                     [(4, "SIMULATION_INCOMPLETE", "ERROR"),
                                      (6, "PROTECTED_M_CODE", "ERROR")])
            self.assertFalse(is_lint_clean(engine.run_all(word, snippet=True)))
        metric = engine.run_all(prefix + "G01 Z-127 F0.1\nG00 X200 Z200\nM30")
        self.assertEqual([d.line for d in rules(metric, "CHUCK_COLLISION")], [4, 5])

    def test_a_code_the_control_lacks_is_a_finding_of_its_own(self):
        found = LintEngine(make_cfg()).run_all(
            "G00 X20 Z2\nG91 G01 X-2 F0.1\nG95 (G43)\nM30\nG77", snippet=True)
        self.assertEqual([(d.line, d.token, d.severity) for d in rules(found, "UNKNOWN_G_CODE")],
                         [(2, "G91", "ERROR"), (3, "G95", "ERROR")])
        self.assertEqual([d.line for d in rules(found, "SIMULATION_INCOMPLETE")], [2])
        self.assertEqual(rules(LintEngine(make_cfg()).run_all("G53 X0", snippet=True),
                               "UNKNOWN_G_CODE"), [])

    def test_a_decimal_comma_is_named_and_can_be_corrected(self):
        # X30,5 was read as X30 without a word.
        found = LintEngine(make_cfg()).run_all("G01 X30,5 F0.1 (3,5)\nZ-5. ,C\nX40. ,C1.\nZ-9.", snippet=True)
        self.assertEqual([(d.line, d.token) for d in rules(found, "STRAY_COMMA")], [(1, ",5"), (2, ",C")])

    def test_a_word_that_is_no_letter_and_number_is_named_and_stops_the_simulation(self):
        # Each was read as far as it made sense, or left out, without a word.
        for word, wrong in (("X36..", "two decimal points"), ("X3.6.", "two decimal points"),
                            ("Z--12.", "sign"), ("Z-1-2.", "sign"), ("X5.-", "sign"), ("X+-3.", "sign"),
                            ("X", "X has no value"), ("Z-", "Z has no value"), ("X.", "X has no value"),
                            ("x", "X has no value"), ("X36.$", '"$"'), ("X=5", '"="'), ("X30/5", '"/"'),
                            ("X\uff130", '"\uff13"'), ("X3 6.", "space"), ("X 3 0 .", "space"),
                            ("GX30.", "G has no value"), ("36.", "without a letter"),
                            ("-5.", "without a letter"), ("PART", "no word")):
            with self.subTest(word=word):
                found = LintEngine(make_cfg()).run_all(f"G00 X50. Z2.\n{word} (X..)\nG01 Z-5. F0.1",
                                                       snippet=True)
                (named,) = rules(found, "MALFORMED_WORD")
                self.assertEqual((named.line, named.severity, named.token), (2, "ERROR", word))
                self.assertIn(wrong, named.message)
                (limit,) = rules(found, "SIMULATION_INCOMPLETE")
                self.assertIn("Stopped before line 2", limit.message)
        found = LintEngine(make_cfg()).run_all("G01 X30. Z F0.1 U1..", snippet=True)
        self.assertEqual([d.token for d in rules(found, "MALFORMED_WORD")], ["Z", "U1.."])
        found = LintEngine(make_cfg()).run_all("G01 X30. F0.1\nTURN THE PART, X IS FREE", snippet=True)
        self.assertEqual([d.token for d in rules(found, "MALFORMED_WORD")], ["TURN"])

    def test_a_word_left_open_after_a_corner_comma_is_named_once(self):
        found = LintEngine(make_cfg()).run_all("G01 X30. ,C F0.1\nZ-5. ,C1.. \nX40.", snippet=True)
        self.assertEqual([d.token for d in rules(found, "STRAY_COMMA")], [",C"])
        self.assertEqual([d.token for d in rules(found, "MALFORMED_WORD")], ["C1.."])

    def test_what_the_control_does_read_is_no_malformed_word(self):
        for line in ("%", "% O7", "O0001", ":0001", "O0001(SHAFT)", "O<SHAFT_1>", "", "   ", "\t",
                     "N10G96S180M03", "G 96 S 180", "X 30.", "X- 5.", "X+5.", "X-.5", "X.5 Z5",
                     "/N10 G00 X5.", "/2 G00 X5.", "N10 /3 X5.", "N10/X5.", "G01 X30.(NOTE)Z-5.", "X5.;$$",
                     "G01 X30. ,C1. F0.2", "Z-5.,R.5", "G71 P10 Q20 U0.4 W0.1", "G76 P010060 Q100 R0.",
                     "T0101 M08", "G28 U0 W0", "#100=5+-3", "IF [#1 EQ 1] GOTO 10", "X#1", "X[#1+2.]",
                     "GOTO 10", "WHILE [#1 LT 5] DO 1", "END 1"):
            with self.subTest(line=line):
                found = LintEngine(make_cfg()).run_all(f"G00 X50. Z2.\n{line}\nM30", snippet=True)
                self.assertEqual(rules(found, "MALFORMED_WORD"), [])
        # After the end nothing is read.
        found = LintEngine(make_cfg()).run_all("G00 X50. Z2.\nM30\n%\nANYTHING..", snippet=True)
        self.assertEqual(rules(found, "MALFORMED_WORD"), [])

    def test_header_codes_count_with_a_space_inside(self):
        found = LintEngine(make_cfg(**SHOP_HEADER)).run_all(
            "G 18 G21 G 40 G80 G97 G 54\nG00 X200 Z200\nM30")
        self.assertEqual(found, [])

    def test_checks_before_limit_and_source_findings_survive(self):
        cfg = make_cfg()
        cfg.data["machine"] = {"chuck_z_limit": -5}
        found = LintEngine(cfg).run_all("G00 X20 Z-10\nG20\nG76 P1.5")
        self.assertEqual([d.line for d in rules(found, "CHUCK_COLLISION")], [1])
        self.assertTrue(rules(found, "DECIMAL_POINT"))
        self.assertTrue(rules(found, "PROGRAM_END"))


class ProfileRulesTests(unittest.TestCase):
    def test_profile_selects_rules_and_program_end_but_collision_check_is_shared(self):
        from dataclasses import replace
        from vibe_cnc.controls import load_control

        class TestRules:
            def __init__(self, policies):
                self.token = policies["token"]

            @staticmethod
            def is_snippet(code):
                return "END" not in code

            def findings(self, lines, analysis, snippet, cards):
                return [Diagnostic(1, "INFO", "PROFILE", self.token)]

            def clearance_findings(self, analysis, snippet):
                return []

        cfg = make_cfg(token="configured")
        cfg.data["machine"] = {"chuck_z_limit": -5}
        base = load_control(cfg)
        control = replace(base, profile=replace(base.profile, lint_type=TestRules))
        engine = LintEngine(cfg, control=control)
        self.assertTrue(is_snippet("M30", control=control))
        self.assertFalse(is_snippet("END", control=control))
        findings = engine.run_all("G00 X20 Z2\nG01 Z-10")
        self.assertEqual([f.rule for f in findings], ["PROFILE", "CHUCK_COLLISION"])
        self.assertEqual(findings[0].message, "configured")


class LintEngineProtectedMTests(unittest.TestCase):
    """VC-10: the rule is 'a protected M-code was commented out', nothing wider."""

    def test_two_m_codes_on_one_line_are_not_an_override(self):
        engine = LintEngine(make_cfg(protected_m_codes=[62]))

        findings = engine.run_all("M62 M08")

        self.assertEqual(rules(findings, M_RULE), [])

    def test_active_protected_m_code_is_not_reported(self):
        engine = LintEngine(make_cfg(protected_m_codes=[8]))

        self.assertEqual(rules(engine.run_all("M8"), M_RULE), [])

    def test_commented_out_protected_m_code_is_reported(self):
        engine = LintEngine(make_cfg(protected_m_codes=[8]))

        findings = engine.run_all("(M8)\n; M8\nG01 X1 ; M8")

        self.assertEqual([f.line for f in rules(findings, M_RULE)], [1, 2, 3])
        self.assertIn("commented out", findings[0].message)

    def test_unprotected_m_code_in_a_comment_is_ignored(self):
        engine = LintEngine(make_cfg(protected_m_codes=[8]))

        self.assertEqual(rules(engine.run_all("(M9)"), M_RULE), [])

    def test_no_finding_appears_twice_for_the_same_line_and_rule(self):
        engine = LintEngine(make_cfg(protected_m_codes=[62, 63, 64, 65]))

        findings = engine.run_all("(M62 M63)")

        seen = [(f.line, f.rule, f.message) for f in findings]
        self.assertEqual(len(seen), len(set(seen)))


class LintEngineHeaderTests(unittest.TestCase):
    """VC-10: whole words, on code, however far down the header starts."""

    def test_code_inside_a_comment_does_not_satisfy_the_header(self):
        engine = LintEngine(LintEngineHeaderTests._cfg())

        findings = engine.run_all("(G18 ist hier nicht noetig)\nG21 G40 G80 G97 G54")

        self.assertEqual([f.message for f in rules(findings, "HEADER_CODE")],
                         ["G18 expected in header."])

    def test_a_longer_code_does_not_satisfy_a_shorter_one(self):
        engine = LintEngine(LintEngineHeaderTests._cfg())

        findings = engine.run_all("G180 G21 G40 G80 G97 G54")

        self.assertEqual([f.message for f in rules(findings, "HEADER_CODE")],
                         ["G18 expected in header."])

    def test_comment_block_does_not_push_the_header_out_of_range(self):
        engine = LintEngine(LintEngineHeaderTests._cfg())

        with open(FIXTURE, "r", encoding="utf-8") as handle:
            findings = engine.run_all(handle.read())

        self.assertEqual(rules(findings, "HEADER_CODE"), [])
        self.assertEqual(rules(findings, "UNITS"), [])
        self.assertEqual(rules(findings, "ORIGIN"), [])

    def test_a_genuinely_missing_header_is_still_reported(self):
        engine = LintEngine(LintEngineHeaderTests._cfg())

        findings = engine.run_all("G00 X50. Z2.\nG01 Z0. F0.2")

        self.assertEqual(len(rules(findings, "HEADER_CODE")), 4)
        self.assertEqual(len(rules(findings, "UNITS")), 1)
        self.assertEqual(len(rules(findings, "ORIGIN")), 1)

    @staticmethod
    def _cfg():
        return make_cfg(**SHOP_HEADER)


class LintEngineCycleFeedTests(unittest.TestCase):
    """VC-10: F0.25 is a normal turning feed, not a zero feed."""

    def test_ordinary_turning_feed_is_not_read_as_zero(self):
        engine = LintEngine(make_cfg())

        for feed in ("F0.25", "F0.15", "F0.08"):
            with self.subTest(feed=feed):
                findings = engine.run_all(f"G71 P100 Q200 U0.4 W0.1 {feed}")
                self.assertEqual(rules(findings, "VALUE_RANGE"), [])

    def test_zero_and_negative_feed_are_still_reported(self):
        engine = LintEngine(make_cfg())

        for feed in ("F0", "F0.0", "F0.00", "F-0.2"):
            with self.subTest(feed=feed):
                findings = engine.run_all(f"G71 P100 Q200 {feed}")
                self.assertEqual(len(rules(findings, "VALUE_RANGE")), 1)

    def test_cycle_block_without_a_feed_is_not_reported(self):
        # G71 is two blocks: depth and retract first, P/Q/U/W/F second. F is
        # modal besides, so its absence on one block means nothing.
        engine = LintEngine(make_cfg())

        self.assertEqual(rules(engine.run_all("G71 U1.5 R0.5"), "VALUE_RANGE"), [])


class LintEngineThreadingTests(unittest.TestCase):
    """What the parser works out about a G76 reaches the operator as a finding."""

    SETUP = "G00 X24. Z2.\nG76 P010060 Q100 R0.05\n"

    def test_a_sensible_thread_has_no_cycle_finding(self):
        engine = LintEngine(make_cfg())

        findings = engine.run_all(self.SETUP + "G76 X17.4 Z-30. P1300 Q400 F2.")

        self.assertEqual(rules(findings, "CYCLE_"), [])

    def test_a_runaway_pass_count_is_reported(self):
        # A first cut of one micron would be hundreds of thousands of passes --
        # unless the minimum cut in the first block (Q100 in SETUP, 0.1 mm)
        # keeps the count down, so this one sets none.
        engine = LintEngine(make_cfg())

        findings = engine.run_all("G00 X24. Z2.\nG76 P010060 Q0 R0.05\n"
                                  "G76 X17.4 Z-30. P1300 Q1 F2.")

        self.assertEqual(len(rules(findings, "CYCLE_")), 1)
        self.assertIn("passes", rules(findings, "CYCLE_")[0].message)

    def test_a_thread_with_no_height_is_reported(self):
        engine = LintEngine(make_cfg())

        findings = engine.run_all(self.SETUP + "G76 X17.4 Z-30. Q400 F2.")

        self.assertEqual(len(rules(findings, "CYCLE_")), 1)


class LintEngineRetractTests(unittest.TestCase):
    """VC-10: G28 and the U/W words are how a Fanuc lathe retracts."""

    def test_a_reference_run_clears_the_tool_until_it_is_placed_again(self):
        head = "G97 S500 M03\nT0101\nG00 X40. Z2.\nG01 Z-20. F0.2\nG28 U0 W0\n"
        engine = LintEngine(make_cfg())
        for tail, lines in (("T0303\nG28 U0 W0\nT0505", []),
                            ("G00 X42.\nT0303", []),               # Z is still at home
                            ("G00 X42. Z-10.\nT0303", [7]),        # back beside the part
                            ("G00 X42.\nZ-10.\nT0303", [8]),
                            ("G00 X42.\nZ5.\nT0303", [])):
            with self.subTest(tail):
                found = engine.run_all(head + tail, snippet=True)
                self.assertEqual([f.line for f in rules(found, "RETRACT_BEFORE_TOOL_CHANGE")], lines)

    def test_a_return_in_a_skipped_contour_clears_neither_checkpoint(self):
        code = ("G00 X40 Z-2 M03\nG71 U1\nG71 P10 Q20\nN10 G00 X30\n"
                "G28 U0 W0\nN20 G01 Z-5\nT0202\nM30")
        found = LintEngine(make_cfg()).run_all(code)
        self.assertEqual([(f.line, f.rule) for f in rules(found, "RETRACT_")],
                         [(7, "RETRACT_BEFORE_TOOL_CHANGE"), (8, "RETRACT_BEFORE_M30")])

    def test_change_is_before_the_move_and_program_end_after_it(self):
        code = "G01 Z-5 M03\nT0202 G00 Z2 M30"
        found = LintEngine(make_cfg()).run_all(code)
        self.assertEqual([f.rule for f in rules(found, "RETRACT_")], ["RETRACT_BEFORE_TOOL_CHANGE"])

    def test_g28_counts_as_a_retract(self):
        engine = LintEngine(make_cfg())

        self.assertEqual(rules(engine.run_all("G01 X10. Z-5.\nG28 U0 W0\nM30"),
                               "RETRACT_BEFORE_M30"), [])

    def test_incremental_retract_counts(self):
        engine = LintEngine(make_cfg())

        self.assertEqual(rules(engine.run_all("G00 W50.\nG00 U150.\nM30"),
                               "RETRACT_BEFORE_M30"), [])

    def test_program_that_never_pulls_z_clear_is_still_reported(self):
        engine = LintEngine(make_cfg())

        findings = engine.run_all("G01 X-5.\nG00 X200.\nM30")

        self.assertEqual(len(rules(findings, "RETRACT_BEFORE_M30")), 1)

    def test_what_follows_m30_does_not_push_the_retract_out_of_sight(self):
        # The tape end '%' after M30 took the place of the Z retract, so this
        # ordinary ending was reported. Blank lines and comments did the same.
        engine = LintEngine(make_cfg())
        for ending in ("M30\n%", "M30\n\n", "M30\n(END)", "M30\n%\n"):
            with self.subTest(ending=ending):
                code = "G01 X-5. F0.2\nG00 Z50.\nX200.\n" + ending

                self.assertEqual(rules(engine.run_all(code), "RETRACT_BEFORE_M30"), [])

    def test_the_finding_points_at_m30_not_at_what_follows(self):
        engine = LintEngine(make_cfg())

        findings = rules(engine.run_all("G01 X-5.\nG00 X200.\nN100M30\n%"), "RETRACT_BEFORE_M30")

        self.assertEqual([f.line for f in findings], [3])

    def test_m30_in_a_comment_ends_nothing(self):
        engine = LintEngine(make_cfg())

        findings = engine.run_all("G01 X-5.\nG00 X200.\n(no M30 here, the program goes on)")

        self.assertEqual(rules(findings, "RETRACT_BEFORE_M30"), [])


class SpindleTests(unittest.TestCase):
    """The spindle runs before the tool cuts. Three of six programs a model
    generated on 2026-11-21 never started it and came through lint clean."""

    RULE = "SPINDLE_NOT_STARTED"

    def found(self, code, snippet=False):
        return [(f.line, f.severity) for f in
                rules(LintEngine(make_cfg()).run_all(code, snippet=snippet), self.RULE)]

    def test_a_cut_without_m03_is_an_error_at_the_first_cut(self):
        code = "T0101\nG00 X52. Z2.\nG01 Z-15. F0.2\nX60.\nG00 Z50.\nX200.\nM30"

        self.assertEqual(self.found(code), [(3, "ERROR")])

    def test_a_started_spindle_is_no_finding(self):
        for start in ("G97 S800 M03", "G96 S180 M3", "G97 S500 M04", "G97 S500 M003"):
            with self.subTest(start=start):
                code = f"T0101\n{start}\nG00 X52. Z2.\nG01 Z-15. F0.2\nG00 Z50.\nX200.\nM30"
                self.assertEqual(self.found(code), [])

    def test_m03_on_the_block_of_the_cut_counts(self):
        self.assertEqual(self.found("G00 X52. Z2.\nG01 Z-15. F0.2 S500 M03\nM30"), [])

    def test_rapids_alone_need_no_spindle(self):
        self.assertEqual(self.found("T0101\nG00 X52. Z2.\nG00 X200. Z50.\nM30"), [])

    def test_a_cycle_without_the_spindle_is_found_at_the_cycle(self):
        code = ("T0101\nG00 X52. Z2.\nG71 U2. R0.5\nG71 P10 Q20 U0.4 W0.1 F0.25\n"
                "N10 G00 X30.\nN20 G01 Z-15. F0.1\nG00 Z50.\nX200.\nM30")

        self.assertEqual(self.found(code), [(3, "ERROR")])

    def test_a_cut_after_m05_is_found_again(self):
        code = ("G97 S800 M03\nG00 X52. Z2.\nG01 Z-15. F0.2\nM05\nG00 X52. Z2.\n"
                "G01 Z-10.\nX60.\nG00 Z50.\nM30")

        self.assertEqual(self.found(code), [(6, "ERROR")])    # modal G01, once

    def test_the_usual_end_after_m05_is_no_cut(self):
        # G28 U0 W0 has axis words with G01 still active.
        code = "G97 S800 M03\nG00 X52. Z2.\nG01 Z-15. F0.2\nG00 X60.\nM05\nG28 U0 W0\nM30"

        self.assertEqual(self.found(code), [])

    def test_a_dwell_and_g50_are_no_cuts(self):
        code = "G50 S2500\nG01 F0.2\nG04 X1.\nG00 X52. Z2.\nG50 X200. Z100.\nM30"

        self.assertEqual(self.found(code), [])

    def test_nothing_cuts_after_the_end(self):
        found = LintEngine(make_cfg()).run_all("M30\nG01 X10. Z-5. F0.2")
        self.assertEqual([(f.line, f.rule) for f in found], [(2, "CODE_AFTER_END")])

    def test_m30_is_not_m3_and_m50_is_not_m5(self):
        self.assertEqual(self.found("G01 X10 M30"), [(1, "ERROR")])
        self.assertFalse(self.found("G01 X10 M03\nM30"))
        self.assertEqual(self.found("G97 S800 M03\nM50\nG01 X10. Z-5. F0.2\nM30"), [])

    def test_a_snippet_gets_its_spindle_from_the_program_it_goes_into(self):
        self.assertEqual(self.found("G00 X52. Z2.\nG01 Z-15. F0.2", snippet=True), [])

    def test_thread_and_modal_cycle_repeats_are_cuts(self):
        self.assertEqual(self.found("G00 X40\nG32 Z-5 F2\nM30"), [(2, "ERROR")])
        for g, repeat in ((90, "X28"), (92, "X28"), (94, "Z-6")):
            with self.subTest(g=g):
                code = f"G00 X40 Z2\nG{g} X30 Z-5 F1 M04\nM05\n{repeat}\nM30"
                self.assertEqual(self.found(code), [(4, "ERROR")])

    def test_macro_arguments_and_skipped_blocks_do_not_cut_or_stop_the_spindle(self):
        self.assertFalse(self.found("G01 F1\nG65 P123 X4\nM30"))
        code = ("G00 X40 Z2 M03\nG71 U1\nG71 P10 Q20\nN10 G00 X30 M05\n"
                "N20 G01 Z-5\nG01 X32\nM30")
        self.assertFalse(self.found(code))

    def test_one_finding_until_the_spindle_runs_again(self):
        code = "G01 X10\nM05\nZ-1\nM03\nM05\nZ-2\nM30"
        self.assertEqual(self.found(code), [(1, "ERROR"), (6, "ERROR")])

    def test_the_sample_programs_start_their_spindles(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in sorted(os.listdir(os.path.join(root, "programs"))):
            with self.subTest(program=name), \
                    open(os.path.join(root, "programs", name), encoding="utf-8") as handle:
                self.assertEqual(self.found(handle.read()), [])


class LeadInTests(unittest.TestCase):
    def found(self, code):
        found = LintEngine(make_cfg()).run_all(code, snippet=True)
        return [(f.line, f.rule) for f in rules(found, "TNR_LEADIN_")]

    def test_first_move_including_the_enabling_line(self):
        self.assertEqual(self.found("G42 G00 X20"), [(1, "TNR_LEADIN_RAPID")])
        self.assertEqual(self.found("G42\nG28 U0 W0\nG00 X20\nZ2"), [(3, "TNR_LEADIN_RAPID")])
        self.assertEqual(self.found("G41\n(G01 X1)\n\n\n\n\nG04 X2\nW2"),
                         [(8, "TNR_LEADIN_RAPID")])
        self.assertEqual(self.found("G42\nG02 U4 R2"), [(2, "TNR_LEADIN_ARC")])

    def test_a_change_of_side_on_an_arc_is_no_lead_in(self):
        # A race roughed to and fro with a round insert, as it runs in a shop.
        race = ("G00 X110. Z-37.7\nG01 G41 X105. F0.35\nG03 Z-18.3 R20.825\nG02 G42 Z-37.7 R14.904\n"
                "G03 G41 Z-18.3 R12.25\nG00 G40 X130.")
        self.assertEqual(self.found(race), [])
        # Off and on again it is one.
        self.assertEqual(self.found(race + "\nG01 G41 Z-20.\nG40 X131.\nG41 G02 X133. Z-21. R5."),
                         [(9, "TNR_LEADIN_ARC")])

    def test_a_tool_without_a_radius_is_named_once(self):
        found = LintEngine(make_cfg()).run_all(
            "T0202\nG00 X50. Z2.\nG01 G41 X48. F0.2\nZ-5.\nG01 G42 X52.\nG40 X55.\nT0303\nG01 G41 X50.\n"
            "G40 X55.\nT0202\nG01 G41 X50.", snippet=True)
        self.assertEqual([(f.line, f.token) for f in rules(found, "TNR_NO_RADIUS")], [(3, "T02"), (8, "T03")])
        self.assertFalse(self.found("G42 G01 X20\nG02 Z-2 R2"))
        self.assertFalse(self.found("G42\nG01 W1\nG02 X2 R2"))

    def test_cancel_or_end_before_the_first_move(self):
        for end in ("G40", "G40 G00 U1", "M30"):
            self.assertFalse(self.found(f"G41\n{end}\nG00 X30"))


class LintEngineParserWarningTests(unittest.TestCase):
    """VC-16: geometry the parser rejects has to reach the operator."""

    def test_rejected_geometry_is_an_error_at_the_source_block(self):
        engine = LintEngine(make_cfg())
        for code, rule, line in (
            ("G00 X20 Z0\nG02 X30 Z-5 I0 K-1", "ARC_INVALID_CENTER", 2),
            ("G70 P10.5 Q20", "CYCLE_REFERENCE_INVALID", 1),
            ("G00 X40 Z2\nG71 U0.0001\nG71 P10 Q20\nN10 G01 X20\nN20 Z-10",
             "ROUGHING_LIMIT", 3),
        ):
            with self.subTest(rule=rule):
                findings = rules(engine.run_all(code, snippet=True), rule)
                self.assertEqual([(f.line, f.severity) for f in findings], [(line, "ERROR")])

    def test_impossible_r_geometry_is_reported(self):
        engine = LintEngine(make_cfg())

        findings = engine.run_all("G00 X0. Z0.\nG02 X40. Z-15. R1.")

        arc = rules(findings, "ARC_R_")
        self.assertEqual(len(arc), 1)
        self.assertEqual(arc[0].line, 2)
        self.assertIn("half the chord", arc[0].message)

    def test_impossible_r_in_a_cycle_contour_is_reported(self):
        # The contour is read by a parser of its own, whose warnings used to
        # go nowhere: the plot drew a straight line and the linter said nothing.
        engine = LintEngine(make_cfg())

        findings = engine.run_all("\n".join([
            "G00 X52. Z2.",
            "G71 U1.5 R0.5",
            "G71 P100 Q200 U0.4 W0.1 F0.25",
            "N100 G01 X20. F0.15",
            "N110 Z-10.",
            "N120 G02 X30. Z-15. R1.",
            "N200 G01 Z-30.",
            "G70 P100 Q200",
        ]))

        arc = rules(findings, "ARC_R_")
        self.assertEqual([f.line for f in arc], [6])

    def test_arc_without_a_centre_is_reported(self):
        engine = LintEngine(make_cfg())

        findings = engine.run_all("G00 X30. Z0.\nG02 X40. Z-5.")

        self.assertEqual(len(rules(findings, "ARC_NO_CENTER")), 1)

    def test_valid_geometry_produces_no_arc_finding(self):
        engine = LintEngine(make_cfg())

        findings = engine.run_all("G00 X30. Z0.\nG02 X40. Z-5. R5.")

        self.assertEqual([f for f in findings if f.rule.startswith("ARC")], [])

    def test_findings_come_back_in_program_order(self):
        engine = LintEngine(make_cfg(protected_m_codes=[8]))

        findings = engine.run_all("\n".join([
            "G00 X0. Z0.",
            "G02 X40. Z-15. R1.",   # parser: impossible radius
            "(M8)",                 # rule: protected M-code commented out
            "G00 X30. Z0.",
            "G02 X40. Z-5.",        # parser: no centre
        ]))

        lines = [f.line for f in findings]
        self.assertEqual(lines, sorted(lines))
        self.assertTrue(any(f.rule.startswith("ARC_R_") for f in findings))
        self.assertIn(M_RULE, [f.rule for f in findings])

    def test_a_parser_that_chokes_keeps_the_program_from_lint_clean(self):
        # It was caught and dropped: the geometry, chuck and retract checks
        # were skipped without a word, and a program that only passed the text
        # rules came out "lint clean -- no known faults".
        engine = LintEngine(make_cfg())
        with open(FIXTURE, encoding="utf-8") as f:
            program = f.read()
        self.assertTrue(is_lint_clean(engine.run_all(program)))

        with patch("vibe_cnc.gcode_parser.GCodeParser.parse",
                   side_effect=ValueError("bad arc")):
            findings = engine.run_all(program)
            piece = engine.run_all("G01 X30. Z-5. F0.2", snippet=True)

        failed = rules(findings, "PARSER_FAILED")
        self.assertEqual([(f.line, f.severity) for f in failed], [(1, "ERROR")])
        self.assertIn("ValueError: bad arc", failed[0].message)
        self.assertIn("did not run", failed[0].message)
        self.assertFalse(is_lint_clean(findings))
        # A piece of a program is drawn by the parser too.
        self.assertEqual(len(rules(piece, "PARSER_FAILED")), 1)

    def test_a_word_reader_failure_is_also_a_parser_failure(self):
        with patch("vibe_cnc.fanuc_blocks.code_only", side_effect=ValueError("broken word")):
            found = LintEngine(make_cfg()).run_all("M30", snippet=True)
        self.assertEqual([f.rule for f in found], ["PARSER_FAILED"])

    def test_a_parser_that_reads_the_program_adds_no_failure(self):
        engine = LintEngine(make_cfg())

        findings = engine.run_all("G00 X30. Z0.\nG02 X40. Z-5.")

        self.assertEqual(rules(findings, "PARSER_FAILED"), [])

    def test_every_finding_carries_the_keys_the_ui_reads(self):
        engine = LintEngine(make_cfg())

        findings = engine.run_all("G00 X0. Z0.\nG02 X40. Z-15. R1.")

        self.assertTrue(findings)
        for finding in findings:
            self.assertIsInstance(finding.line, int)
            self.assertIsInstance(finding.rule, str)
            self.assertIsInstance(finding.message, str)


class LintEngineCleanProgramTests(unittest.TestCase):
    """The reference program must lint clean, or it is not a reference."""

    def test_reference_program_has_no_findings_at_all(self):
        engine = LintEngine(make_cfg(protected_m_codes=[62, 63, 64, 65], **SHOP_HEADER))

        with open(FIXTURE, "r", encoding="utf-8") as handle:
            findings = engine.run_all(handle.read())

        self.assertEqual(findings, [])


class LintEngineNoseDirectionTests(unittest.TestCase):
    """VC-08: an unset tip number is said out loud, not silently assumed."""

    PROGRAM = "T0101\nG42\nG01 X20. Z-5. F0.2\nG40\n"

    def _compensation_findings(self, tool):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tools.json")
            with patch.object(tool_data, "TOOLS_JSON", path):
                tool_data.save_tools_json({"tool_table": [tool]})
                findings = LintEngine(make_cfg()).run_all(self.PROGRAM)
        return rules(findings, "TNR_")

    def test_tip_numbers_are_read_as_in_the_plot(self):
        for direction in ("2", "0", 0):
            with self.subTest(direction=direction):
                self.assertFalse(self._compensation_findings(
                    {"t": "1", "insert_radius_mm": 0.8, "nose_direction": direction}))
        for invalid in ("unknown", 2.5, None, False):
            with self.subTest(invalid=invalid):
                found = self._compensation_findings(
                    {"t": 1, "insert_radius_mm": 0.8, "nose_direction": invalid})
                self.assertEqual([f.rule for f in found], ["TNR_NO_NOSE_DIRECTION"])

    def test_unavailable_library_is_distinct_from_an_empty_tool(self):
        with patch.object(tool_data, "TOOLS_JSON", "/nonexistent/tools.json"):
            found = LintEngine(make_cfg()).run_all(self.PROGRAM, snippet=True)
        self.assertEqual([f.rule for f in found], ["TOOL_LIBRARY_UNAVAILABLE"])

    def test_one_library_for_the_program_and_both_contour_readers(self):
        from tests.test_stock_model import WELLE
        with patch.object(tool_data, "load_tools_json", return_value={"tool_table": []}) as load:
            LintEngine(make_cfg()).run_all(WELLE)
        self.assertEqual(load.call_count, 1)

    def test_a_new_analysis_sees_a_changed_radius(self):
        engine = LintEngine(make_cfg())
        tool = {"t": 1, "nose_direction": 2, "insert_radius_mm": 0.8}
        with patch.object(tool_data, "load_tools_json", return_value={"tool_table": [tool]}):
            self.assertFalse(engine.run_all(self.PROGRAM, snippet=True))
            tool["insert_radius_mm"] = "invalid"
            found = engine.run_all(self.PROGRAM, snippet=True)
        self.assertEqual([f.rule for f in found], ["TNR_NO_RADIUS"])

    def test_a_tool_without_a_tip_number_is_reported(self):
        findings = self._compensation_findings({"t": 1, "insert_radius_mm": 0.8})

        self.assertEqual(len(findings), 1)
        self.assertIn("nose_direction", findings[0].message)
        self.assertEqual(findings[0].line, 2)   # the G42 block

    def test_a_tool_with_a_tip_number_is_not(self):
        self.assertEqual(
            self._compensation_findings({"t": 1, "insert_radius_mm": 0.8,
                                         "nose_direction": 3}), [])

    def test_an_explicit_zero_counts_as_answered(self):
        # 0 means "nose point is the centre", which is a choice like any other.
        self.assertEqual(
            self._compensation_findings({"t": 1, "insert_radius_mm": 0.8,
                                         "nose_direction": 0}), [])

    def test_a_tip_number_outside_the_table_is_reported(self):
        findings = self._compensation_findings({"t": 1, "insert_radius_mm": 0.8,
                                                "nose_direction": 12})

        self.assertEqual(len(findings), 1)
        self.assertIn("nose_direction", findings[0].message)

    def test_a_missing_radius_is_reported_instead_not_as_well(self):
        # Without a radius nothing is offset at all, so the tip number makes no
        # difference and saying both would just be noise.
        findings = self._compensation_findings({"t": 1, "name": "no radius"})

        self.assertEqual(len(findings), 1)
        self.assertIn("insert_radius_mm", findings[0].message)


class GrooveStepTests(unittest.TestCase):
    """A grooving cycle that steps further than its blade is wide leaves a
    ring standing between two plunges. The blade's width is tools.json's."""

    BLADE = {"t": 7, "type": "groove", "width_mm": 3.0}
    G75 = "T0707\nG00 X32. Z-20.\nG75 R0.3\nG75 X25. Z-30. P500 Q{q} F0.05\n"

    def found(self, code, tool=BLADE):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "tools.json")
            with patch.object(tool_data, "TOOLS_JSON", path):
                tool_data.save_tools_json({"tool_table": [tool]})
                findings = LintEngine(make_cfg()).run_all(code, snippet=True)
        return rules(findings, "GROOVE_STEP_TOO_WIDE")

    def test_a_step_wider_than_the_blade_is_found(self):
        findings = self.found(self.G75.format(q=4000))

        self.assertEqual([(f.line, f.severity, f.token) for f in findings],
                         [(4, "WARNING", "Q4000")])
        self.assertIn("G75: Q4000 steps 4 mm in Z, more than the 3 mm blade of T07: 1 mm is "
                      "left standing between two plunges.", findings[0].message)
        self.assertIn("Q3000", findings[0].hint)

    def test_a_step_up_to_the_width_is_not(self):
        for q in (2500, 3000):
            with self.subTest(q=q):
                self.assertEqual(self.found(self.G75.format(q=q)), [])

    def test_a_face_groove_steps_p_in_x(self):
        code = "T0707\nG00 X26. Z2.\nG74 R0.3\nG74 X10. Z-2. P{p} Q1000 F0.05\n"

        self.assertEqual([f.token for f in self.found(code.format(p=3500))], ["P3500"])
        self.assertEqual(self.found(code.format(p=1500)), [])

    def test_only_a_cycle_that_steps_is_judged(self):
        # One plunge: no Z in the G75, no X in the G74 (a hole).
        self.assertEqual(self.found("T0707\nG00 X32. Z-20.\nG75 X25. P500 Q4000 F0.05\n"), [])
        self.assertEqual(self.found("T0707\nG00 X0. Z2.\nG74 Z-20. P4000 Q5000 F0.1\n"), [])

    def test_only_a_blade_with_a_width_is_judged(self):
        code = self.G75.format(q=4000)
        for tool in ({"t": 7, "type": "groove"},
                     {"t": 7, "type": "groove", "width_mm": 3.0, "nose_direction": 2},
                     {"t": 7, "type": "turn_rough", "width_mm": 3.0}):
            with self.subTest(tool=tool):
                self.assertEqual(self.found(code, tool), [])
        self.assertEqual(self.found(code.replace("T0707", "T0101")), [])

    def test_unreachable_groove_is_not_a_blade_step(self):
        self.assertFalse(self.found("M30\n" + self.G75.format(q=4000)))

    def test_a_pointed_step_is_left_to_the_decimal_point_rule(self):
        # Q4000. is a fault of its own; the control stops before it steps.
        self.assertEqual(self.found(self.G75.format(q="4000.")), [])


class LintEngineCycleDecimalPointTests(unittest.TestCase):
    """P and Q of G70-G76 take no decimal point; the parser would draw them anyway."""

    def _findings(self, code):
        return [f for f in rules(LintEngine(make_cfg()).run_all(code), "DECIMAL_POINT")
                if "decimal point" in f.message]

    def test_padding_and_spacing_do_not_change_the_path_or_the_card(self):
        from vibe_cnc.gcode_parser import GCodeParser
        original = "G00 X40\nG75 X26. P1.5 F0.05"
        compact = "G00 X40\nN10G0075X26.P1.5F0.05"
        self.assertEqual(GCodeParser().parse(original), GCodeParser().parse(compact))
        self.assertEqual([f.token for f in self._findings(compact)], ["P1.5"])
        self.assertEqual(self._findings(original), self._findings(compact))
        self.assertEqual([f.token for f in self._findings("G075X26.P+003.F0.1")], ["P+003."])
        self.assertFalse(self._findings("G0750X26.P1.5"))

    def test_packed_digits_and_the_sign_survive_normalization(self):
        found = LintEngine(make_cfg()).run_all("N1G076P000060Q100R0.1\nG071U-1.", snippet=True)
        self.assertEqual([f.token for f in rules(found, "VALUE_RANGE")], ["P000060", "U-1."])

    def test_a_pointed_peck_depth_in_a_groove_is_reported(self):
        findings = self._findings("G00 X32. Z-10.\nG75 R0.5\nG75 X26. P1.5 F0.05")

        self.assertEqual([f.line for f in findings], [3])
        self.assertIn("G75: P1.5", findings[0].message)
        self.assertIn("P1500 = 1.5 mm", findings[0].message)

    def test_the_same_groove_without_points_is_not(self):
        self.assertEqual(self._findings("G00 X32. Z-20.\nG75 R0.5\nG75 X26. Z-27. P1500 Q3000 F0.05"), [])

    def test_a_point_on_r_is_fine(self):
        # R is the return, the relief or the allowance: millimetres with a point.
        self.assertEqual(self._findings("G76 P010060 Q100 R0.05\nG76 X17.4 Z-30. R1.5 P1300 Q400 F2."), [])

    def test_every_pointed_word_of_a_thread_is_reported(self):
        # Q. at the end and .4 without a leading digit both count.
        findings = self._findings("G76 P010060 Q100. R0.05\nG76 X17.4 Z-30. P1300 Q.4 F2.")

        self.assertEqual([(f.line, f.message.split(" has")[0]) for f in findings],
                         [(1, "G76: Q100."), (2, "G76: Q.4")])

    def test_block_numbers_of_a_roughing_cycle_are_reported_as_block_numbers(self):
        findings = self._findings("G71 U1.5 R0.5\nG71 P100. Q200 U0.4 W0.1 F0.25")

        self.assertEqual(len(findings), 1)
        self.assertIn("G71: P100.", findings[0].message)
        self.assertIn("block numbers", findings[0].message)

    def test_a_block_written_without_spaces_is_read(self):
        findings = self._findings("N10G75X26.P1.5F0.05")

        self.assertEqual(len(findings), 1)
        self.assertIn("G75: P1.5", findings[0].message)

    def test_a_point_inside_a_comment_is_not_code(self):
        self.assertEqual(self._findings("G75 X26. P1500 F0.05 (NOT P1.5)"), [])

    def test_other_g_codes_are_left_alone(self):
        # G7 with a further digit is not a cycle, and a non-cycle block is not
        # this rule's business.
        self.assertEqual(self._findings("G700 P1.5\nG01 X20. Q1.5"), [])

    def test_a_packed_word_gets_no_guessed_fix(self):
        # P of the first G76 block is digits, mmrraa; 01.0060 means nothing.
        findings = self._findings("G76 P01.0060 Q100 R0.05")

        self.assertEqual(len(findings), 1)
        self.assertIn("packed digits (mmrraa)", findings[0].message)
        self.assertIsNone(findings[0].hint)


class CardRuleTests(unittest.TestCase):
    """The decimal-point and range rules come from the cycle cards in specs/."""

    def found(self, code, rule="VALUE_RANGE", engine=None):
        engine = engine or LintEngine(make_cfg())
        return [(f.line, f.token) for f in rules(engine.run_all(code, snippet=True), rule)]

    def test_a_feed_of_zero_or_below_in_any_cycle(self):
        # The hand-written rule knew G70-G72; the cards give every cycle its F.
        for code in ("G71 P10 Q20 U0.4 W0.1 F0", "G73 P10 Q20 F0.0", "G74 Z-20. Q2000 F-0.1",
                     "G75 X25. P1000 F0", "G76 X16.93 Z-30. P1534 Q400 F0"):
            with self.subTest(code=code):
                self.assertEqual(len(self.found(code)), 1)

    def test_a_negative_depth_of_cut_is_found_the_parser_reads_it_as_positive(self):
        self.assertEqual(self.found("G71 U-2. R0.5"), [(1, "U-2.")])

    def test_a_bad_feed_cannot_hide_a_missing_depth(self):
        for call, letter in (("G76 X20. Z-10. P900 F0", "Q"), ("G75 X20 F0", "P"),
                             ("G74 Z-10 F0", "Q")):
            with self.subTest(call=call):
                found = LintEngine(make_cfg()).run_all(call, snippet=True)
                self.assertEqual([f.rule for f in found], ["VALUE_RANGE", "CYCLE_NO_DEPTH"])
                self.assertIn(f"({letter})", found[1].message)

    def test_a_bad_height_cannot_hide_a_missing_first_cut(self):
        found = LintEngine(make_cfg()).run_all("G76 X20 Z-10 P0 F1", snippet=True)
        self.assertEqual([f.rule for f in found], ["VALUE_RANGE", "CYCLE_NO_DEPTH"])
        self.assertIn("(Q)", found[1].message)

    def test_setup_and_failed_call_are_two_locations(self):
        code = "G00 X40\nG71 U0\nG71 P10 Q20\nN10 G00 X30\nN20 G01 Z-5"
        found = LintEngine(make_cfg()).run_all(code, snippet=True)
        self.assertEqual([(f.line, f.rule) for f in found],
                         [(2, "VALUE_RANGE"), (3, "CYCLE_NO_DEPTH")])

    def test_a_thread_without_height_is_one_finding_not_two(self):
        # The parser says "nothing to cut" on the same line; the card names P.
        engine = LintEngine(make_cfg())
        findings = engine.run_all("G00 X24. Z5.\nG76 P020060 Q100 R0.05\n"
                                  "G76 X16.93 Z-30. P0 Q400 F2.5", snippet=True)

        self.assertEqual([(f.line, f.rule, f.token) for f in findings], [(3, "VALUE_RANGE", "P0")])
        self.assertEqual(findings[0].hint, "Give P a value above 0.")
        self.assertIn("thread height", findings[0].message)

    def test_a_step_of_zero_is_fine_a_peck_of_zero_is_not(self):
        # G75: P is the peck (above 0), Q the step along Z (0 for one plunge).
        self.assertEqual(self.found("G00 X42. Z-20.\nG75 X25. Z-20. P1000 Q0 F0.05"), [])
        self.assertEqual(self.found("G00 X42. Z-20.\nG75 X25. P0 F0.05"), [(2, "P0")])

    def test_the_same_letter_means_what_its_block_says(self):
        # U of the first G71 block is the depth, U of the second the allowance,
        # negative when boring.
        self.assertEqual(self.found("G71 P10 Q20 U-0.4 W0.1 F0.2"), [])

    def test_the_linter_follows_the_card(self):
        # Change the card, and the finding changes with it: nothing about
        # G75's P is written in the linter.
        from dataclasses import replace
        engine = LintEngine(make_cfg())
        card = engine.cards["G75"]
        second = card.blocks[1]
        lenient = replace(second.words["P"], decimal_point=True, min_exclusive=None)
        engine.cards = dict(engine.cards, G75=replace(
            card, blocks=(card.blocks[0], replace(second, words=dict(second.words, P=lenient)))))

        self.assertEqual(self.found("G75 X26. P1.5 F0.05", "DECIMAL_POINT", engine), [])
        self.assertEqual(self.found("G75 X26. P0 F0.05", "VALUE_RANGE", engine), [])
        self.assertEqual(len(self.found("G75 X26. P1.5 F0.05", "DECIMAL_POINT")), 1)


class SharedParseTests(unittest.TestCase):
    def test_foreign_or_untagged_snapshot_cannot_hide_a_collision(self):
        from dataclasses import replace
        from vibe_cnc.gcode_parser import GCodeParser
        code = "G00 X30 Z-60"
        analysis = GCodeParser(chuck_z=-50, chuck_diameter=60, tools={}).analyze(code)
        self.assertTrue(analysis.collisions)
        engine = LintEngine(machine_cfg())
        for control_id in ("another_control", None):
            with self.subTest(control_id=control_id):
                foreign = replace(analysis, control_id=control_id, collisions=())
                found = engine.run_all(code, parsed=foreign)
                self.assertTrue(rules(found, "CHUCK_COLLISION"))

    def test_only_the_same_text_and_machine_can_reuse_a_plot(self):
        from vibe_cnc.gcode_parser import GCodeParser
        code = "G00 X40 Z-10\nM30"
        parser = GCodeParser(chuck_z=-50, chuck_diameter=60)
        path = parser.parse(code)
        engine = LintEngine(machine_cfg())
        with patch.object(GCodeParser, "parse", side_effect=AssertionError("parsed twice")):
            self.assertFalse(engine.run_all(code, parsed=parser))
        other = LintEngine(machine_cfg(chuck_z=-5))
        self.assertTrue(rules(other.run_all(code, parsed=parser), "CHUCK_COLLISION"))
        changed = engine.run_all("G70 P1", parsed=parser)
        self.assertTrue(rules(changed, "CYCLE_REFERENCE_MISSING"))
        self.assertTrue(rules(engine.run_all("G32 Z-1"), "SPINDLE_NOT_STARTED"))
        self.assertIs(parser.toolpath, path)
        self.assertEqual(parser.program_end["line"], 2)

    def test_lint_reuses_a_program_analysis_snapshot_directly(self):
        from vibe_cnc.gcode_parser import GCodeParser
        code = "G00 X30. Z2.\nG02 X40. Z-3. R5.\nM30"
        analysis = GCodeParser(chuck_z=-50, chuck_diameter=60, tools={}).analyze(code)
        engine = LintEngine(machine_cfg())
        with patch.object(GCodeParser, "parse", side_effect=AssertionError("parsed twice")):
            findings = engine.run_all(code, parsed=analysis)
        # Arc clearance and spindle checks run directly off the ProgramAnalysis snapshot.
        self.assertTrue(rules(findings, "SPINDLE_NOT_STARTED"))
        self.assertTrue(rules(findings, "RETRACT_BEFORE_M30"))


class BlockTests(unittest.TestCase):
    def test_blocks_keep_source_and_number_spelling(self):
        from vibe_cnc.fanuc_blocks import read_blocks
        raw = "  N20g075X26.P+003.Q-.4 (M30)"
        block = read_blocks("\n" + raw)[1]
        self.assertEqual((block.line, block.raw, block.code), (2, raw, raw.split(" (")[0].strip()))
        self.assertEqual((block.g_codes, block.text("G")), ((75,), "075"))
        self.assertEqual((block.text("P"), block.text("Q")), ("+003.", "-.4"))
        self.assertIsNone(block.stop)

    def test_one_cleaning_per_source_line_including_reused_contours(self):
        from tests.test_stock_model import WELLE
        from vibe_cnc import fanuc_blocks
        with patch.object(fanuc_blocks, "code_only", wraps=fanuc_blocks.code_only) as clean:
            LintEngine(make_cfg()).run_all(WELLE)
        self.assertEqual(clean.call_count, len(WELLE.splitlines()))

    def test_an_end_in_a_skipped_contour_does_not_finish_the_program(self):
        code = "G00 X40\nG71 U1\nG71 P10 Q20\nN10 G00 X30\nN20 G01 Z-5 M30"
        self.assertTrue(rules(LintEngine(make_cfg()).run_all(code), "PROGRAM_END"))


class ContourCommentTests(unittest.TestCase):
    def test_only_a_second_executable_axis_selects_type_two(self):
        engine = LintEngine(make_cfg())
        for g, depth, axis, other, inc in ((71, "U", "X", "Z", "W"), (72, "W", "Z", "X", "U")):
            code = (f"G00 {axis}40\nG{g} {depth}1 R0.5\nG{g} P100 Q130\n"
                    f"N100 G00 {axis}30.{{}}\nG01 {other}-5.\n{axis}26.\nN130 {other}-10.")
            for suffix in ("", f" ({other}0)", f"; {inc}0", f" ({other}0", f" {other}0", f" {inc}0"):
                with self.subTest(g=g, suffix=suffix):
                    found = engine.run_all(code.format(suffix), snippet=True)
                    expected = [] if suffix.strip().startswith((other, inc)) else [3]
                    self.assertEqual([f.line for f in rules(found, "CYCLE_CONTOUR_TURNS_BACK")],
                                     expected)

    def test_the_index_and_the_contour_reader_see_the_same_labels(self):
        code = ("G00 X40\nG71 U1\nG71 P100 Q130\n(comment)N100 G00 X30\n"
                "G01 Z-5\n; N130\n(N130\n(face) N130 Z-10")
        self.assertFalse(rules(LintEngine(make_cfg()).run_all(code, snippet=True), "CYCLE_"))


class ContourReferenceTests(unittest.TestCase):
    def check_missing(self, call, line):
        from tests.test_stock_model import WELLE
        code = WELLE.replace(call + " Q230", call)
        found = rules(LintEngine(make_cfg()).run_all(code), "CYCLE_REFERENCE_MISSING")
        self.assertEqual([(f.line, f.severity) for f in found], [(line, "ERROR")])
        self.assertIn("missing Q", found[0].message)

    def test_welle_without_the_end_of_the_roughing_contour(self):
        self.check_missing("N150 G71 P160", 21)

    def test_welle_without_the_end_of_the_finishing_contour(self):
        self.check_missing("N240 G70 P160", 31)

    def test_incomplete_calls_are_never_setups(self):
        from vibe_cnc.gcode_parser import GCodeParser
        engine = LintEngine(make_cfg())
        for g in range(70, 74):
            for given, missing in (("P10", "Q"), ("Q20", "P"), ("", "P and Q")):
                if not given and g != 70:
                    continue
                with self.subTest(g=g, given=given):
                    call = f"G{g} {given} U2 W1 R3"
                    found = rules(engine.run_all(call, snippet=True), "CYCLE_")
                    self.assertEqual([f.rule for f in found], ["CYCLE_REFERENCE_MISSING"])
                    self.assertIn("missing " + missing, found[0].message)
                    parser = GCodeParser()
                    self.assertFalse(parser.parse(call).moves)
                    self.assertEqual((parser.cycle_depth, parser.cycle_retract), (0, 0))
                    self.assertIsNone(parser.pattern_passes)

    def test_setups_pairs_and_unknown_labels(self):
        engine = LintEngine(make_cfg())
        for g, setup in ((70, ""), (71, "G71 U1 R1"), (72, "G72 W1 R1"),
                         (73, "G73 U1 W1 R3")):
            with self.subTest(g=g):
                code = f"G00 X40 Z2\n{setup}\nG{g} P10 Q20\nN10 G00 X30 Z0\nN20 G01 X35 Z-5"
                self.assertFalse(rules(engine.run_all(code, snippet=True), "CYCLE_"))
                bad = engine.run_all(code.replace("Q20", "Q99"), snippet=True)
                self.assertEqual([f.rule for f in rules(bad, "CYCLE_")], ["CYCLE_BLOCKS_MISSING"])


class LintEngineCycleTests(unittest.TestCase):
    """VC-13/VC-15: a cycle that cannot be expanded says why."""

    def _cycle_findings(self, code):
        return rules(LintEngine(make_cfg()).run_all(code), "CYCLE_")

    def test_a_roughing_cycle_without_a_depth_is_reported(self):
        findings = self._cycle_findings("\n".join([
            "G00 X52. Z2.",
            "G71 P100 Q200 U0.4 W0.1 F0.25",
            "N100 G01 X20. F0.15",
            "N200 Z-10.",
        ]))

        self.assertEqual(len(findings), 1)
        self.assertIn("depth of cut", findings[0].message)

    def test_block_numbers_that_name_nothing_are_reported(self):
        findings = self._cycle_findings("\n".join([
            "G00 X52. Z2.",
            "G71 U1.5 R0.5",
            "G71 P900 Q950 U0.4 W0.1 F0.25",
            "N100 G01 X20. F0.15",
        ]))

        self.assertEqual(len(findings), 1)
        self.assertIn("P900/Q950", findings[0].message)

    def test_a_thread_block_with_nowhere_to_go_is_reported(self):
        findings = self._cycle_findings("G00 X22. Z2.\nG92 X22. Z2. F1.5")

        self.assertEqual(len(findings), 1)
        self.assertIn("nothing to cut", findings[0].message)

    def test_a_cycle_that_expands_says_nothing(self):
        findings = self._cycle_findings("\n".join([
            "G00 X52. Z2.",
            "G71 U1.5 R0.5",
            "G71 P100 Q200 U0.4 W0.1 F0.25",
            "N100 G01 X20. F0.15",
            "N200 Z-10.",
        ]))

        self.assertEqual(findings, [])


def machine_cfg(chuck_z=-50.0, chuck_diameter=60.0, **policy_overrides):
    cfg = make_cfg(**policy_overrides)
    cfg.data["machine"] = {"chuck_z_limit": chuck_z, "chuck_diameter": chuck_diameter}
    return cfg


class DiagnosticShapeTests(unittest.TestCase):
    """Every finding is a Diagnostic with a stable id and a severity."""

    def test_every_finding_is_a_diagnostic(self):
        findings = LintEngine(make_cfg(**SHOP_HEADER)).run_all(
            "G96 S150 M03\nG71 U1. R0.5\nG71 P10 Q20 U0.4 W0.1 F0\nG76 X17. Z-30.\nM30")

        self.assertTrue(findings)
        for f in findings:
            self.assertIsInstance(f, Diagnostic)
            self.assertIn(f.severity, ("ERROR", "WARNING", "INFO"))
            self.assertRegex(f.rule, r"^[A-Z0-9_]+$")

    def test_severity_follows_the_consequence(self):
        engine = LintEngine(make_cfg(require_header_codes=["G18", "G40"], require_units="G21",
                                     require_origin="G54"))
        findings = engine.run_all("G96 S150 M03\nG00 X30. Z2.\nG76 X17. Z-30.\nM30")
        severity = {(f.rule, f.token): f.severity for f in findings}

        # Compensation or inch mode left over from another program can crash.
        self.assertEqual(severity[("HEADER_CODE", "G40")], "ERROR")
        self.assertEqual(severity[("UNITS", "G21")], "ERROR")
        # A rule about form.
        self.assertEqual(severity[("HEADER_CODE", "G18")], "WARNING")
        self.assertEqual(severity[("ORIGIN", "G54")], "WARNING")
        # Overspeed near the centre.
        self.assertEqual(severity[("G50_BEFORE_G96", "G96")], "ERROR")
        # A hint, not a finding.
        self.assertEqual([f.severity for f in rules(findings, "G76_CHECK")], ["INFO"])

    def test_what_cannot_be_cut_is_an_error_and_a_short_drawing_a_warning(self):
        engine = LintEngine(make_cfg())
        impossible = engine.run_all("G00 X0. Z0.\nG02 X40. Z-15. R1.")
        many = engine.run_all("G00 X24. Z2.\nG76 P010060 Q0 R0.05\nG76 X17.4 Z-30. P1300 Q1 F2.")

        self.assertEqual({f.severity for f in rules(impossible, "ARC_R_")}, {"ERROR"})
        self.assertEqual([f.severity for f in rules(many, "CYCLE_TOO_MANY_PASSES")], ["WARNING"])

    def test_a_pointed_p_or_q_says_what_to_write_instead(self):
        engine = LintEngine(make_cfg())
        groove = rules(engine.run_all("G75 R0.3\nG75 X26. Z-25. P1.5 Q2500 F0.05"), "DECIMAL_POINT")
        rough = rules(engine.run_all("G71 U1. R0.5\nG71 P100. Q200 U0.4 W0.1 F0.25"), "DECIMAL_POINT")

        self.assertEqual([(f.token, f.hint, f.related_code) for f in groove],
                         [("P1.5", "Write P1500.", "G75")])
        self.assertEqual([(f.token, f.hint) for f in rough], [("P100.", "Write P100.")])

    def test_a_finding_for_a_model_carries_no_empty_fields(self):
        finding = Diagnostic(line=3, severity="ERROR", rule="X", message="m")

        self.assertEqual(finding.as_dict(), {"line": 3, "severity": "ERROR", "rule": "X", "message": "m"})

    def test_lint_clean_means_no_error_and_no_warning(self):
        info = Diagnostic(1, "INFO", "G76_CHECK", "hint")
        warning = Diagnostic(1, "WARNING", "ORIGIN", "G54 expected.")
        error = Diagnostic(2, "ERROR", "UNITS", "G21 (mm) expected.")

        self.assertTrue(is_lint_clean([]))
        self.assertTrue(is_lint_clean([info]))
        self.assertFalse(is_lint_clean([info, warning]))
        self.assertEqual(blocking([info, warning, error]), [warning, error])
        # An ERROR outweighs any number of WARNINGs.
        self.assertLess(weight([warning, warning, warning]), weight([error]))

    def test_the_count_names_each_severity_worst_first(self):
        # The window called every finding an error: three notes read as
        # "3 errors found", and the simulation asked about them.
        info = Diagnostic(1, "INFO", "G76_CHECK", "hint")
        warning = Diagnostic(1, "WARNING", "ORIGIN", "G54 expected.")
        error = Diagnostic(2, "ERROR", "UNITS", "G21 (mm) expected.")

        self.assertEqual(summary([info, warning, error, warning]), "1 error, 2 warnings, 1 note")
        self.assertEqual(summary([info, info, info]), "3 notes")
        self.assertEqual(summary([]), "no findings")
        self.assertEqual(errors([info, warning, error]), [error])
        self.assertEqual(errors([info, warning, warning]), [])


class ChuckCollisionTests(unittest.TestCase):
    """A move into the chuck was drawn red and reported nowhere else."""

    def test_a_move_into_the_jaws_is_an_error_on_its_line(self):
        findings = LintEngine(machine_cfg()).run_all("G00 X40. Z2.\nG01 Z-60. F0.2\nG00 X100.")

        hits = rules(findings, "CHUCK_COLLISION")
        # The retract on line 3 starts at Z-60 inside the jaws and runs out
        # through them: a second collision, not a repeat of the first.
        self.assertEqual([(f.line, f.severity) for f in hits], [(2, "ERROR"), (3, "ERROR")])
        self.assertIn("Z-50", hits[0].message)
        self.assertIn("Ø60", hits[0].message)

    def test_a_move_outside_the_jaws_is_not(self):
        findings = LintEngine(machine_cfg()).run_all("G00 X80. Z2.\nG01 Z-60. F0.2\nG00 X100.")

        self.assertEqual(rules(findings, "CHUCK_COLLISION"), [])

    def test_without_a_chuck_diameter_every_diameter_behind_the_face_counts(self):
        findings = LintEngine(machine_cfg(chuck_diameter=None)).run_all("G00 X80. Z2.\nG01 Z-60. F0.2")

        hits = rules(findings, "CHUCK_COLLISION")
        self.assertEqual([f.line for f in hits], [2])
        self.assertIn("no chuck diameter is set", hits[0].message)

    def test_without_a_configured_chuck_nothing_is_guessed(self):
        # The parser's own default face is -5; reporting against it would turn
        # every ordinary turning pass into a collision.
        findings = LintEngine(make_cfg()).run_all("G00 X40. Z2.\nG01 Z-60. F0.2")

        self.assertEqual(rules(findings, "CHUCK_COLLISION"), [])


class SnippetTests(unittest.TestCase):
    """A generated piece of a program is not held to the rules of a whole one."""

    G71 = "G00 X42. Z2.\nG71 U1. R0.5\nG71 P10 Q20 U0.4 W0.1 F0.25\nN10 G00 X30.\nN20 G01 Z-20."

    def test_code_without_an_end_is_a_snippet(self):
        self.assertTrue(is_snippet(self.G71))
        self.assertTrue(is_snippet("G00 X30. Z2. (then M30)"))      # a comment ends nothing
        self.assertTrue(is_snippet("G01 Z-5. F0.1\nM300"))
        self.assertFalse(is_snippet(self.G71 + "\nM30"))
        self.assertFalse(is_snippet("G00 X30.\nM02"))
        self.assertFalse(is_snippet("G00 X30.\nM2"))
        self.assertFalse(is_snippet("G00 X30.\nM99"))

    def test_a_snippet_has_no_header_g50_retract_or_open_compensation_findings(self):
        engine = LintEngine(make_cfg(**SHOP_HEADER))
        code = "G96 S150 M03\nG42\nG01 X30. Z-5. F0.2\n" + self.G71

        as_program = {f.rule for f in engine.run_all(code)}
        as_snippet = {f.rule for f in engine.run_all(code, snippet=True)}

        self.assertTrue({"HEADER_CODE", "UNITS", "G50_BEFORE_G96", "TNR_OPEN_AT_END"} <= as_program)
        self.assertEqual(as_snippet & {"HEADER_CODE", "UNITS", "ORIGIN", "G50_BEFORE_G96",
                                       "RETRACT_BEFORE_M30", "TNR_OPEN_AT_END"}, set())

    def test_the_rules_of_a_cycle_and_a_collision_still_apply_to_a_snippet(self):
        engine = LintEngine(machine_cfg(protected_m_codes=[62]))
        code = ("G75 R0.3\nG75 X26. Z-25. P1.5 Q2500 F0.05\n"
                "G71 U1. R0.5\nG71 P10 Q20 U0.4 W0.1 F0\n(M62)\nG01 X40. Z-60. F0.2")

        found = {f.rule for f in engine.run_all(code, snippet=True)}

        self.assertTrue({"DECIMAL_POINT", "VALUE_RANGE", "PROTECTED_M_CODE",
                         "CHUCK_COLLISION"} <= found, found)


class RunTogetherWordTests(unittest.TestCase):
    """N10G96S180M03 is a legal block. The word boundaries the older rules
    searched for are not there between a digit and a letter, so the block
    was not seen; and a G50 in a comment was taken for the limit."""

    G96 = "G96 S180 M03\nG00 X40. Z5.\nG01 Z-20. F0.2\nG00 X60.\nZ50.\nM30"

    def found(self, code, rule):
        return [f.line for f in rules(LintEngine(make_cfg()).run_all(code), rule)]

    def test_a_g50_in_a_comment_limits_nothing(self):
        self.assertEqual(self.found("(G50)\n" + self.G96, "G50_BEFORE_G96"), [2])
        self.assertEqual(self.found("G00 X60. (G50 S2500 is in the setup sheet)\n" + self.G96,
                                    "G50_BEFORE_G96"), [2])

    def test_a_run_together_g96_is_seen(self):
        self.assertEqual(self.found(self.G96.replace("G96 S180 M03", "N10G96S180M03"),
                                    "G50_BEFORE_G96"), [1])

    def test_a_negative_s_is_not_a_speed_limit(self):
        from vibe_cnc.gcode_parser import GCodeParser
        code = "N5G050S-2500\n" + self.G96
        self.assertEqual(self.found(code, "G50_BEFORE_G96"), [2])
        parser = GCodeParser()
        parser.parse(code)
        self.assertEqual(parser.modal[1]["s_max"], 0)

    def test_only_a_g50_with_an_s_is_the_limit(self):
        # G50 X Z sets the coordinate system; it limits nothing.
        self.assertEqual(self.found("G50 X0 Z0\n" + self.G96, "G50_BEFORE_G96"), [2])
        self.assertEqual(self.found("N5G50S2500\n" + self.G96, "G50_BEFORE_G96"), [])
        self.assertEqual(self.found("G50 S2500\n" + self.G96, "G50_BEFORE_G96"), [])

    def test_a_run_together_header_is_a_header(self):
        engine = LintEngine(make_cfg(**SHOP_HEADER))

        found = engine.run_all("%\nO0001\nG18G21G40G80G97\nG54\nM30\n%")

        self.assertEqual(rules(found, "HEADER_CODE") + rules(found, "UNITS")
                         + rules(found, "ORIGIN"), [])

    def test_a_run_together_reference_return_is_a_retract(self):
        self.assertEqual(self.found("G01 X10. Z-5. F0.2\nN100G28U0W0\nM30", "RETRACT_BEFORE_M30"),
                         [])

    def test_run_together_compensation_is_seen(self):
        code = "G00 X40. Z5.\nN20G42G01X30.Z0F0.2\nG01 Z-20.\nG00 X60.\nZ50.\nM30"
        self.assertEqual(self.found(code, "TNR_OPEN_AT_END"), [6])
        self.assertEqual(self.found(code.replace("G00 X60.", "G40 G00 X60."), "TNR_OPEN_AT_END"),
                         [])

    def test_g960_and_a_value_of_96_are_no_g96(self):
        self.assertEqual(self.found("G960 S180\nG00 X96.\nM30", "G50_BEFORE_G96"), [])


class WhereTheToolEndsTests(unittest.TestCase):
    """Before M30 the tool stands clear of the part. The rule read the text
    before: an X and a Z word in the last three lines were a retract, so a
    G01 into the part right before M30 passed."""

    def found(self, code):
        return rules(LintEngine(make_cfg()).run_all(code), "RETRACT_BEFORE_M30")

    def test_a_cut_into_the_part_is_no_retract(self):
        findings = self.found("G00 X40. Z5.\nG01 X30. Z0 F0.2\nM30")

        self.assertEqual([f.line for f in findings], [3])
        # Where the cut ends, not where it starts: Z5 is where the rapid
        # stopped, in the air. The rule called that "cut up to Z5".
        self.assertIn("ends at Z0, and the program cuts at Z0 (line 2)", findings[0].message)
        self.assertNotIn("Z5", findings[0].message)

    def test_in_front_of_everything_cut_is_clear_whichever_axis_went_first(self):
        for ending in ("G00 Z50.\nX200.", "G00 X200.\nZ50.", "G00 X200. Z50."):
            with self.subTest(ending=ending):
                self.assertEqual(self.found(f"G00 X40. Z2.\nG01 Z-20. F0.2\n{ending}\nM30"), [])

    def test_a_reference_return_after_the_last_move_is_clear(self):
        self.assertEqual(self.found("G00 X40. Z2.\nG01 Z-20. F0.2\nG28 U0 W0\nM30"), [])
        self.assertEqual(self.found("G00 X40. Z2.\nG01 Z-20. F0.2\nG30 U0 W0\nM05\nM30"), [])

    def test_a_move_back_after_the_reference_return_is_judged(self):
        found = self.found("G00 X40. Z2.\nG01 Z-20. F0.2\nG28 U0 W0\nG00 X30. Z-10.\nM30")

        self.assertEqual([f.line for f in found], [5])

    def test_the_face_of_the_stock_counts(self):
        # Nothing was cut in front of Z0, but the blank stands to Z3.
        code = "(STOCK D50 L80 Z3)\nG00 X52. Z0\nG01 X-1. F0.2\nG00 Z2.\nX100.\nM30"
        self.assertEqual(len(self.found(code)), 1)
        self.assertEqual(self.found(code.replace("G00 Z2.", "G00 Z5.")), [])

    def test_an_arc_that_bulges_forward_counts(self):
        # The arc runs from Z-2 back to Z-2 over a half circle that reaches
        # Z0, so Z-1 is still inside what it cut; its two ends say Z-2.
        code = "G00 X40. Z-2.\nG02 X32. Z-2. I-2. K0 F0.1\nG00 Z-1.\nX100.\nM30"
        self.assertEqual(len(self.found(code)), 1)
        self.assertEqual(self.found(code.replace("G00 Z-1.", "G00 Z1.")), [])

    def test_m02_ends_a_program_too_and_m99_hands_back_to_its_caller(self):
        cut = "G00 X40. Z5.\nG01 X30. Z0 F0.2\n"
        self.assertEqual([f.message.split(" ")[1] for f in self.found(cut + "M02")], ["M02"])
        self.assertEqual(self.found(cut + "M99"), [])

    def test_without_a_cut_there_is_nothing_to_stand_clear_of(self):
        self.assertEqual(self.found("G00 X40. Z5.\nM30"), [])


class TheFaceTests(unittest.TestCase):
    """The tool is judged against the face of the part: the STOCK comment's,
    or Z0 without one. The rule took the highest Z any cutting move touched,
    the start of a feed move in the air included, and so reported a tool left
    at a cycle's start point in front of the face (operator's decision of
    2026-11-21: that is a retract; beside the part is not)."""

    ROUGH = ("G00 X42. Z2.\nG71 U1.5 R0.5\nG71 P10 Q20 U0.4 W0.1 F0.25\n"
             "N10 G00 X16.\nN20 G01 X40. Z-36. F0.15\nG70 P10 Q20\n")

    def found(self, code):
        return rules(LintEngine(make_cfg()).run_all(code), "RETRACT_BEFORE_M30")

    def test_a_cycle_start_in_front_of_the_face_is_a_retract(self):
        # G70 ends at X42 Z2. The last G71 pass, shifted by W0.1, starts at Z2.1.
        self.assertEqual(self.found("(STOCK D40 L50)\n" + self.ROUGH + "M30"), [])
        self.assertEqual(self.found(self.ROUGH + "M30"), [])

    def test_a_thread_and_a_drill_start_in_front_of_the_face_too(self):
        thread = "G00 X24. Z5.\nG76 P020060 Q100 R0.05\nG76 X16.93 Z-30. P1534 Q400 F2.5\nM30"
        drill = "G00 X0. Z1.\nG74 R0.5\nG74 Z-25. Q5000 F0.12\nM30"
        self.assertEqual(self.found(thread), [])
        self.assertEqual(self.found(drill), [])

    def test_a_cycle_start_beside_the_part_is_none(self):
        groove = "(STOCK D40 L50)\nG00 X42. Z-20.\nG75 R0.5\nG75 X30. P1000 F0.05\nM30"

        findings = self.found(groove)

        self.assertEqual([f.line for f in findings], [5])
        self.assertIn("ends at Z-20, and the face of the blank (STOCK comment) is at Z0",
                      findings[0].message)

    def test_without_a_stock_comment_the_face_is_z0(self):
        beside = "G00 X30. Z2.\nG01 Z-20. F0.2\nG00 X32.\nZ-10.\nM30"

        findings = self.found(beside)

        self.assertEqual(len(findings), 1)
        self.assertIn("with no STOCK comment the face is taken at the work zero, Z0",
                      findings[0].message)

    def test_a_cut_further_out_than_the_face_counts(self):
        # Faced at Z1: the part stands to Z1 at least, whatever the comment says.
        facing = "G00 X52. Z1.\nG01 X-1. F0.2\nG00 Z0.5\nX100.\nM30"
        self.assertIn("the program cuts at Z1 (line 2)", self.found(facing)[0].message)
        self.assertIn("the program cuts at Z1 (line 3)",
                      self.found("(STOCK D50 L80)\n" + facing)[0].message)
        self.assertEqual(self.found(facing.replace("G00 Z0.5", "G00 Z1.5")), [])

    def test_the_demo_program_is_told_where_it_cut(self):
        # It feeds from Z2 onto the face, faces it at Z0 and pulls out in X
        # alone: still at the face. The finding said "cut up to Z2", the
        # start of the feed move, where nothing is cut.
        demo = "G00 X36. Z2.\nG01 Z0. F0.25\nX-5.\nG00 X200.\nM30"

        findings = self.found(demo)

        self.assertEqual([f.line for f in findings], [5])
        self.assertIn("ends at Z0, and the program cuts at Z0 (line 2)", findings[0].message)
        self.assertNotIn("Z2", findings[0].message)


class ToolChangeTests(unittest.TestCase):
    """The turret indexes with the tool clear of the part, judged as before
    M30: in front of the face and of what was cut, or after a G28/G30."""

    CUT = "G00 X40. Z2.\nG01 Z-20. F0.2\n"

    def found(self, code, snippet=False):
        return rules(LintEngine(make_cfg()).run_all(code, snippet=snippet),
                     "RETRACT_BEFORE_TOOL_CHANGE")

    def test_a_tool_change_beside_the_part_is_found(self):
        # Pulled out in X alone: beside the part at Z-20.
        findings = self.found("T0101\n" + self.CUT + "G00 X60.\nT0202\nM30")

        self.assertEqual([(f.line, f.severity, f.token) for f in findings],
                         [(5, "ERROR", "T0202")])
        self.assertIn("At the change to T0202 the tool still stands at the part: it is at "
                      "Z-20, and with no STOCK comment the face is taken at the work zero, Z0.",
                      findings[0].message)
        self.assertNotIn("same block", findings[0].message)

    def test_in_front_of_the_part_or_after_a_reference_return_is_clear(self):
        for retract in ("G00 Z50.\nX200.", "G00 X200. Z50.", "G00 Z0.5", "G28 U0 W0",
                        "G30 U0 W0\nM05"):
            with self.subTest(retract=retract):
                self.assertEqual(self.found(f"T0101\n{self.CUT}{retract}\nT0202\nM30"), [])

    def test_the_face_of_the_stock_and_what_was_cut_count(self):
        faced = "(STOCK D50 L80 Z3)\nT0101\nG00 X52. Z1.\nG01 X-1. F0.2\nG00 Z2.\nT0202\nM30"
        self.assertEqual(len(self.found(faced)), 1)
        self.assertEqual(self.found(faced.replace("G00 Z2.", "G00 Z5.")), [])
        # Faced at Z1 without a comment: the part stands to Z1.
        self.assertIn("it is at Z0.5, and the program cuts at Z1 (line 3)",
                      self.found(faced.replace("(STOCK D50 L80 Z3)\n", "")
                                 .replace("G00 Z2.", "G00 Z0.5"))[0].message)

    def test_roughing_then_finishing_with_the_next_tool_is_clear(self):
        # G71 with one tool, G70 with the next: the T stands where G71 came
        # back to, the cycle's start point in front of the face.
        code = (TheFaceTests.ROUGH.replace("G70 P10 Q20\n", "") + "T0202\nG70 P10 Q20\n"
                "G00 X100. Z50.\nM30")
        self.assertEqual(self.found("T0101\n" + code), [])

    def test_a_move_after_the_reference_return_is_judged(self):
        found = self.found("T0101\n" + self.CUT + "G28 U0 W0\nG00 X30. Z-10.\nT0202\nM30")

        self.assertEqual([f.line for f in found], [6])

    def test_a_reference_return_in_the_t_block_is_no_retract(self):
        # The control alarms on it (PS0245); the tool has not left.
        self.assertEqual([f.line for f in self.found("T0101\n" + self.CUT + "G28 U0 W0 T0202\n"
                                                     "M30")], [4])

    def test_the_t_block_s_own_move_comes_too_late(self):
        found = self.found("T0101\n" + self.CUT + "G00 X200. Z50. T0202\nM30")

        self.assertEqual([f.line for f in found], [4])
        self.assertIn("it is at Z-20", found[0].message)
        self.assertIn("The same block moves the tool", found[0].message)
        # Retracted first, the T on the way to the next cut is clear.
        self.assertEqual(self.found("T0101\n" + self.CUT + "G00 X200. Z50.\n"
                                    "G00 X42. Z2. T0202\nM30"), [])

    def test_only_a_t_that_indexes_is_judged(self):
        # T0100 cancels tool 1's offset, T0 selects no tool: neither turns
        # the turret. Before anything is cut the parser does not know where
        # the tool is: it starts at the work zero, on the face.
        self.assertEqual(self.found("T0101\n" + self.CUT + "G00 X60.\nT0100\nM30"), [])
        self.assertEqual(self.found("T0101\n" + self.CUT + "G00 X60.\nT0000\nM30"), [])
        self.assertEqual(self.found("T0101\nG00 X60. Z-20.\nT0202\nM30"), [])
        # After T0100 tool 1 is still in; T0202 called twice indexes once.
        self.assertEqual([f.line for f in self.found("T0101\n" + self.CUT + "G00 X60.\n"
                                                     "T0100\nT0202\nM30")], [6])
        self.assertEqual([f.line for f in self.found("T0101\n" + self.CUT + "G00 X60.\n"
                                                     "T0202\nT0202\nM30")], [5])

    def test_a_piece_of_a_program_is_judged_too(self):
        # Nothing about it needs the whole program: the cut and the change
        # are both in the piece.
        self.assertEqual(len(self.found(self.CUT + "G00 X60.\nT0202\n", snippet=True)), 1)

    def test_the_sample_programs_change_tools_clear_of_the_part(self):
        folder = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                              "programs")
        for name in sorted(os.listdir(folder)):
            with self.subTest(program=name):
                with open(os.path.join(folder, name), encoding="utf-8") as handle:
                    self.assertEqual(self.found(handle.read()), [])


class ProgramEndTests(unittest.TestCase):
    """A whole program ends; a piece of one need not. What follows the end is
    never run, so it is no fault of the program -- but it is said."""

    def test_a_program_without_m30_is_reported(self):
        engine = LintEngine(make_cfg())

        findings = rules(engine.run_all("G00 X40. Z5.\nG01 Z-20. F0.2\nG00 X60."), "PROGRAM_END")

        self.assertEqual([(f.line, f.severity) for f in findings], [(3, "ERROR")])
        empty = rules(engine.run_all(""), "PROGRAM_END")
        self.assertEqual([(f.line, f.severity) for f in empty], [(1, "ERROR")])

    def test_a_piece_of_a_program_need_not_end(self):
        engine = LintEngine(make_cfg())

        self.assertEqual(rules(engine.run_all("G00 X40. Z5.", snippet=True), "PROGRAM_END"), [])

    def test_m02_and_m99_are_ends_as_well(self):
        engine = LintEngine(make_cfg())
        for end in ("M02", "M99", "N200M30"):
            with self.subTest(end=end):
                self.assertEqual(rules(engine.run_all(f"G00 X40. Z5.\n{end}"), "PROGRAM_END"), [])

    def test_what_follows_m30_is_said_and_not_checked_for_a_collision(self):
        engine = LintEngine(machine_cfg(chuck_z=-100.0, chuck_diameter=210.0))
        code = ("G97 S1000 M03\nG00 X40. Z5.\nG01 Z-20. F0.2\nG00 X60.\nZ50.\nM30\n"
                "G01 X20. Z-150. F0.2\n%")

        findings = engine.run_all(code)

        self.assertEqual([(f.line, f.rule, f.severity) for f in findings],
                         [(7, "CODE_AFTER_END", "WARNING")])


# A G71 whose contour the control takes: G00 and X in the first block, and
# every block number once. The tests below each break one thing in it.
ROUGHING = ("G00 X52. Z2.\nG71 U2. R0.5\nG71 P10 Q20 U0.4 W0.1 F0.25\n"
            "N10 G00 X30.\nG01 Z-15. F0.1\nX40.\nZ-30.\nN20 X52.\nG70 P10 Q20\n")
THREAD = "G00 X24. Z5.\nG76 P020060 Q100 R0.05\nG76 X16.93 Z-30. P1534 Q400 F2.5\n"


class ManualRuleTests(unittest.TestCase):
    """What the control refuses, from the 0i-F lathe manual (B-64604EN-1/01,
    section 4.2); not checked on the machine."""

    def found(self, code):
        return [(f.line, f.rule, f.severity)
                for f in LintEngine(make_cfg()).run_all(code, snippet=True)]

    def test_the_programs_these_rules_start_from_are_clean(self):
        self.assertEqual(self.found(ROUGHING), [])
        self.assertEqual(self.found(THREAD), [])

    def test_the_first_contour_block_writes_g00_or_g01_itself(self):
        # A G01 that is still modal from before does not count: PS0065.
        code = ROUGHING.replace("N10 G00 X30.", "N10 X30.")
        self.assertEqual(self.found(code), [(4, "CONTOUR_FIRST_BLOCK", "ERROR")])
        self.assertEqual(self.found(code.replace("N10 X30.", "N10 G1 X30.")), [])

    def test_g70_alone_does_not_ask_for_it(self):
        # The manual says it of the block P names in G71, G72 and G73.
        code = "G00 X52. Z2.\nG70 P10 Q20\nN10 X30.\nG01 Z-15. F0.1\nN20 X52.\n"
        self.assertEqual(rules(LintEngine(make_cfg()).run_all(code, snippet=True),
                               "CONTOUR_FIRST_BLOCK"), [])

    def test_the_first_contour_block_of_g71_moves_x(self):
        # PS0325. G72 the same way round: its first block moves Z.
        code = ROUGHING.replace("N10 G00 X30.\nG01 Z-15. F0.1", "N10 G00 Z0.\nG01 X30. F0.1\nZ-15.")
        self.assertIn((4, "CONTOUR_START_AXIS", "ERROR"), self.found(code))
        facing = ("G00 X82. Z2.\nG72 W1.5 R0.5\nG72 P10 Q20 U0.2 W0.1 F0.2\n"
                  "N10 G00 X40.\nG01 Z-10. F0.1\nN20 X0.\n")
        self.assertIn((4, "CONTOUR_START_AXIS", "ERROR"), self.found(facing))

    def test_compensation_inside_the_contour(self):
        # Every G40, G41 or G42 between P and Q: PS0325.
        code = ROUGHING.replace("G01 Z-15. F0.1", "G42 G01 Z-15. F0.1").replace(
            "N20 X52.", "N20 G40 X52.")
        self.assertEqual([f[0] for f in self.found(code) if f[1] == "CONTOUR_COMPENSATION"], [5, 8])

    def test_compensation_before_the_cycle_is_how_it_is_done(self):
        code = "G42 G01 X52. Z2. F0.2\n" + ROUGHING.split("\n", 1)[1] + "G40 G00 X100.\n"
        self.assertEqual(rules(LintEngine(make_cfg()).run_all(code, snippet=True),
                               "CONTOUR_COMPENSATION"), [])

    def test_a_block_number_a_cycle_names_twice(self):
        code = ROUGHING + "N10 G00 X100.\n"
        self.assertEqual(self.found(code), [(10, "BLOCK_NUMBER_TWICE", "ERROR")])
        # A number no cycle names may repeat; the manual says it of P and Q.
        self.assertEqual(self.found(ROUGHING + "N30 G00 X100.\nN30 Z50.\n"), [])

    def test_the_fields_of_g76_p(self):
        # m 01 to 99, r 00 to 99, a one of six angles. P20060 is P020060.
        for p, field in (("P000060", "mm"), ("P020045", "aa"), ("P1020060", None)):
            with self.subTest(p=p):
                findings = rules(LintEngine(make_cfg()).run_all(
                    THREAD.replace("P020060", p), snippet=True), "VALUE_RANGE")
                self.assertEqual([(f.line, f.token) for f in findings], [(2, p)])
                if field:
                    self.assertIn(f"{field} is the", findings[0].message)
                else:
                    self.assertIn("more digits than mmrraa", findings[0].message)
        self.assertEqual(self.found(THREAD.replace("P020060", "P20060")), [])
        self.assertEqual(self.found(THREAD.replace("P020060", "P019929")), [])

    def test_the_finishing_allowance_is_smaller_than_the_thread_height(self):
        # R of the first block in mm, P of the second in 0.001 mm: 1.534 here.
        self.assertEqual(self.found(THREAD.replace("R0.05", "R1.6")),
                         [(3, "THREAD_ALLOWANCE", "ERROR")])
        self.assertEqual(self.found(THREAD.replace("R0.05", "R1.5")), [])

    def test_no_nose_compensation_in_g74_g75_g76(self):
        code = "G42 G01 X24. Z5. F0.2\n" + THREAD.split("\n", 1)[1]
        self.assertEqual([f for f in self.found(code) if f[1] == "NOSE_COMP_IN_CYCLE"],
                         [(2, "NOSE_COMP_IN_CYCLE", "WARNING"),
                          (3, "NOSE_COMP_IN_CYCLE", "WARNING")])
        cancelled = "G42 G01 X24. Z6. F0.2\nG40 G00 X24. Z5.\n" + THREAD.split("\n", 1)[1]
        self.assertEqual([f for f in self.found(cancelled) if f[1] == "NOSE_COMP_IN_CYCLE"], [])
