# SPDX-License-Identifier: AGPL-3.0-or-later
"""Reach on a scene (combat phase 3), against a real server under the srd-5e pack: a fighter with a
longsword and a longbow and a Guard (a Spear, thrown 20/60) on the encounter's scene. combat_options
offers each action only the targets in its reach or range, says how far each is and which ones its
roll has Disadvantage against; take_combat_action refuses a target out of reach and rolls two d20s,
keeping the lower, at long range."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from zephyrex.extensions.rpg_builder.EXT_RPGBuilder import RPGBuilderExtension
from zephyrex.extensions.rpg_combat.EXT_RPGCombat import RPGCombatExtension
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
    found = response.json()["traits"]
    assert len(found) == 1, found
    return str(found[0]["id"])


def _run(call: Any) -> Any:
    return asyncio.run(call)


@pytest.fixture(scope="module")
def field(server: TestClient) -> dict[str, Any]:
    gm, player = create_user(server), create_user(server)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    system_id = systems["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="Watchtower", user_id=gm.id, game_system_id=system_id)
    brann = _create(server, gm, "person", name="Brann", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, value in (("strength", 16), ("dexterity", 14), ("hit-points", 12), ("proficiency-bonus", 2), ("longsword", None), ("longbow", None)):
        fields = {"value": value} if value is not None else {}
        _create(server, gm, "person_trait", person_id=brann["id"], trait_id=_template(server, gm, system_id, slug), **fields)
    guard = _create(server, gm, "person", name="Holt", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), guard["id"], "guard"))
    _create(server, gm, "disposition", person_id=guard["id"], target_kind="party", attitude="hostile", is_default=True)
    # A 100-pixel, 5-foot grid: Brann in the corner, the Guard three squares off (15 feet).
    scene = _create(server, gm, "scene", name="Yard", campaign_id=campaign["id"], width=4000, height=4000)
    _create(server, gm, "scene_token", name="Brann", scene_id=scene["id"], person_id=brann["id"], x=0, y=0)
    holt = _create(server, gm, "scene_token", name="Holt", scene_id=scene["id"], person_id=guard["id"], x=300, y=0)
    started = _run(
        RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], scene_id=scene["id"], person_ids=[brann["id"], guard["id"]])
    )
    assert started["status"] == "running", started
    return {"server": server, "gm": gm, "encounter": started, "brann": brann, "guard": guard, "holt": holt}


def _options(field: dict[str, Any], person: dict[str, Any]) -> dict[str, Any]:
    return _run(RPGCombatExtension.combat_options(str(field["gm"].id), field["encounter"]["id"], person["id"]))


def _move_guard(field: dict[str, Any], x: int) -> None:
    server, path = field["server"], f"/v1/scene_token/{field['holt']['id']}"
    current = server.get(path, headers=_headers(field["gm"]))
    response = server.put(
        path, json={"scene_token": {"x": x}}, headers={**_headers(field["gm"]), "If-Match": current.headers["ETag"]}
    )
    assert response.status_code == 200, response.text


def _offered(options: dict[str, Any]) -> dict[str, tuple[list[str], dict[str, str]]]:
    return {one["id"]: (one["targets"], one["disadvantage"]) for one in options["actions"] if one["kind"] == "attack"}


def test_listed_people_fight_as_their_tokens_on_the_scene(field: dict[str, Any]) -> None:
    """Zephyrex RPG, scen280: a fight started with person_ids and scene_id read back every combatant
    with no token. Each is now its token on that scene, as a fight from the scene's tokens is."""
    order = _run(RPGCombatExtension.encounter_order(str(field["gm"].id), field["encounter"]["id"]))
    linked = {one["person_id"]: one["scene_token_id"] for one in order["combatants"]}
    assert linked[field["guard"]["id"]] == field["holt"]["id"]
    assert linked[field["brann"]["id"]] is not None and linked[field["brann"]["id"]] != field["holt"]["id"]


def test_someone_on_the_scene_joins_a_fight_under_way(server: TestClient) -> None:
    """Zephyrex RPG, scen292: "slaps the paunchy constable" landed on Tobin, since the constable
    wasn't in the fight. join_encounter brings him in: his token, his sheet's hit points, his own
    initiative, the turn left where it was and the others' stances as set."""
    gm = create_user(server)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    campaign = _create(server, gm, "campaign", name="The Tavern Start", user_id=gm.id, game_system_id=systems["srd-5e"]["id"])
    people = {}
    for name in ("Brakka", "Tobin Reddle", "Dunstan Pell"):
        people[name] = _create(server, gm, "person", name=name, kind="npc", campaign_id=campaign["id"])
        _run(RPGBuilderExtension.npc_sheet(str(gm.id), people[name]["id"], "guard"))
    scene = _create(server, gm, "scene", name="Taproom", campaign_id=campaign["id"], width=4000, height=4000)
    tokens = {
        name: _create(server, gm, "scene_token", name=name, scene_id=scene["id"], person_id=one["id"], x=100 * index, y=0)
        for index, (name, one) in enumerate(people.items())
    }
    gid, brakka, tobin, pell = str(gm.id), people["Brakka"]["id"], people["Tobin Reddle"]["id"], people["Dunstan Pell"]["id"]
    fight = _run(RPGCombatExtension.start_encounter(gid, campaign["id"], scene_id=scene["id"], person_ids=[brakka, tobin]))
    _run(RPGCombatExtension.set_disposition(gid, fight["id"], brakka, hostile_to=[tobin]))
    turn = _run(RPGCombatExtension.encounter_order(gid, fight["id"]))["current_combatant_id"]

    joined = _run(RPGCombatExtension.join_encounter(gid, fight["id"], pell))
    by_person = {one["person_id"]: one for one in joined["combatants"]}
    assert set(by_person) == {brakka, tobin, pell} and joined["current_combatant_id"] == turn, joined
    assert by_person[pell]["scene_token_id"] == tokens["Dunstan Pell"]["id"]
    assert by_person[pell]["hp_max"] == 11 and by_person[pell]["initiative"] is not None, by_person[pell]
    assert by_person[brakka]["hostile_to"] == [tobin], "Brakka's stance stays as the fight set it"
    for wrong in ((gid, pell), (str(create_user(server).id), people["Tobin Reddle"]["id"])):
        with pytest.raises(HTTPException):
            _run(RPGCombatExtension.join_encounter(wrong[0], fight["id"], wrong[1]))


def test_targets_are_those_in_reach_or_range(field: dict[str, Any]) -> None:
    guard_id, brann_id = field["guard"]["id"], field["brann"]["id"]
    _move_guard(field, 300)
    brann = _options(field, field["brann"])
    assert brann["reach"] == "checked"
    assert [(one["person_id"], one["distance_ft"]) for one in brann["targets"]] == [(guard_id, 15)]
    assert _offered(brann) == {
        "attack:longsword": ([], {}),
        "attack:longbow": ([guard_id], {}),
        "attack:unarmed-strike": ([], {}),
        # An Improvised Weapon thrown (20/60 ft) reaches 15 feet (Zephyrex RPG, scen292).
        "attack:improvised-weapon": ([guard_id], {}),
    }
    # The Guard's Spear is thrown (20/60) when Brann is out of its reach.
    assert _offered(_options(field, field["guard"]))["attack:spear"] == ([brann_id], {})

    # Side by side: the longsword reaches, and the longbow has Disadvantage with an enemy that close.
    _move_guard(field, 100)
    brann = _options(field, field["brann"])
    assert brann["targets"][0]["distance_ft"] == 5
    assert _offered(brann)["attack:longsword"] == ([guard_id], {})
    assert _offered(brann)["attack:longbow"] == ([guard_id], {guard_id: "an enemy within 5 feet"})

    # 155 feet off: past the longbow's normal range (150), Disadvantage; past the Spear's long range, none.
    _move_guard(field, 3100)
    brann = _options(field, field["brann"])
    assert brann["targets"][0]["distance_ft"] == 155
    assert _offered(brann)["attack:longbow"] == ([guard_id], {guard_id: "beyond normal range (155 ft away, normal 150 ft)"})
    assert _offered(_options(field, field["guard"]))["attack:spear"] == ([], {})


def test_an_attack_out_of_reach_is_refused_and_one_at_long_range_keeps_the_lower_d20(
    field: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    gm, encounter = str(field["gm"].id), field["encounter"]["id"]
    brann, guard = field["brann"]["id"], field["guard"]["id"]
    _move_guard(field, 3100)
    with pytest.raises(HTTPException) as refused:
        _run(RPGCombatExtension.take_combat_action(gm, encounter, brann, "attack:longsword", target_ids=[guard], use_reaction=True))
    assert refused.value.status_code == 422
    faces = iter([18, 4])
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: next(faces) if sides == 20 else 1)
    shot = _run(RPGCombatExtension.take_combat_action(gm, encounter, brann, "attack:longbow", target_ids=[guard], use_reaction=True))
    assert shot["steps"][0] == {"step": "disadvantage", "reason": "beyond normal range (155 ft away, normal 150 ft)", "rolls": [18, 4]}
    # The lower die: 4 + 2 Dexterity + 2 Proficiency = 8 against the Guard's AC 16.
    assert (shot["roll"], shot["total"], shot["hit"]) == (4, 8, False)
