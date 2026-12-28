"""Works on the program while it is typed, without holding up the typing.

Reading a program and cutting it from the blank takes a third of a second for
a flange shaft of a hundred lines, and seconds for a long program. Done in the
thread of the window, that was a stall after every pause in the typing. So the
work waits for a pause, runs in the thread pool, one at a time, and its result
counts only if nothing has been typed since.
"""

from PyQt6.QtCore import QObject, QThreadPool, QTimer, pyqtSignal, pyqtSlot

from .ai_worker import AIWorker


class AfterPause(QObject):
    done = pyqtSignal(object)       # what work returned for the program as it is now

    def __init__(self, work, arguments, delay_ms: int, parent=None):
        """work runs in the pool and must not raise. arguments() is asked for
        its arguments in the thread of the window; None says that they are not
        there yet, and ready() will tell."""
        super().__init__(parent)
        self._work = work
        self._arguments = arguments
        self._program = 0           # counts the changes, to tell an old result
        self._running = None        # the count the work now running was started at
        self._waiting = False       # due once that is done, or once ready() is called
        self._behind = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(delay_ms)
        self._timer.timeout.connect(self._start)

    def changed(self):
        """The program or the tools are not what they were."""
        self._program += 1
        self._behind = True
        self._waiting = False       # the timer sees to it, after this pause
        self._timer.start()

    def settled(self):
        """The work was done by other means, or is not wanted any more."""
        self._program += 1
        self._behind = False
        self._waiting = False
        self._timer.stop()

    @property
    def behind(self) -> bool:
        """Something was typed that no result has come for yet."""
        return self._behind

    @pyqtSlot()
    def ready(self):
        """The arguments that were missing are there."""
        if self._waiting and self._running is None:
            self._start()

    def _start(self):
        arguments = self._arguments() if self._running is None else None
        self._waiting = arguments is None
        if self._waiting:
            return
        self._running = self._program
        QThreadPool.globalInstance().start(AIWorker(self._run, arguments, self._finished))

    def _run(self, *arguments):
        return True, self._work(*arguments)

    @pyqtSlot(bool, object)
    def _finished(self, _ok, result):
        program, self._running = self._running, None
        if program == self._program:
            self._behind = False
            self.done.emit(result)
        elif self._waiting:
            self._start()
