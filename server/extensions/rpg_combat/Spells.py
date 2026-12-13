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

A levelled spell spends a slot of its level or higher (the pack's ``spellcasting`` tables: a full,
half or third caster's slots by caster level; Pact Magic's, all of one level); cast with a higher
slot, a spell whose damage or healing scales (``scaling.mode: whole``) adds its ``scaling.number``
dice per level above its own. A healing spell (activity ``heal``) restores its dice plus the casting
modifier where it says ``@mod``. A spell whose activity only deals damage and never misses (Magic
Missile) counts its strikes in its own text, not its data ("You create three glowing darts … one more
dart for each spell slot level above 1"): the count, and one more per slot level above, are read from
that text (``strikes_of``), every strike's damage rolled; when the text doesn't say them, it isn't
offered (built from the data alone it would be one dart).
Pure: the draw is passed in, so tests fix the dice.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, Optional

from zephyrex.extensions.rpg_combat.Attacks import Attack, Draw, Outcome, modifier
from zephyrex.extensions.rpg_dice.Dice import roll  # type: ignore[import-not-found]


@dataclass(frozen=True)
class KnownSpell:
    """A spell on the caster's sheet: its trait's slug and name, and its module document's system."""

    slug: str
    name: str
    data: Mapping[str, Any]


_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_COUNT = r"(\d+|one|two|three|four|five|six|seven|eight|nine|ten)"


def _plain(text: str) -> str:
    """A document's description as words: tags and Foundry's enrichers ([[/damage 1d4 + 1]], @UUID[…]{Name}) taken out."""
    text = re.sub(r"@\w+\[[^\]]*\]\{([^}]*)\}", r"\1", text or "")
    text = re.sub(r"\[\[/?\w*\s*([^\]]*)\]\]", r"\1", text)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def strikes_of(data: Mapping[str, Any]) -> Optional[tuple[int, int, int]]:
    """How many times a spell that never misses strikes, by its own text: (the count, more per slot
    level above, that level). "Each dart strikes …" names the strike; "You create three glowing darts"
    counts it; "one more dart for each spell slot level above 1" adds to it. None when the text doesn't
    say both what strikes and how many."""
    text = _plain(str(((data.get("description") or {}).get("value")) or ""))
    each = re.search(r"\b(?:Each|A|An) (\w+?) (?:strikes|hits|deals)\b", text)
    if each is None:
        return None
    noun = re.escape(each.group(1))
    counted = re.search(rf"\b{_COUNT}\b(?: [\w-]+){{0,3}} {noun}s\b", text, re.IGNORECASE)
    if counted is None:
        return None
    count = _NUMBERS.get(counted.group(1).lower()) or int(counted.group(1))
    more = re.search(rf"\b{_COUNT} more {noun}s? for each (?:spell )?slot level above (\d+)", text, re.IGNORECASE)
    if more is None:
        return count, 0, int(data.get("level") or 0)
    return count, _NUMBERS.get(more.group(1).lower()) or int(more.group(1)), int(more.group(2))


def _times(formula: str, count: int) -> str:
    """A strike's damage ``count`` times over: 1d4+1 three times is 3d4+3."""
    terms = re.findall(r"[+-]?[^+-]+", formula.replace(" ", ""))
    out = []
    for term in terms:
        sign = term[0] if term[0] in "+-" else ""
        body = term.lstrip("+-")
        dice = re.fullmatch(r"(\d*)d(\d+)", body)
        out.append(f"{sign}{int(dice.group(1) or 1) * count}d{dice.group(2)}" if dice else f"{sign}{int(body) * count}")
    return "".join(out).lstrip("+")


@dataclass
class SpellAction:
    id: str
    name: str
    kind: Literal["attack", "save", "heal", "damage"]
    damage: str
    damage_type: Optional[str]
    range_ft: Optional[int]
    attack: Optional[Attack] = None
    save_ability: Optional[str] = None
    dc: Optional[int] = None
    on_save: str = "none"
    steps: list[dict[str, Any]] = field(default_factory=list)
    # A levelled spell: its own level, the slot levels it can be cast with now, and its dice by slot.
    level: int = 0
    slot_levels: list[int] = field(default_factory=list)
    by_slot: dict[int, str] = field(default_factory=dict)
    # A range with no distance: the document's own units (self, touch).
    reach_word: str = "touch"

    def at(self, slot: Optional[int]) -> str:
        """Its damage (or healing) dice cast with a slot of this level; a cantrip's are its own."""
        return self.by_slot.get(int(slot), self.damage) if slot is not None else self.damage

    def summary(self) -> str:
        kind = f" {self.damage_type}" if self.damage_type else ""
        reach = f"range {self.range_ft} ft" if self.range_ft else self.reach_word
        slots = f" (level {self.level}, slot {'/'.join(str(one) for one in self.slot_levels)})" if self.level else ""
        if self.kind == "attack" and self.attack is not None:
            return f"spell attack {self.attack.to_hit:+d}, {self.damage}{kind}; {reach}{slots}"
        if self.kind == "heal":
            return f"heals {self.damage}; {reach}{slots}"
        if self.kind == "damage":
            return f"never misses, {self.damage}{kind}; {reach}{slots}"
        half = ", half on a success" if self.on_save == "half" else ""
        return f"{self.save_ability} save DC {self.dc}, {self.damage}{kind}{half}; {reach}{slots}"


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


def _damage(
    parts: Sequence[Mapping[str, Any]], level: int, spell_level: int = 0, slot: Optional[int] = None, mod: int = 0
) -> tuple[str, Optional[str]]:
    """The damage (or healing) formula and its first type: each part's dice, a cantrip's scaled by the
    caster's tier, a levelled spell's by the slot above its own level (``scaling.number`` dice a
    level), plus a plain number bonus or the casting modifier where the bonus is ``@mod``."""
    dice: list[str] = []
    kind: Optional[str] = None
    for part in parts:
        if (part.get("custom") or {}).get("enabled"):
            continue
        number, denomination = part.get("number"), part.get("denomination")
        if not number or not denomination:
            continue
        scaling = part.get("scaling") or {}
        count = int(number)
        if scaling.get("mode") == "whole":
            if spell_level == 0:
                count *= tier(level)
            elif slot is not None and slot > spell_level:
                count += int(scaling.get("number") or 1) * (slot - spell_level)
        term = f"{count}d{int(denomination)}"
        bonus = str(part.get("bonus") or "").strip()
        if bonus.lstrip("+-").isdigit():
            term += bonus if bonus[0] in "+-" else f"+{bonus}"
        elif bonus == "@mod" and mod:
            term += f"{mod:+d}"
        dice.append(term)
        kind = kind or next(iter(part.get("types") or []), None)
    return "+".join(dice), kind


def slots_for(pack: Mapping[str, Any], progression: Optional[str], class_level: int) -> tuple[dict[int, int], Optional[tuple[int, int]]]:
    """A caster's spell slots by the pack's tables: (slots by slot level, Pact Magic's (count, level)
    or none). ``progression`` is their class's (full, half, third, pact); none or "none", no slots."""
    rules = pack.get("spellcasting") or {}
    method = (rules.get("progressions") or {}).get(progression or "")
    if not method or class_level < 1:
        return {}, None
    divisor = int(method.get("divisor") or 1)
    caster = -(-class_level // divisor) if method.get("round_up") else class_level // divisor
    if method.get("table") == "pact":
        rows = rules.get("pact_by_level") or {}
        reached = [int(at) for at in rows if int(at) <= class_level]
        if not reached:
            return {}, None
        row = rows[str(max(reached))]
        return {}, (int(row["slots"]), int(row["level"]))
    table = rules.get("slots_by_caster_level") or []
    if caster < 1 or not table:
        return {}, None
    row = table[min(caster, len(table)) - 1]
    return {at + 1: int(count) for at, count in enumerate(row) if count}, None


def spell_actions(
    pack: Mapping[str, Any],
    spells: Sequence[KnownSpell],
    casting: Optional[str],
    scores: Mapping[str, float],
    proficiency: int,
    level: int,
    slots_left: Optional[Mapping[int, int]] = None,
) -> list[SpellAction]:
    """The caster's spells that deal damage (by attack or by save) or heal: every cantrip, and a
    levelled spell when a slot of its level or higher is left (``slots_left``: slot level → how many
    remain, Pact Magic's included), with the slot levels it can be cast with. ``casting`` is the
    casting ability's short name (int, wis, cha); none (not a caster, or no class on the sheet) offers none."""
    shorts = {one["short"].lower(): one["slug"] for one in pack["characteristics"]}
    ability = shorts.get((casting or "").lower())
    if ability is None:
        return []
    mod = modifier(scores.get(ability, pack["test"].get("no_sheet_score", 10)))
    found: list[SpellAction] = []
    left = {int(at): int(count) for at, count in (slots_left or {}).items() if int(count) > 0}
    for spell in spells:
        data = spell.data or {}
        spell_level = int(data.get("level") or 0)
        usable = sorted(at for at in left if at >= spell_level) if spell_level else []
        if spell_level and not usable:
            continue
        for activity in (data.get("activities") or {}).values():
            kind = activity.get("type")
            parts = [activity.get("healing")] if kind == "heal" and activity.get("healing") else ((activity.get("damage") or {}).get("parts")) or []
            lowest = usable[0] if usable else None
            damage, damage_type = _damage(parts, level, spell_level, lowest, mod)
            by_slot = {at: _damage(parts, level, spell_level, at, mod)[0] for at in usable}
            if kind == "damage" and damage:
                # Never misses: its strikes counted from its own text, each one's damage rolled.
                strikes = strikes_of(data)
                if strikes is None:
                    continue
                count, more, above = strikes
                one, damage_type = _damage(parts, level, spell_level, None, mod)
                by_slot = {at: _times(one, count + more * max(0, at - above)) for at in usable}
                damage = by_slot[lowest] if lowest is not None else _times(one, count)
            if kind not in ("attack", "save", "heal", "damage") or not damage:
                continue
            steps = [{"step": "casting_ability", "ability": ability, "value": mod}, {"step": "proficiency", "value": proficiency}]
            if spell_level == 0 and level >= 5:
                steps.append({"step": "cantrip_scaling", "level": level, "dice": tier(level)})
            action = SpellAction(
                id=f"spell:{spell.slug}", name=spell.name, kind=kind, damage=damage, damage_type=damage_type, range_ft=_range(data), steps=steps,
                level=spell_level, slot_levels=usable, by_slot=by_slot,
                reach_word=str((data.get("range") or {}).get("units") or "touch") if not _range(data) else "touch",
            )
            if kind == "attack":
                action.attack = Attack(
                    id=action.id, name=spell.name, ability=ability, to_hit=mod + proficiency, damage=damage, damage_type=damage_type, steps=steps
                )
            elif kind == "save":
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


def resolve_save(
    pack: Mapping[str, Any],
    action: SpellAction,
    target_scores: Mapping[str, float],
    draw: Draw,
    slot: Optional[int] = None,
    proficiency: int = 0,
) -> SaveResult:
    """The target's saving throw against the spell's DC (d20 + their modifier in the spell's ability,
    plus ``proficiency``, their Proficiency Bonus when they are proficient in that saving throw) and
    the damage it leaves, at the slot it was cast with: all on a failure, half (rounded down) or none
    on a success."""
    face = draw(int(pack["test"].get("die", 20)))
    ability = action.save_ability or ""
    mod = modifier(target_scores.get(ability, pack["test"].get("no_sheet_score", 10)))
    total = face + mod + proficiency
    saved = total >= int(action.dc or 0)
    steps = [
        {"step": "save_roll", "value": face},
        {"step": "save_modifier", "ability": ability, "value": mod},
        *([{"step": "save_proficiency", "value": proficiency}] if proficiency else []),
        {"step": "dc", "value": action.dc},
        *action.steps,
    ]
    if saved and action.on_save != "half":
        return SaveResult(face, total, True, 0, None, steps)
    damage = roll(action.at(slot), draw)
    amount = max(0, damage.total)
    if saved:
        amount //= 2
        steps.append({"step": "half_on_save", "value": amount})
    return SaveResult(face, total, saved, amount, damage.as_dict(), steps)


def save_outcome_of(pack: Mapping[str, Any], action: SpellAction, target_scores: Mapping[str, float], proficiency: int = 0) -> Outcome:
    """A saving-throw spell's outcomes against one target before it is cast, as resolve_save() would
    rule them: the total the target saves on (the DC) and the d20 that needs with its modifier and any
    ``proficiency``, the damage on a failed save, and on a successful one half or none. A save has no
    natural high or low here, as resolve_save() has none."""
    die = int(pack["test"].get("die", 20))
    ability = action.save_ability or ""
    named = next((str(one["name"]) for one in pack.get("characteristics") or [] if one.get("slug") == ability), ability)
    bonus = modifier(target_scores.get(ability, pack["test"].get("no_sheet_score", 10))) + proficiency
    dc = int(action.dc or 0)
    face = dc - bonus
    needs = f"no d{die} saves" if face > die else (f"any d{die}" if face <= 1 else f"a d{die} of {face} or more")
    kind = f" {action.damage_type}" if action.damage_type else ""
    dealt = f"{action.damage}{kind} damage"
    return Outcome(
        target_ac=None,
        hit_at=f"DC {dc} {named} saving throw: the target saves on a total of {dc} or more ({bonus:+d}: {needs})",
        on_hit=f"On a failed save: {dealt}",
        on_crit=None,
        on_fumble=None,
        on_miss=f"On a successful save: half of {dealt}, rounded down" if action.on_save == "half" else "On a successful save: no damage",
        save_dc=dc,
    )


def resolve_damage(action: SpellAction, draw: Draw, slot: Optional[int] = None) -> tuple[int, dict[str, Any]]:
    """A spell that never misses: every strike's damage, at the slot it was cast with, and the roll."""
    dealt = roll(action.at(slot), draw)
    return max(0, dealt.total), dealt.as_dict()


def resolve_heal(action: SpellAction, draw: Draw, slot: Optional[int] = None) -> tuple[int, dict[str, Any]]:
    """A healing spell's hit points restored, at the slot it was cast with, and the roll."""
    healed = roll(action.at(slot), draw)
    return max(0, healed.total), healed.as_dict()
