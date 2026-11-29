# SPDX-License-Identifier: AGPL-3.0-or-later
"""Generated location loot (the operator, 2026-11-29, a homebrew table over the SRD's own): each of a
campaign's places is rolled once; what it rolls lies there as the wiki's item instances (a trinket
as the campaign's own item, a trade good as the canon one, coins as a currency stack); a magic item
the wiki lacks is a gap; a worn slot has none; a second run rolls nothing; a dry run places nothing;
only the GM rolls."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from zephyrex.extensions.AbstractExtensionProvider import loaded_ability
from zephyrex.extensions.rpg_dice.BLL_RPGDice import CampaignManager, DiceManager
from zephyrex.extensions.rpg_dice.EXT_RPGDice import RPGDiceExtension
from zephyrex.extensions.rpg_dice.Loot import LocationLoot
from zephyrex.extensions.rpg_systems.EXT_RPGSystems import RPGSystemsExtension
from zephyrex.lib.Environment import env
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


def _lying(registry: Any, location_id: str) -> dict[str, int]:
    found = loaded_ability(registry, "rpg_core", "items_at")(registry, str(env("SYSTEM_ID")), location_id=location_id)
    found = asyncio.run(found) if hasattr(found, "__await__") else found
    return {one["name"]: one["quantity"] for one in found["items"]}


def test_each_place_rolls_once_and_its_loot_lies_there(server: TestClient) -> None:
    gm, player = create_user(server), create_user(server)
    systems = {one["slug"]: one for one in asyncio.run(RPGSystemsExtension.game_systems(str(gm.id)))}
    campaign = _create(server, gm, "campaign", name="Goblin Ambush", user_id=gm.id, game_system_id=systems["srd-5e"]["id"], starting_level=1)
    tavern = _create(server, gm, "location", name="The Tavern", kind="building", campaign_id=campaign["id"])
    cellar = _create(server, gm, "location", name="The Cellar", kind="room", campaign_id=campaign["id"])
    _create(server, gm, "location", name="Pip's hand", kind="equipment_slot", campaign_id=campaign["id"])
    _create(server, gm, "item", name="Canvas", campaign_id=campaign["id"])
    authored = _create(server, gm, "item", name="Silver key", campaign_id=campaign["id"])
    _create(server, gm, "item_instance", item_id=authored["id"], location_id=cellar["id"])

    registry = server.app.state.model_registry  # type: ignore[attr-defined]
    dice = DiceManager(requester_id=env("ROOT_ID"), model_registry=registry)
    row = CampaignManager(requester_id=env("ROOT_ID"), model_registry=registry).get(id=campaign["id"])
    pack = dice._pack_for(row)
    # Every die shows 1: each chance comes up, and each table gives its first row.
    first_common = pack["location_loot"]["magic_items"]["by_rarity"]["common"][0]
    first_trinket = pack["location_loot"]["trinkets"]["table"][0]["text"]
    got = LocationLoot(registry, str(gm.id), row, pack, lambda sides: 1).roll_all(dry_run=False)
    assert got["homebrew"].startswith("Homebrew") and got["already_rolled"] == 0
    assert [one["name"] for one in got["rolled"]] == ["The Cellar", "The Tavern"], "the worn slot has none"
    tavern_roll = next(one for one in got["rolled"] if one["name"] == "The Tavern")
    assert f"No item called {first_common!r} in the wiki: not placed" in tavern_roll["gaps"]
    assert _lying(registry, tavern["id"]) == {first_trinket: 1, "Canvas": 1, "Gold Piece": 10}, "1d6 (1) × 10 × level 1 gp"
    assert _lying(registry, cellar["id"])["Silver key"] == 1, "authored loot left as it is"

    again = asyncio.run(RPGDiceExtension.roll_location_loot(str(gm.id), campaign["id"]))
    assert (again["rolled"], again["already_rolled"]) == ([], 2), "once a playthrough"
    with pytest.raises(HTTPException) as refused:
        asyncio.run(RPGDiceExtension.roll_location_loot(str(player.id), campaign["id"]))
    assert refused.value.status_code == 404

    # A dry run on a fresh campaign reports, and places nothing.
    fresh = _create(server, gm, "campaign", name="The Ford", user_id=gm.id, game_system_id=systems["srd-5e"]["id"])
    ford = _create(server, gm, "location", name="The Ford", kind="region", campaign_id=fresh["id"])
    dry = asyncio.run(RPGDiceExtension.roll_location_loot(str(gm.id), fresh["id"], dry_run=True))
    assert dry["dry_run"] and [one["name"] for one in dry["rolled"]] == ["The Ford"] and dry["rolled"][0]["items"]
    assert _lying(registry, ford["id"]) == {}
    assert asyncio.run(RPGDiceExtension.roll_location_loot(str(gm.id), fresh["id"]))["already_rolled"] == 0, "a dry run records nothing"
