"""Call syntax for the macro library, completion and draft checks."""

from dataclasses import dataclass

from .fanuc_blocks import Block


@dataclass(frozen=True)
class FanucMacros:
    call_types: tuple[str, ...] = ("M98", "G65")
    address: str = "P"
    maximum: int = 99999
    initial: int = 9000

    def normalize(self, kind):
        if kind is None or kind == "":
            return self.call_types[0]  # Legacy record without a call type.
        return str(kind).strip().upper()

    def argument(self, number):
        if type(number) is int and 1 <= number <= self.maximum:
            return f"{self.address}{number}"

    def format_call(self, kind, number):
        argument = self.argument(number)
        if kind in self.call_types and argument:
            return f"{kind} {argument}"

    def calls_in(self, block: Block):
        """Use the parser's whole words, including padded and compact calls."""
        return [kind for letter, digits in block.words
                if letter in ("G", "M") and digits.isdigit()
                and (kind := f"{letter}{int(digits):02d}") in self.call_types]


FANUC_MACROS = FanucMacros()
