# SPDX-License-Identifier: AGPL-3.0-or-later
"""Conditions.py: Prone and Grappled in attack rolls and moves, by the srd-5e pack's own effects."""

import json
from pathlib import Path

from zephyrex.extensions.rpg_combat.Conditions import attack_mode, conditions_named, escape_of, footing

PACK = json.loads((Path(__file__).resolve().parents[1] / "rpg_systems" / "packs" / "srd-5e.json").read_text())


def test_the_pack_holds_the_effects_and_the_escape() -> None:
    assert PACK["conditions"]["effects"]["Prone"]["attacked_within_ft"] == 5
    assert PACK["conditions"]["effects"]["Grappled"] == {"speed": 0, "attacks_not_at_grappler": "disadvantage"}
    assert PACK["test"]["advantage"]["both"] == "neither"
    assert escape_of(PACK)["checks"] == ["athletics", "acrobatics"]
    assert escape_of(PACK)["ends_if_grappler"] == "Incapacitated"


def test_a_prone_target_is_easier_close_and_harder_far() -> None:
    close = attack_mode(PACK, set(), {"Prone"}, 5)
    assert (close.mode, close.advantage) == ("advantage", ["the target is Prone, within 5 ft"])
    far = attack_mode(PACK, set(), {"Prone"}, 30)
    assert (far.mode, far.disadvantage) == ("disadvantage", ["the target is Prone, 30 ft away"])
    assert attack_mode(PACK, set(), {"Prone"}, None).mode is None, "no distance known: the rule isn't applied"


def test_a_prone_attacker_has_disadvantage_and_both_cancel() -> None:
    assert attack_mode(PACK, {"Prone"}, set(), 5).mode == "disadvantage"
    both = attack_mode(PACK, {"Prone"}, {"Prone"}, 5)
    assert both.mode is None and both.cancelled
    assert both.note(PACK) == "; Advantage (the target is Prone, within 5 ft) and Disadvantage (the attacker is Prone) cancel: one d20"
    # Two reasons on one side still cancel against one on the other (They Don't Stack).
    many = attack_mode(PACK, {"Prone"}, {"Prone"}, 5, disadvantage="beyond normal range (30 ft away, normal 20 ft)")
    assert many.mode is None and len(many.disadvantage) == 2


def test_grappled_has_disadvantage_against_anyone_but_its_grappler() -> None:
    other = attack_mode(PACK, {"Grappled"}, set(), 5, grappler="g", target_id="x")
    assert (other.mode, other.disadvantage) == ("disadvantage", ["the attacker is Grappled, and the target isn't its grappler"])
    assert attack_mode(PACK, {"Grappled"}, set(), 5, grappler="g", target_id="g").mode is None
    assert attack_mode(PACK, {"Grappled"}, set(), 5, grappler=None, target_id="x").mode is None, "no grappler on record"


def test_a_reach_reason_alone_keeps_its_note() -> None:
    made = attack_mode(PACK, set(), set(), 40, disadvantage="beyond normal range (40 ft away, normal 20 ft)")
    assert made.note(PACK) == "; rolled with Disadvantage (beyond normal range (40 ft away, normal 20 ft)): 2 d20, the lower kept"
    assert attack_mode(PACK, set(), set(), 5).note(PACK) == ""


def test_footing_grappled_holds_and_prone_stands_with_half() -> None:
    assert footing(PACK, {"Grappled"}, 30).held == "it is Grappled (Speed 0)"
    assert footing(PACK, {"Grappled", "Prone"}, 30).feet == 0
    stand = footing(PACK, {"Prone"}, 30)
    assert (stand.feet, stand.stands) == (15, True)
    assert footing(PACK, {"Prone"}, 25).feet == 13, "half of 25, rounded down, is 12 spent"
    assert footing(PACK, {"Prone"}, 0).held == "it is Prone at Speed 0 and can't stand"
    assert (footing(PACK, set(), 30).feet, footing(PACK, set(), 30).stands) == (30, False)


def test_conditions_named_reads_json_lists() -> None:
    assert conditions_named('["Prone", "Grappled"]') == {"Prone", "Grappled"}
    assert conditions_named(["Prone"]) == {"Prone"} and conditions_named(None) == set() and conditions_named("not json") == set()
