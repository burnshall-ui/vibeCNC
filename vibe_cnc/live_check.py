"""Lints the program while it is typed, without holding up the typing.

A roughed part with an inside contour takes the material check a tenth of a
second, a program of two thousand lines three seconds. So the check waits for
a pause in the typing and then runs in the thread pool, one at a time.
"""

from PyQt6.QtCore import QObject, QThreadPool, QTimer, pyqtSignal, pyqtSlot

from .ai_worker import AIWorker
from .diagnostics import ERROR, Diagnostic


class LiveCheck(QObject):
    checked = pyqtSignal(object)    # what lint returned for the program as it is now

    def __init__(self, lint, arguments, delay_ms: int, parent=None):
        """lint runs in the pool; arguments() is asked for its arguments here,
        in the thread of the window."""
        super().__init__(parent)
        self._lint = lint
        self._arguments = arguments
        self._program = 0           # counts the changes, to tell an old result
        self._running = None        # the count the check now running was started at
        self._waiting = False       # a check is due once that one is done
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(delay_ms)
        self._timer.timeout.connect(self._start)

    def changed(self):
        """The program or the tools are not what they were."""
        self._program += 1
        self._waiting = False       # the timer sees to it, after this pause
        self._timer.start()

    def settled(self):
        """The program was just checked by other means: nothing is due."""
        self._program += 1
        self.stop()

    def stop(self):
        self._timer.stop()
        self._waiting = False

    def _start(self):
        if self._running is not None:
            self._waiting = True
            return
        self._waiting = False
        self._running = self._program
        QThreadPool.globalInstance().start(AIWorker(self._run, self._arguments(), self._done))

    def _run(self, *arguments):
        try:
            return True, self._lint(*arguments)
        except Exception as error:
            # Half a word can be typed at any time. Whatever that does to a
            # rule, it must not look like a program without findings.
            return True, [Diagnostic(1, ERROR, "CHECK_FAILED",
                                     f"The check stopped with an error ({type(error).__name__}: "
                                     f"{error}). This program is not checked.")]

    @pyqtSlot(bool, object)
    def _done(self, _ok, result):
        program, self._running = self._running, None
        if program == self._program:
            self.checked.emit(result)
        elif self._waiting:
            self._start()
