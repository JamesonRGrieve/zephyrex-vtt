# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cantrips as fight actions, from the module's spell documents (rpg_combat.Spells)."""

from zephyrex.extensions.rpg_combat.Attacks import resolve
from zephyrex.extensions.rpg_combat.Spells import KnownSpell, resolve_save, spell_actions, tier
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
