# SPDX-License-Identifier: AGPL-3.0-or-later
"""Morale.py: when a fighter's nerve is tested, and that it isn't tested twice for one cause."""

from zephyrex.extensions.rpg_combat.Morale import Nerve, Record, cause_for, fearless, record_of
from zephyrex.extensions.rpg_systems.Packs import load_pack

FOE = Nerve("hero", "friendly", True)


def _side(*standing: bool) -> list[Nerve]:
    return [Nerve(f"mate{at}", "hostile", up, 10, 10) for at, up in enumerate(standing)]


def test_half_the_side_or_its_leader_lost_tests_those_left() -> None:
    whole, third, half = _side(True, True, True), _side(True, True, False), _side(True, True, False, False)
    assert cause_for(whole[0], whole, [FOE], None, ()) is None
    assert cause_for(third[0], third, [FOE], None, ()) is None, "one of three isn't half"
    assert cause_for(half[0], half, [FOE], None, ()) == "half_lost"
    assert cause_for(third[0], third, [FOE], "mate2", ()) == "leader_lost"
    assert cause_for(third[0], third, [FOE], "mate1", ()) is None, "the leader still stands"
    assert cause_for(half[2], half, [FOE], None, ()) is None, "one who is down isn't tested"


def test_beaten_is_half_hit_points_and_two_foes_to_one() -> None:
    hurt = Nerve("mate0", "hostile", True, 5, 10)
    two = [FOE, Nerve("friend", "friendly", True)]
    assert cause_for(hurt, [hurt], two, None, ()) == "beaten"
    assert cause_for(hurt, [hurt], [FOE], None, ()) is None, "one to one is still a fight"
    assert cause_for(Nerve("mate0", "hostile", True, 6, 10), [hurt], two, None, ()) is None
    assert cause_for(Nerve("mate0", "hostile", True), [hurt], two, None, ()) is None, "hit points not known"


def test_one_cause_is_tested_once_and_a_new_one_again() -> None:
    half = _side(True, True, False, False)
    assert cause_for(half[0], half, [FOE], None, ("half_lost",)) is None
    assert cause_for(half[0], half, [FOE], "mate3", ("half_lost",)) == "leader_lost"
    assert cause_for(half[0], half, [Nerve("hero", "friendly", False)], None, ()) is None, "no foe stands"


def test_the_record_reads_back() -> None:
    kept = Record(("half_lost",), "beaten", "hostile")
    assert record_of(kept.text()) == kept and kept.tested == ("half_lost", "beaten")
    assert record_of(None) == Record() and record_of("[]") == Record()


def test_a_block_immune_to_being_frightened_has_no_nerve_to_lose() -> None:
    blocks = {one["slug"]: one for one in (load_pack("srd-5e") or {})["npcs"]["blocks"]}
    assert fearless(blocks["animated-armor"]) is True
    assert fearless(blocks["guard"]) is False and fearless(None) is False
