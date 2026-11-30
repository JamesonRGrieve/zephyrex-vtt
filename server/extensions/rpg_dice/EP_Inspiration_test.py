# SPDX-License-Identifier: AGPL-3.0-or-later
"""Inspiration under the pack's rule (the operator, 2026-11-30: "a mechanic for inspiration for
excellent in-canon rp"; srd-5e: the SRD 5.2's Heroic Inspiration). The GM grants it to a player
character, once (a grant while held gives nothing more); the sheet and test_options show it; the
character's player spends it on their latest test, rerolling one die, and the new roll stands; only
the latest test, once; a pack without it grants nothing; the dice state isn't open over REST."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from zephyrex.extensions.rpg_dice import BLL_RPGDice
from zephyrex.extensions.rpg_dice.EXT_RPGDice import RPGDiceExtension
from zephyrex.extensions.rpg_systems.EXT_RPGSystems import RPGSystemsExtension
from zephyrex.testing.factories import create_user

from test_support import percentile_system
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
    return str(response.json()["traits"][0]["id"])


@pytest.fixture(scope="module")
def world(server: TestClient) -> dict[str, Any]:
    gm, player = create_user(server), create_user(server)
    systems = {one["slug"]: one for one in asyncio.run(RPGSystemsExtension.game_systems(str(gm.id)))}
    dnd, percentile = systems["srd-5e"], percentile_system(server, gm)
    campaign = _create(server, gm, "campaign", name="Split Antler", user_id=gm.id, game_system_id=dnd["id"])
    fighter = _create(server, gm, "person", name="Brann", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    _create(server, gm, "person_trait", person_id=fighter["id"], trait_id=_template(server, gm, dnd["id"], "strength"), value=16)
    villager = _create(server, gm, "person", name="Villager", kind="npc", campaign_id=campaign["id"])
    gothic = _create(server, gm, "campaign", name="Farport", user_id=gm.id, game_system_id=percentile["id"])
    acolyte = _create(server, gm, "person", name="Rhia", kind="pc", user_id=player.id, campaign_id=gothic["id"])
    return {"gm": gm, "player": player, "fighter": fighter, "villager": villager, "acolyte": acolyte}


def _run(call: Any) -> Any:
    return asyncio.run(call)


def test_the_gm_grants_heroic_inspiration_once_and_the_sheet_shows_it(server: TestClient, world: dict[str, Any]) -> None:
    gm, player, fighter = str(world["gm"].id), str(world["player"].id), world["fighter"]["id"]
    with pytest.raises(HTTPException) as refused:
        _run(RPGDiceExtension.grant_inspiration(player, fighter, "a fine speech"))
    assert refused.value.status_code == 404, "only the GM grants it"
    with pytest.raises(HTTPException) as npc:
        _run(RPGDiceExtension.grant_inspiration(gm, world["villager"]["id"], "a fine speech"))
    assert npc.value.status_code == 422, "a player character's alone"

    given = _run(RPGDiceExtension.grant_inspiration(gm, fighter, "swore the oath in the old tongue"))
    assert (given["pack_has_it"], given["granted"], given["already"]) == (True, True, False)
    assert given["inspiration"]["name"] == "Heroic Inspiration" and given["inspiration"]["held"] == 1
    assert given["inspiration"]["reason"] == "swore the oath in the old tongue"
    again = _run(RPGDiceExtension.grant_inspiration(gm, fighter, "and again"))
    assert (again["granted"], again["already"], again["inspiration"]["held"]) == (False, True, 1), "at most one"

    sheet = _run(RPGDiceExtension.character_sheet(player, fighter))
    assert sheet["inspiration"]["held"] == 1 and sheet["inspiration"]["can_spend"] is False, "no test to reroll yet"
    options = _run(RPGDiceExtension.test_options(player, fighter))
    assert options["inspiration"]["held"] == 1

    state = server.get("/v1/dice_state", headers=_headers(world["player"]))
    assert state.status_code != 200, "the dice state isn't open over REST"


def test_spending_rerolls_a_die_of_the_latest_test_and_the_new_roll_stands(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gm, player, fighter = str(world["gm"].id), str(world["player"].id), world["fighter"]["id"]
    _run(RPGDiceExtension.grant_inspiration(gm, fighter, "a fine speech"))
    monkeypatch.setattr(BLL_RPGDice, "live_draw", lambda sides: 4)
    first = _run(RPGDiceExtension.test(player, fighter, "strength", difficulty="hard"))
    second = _run(RPGDiceExtension.test(player, fighter, "strength", difficulty="hard"))
    assert second["test_id"] and second["inspiration"]["can_spend"] is True and second["success"] is False
    with pytest.raises(HTTPException) as stale:
        _run(RPGDiceExtension.spend_inspiration(player, fighter, first["test_id"]))
    assert stale.value.status_code == 422, "only the latest test"

    monkeypatch.setattr(BLL_RPGDice, "live_draw", lambda sides: 18)
    spent = _run(RPGDiceExtension.spend_inspiration(player, fighter, second["test_id"]))
    assert spent["rerolled"]["die"] == 0 and (spent["rerolled"]["was"], spent["rerolled"]["now"]) == (4, 18)
    assert (spent["roll"], spent["total"], spent["success"]) == (18, 21, True), "the new roll stands, +3 Strength against DC 20"
    assert spent["inspiration"]["held"] == 0
    with pytest.raises(HTTPException) as none_left:
        _run(RPGDiceExtension.spend_inspiration(player, fighter, second["test_id"]))
    assert none_left.value.status_code == 422


def test_with_advantage_the_named_die_is_rerolled_and_the_higher_kept(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    gm, player, fighter = str(world["gm"].id), str(world["player"].id), world["fighter"]["id"]
    _run(RPGDiceExtension.grant_inspiration(gm, fighter, "a fine speech"))
    monkeypatch.setattr(BLL_RPGDice, "live_draw", lambda sides: 3)
    rolled = _run(RPGDiceExtension.test(player, fighter, "strength", advantage="advantage"))
    assert rolled["rolls"] == [3, 3]
    monkeypatch.setattr(BLL_RPGDice, "live_draw", lambda sides: 19)
    with pytest.raises(HTTPException) as out_of_range:
        _run(RPGDiceExtension.spend_inspiration(player, fighter, rolled["test_id"], die=2))
    assert out_of_range.value.status_code == 422
    spent = _run(RPGDiceExtension.spend_inspiration(player, fighter, rolled["test_id"], die=1))
    assert spent["rolls"] == [3, 19] and spent["roll"] == 19 and spent["advantage"] == "advantage"


def test_a_pack_without_inspiration_grants_nothing(world: dict[str, Any]) -> None:
    gm, player, acolyte = str(world["gm"].id), str(world["player"].id), world["acolyte"]["id"]
    given = _run(RPGDiceExtension.grant_inspiration(gm, acolyte, "a fine speech"))
    assert (given["pack_has_it"], given["granted"], given["inspiration"]) == (False, False, None)
    options = _run(RPGDiceExtension.test_options(player, acolyte))
    assert options["inspiration"] is None
