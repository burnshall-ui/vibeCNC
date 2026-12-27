"""AIWorker delivery thread (VC-11).

The worker body runs on a QThreadPool thread and its callback touches widgets,
so the signal has to be delivered on the thread that owns them. This checks the
contract rather than the connection flag: the callback must arrive on the main
thread, whatever Qt decides internally.
"""
import threading
import time
import unittest

from PyQt6.QtCore import QThreadPool
from PyQt6.QtWidgets import QApplication

from vibe_cnc.ai_worker import AIWorker
from vibe_cnc.verifier import Attempt, CLEAN, Outcome


class AIWorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _run(self, fn, args=()):
        """Runs one worker and pumps the event loop until its callback lands."""
        seen = {}

        def callback(ok, resp):
            seen["thread"] = threading.current_thread()
            seen["ok"] = ok
            seen["resp"] = resp

        worker = AIWorker(fn, args, callback)
        QThreadPool.globalInstance().start(worker)

        deadline = time.monotonic() + 5.0
        while "thread" not in seen and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)

        self.assertIn("thread", seen, "callback never arrived")
        return seen

    def test_callback_runs_on_the_main_thread(self):
        seen = self._run(lambda: (True, "done"))

        self.assertIs(seen["thread"], threading.main_thread())

    def test_result_is_passed_through(self):
        seen = self._run(lambda value: (True, f"got {value}"), ("42",))

        self.assertTrue(seen["ok"])
        self.assertEqual(seen["resp"], "got 42")

    def test_generation_delivers_the_complete_verifier_outcome(self):
        attempt = Attempt(answer="example", code="G01 X10.", blocks=1)
        outcome = Outcome((attempt,), attempt, snippet=True, stop=CLEAN)

        seen = self._run(lambda: (True, outcome))

        self.assertTrue(seen["ok"])
        self.assertIs(seen["resp"], outcome)
        self.assertIs(seen["thread"], threading.main_thread())

    def test_worker_body_runs_off_the_main_thread(self):
        # Otherwise the queued delivery above would prove nothing.
        where = {}

        def fn():
            where["thread"] = threading.current_thread()
            return True, "ok"

        self._run(fn)

        self.assertIsNot(where["thread"], threading.main_thread())

    def test_exception_in_the_worker_becomes_a_failed_result(self):
        def boom():
            raise ValueError("kaputt")

        seen = self._run(boom)

        self.assertFalse(seen["ok"])
        self.assertIn("ValueError", seen["resp"])
        self.assertIn("kaputt", seen["resp"])
