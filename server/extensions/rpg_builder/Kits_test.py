# SPDX-License-Identifier: AGPL-3.0-or-later
"""Kits.py: a kit's options as the pack lists them, what starting gold buys for a class (the weapons
and armor it is proficient with, at the pack's prices) and the coins left."""

import pytest
from zephyrex.extensions.rpg_builder.Kits import KitError, buy, from_cp, has_gold, option_named, option_text, shop, to_cp

PACK = {
    "starting_equipment": {
        "classes": {
            "Rogue": {
                "options": [
                    {"label": "A", "items": [{"name": "Dagger", "count": 2}, {"name": "Leather Armor", "count": 1}], "coins": {"gp": 8}, "choices": []},
                    {"label": "B", "items": [], "coins": {"gp": 100}, "choices": [], "gold": True},
                ],
                "proficient": ["light", "martial:rapier", "simple"],
            }
        },
        "backgrounds": {"Sage": {"options": [{"label": "A", "items": [], "coins": {}, "choices": ["a book"]}]}},
    },
    "weapons": [
        {"name": "Dagger", "category": "simple", "base_item": "dagger", "price": {"value": 2, "denomination": "gp"}},
        {"name": "Club", "category": "simple", "base_item": "club", "price": {"value": 1, "denomination": "sp"}},
        {"name": "Rapier", "category": "martial", "base_item": "rapier", "price": {"value": 25, "denomination": "gp"}},
        {"name": "Longsword", "category": "martial", "base_item": "longsword", "price": {"value": 15, "denomination": "gp"}},
    ],
    "armor": [
        {"name": "Leather Armor", "category": "light", "price": {"value": 10, "denomination": "gp"}},
        {"name": "Chain Mail", "category": "heavy", "price": {"value": 75, "denomination": "gp"}},
    ],
}


def test_coins_count_in_copper_and_come_back_as_the_fewest_pieces() -> None:
    assert to_cp({"gp": 1, "sp": 2, "cp": 3}) == 123
    assert from_cp(12345) == {"gp": 123, "sp": 4, "cp": 5}
    assert from_cp(1500) == {"gp": 15}


def test_an_option_reads_as_its_contents() -> None:
    kit = PACK["starting_equipment"]["classes"]["Rogue"]
    assert option_text(option_named(kit, "A", "Rogue")) == "Option A: Dagger ×2, Leather Armor, 8 GP"
    assert option_text(option_named(kit, "B", "Rogue")) == "Option B: 100 GP"
    with pytest.raises(KitError):
        option_named(kit, "C", "Rogue")


def test_the_shop_is_what_the_class_is_proficient_with_cheapest_first() -> None:
    assert shop(PACK, "Rogue") == [("Club", 10), ("Dagger", 200), ("Leather Armor", 1000), ("Rapier", 2500)]


def test_gold_buys_in_turn_and_refuses_what_it_cannot() -> None:
    assert buy(PACK, "Rogue", {"gp": 100}, ["Rapier", "dagger", "Dagger"]) == ([("Rapier", 1), ("Dagger", 2)], {"gp": 71})
    with pytest.raises(KitError, match="isn't a weapon or armor"):
        buy(PACK, "Rogue", {"gp": 100}, ["Longsword"])
    with pytest.raises(KitError, match="only 20 GP is left"):
        buy(PACK, "Rogue", {"gp": 45}, ["Rapier", "Rapier"])


def test_only_a_gold_option_has_anything_to_buy() -> None:
    names = {"class": "Rogue", "background": "Sage"}
    assert has_gold(PACK, {"class": "B"}, names) and not has_gold(PACK, {"class": "A"}, names) and not has_gold(PACK, {}, names)
