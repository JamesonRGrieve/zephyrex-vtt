# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reach.py: distance on the grid between the squares two tokens cover, and who a weapon or a spell
reaches by the srd-5e pack's rules (a creature's 5-foot reach, a Reach weapon's 5 more, a range's
Disadvantage beyond normal range, and a ranged attack's with an enemy within 5 feet)."""

from types import SimpleNamespace

from zephyrex.extensions.rpg_combat.Reach import Reached, Spot, feet_between, reach_of, spell_reaches, spot_of, weapon_reaches

RULE = {"melee": 5, "reach_property": 5, "beyond_normal_range": "disadvantage", "close_combat": 5}


def test_distance_counts_squares_between_the_nearest_squares_diagonals_as_one() -> None:
    assert spot_of(SimpleNamespace(x=300, y=140, width=2, height=None), 100) == Spot(3, 1, 2, 1)
    here = Spot(0, 0)
    assert feet_between(here, Spot(1, 0), 5) == 5, "adjacent"
    assert feet_between(here, Spot(1, 1), 5) == 5, "a diagonal neighbour is adjacent too"
    assert feet_between(here, Spot(0, 0), 5) == 5, "the same square"
    assert feet_between(here, Spot(3, 2), 5) == 15
    # A Large creature (2×2) at (2, 0): its nearest square is the third column.
    assert feet_between(here, Spot(2, 0, 2, 2), 5) == 10
    assert feet_between(Spot(4, 0, 2, 2), here, 5) == 20
    assert feet_between(here, Spot(2, 0), 10) == 20, "the scene's grid distance"


def test_reach_is_a_creatures_five_feet_a_reach_weapons_more_or_a_blocks_own() -> None:
    assert reach_of(RULE, {"melee": True, "properties": []}) == 5
    assert reach_of(RULE, {"melee": True, "properties": ["heavy", "reach"]}) == 10
    assert reach_of(RULE, {"melee": True, "properties": [], "reach": 15}) == 15
    assert reach_of(RULE, {"melee": False, "range": {"normal": 150, "long": 600}}) is None


def test_a_weapon_reaches_in_melee_or_at_range_with_disadvantage_beyond_normal_range() -> None:
    longbow = {"normal": 150, "long": 600}
    dagger = {"normal": 20, "long": 60}
    assert weapon_reaches(RULE, 5, None, 5, False) == Reached(True)
    assert weapon_reaches(RULE, 5, None, 10, False) == Reached(False)
    assert weapon_reaches(RULE, 10, None, 10, False) == Reached(True), "a Reach weapon"
    assert weapon_reaches(RULE, None, longbow, 150, False) == Reached(True)
    assert weapon_reaches(RULE, None, longbow, 155, False) == Reached(True, "beyond normal range (155 ft away, normal 150 ft)")
    assert weapon_reaches(RULE, None, longbow, 605, False) == Reached(False)
    assert weapon_reaches(RULE, None, longbow, 5, True) == Reached(True, "an enemy within 5 feet")
    assert weapon_reaches(RULE, None, longbow, 200, True) == Reached(True, "beyond normal range (200 ft away, normal 150 ft); an enemy within 5 feet")
    # A thrown melee weapon: in reach it's a melee attack (no close-combat Disadvantage); past it, thrown.
    assert weapon_reaches(RULE, 5, dagger, 5, True) == Reached(True)
    assert weapon_reaches(RULE, 5, dagger, 20, False) == Reached(True)
    assert weapon_reaches(RULE, 5, dagger, 40, False) == Reached(True, "beyond normal range (40 ft away, normal 20 ft)")


def test_a_spells_range_is_its_limit_and_a_spell_attack_up_close_has_disadvantage() -> None:
    assert spell_reaches(RULE, 120, True, 120, False) == Reached(True)
    assert spell_reaches(RULE, 120, True, 125, False) == Reached(False)
    assert spell_reaches(RULE, 120, True, 5, True) == Reached(True, "an enemy within 5 feet")
    assert spell_reaches(RULE, 60, False, 5, True) == Reached(True), "a saving throw isn't an attack roll"
    assert spell_reaches(RULE, None, True, 500, False) == Reached(True), "touch or self: not checked here"
