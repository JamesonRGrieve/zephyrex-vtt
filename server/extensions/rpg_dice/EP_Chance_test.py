# SPDX-License-Identifier: AGPL-3.0-or-later
"""A luck roll (the operator, 2026-12-03): when the decision says an unmodelled item might be there,
the VTT rolls a d100 at the chance it gave. A success is at or under the chance; a chance outside 1
to 99 is refused; the GM rolls for anyone in the campaign, a player only for their own character."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from zephyrex.extensions.rpg_dice import BLL_RPGDice
from zephyrex.extensions.rpg_dice.EXT_RPGDice import RPGDiceExtension
from zephyrex.testing.factories import create_user

from vtt_app import create


@pytest.fixture(scope="module")
def server() -> Iterator[TestClient]:
    with TestClient(create()) as client:
        yield client


def _create(server: TestClient, user: Any, resource: str, **fields: Any) -> dict[str, Any]:
    response = server.post(f"/v1/{resource}", json={resource: fields}, headers={"Authorization": f"Bearer {user.jwt}"})
    assert response.status_code == 201, response.text
    created: dict[str, Any] = response.json()[resource]
    return created


@pytest.fixture(scope="module")
def world(server: TestClient) -> dict[str, Any]:
    gm, player, stranger = create_user(server), create_user(server), create_user(server)
    tavern = _create(server, gm, "campaign", name="The Split Antler", user_id=gm.id)
    other = _create(server, gm, "campaign", name="Elsewhere", user_id=gm.id)
    fennick = _create(server, gm, "person", name="Fennick Quill", kind="pc", user_id=player.id, campaign_id=tavern["id"])
    barkeep = _create(server, gm, "person", name="Barkeep", kind="npc", campaign_id=tavern["id"])
    away = _create(server, gm, "person", name="Away", kind="npc", campaign_id=other["id"])
    return {"gm": gm, "player": player, "stranger": stranger, "tavern": tavern, "fennick": fennick, "barkeep": barkeep, "away": away}


def _roll(user: Any, campaign: dict[str, Any], chance: Any, label: str = "coins on the table", person: Any = None) -> dict[str, Any]:
    return asyncio.run(
        RPGDiceExtension.roll_chance(str(user.id), campaign["id"], chance, label, None if person is None else person["id"])
    )


def test_a_luck_roll_succeeds_at_or_under_the_chance_and_reads_as_a_line(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    sides: list[int] = []
    monkeypatch.setattr(BLL_RPGDice, "live_draw", lambda n: sides.append(n) or 42)
    out = _roll(world["gm"], world["tavern"], 25, person=world["fennick"])
    assert sides == [100], "one d100"
    assert out == {
        "roll": 42,
        "chance": 25,
        "success": False,
        "text": "Fennick Quill: luck (coins on the table), 25%. Rolled 42: no luck.",
    }
    monkeypatch.setattr(BLL_RPGDice, "live_draw", lambda n: 25)
    assert _roll(world["gm"], world["tavern"], 25, person=world["fennick"])["success"] is True, "at the chance is luck"
    monkeypatch.setattr(BLL_RPGDice, "live_draw", lambda n: 26)
    assert _roll(world["gm"], world["tavern"], 25, person=world["fennick"])["success"] is False
    monkeypatch.setattr(BLL_RPGDice, "live_draw", lambda n: 7)
    assert _roll(world["gm"], world["tavern"], 10)["text"] == "Luck (coins on the table), 10%. Rolled 7: luck."


def test_a_chance_outside_1_to_99_is_refused(world: dict[str, Any]) -> None:
    for chance in (0, 100, -5, 50.5, True):
        with pytest.raises(HTTPException) as refused:
            _roll(world["gm"], world["tavern"], chance)
        assert refused.value.status_code == 422, chance


def test_a_player_rolls_only_their_own_characters_luck(world: dict[str, Any]) -> None:
    assert 1 <= _roll(world["player"], world["tavern"], 50, person=world["fennick"])["roll"] <= 100
    for user, person in (
        (world["player"], world["barkeep"]),
        (world["player"], None),
        (world["stranger"], world["fennick"]),
        (world["stranger"], None),
        (world["gm"], world["away"]),
    ):
        with pytest.raises(HTTPException) as hidden:
            _roll(user, world["tavern"], 50, person=person)
        assert hidden.value.status_code == 404
