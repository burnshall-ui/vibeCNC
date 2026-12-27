"""Operations for which this profile cannot predict the next machine state."""

from .fanuc_blocks import Block
from .fanuc_macros import FANUC_MACROS
from .ir import SimulationLimit


UNSUPPORTED_MODES = {
    10: "programmable data input is not simulated",
    17: "only the X/Z plane is supported",
    19: "only the X/Z plane is supported",
    20: "inch input is unsupported",
    52: "local coordinate system shifts are not simulated",
    66: "modal macro calls are not simulated",
}

UNSUPPORTED_DECIMAL_G = {
    "12.1": "polar coordinate interpolation is not simulated",
    "54.1": "extended work offsets are not simulated",
    "66.1": "modal macro calls are not simulated",
}

UNSUPPORTED_M_CODES = {
    78: "external program calls are not simulated",
}


def _decimal_g(text: str) -> str | None:
    whole, dot, frac = text.partition(".")
    if not dot or not whole.isdigit() or not frac.isdigit():
        return None
    return f"{int(whole)}.{frac.rstrip('0') or '0'}"


def unsupported_words(block: Block) -> list[tuple[str, str]]:
    """Every unsupported operation on this block as (canonical word, reason)."""
    found = []
    for letter, text in block.words:
        if letter == "G":
            if text.isdigit():
                g = int(text)
                if g in UNSUPPORTED_MODES:
                    found.append((f"G{g}", UNSUPPORTED_MODES[g]))
                elif g == 50 and (block.has_x or block.has_z):
                    found.append(("G50", "coordinate system shifts are not simulated"))
            else:
                dec = _decimal_g(text)
                if dec in UNSUPPORTED_DECIMAL_G:
                    found.append((f"G{dec}", UNSUPPORTED_DECIMAL_G[dec]))
        elif letter == "M" and text.isdigit():
            m = int(text)
            if m in UNSUPPORTED_M_CODES:
                found.append((f"M{m:02d}", UNSUPPORTED_M_CODES[m]))
    return found


def simulation_limit(block: Block, stop_before: int) -> SimulationLimit | None:
    unsupported = unsupported_words(block)
    if unsupported:
        word, reason = unsupported[0]
        return SimulationLimit(block.line, stop_before, word, reason)
    calls = FANUC_MACROS.calls_in(block)
    if calls:
        return SimulationLimit(block.line, stop_before, calls[0],
                               "macro and subprogram bodies are not simulated")
    return None
