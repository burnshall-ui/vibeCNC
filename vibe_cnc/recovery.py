"""Keeps a copy of unsaved work for the start after a crash.

The program file itself is only written when the operator saves: a half typed
change must not replace a program that has run. The copy lies in a folder of
its own and goes once the work is saved or given up. What is still there with
no window left that it belongs to, was lost in a crash or a power cut.
"""

import json
import os
import time
import uuid
from dataclasses import dataclass
from typing import Optional

from PyQt6.QtCore import QLockFile, QStandardPaths

from .program_file import FileFormat


def default_folder() -> str:
    data = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.GenericDataLocation)
    return os.path.join(data, "VibeCNC", "recovery")


@dataclass(frozen=True)
class SavedWork:
    text: str
    path: Optional[str]         # the program file, None for a program never saved
    file_format: FileFormat
    saved_at: float


def _lock(copy: str) -> QLockFile:
    """The lock of a copy, held by the window it belongs to. Qt frees the lock
    of a process that is gone; its age alone (0: never) frees none."""
    lock = QLockFile(copy + ".lock")
    lock.setStaleLockTime(0)
    return lock


def _remove(copy: str):
    """With the draft that a crash while writing leaves beside it."""
    for path in (copy, copy + ".tmp"):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


class Leftover:
    """A copy whose window is gone, held so that no other window offers it."""

    def __init__(self, copy: str, work: SavedWork, lock: QLockFile):
        self.work = work
        self._copy = copy
        self._lock = lock

    def discard(self):
        _remove(self._copy)
        self.keep()

    def keep(self):
        """Leave it for the next start."""
        self._lock.unlock()


class Recovery:
    """The copy of one window. Raises OSError where the folder cannot be used."""

    def __init__(self, folder: str):
        os.makedirs(folder, exist_ok=True)
        self.folder = folder
        self._copy = os.path.join(folder, f"{uuid.uuid4().hex}.json")
        self._lock = _lock(self._copy)
        if not self._lock.tryLock(0):
            raise OSError(f"{folder} cannot be written to")

    def write(self, text: str, path: Optional[str], file_format: FileFormat):
        data = {"text": text, "path": path, "encoding": file_format.encoding,
                "newline": file_format.newline, "saved_at": time.time()}
        # A power cut while writing leaves the copy before this one.
        draft = self._copy + ".tmp"
        with open(draft, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(draft, self._copy)

    def clear(self):
        """The work is saved or given up."""
        _remove(self._copy)

    def close(self):
        self.clear()
        self._lock.unlock()

    def leftovers(self):
        """The copies no window belongs to any more, newest first."""
        found = []
        for name in os.listdir(self.folder):
            copy = os.path.join(self.folder, name)
            if not name.endswith(".json") or copy == self._copy:
                continue
            lock = _lock(copy)
            if not lock.tryLock(0):
                continue        # another window is working on it
            try:
                with open(copy, encoding="utf-8") as f:
                    data = json.load(f)
                work = SavedWork(data["text"], data["path"],
                                 FileFormat(data["encoding"], data["newline"]),
                                 float(data["saved_at"]))
            except (OSError, ValueError, KeyError, TypeError):
                lock.unlock()   # not readable as one of ours: leave it alone
                continue
            found.append(Leftover(copy, work, lock))
        return sorted(found, key=lambda leftover: leftover.work.saved_at, reverse=True)
