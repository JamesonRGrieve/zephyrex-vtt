# SPDX-License-Identifier: AGPL-3.0-or-later
"""Maneuvers.py: Unarmed Strike's Grapple and Shove by the srd-5e pack's rules (Rules Glossary › Unarmed
Strike; Zephyrex RPG, scen200: a trip had no action to resolve as)."""

import json
from pathlib import Path

from zephyrex.extensions.rpg_combat.Maneuvers import best_save, maneuvers_for, outcome_of, push_square, resolve, size_allows

PACK = json.loads((Path(__file__).resolve().parents[1] / "rpg_systems" / "packs" / "srd-5e.json").read_text())


def test_the_pack_states_grapple_and_shove_as_the_srd_does() -> None:
    options = PACK["unarmed_strike"]["options"]
    assert options["grapple"]["condition"] == "Grappled" and options["shove"]["condition"] == "Prone"
    assert options["grapple"]["save"] == options["shove"]["save"] == ["strength", "dexterity"]
    assert options["shove"]["dc"] == {"base": 8, "ability": "strength", "proficiency": True} and options["shove"]["push_ft"] == 5
    assert options["grapple"]["larger_by_at_most"] == 1 and options["grapple"]["free_hand"] is True
    assert PACK["sizes"]["order"] == ["tiny", "sm", "med", "lg", "huge", "grg"]
    assert {one["slug"]: one["size"] for one in PACK["npcs"]["blocks"]}["guard"] == "med"


def test_a_grapple_and_two_shoves_at_8_plus_strength_plus_proficiency() -> None:
    grapple, prone, push = maneuvers_for(PACK, {"strength": 3}, 2)
    assert [one.id for one in (grapple, prone, push)] == ["unarmed:grapple", "unarmed:shove-prone", "unarmed:shove-push"]
    assert (grapple.dc, prone.dc, push.dc) == (13, 13, 13)
    assert (grapple.effect, prone.effect, push.effect, push.push_ft) == ("Grappled", "Prone", "push", 5)
    assert prone.summary() == "strength or dexterity save DC 13 (the target's choice); on a failure, Prone; melee"
    assert push.name == "Shove (push 5 ft)" and prone.name == "Shove (knock prone)"
    assert maneuvers_for({**PACK, "unarmed_strike": {"slug": "unarmed-strike"}}, {"strength": 3}, 2) == [], "no options, none"


def test_no_target_more_than_one_size_larger_and_an_unknown_size_is_unchecked() -> None:
    assert size_allows(PACK, "med", "lg", 1) is True
    assert size_allows(PACK, "med", "huge", 1) is False
    assert size_allows(PACK, "sm", "lg", 1) is False
    assert size_allows(PACK, "huge", "tiny", 1) is True
    assert size_allows(PACK, None, "med", 1) is None and size_allows(PACK, "med", None, 1) is None


def test_the_target_saves_with_its_better_ability_and_fails_below_the_dc() -> None:
    _, prone, _ = maneuvers_for(PACK, {"strength": 3}, 2)
    assert best_save(PACK, prone, {"strength": 1, "dexterity": 4}) == ("dexterity", 4)
    assert best_save(PACK, prone, {"strength": 2, "dexterity": 2}) == ("strength", 2), "a tie takes the first"
    failed = resolve(PACK, prone, {"strength": 1, "dexterity": 4}, lambda sides: 8)
    assert (failed.ability, failed.roll, failed.total, failed.saved) == ("dexterity", 8, 12, False)
    made = resolve(PACK, prone, {"strength": 1, "dexterity": 4}, lambda sides: 9)
    assert (made.total, made.saved) == (13, True)
    assert {"step": "dc", "value": 13} in made.steps and made.steps[0]["step"] == "save_choice"


def test_outcomes_are_stated_before_the_roll() -> None:
    grapple, _, push = maneuvers_for(PACK, {"strength": 3}, 2)
    told = outcome_of(PACK, grapple, {"strength": 1, "dexterity": 4})
    assert told.save_dc == 13 and told.target_ac is None
    assert told.hit_at.startswith("DC 13 Dexterity saving throw, the target's better of Strength or Dexterity: it saves on a total of 13 or more (+4: a d20 of 9 or more)")
    assert told.on_hit == "On a failed save: the target has the Grappled condition"
    assert told.on_miss == "On a successful save: nothing happens"
    pushed = outcome_of(PACK, push, {"strength": 0, "dexterity": 0}, "a size isn't on record, so the one-size limit isn't checked")
    assert pushed.on_hit == "On a failed save: the target pushed 5 feet straight away from the attacker"
    assert pushed.hit_at.endswith("; a size isn't on record, so the one-size limit isn't checked")


def test_a_push_goes_straight_away_and_never_into_a_taken_square_a_wall_or_off_the_scene() -> None:
    def free(here: tuple[int, int], there: tuple[int, int]) -> bool:
        return False

    me, them = (5, 5, 1, 1), (6, 5, 1, 1)
    assert push_square(me, them, 1, set(), 20, 20, free) == (7, 5)
    assert push_square(me, (6, 6, 1, 1), 1, set(), 20, 20, free) == (7, 7), "a diagonal neighbour goes diagonally"
    assert push_square(me, them, 1, {(7, 5)}, 20, 20, free) is None, "the square behind is taken"
    assert push_square(me, them, 1, set(), 7, 20, free) is None, "off the scene"
    assert push_square(me, them, 1, set(), 20, 20, lambda here, there: True) is None, "a wall"
    assert push_square(me, (5, 5, 1, 1), 1, set(), 20, 20, free) is None, "no direction from the same square"
    # A Large target (2×2) whose centre is east and a half square south: it goes diagonally, its own
    # squares not counting as taken.
    assert push_square(me, (6, 5, 2, 2), 1, {(6, 5), (7, 5), (6, 6), (7, 6)}, 20, 20, free) == (7, 6)
