# SPDX-License-Identifier: AGPL-3.0-or-later
"""The `test` ability under the fifth-edition SRD pack (srd-5e, generated from the SRD 5.2), against a real
server: an ability or skill check is d20 + ability modifier against the difficulty's DC; a character
with no sheet still gets the system's own test, at the human-average score (a plain d20), flagged;
a pack that states no such average refuses a sheetless test rather than invent one;
initiative is a Dexterity check; and roll_to_table posts the check as the seat's line."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from zephyrex.extensions.rpg_dice.EXT_RPGDice import RPGDiceExtension
from zephyrex.extensions.rpg_systems.EXT_RPGSystems import RPGSystemsExtension
from zephyrex.extensions.rpg_table.EXT_RPGTable import RPGTableExtension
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
    found = response.json()["traits"]
    assert len(found) == 1, found
    return str(found[0]["id"])


@pytest.fixture(scope="module")
def world(server: TestClient) -> dict[str, Any]:
    """A 5e campaign with a fighter (STR 16, proficient in Athletics) and a villager with no sheet,
    and a percentile campaign with a sheetless character."""
    gm, player = create_user(server), create_user(server)
    systems = {one["slug"]: one for one in asyncio.run(RPGSystemsExtension.game_systems(str(gm.id)))}
    dnd, percentile = systems["srd-5e"], percentile_system(server, gm)
    campaign = _create(server, gm, "campaign", name="Split Antler", user_id=gm.id, game_system_id=dnd["id"])
    fighter = _create(server, gm, "person", name="Brann", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    _create(server, gm, "person_trait", person_id=fighter["id"], trait_id=_template(server, gm, dnd["id"], "strength"), value=16)
    _create(server, gm, "person_trait", person_id=fighter["id"], trait_id=_template(server, gm, dnd["id"], "athletics"), rank=1)
    villager = _create(server, gm, "person", name="Villager", kind="npc", campaign_id=campaign["id"])
    gothic = _create(server, gm, "campaign", name="Farport", user_id=gm.id, game_system_id=percentile["id"])
    acolyte = _create(server, gm, "person", name="Rhia", kind="pc", campaign_id=gothic["id"])
    return {
        "gm": gm, "player": player, "campaign": campaign, "fighter": fighter, "villager": villager, "acolyte": acolyte,
        "registry": server.app.state.model_registry,  # type: ignore[attr-defined]
    }


def _test(user: Any, person: dict[str, Any], name: str, **options: Any) -> dict[str, Any]:
    return asyncio.run(RPGDiceExtension.test(str(user.id), person["id"], name, **options))


def test_the_5e_skills_and_dcs_are_offered(world: dict[str, Any]) -> None:
    options = asyncio.run(RPGDiceExtension.test_options(str(world["gm"].id), world["villager"]["id"]))
    assert options["has_sheet"] is False
    assert {one["slug"] for one in options["characteristics"]} == {
        "strength", "dexterity", "constitution", "intelligence", "wisdom", "charisma"
    }
    assert len(options["skills"]) == 18 and options["default_difficulty"] == "medium"
    assert {one["slug"]: one["dc"] for one in options["difficulties"]}["hard"] == 20


def test_a_check_is_d20_plus_the_ability_modifier_against_the_dc(world: dict[str, Any]) -> None:
    for _ in range(10):
        checked = _test(world["player"], world["fighter"], "strength", difficulty="hard")
        assert (checked["test_kind"], checked["target"], checked["no_sheet"]) == ("d20-over", 20, False)
        assert 1 <= checked["roll"] <= 20 and checked["total"] == checked["roll"] + 3
        assert checked["success"] == (checked["total"] >= 20)
    skill = _test(world["player"], world["fighter"], "athletics")
    assert skill["skill_rank"] == 1 and skill["total"] == skill["roll"] + 3, "no Level on the sheet: no Proficiency Bonus"
    assert {"step": "proficiency", "rank": 1, "value": 0, "rule": "no level on the sheet"} in skill["steps"]


def test_advantage_keeps_the_higher_of_two_d20s_and_disadvantage_the_lower(world: dict[str, Any]) -> None:
    for _ in range(20):
        up = _test(world["player"], world["fighter"], "strength", advantage="advantage")
        assert len(up["rolls"]) == 2 and up["roll"] == max(up["rolls"]) and up["advantage"] == "advantage"
        assert up["total"] == up["roll"] + 3
        down = _test(world["player"], world["fighter"], "strength", advantage="disadvantage")
        assert len(down["rolls"]) == 2 and down["roll"] == min(down["rolls"])
    plain = _test(world["player"], world["fighter"], "strength")
    assert plain["rolls"] == [plain["roll"]] and plain["advantage"] is None


def test_a_pack_without_advantage_refuses_it(world: dict[str, Any]) -> None:
    with pytest.raises(HTTPException) as refused:
        _test(world["gm"], world["acolyte"], "might", advantage="advantage")
    assert refused.value.status_code == 422 and "no advantage" in str(refused.value.detail)


def test_no_sheet_still_gets_the_systems_test_a_plain_d20(world: dict[str, Any]) -> None:
    for _ in range(10):
        plain = _test(world["gm"], world["villager"], "persuasion", difficulty="easy")
        assert (plain["no_sheet"], plain["target"], plain["characteristic"]["value"]) == (True, 10, 10.0)
        assert plain["total"] == plain["roll"] and plain["success"] == (plain["roll"] >= 10)


def test_a_pack_with_no_stated_average_refuses_a_sheetless_test(world: dict[str, Any]) -> None:
    with pytest.raises(HTTPException) as refused:
        _test(world["gm"], world["acolyte"], "grace")
    assert refused.value.status_code == 422
    assert "states no average" in refused.value.detail["message"]


def test_5e_initiative_is_a_dexterity_check_sheet_or_not(world: dict[str, Any]) -> None:
    rolled = asyncio.run(RPGDiceExtension.initiative(str(world["gm"].id), world["villager"]["id"]))
    assert (rolled["dice"], rolled["characteristic"], rolled["value"], rolled["bonus"]) == ("1d20", "dexterity", 10.0, 0)
    assert rolled["total"] == rolled["roll"]


def test_roll_to_table_posts_a_check(server: TestClient, world: dict[str, Any]) -> None:
    gm = world["gm"]
    table = _create(server, gm, "table", name="Session 1", campaign_id=world["campaign"]["id"])
    _create(server, gm, "table_seat", conversation_id=table["conversation_id"], person_id=world["villager"]["id"], npc=True)
    posted = asyncio.run(
        RPGTableExtension.roll_to_table(str(gm.id), table["conversation_id"], world["villager"]["id"], name="stealth")
    )
    text = posted["line"]["text"]
    assert text.startswith("Stealth check: rolled ") and "against DC 15" in text and "no sheet" in text


def test_a_d20_test_has_no_degrees_and_a_natural_20_or_1_is_reported_but_decides_no_check(
    world: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The operator, 2026-11-26: "DnD doesn't have a degree's of success mechanic" and "There's also no
    natural 20 mechanic implemented for DnD". A d20 test carries no degrees (mechanic d20) and
    reports the die's natural 20 or 1; on an ability check the SRD gives it no automatic result (a
    natural 20 still fails a DC it can't reach), only an attack roll's is automatic (rpg_combat)."""
    from zephyrex.extensions.rpg_dice import BLL_RPGDice

    monkeypatch.setattr(BLL_RPGDice, "live_draw", lambda sides: 20)
    high = _test(world["player"], world["fighter"], "strength", difficulty="nearly-impossible")
    assert (high["mechanic"], high["degrees"], high["natural_roll"]) == ("d20", None, 20)
    assert (high["total"], high["success"]) == (23, False), "a natural 20 is no automatic success on a check"
    monkeypatch.setattr(BLL_RPGDice, "live_draw", lambda sides: 1)
    low = _test(world["player"], world["fighter"], "strength", difficulty="very-easy")
    assert (low["natural_roll"], low["total"], low["success"]) == (1, 4, False)
    monkeypatch.setattr(BLL_RPGDice, "live_draw", lambda sides: 12)
    plain = _test(world["player"], world["fighter"], "strength")
    assert plain["natural_roll"] is None and plain["degrees"] is None


def test_a_tool_check_uses_the_tools_ability_and_adds_proficiency_when_held(server: TestClient, world: dict[str, Any]) -> None:
    """Zephyrex RPG, scen203: Fennick, a level 1 rogue, picked locks as plain Dexterity checks (+2), where
    his class's Thieves' Tools proficiency should add his Proficiency Bonus (+4). A tool is named by its
    pack slug; its template (rpg_traits 009) held at rank 1 adds the Proficiency Bonus."""
    gm = world["gm"]
    dnd = {one["slug"]: one for one in asyncio.run(RPGSystemsExtension.game_systems(str(gm.id)))}["srd-5e"]["id"]
    rogue = _create(server, gm, "person", name="Fennick", kind="pc", user_id=world["player"].id, campaign_id=world["campaign"]["id"])
    for slug, fields in (("dexterity", {"value": 14}), ("level", {"value": 1})):
        _create(server, gm, "person_trait", person_id=rogue["id"], trait_id=_template(server, gm, dnd, slug), **fields)
    offered = {one["slug"]: one for one in asyncio.run(RPGDiceExtension.test_options(str(gm.id), rogue["id"]))["tools"]}
    assert offered["thieves-tools"]["characteristic"] == "dexterity" and offered["thieves-tools"]["name"] == "Thieves' Tools"
    untrained = _test(gm, rogue, "thieves-tools")
    assert (untrained["kind"], untrained["skill_rank"], untrained["total"] - untrained["roll"]) == ("tool", None, 2)
    _create(server, gm, "person_trait", person_id=rogue["id"], trait_id=_template(server, gm, dnd, "thieves-tools"), rank=1)
    picked = _test(gm, rogue, "thieves-tools", difficulty="medium")
    assert (picked["kind"], picked["skill_rank"], picked["target"]) == ("tool", 1, 15)
    assert picked["total"] == picked["roll"] + 2 + 2, "Dexterity +2 and Proficiency Bonus +2"


def _reads(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """Every list() of the trait table, the sheet rows and the item instances while it's open: the rows
    each returned (traits), the filters each named (sheet rows, items)."""
    from zephyrex.extensions.rpg_traits.BLL_RPGTraits import PersonTraitManager, TraitManager
    from zephyrex.extensions.world_inventory.BLL_WorldInventory import ItemInstanceManager

    seen: dict[str, list[Any]] = {"traits": [], "rows": [], "items": []}

    def watch(manager: Any, key: str) -> None:
        original = manager.list

        def listed(self: Any, *args: Any, **kwargs: Any) -> Any:
            found = list(original(self, *args, **kwargs) or [])
            seen[key].append(len(found) if key == "traits" else {**kwargs, "filters": bool(kwargs.get("filters"))})
            return found

        monkeypatch.setattr(manager, "list", listed)

    watch(TraitManager, "traits")
    watch(PersonTraitManager, "rows")
    watch(ItemInstanceManager, "items")
    return seen


def test_a_check_reads_traits_by_name_and_the_sheet_once(world: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """The operator, 2026-12-14: "Fix the trait table problem". dev's traits table took 50K sequential
    scans (a lookup listed the system's whole table, then matched names in Python), person_traits 71K
    (one list per trait and per derivative source), and the worn-item check listed every item instance
    there is. A check now reads traits by name, the character's sheet once, and items by slot."""
    from zephyrex.extensions.rpg_traits.BLL_RPGTraits import TraitManager

    whole = len(list(TraitManager.trusted(world["registry"]).list()))
    seen = _reads(monkeypatch)
    _test(world["player"], world["fighter"], "athletics")
    assert seen["traits"] and max(seen["traits"]) <= 3, f"a trait read returned {max(seen['traits'])} rows of {whole}"
    mine = [one for one in seen["rows"] if str(one.get("person_id")) == str(world["fighter"]["id"])]
    assert len(mine) == 1 and "trait_id" not in mine[0], seen["rows"]
    assert all(one["filters"] or len(one) > 1 for one in seen["items"]), "an item read named no filter"
