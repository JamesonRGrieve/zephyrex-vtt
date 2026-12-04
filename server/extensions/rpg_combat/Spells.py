# SPDX-License-Identifier: AGPL-3.0-or-later
"""A caster's spells as fight actions (Zephyrex RPG's run99, 2026-12-04: a wizard's "casts fire bolt"
had no spell to resolve), read from the installed module's own spell documents (the open fifth-edition
system's activities), never restated here:

- a spell attack (activity ``attack``) is an attack roll: d20 + the Proficiency Bonus + the caster's
  spellcasting ability modifier (their class's ``spellcasting.ability``) against AC, resolved by
  Attacks.resolve like a weapon (a Critical Hit doubles the dice);
- a saving-throw spell (activity ``save``) has the target roll d20 + their modifier in the named
  ability against the caster's spell save DC (8 + the Proficiency Bonus + the same modifier):
  failing, they take the damage; succeeding, half or none as the spell says (``onSave``);
- a cantrip's damage dice grow with the caster's level (``scaling.mode: whole``): one die more at
  levels 5, 11 and 17.

Cantrips only for now: a levelled spell spends a slot, and slots aren't tracked yet. Pure: the draw is
passed in, so tests fix the dice.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Optional

from zephyrex.extensions.rpg_combat.Attacks import Attack, Draw, modifier
from zephyrex.extensions.rpg_dice.Dice import roll  # type: ignore[import-not-found]


@dataclass(frozen=True)
class KnownSpell:
    """A spell on the caster's sheet: its trait's slug and name, and its module document's system."""

    slug: str
    name: str
    data: Mapping[str, Any]


@dataclass
class SpellAction:
    id: str
    name: str
    kind: Literal["attack", "save"]
    damage: str
    damage_type: Optional[str]
    range_ft: Optional[int]
    attack: Optional[Attack] = None
    save_ability: Optional[str] = None
    dc: Optional[int] = None
    on_save: str = "none"
    steps: list[dict[str, Any]] = field(default_factory=list)

    def summary(self) -> str:
        kind = f" {self.damage_type}" if self.damage_type else ""
        reach = f"range {self.range_ft} ft" if self.range_ft else "touch"
        if self.kind == "attack" and self.attack is not None:
            return f"spell attack {self.attack.to_hit:+d}, {self.damage}{kind}; {reach}"
        half = ", half on a success" if self.on_save == "half" else ""
        return f"{self.save_ability} save DC {self.dc}, {self.damage}{kind}{half}; {reach}"


@dataclass
class SaveResult:
    roll: int
    total: int
    saved: bool
    damage: int
    damage_roll: Optional[dict[str, Any]]
    steps: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def tier(level: int) -> int:
    """How many times a cantrip's dice: once to level 4, twice from 5, three times from 11, four from 17."""
    return 1 + sum(level >= at for at in (5, 11, 17))


def _range(data: Mapping[str, Any]) -> Optional[int]:
    value = (data.get("range") or {}).get("value")
    try:
        return int(str(value)) if value not in (None, "") else None
    except ValueError:
        return None


def _damage(parts: Sequence[Mapping[str, Any]], level: int) -> tuple[str, Optional[str]]:
    """The damage formula and its first type: each part's dice (a cantrip's scaled by tier) and a
    plain number bonus; a formula bonus (``@mod``) isn't read."""
    dice: list[str] = []
    kind: Optional[str] = None
    for part in parts:
        if (part.get("custom") or {}).get("enabled"):
            continue
        number, denomination = part.get("number"), part.get("denomination")
        if not number or not denomination:
            continue
        times = tier(level) if (part.get("scaling") or {}).get("mode") == "whole" else 1
        term = f"{int(number) * times}d{int(denomination)}"
        bonus = str(part.get("bonus") or "").strip()
        if bonus.lstrip("+-").isdigit():
            term += bonus if bonus[0] in "+-" else f"+{bonus}"
        dice.append(term)
        kind = kind or next(iter(part.get("types") or []), None)
    return "+".join(dice), kind


def spell_actions(
    pack: Mapping[str, Any],
    spells: Sequence[KnownSpell],
    casting: Optional[str],
    scores: Mapping[str, float],
    proficiency: int,
    level: int,
) -> list[SpellAction]:
    """The caster's cantrips that deal damage, by attack or by save. ``casting`` is the casting
    ability's short name (int, wis, cha); none (not a caster, or no class on the sheet) offers none."""
    shorts = {one["short"].lower(): one["slug"] for one in pack["characteristics"]}
    ability = shorts.get((casting or "").lower())
    if ability is None:
        return []
    mod = modifier(scores.get(ability, pack["test"].get("no_sheet_score", 10)))
    found: list[SpellAction] = []
    for spell in spells:
        data = spell.data or {}
        if int(data.get("level") or 0) != 0:
            continue
        for activity in (data.get("activities") or {}).values():
            kind = activity.get("type")
            damage, damage_type = _damage(((activity.get("damage") or {}).get("parts")) or [], level)
            if kind not in ("attack", "save") or not damage:
                continue
            steps = [{"step": "casting_ability", "ability": ability, "value": mod}, {"step": "proficiency", "value": proficiency}]
            if level >= 5:
                steps.append({"step": "cantrip_scaling", "level": level, "dice": tier(level)})
            action = SpellAction(
                id=f"spell:{spell.slug}", name=spell.name, kind=kind, damage=damage, damage_type=damage_type, range_ft=_range(data), steps=steps
            )
            if kind == "attack":
                action.attack = Attack(
                    id=action.id, name=spell.name, ability=ability, to_hit=mod + proficiency, damage=damage, damage_type=damage_type, steps=steps
                )
            else:
                saved_with = ((activity.get("save") or {}).get("ability"))
                saved_with = next(iter(saved_with), None) if isinstance(saved_with, (list, tuple, set)) else saved_with
                action.save_ability = shorts.get(str(saved_with or "").lower())
                if action.save_ability is None:
                    continue
                action.dc = 8 + proficiency + mod
                action.on_save = str((activity.get("damage") or {}).get("onSave") or "none")
            found.append(action)
            break
    return found


def resolve_save(pack: Mapping[str, Any], action: SpellAction, target_scores: Mapping[str, float], draw: Draw) -> SaveResult:
    """The target's saving throw against the spell's DC (d20 + their modifier in the spell's ability;
    their save proficiencies aren't on a sheet yet) and the damage it leaves: all on a failure, half
    (rounded down) or none on a success."""
    face = draw(int(pack["test"].get("die", 20)))
    ability = action.save_ability or ""
    mod = modifier(target_scores.get(ability, pack["test"].get("no_sheet_score", 10)))
    total = face + mod
    saved = total >= int(action.dc or 0)
    steps = [
        {"step": "save_roll", "value": face},
        {"step": "save_modifier", "ability": ability, "value": mod},
        {"step": "dc", "value": action.dc},
        *action.steps,
    ]
    if saved and action.on_save != "half":
        return SaveResult(face, total, True, 0, None, steps)
    damage = roll(action.damage, draw)
    amount = max(0, damage.total)
    if saved:
        amount //= 2
        steps.append({"step": "half_on_save", "value": amount})
    return SaveResult(face, total, saved, amount, damage.as_dict(), steps)
