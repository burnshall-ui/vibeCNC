"""Read and write program files without losing a character. GUI-free.

Files were read as UTF-8 with everything that is not UTF-8 left out. A
program from a Windows editor lost its umlauts on opening, and SAVE then wrote
the file back without them.
"""

import codecs
import os
from dataclasses import dataclass

NEW_ENCODING = "utf-8"


@dataclass(frozen=True)
class FileFormat:
    """How a file was stored, so that saving it stores it the same way."""
    encoding: str = NEW_ENCODING
    newline: str = os.linesep


def _decode(data: bytes) -> tuple[str, str]:
    if data.startswith(codecs.BOM_UTF8):
        candidates = ("utf-8-sig", "cp1252")
    else:
        candidates = ("utf-8", "cp1252")
    for encoding in candidates:
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    # Every byte is a character here, so nothing is lost on the way back,
    # even where the character shown is not the one that was meant.
    return data.decode("latin-1"), "latin-1"


def read_program(path) -> tuple[str, FileFormat]:
    """The text with \\n line ends, and how the file had it."""
    with open(path, "rb") as f:
        text, encoding = _decode(f.read())
    newline = "\r\n" if "\r\n" in text else "\n" if "\n" in text else os.linesep
    return text.replace("\r\n", "\n").replace("\r", "\n"), FileFormat(encoding, newline)


def write_program(path, text: str, file_format: FileFormat = FileFormat()) -> FileFormat:
    """Write the text the way the file had it, and return how it was written:
    UTF-8 when the text has characters the old encoding does not."""
    stored = text.replace("\n", file_format.newline)
    try:
        data = stored.encode(file_format.encoding)
    except UnicodeEncodeError:
        file_format = FileFormat(NEW_ENCODING, file_format.newline)
        data = stored.encode(NEW_ENCODING)
    # Encoded before the file is opened: opening it to write empties it.
    with open(path, "wb") as f:
        f.write(data)
    return file_format
