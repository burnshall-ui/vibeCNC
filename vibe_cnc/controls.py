"""Resolve a runnable controller profile without importing Qt."""

from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType

from . import fanuc_assist
from .camotics_bridge import CamoticsPreview
from .fanuc_macros import FANUC_MACROS, FanucMacros
from .fanuc_completion import FanucCompletion
from .fanuc_export import prepare_camotics
from .fanuc_readout import readout_state
from .readout import ReadoutState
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
    assist: ModuleType
    macros: FanucMacros
    readout_state: Callable[[dict | None, str | None], ReadoutState]
    prepare_camotics: Callable[[str], CamoticsPreview] | None = None


# Adding TOML data alone must never enable execution with a different parser.
_PROFILES = {
    GCodeParser.CONTROL_ID: Profile(
        parser_type=GCodeParser,
        required_cards=frozenset(f"G{g}" for g in CYCLE_CODES),
        lint_type=FanucRules,
        syntax=FANUC_SYNTAX,
        completion_type=FanucCompletion,
        assist=fanuc_assist,
        macros=FANUC_MACROS,
        prepare_camotics=prepare_camotics,
        readout_state=readout_state,
    ),
}

# Standalone views can display an analysis without loading specs or constructing a parser.
DEFAULT_PROFILE = _PROFILES[DEFAULT_CONTROL]
DEFAULT_TOOL_FORMAT = DEFAULT_PROFILE.parser_type.tool_format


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
        return self.profile.completion_type(self.specs if specs is None else specs, self.tool_format,
                                            self.profile.macros)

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
