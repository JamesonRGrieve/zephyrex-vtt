# SPDX-License-Identifier: AGPL-3.0-or-later
"""A character's lasting state under the srd-5e pack (Zephyrex RPG, 2026-11-28: the story follows the
game's state): hit points outlast a fight and start the next; 0 hit points is Unconscious until
healed; a Short Rest spends Hit Point Dice (the class's die plus the Constitution modifier) and a
Long Rest restores everything and an Exhaustion level; conditions are the pack's; character_sheet
shows it all; the GM alone rests or sets a condition, and never mid-fight."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from zephyrex.extensions.rpg_combat.EXT_RPGCombat import RPGCombatExtension
from zephyrex.extensions.rpg_combat.Recovery import recovery_for
from zephyrex.extensions.rpg_dice.EXT_RPGDice import RPGDiceExtension
from zephyrex.extensions.rpg_systems.EXT_RPGSystems import RPGSystemsExtension
from zephyrex.testing.factories import create_user

from vtt_app import create


@pytest.fixture(scope="module")
def server() -> Iterator[TestClient]:
    with TestClient(create()) as client:
        yield client


def _headers(user: Any) -> dict[str, str]:
    return {"Authorization": f"Bearer {user.jwt}"}


def _create(server: TestClient, user: Any, resource: str, **fields: Any) -> dict[str, Any]:
    response = server.post(f"/v1/{resource}", json={resource: fields}, headers=_headers(user))
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()[resource]
    return created


def _template(server: TestClient, user: Any, system_id: str, slug: str) -> str:
    response = server.get("/v1/trait", params={"slug": slug, "game_system_id": system_id}, headers=_headers(user))
    assert response.status_code == 200, response.text
    found = [one for one in response.json()["traits"] if one.get("campaign_id") is None]
    assert len(found) == 1, found
    return str(found[0]["id"])


def _run(call: Any) -> Any:
    return asyncio.run(call)


def _table(server: TestClient) -> dict[str, Any]:
    gm, player, stranger = create_user(server), create_user(server), create_user(server)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    system_id = systems["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="Split Antler", user_id=gm.id, game_system_id=system_id)
    brann = _create(server, gm, "person", name="Brann", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, value in (("strength", 16), ("dexterity", 14), ("constitution", 14), ("hit-points", 30), ("proficiency-bonus", 2)):
        _create(server, gm, "person_trait", person_id=brann["id"], trait_id=_template(server, gm, system_id, slug), value=value)
    # A third-level Fighter: three d10 Hit Point Dice.
    fighter = _create(server, gm, "trait", name="Fighter", kind="class", game_system_id=system_id, campaign_id=campaign["id"])
    level = _create(server, gm, "trait", name="Level", kind="resource", game_system_id=system_id, campaign_id=campaign["id"])
    _create(server, gm, "person_trait", person_id=brann["id"], trait_id=fighter["id"])
    _create(server, gm, "person_trait", person_id=brann["id"], trait_id=level["id"], value=3)
    registry = server.app.state.model_registry  # type: ignore[attr-defined]
    # The highest face every time, so the arithmetic is the rules', not luck's.
    recovery = recovery_for(registry, str(gm.id), campaign["id"], draw=lambda sides: sides)
    return {"gm": gm, "player": player, "stranger": stranger, "campaign": campaign, "brann": brann, "recovery": recovery}


@pytest.fixture(scope="module")
def table(server: TestClient) -> dict[str, Any]:
    return _table(server)


def _sheet_state(table: dict[str, Any], who: Any) -> dict[str, Any]:
    sheet = _run(RPGDiceExtension.character_sheet(str(who.id), table["brann"]["id"]))
    return dict(sheet["state"])


def test_a_whole_character_has_its_sheets_hit_points_and_all_its_hit_dice(table: dict[str, Any]) -> None:
    state = _sheet_state(table, table["player"])
    assert state == {
        "hp": 30,
        "hp_max": 30,
        "hit_dice": {"die": "d10", "total": 3, "spent": 0, "left": 3},
        "exhaustion": 0,
        "conditions": [],
    }, "the player reads their own state on the sheet"


def test_a_short_rest_spends_hit_dice_until_whole(table: dict[str, Any]) -> None:
    recovery, brann = table["recovery"], table["brann"]["id"]
    recovery.set_hp(brann, 5)
    rested = recovery.rest_all([brann], "short")["rested"][0]
    # d10 (10) + Con +2 = 12 a die: 5 → 17 → 29 → 30, three dice.
    assert [one["regained"] for one in rested["rolls"]] == [12, 12, 12]
    assert (rested["hp_before"], rested["hp"], rested["hit_dice"]["left"]) == (5, 30, 0)
    recovery.set_hp(brann, 20)
    assert recovery.rest_all([brann], "short")["rested"][0]["rolls"] == [], "no dice left to spend"


def test_zero_hit_points_is_unconscious_until_healed_and_a_long_rest_restores(table: dict[str, Any]) -> None:
    recovery, brann, gm = table["recovery"], table["brann"]["id"], str(table["gm"].id)
    assert recovery.set_hp(brann, 0)["conditions"] == ["Unconscious"]
    refused = recovery.rest_all([brann], "long")["rested"][0]
    assert refused["refused"].startswith("A long rest needs at least 1 Hit Point") and refused["hp"] == 0
    _run(RPGCombatExtension.set_condition(gm, brann, "exhaustion"))
    tired = _run(RPGCombatExtension.set_condition(gm, brann, "Exhaustion"))
    assert (tired["exhaustion"], tired["dies"]) == (2, False) and "Exhaustion" in tired["conditions"]
    healed = recovery.heal(brann, "2d4+2")
    assert (healed["rolled"], healed["hp"], healed["conditions"]) == (10, 10, ["Exhaustion"]), "any healing ends Unconscious"
    rested = _run(RPGCombatExtension.rest(gm, table["campaign"]["id"], [brann], "long"))["rested"][0]
    assert (rested["hp"], rested["hit_dice"]["spent"], rested["exhaustion"]) == (30, 0, 1)


def test_conditions_are_the_packs_and_come_off_again(table: dict[str, Any]) -> None:
    gm, brann = str(table["gm"].id), table["brann"]["id"]
    assert "Prone" in _run(RPGCombatExtension.set_condition(gm, brann, "prone"))["conditions"]
    assert "Prone" in _sheet_state(table, table["gm"])["conditions"]
    assert "Prone" not in _run(RPGCombatExtension.set_condition(gm, brann, "Prone", present=False))["conditions"]
    with pytest.raises(HTTPException) as unknown:
        _run(RPGCombatExtension.set_condition(gm, brann, "Flying"))
    assert unknown.value.status_code == 422 and "Grappled" in unknown.value.detail["message"]
    with pytest.raises(HTTPException) as rest_kind:
        _run(RPGCombatExtension.rest(gm, table["campaign"]["id"], [brann], "nap"))
    assert rest_kind.value.status_code == 422 and "short or long" in rest_kind.value.detail["message"]


def test_only_the_gm_rests_or_sets_a_condition(table: dict[str, Any]) -> None:
    brann = table["brann"]["id"]
    for who in (table["player"], table["stranger"]):
        with pytest.raises(HTTPException) as refused:
            _run(RPGCombatExtension.rest(str(who.id), table["campaign"]["id"], [brann], "long"))
        assert refused.value.status_code == 404
        with pytest.raises(HTTPException) as refused:
            _run(RPGCombatExtension.set_condition(str(who.id), brann, "Prone"))
        assert refused.value.status_code == 404


def test_hit_points_outlast_a_fight_and_no_one_rests_in_one(server: TestClient) -> None:
    table = _table(server)
    gm, brann = str(table["gm"].id), table["brann"]["id"]
    table["recovery"].set_hp(brann, 7)
    guard = _create(server, table["gm"], "person", name="Holt", kind="npc", campaign_id=table["campaign"]["id"])
    started = _run(RPGCombatExtension.start_encounter(gm, table["campaign"]["id"], person_ids=[brann, guard["id"]]))
    options = _run(RPGCombatExtension.combat_options(gm, started["id"], brann))
    assert (options["hp"], options["hp_max"]) == (7, 30), "the fight starts from what the last one left"
    with pytest.raises(HTTPException) as mid_fight:
        _run(RPGCombatExtension.rest(gm, table["campaign"]["id"], [brann], "short"))
    assert mid_fight.value.status_code == 422 and "Initiative" in mid_fight.value.detail["message"]
    # A heal mid-fight shows in the fight.
    table["recovery"].heal(brann, "1d4")
    assert _run(RPGCombatExtension.combat_options(gm, started["id"], brann))["hp"] == 11


def test_a_potion_heals_and_is_spent_and_a_sword_has_no_use(server: TestClient) -> None:
    table = _table(server)
    gm, brann, campaign = str(table["gm"].id), table["brann"]["id"], table["campaign"]["id"]
    potion = _create(server, table["gm"], "item", name="Potion of Healing", kind="consumable", stack_size=5, campaign_id=campaign)
    sword = _create(server, table["gm"], "item", name="Longsword", kind="weapon", campaign_id=campaign)
    potions = _create(server, table["gm"], "item_instance", item_id=potion["id"], owner_person_id=brann, quantity=2)
    blade = _create(server, table["gm"], "item_instance", item_id=sword["id"], owner_person_id=brann)
    table["recovery"].set_hp(brann, 0)

    drunk = _run(RPGCombatExtension.use_item(gm, brann, potions["id"]))
    assert drunk["effect"]["healing"] == "2d4+2" and 4 <= drunk["effect"]["rolled"][0] <= 10
    assert drunk["hp"] == drunk["effect"]["rolled"][0] and "Unconscious" not in drunk["conditions"], "healed from 0, awake"
    assert (drunk["spent"], drunk["left"]) == (1, 1)
    gear = {one["name"]: one["quantity"] for one in _run(RPGDiceExtension.character_sheet(gm, brann))["gear"]}
    assert gear == {"Potion of Healing": 1, "Longsword": 1}

    with pytest.raises(HTTPException) as too_many:
        _run(RPGCombatExtension.use_item(gm, brann, potions["id"], quantity=2))
    assert too_many.value.status_code == 422 and "only 1" in too_many.value.detail["message"]
    with pytest.raises(HTTPException) as no_use:
        _run(RPGCombatExtension.use_item(gm, brann, blade["id"]))
    assert no_use.value.status_code == 422 and "Longsword has no use the rules know" in no_use.value.detail["message"]
    stranger_thing = _create(server, table["gm"], "item_instance", item_id=potion["id"], quantity=1)
    with pytest.raises(HTTPException) as not_carried:
        _run(RPGCombatExtension.use_item(gm, brann, stranger_thing["id"]))
    assert not_carried.value.status_code == 409
    with pytest.raises(HTTPException) as player:
        _run(RPGCombatExtension.use_item(str(table["player"].id), brann, potions["id"]))
    assert player.value.status_code == 404

    last = _run(RPGCombatExtension.use_item(gm, brann, potions["id"]))
    assert last["left"] == 0 and "Potion of Healing" not in {one["name"] for one in _run(RPGDiceExtension.character_sheet(gm, brann))["gear"]}


def test_people_now_reads_several_as_their_sheets_do(server: TestClient) -> None:
    table = _table(server)
    gm, brann, campaign = table["gm"], table["brann"]["id"], table["campaign"]["id"]
    guard = _create(server, gm, "person", name="Holt", kind="npc", campaign_id=campaign)
    drifter = _create(server, gm, "person", name="Nobody's", kind="npc")
    other = _table(server)["brann"]["id"]
    rope = _create(server, gm, "item", name="Rope", kind="misc", campaign_id=campaign)
    _create(server, gm, "item_instance", item_id=rope["id"], owner_person_id=brann, quantity=2)
    asked = [brann, guard["id"], drifter["id"], other, "no-such-person", brann]

    now = _run(RPGDiceExtension.people_now(str(gm.id), asked))
    assert now == {
        brann: {"hp": 30, "hp_max": 30, "conditions": [], "gear": [{"name": "Rope", "quantity": 2}]},
        guard["id"]: {"hp": None, "hp_max": None, "conditions": [], "gear": []},
    }, "another GM's character, one in no campaign and an unknown id are left out"

    table["recovery"].set_hp(brann, 7)
    table["recovery"].set_condition(brann, "Prone")
    for who in (gm, table["player"]):
        now = _run(RPGDiceExtension.people_now(str(who.id), asked))
        sheet = _run(RPGDiceExtension.character_sheet(str(who.id), brann))
        assert (now[brann]["hp"], now[brann]["hp_max"], now[brann]["conditions"]) == (7, 30, ["Prone"])
        assert {key: now[brann][key] for key in ("hp", "hp_max", "conditions")} == {key: sheet["state"][key] for key in ("hp", "hp_max", "conditions")}
        assert now[brann]["gear"] == [{"name": one["name"], "quantity": one["quantity"]} for one in sheet["gear"]]
    assert set(now) == {brann}, "a player reads their own character, not the GM's guard"
    assert _run(RPGDiceExtension.people_now(str(table["stranger"].id), asked)) == {}
    assert _run(RPGDiceExtension.people_now(str(gm.id), [])) == {}
    with pytest.raises(HTTPException) as crowd:
        _run(RPGDiceExtension.people_now(str(gm.id), [f"person-{number}" for number in range(101)]))
    assert crowd.value.status_code == 422


def test_people_now_answers_whoever_plays_through_a_seat(server: TestClient) -> None:
    from zephyrex.extensions.rpg_table.BLL_RPGTable import TableSeatManager

    table = _table(server)
    guard = _create(server, table["gm"], "person", name="Holt", kind="npc", campaign_id=table["campaign"]["id"])
    seated = str(table["stranger"].id)
    opened = _create(server, table["gm"], "table", name="Session", campaign_id=table["campaign"]["id"])
    seats = TableSeatManager.trusted(server.app.state.model_registry)  # type: ignore[attr-defined]
    seats.create_row(conversation_id=opened["conversation_id"], person_id=guard["id"], name="Holt", avatar=None, controller_id=seated)
    assert set(_run(RPGDiceExtension.people_now(seated, [guard["id"], table["brann"]["id"]]))) == {guard["id"]}


def test_people_now_takes_no_more_reads_for_more_people(server: TestClient) -> None:
    table = _table(server)
    gm, campaign = table["gm"], table["campaign"]["id"]
    hit_points = _template(server, gm, table["campaign"]["game_system_id"], "hit-points")
    crowd = [table["brann"]["id"]]
    for number in range(5):
        one = _create(server, gm, "person", name=f"Guard {number}", kind="npc", campaign_id=campaign)
        _create(server, gm, "person_trait", person_id=one["id"], trait_id=hit_points, value=11)
        crowd.append(one["id"])

    def reads(people: list[str]) -> int:
        statements: list[str] = []

        def seen(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
            statements.append(statement)

        event.listen(Engine, "before_cursor_execute", seen)
        try:
            assert len(_run(RPGDiceExtension.people_now(str(gm.id), people))) == len(people)
        finally:
            event.remove(Engine, "before_cursor_execute", seen)
        return len(statements)

    reads(crowd)  # whatever a first call caches
    assert 0 < reads(crowd) <= reads(crowd[:1])
