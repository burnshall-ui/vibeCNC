import unittest

from vibe_cnc.gcode_text import uppercase_code


class CamoticsPreviewTests(unittest.TestCase):
    def test_preview_handles_compact_and_padded_words_and_preserves_comments(self):
        from vibe_cnc.controls import load_control
        prepare = load_control().profile.prepare_camotics
        for line in ("N10G50S2500", "N10 G050 S2500", "N10g50s2500",
                     "N10 G50 S2500.", "N10G50S2500.0"):
            self.assertEqual(prepare(line).text.strip(), "N10")
        self.assertEqual(prepare("N10G050(note)S2500\r\nN20g096S150 (G96) ; G50 S2\r\n").text,
                         "N10(note)\r\nN20G97S150 (G96) ; G50 S2\r\n")
        code = "(--- G96 ---)\n; G50 S1\nG960 X2\nG96.1\n"
        self.assertEqual(prepare(code).text, code)
        self.assertFalse(prepare(code).notice)
        self.assertIn("RPM", prepare("G96 S150").notice)
        self.assertNotIn("G96", prepare("G50 S2500").notice)

    def test_preview_and_share_receive_separate_text_in_temporary_files(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from unittest.mock import patch
        from vibe_cnc.camotics_bridge import CamoticsBridge
        from vibe_cnc.controls import load_control

        original = "N1G50S2500\r\nN2G96S180 (Ø)\r\n"
        preview = load_control().profile.prepare_camotics(original)
        with TemporaryDirectory() as root:
            bridge = CamoticsBridge(SimpleNamespace(data={"paths": {"sim_share": root}}))
            bridge.tmp_file = str(Path(root, "preview.nc"))
            with patch.object(bridge, "_validate_exe_path", return_value=(True, "mock")), \
                    patch("vibe_cnc.camotics_bridge.subprocess.Popen", side_effect=OSError("test")):
                self.assertFalse(bridge.quick_sim(preview.text)[0])
            self.assertEqual(Path(bridge.tmp_file).read_bytes(), "N1\r\nN2G97S180 (Ø)\r\n".encode())
            self.assertFalse(Path(root, "original.nc").exists())
            self.assertTrue(bridge.save_and_copy_to_vm(original, "original.nc")[0])
            self.assertEqual(Path(root, "original.nc").read_bytes(), original.encode())

    def test_ambiguous_limit_is_rejected(self):
        from vibe_cnc.controls import load_control
        for line in ("G50 X2", "G50 S2500 M03", "G50 S12.5", "G50 G96 S200"):
            with self.assertRaisesRegex(ValueError, "Line 2"):
                load_control().profile.prepare_camotics("G18\n" + line)

    def test_bridge_handles_missing_paths_section_without_crashing(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        from vibe_cnc.camotics_bridge import CamoticsBridge

        for data in ({}, {"paths": None}):
            bridge = CamoticsBridge(SimpleNamespace(data=data))
            with patch("vibe_cnc.camotics_bridge.shutil.which", return_value=None):
                ok, msg = bridge.quick_sim("G00 X10\n")
            self.assertFalse(ok)
            self.assertIn("camotics.exe", msg)
            ok, msg = bridge.save_and_copy_to_vm("G00 X10\n")
            self.assertFalse(ok)
            self.assertIn("sim_share", msg)


class SyntaxTests(unittest.TestCase):
    def test_completion_filters_tool_words_and_respects_comments_without_qt(self):
        from vibe_cnc.controls import load_control
        rules = load_control().new_completion()
        tools = [(5, "Drill", "T0512"), (6, "Invalid", None)]
        for text in ("N10T05", "(note; T06)t0", "T"):
            self.assertEqual(rules.suggest(text, tools), [("T0512", "Tool 5: Drill")])
        for text in ("T06", "T9", "(G01 T", "G01 ; comment T", "M98 P", "G65 P"):
            self.assertEqual(rules.suggest(text, tools), [], text)
        self.assertIn(("P100", "Parameter P"), rules.suggest("G71 P"))


    def test_words_with_spaces_inside_are_coloured_whole(self):
        from vibe_cnc.gcode_text import fanuc_spans
        text = "N 10 G 01 X 30. Z - 5. M 08"
        self.assertEqual([(text[a:b], role) for a, b, role in fanuc_spans(text)],
                         [("N 10", "sequence"), ("G 01", "command"), ("X 30.", "parameter"),
                          ("Z - 5.", "parameter"), ("M 08", "auxiliary")])

    def test_compact_words_and_unclosed_comments_without_qt(self):
        from vibe_cnc.controls import load_control
        line = "N1g075X.2(keep M30"
        spans = load_control().profile.syntax.spans(line)
        self.assertEqual([(line[i:j], role) for i, j, role in spans], [
            ("N1", "sequence"), ("g075", "command"), ("X.2", "parameter"),
            ("(keep M30", "comment"),
        ])


class UppercaseCodeTests(unittest.TestCase):
    def test_code_is_upper_cased(self):
        self.assertEqual(uppercase_code("g01 x10. z-5. f0.2"), "G01 X10. Z-5. F0.2")

    def test_a_parenthesised_comment_keeps_its_case(self):
        self.assertEqual(uppercase_code("g00 x10. (Rapid to 10 mm)"),
                         "G00 X10. (Rapid to 10 mm)")

    def test_code_after_a_comment_is_upper_cased_again(self):
        self.assertEqual(uppercase_code("(tool one) t0101 (next) g00"),
                         "(tool one) T0101 (next) G00")

    def test_a_comment_that_is_still_being_typed_keeps_its_case(self):
        # No closing parenthesis yet: everything after the opening one is prose.
        self.assertEqual(uppercase_code("g00 (rapid to the stock"),
                         "G00 (rapid to the stock")

    def test_everything_after_a_semicolon_keeps_its_case(self):
        self.assertEqual(uppercase_code("g00 x10. ; retract to 10 mm"),
                         "G00 X10. ; retract to 10 mm")

    def test_a_semicolon_inside_a_comment_does_not_end_the_comment_early(self):
        self.assertEqual(uppercase_code("(a; b) g00"), "(a; b) G00")

    def test_a_stock_comment_keeps_its_letters(self):
        self.assertEqual(uppercase_code("(stock d40 l50)"), "(stock d40 l50)")

    def test_already_upper_case_text_is_unchanged(self):
        self.assertEqual(uppercase_code("G01 X10. (OK)"), "G01 X10. (OK)")

    def test_the_length_never_changes(self):
        # 'ß'.upper() is 'SS'. A caller applying the result character by
        # character relies on the two strings being the same length.
        for text in ("g01 straße", "(straße) g01", "x10 ; straße", ""):
            with self.subTest(text):
                self.assertEqual(len(uppercase_code(text)), len(text))


if __name__ == "__main__":
    unittest.main()
