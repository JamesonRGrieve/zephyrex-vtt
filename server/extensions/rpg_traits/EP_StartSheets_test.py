# SPDX-License-Identifier: AGPL-3.0-or-later
"""A playthrough's characters keep their sheets (the operator: pregens' sheets "should all be done
already at start"): the wiki's start runs rpg_traits' AFTER_INSTANTIATE callback, which copies the
scenario's own traits and each copied person's person_traits; rpg_dice's copies which stat block an
NPC's sheet was built from."""

import asyncio
import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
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


def _start(server: TestClient, user: Any, scenario_id: str) -> str:
    start = server.post(f"/v1/campaign/{scenario_id}/instantiate", json={"instantiate": {}}, headers=_headers(user)).json()["start"]
    deadline = time.monotonic() + 60
    while start["state"] == "running":
        assert time.monotonic() < deadline, start
        time.sleep(0.5)
        start = server.get(f"/v1/campaign_start/{start['id']}", headers=_headers(user)).json()["campaign_start"]
    assert start["state"] == "done", start.get("error") or start
    return str(start["campaign_id"])


def test_a_started_playthroughs_npcs_keep_their_stat_blocks(server: TestClient) -> None:
    """The Masquerade Job, 2026-12-22: a started story's armour had no block, so no Slam and no
    immunities. Its inspiration isn't carried over."""
    from zephyrex.extensions.rpg_builder.EXT_RPGBuilder import RPGBuilderExtension
    from zephyrex.extensions.rpg_dice.BLL_RPGDice import DiceManager
    from zephyrex.extensions.rpg_systems.Packs import load_pack

    author = create_user(server)
    systems = {one["slug"]: one for one in asyncio.run(RPGSystemsExtension.game_systems(str(author.id)))}
    scenario = _create(server, author, "campaign", name="Masquerade", user_id=author.id, is_scenario=True, game_system_id=systems["srd-5e"]["id"])
    steward = _create(server, author, "person", name="The Iron Steward", kind="npc", campaign_id=scenario["id"])
    asyncio.run(RPGBuilderExtension.npc_sheet(str(author.id), steward["id"], "guardian", option_id="Animated Armor"))
    dice = DiceManager.trusted(server.app.state.model_registry)  # type: ignore[attr-defined]
    dice._write_state(steward["id"], inspiration=1)

    playthrough = _start(server, author, scenario["id"])
    copies = server.get("/v1/person", params={"campaign_id": playthrough}, headers=_headers(author)).json()["persons"]
    copy = next(one for one in copies if one["name"] == "The Iron Steward")
    block = dice.stat_block_of(copy["id"], load_pack("srd-5e") or {})
    assert copy["id"] != steward["id"] and block is not None and block["slug"] == "animated-armor"
    assert not dice._state_row(copy["id"]).inspiration


def test_a_started_playthroughs_characters_keep_their_sheets(server: TestClient) -> None:
    author = create_user(server)
    systems = {one["slug"]: one for one in asyncio.run(RPGSystemsExtension.game_systems(str(author.id)))}
    dnd = systems["srd-5e"]["id"]
    scenario = _create(server, author, "campaign", name="Tavern", user_id=author.id, is_scenario=True, game_system_id=dnd)
    brann = _create(server, author, "person", name="Brann", kind="pc", campaign_id=scenario["id"])
    strength = server.get("/v1/trait", params={"slug": "strength", "game_system_id": dnd}, headers=_headers(author)).json()["traits"][0]
    _create(server, author, "person_trait", person_id=brann["id"], trait_id=strength["id"], value=16)
    oath = _create(server, author, "trait", name="Tavern Oath", kind="feat", campaign_id=scenario["id"])
    _create(server, author, "person_trait", person_id=brann["id"], trait_id=oath["id"])

    playthrough = _start(server, author, scenario["id"])
    copies = server.get("/v1/person", params={"campaign_id": playthrough}, headers=_headers(author)).json()["persons"]
    copy = next(one for one in copies if one["name"] == "Brann")
    sheet = server.get("/v1/person_trait", params={"person_id": copy["id"]}, headers=_headers(author)).json()["person_traits"]
    by_trait = {row["trait_id"]: row for row in sheet}
    assert by_trait[strength["id"]]["value"] == 16, "the system trait, shared"
    copied_oath = [row for row in sheet if row["trait_id"] not in (strength["id"], oath["id"])]
    assert len(copied_oath) == 1, sheet
    trait = server.get(f"/v1/trait/{copied_oath[0]['trait_id']}", headers=_headers(author)).json()["trait"]
    assert (trait["name"], trait["campaign_id"]) == ("Tavern Oath", playthrough), "the scenario's trait, copied"
