"""Resolve the collision boundary once from machine settings."""

from dataclasses import dataclass
from math import isfinite

from .specs import SpecError


CHUCK_UNCONFIGURED = "Chuck collision check unavailable. Set the chuck face in Settings → Machine."


def _measurement(value, key):
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        number = None
    if isinstance(value, bool) or number is None or not isfinite(number):
        raise SpecError(f"machine.{key} must be a finite number or null")
    return number


@dataclass(frozen=True)
class Chuck:
    face: float | None
    diameter: float | None

    def __post_init__(self):
        face = _measurement(self.face, "chuck_z_limit")
        diameter = _measurement(self.diameter, "chuck_diameter")
        object.__setattr__(self, "face", face)
        object.__setattr__(self, "diameter", diameter if diameter and diameter > 0 else None)

    @classmethod
    def from_config(cls, cfg):
        machine = cfg.data.get("machine")
        if machine is None:
            return cls(None, None)
        if not isinstance(machine, dict):
            raise SpecError("machine must be a mapping of machine settings")
        return cls(machine.get("chuck_z_limit"), machine.get("chuck_diameter"))
