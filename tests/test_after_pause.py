"""Work on what is typed: after a pause, one at a time, and never an old result."""
import threading
import unittest

from PyQt6.QtCore import QCoreApplication, QThread
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from vibe_cnc.after_pause import AfterPause


class AfterPauseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.program = ""
        self.there = True
        self.worked, self.shown, self.threads = [], [], []
        self.gate = threading.Event()
        self.gate.set()
        self.addCleanup(self.gate.set)
        self.after = AfterPause(self.work, lambda: (self.program,) if self.there else None, 20)
        self.after.done.connect(self.show)

    def show(self, result):
        self.assertIs(QThread.currentThread(), QCoreApplication.instance().thread())
        self.shown.append(result)

    def work(self, program):
        self.threads.append(threading.current_thread() is threading.main_thread())
        self.worked.append(program)
        self.gate.wait(5)
        return [program]

    def type(self, *programs):
        for self.program in programs:
            self.after.changed()

    def until(self, condition):
        for _ in range(500):
            if condition():
                return
            QTest.qWait(10)
        self.fail("it never happened")

    def test_only_the_program_after_the_pause_is_checked_and_not_in_the_windows_thread(self):
        self.type("G", "G0", "G00")
        self.assertEqual(self.worked, [])
        self.until(lambda: self.shown)
        QTest.qWait(60)
        self.assertEqual(self.worked, ["G00"])
        self.assertEqual(self.shown, [["G00"]])
        self.assertEqual(self.threads, [False])

    def test_a_change_during_a_check_drops_its_result_and_is_checked_next(self):
        self.gate.clear()
        self.type("OLD")
        self.until(lambda: self.worked)
        self.type("NEWER")
        QTest.qWait(80)
        self.type("NEWEST")
        QTest.qWait(80)
        self.assertEqual(self.worked, ["OLD"], "one at a time")
        self.gate.set()
        self.until(lambda: self.shown)
        QTest.qWait(60)
        self.assertEqual(self.worked, ["OLD", "NEWEST"])
        self.assertEqual(self.shown, [["NEWEST"]])

    def test_a_result_that_comes_while_the_typing_goes_on_waits_for_the_pause(self):
        self.gate.clear()
        self.type("OLD")
        self.until(lambda: self.worked)
        self.after._timer.setInterval(150)
        self.type("NEW")
        self.gate.set()
        QTest.qWait(50)
        self.assertEqual((self.worked, self.shown), (["OLD"], []))
        self.until(lambda: self.shown)
        self.assertEqual(self.shown, [["NEW"]])

    def test_a_waiting_check_waits_for_the_next_pause_when_the_typing_goes_on(self):
        self.gate.clear()
        self.type("OLD")
        self.until(lambda: self.worked)
        self.type("WAITING")
        QTest.qWait(80)
        self.after._timer.setInterval(200)
        self.type("STILL TYPING")
        self.gate.set()
        self.until(lambda: self.after._running is None)
        self.assertEqual(self.worked, ["OLD"], "it started in the middle of the typing")
        self.until(lambda: self.shown)
        self.assertEqual(self.shown, [["STILL TYPING"]])

    def test_settled_means_neither_a_due_nor_a_running_check_reports(self):
        self.type("DUE")
        self.after.settled()
        QTest.qWait(60)
        self.assertEqual(self.worked, [])
        self.gate.clear()
        self.type("RUNNING")
        self.until(lambda: self.worked)
        self.after.settled()
        self.gate.set()
        self.until(lambda: self.after._running is None)
        self.assertEqual(self.shown, [])
        self.type("AFTER")
        self.until(lambda: self.shown)
        self.assertEqual(self.shown, [["AFTER"]])

    def test_it_waits_for_arguments_that_are_not_there_yet(self):
        self.there = False
        self.type("EARLY")
        QTest.qWait(60)
        self.assertEqual((self.worked, self.after.behind), ([], True))
        self.after.ready()
        self.assertEqual(self.worked, [], "still not there")
        self.there = True
        self.after.ready()
        self.until(lambda: self.shown)
        self.assertEqual((self.shown, self.after.behind), ([["EARLY"]], False))
        self.after.ready()          # nothing is due
        QTest.qWait(40)
        self.assertEqual(self.worked, ["EARLY"])

    def test_it_is_behind_from_the_change_to_the_result(self):
        self.assertFalse(self.after.behind)
        self.gate.clear()
        self.type("OLD")
        self.assertTrue(self.after.behind)
        self.until(lambda: self.worked)
        self.type("NEW")
        self.gate.set()
        self.until(lambda: self.after._running is None)
        self.assertTrue(self.after.behind, "that was the result of the one before")
        self.until(lambda: self.shown)
        self.assertFalse(self.after.behind)
        self.type("LATER")
        self.after.settled()
        self.assertFalse(self.after.behind)

    def test_a_window_gone_before_the_result_gets_none(self):
        self.gate.clear()
        self.type("LATE")
        self.until(lambda: self.worked)
        self.after.deleteLater()
        QTest.qWait(20)
        self.gate.set()
        QTest.qWait(100)
        self.assertEqual(self.shown, [])


if __name__ == "__main__":
    unittest.main()
