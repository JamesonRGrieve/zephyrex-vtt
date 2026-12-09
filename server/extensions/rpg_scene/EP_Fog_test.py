# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fog memory (#202, the operator's ruling 2026-12-09: "A: ScenePerceived table"): a player's view
carries every cell their character has seen on the scene, kept on the server as they move; the GM
resets it (one character's or everyone's), and importing the scene's walls wipes it."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
import zephyrex.extensions.rpg_scene.Fog as Fog
from zephyrex.extensions.rpg_scene.BLL_RPGScene import ScenePerceivedManager
from zephyrex.extensions.rpg_scene.EXT_RPGScene import RPGSceneExtension
from zephyrex.testing.factories import create_user

from vtt_app import create

# A 5 by 3 grid of 100 px cells, split by a wall down x = 200: from column 0 a token sees columns 0
# and 1 (every row), and nothing past the wall.
WALL = [[200, 0], [200, 300]]
MAP = {
    "format": 0.3,
    "resolution": {"map_origin": {"x": 0, "y": 0}, "map_size": {"x": 5, "y": 3}, "pixels_per_grid": 100},
    "line_of_sight": [[{"x": 2, "y": 0}, {"x": 2, "y": 3}]],
    "objects_line_of_sight": [],
    "portals": [],
    "lights": [],
    "image": "",
}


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
    view: dict[str, Any] = response.json()["view"]
    return view


def _remembered(view: dict[str, Any]) -> set[tuple[int, int]]:
    import base64

    memory = view["explored"]
    return Fog.cells_of(base64.b64decode(memory["cells"]), memory["columns"], memory["rows"])


def _columns(*columns: int) -> set[tuple[int, int]]:
    return {(column, row) for column in columns for row in range(3)}


def _move(server: TestClient, gm: Any, token_id: str, x: float) -> None:
    current = server.get(f"/v1/scene_token/{token_id}", headers=_headers(gm))
    out = server.put(
        f"/v1/scene_token/{token_id}",
        json={"scene_token": {"x": x}},
        headers={**_headers(gm), "If-Match": current.headers["ETag"]},
    )
    assert out.status_code == 200, out.text


@pytest.fixture(scope="module")
def hall(server: TestClient) -> dict[str, Any]:
    gm, player, other = create_user(server), create_user(server), create_user(server)
    campaign = _create(server, gm, "campaign", name="The Long Hall", user_id=gm.id)
    hero = _create(server, gm, "person", name="Ada", campaign_id=campaign["id"], user_id=player.id, kind="pc")
    friend = _create(server, gm, "person", name="Bo", campaign_id=campaign["id"], user_id=other.id, kind="pc")
    scene = _create(server, gm, "scene", name="Hall", campaign_id=campaign["id"], width=500, height=300, grid_size=100)
    _create(server, gm, "scene_wall", scene_id=scene["id"], points=WALL)
    ada = _create(server, gm, "scene_token", name="Ada", scene_id=scene["id"], person_id=hero["id"])
    _create(server, gm, "scene_token", name="Bo", scene_id=scene["id"], person_id=friend["id"], y=200)
    return {"gm": gm, "player": player, "other": other, "scene": scene, "ada": ada, "hero": hero, "friend": friend}


def test_a_players_view_remembers_what_their_character_has_seen(server: TestClient, hall: dict[str, Any]) -> None:
    gm, player, scene = hall["gm"], hall["player"], hall["scene"]
    first = _view(server, player, scene["id"])
    assert first["explored"]["columns"] == 5 and first["explored"]["rows"] == 3
    assert _remembered(first) == _columns(0, 1), "the wall hides columns 2 to 4"

    _move(server, gm, hall["ada"]["id"], 300)
    moved = _view(server, player, scene["id"])
    assert _remembered(moved) == _columns(0, 1, 2, 3, 4), "what was seen before stays, past the wall is added"
    assert _remembered({"explored": {**moved["explored"], "cells": moved["explored"]["visible"]}}) == _columns(2, 3, 4), (
        "only what Ada sees now is visible: the rest is drawn dimmed"
    )
    assert _view(server, gm, scene["id"])["explored"] is None, "the GM's whole view has no fog"


def test_each_character_has_their_own_memory(server: TestClient, hall: dict[str, Any]) -> None:
    other, scene = hall["other"], hall["scene"]
    assert _remembered(_view(server, other, scene["id"])) == _columns(0, 1), "Bo has only been west of the wall"


def test_the_gm_resets_fog_memory(server: TestClient, hall: dict[str, Any]) -> None:
    gm, player, scene = hall["gm"], hall["player"], hall["scene"]
    _view(server, player, scene["id"])
    refused = server.post(
        f"/v1/scene/{scene['id']}/reset_fog", json={"reset_fog": {"person_id": hall["hero"]["id"]}}, headers=_headers(player)
    )
    assert refused.status_code == 404, "a player can't reset it"
    reset = server.post(
        f"/v1/scene/{scene['id']}/reset_fog", json={"reset_fog": {"person_id": hall["hero"]["id"]}}, headers=_headers(gm)
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["removed"] == 1
    assert _remembered(_view(server, player, scene["id"])) == _columns(2, 3, 4), "only what Ada sees now (east of the wall)"
    everyone = asyncio.run(RPGSceneExtension.reset_fog(str(gm.id), scene["id"]))
    assert everyone == {"scene_id": scene["id"], "removed": 2}, "Ada's and Bo's"


def test_importing_the_walls_wipes_fog_memory(server: TestClient, hall: dict[str, Any]) -> None:
    gm, player, other, scene = hall["gm"], hall["player"], hall["other"], hall["scene"]
    _view(server, player, scene["id"])
    _view(server, other, scene["id"])
    registry = server.app.state.model_registry  # type: ignore[attr-defined]
    assert len(list(ScenePerceivedManager.trusted(registry).list(scene_id=scene["id"]))) == 2
    imported = server.post(f"/v1/scene/{scene['id']}/import_uvtt", json={"import_uvtt": {"uvtt": MAP}}, headers=_headers(gm))
    assert imported.status_code == 200, imported.text
    assert list(ScenePerceivedManager.trusted(registry).list(scene_id=scene["id"])) == [], "new walls, a new map"


def test_the_memory_rows_have_no_routes(server: TestClient, hall: dict[str, Any]) -> None:
    """Only the server reads and writes them: a player can't read or uncover their own fog."""
    player, scene = hall["player"], hall["scene"]
    _view(server, player, scene["id"])
    assert server.get("/v1/scene_perceived", params={"scene_id": scene["id"]}, headers=_headers(player)).status_code == 404
    made = server.post("/v1/scene_perceived", json={"scene_perceived": {"scene_id": scene["id"]}}, headers=_headers(player))
    assert made.status_code in (404, 405), made.text
