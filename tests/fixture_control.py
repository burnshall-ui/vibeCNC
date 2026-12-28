"""A test-only lathe language. Coordinates are radius and Z, both in mm.

The parser has no mutable state and no dependency on the installed parser.
Only tests supply this profile. Its commands have no machine counterpart.
"""

import math
from dataclasses import dataclass, replace

from vibe_cnc.collision import chuck_collision
from vibe_cnc.controls import Control, DEFAULT_PROFILE
from vibe_cnc.diagnostics import Diagnostic, ERROR
from vibe_cnc.gcode_text import EditorSyntax
from vibe_cnc.ir import Arc, BlockStop, Move, ProgramAnalysis, SimulationLimit, Stock, ToolChange, Toolpath
from vibe_cnc.readout import ReadoutState
from vibe_cnc.specs import Dialect, Source, Specs

CONTROL_ID = "fixture_lathe"
TOOLS = {7: {"t": 7, "name": "Fixture cutter", "nose_direction": 2}}
PROGRAM = """BLANK 42 12
ZERO Front
SLOT 7
FAST 10 2
TURN 10 -4
CHECK
ZERO Back
CW 14 -4 12 -4
CCW 18 -4 16 -4
HOLD
DONE
FAST 99 99"""

STOPS = {"CHECK": "optional", "HOLD": "pause", "DONE": "end"}


class FixtureTools:
    address = "SLOT"

    def label(self, number, *, compact=False):
        return f"#{number}" if compact else f"SLOT {number}"

    def word(self, number, tool):
        return self.label(number)

    def offset(self, tool):
        return None


class FixtureMacros:
    call_types = ("RUN",)
    address = "#"
    initial = 1
    maximum = 99

    def normalize(self, kind):
        return kind or "RUN"

    def argument(self, number):
        if type(number) is int and 1 <= number <= self.maximum:
            return f"#{number}"

    def format_call(self, kind, number):
        argument = self.argument(number)
        if kind == "RUN" and argument:
            return f"RUN({argument})"


@dataclass(frozen=True)
class FixtureParser:
    chuck_z: float | None
    chuck_diameter: float | None
    tools: dict | None
    tools_available: bool | None
    tool_format = FixtureTools()

    def analyze(self, source):
        point = (0., 0.)
        moves, changes = [], []
        stops, datums, modal = {}, {}, {}
        stock = end = limit = None
        station, mode = 0, ""
        for line, text in enumerate(source.splitlines(), 1):
            if not text.strip():
                continue
            command, *args = text.split()
            if command == "BLANK":
                diameter, length = map(float, args)
                stock = Stock(diameter, length, 0.)
            elif command == "ZERO":
                datums[line] = args[0]
            elif command == "SLOT":
                station = int(args[0])
                changes.append(ToolChange(line, station, point))
            elif command in ("FAST", "TURN", "CW", "CCW"):
                mode = command
                radius, z, *centre = map(float, args)
                target = (2 * radius, z)
                if command in ("CW", "CCW"):
                    cr, cz = centre
                    size = math.hypot(radius - cr, z - cz)
                    moves.append(Arc(line, point, target, (2 * cr, cz), size, command == "CW"))
                else:
                    moves.append(Move(line, point, target, "rapid" if command == "FAST" else "cut"))
                point = target
            elif command in STOPS:
                stops[line] = BlockStop(STOPS[command], command)
            else:
                limit = SimulationLimit(line, line, command, "unknown fixture operation")
                break
            modal[line] = {"station": station, "mode": mode}
            if command == "DONE":
                end = {"line": line, "code": command, "x": point[0], "z": point[1]}
                break

        path = Toolpath(tuple(moves), tool_changes=tuple(changes), stock=stock)
        hits = tuple(hit for move in moves
                     if (hit := chuck_collision(move, self.chuck_z, self.chuck_diameter)) is not None)
        return ProgramAnalysis(source=source, control_id=CONTROL_ID, toolpath=path, limit=limit,
                               stops=stops, program_end=end, modal=modal, datums=datums,
                               chuck_z=self.chuck_z, chuck_diameter=self.chuck_diameter,
                               collisions=hits, tool_items=self.tools or {},
                               tools_available=self.tools_available is not False)


def fixture_readout(modal, move):
    if not modal:
        return ReadoutState()
    mode = modal["mode"]
    return ReadoutState(station=modal["station"], speed=600, spindle_running=True,
                        feed=0.25, rapid=mode == "FAST", motion_label=mode,
                        codes=(mode, "RPM") if mode else ("RPM",))


class FixtureRules:
    def __init__(self, policies):
        self.protected_m = ()

    @staticmethod
    def is_snippet(code):
        return "DONE" not in code.splitlines()

    def findings(self, lines, analysis, snippet, cards):
        if analysis and not snippet and not analysis.limit and not analysis.program_end:
            return [Diagnostic(1, ERROR, "MISSING_DONE", "Expected DONE")]
        return []

    def clearance_findings(self, analysis, snippet):
        return []


class FixtureCompletion:
    def __init__(self, specs, tool_format, macros):
        self.macros = macros

    @staticmethod
    def prefix(text):
        return text.rsplit(" ", 1)[-1]

    def suggest(self, text, tools, macros):
        result = []
        for number, name, kind in macros:
            call = self.macros.format_call(kind, number)
            if call and call.startswith(self.prefix(text)):
                result.append((call, name))
        return result


# The fixture exercises simulation and library calls only. No specs are installed.
DIALECT = Dialect("Fixture lathe", Source("Test fixture", False), {}, {}, (), (), __file__)
PROFILE = replace(DEFAULT_PROFILE, parser_type=FixtureParser, lint_type=FixtureRules,
                  macros=FixtureMacros(), readout_state=fixture_readout,
                  syntax=EditorSyntax(lambda text: (), lambda text: text, ""),
                  completion_type=FixtureCompletion,
                  required_cards=frozenset(), prepare_camotics=None)
CONTROL = Control(CONTROL_ID, Specs(DIALECT, {}), PROFILE)
