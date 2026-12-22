# SPDX-License-Identifier: AGPL-3.0-or-later
"""A campaign's table state saved per line of play and put back for a chat fork (Zephyrex RPG,
2026-12-19, scen292: a fork from before the brawl still had Brannoc and his mates down)."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from zephyrex.extensions.rpg_builder.EXT_RPGBuilder import RPGBuilderExtension
from zephyrex.extensions.rpg_combat.EXT_RPGCombat import RPGCombatExtension
from zephyrex.extensions.rpg_scene.EXT_RPGScene import RPGSceneExtension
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
    return response.json()[resource]


def _run(call: Any) -> Any:
    return asyncio.run(call)


def _tokens(server: TestClient, gm: Any, scene_id: str) -> dict[str, tuple[float, float]]:
    listed = server.get("/v1/scene_token", params={"scene_id": scene_id}, headers=_headers(gm)).json()["scene_tokens"]
    return {one["name"]: (one["x"], one["y"]) for one in listed}


def test_a_fork_puts_the_table_back_as_its_line_left_it(server: TestClient) -> None:
    gm = create_user(server)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    campaign = _create(server, gm, "campaign", name="The Tavern Start", user_id=gm.id, game_system_id=systems["srd-5e"]["id"])
    brannoc = _create(server, gm, "person", name="Brannoc", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), brannoc["id"], "guard"))
    delia = _create(server, gm, "person", name="Delia Marsh", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), delia["id"], "guard"))
    scene = _create(server, gm, "scene", name="Taproom", campaign_id=campaign["id"], width=2000, height=2000)
    cellar = _create(server, gm, "scene", name="Cellar", campaign_id=campaign["id"], width=2000, height=2000)
    _create(server, gm, "scene_token", name="Brannoc", scene_id=scene["id"], person_id=brannoc["id"], x=0, y=0)
    _create(server, gm, "scene_token", name="Delia", scene_id=scene["id"], person_id=delia["id"], x=300, y=0)
    gid, cid = str(gm.id), campaign["id"]

    # The line before the brawl: a fight running, no one hurt.
    fight = _run(RPGCombatExtension.start_encounter(gid, cid, scene_id=scene["id"], person_ids=[brannoc["id"], delia["id"]]))
    _run(RPGCombatExtension.set_disposition(gid, fight["id"], brannoc["id"], hostile_to=[delia["id"]]))
    saved = _run(RPGCombatExtension.export_state(gid, cid))
    assert saved["version"] == 1 and saved["campaign_id"] == cid
    turn = _run(RPGCombatExtension.encounter_order(gid, fight["id"]))["current_combatant_id"]

    # The abandoned branch: Brannoc out, Delia Prone and in the cellar, a stool token, the fight over
    # and a second one begun.
    _run(RPGCombatExtension.defeat_combatant(gid, fight["id"], brannoc["id"]))
    _run(RPGCombatExtension.set_condition(gid, delia["id"], "prone"))
    delia_token = next(one for one in _run(RPGCombatExtension.encounter_order(gid, fight["id"]))["combatants"] if one["person_id"] == delia["id"])
    _run(RPGSceneExtension.move_token_to_scene(gid, delia_token["scene_token_id"], cellar["id"]))
    _create(server, gm, "scene_token", name="Stool", scene_id=scene["id"], x=600, y=600)
    later = _run(RPGCombatExtension.start_encounter(gid, cid, person_ids=[brannoc["id"]], name="Later"))

    # Only the GM, and nothing written for a blob this server can't read.
    with pytest.raises(HTTPException):
        _run(RPGCombatExtension.restore_state(str(create_user(server).id), cid, saved))
    for wrong in ({**saved, "version": 99}, {**saved, "campaign_id": "elsewhere"}, {**saved, "tokens": "none"}):
        with pytest.raises(HTTPException) as refused:
            _run(RPGCombatExtension.restore_state(gid, cid, wrong))
        assert refused.value.status_code == 422
    assert "Stool" in _tokens(server, gm, scene["id"]), "a refused restore writes nothing"

    back = _run(RPGCombatExtension.restore_state(gid, cid, saved))
    # Delia's move made her a new token in the cellar: that one and the stool go; hers comes back.
    assert back["restored"]["fights_ended"] == 1 and back["restored"]["fights"] == 1 and back["restored"]["tokens_removed"] == 2, back
    assert any("coins" in one for one in back["not_restored"]) and not any("feature uses" in one for one in back["not_restored"])
    order = _run(RPGCombatExtension.encounter_order(gid, fight["id"]))
    assert order["status"] == "running" and order["current_combatant_id"] == turn
    assert {one["person_id"]: one["is_defeated"] for one in order["combatants"]} == {brannoc["id"]: False, delia["id"]: False}
    assert {one["person_id"]: one["hostile_to"] for one in order["combatants"]}[brannoc["id"]] == [delia["id"]]
    assert _run(RPGCombatExtension.encounter_order(gid, later["id"]))["status"] == "ended", "the fight begun since is over"
    assert _tokens(server, gm, scene["id"]) == {"Brannoc": (0, 0), "Delia": (300, 0)}, "Delia back from the cellar; no stool"
    assert _tokens(server, gm, cellar["id"]) == {}
    taproom = server.get("/v1/scene_token", params={"scene_id": scene["id"]}, headers=_headers(gm)).json()["scene_tokens"]
    linked = {one["person_id"]: one["scene_token_id"] for one in order["combatants"]}
    assert linked[delia["id"]] == next(one["id"] for one in taproom if one["name"] == "Delia"), "her combatant is her token again"
    sheet = _run(RPGCombatExtension.set_condition(gid, delia["id"], "blinded", False))
    assert "Prone" not in (sheet["conditions"] or []) and "prone" not in (sheet["conditions"] or []), sheet

    # A fork of the fork: the restored branch exports as the line it came back to.
    again = _run(RPGCombatExtension.export_state(gid, cid))
    assert {one["id"] for one in again["fights"]} == {fight["id"]}
    assert sorted((one["name"], one["x"], one["y"]) for one in again["tokens"]) == sorted((one["name"], one["x"], one["y"]) for one in saved["tokens"])
