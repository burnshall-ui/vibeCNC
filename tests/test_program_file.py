"""Reading and writing program files (vibe_cnc/program_file.py)."""
import os
import tempfile
import unittest

from vibe_cnc.program_file import FileFormat, read_program, write_program

PROGRAM = "(Welle für Müller, Ø40)\r\nG00 X30.\r\nM30\r\n"


class ProgramFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = os.path.join(tmp.name, "O1000.nc")

    def store(self, data):
        with open(self.path, "wb") as f:
            f.write(data)

    def stored(self):
        with open(self.path, "rb") as f:
            return f.read()

    def test_opening_and_saving_leaves_every_byte_as_it_was(self):
        for data in (PROGRAM.encode("cp1252"), PROGRAM.encode("utf-8"),
                     PROGRAM.encode("utf-8-sig"), PROGRAM.replace("\r\n", "\n").encode("utf-8"),
                     PROGRAM.encode("cp1252") + b"(\x81)\r\n",      # no cp1252 character
                     b"%\nO1\nM30\n%", b""):
            with self.subTest(data=data):
                self.store(data)
                text, file_format = read_program(self.path)
                self.assertNotIn("\r", text)
                self.assertFalse(text.startswith("\ufeff"))
                write_program(self.path, text, file_format)
                self.assertEqual(self.stored(), data)

    def test_umlauts_of_a_windows_editor_are_read(self):
        self.store(PROGRAM.encode("cp1252"))
        text, file_format = read_program(self.path)
        self.assertTrue(text.startswith("(Welle für Müller, Ø40)\n"))
        self.assertEqual(file_format, FileFormat("cp1252", "\r\n"))

    def test_a_character_the_old_encoding_lacks_makes_it_utf_8(self):
        written = write_program(self.path, "(→ für)\nM30", FileFormat("cp1252", "\r\n"))
        self.assertEqual(written, FileFormat("utf-8", "\r\n"))
        self.assertEqual(self.stored(), "(→ für)\r\nM30".encode("utf-8"))

    def test_text_that_cannot_be_encoded_leaves_the_file_alone(self):
        self.store(b"M30\n")
        with self.assertRaises(UnicodeEncodeError):
            write_program(self.path, "\ud800", FileFormat("utf-8", "\n"))
        self.assertEqual(self.stored(), b"M30\n")

    def test_a_new_program_takes_the_line_ends_of_the_system(self):
        write_program(self.path, "G00 X1.\nM30")
        self.assertEqual(self.stored(), f"G00 X1.{os.linesep}M30".encode())


if __name__ == "__main__":
    unittest.main()
