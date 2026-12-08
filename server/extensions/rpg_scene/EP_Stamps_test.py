# SPDX-License-Identifier: AGPL-3.0-or-later
"""A map's stamps, live (the operator, 2026-12-03: "We need depth so that stamps can mutate based on
game state changes"; never flattened into the map's picture). set_stamps puts a floor's stamps on
its scene as tiles, matched by their features id; the view sends them in depth order with their art
for their state now; set_stamp changes one in play (a state, hidden, moved). Tableware lying at the
place is set out on the tables and counters as stamps ("Items should be rendered on tables as stamps
where sensible"); an overturned or hidden table holds nothing."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from zephyrex.extensions.rpg_scene.EXT_RPGScene import RPGSceneExtension
from zephyrex.extensions.rpg_scene.Stamps import DEFAULT_PACKS
from zephyrex.testing.factories import create_user

from vtt_app import create

PACK = "zephyr-cartography-assets"
BASE = DEFAULT_PACKS[PACK]
TABLE = "ai/stamps/interior/round_tavern_table_four_different_sizes_01.webp"
OVERTURNED = "ai/stamps/interior/round_tavern_table_overturned_01.webp"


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


def _view(server: TestClient, user: Any, scene_id: str) -> dict[str, Any]:
    response = server.post(f"/v1/scene/{scene_id}/view", json={"view": {}}, headers=_headers(user))
    assert response.status_code == 200, response.text
    found: dict[str, Any] = response.json()["view"]
    return found


def _stamps(table_x: float = 400) -> list[dict[str, Any]]:
    return [
        {"id": "inn:ground:2", "name": "Tavern Counter Segment", "pack": PACK, "path": "ai/stamps/interior/tavern_counter_segment_dark_oak_brass_01.webp",
         "x": 800, "y": 400, "width": 200, "height": 100, "sort": 2},
        {"id": "inn:ground:0", "name": "Round Tavern Table", "pack": PACK, "path": TABLE, "x": table_x, "y": 400, "width": 100, "height": 100,
         "rotation": 30, "sort": 1, "states": {"overturned": {"pack": PACK, "path": OVERTURNED}, "burnt": None}},
        {"id": "inn:ground:1", "name": "Round Stool (Central View)", "pack": PACK, "path": "ai/stamps/interior/round_stool_central_view_low_round_stool_01.webp",
         "x": 300, "y": 300, "width": 50, "height": 50, "sort": 0},
    ]


def _inside(place: list[float], box: tuple[float, float, float, float]) -> bool:
    left, top, width, height = box
    return left <= place[0] <= left + width and top <= place[1] <= top + height


def test_a_maps_stamps_are_live_and_tableware_is_set_out_on_its_tables(server: TestClient) -> None:
    gm, player = create_user(server), create_user(server)
    campaign = _create(server, gm, "campaign", name="The Tavern Start", user_id=gm.id)
    inn = _create(server, gm, "location", name="The Leaning Lantern", kind="building", campaign_id=campaign["id"])
    scene = _create(server, gm, "scene", name="The Leaning Lantern", campaign_id=campaign["id"], location_id=inn["id"], width=2000, height=1500)
    fennick = _create(server, gm, "person", name="Fennick", kind="pc", user_id=player.id, campaign_id=campaign["id"], location_id=inn["id"])
    _create(server, gm, "scene_token", name="Fennick", scene_id=scene["id"], person_id=fennick["id"], x=100, y=100)
    tankard = _create(server, gm, "item", name="Tankard", campaign_id=campaign["id"])
    broom = _create(server, gm, "item", name="Broom", campaign_id=campaign["id"])
    _create(server, gm, "item_instance", item_id=tankard["id"], location_id=inn["id"], quantity=24)
    _create(server, gm, "item_instance", item_id=broom["id"], location_id=inn["id"])

    def stamp(user: Any, **change: Any) -> dict[str, Any]:
        return asyncio.run(RPGSceneExtension.set_stamp(str(user.id), scene["id"], "Round Tavern Table", **change))

    made = asyncio.run(RPGSceneExtension.set_stamps(str(gm.id), scene["id"], _stamps()))
    assert (made["made"], made["updated"], made["removed"]) == (3, 0, 0)

    view = _view(server, gm, scene["id"])
    assert [one["name"] for one in view["tiles"]] == ["Round Stool (Central View)", "Round Tavern Table", "Tavern Counter Segment"], "depth order"
    table = view["tiles"][1]
    assert table["url"] == BASE + TABLE and table["rotation"] == 30 and table["key"] == "inn:ground:0"
    assert [one["surface"] for one in view["tiles"]] == [False, True, True], "tables and counters hold things; a stool doesn't"
    assert {one["name"] for one in _view(server, player, scene["id"])["tiles"]} == {"Round Stool (Central View)", "Round Tavern Table", "Tavern Counter Segment"}

    items = {one["name"]: one for one in view["items"]}
    assert len(items["Tankard"]["places"]) == 2, "one per table, round the room"
    assert all(_inside(place, (400, 400, 100, 100)) or _inside(place, (800, 400, 200, 100)) for place in items["Tankard"]["places"])
    assert "drinkware_tankards" in (items["Tankard"]["stamp_url"] or "")
    assert items["Broom"]["places"] == [], "a broom isn't set on a table: it lies in the pile"

    # Play overturns the table: its art changes and it holds nothing; the tankards go to the counter.
    assert stamp(gm, state="overturned")["state"] == "overturned"
    view = _view(server, gm, scene["id"])
    overturned = next(one for one in view["tiles"] if one["name"] == "Round Tavern Table")
    assert overturned["url"] == BASE + OVERTURNED and overturned["fallback_url"] == BASE + TABLE, "its placed art, if the state's won't load"
    tankards = next(one for one in view["items"] if one["name"] == "Tankard")
    assert tankards["places"] and all(_inside(place, (800, 400, 200, 100)) for place in tankards["places"])

    # A state whose art is null takes it off the map; "" puts it back as placed.
    stamp(gm, state="burnt")
    assert "Round Tavern Table" not in {one["name"] for one in _view(server, gm, scene["id"])["tiles"]}
    stamp(gm, state="")
    assert next(one for one in _view(server, gm, scene["id"])["tiles"] if one["name"] == "Round Tavern Table")["url"] == BASE + TABLE

    # Hidden: the GM sees it faint, a player not at all.
    stamp(gm, is_hidden=True)
    assert next(one for one in _view(server, gm, scene["id"])["tiles"] if one["name"] == "Round Tavern Table")["is_hidden"] is True
    assert "Round Tavern Table" not in {one["name"] for one in _view(server, player, scene["id"])["tiles"]}

    with pytest.raises(HTTPException) as unknown:
        stamp(gm, state="levitating")
    assert unknown.value.status_code == 422 and unknown.value.detail["states"] == ["burnt", "overturned"]
    with pytest.raises(HTTPException) as refused:
        stamp(player, state="overturned")
    assert refused.value.status_code == 404, "the campaign's GM only"

    # A re-import moves and re-arts in place, keeping game state; a stamp gone from the set goes.
    stamp(gm, is_hidden=False, state="overturned")
    again = asyncio.run(RPGSceneExtension.set_stamps(str(gm.id), scene["id"], _stamps(table_x=500)[:2]))
    assert (again["made"], again["updated"], again["removed"]) == (0, 2, 1)
    moved = next(one for one in _view(server, gm, scene["id"])["tiles"] if one["name"] == "Round Tavern Table")
    assert moved["x"] == 500 and moved["state"] == "overturned"

    with pytest.raises(HTTPException) as climbing:
        asyncio.run(RPGSceneExtension.set_stamps(str(gm.id), scene["id"], [{**_stamps()[0], "path": "../secrets.webp"}]))
    assert climbing.value.status_code == 422


def test_the_gm_lists_a_scenes_stamps_with_their_states_and_changes_one_by_rest(server: TestClient) -> None:
    """Stamp states in the GM's tools (card 256 backlog): POST /scene/{id}/stamps lists every stamp with
    the states its art names, a gone one (its state's art is none) too, which the drawn view leaves
    out; POST /scene/{id}/stamp changes one, as set_stamp does. The campaign's GM only."""
    gm, player = create_user(server), create_user(server)
    campaign = _create(server, gm, "campaign", name="The Tavern Start", user_id=gm.id)
    scene = _create(server, gm, "scene", name="The Leaning Lantern", campaign_id=campaign["id"], width=2000, height=1500)
    asyncio.run(RPGSceneExtension.set_stamps(str(gm.id), scene["id"], _stamps()))

    def listed(user: Any) -> Any:
        return server.post(f"/v1/scene/{scene['id']}/stamps", json={"stamps": {}}, headers=_headers(user))

    def change(user: Any, **fields: Any) -> Any:
        return server.post(f"/v1/scene/{scene['id']}/stamp", json={"stamp": fields}, headers=_headers(user))

    stamps = {one["name"]: one for one in listed(gm).json()["stamps"]}
    table = stamps["Round Tavern Table"]
    assert (table["states"], table["state"], table["gone"], table["is_hidden"]) == (["burnt", "overturned"], None, False, False)
    assert stamps["Round Stool (Central View)"]["states"] == []

    burnt = change(gm, stamp=table["id"], state="burnt")
    assert burnt.status_code == 200 and (burnt.json()["stamp"]["state"], burnt.json()["stamp"]["gone"]) == ("burnt", True)
    assert "Round Tavern Table" not in {one["name"] for one in _view(server, gm, scene["id"])["tiles"]}, "gone from the map"
    assert next(one for one in listed(gm).json()["stamps"] if one["id"] == table["id"])["gone"] is True, "but still in the GM's list"
    back = change(gm, stamp=table["id"], state="", is_hidden=True).json()["stamp"]
    assert (back["state"], back["gone"], back["is_hidden"]) == (None, False, True)

    assert change(gm, stamp=table["id"], state="levitating").status_code == 422
    assert listed(player).status_code == 404 and change(player, stamp=table["id"], state="burnt").status_code == 404, "the campaign's GM only"


def test_a_stamp_the_composer_hides_starts_hidden_and_a_reimport_keeps_the_gms_choice(server: TestClient) -> None:
    """Cartography's hidden-tile key (zephyr-cartography d1d40f1, a placed stamp's tileHidden: a secret
    cellar's way down, a trap): a new stamp so marked starts hidden from players; once the GM shows it,
    a re-import of the same features leaves it shown (its game state is kept)."""
    gm = create_user(server)
    campaign = _create(server, gm, "campaign", name="The Cellar Below", user_id=gm.id)
    scene = _create(server, gm, "scene", name="The Leaning Lantern", campaign_id=campaign["id"], width=2000, height=1500)
    stamps = _stamps()
    stamps[2]["tileHidden"] = True
    asyncio.run(RPGSceneExtension.set_stamps(str(gm.id), scene["id"], stamps))

    def listed() -> dict[str, Any]:
        response = server.post(f"/v1/scene/{scene['id']}/stamps", json={"stamps": {}}, headers=_headers(gm))
        assert response.status_code == 200, response.text
        return {one["name"]: one for one in response.json()["stamps"]}

    found = listed()
    assert found["Round Stool (Central View)"]["is_hidden"] is True
    assert (found["Round Tavern Table"]["is_hidden"], found["Tavern Counter Segment"]["is_hidden"]) == (False, False)
    drawn = {one["name"]: one for one in _view(server, gm, scene["id"])["tiles"]}
    assert drawn["Round Stool (Central View)"]["is_hidden"] is True, "the GM sees it, marked hidden"

    shown = server.post(
        f"/v1/scene/{scene['id']}/stamp",
        json={"stamp": {"stamp": found["Round Stool (Central View)"]["id"], "is_hidden": False}},
        headers=_headers(gm),
    )
    assert shown.status_code == 200, shown.text
    asyncio.run(RPGSceneExtension.set_stamps(str(gm.id), scene["id"], stamps))
    assert listed()["Round Stool (Central View)"]["is_hidden"] is False, "a re-import keeps the GM's choice"
