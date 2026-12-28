"""The copy of unsaved work: whole, held by its window, found after a crash."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from vibe_cnc.program_file import FileFormat
from vibe_cnc.recovery import Recovery

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FORMAT = FileFormat("cp1252", "\r\n")


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.join(folder.name, "made", "on", "demand")

    def recovery(self):
        recovery = Recovery(self.folder)
        self.addCleanup(recovery.close)
        return recovery

    def test_a_process_that_is_killed_leaves_its_work_and_not_its_lock(self):
        code = ("import sys, time\n"
                "from vibe_cnc.recovery import Recovery\n"
                "from vibe_cnc.program_file import FileFormat\n"
                "r = Recovery(sys.argv[1])\n"
                "r.write('G00 X1.\\n(ü)', '/parts/a.nc', FileFormat('cp1252', '\\r\\n'))\n"
                "print('ready', flush=True)\n"
                "time.sleep(60)\n")
        with subprocess.Popen([sys.executable, "-c", code, self.folder], cwd=ROOT,
                              stdout=subprocess.PIPE) as process:
            try:
                self.assertEqual(process.stdout.readline().strip(), b"ready")
                mine = self.recovery()
                self.assertEqual(mine.leftovers(), [], "it is still working on it")
            finally:
                process.send_signal(getattr(signal, "SIGKILL", signal.SIGTERM))
                process.wait()
        (left,) = mine.leftovers()
        self.assertEqual((left.work.text, left.work.path, left.work.file_format),
                         ("G00 X1.\n(ü)", "/parts/a.nc", FORMAT))
        self.assertEqual(self.recovery().leftovers(), [], "one window offers it, not two")
        left.keep()
        (left,) = mine.leftovers()
        left.discard()
        self.assertEqual(mine.leftovers(), [])

    def test_the_newest_comes_first_and_its_own_is_not_among_them(self):
        for text, when in (("OLD", 100.), ("NEW", 300.), ("MIDDLE", 200.)):
            one = self.recovery()
            with mock.patch("vibe_cnc.recovery.time.time", return_value=when):
                one.write(text, None, FORMAT)
            one._lock.unlock()
        mine = self.recovery()
        mine.write("MINE", None, FORMAT)
        left = mine.leftovers()
        self.assertEqual([each.work.text for each in left], ["NEW", "MIDDLE", "OLD"])
        self.assertEqual(left[0].work.saved_at, 300.)
        for each in left:
            each.discard()

    def test_a_write_that_breaks_off_leaves_the_copy_before_it(self):
        mine = self.recovery()
        mine.write("FIRST", None, FORMAT)
        with mock.patch("vibe_cnc.recovery.os.replace", side_effect=OSError("power cut")):
            with self.assertRaises(OSError):
                mine.write("SECOND", None, FORMAT)
        with open(mine._copy, encoding="utf-8") as f:
            self.assertEqual(json.load(f)["text"], "FIRST")
        mine.close()
        self.assertEqual(os.listdir(self.folder), [])

    def test_what_it_cannot_read_it_leaves_alone(self):
        mine = self.recovery()
        for name, content in (("a.json", "{half"), ("b.json", "[]"), ("c.json", '{"text": "G00"}'),
                              ("notes.txt", "x")):
            with open(os.path.join(self.folder, name), "w") as f:
                f.write(content)
        self.assertEqual(mine.leftovers(), [])
        self.assertTrue({"a.json", "b.json", "c.json", "notes.txt"} <= set(os.listdir(self.folder)))

    def test_closing_leaves_nothing_behind(self):
        mine = self.recovery()
        mine.write("G00", None, FORMAT)
        mine.clear()
        mine.clear()
        mine.write("G00", None, FORMAT)
        mine.close()
        self.assertEqual(os.listdir(self.folder), [])


if __name__ == "__main__":
    unittest.main()
