"""Resolve a runnable controller profile without importing Qt."""

from dataclasses import dataclass

from .gcode_parser import CYCLE_CODES, GCodeParser
from .specs import SpecError, Specs, control_of, load_specs


# Adding TOML data alone must never enable execution with a different parser.
_PROFILES = {
    GCodeParser.CONTROL_ID: (GCodeParser, frozenset(f"G{g}" for g in CYCLE_CODES)),
}


@dataclass(frozen=True)
class Control:
    """Share the selection, but give each consumer its own mutable parser."""

    id: str
    specs: Specs
    parser_type: type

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
    parser_type, required_cards = profile
    specs = load_specs(control=name)
    missing = required_cards.difference(specs.cycles)
    if missing:
        raise SpecError(f"machine.control: {name!r} is missing cycle cards: "
                        + ", ".join(sorted(missing)))
    return Control(name, specs, parser_type)
