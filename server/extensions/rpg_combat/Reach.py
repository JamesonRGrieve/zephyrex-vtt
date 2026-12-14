# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who an attack can reach on a scene's grid, by the pack's rules (srd-5e's ``attack.reach``, from the
SRD's Rule References): a creature's melee reach (5 feet; a Reach weapon's 5 more; a stat block's own
"Reach 10 ft."), a ranged attack's normal range and, to its long range, Disadvantage; a single range
the limit; and a ranged attack with an enemy within 5 feet has Disadvantage (Ranged Attacks in Close
Combat; whether that enemy can see the attacker isn't modelled, so any standing enemy counts).

Distance is counted in grid squares between the nearest squares two tokens cover, a diagonal one
square like any other, times the scene's grid distance: adjacent creatures are 5 feet apart. Pure:
tokens and rules are passed in.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Optional


@dataclass(frozen=True)
class Spot:
    """The squares a token covers: its top-left square and its size in squares."""

    column: int
    row: int
    width: int = 1
    height: int = 1


def spot_of(token: Any, grid_size: float) -> Spot:
    """A token's squares from its pixel position (top-left) and its size in grid cells."""
    size = float(grid_size or 0) or 1.0

    def cells(value: Any) -> int:
        return max(1, int(round(float(value or 1))))

    return Spot(
        column=int(round(float(getattr(token, "x", 0) or 0) / size)),
        row=int(round(float(getattr(token, "y", 0) or 0) / size)),
        width=cells(getattr(token, "width", 1)),
        height=cells(getattr(token, "height", 1)),
    )


def feet_between(a: Spot, b: Spot, grid_distance: float) -> int:
    """The distance between two tokens: the squares from one's nearest square to the other's, adjacent
    (or overlapping) being one, times the grid distance."""
    across = max(0, b.column - (a.column + a.width), a.column - (b.column + b.width))
    down = max(0, b.row - (a.row + a.height), a.row - (b.row + b.height))
    return int(round((max(across, down) + 1) * float(grid_distance or 5)))


@dataclass(frozen=True)
class Reached:
    """Whether a target is in reach of an attack, and why its roll has Disadvantage if it has."""

    allowed: bool
    disadvantage: Optional[str] = None


def reach_of(rule: Mapping[str, Any], weapon: Mapping[str, Any]) -> Optional[int]:
    """A melee weapon's reach in feet: its stat block's own, else a creature's, plus a Reach weapon's
    more; None for a weapon that is only ranged."""
    if not weapon.get("melee"):
        return None
    if weapon.get("reach"):
        return int(weapon["reach"])
    more = int(rule["reach_property"]) if "reach" in (weapon.get("properties") or []) else 0
    return int(rule["melee"]) + more


def weapon_reaches(
    rule: Mapping[str, Any], reach_ft: Optional[int], distance: Optional[Mapping[str, Any]], feet: int, enemy_close: bool
) -> Reached:
    """A weapon attack against a target ``feet`` away: in its melee reach, else (a ranged or thrown
    weapon) within its normal range, or to its long range with Disadvantage; at range, an enemy within
    the close-combat distance gives Disadvantage too."""
    if reach_ft is not None and feet <= reach_ft:
        return Reached(True)
    if not distance or not distance.get("normal"):
        return Reached(False)
    normal = int(distance["normal"])
    longest = int(distance.get("long") or normal)
    if feet > longest:
        return Reached(False)
    close = f"an enemy within {int(rule['close_combat'])} feet" if enemy_close else None
    if feet > normal:
        # The distance read off the scene, so a surprising one shows where it came from (Zephyrex RPG,
        # scen199: "beyond normal range" on a target the story had adjacent).
        return Reached(True, f"beyond normal range ({feet} ft away, normal {normal} ft)" + (f"; {close}" if close else ""))
    return Reached(True, close)


def spell_reaches(rule: Mapping[str, Any], range_ft: Optional[int], is_attack: bool, feet: int, enemy_close: bool) -> Reached:
    """A spell with a range in feet against a target ``feet`` away: that range is the limit, and a
    ranged spell attack with an enemy that close has Disadvantage. A spell without one (touch, self)
    isn't checked here."""
    if range_ft is None:
        return Reached(True)
    if feet > int(range_ft):
        return Reached(False)
    if is_attack and enemy_close:
        return Reached(True, f"an enemy within {int(rule['close_combat'])} feet")
    return Reached(True)
