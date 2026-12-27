"""Station and offset conventions for the FANUC lathe profile."""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class FanucTools:
    station_max: int = 999
    offset_digits: int = 2
    default_offset: int = 1
    address: str = "T"

    @property
    def offset_max(self):
        return 10 ** self.offset_digits - 1

    def station(self, digits: str) -> int:
        """Read the station, including zero on a written cancellation."""
        return int(digits) // (self.offset_max + 1)

    def label(self, number: int, *, compact=False) -> str:
        return self.address + (str(number) if compact else f"{number:02d}")

    def offset(self, tool: dict) -> int | None:
        """Only legacy records without the field receive a default."""
        text = str(tool.get("offset", self.default_offset)).strip()
        if 1 <= len(text) <= self.offset_digits and re.fullmatch("[0-9]+", text):
            return int(text)
        return None

    def offset_text(self, offset: int) -> str:
        return f"{offset:0{self.offset_digits}d}"

    def word(self, number: int, tool: dict) -> str | None:
        offset = self.offset(tool)
        if offset is None or type(number) is not int or not 1 <= number <= self.station_max:
            return None
        return self.label(number) + self.offset_text(offset)


FANUC_TOOLS = FanucTools()
