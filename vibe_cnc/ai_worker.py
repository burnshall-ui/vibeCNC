"""Qt thread-pool worker for analysis and generation requests."""

from PyQt6.QtCore import QObject, QRunnable, Qt, pyqtSignal, pyqtSlot


class AIWorkerSignals(QObject):
    """Carry either a text response or the full verifier outcome."""
    finished = pyqtSignal(bool, object)


class AIWorker(QRunnable):
    """Run a backend call in the pool and deliver its result to the UI."""

    def __init__(self, fn, args, callback):
        super().__init__()
        self.fn = fn
        self.args = args
        self.callback = callback
        self.signals = AIWorkerSignals()
        # The callback touches widgets. Queue it on the thread where the
        # window constructs the worker, even if the call finishes immediately.
        self.signals.finished.connect(callback, Qt.ConnectionType.QueuedConnection)

    @pyqtSlot()
    def run(self):
        try:
            ok, resp = self.fn(*self.args)
        except Exception as e:
            ok, resp = False, f"❌ AI thread error: {type(e).__name__}: {e}"
        self.signals.finished.emit(ok, resp)
