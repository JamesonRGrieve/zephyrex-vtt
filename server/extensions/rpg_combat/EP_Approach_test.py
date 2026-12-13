# SPDX-License-Identifier: AGPL-3.0-or-later
"""Moving into reach in a fight (Zephyrex RPG's scen184, 2026-12-12: "Fennick Quill attacks the
watchman with his shortsword" every round, the watchman out of reach, the fight stuck in round 2).
Against a real server under the srd-5e pack: a fighter with a longsword 35 feet from a Guard.
combat_options offers the Guard as an approach target of the longsword (not of the longbow, which
reaches already); take_combat_action with approach=true moves the fighter's token up to its Speed
(30 feet) and strikes; a target too far for that is a Dash toward it, no attack, the action spent."""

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
    campaign = _create(server, gm, "campaign", name="Quay", user_id=gm.id, game_system_id=system_id)
    brann = _create(server, gm, "person", name="Brann", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, value in (("strength", 16), ("dexterity", 14), ("hit-points", 12), ("proficiency-bonus", 2), ("longsword", None), ("longbow", None)):
        fields = {"value": value} if value is not None else {}
        _create(server, gm, "person_trait", person_id=brann["id"], trait_id=_template(server, gm, system_id, slug), **fields)
    guard = _create(server, gm, "person", name="Holt", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), guard["id"], "guard"))
    _create(server, gm, "disposition", person_id=guard["id"], target_kind="party", attitude="hostile", is_default=True)
    # A 100-pixel, 5-foot grid: Brann in the corner, the Guard seven squares off (35 feet).
    scene = _create(server, gm, "scene", name="Quayside", campaign_id=campaign["id"], width=4000, height=1000)
    token = _create(server, gm, "scene_token", name="Brann", scene_id=scene["id"], person_id=brann["id"], x=0, y=0)
    holt = _create(server, gm, "scene_token", name="Holt", scene_id=scene["id"], person_id=guard["id"], x=700, y=0)
    started = _run(
        RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], scene_id=scene["id"], person_ids=[brann["id"], guard["id"]])
    )
    assert started["status"] == "running", started
    return {"server": server, "gm": gm, "encounter": started["id"], "brann": brann, "guard": guard, "token": token, "holt": holt}


def _options(field: dict[str, Any]) -> dict[str, Any]:
    return _run(RPGCombatExtension.combat_options(str(field["gm"].id), field["encounter"], field["brann"]["id"]))


def _token(field: dict[str, Any], key: str) -> dict[str, Any]:
    response = field["server"].get(f"/v1/scene_token/{field[key]['id']}", headers=_headers(field["gm"]))
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()["scene_token"]
    return found


def _place(field: dict[str, Any], key: str, x: int) -> None:
    server, path = field["server"], f"/v1/scene_token/{field[key]['id']}"
    current = server.get(path, headers=_headers(field["gm"]))
    response = server.put(path, json={"scene_token": {"x": x}}, headers={**_headers(field["gm"]), "If-Match": current.headers["ETag"]})
    assert response.status_code == 200, response.text


def _brann_acts(field: dict[str, Any]) -> None:
    """Turns pass until it is Brann's, with his action free."""
    gm, encounter = str(field["gm"].id), field["encounter"]
    for _ in range(6):
        options = _options(field)
        if options["action_available"]:
            return
        _run(RPGCombatExtension.next_turn(gm, encounter))
    raise AssertionError("Brann's turn never came round")


def _approach(field: dict[str, Any]) -> dict[str, list[str]]:
    return {one["id"]: one["approach_targets"] for one in _options(field)["actions"]}


def test_a_melee_attack_offers_the_target_out_of_reach_as_an_approach(field: dict[str, Any]) -> None:
    guard = field["guard"]["id"]
    _place(field, "token", 0)
    _place(field, "holt", 700)
    options = _options(field)
    assert [(one["person_id"], one["distance_ft"]) for one in options["targets"]] == [(guard, 35)]
    offered = {one["id"]: (one["targets"], one["approach_targets"]) for one in options["actions"]}
    assert offered["attack:longsword"] == ([], [guard])
    assert offered["attack:unarmed-strike"] == ([], [guard])
    assert offered["attack:longbow"] == ([guard], []), "the longbow reaches already: nothing to approach"


def test_each_attack_states_its_outcomes_against_each_target_before_the_roll(field: dict[str, Any]) -> None:
    """Zephyrex RPG, 2026-12-13 (the operator: "the possible outcomes of every dice roll in the
    details"): against the Guard (AC 16 from its block), the longsword it must approach and the
    longbow that reaches, each with its total, its d20, its damage and the pack's natural 20 and 1."""
    guard = field["guard"]["id"]
    _place(field, "token", 0)
    _place(field, "holt", 700)
    said = {one["id"]: one["outcomes"] for one in _options(field)["actions"]}
    assert said["attack:longsword"] == {
        guard: {
            "target_ac": 16,
            "hit_at": "AC 16: a total of 16 or more hits (+5 to hit: a d20 of 11 or more)",
            "on_hit": "1d8+3 slashing damage",
            "on_crit": "A natural 20 hits whatever the total, and the damage dice roll 2 times: 2d8+3 slashing damage",
            "on_fumble": "A natural 1 misses whatever the total",
            "on_miss": "No damage",
            "save_dc": None,
        }
    }
    assert said["attack:longbow"][guard]["hit_at"] == "AC 16: a total of 16 or more hits (+4 to hit: a d20 of 12 or more)"
    assert said["attack:longbow"][guard]["on_hit"] == "1d8+2 piercing damage"


def test_approach_moves_up_to_its_speed_and_strikes(field: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    gm, encounter, brann, guard = str(field["gm"].id), field["encounter"], field["brann"]["id"], field["guard"]["id"]
    _place(field, "token", 0)
    _place(field, "holt", 700)
    _brann_acts(field)
    with pytest.raises(HTTPException) as reaction:
        _run(RPGCombatExtension.take_combat_action(gm, encounter, brann, "attack:longsword", target_ids=[guard], use_reaction=True, approach=True))
    assert reaction.value.status_code == 422, "an approach is the combatant's own move, never a reaction"
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 15 if sides == 20 else 1)
    struck = _run(RPGCombatExtension.take_combat_action(gm, encounter, brann, "attack:longsword", target_ids=[guard], approach=True))
    # Six squares (30 feet, the SRD's Speed for a sheet without one) to the square beside the Guard.
    assert struck["moved"] == {"start": [0, 0], "end": [6, 0], "squares": 6, "feet": 30, "dashed": False, "distance_ft": 5, "reached": True}
    assert struck["name"] == "Longsword" and struck["roll"] == 15
    assert (_token(field, "token")["x"], _token(field, "token")["y"]) == (600, 0)
    assert _options(field)["action_available"] is False, "the attack spent the action"


def test_too_far_for_its_speed_it_dashes_toward_the_target(field: dict[str, Any]) -> None:
    gm, encounter, brann, guard = str(field["gm"].id), field["encounter"], field["brann"]["id"], field["guard"]["id"]
    _place(field, "token", 0)
    _place(field, "holt", 2500)
    _brann_acts(field)
    assert _approach(field)["attack:longsword"] == [guard]
    dashed = _run(RPGCombatExtension.take_combat_action(gm, encounter, brann, "attack:longsword", target_ids=[guard], approach=True))
    # Twice its Speed (the Dash): twelve squares, still out of reach, so no attack.
    assert dashed["name"] == "Dash" and dashed["hit"] is False and dashed["damage"] == 0
    assert dashed["moved"] == {"start": [0, 0], "end": [12, 0], "squares": 12, "feet": 60, "dashed": True, "distance_ft": 65, "reached": False}
    assert _token(field, "token")["x"] == 1200
    assert _options(field)["action_available"] is False, "the Dash took the action"
    with pytest.raises(HTTPException) as again:
        _run(RPGCombatExtension.take_combat_action(gm, encounter, brann, "attack:longsword", target_ids=[guard], approach=True))
    assert again.value.status_code == 422
