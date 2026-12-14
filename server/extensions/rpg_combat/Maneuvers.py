# SPDX-License-Identifier: AGPL-3.0-or-later
"""Unarmed Strike's other two effects, by the pack's rules (srd-5e's ``unarmed_strike.options``, from the
SRD's Rules Glossary › Unarmed Strike; Zephyrex RPG, scen200: "knocks the half-orc's mate off his
feet" had no action to resolve as, so a trip dealt a shortsword's damage).

- Grapple: the target makes a Strength or Dexterity saving throw, its choice, against 8 + the
  attacker's Strength modifier + Proficiency Bonus; on a failure it has the Grappled condition.
- Shove: the same save; on a failure the attacker pushes it 5 feet away or knocks it Prone (two
  actions here, one each, so the choice is the caller's before the roll).
- Neither works on a target more than one size larger than the attacker. Sizes come from stat blocks
  (the pack's ``sizes``); a creature with none on record isn't size-checked, and the steps say so.
- A grapple needs a free hand: what a character holds isn't modelled, so it isn't checked.

The target chooses which save: it takes the better total bonus. Pure: scores, bonuses and the draw are
passed in.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Optional

from zephyrex.extensions.rpg_combat.Attacks import Outcome

Draw = Callable[[int], int]


@dataclass(frozen=True)
class Maneuver:
    id: str
    name: str
    option: str  # "grapple" or "shove"
    effect: str  # a condition's name, or "push"
    saves: tuple[str, ...]
    dc: int
    larger_by_at_most: int
    push_ft: int = 0
    steps: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def summary(self) -> str:
        against = " or ".join(self.saves)
        did = f"pushed {self.push_ft} ft away" if self.effect == "push" else self.effect
        return f"{against} save DC {self.dc} (the target's choice); on a failure, {did}; melee"


def maneuvers_for(pack: Mapping[str, Any], modifiers: Mapping[str, int], proficiency: int) -> list[Maneuver]:
    """The Grapple and the two Shoves a creature with these ability ``modifiers`` and Proficiency Bonus
    can make (its Unarmed Strike's own, as its attack reads them; an ability not given counts as 0);
    none when the pack states no Unarmed Strike options."""
    options = (pack.get("unarmed_strike") or {}).get("options") or {}
    found: list[Maneuver] = []

    def dc_of(rule: Mapping[str, Any]) -> tuple[int, tuple[dict[str, Any], ...]]:
        ability = str(rule["dc"]["ability"])
        mod = int(modifiers.get(ability, 0))
        bonus = proficiency if rule["dc"].get("proficiency") else 0
        steps = ({"step": "dc_base", "value": int(rule["dc"]["base"])}, {"step": "dc_modifier", "ability": ability, "value": mod},
                 {"step": "dc_proficiency", "value": bonus})
        return int(rule["dc"]["base"]) + mod + bonus, steps

    grapple = options.get("grapple")
    if grapple:
        dc, steps = dc_of(grapple)
        found.append(Maneuver("unarmed:grapple", "Grapple", "grapple", str(grapple["condition"]), tuple(grapple["save"]), dc,
                              int(grapple["larger_by_at_most"]), steps=steps))
    shove = options.get("shove")
    if shove:
        dc, steps = dc_of(shove)
        found.append(Maneuver("unarmed:shove-prone", f"Shove (knock {str(shove['condition']).lower()})", "shove", str(shove["condition"]),
                              tuple(shove["save"]), dc, int(shove["larger_by_at_most"]), steps=steps))
        found.append(Maneuver("unarmed:shove-push", f"Shove (push {int(shove['push_ft'])} ft)", "shove", "push", tuple(shove["save"]), dc,
                              int(shove["larger_by_at_most"]), push_ft=int(shove["push_ft"]), steps=steps))
    return found


def size_allows(pack: Mapping[str, Any], mine: Optional[str], theirs: Optional[str], larger_by_at_most: int) -> Optional[bool]:
    """Whether a target of size ``theirs`` is small enough for an attacker of size ``mine``; None when
    either size isn't on record (or not one the pack lists), so it isn't checked."""
    order = list((pack.get("sizes") or {}).get("order") or [])
    if mine not in order or theirs not in order:
        return None
    return order.index(theirs) - order.index(mine) <= larger_by_at_most


def best_save(pack: Mapping[str, Any], maneuver: Maneuver, bonuses: Mapping[str, int]) -> tuple[str, int]:
    """The save the target chooses: its better total bonus among the maneuver's abilities (the first
    listed on a tie)."""
    return max(((ability, int(bonuses.get(ability, 0))) for ability in maneuver.saves), key=lambda one: one[1])


def _named(pack: Mapping[str, Any], ability: str) -> str:
    return next((str(one["name"]) for one in pack.get("characteristics") or [] if one.get("slug") == ability), ability)


def _effect(maneuver: Maneuver) -> str:
    return f"pushed {maneuver.push_ft} feet straight away from the attacker" if maneuver.effect == "push" else f"has the {maneuver.effect} condition"


def outcome_of(pack: Mapping[str, Any], maneuver: Maneuver, bonuses: Mapping[str, int], size_note: Optional[str] = None) -> Outcome:
    """A maneuver's outcomes against one target before the roll, as resolve() rules them: the save it
    chooses and the d20 that needs, what a failure does, and that a success does nothing."""
    die = int(pack["test"].get("die", 20))
    ability, bonus = best_save(pack, maneuver, bonuses)
    face = maneuver.dc - bonus
    needs = f"no d{die} saves" if face > die else (f"any d{die}" if face <= 1 else f"a d{die} of {face} or more")
    note = f"; {size_note}" if size_note else ""
    return Outcome(
        target_ac=None,
        hit_at=f"DC {maneuver.dc} {_named(pack, ability)} saving throw, the target's better of {' or '.join(_named(pack, one) for one in maneuver.saves)}: "
        f"it saves on a total of {maneuver.dc} or more ({bonus:+d}: {needs}){note}",
        on_hit=f"On a failed save: the target {_effect(maneuver)}",
        on_crit=None,
        on_fumble=None,
        on_miss="On a successful save: nothing happens",
        save_dc=maneuver.dc,
    )


@dataclass
class ManeuverResult:
    ability: str
    roll: int
    total: int
    saved: bool
    steps: list[dict[str, Any]]


def resolve(pack: Mapping[str, Any], maneuver: Maneuver, bonuses: Mapping[str, int], draw: Draw) -> ManeuverResult:
    """The target's saving throw against the maneuver's DC, with the ability it chooses."""
    ability, bonus = best_save(pack, maneuver, bonuses)
    face = draw(int(pack["test"].get("die", 20)))
    total = face + bonus
    saved = total >= maneuver.dc
    steps = [
        {"step": "save_choice", "ability": ability, "of": list(maneuver.saves), "bonus": bonus},
        {"step": "save_roll", "value": face},
        {"step": "save_bonus", "ability": ability, "value": bonus},
        *maneuver.steps,
        {"step": "dc", "value": maneuver.dc},
    ]
    return ManeuverResult(ability, face, total, saved, steps)


def push_square(
    attacker: tuple[int, int, int, int], target: tuple[int, int, int, int], squares: int,
    occupied: set[tuple[int, int]], columns: int, rows: int, blocked: Callable[[tuple[int, int], tuple[int, int]], bool],
) -> Optional[tuple[int, int]]:
    """Where a push moves the target (its top-left square): ``squares`` straight away from the
    attacker (each spot (column, row, width, height); the direction is the sign of the gap between
    their centres on each axis, so a diagonal neighbour goes diagonally). None when the squares it
    would cover are taken, off the scene, or a wall blocks the way."""
    ax, ay = attacker[0] + attacker[2] / 2, attacker[1] + attacker[3] / 2
    tx, ty = target[0] + target[2] / 2, target[1] + target[3] / 2
    dx = (tx > ax) - (tx < ax)
    dy = (ty > ay) - (ty < ay)
    if dx == 0 and dy == 0:
        return None
    here = (target[0], target[1])
    own = {(target[0] + i, target[1] + j) for i in range(target[2]) for j in range(target[3])}
    for _ in range(squares):
        there = (here[0] + dx, here[1] + dy)
        cover = {(there[0] + i, there[1] + j) for i in range(target[2]) for j in range(target[3])}
        if any(c < 0 or r < 0 or c >= columns or r >= rows for c, r in cover) or (cover - own) & occupied or blocked(here, there):
            return None
        here = there
    return here
