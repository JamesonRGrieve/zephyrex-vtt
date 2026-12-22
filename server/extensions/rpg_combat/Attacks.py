# SPDX-License-Identifier: AGPL-3.0-or-later
"""A combatant's weapon attacks and how one resolves, by the pack's rules (srd-5e's ``attack``): the
attack roll is a d20 + the ability modifier (Strength in melee, Dexterity at range, either for a
Finesse weapon) + the Proficiency Bonus, against the target's AC; a natural 20 is a Critical Hit (it
hits, and the damage dice roll twice), a natural 1 misses; the damage is the weapon's dice + the same
modifier, never below 0. Pure: the draw is passed in, so tests fix the dice.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Optional

from zephyrex.extensions.rpg_dice.D20 import proficiency_bonus  # type: ignore[import-not-found]
from zephyrex.extensions.rpg_dice.Dice import roll  # type: ignore[import-not-found]

from zephyrex.extensions.rpg_combat.Reach import reach_of

Draw = Callable[[int], int]


def modifier(score: float) -> int:
    return (int(score) - 10) // 2


@dataclass
class Attack:
    id: str
    name: str
    ability: str
    to_hit: int
    damage: str
    damage_type: Optional[str]
    versatile: Optional[str] = None
    range: Optional[dict[str, Any]] = None
    steps: list[dict[str, Any]] = field(default_factory=list)
    # Its melee reach in feet (Reach.reach_of), None for a ranged-only weapon or a pack without reach rules.
    reach_ft: Optional[int] = None

    def summary(self) -> str:
        # A thrown melee weapon (a dagger, a spear) is both: a decision model reading "range 20/60 ft"
        # alone took it for a ranged weapon (Zephyrex RPG, scen199).
        thrown = f"{self.range['normal']}/{self.range['long']} ft" if self.range else None
        reach = ("melee, or thrown " + thrown if self.reach_ft is not None else "range " + thrown) if thrown else "melee"
        kind = f" {self.damage_type}" if self.damage_type else ""
        return f"{self.to_hit:+d} to hit, {self.damage}{kind}; {reach}"


@dataclass
class AttackResult:
    attack: str
    target_ac: int
    roll: int
    total: int
    hit: bool
    critical: bool
    damage: int
    damage_roll: Optional[dict[str, Any]]
    steps: list[dict[str, Any]]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _ability(pack: Mapping[str, Any], weapon: Mapping[str, Any], scores: Mapping[str, float]) -> str:
    """The attack's ability: the weapon's own when it names one, Finesse the better of its two, else
    melee or ranged by the pack."""
    rule = pack["attack"]
    shorts = {one["short"].lower(): one["slug"] for one in pack["characteristics"]}
    if weapon.get("ability") in shorts:
        return shorts[weapon["ability"]]
    if "finesse" in (weapon.get("properties") or []):
        return max(rule["finesse"], key=lambda slug: scores.get(slug, 10))
    return rule["melee"] if weapon.get("melee") else rule["ranged"]


def _signed(base: str, bonus: int) -> str:
    return base if bonus == 0 else f"{base}{bonus:+d}"


def attacks_for(
    pack: Mapping[str, Any],
    weapons: Sequence[Mapping[str, Any]],
    scores: Mapping[str, float],
    proficient: bool,
    level: Optional[float],
) -> list[Attack]:
    """Each weapon's attack. ``proficient`` adds the Proficiency Bonus (by ``level``, or a stat block's
    CR); a creature with no level adds none, and the steps say so."""
    bonus = proficiency_bonus(pack, max(1, int(level))) if proficient and level is not None else 0
    reach_rule = pack["attack"].get("reach")
    found = []
    for index, weapon in enumerate(weapons):
        ability = _ability(pack, weapon, scores)
        mod = modifier(scores.get(ability, pack["test"].get("no_sheet_score", 10)))
        steps = [{"step": "ability_modifier", "ability": ability, "value": mod}, {"step": "proficiency", "value": bonus}]
        found.append(
            Attack(
                id=f"attack:{weapon.get('slug') or index}",
                name=weapon["name"],
                ability=ability,
                to_hit=mod + bonus,
                damage=_signed(weapon["damage"], mod),
                damage_type=weapon.get("damage_type"),
                versatile=_signed(weapon["versatile"], mod) if weapon.get("versatile") else None,
                range=weapon.get("range"),
                steps=steps,
                reach_ft=reach_of(reach_rule, weapon) if reach_rule else None,
            )
        )
    return found


def without_block_weapons(pack: Mapping[str, Any], block: Optional[Mapping[str, Any]], held: Sequence[str]) -> list[str]:
    """The weapons on a sheet (slugs) less the manufactured ones its stat block put there (npc_sheet
    writes them by name): a person marked ``weapons_carried_only`` fights with what they carry."""
    by_name = {str(one["name"]).casefold(): one["slug"] for one in pack.get("weapons") or []}
    blocks = {by_name.get(str(one.get("name") or "").casefold()) for one in (block or {}).get("attacks") or []}
    return [slug for slug in held if slug not in blocks]


def _doubled(formula: str, times: int) -> str:
    """A Critical Hit's damage: every die count multiplied (1d8+3 → 2d8+3)."""
    return re.sub(r"(\d*)d(\d+)", lambda found: f"{int(found.group(1) or 1) * times}d{found.group(2)}", formula)


def resolve(pack: Mapping[str, Any], attack: Attack, target_ac: int, draw: Draw, natural: Optional[int] = None) -> AttackResult:
    """One attack roll against ``target_ac`` and, on a hit, its damage. ``natural`` is the d20 already
    rolled (Advantage keeps one of two); none rolls it here."""
    rule = pack["attack"]
    face = natural if natural is not None else draw(int(pack["test"].get("die", 20)))
    total = face + attack.to_hit
    critical = face >= int(rule["critical"]["natural"])
    hit = critical or (face != int(rule["miss"]) and total >= target_ac)
    steps = [{"step": "roll", "value": face}, *attack.steps, {"step": "ac", "value": target_ac}]
    if not hit:
        return AttackResult(attack.name, target_ac, face, total, False, False, 0, None, steps)
    formula = _doubled(attack.damage, int(rule["critical"]["dice"])) if critical else attack.damage
    damage = roll(formula, draw)
    return AttackResult(attack.name, target_ac, face, total, True, critical, max(0, damage.total), damage.as_dict(), steps)


def armor_class(
    pack: Mapping[str, Any], scores: Mapping[str, float], value: Optional[float], worn: Sequence[Mapping[str, Any]] = ()
) -> int:
    """A creature's AC: its sheet's; else the armor it wears (the pack's armor it carries: the body
    armor with the highest AC, its base plus the Dexterity modifier up to the armor's cap, and a
    Shield's bonus); else the pack's base (10 + the Dexterity modifier). Zephyrex RPG, scen203: a
    dwarf fighter in Chain Mail read AC 12."""
    if value is not None:
        return int(value)
    rule = pack["armor_class"]
    dexterity = modifier(scores.get(rule["characteristic"], pack["test"].get("no_sheet_score", 10)))
    body = [one for one in worn if one.get("category") != "shield" and "dex_cap" in one]
    shield = max((int(one["ac"]) for one in worn if one.get("category") == "shield"), default=0)
    if not body:
        return int(rule["base"]) + dexterity + shield
    armor = max(body, key=lambda one: int(one["ac"]))
    cap = armor["dex_cap"]
    return int(armor["ac"]) + (dexterity if cap is None else min(dexterity, int(cap))) + shield


@dataclass
class Outcome:
    """What an attack can bring against one target, before it is rolled, by the pack's rules: the
    total that hits (the target's AC) and the d20 that needs, the damage on a hit and on a miss, and
    what the pack's natural high and natural low do. Plain sentences, built from the pack, never from
    one edition. A saving-throw spell fills it from the target's side: save_dc and no AC, on_hit its
    failed save and on_miss its successful one (Spells.save_outcome_of)."""

    target_ac: Optional[int]
    hit_at: str
    on_hit: str
    on_crit: Optional[str]
    on_fumble: Optional[str]
    on_miss: str = "No damage"
    save_dc: Optional[int] = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _dealt(formula: str, damage_type: Optional[str]) -> str:
    return f"{formula} {damage_type} damage" if damage_type else f"{formula} damage"


def _crit_face(pack: Mapping[str, Any]) -> Optional[str]:
    """The natural roll the pack makes a critical hit ("A natural 20"), or None when it has none."""
    critical = pack["attack"].get("critical")
    if not critical:
        return None
    natural, die = int(critical["natural"]), int(pack["test"].get("die", 20))
    return f"A natural {natural}" + (" or more" if natural < die else "")


def _needs(pack: Mapping[str, Any], attack: Attack, target_ac: int) -> str:
    """The d20 an attack needs to reach ``target_ac``, as the pack's natural high and low bound it."""
    rule = pack["attack"]
    die = int(pack["test"].get("die", 20))
    high = int(rule["critical"]["natural"]) if rule.get("critical") else None
    low = int(rule["miss"]) if rule.get("miss") is not None else 0
    face = target_ac - attack.to_hit
    if high is not None and face >= high:
        return f"only a natural {high}" + (" or more" if high < die else "")
    if face > die:
        return f"no d{die} reaches it"
    if face <= low + 1:
        return f"any d{die} but a natural {low}" if low else f"any d{die}"
    return f"a d{die} of {face} or more"


def outcome_of(pack: Mapping[str, Any], attack: Attack, target_ac: int) -> Outcome:
    """One attack's outcomes against a target with ``target_ac``, as resolve() would rule them."""
    rule = pack["attack"]
    hit_at = f"AC {target_ac}: a total of {target_ac} or more hits ({attack.to_hit:+d} to hit: {_needs(pack, attack, target_ac)})"
    on_crit = None
    face = _crit_face(pack)
    if face is not None:
        times = int(rule["critical"]["dice"])
        doubled = _doubled(attack.damage, times)
        on_crit = (
            f"{face} hits whatever the total, and the damage dice roll {times} times: {_dealt(doubled, attack.damage_type)}"
            if doubled != attack.damage
            else f"{face} hits whatever the total; with no damage dice to roll again, it deals {_dealt(attack.damage, attack.damage_type)}"
        )
    on_fumble = f"A natural {int(rule['miss'])} misses whatever the total" if rule.get("miss") is not None else None
    return Outcome(target_ac, hit_at, _dealt(attack.damage, attack.damage_type), on_crit, on_fumble)


def outcome_of_many(pack: Mapping[str, Any], made: Sequence[Attack], target_ac: int) -> Outcome:
    """A Multiattack's outcomes: each attack it makes rolls on its own against the same AC."""
    names: list[str] = []
    for one in made:
        if one.name not in names:
            names.append(one.name)
    counted = {name: sum(1 for one in made if one.name == name) for name in names}
    first = {name: next(one for one in made if one.name == name) for name in names}

    def each(text: Callable[[Attack], str]) -> str:
        return "; ".join(f"{name}{f' ×{counted[name]}' if counted[name] > 1 else ''}: {text(first[name])}" for name in names)

    single = {name: outcome_of(pack, first[name], target_ac) for name in names}
    hit_at = f"AC {target_ac}, each attack rolled on its own: " + each(
        lambda one: f"{one.to_hit:+d} to hit, {_needs(pack, one, target_ac)}"
    )
    on_hit = "Each attack that hits deals its own damage: " + each(lambda one: single[one.name].on_hit)
    face = _crit_face(pack)
    on_crit = None
    if face is not None:
        times = int(pack["attack"]["critical"]["dice"])
        on_crit = f"On any one attack, {face.lower()} hits whatever the total, and that attack's damage dice roll {times} times: " + each(
            lambda one: _dealt(_doubled(one.damage, times), one.damage_type)
        )
    miss = pack["attack"].get("miss")
    on_fumble = f"On any one attack, a natural {int(miss)} misses whatever the total" if miss is not None else None
    return Outcome(target_ac, hit_at, on_hit, on_crit, on_fumble)
