"""The check while typing: it waits for a pause, runs one at a time, never tells old news."""
import threading
import unittest

from PyQt6.QtCore import QCoreApplication, QThread
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from vibe_cnc.live_check import LiveCheck


class LiveCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.program = ""
        self.linted, self.shown, self.threads = [], [], []
        self.gate = threading.Event()
        self.gate.set()
        self.addCleanup(self.gate.set)
        self.check = LiveCheck(self.lint, lambda: (self.program,), 20)
        self.check.checked.connect(self.show)

    def show(self, result):
        self.assertIs(QThread.currentThread(), QCoreApplication.instance().thread())
        self.shown.append(result)

    def lint(self, program):
        self.threads.append(threading.current_thread() is threading.main_thread())
        self.linted.append(program)
        self.gate.wait(5)
        if program == "BROKEN":
            raise ValueError("half a word")
        return [program]

    def type(self, *programs):
        for self.program in programs:
            self.check.changed()

    def until(self, condition):
        for _ in range(500):
            if condition():
                return
            QTest.qWait(10)
        self.fail("it never happened")

    def test_only_the_program_after_the_pause_is_checked_and_not_in_the_windows_thread(self):
        self.type("G", "G0", "G00")
        self.assertEqual(self.linted, [])
        self.until(lambda: self.shown)
        QTest.qWait(60)
        self.assertEqual(self.linted, ["G00"])
        self.assertEqual(self.shown, [["G00"]])
        self.assertEqual(self.threads, [False])

    def test_a_change_during_a_check_drops_its_result_and_is_checked_next(self):
        self.gate.clear()
        self.type("OLD")
        self.until(lambda: self.linted)
        self.type("NEWER")
        QTest.qWait(80)
        self.type("NEWEST")
        QTest.qWait(80)
        self.assertEqual(self.linted, ["OLD"], "one at a time")
        self.gate.set()
        self.until(lambda: self.shown)
        QTest.qWait(60)
        self.assertEqual(self.linted, ["OLD", "NEWEST"])
        self.assertEqual(self.shown, [["NEWEST"]])

    def test_a_result_that_comes_while_the_typing_goes_on_waits_for_the_pause(self):
        self.gate.clear()
        self.type("OLD")
        self.until(lambda: self.linted)
        self.check._timer.setInterval(150)
        self.type("NEW")
        self.gate.set()
        QTest.qWait(50)
        self.assertEqual((self.linted, self.shown), (["OLD"], []))
        self.until(lambda: self.shown)
        self.assertEqual(self.shown, [["NEW"]])

    def test_a_waiting_check_waits_for_the_next_pause_when_the_typing_goes_on(self):
        self.gate.clear()
        self.type("OLD")
        self.until(lambda: self.linted)
        self.type("WAITING")
        QTest.qWait(80)
        self.check._timer.setInterval(200)
        self.type("STILL TYPING")
        self.gate.set()
        self.until(lambda: self.check._running is None)
        self.assertEqual(self.linted, ["OLD"], "it started in the middle of the typing")
        self.until(lambda: self.shown)
        self.assertEqual(self.shown, [["STILL TYPING"]])

    def test_settled_means_neither_a_due_nor_a_running_check_reports(self):
        self.type("DUE")
        self.check.settled()
        QTest.qWait(60)
        self.assertEqual(self.linted, [])
        self.gate.clear()
        self.type("RUNNING")
        self.until(lambda: self.linted)
        self.check.settled()
        self.gate.set()
        self.until(lambda: self.check._running is None)
        self.assertEqual(self.shown, [])
        self.type("AFTER")
        self.until(lambda: self.shown)
        self.assertEqual(self.shown, [["AFTER"]])

    def test_an_error_in_a_rule_is_a_finding_and_not_a_clean_program(self):
        self.type("BROKEN")
        self.until(lambda: self.shown)
        ((finding,),) = self.shown
        self.assertEqual((finding.severity, finding.rule), ("ERROR", "CHECK_FAILED"))
        self.assertIn("half a word", finding.message)
        self.type("FINE")
        self.until(lambda: len(self.shown) == 2)
        self.assertEqual(self.shown[1], ["FINE"])

    def test_a_window_gone_before_the_result_gets_none(self):
        self.gate.clear()
        self.type("LATE")
        self.until(lambda: self.linted)
        self.check.deleteLater()
        QTest.qWait(20)
        self.gate.set()
        QTest.qWait(100)
        self.assertEqual(self.shown, [])


if __name__ == "__main__":
    unittest.main()
