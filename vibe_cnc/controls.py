"""Resolve a runnable controller profile without importing Qt."""

from dataclasses import dataclass

from .fanuc_completion import FanucCompletion
from .fanuc_lint import FanucRules
from .gcode_text import EditorSyntax, FANUC_SYNTAX
from .gcode_parser import CYCLE_CODES, GCodeParser
from .specs import DEFAULT_CONTROL, SpecError, Specs, control_of, load_specs


@dataclass(frozen=True)
class Profile:
    parser_type: type
    required_cards: frozenset[str]
    lint_type: type
    syntax: EditorSyntax
    completion_type: type


# Adding TOML data alone must never enable execution with a different parser.
_PROFILES = {
    GCodeParser.CONTROL_ID: Profile(
        GCodeParser, frozenset(f"G{g}" for g in CYCLE_CODES), FanucRules, FANUC_SYNTAX, FanucCompletion
    ),
}

# Standalone views can display an analysis without loading specs or constructing a parser.
DEFAULT_TOOL_FORMAT = _PROFILES[DEFAULT_CONTROL].parser_type.tool_format


@dataclass(frozen=True)
class Control:
    """Share the selection, but give each consumer its own mutable parser."""

    id: str
    specs: Specs
    profile: Profile

    @property
    def parser_type(self):
        return self.profile.parser_type

    @property
    def tool_format(self):
        return self.parser_type.tool_format

    def new_completion(self, specs=None):
        return self.profile.completion_type(self.specs if specs is None else specs, self.tool_format)

    def new_parser(self, chuck_z, chuck_diameter, *, tools=None, tools_available=None):
        parser = self.parser_type(chuck_z=chuck_z, chuck_diameter=chuck_diameter, tools=tools)
        if tools_available is not None:
            parser.tools_available = tools_available
        return parser


def load_control(cfg=None) -> Control:
    """Require both a registered implementation and valid specs for the same ID."""
    name = control_of(cfg)
    profile = _PROFILES.get(name)
    if profile is None:
        supported = ', '.join(sorted(_PROFILES))
        raise SpecError(f"machine.control: no parser registered for {name!r}. "
                        f"Supported controls: {supported}. Check config.yaml.")
    specs = load_specs(control=name)
    missing = profile.required_cards.difference(specs.cycles)
    if missing:
        raise SpecError(f"machine.control: {name!r} is missing cycle cards: "
                        + ", ".join(sorted(missing)))
    return Control(name, specs, profile)
