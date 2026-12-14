# SPDX-License-Identifier: AGPL-3.0-or-later
"""The out-of-combat menu's pure parts (Menu.py): each spell with whether a slot lets it be cast now
and what the server would apply, the slot table, a description's summary, and the tools."""

from zephyrex.extensions.rpg_combat.Menu import slot_table, spell_entries, summary_of, tool_entries
from zephyrex.extensions.rpg_combat.Spells import KnownSpell

FIRE_BOLT = KnownSpell("fire-bolt", "Fire Bolt", {
    "level": 0, "range": {"units": "ft", "value": "120"}, "activation": {"type": "action"},
    "target": {"affects": {"type": "creature", "count": "1"}},
    "activities": {"a": {"type": "attack", "damage": {"parts": [{"number": 1, "denomination": 10, "types": ["fire"]}]}}},
    "description": {"value": "<p>You hurl a mote of fire at a creature or an object within range.</p>"},
})
HEALING_WORD = KnownSpell("healing-word", "Healing Word", {
    "level": 1, "range": {"value": "60"},
    "target": {"affects": {"type": "ally"}},
    "activities": {"a": {"type": "heal", "activation": {"type": "bonus"}, "healing": {"number": 2, "denomination": 4}}},
})
DETECT_MAGIC = KnownSpell("detect-magic", "Detect Magic", {
    "level": 1, "range": {"units": "self"}, "activation": {"type": "action"},
    "activities": {"a": {"type": "utility"}},
})
SHIELD = KnownSpell("shield", "Shield", {"level": 1, "range": {"units": "self"}, "activities": {"a": {"type": "utility"}}})
FIREBALL = KnownSpell("fireball", "Fireball", {"level": 3, "range": {"value": "150"}, "activities": {"a": {"type": "save"}}})


def test_every_spell_is_listed_cantrips_first_with_what_a_slot_allows_now() -> None:
    got = {one["slug"]: one for one in spell_entries([FIREBALL, SHIELD, HEALING_WORD, FIRE_BOLT, DETECT_MAGIC], {1: 1, 2: 0})}
    assert [one["slug"] for one in spell_entries([FIREBALL, SHIELD, HEALING_WORD, FIRE_BOLT, DETECT_MAGIC], {1: 1})] == [
        "fire-bolt", "detect-magic", "healing-word", "shield", "fireball",
    ]
    bolt, word, detect, fireball = got["fire-bolt"], got["healing-word"], got["detect-magic"], got["fireball"]
    assert (bolt["level"], bolt["castable"], bolt["slot_levels"], bolt["casting_time"]) == (0, True, [], "action")
    assert (bolt["range"], bolt["needs_target"], bolt["resolves"]) == ("120 ft", True, "damage")
    assert bolt["summary"] == "You hurl a mote of fire at a creature or an object within range."
    # A levelled spell: castable with a slot of its level or higher left; its casting time from its activity.
    assert (word["castable"], word["slot_levels"], word["casting_time"], word["resolves"], word["needs_target"]) == (True, [1], "bonus", "heal", True)
    # A utility spell is listed too: nothing for the server to apply, the GM narrates; on oneself, no target.
    assert (detect["resolves"], detect["needs_target"], detect["range"]) == (None, False, "self")
    assert (fireball["castable"], fireball["slot_levels"]) == (False, []), "no 3rd-level slot"
    assert not spell_entries([HEALING_WORD], {})[0]["castable"], "no slots at all"


def test_the_slot_table_says_the_most_and_whats_left_and_the_pact_apart() -> None:
    slots, pact = slot_table({"slots": {1: 4, 2: 2}, "spent": {1: 3}, "pact": None})
    assert slots == {"1": {"max": 4, "left": 1}, "2": {"max": 2, "left": 2}} and pact is None
    slots, pact = slot_table({"slots": {}, "spent": {}, "pact": {"count": 2, "level": 3, "left": 1}})
    assert slots == {} and pact == {"level": 3, "max": 2, "left": 1}


def test_a_long_description_is_cut_at_a_sentence_or_a_word() -> None:
    long = "A bright streak flashes from your finger. " + "It blossoms into an explosion of flame. " * 10
    # 200 characters end mid-sentence: the cut is at the last full sentence before them.
    assert summary_of({"description": {"value": long}}) == "A bright streak flashes from your finger. " + "It blossoms into an explosion of flame. " * 2 + "It blossoms into an explosion of flame."
    one = "word " * 60
    cut = summary_of({"description": {"value": one}})
    assert cut.endswith("…") and len(cut) <= 201
    assert summary_of({}) == ""


def test_tools_say_which_the_sheet_holds() -> None:
    pack = {"tools": [{"slug": "thieves-tools", "name": "Thieves' Tools", "ability": "dexterity", "key": "thief"}, {"slug": "lute", "name": "Lute", "ability": "charisma"}]}
    assert tool_entries(pack, {"thieves-tools"}) == [
        {"slug": "thieves-tools", "name": "Thieves' Tools", "ability": "dexterity", "proficient": True},
        {"slug": "lute", "name": "Lute", "ability": "charisma", "proficient": False},
    ]
    assert tool_entries({}, set()) == []
