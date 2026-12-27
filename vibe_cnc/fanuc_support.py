"""Operations for which this profile cannot predict the next machine state."""

from .fanuc_blocks import Block
from .fanuc_macros import FANUC_MACROS
from .ir import SimulationLimit


UNSUPPORTED_MODES = {
    20: "inch input is unsupported",
    17: "only the X/Z plane is supported",
    19: "only the X/Z plane is supported",
}


def simulation_limit(block: Block, stop_before: int) -> SimulationLimit | None:
    for g in block.g_codes:
        if g in UNSUPPORTED_MODES:
            return SimulationLimit(block.line, stop_before, f"G{g}", UNSUPPORTED_MODES[g])
    calls = FANUC_MACROS.calls_in(block)
    if calls:
        return SimulationLimit(block.line, stop_before, calls[0],
                               "macro and subprogram bodies are not simulated")
    return None
