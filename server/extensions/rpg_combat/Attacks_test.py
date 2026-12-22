# SPDX-License-Identifier: AGPL-3.0-or-later
"""Weapon attacks by the srd-5e pack's rules, with the dice fixed."""

import json
from pathlib import Path

from zephyrex.extensions.rpg_combat.Attacks import armor_class, attacks_for, outcome_of, outcome_of_many, resolve, without_block_weapons
from zephyrex.extensions.rpg_dice.Dice import drawing_from

PACK = json.loads((Path(__file__).resolve().parents[1] / "rpg_systems" / "packs" / "srd-5e.json").read_text())
WEAPONS = {one["slug"]: one for one in PACK["weapons"]}
SCORES = {"strength": 16, "dexterity": 14, "constitution": 12, "intelligence": 10, "wisdom": 10, "charisma": 8}


def test_melee_uses_strength_ranged_dexterity_and_finesse_the_better() -> None:
    sword, bow, rapier = attacks_for(PACK, [WEAPONS["longsword"], WEAPONS["shortbow"], WEAPONS["rapier"]], SCORES, True, 1)
    assert (sword.ability, sword.to_hit, sword.damage) == ("strength", 3 + 2, "1d8+3")
    assert (bow.ability, bow.to_hit, bow.damage) == ("dexterity", 2 + 2, "1d6+2")
    assert (rapier.ability, rapier.to_hit) == ("strength", 5), "Finesse takes the better of Strength and Dexterity"
    agile = attacks_for(PACK, [WEAPONS["rapier"]], {**SCORES, "dexterity": 18}, True, 1)[0]
    assert (agile.ability, agile.to_hit, agile.damage) == ("dexterity", 4 + 2, "1d8+4")


def test_a_thrown_melee_weapons_summary_says_it_is_both() -> None:
    """Zephyrex RPG, scen199: a dagger summarised as "range 20/60 ft" read as a ranged weapon only."""
    sword, bow, dagger = attacks_for(PACK, [WEAPONS["longsword"], WEAPONS["shortbow"], WEAPONS["dagger"]], SCORES, True, 1)
    assert sword.summary() == "+5 to hit, 1d8+3 slashing; melee"
    assert bow.summary() == "+4 to hit, 1d6+2 piercing; range 80/320 ft"
    assert dagger.summary() == "+5 to hit, 1d4+3 piercing; melee, or thrown 20/60 ft"


def test_only_the_stat_blocks_own_weapons_leave_a_sheet_marked_weapons_carried_only() -> None:
    """The Tavern Start's fists-only brawl: Brannoc swung his block's Mace."""
    block = {"slug": "tough", "attacks": [{"name": "Mace"}, {"name": "Heavy Crossbow"}, {"name": "Slam", "category": "natural"}]}
    assert without_block_weapons(PACK, block, ["mace", "dagger", "heavy-crossbow"]) == ["dagger"]
    assert without_block_weapons(PACK, None, ["mace"]) == ["mace"], "a sheet with no block keeps its weapons"


def test_no_level_adds_no_proficiency_and_says_so() -> None:
    sword = attacks_for(PACK, [WEAPONS["longsword"]], SCORES, True, None)[0]
    assert sword.to_hit == 3 and {"step": "proficiency", "value": 0} in sword.steps


def test_a_hit_rolls_damage_a_miss_none_a_natural_20_doubles_the_dice_and_a_natural_1_misses() -> None:
    sword = attacks_for(PACK, [WEAPONS["longsword"]], SCORES, True, 1)[0]  # +5, 1d8+3
    hit = resolve(PACK, sword, 15, drawing_from([10, 6]))
    assert (hit.hit, hit.critical, hit.total, hit.damage) == (True, False, 15, 9)
    miss = resolve(PACK, sword, 16, drawing_from([10]))
    assert (miss.hit, miss.damage, miss.damage_roll) == (False, 0, None)
    critical = resolve(PACK, sword, 30, drawing_from([20, 4, 5]))
    assert (critical.hit, critical.critical, critical.damage) == (True, True, 4 + 5 + 3)
    assert critical.damage_roll["formula"] == "2d8+3"
    fumble = resolve(PACK, sword, 2, drawing_from([1]))
    assert not fumble.hit, "a natural 1 misses whatever the total"


def test_an_unarmed_strike_deals_one_plus_strength_with_no_dice_to_double() -> None:
    """The pack's Unarmed Strike (the system's own item): Strength, proficient, 1 + the modifier
    bludgeoning; a Critical Hit doubles dice, and it has none, so it deals the same."""
    fist = attacks_for(PACK, [PACK["unarmed_strike"]], SCORES, True, 1)[0]
    assert (fist.name, fist.ability, fist.to_hit, fist.damage, fist.damage_type) == ("Unarmed Strike", "strength", 5, "1+3", "bludgeoning")
    assert resolve(PACK, fist, 12, drawing_from([10])).damage == 4
    critical = resolve(PACK, fist, 30, drawing_from([20]))
    assert (critical.critical, critical.damage) == (True, 4)
    weak = attacks_for(PACK, [PACK["unarmed_strike"]], {**SCORES, "strength": 6}, True, 1)[0]
    assert weak.damage == "1-2" and resolve(PACK, weak, 1, drawing_from([15])).damage == 0, "never below zero"


def test_damage_is_never_below_zero_and_ac_defaults_to_ten_plus_dexterity() -> None:
    weak = attacks_for(PACK, [WEAPONS["club"]], {**SCORES, "strength": 3}, False, None)[0]  # 1d4-4
    assert resolve(PACK, weak, 5, drawing_from([15, 1])).damage == 0
    assert armor_class(PACK, SCORES, None) == 12 and armor_class(PACK, SCORES, 16) == 16


def test_worn_armor_sets_ac_with_its_dexterity_cap_and_a_shield_adds() -> None:
    """Zephyrex RPG, scen203: a dwarf fighter in Chain Mail read AC 12 (10 + Dexterity)."""
    armor = {one["slug"]: one for one in PACK["armor"]}
    assert armor_class(PACK, SCORES, None, [armor["chain-mail"]]) == 16, "heavy: no Dexterity"
    assert armor_class(PACK, SCORES, None, [armor["leather-armor"]]) == 13, "light: 11 + 2"
    assert armor_class(PACK, {**SCORES, "dexterity": 18}, None, [armor["scale-mail"]]) == 16, "medium: 14 + at most 2"
    assert armor_class(PACK, SCORES, None, [armor["chain-mail"], armor["shield"]]) == 18
    assert armor_class(PACK, SCORES, None, [armor["shield"]]) == 14, "a Shield alone: 10 + 2 + 2"
    assert armor_class(PACK, SCORES, None, [armor["leather-armor"], armor["chain-mail"]]) == 16, "the best body armor"
    assert armor_class(PACK, SCORES, 15, [armor["chain-mail"]]) == 15, "the sheet's own AC stands"


def test_an_attacks_outcomes_are_stated_before_the_roll_from_the_packs_rules() -> None:
    """Zephyrex RPG, 2026-12-13: every roll's possible outcomes in its details, with pages that never
    know the edition: the total that hits and the d20 it needs, the damage, a natural 20 and a 1."""
    sword, fist = attacks_for(PACK, [WEAPONS["longsword"], PACK["unarmed_strike"]], SCORES, True, 1)  # +5 1d8+3, +5 1+3
    said = outcome_of(PACK, sword, 16)
    assert said.as_dict() == {
        "target_ac": 16,
        "hit_at": "AC 16: a total of 16 or more hits (+5 to hit: a d20 of 11 or more)",
        "on_hit": "1d8+3 slashing damage",
        "on_crit": "A natural 20 hits whatever the total, and the damage dice roll 2 times: 2d8+3 slashing damage",
        "on_fumble": "A natural 1 misses whatever the total",
        "on_miss": "No damage",
        "save_dc": None,
    }
    assert outcome_of(PACK, sword, 6).hit_at.endswith("(+5 to hit: any d20 but a natural 1)")
    assert outcome_of(PACK, sword, 25).hit_at.endswith("(+5 to hit: only a natural 20)"), "a 20 hits whatever the total"
    assert outcome_of(PACK, fist, 12).on_crit == "A natural 20 hits whatever the total; with no damage dice to roll again, it deals 1+3 bludgeoning damage"
    # And as resolve() rules them: a d20 of 11 hits AC 16, 10 misses.
    assert resolve(PACK, sword, 16, drawing_from([11, 1])).hit and not resolve(PACK, sword, 16, drawing_from([10])).hit


def test_a_pack_without_a_critical_or_an_automatic_miss_states_neither() -> None:
    plain = {**PACK, "attack": {key: value for key, value in PACK["attack"].items() if key not in ("critical", "miss")}}
    sword = attacks_for(plain, [WEAPONS["longsword"]], SCORES, True, 1)[0]
    said = outcome_of(plain, sword, 6)
    assert (said.on_crit, said.on_fumble) == (None, None) and said.hit_at.endswith("(+5 to hit: any d20)")
    assert outcome_of(plain, sword, 7).hit_at.endswith("(+5 to hit: a d20 of 2 or more)"), "no automatic miss, but a 1 + 5 still misses AC 7"
    assert outcome_of(plain, sword, 26).hit_at.endswith("(+5 to hit: no d20 reaches it)")


def test_a_multiattacks_outcomes_name_each_attack_it_makes() -> None:
    bite, claw = attacks_for(PACK, [WEAPONS["dagger"], WEAPONS["club"]], SCORES, True, 1)
    said = outcome_of_many(PACK, [bite, claw, claw], 13)
    assert said.hit_at == "AC 13, each attack rolled on its own: Dagger: +5 to hit, a d20 of 8 or more; Club ×2: +5 to hit, a d20 of 8 or more"
    assert said.on_hit == "Each attack that hits deals its own damage: Dagger: 1d4+3 piercing damage; Club ×2: 1d4+3 bludgeoning damage"
    assert said.on_crit == (
        "On any one attack, a natural 20 hits whatever the total, and that attack's damage dice roll 2 times: "
        "Dagger: 2d4+3 piercing damage; Club ×2: 2d4+3 bludgeoning damage"
    )
    assert said.on_fumble == "On any one attack, a natural 1 misses whatever the total"
