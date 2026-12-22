# SPDX-License-Identifier: AGPL-3.0-or-later
"""FeatureUses.py: every form the public dnd5e release-6.0.6's class, origin and feat documents state a
use limit in, and what each rest gives back."""

from typing import Any

from zephyrex.extensions.rpg_combat.FeatureUses import Sheet, after_rest, limited, most, spent_of, uses_of

FIGHTER = {
    "identifier": "fighter",
    "advancement": [
        {"type": "ScaleValue", "title": "Second Wind", "configuration": {"identifier": "", "type": "number", "scale": {"1": {"value": 2}, "4": {"value": 3}}}},
        {"type": "ScaleValue", "title": "Action Surge", "configuration": {"identifier": "", "type": "number", "scale": {"2": {"value": 1}, "17": {"value": 2}}}},
    ],
}
CLERIC = {
    "identifier": "cleric",
    "advancement": {
        "a1": {"type": "ScaleValue", "title": "Channel Divinity Uses", "configuration": {"identifier": "channel-divinity", "type": "number", "scale": {"2": {"value": 2}}}},
    },
}
SHEET = Sheet({"charisma": 16, "wisdom": 8}, 2, {"fighter": (4, FIGHTER), "cleric": (None, CLERIC), "paladin": (3, {})})
SECOND_WIND: dict[str, Any] = {
    "uses": {"max": "@scale.fighter.second-wind", "recovery": [{"period": "lr", "type": "recoverAll"}, {"period": "sr", "type": "formula", "formula": "1"}]}
}
ACTION_SURGE: dict[str, Any] = {"uses": {"max": "@scale.fighter.action-surge", "recovery": [{"period": "sr", "type": "recoverAll"}]}}


def test_each_form_of_limit_is_read_from_the_sheet() -> None:
    assert most("@scale.fighter.second-wind", SHEET) == 3, "the class table at level 4"
    assert most("@prof", SHEET) == 2 and most(1, SHEET) == 1
    assert most("(max(1,@abilities.cha.mod))", SHEET) == 3 and most("max(1, @abilities.wis.mod)", SHEET) == 1
    assert most("5 * @classes.paladin.levels", SHEET) == 15


def test_what_it_cannot_read_is_no_limit_never_a_guess() -> None:
    assert most("", SHEET) is None and most(None, SHEET) is None and most("@custom.thing", SHEET) is None
    assert most("@scale.cleric.channel-divinity", SHEET) is None, "a class whose level isn't known"
    assert most("@scale.monk.focus", SHEET) is None, "a class it hasn't"
    assert most("@scale.fighter.action-surge", Sheet({}, 2, {"fighter": (1, FIGHTER)})) is None, "not gained yet"
    assert most("20", SHEET) is None, "a counter, not a limit"
    level_two = Sheet({}, 2, {"cleric": (2, CLERIC)})
    assert most("@scale.cleric.channel-divinity", level_two) == 2, "advancements keyed by id"


def test_rests_give_back_what_each_feature_says() -> None:
    features = limited([("second-wind", SECOND_WIND), ("action-surge", ACTION_SURGE), ("extra-attack", {})], SHEET, {"second-wind": 2})
    assert features["second-wind"] == {"max": 3, "left": 1, "recovers": {"long": "all", "short": 1}}
    assert features["action-surge"] == {"max": 1, "left": 1, "recovers": {"short": "all", "long": "all"}}, "a Long Rest gives what a Short Rest does"
    assert "extra-attack" not in features and uses_of({}, SHEET, 0) is None
    spent = {"second-wind": 2, "action-surge": 1, "gone": 1}
    assert after_rest(spent, features, "short") == {"second-wind": 1}
    assert after_rest(spent, features, "long") == {}


def test_stored_text_that_is_not_ours_reads_as_nothing_spent() -> None:
    assert spent_of('{"second-wind": 1, "rage": 0}') == {"second-wind": 1}
    assert spent_of(None) == {} and spent_of("[1]") == {} and spent_of("nonsense") == {}
