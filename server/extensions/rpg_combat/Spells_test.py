# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cantrips as fight actions, from the module's spell documents (rpg_combat.Spells)."""

from zephyrex.extensions.rpg_combat.Attacks import resolve
from zephyrex.extensions.rpg_combat.Spells import KnownSpell, resolve_damage, resolve_heal, resolve_save, save_outcome_of, slots_for, spell_actions, strikes_of, tier
from zephyrex.extensions.rpg_systems.Packs import load_pack  # type: ignore[import-not-found]

PACK = load_pack("srd-5e")
FIRE_BOLT = KnownSpell("fire-bolt", "Fire Bolt", {
    "level": 0, "range": {"units": "ft", "value": "120"},
    "activities": {"a": {"type": "attack", "attack": {"type": {"value": "ranged"}}, "damage": {"parts": [
        {"custom": {"enabled": False}, "number": 1, "denomination": "10", "bonus": "", "types": ["fire"], "scaling": {"mode": "whole"}},
    ]}}},
})
SACRED_FLAME = KnownSpell("sacred-flame", "Sacred Flame", {
    "level": 0, "range": {"units": "ft", "value": "60"},
    "activities": {"a": {"type": "save", "save": {"ability": "dex"}, "damage": {"onSave": "none", "parts": [
        {"number": 1, "denomination": "8", "types": ["radiant"], "scaling": {"mode": "whole"}},
    ]}}},
})
MAGIC_MISSILE = KnownSpell("magic-missile", "Magic Missile", {"level": 1, "activities": {"a": {"type": "damage"}}})
LIGHT = KnownSpell("light", "Light", {"level": 0, "activities": {"a": {"type": "utility"}}})
SCORES = {"intelligence": 16, "dexterity": 14}


def test_a_cantrip_scales_with_the_casters_level() -> None:
    assert [tier(level) for level in (1, 4, 5, 10, 11, 16, 17, 20)] == [1, 1, 2, 2, 3, 3, 4, 4]


def test_a_casters_damaging_cantrips_become_attacks_and_saves_by_their_casting_ability() -> None:
    found = spell_actions(PACK, [FIRE_BOLT, SACRED_FLAME, MAGIC_MISSILE, LIGHT], "int", SCORES, 2, 1)
    assert [(one.id, one.kind) for one in found] == [("spell:fire-bolt", "attack"), ("spell:sacred-flame", "save")]
    bolt, flame = found
    assert bolt.attack is not None and bolt.attack.to_hit == 5 and bolt.damage == "1d10" and bolt.damage_type == "fire"
    assert bolt.summary() == "spell attack +5, 1d10 fire; range 120 ft"
    assert (flame.save_ability, flame.dc, flame.on_save) == ("dexterity", 13, "none")
    assert flame.summary() == "dexterity save DC 13, 1d8 radiant; range 60 ft"
    assert spell_actions(PACK, [FIRE_BOLT], "int", SCORES, 3, 5)[0].damage == "2d10", "level 5: a second die"
    assert spell_actions(PACK, [FIRE_BOLT], None, SCORES, 2, 1) == [], "no casting ability: not a caster"


def test_a_spell_attack_resolves_like_a_weapon_and_a_save_spell_by_the_targets_save() -> None:
    bolt, flame = spell_actions(PACK, [FIRE_BOLT, SACRED_FLAME], "int", SCORES, 2, 1)
    assert bolt.attack is not None
    critical = resolve(PACK, bolt.attack, 15, lambda sides: 20 if sides == 20 else 7)
    assert critical.hit and critical.critical and critical.damage == 14, "a Critical Hit doubles the dice"
    failed = resolve_save(PACK, flame, {"dexterity": 10}, lambda sides: 4 if sides == 20 else 6)
    assert (failed.roll, failed.total, failed.saved, failed.damage) == (4, 4, False, 6)
    made = resolve_save(PACK, flame, {"dexterity": 18}, lambda sides: 9 if sides == 20 else 6)
    assert (made.total, made.saved, made.damage) == (13, True, 0), "a success at the DC takes none"


BURNING_HANDS = KnownSpell("burning-hands", "Burning Hands", {
    "level": 1, "range": {"units": "self"},
    "activities": {"a": {"type": "save", "save": {"ability": ["dex"]}, "damage": {"onSave": "half", "parts": [
        {"number": 3, "denomination": 6, "types": ["fire"], "scaling": {"mode": "whole", "number": 1}},
    ]}}},
})
HEALING_WORD = KnownSpell("healing-word", "Healing Word", {
    "level": 1, "range": {"value": "60"},
    "activities": {"a": {"type": "heal", "healing": {"number": 2, "denomination": 4, "bonus": "@mod", "types": ["healing"],
                                                     "scaling": {"mode": "whole", "number": 2}}}},
})
MAGIC_MISSILE_DARTS = KnownSpell("magic-missile", "Magic Missile", {
    "level": 1, "activities": {"a": {"type": "damage", "damage": {"parts": [{"number": 1, "denomination": 4, "bonus": "1", "types": ["force"]}]}}},
})


def test_a_casters_slots_follow_the_packs_tables_by_class_and_level() -> None:
    assert slots_for(PACK, "full", 1) == ({1: 2}, None)
    assert slots_for(PACK, "full", 5) == ({1: 4, 2: 3, 3: 2}, None)
    assert slots_for(PACK, "half", 1) == ({1: 2}, None), "a half caster's level rounds up: slots at level 1"
    assert slots_for(PACK, "half", 5) == ({1: 4, 2: 2}, None)
    assert slots_for(PACK, "pact", 1) == ({}, (1, 1)) and slots_for(PACK, "pact", 3) == ({}, (2, 2))
    assert slots_for(PACK, None, 5) == ({}, None) and slots_for(PACK, "none", 5) == ({}, None)


def test_a_levelled_spell_is_offered_while_a_slot_is_left_and_grows_when_cast_higher() -> None:
    spells = [BURNING_HANDS, HEALING_WORD, MAGIC_MISSILE_DARTS, FIRE_BOLT]
    assert [one.name for one in spell_actions(PACK, spells, "int", SCORES, 2, 3, {})] == ["Fire Bolt"], "no slot left: cantrips only"
    found = {one.name: one for one in spell_actions(PACK, spells, "int", SCORES, 2, 3, {1: 1, 2: 1})}
    assert "Magic Missile" not in found, "its darts are in its text, and this copy has none: not offered"
    hands, word = found["Burning Hands"], found["Healing Word"]
    assert (hands.slot_levels, hands.at(1), hands.at(2), hands.on_save) == ([1, 2], "3d6", "4d6", "half")
    assert hands.summary() == "dexterity save DC 13, 3d6 fire, half on a success; self (level 1, slot 1/2)"
    assert (word.kind, word.at(1), word.at(2)) == ("heal", "2d4+3", "4d4+3"), "its dice plus the casting modifier (Int 16: +3)"
    assert resolve_heal(word, lambda sides: 1, 2)[0] == 7
    made = resolve_save(PACK, hands, {"dexterity": 18}, lambda sides: 15 if sides == 20 else 4, 2)
    assert (made.saved, made.damage) == (True, 8), "half of 4d6 at 4 each"



# Dev's module record (Zephyrex RPG, 2026-12-08): one dart in its data, three in its text.
MAGIC_MISSILE_TEXT = (
    "<p>You create three glowing darts of magical force. Each dart strikes a creature of your choice that you can see within range. "
    "A dart deals 1d4 + 1 Force damage to its target. The darts all strike simultaneously, and you can direct them to hit one "
    "creature or several.</p><p><strong>Using a Higher-Level Spell Slot.</strong> The spell creates one more dart for each spell "
    "slot level above 1.</p><p>[[2 + @item.level]]{Level [[lookup @item.level]] darts}</p>"
)
MAGIC_MISSILE_WORDED = KnownSpell("magic-missile", "Magic Missile", {
    "level": 1, "range": {"units": "ft", "value": "120"}, "description": {"value": MAGIC_MISSILE_TEXT},
    "activities": {"a": {"type": "damage", "damage": {"parts": [
        {"custom": {"enabled": False, "formula": ""}, "number": 1, "denomination": 4, "bonus": "1", "types": ["force"], "scaling": {"mode": "", "number": 1}},
    ]}}},
})


def test_a_spell_that_never_misses_strikes_as_often_as_its_text_says() -> None:
    assert strikes_of(MAGIC_MISSILE_WORDED.data) == (3, 1, 1)
    assert strikes_of(MAGIC_MISSILE_DARTS.data) is None, "no text: nothing counted"
    smite = {"level": 1, "description": {"value": "<p>The target takes an extra 2d8 Radiant damage from the attack.</p>"}}
    assert strikes_of(smite) is None, "damage added to another hit isn't a strike"
    (darts,) = spell_actions(PACK, [MAGIC_MISSILE_WORDED], "int", SCORES, 2, 3, {1: 1, 2: 1})
    assert (darts.kind, darts.slot_levels, darts.at(1), darts.at(2), darts.damage_type) == ("damage", [1, 2], "3d4+3", "4d4+4", "force")
    assert darts.summary() == "never misses, 3d4+3 force; range 120 ft (level 1, slot 1/2)"
    assert resolve_damage(darts, lambda sides: 1, 2)[0] == 8, "four darts of 1 + 1"


def test_a_target_proficient_in_the_saving_throw_adds_its_proficiency_bonus() -> None:
    (flame,) = spell_actions(PACK, [SACRED_FLAME], "int", SCORES, 2, 1)
    plain = resolve_save(PACK, flame, {"dexterity": 14}, lambda sides: 10 if sides == 20 else 6)
    assert (plain.total, plain.saved) == (12, False), "10 + 2 misses DC 13"
    trained = resolve_save(PACK, flame, {"dexterity": 14}, lambda sides: 10 if sides == 20 else 6, proficiency=2)
    assert (trained.total, trained.saved, trained.damage) == (14, True, 0), "10 + 2 + 2 makes it"
    assert {"step": "save_proficiency", "value": 2} in trained.steps


def test_a_save_spells_outcomes_are_stated_from_the_targets_side_before_it_is_cast() -> None:
    """Zephyrex RPG, 2026-12-13: Sacred Flame's DC 13 against a Dexterity of 14 (+2), with and without
    the target's Proficiency Bonus; half on a success where the spell says so. A save has no natural
    high or low, as resolve_save() has none."""
    from dataclasses import replace

    (flame,) = spell_actions(PACK, [SACRED_FLAME], "int", SCORES, 2, 1)
    said = save_outcome_of(PACK, flame, {"dexterity": 14})
    assert said.as_dict() == {
        "target_ac": None,
        "hit_at": "DC 13 Dexterity saving throw: the target saves on a total of 13 or more (+2: a d20 of 11 or more)",
        "on_hit": "On a failed save: 1d8 radiant damage",
        "on_crit": None,
        "on_fumble": None,
        "on_miss": "On a successful save: no damage",
        "save_dc": 13,
    }
    assert save_outcome_of(PACK, flame, {"dexterity": 14}, proficiency=2).hit_at.endswith("(+4: a d20 of 9 or more)")
    assert save_outcome_of(PACK, flame, {"dexterity": 30}).hit_at.endswith("(+10: a d20 of 3 or more)")
    assert save_outcome_of(PACK, replace(flame, dc=30), {"dexterity": 14}).hit_at.endswith("(+2: no d20 saves)")
    assert save_outcome_of(PACK, replace(flame, dc=3), {"dexterity": 14}).hit_at.endswith("(+2: any d20)")
    halved = save_outcome_of(PACK, replace(flame, on_save="half"), {"dexterity": 14})
    assert halved.on_miss == "On a successful save: half of 1d8 radiant damage, rounded down"
    # As resolve_save() rules it: an 11 saves, a 10 does not.
    assert resolve_save(PACK, flame, {"dexterity": 14}, lambda sides: 11).saved and not resolve_save(PACK, flame, {"dexterity": 14}, lambda sides: 10 if sides == 20 else 1).saved
