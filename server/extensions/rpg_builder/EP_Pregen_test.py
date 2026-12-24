# SPDX-License-Identifier: AGPL-3.0-or-later
"""build_pregen against a real server: a setting pregen (a pc with no campaign) gets its starting
sheet from its own line and an installed srd5e-shaped module, open choices are reported, and only
its owner may build it. The bundle is a few cut-down documents of the open fifth-edition system's own
(SRD 5.2.1, CC-BY-4.0)."""

import asyncio
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.engine import Engine
from zephyrex.extensions.rpg_builder.EXT_RPGBuilder import RPGBuilderExtension
from zephyrex.extensions.rpg_modules.Install import install
from zephyrex.extensions.rpg_systems.BLL_RPGSystems import GameSystemManager
from zephyrex.extensions.rpg_traits.BLL_RPGTraits import PersonTraitManager, TraitManager
from zephyrex.lib.Environment import env
from zephyrex.testing.factories import create_user

from vtt_app import create

KINDS = {
    "types": {"race": "species", "background": "background", "class": "class", "subclass": "subclass", "spell": "spell"},
    "fields": {"feat": {"path": ["type", "value"], "map": {"class": "class-feature", "race": "species-trait", "feat": "feat"}, "default": "feat"}},
}
FIGHTER = "Compendium.dnd5e.classes24.Item.phbftrFighter000"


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


def _document(uuid: str, name: str, kind: str, system: dict[str, Any]) -> dict[str, Any]:
    return {
        "line": "srd5e", "id": uuid, "foundry_id": uuid.rsplit(".", 1)[-1], "name": name, "foundry_class": "Item",
        "type": kind, "pack": "classes24", "category": "classes24", "homebrew": False, "conversion": False, "img": None,
        "source": {"provenance": "srd", "book": "SRD 5.2.1", "page": None}, "system": system, "items": [], "hash": f"h-{uuid}",
    }


def _bundle() -> dict[str, Any]:
    documents = [
        _document(FIGHTER, "Fighter", "class", {
            "hd": {"denomination": "d10"},
            "advancement": [
                {"type": "Trait", "level": 1, "title": "Saving Throw Proficiencies", "configuration": {"grants": ["saves:str", "saves:con"], "choices": []}},
                {"type": "Trait", "level": 1, "title": "Skill Proficiencies", "configuration": {"grants": [], "choices": [{"count": 2, "pool": ["skills:ath", "skills:prc"]}]}},
                {"type": "ItemGrant", "level": 1, "title": "Class Features", "configuration": {"items": [{"uuid": "Compendium.dnd5e.classes24.Item.phbftrSecondWind", "optional": False}]}},
            ],
            "startingEquipment": [{"type": "OR", "group": ""}],
        }),
        _document("Compendium.dnd5e.classes24.Item.phbftrSecondWind", "Second Wind", "feat", {"type": {"value": "class"}}),
        _document("Compendium.dnd5e.origins24.Item.phbbgAcolyte0000", "Acolyte", "background", {
            "advancement": [
                {"type": "AbilityScoreImprovement", "level": 0, "title": "Background Ability Score Improvement", "configuration": {"points": 3, "cap": 2, "locked": ["str", "dex", "con"]}},
                {"type": "Trait", "level": 0, "title": "Background Proficiencies", "configuration": {"grants": ["tool:art:calligrapher", "skills:ins", "skills:rel"], "choices": []}},
                {"type": "ItemGrant", "level": 0, "title": "Background Feat", "configuration": {"items": [{"uuid": "Compendium.dnd5e.feats24.Item.phbftMagicInitia", "optional": False}]}},
            ],
            "startingEquipment": [{"type": "AND", "group": ""}],
            "wealth": "50",
        }),
        _document("Compendium.dnd5e.feats24.Item.phbftMagicInitia", "Magic Initiate", "feat", {"type": {"value": "feat"}}),
        _document("Compendium.dnd5e.origins24.Item.phbspHuman000000", "Human", "race", {
            "advancement": [{"type": "Size", "level": 0, "configuration": {"sizes": ["sm", "med"]}}],
        }),
    ]
    return {"line": "srd5e", "system": "srd-5e", "name": "SRD 5.2 content", "slug": "srd5e", "kinds": KINDS, "documents": documents, "problems": []}


@pytest.fixture(scope="module")
def world(server: TestClient) -> dict[str, Any]:
    """The operator's setting on the srd-5e system, the srd5e module installed, and two pregens."""
    owner = create_user(server)
    setting = _create(server, owner, "setting", name="The Coast", slug="the-coast")
    registry = server.app.state.model_registry  # type: ignore[attr-defined]
    systems = GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry)
    fifth = next(one for one in systems.list(slug="srd-5e"))
    systems.update(id=fifth.id, setting_id=setting["id"])
    install(registry, str(owner.id), _bundle())
    on = {"kind": "pc", "setting_id": setting["id"]}
    current = _create(server, owner, "person", name="Bran", description="Level 1 Human Fighter, Acolyte background (SRD 5.2.1). A temple guard.", **on)
    older = _create(server, owner, "person", name="Bran (2014)", description="Level 1 Human Fighter, Acolyte background (SRD 5.1).", **on)
    return {"owner": owner, "current": current, "older": older, "registry": registry}


def _build(server: TestClient, user: Any, person_id: str, **flags: Any) -> Any:
    return server.post("/v1/builder/pregen", json={"pregen": {"person_id": person_id, **flags}}, headers=_headers(user))


def test_a_dry_run_reports_the_sheet_and_every_open_choice_and_writes_nothing(server: TestClient, world: dict[str, Any]) -> None:
    response = _build(server, world["owner"], world["current"]["id"], dry_run=True)
    assert response.status_code == 200, response.text
    got = response.json()["pregen"]
    assert (got["class_name"], got["background"], got["species"], got["level"]) == ("Fighter", "Acolyte", "Human", 1)
    assert got["built"] and got["written"] == 0 and not got["has_sheet"]
    assert got["abilities"] == {"strength": 15, "dexterity": 14, "constitution": 13, "intelligence": 8, "wisdom": 10, "charisma": 12}
    assert got["saves"] == ["strength", "constitution"] and got["skills"] == ["insight", "religion"]
    assert got["tools"] == ["calligraphers-supplies"], "the background's tool (Zephyrex RPG scen203)"
    assert sorted(got["features"]) == ["Magic Initiate", "Second Wind"] and got["hp"] == 11
    assert {gap["what"] for gap in got["gaps"]} == {"class", "background", "species", "equipment"}
    rows = PersonTraitManager(requester_id=env("ROOT_ID"), model_registry=world["registry"])
    assert not list(rows.list(person_id=world["current"]["id"]))


def test_a_build_writes_the_sheet_once_and_a_rebuild_needs_replace(server: TestClient, world: dict[str, Any]) -> None:
    first = _build(server, world["owner"], world["current"]["id"])
    assert first.status_code == 200, first.text
    assert first.json()["pregen"]["written"] == 3 + 2 + 6 + 2 + 2 + 1 + 3  # origins, features, abilities, skills, saves, the tool, HP, PB and Level
    registry = world["registry"]
    rows = PersonTraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    traits = TraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    live = [rows.DB.deleted_at.is_(None)]
    held = {traits.get(id=row.trait_id).slug: row for row in rows.list(filters=live, person_id=world["current"]["id"])}
    # The pregen's owner lists the sheet through the generic route: the rows are theirs, not the system's.
    own = server.get("/v1/person_trait", params={"person_id": world["current"]["id"], "limit": 50}, headers=_headers(world["owner"]))
    assert own.status_code == 200 and len(own.json()["person_traits"]) == 19, own.text
    assert held["strength"].value == 15 and held["religion"].rank == 1 and "fighter" in held
    assert held["strength-save"].rank == 1 and held["constitution-save"].rank == 1 and "dexterity-save" not in held, "the Fighter's saving throws"

    again = _build(server, world["owner"], world["current"]["id"])
    assert again.status_code == 422 and "already has a sheet" in again.text
    replaced = _build(server, world["owner"], world["current"]["id"], replace=True)
    assert replaced.status_code == 200 and replaced.json()["pregen"]["has_sheet"]
    assert len(list(rows.list(filters=live, person_id=world["current"]["id"]))) == 19


def test_another_edition_is_reported_not_built(server: TestClient, world: dict[str, Any]) -> None:
    got = _build(server, world["owner"], world["older"]["id"]).json()["pregen"]
    assert not got["built"] and got["written"] == 0
    assert [gap["what"] for gap in got["gaps"]] == ["edition"]


def test_only_the_pregens_owner_builds_it(server: TestClient, world: dict[str, Any]) -> None:
    stranger = create_user(server)
    response = _build(server, stranger, world["current"]["id"], dry_run=True)
    assert response.status_code == 404 and "could not find" in response.text


def test_a_scenarios_pregen_is_built_by_the_campaigns_gm_under_its_system(server: TestClient, world: dict[str, Any]) -> None:
    """A scenario's pregen is a character of the scenario's campaign: its GM builds it, under the
    campaign's own system; anyone else is told it isn't there."""
    owner = world["owner"]
    registry = world["registry"]
    fifth = next(one for one in GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry).list(slug="srd-5e"))
    scenario = _create(server, owner, "campaign", name="Through the Old Woods", user_id=owner.id, game_system_id=fifth.id)
    rowan = _create(
        server, owner, "person", name="Rowan Hale", kind="pc", campaign_id=scenario["id"],
        description="Level 1 Human Fighter, Acolyte background (SRD 5.2.1). A woodcutter's son.",
    )
    got = _build(server, owner, rowan["id"], dry_run=True).json()["pregen"]
    assert got["built"] and (got["class_name"], got["species"]) == ("Fighter", "Human")
    stranger = create_user(server)
    refused = _build(server, stranger, rowan["id"], dry_run=True)
    assert refused.status_code == 404 and "could not find" in refused.text


def test_a_scenario_builds_its_pregens_to_its_starting_level(server: TestClient, world: dict[str, Any]) -> None:
    owner = world["owner"]
    registry = world["registry"]
    fifth = next(one for one in GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry).list(slug="srd-5e"))
    antler = _create(server, owner, "campaign", name="The Split Antler", user_id=owner.id, game_system_id=fifth.id, starting_level=10)
    levels = server.post("/v1/builder/levels", json={"levels": {"campaign_id": antler["id"]}}, headers=_headers(owner))
    assert levels.status_code == 200, levels.text
    assert levels.json()["levels"] == {"campaign_id": antler["id"], "system": "srd-5e", "max_level": 20, "starting_level_max": 20, "starting_level": 10}
    dingus = _create(
        server, owner, "person", name="Dingus McQuingus the Eighteenth", kind="pc", campaign_id=antler["id"],
        description="Level 1 Unknown Fighter, Acolyte background (SRD 5.2.1). His race is canonically unknown.",
    )
    got = _build(server, owner, dingus["id"], dry_run=True).json()["pregen"]
    assert got["built"] and got["level"] == 10 and got["species"] == "Unknown"
    assert got["hp"] == (10 + 1) + 9 * (6 + 1), "the fixed 6 + Con at each level from 2 to 10"
    # Built, the sheet holds its level, so a rest has its Hit Point Dice: one d10 a Fighter level
    # (Zephyrex RPG, 2026-11-28: built pregens had none).
    assert _build(server, owner, dingus["id"]).status_code == 200
    import asyncio

    from zephyrex.extensions.rpg_dice.EXT_RPGDice import RPGDiceExtension  # type: ignore[import-not-found]

    state = asyncio.run(RPGDiceExtension.character_sheet(str(owner.id), dingus["id"]))["state"]
    assert state["hit_dice"] == {"die": "d10", "total": 10, "spent": 0, "left": 10}
    assert state["hp"] == state["hp_max"] == got["hp"]


def test_the_slider_rebuilds_a_scenarios_pregens_to_its_new_level(server: TestClient, world: dict[str, Any]) -> None:
    owner = world["owner"]
    registry = world["registry"]
    fifth = next(one for one in GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry).list(slug="srd-5e"))
    woods = _create(server, owner, "campaign", name="Through the Old Woods", user_id=owner.id, game_system_id=fifth.id)
    rowan = _create(
        server, owner, "person", name="Rowan Hale", kind="pc", campaign_id=woods["id"],
        description="Level 1 Human Fighter, Acolyte background (SRD 5.2.1).",
    )
    _create(server, owner, "person", name="Kestrel Vane", kind="pc", campaign_id=woods["id"], description="A ranger, built by hand.")

    def commit(user: Any, **body: Any) -> Any:
        return server.post("/v1/builder/pregens", json={"pregens": {"campaign_id": woods["id"], **body}}, headers=_headers(user))

    moved = commit(owner, level=4)
    assert moved.status_code == 200, moved.text
    got = moved.json()["pregens"]
    assert got["starting_level"] == 4
    assert [(one["name"], one["level"], one["built"]) for one in got["results"]] == [("Rowan Hale", 4, True)]
    assert got["results"][0]["written"] > 0 and got["results"][0]["hp"] == (10 + 1) + 3 * (6 + 1)
    assert [one["name"] for one in got["skipped"]] == ["Kestrel Vane"], "no builder line: left as it is"
    levels = server.post("/v1/builder/levels", json={"levels": {"campaign_id": woods["id"]}}, headers=_headers(owner))
    assert levels.json()["levels"]["starting_level"] == 4
    # Moving it again re-levels the sheet already there.
    again = commit(owner, level=2).json()["pregens"]
    assert again["results"][0]["level"] == 2 and again["results"][0]["has_sheet"]
    assert commit(owner, level=25).status_code == 422
    assert commit(create_user(server), level=3).status_code == 404
    assert rowan["id"] == got["results"][0]["person_id"]


def _make_the_instances(registry: Any, manager: Any, row_id: str) -> None:
    """The wiki's adoption of an out-of-the-box scenario (its own job): the row re-owned by SYSTEM."""
    rows = manager(requester_id=env("ROOT_ID"), model_registry=registry)
    session = rows.db
    try:
        session.query(rows.DB).filter(rows.DB.id == row_id).update({"created_by_user_id": env("SYSTEM_ID"), "user_id": env("SYSTEM_ID")} if hasattr(rows.DB, "user_id") else {"created_by_user_id": env("SYSTEM_ID")})
        session.commit()
    finally:
        session.close()


def test_an_out_of_the_box_scenarios_pregen_sheet_is_the_instances(server: TestClient, world: dict[str, Any]) -> None:
    """Operator, 2026-11-25: "The out of the box scenarios, pregens, everything with the SRD should
    also be system level down to campaigns which are user level". A sheet built before (an account's
    own) is taken over in place once its scenario is the instance's; every account then reads it,
    and a rebuild by the server writes it as SYSTEM."""
    from zephyrex.extensions.genealogy.BLL_Genealogy import PersonManager
    from zephyrex.extensions.rpg_builder.BLL_RPGBuilder import BuilderManager, PregenRequest
    from zephyrex.extensions.rpg_dice.BLL_RPGDice import CampaignManager

    owner, reader = world["owner"], create_user(server)
    registry = world["registry"]
    fifth = next(one for one in GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry).list(slug="srd-5e"))
    scenario = _create(server, owner, "campaign", name="The Missing Merchant", user_id=owner.id, game_system_id=fifth.id)
    brann = _create(
        server, owner, "person", name="Brann", kind="pc", campaign_id=scenario["id"],
        description="Level 1 Human Fighter, Acolyte background (SRD 5.2.1).",
    )
    built = _build(server, owner, brann["id"])
    assert built.status_code == 200 and not built.json()["pregen"]["system_level"], built.text
    rows = PersonTraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    live = [rows.DB.deleted_at.is_(None)]
    before = {row.id for row in rows.list(filters=live, person_id=brann["id"])}
    assert len(before) == 19, "18 and the Level"

    _make_the_instances(registry, CampaignManager, scenario["id"])
    _make_the_instances(registry, PersonManager, brann["id"])
    system = BuilderManager(requester_id=str(env("SYSTEM_ID")), model_registry=registry)
    looked = system.build_pregen_for(PregenRequest(person_id=brann["id"], dry_run=True))
    assert looked.system_level and looked.adopted == 19 and looked.written == 0
    assert all(str(row.created_by_user_id) == str(owner.id) for row in rows.list(filters=live, person_id=brann["id"])), "a dry run writes nothing"
    adopted = system.build_pregen_for(PregenRequest(person_id=brann["id"]))
    assert adopted.adopted == 19 and adopted.written == 0
    after = rows.list(filters=live, person_id=brann["id"])
    assert {row.id for row in after} == before, "the same rows, taken over in place"
    assert {str(row.created_by_user_id) for row in after} == {str(env("TEMPLATE_ID"))}
    seen = server.get("/v1/person_trait", params={"person_id": brann["id"], "limit": 50}, headers=_headers(reader))
    assert seen.status_code == 200 and len(seen.json()["person_traits"]) == 19, seen.text

    rebuilt = system.build_pregen_for(PregenRequest(person_id=brann["id"], replace=True))
    assert rebuilt.written == 19 and rebuilt.adopted == 0
    assert {str(row.created_by_user_id) for row in rows.list(filters=live, person_id=brann["id"])} == {str(env("TEMPLATE_ID"))}
    # An account's own scenario still builds as that account, and a stranger still can't.
    assert _build(server, reader, brann["id"], dry_run=True).status_code == 404
    # Every player reads a shared scenario's levels on its start screen (Zephyrex RPG, 2026-11-26),
    # and still can't move them.
    seen_levels = server.post("/v1/builder/levels", json={"levels": {"campaign_id": scenario["id"]}}, headers=_headers(reader))
    assert seen_levels.status_code == 200 and seen_levels.json()["levels"]["max_level"] == 20, seen_levels.text
    moved = server.post("/v1/builder/pregens", json={"pregens": {"campaign_id": scenario["id"], "level": 3}}, headers=_headers(reader))
    assert moved.status_code == 404, moved.text


def test_a_one_shot_offers_its_own_starting_levels_and_a_start_keeps_them(server: TestClient, world: dict[str, Any]) -> None:
    """The operator, 2026-11-25: a one-shot's starting level is "supposed to be selectable 1-4, not
    constant 4": starting_level_max caps the slider within the pack's 20, and a start carries it."""
    import time

    owner = world["owner"]
    registry = world["registry"]
    fifth = next(one for one in GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry).list(slug="srd-5e"))
    shot = _create(
        server, owner, "campaign", name="The Drowned Bell", user_id=owner.id, game_system_id=fifth.id,
        is_scenario=True, starting_level=4, starting_level_max=4,
    )
    _create(server, owner, "person", name="Rowan Hale", kind="pc", campaign_id=shot["id"], description="Level 1 Human Fighter, Acolyte background (SRD 5.2.1).")

    def levels(campaign_id: str) -> dict[str, Any]:
        got = server.post("/v1/builder/levels", json={"levels": {"campaign_id": campaign_id}}, headers=_headers(owner))
        assert got.status_code == 200, got.text
        return dict(got.json()["levels"])

    assert levels(shot["id"]) == {"campaign_id": shot["id"], "system": "srd-5e", "max_level": 20, "starting_level_max": 4, "starting_level": 4}

    def commit(level: int) -> Any:
        return server.post("/v1/builder/pregens", json={"pregens": {"campaign_id": shot["id"], "level": level}}, headers=_headers(owner))

    refused = commit(5)
    assert refused.status_code == 422 and "level 4 at most" in refused.text
    lowered = commit(2)
    assert lowered.status_code == 200 and lowered.json()["pregens"]["results"][0]["level"] == 2
    assert levels(shot["id"])["starting_level"] == 2

    # A campaign with no cap of its own offers the pack's whole range.
    open_one = _create(server, owner, "campaign", name="Open table", user_id=owner.id, game_system_id=fifth.id)
    assert levels(open_one["id"])["starting_level_max"] == 20

    # A start carries the scenario's cap and chosen level to the playthrough.
    accepted = server.post(f"/v1/campaign/{shot['id']}/instantiate", json={"instantiate": {}}, headers=_headers(owner))
    assert accepted.status_code == 202, accepted.text
    start = accepted.json()["start"]
    deadline = time.monotonic() + 90
    while start["state"] == "running":
        assert time.monotonic() < deadline, start
        time.sleep(0.5)
        start = server.get(f"/v1/campaign_start/{start['id']}", headers=_headers(owner)).json()["campaign_start"]
    assert start["state"] == "done", start.get("error") or start
    played = levels(str(start["campaign_id"]))
    assert (played["starting_level_max"], played["starting_level"]) == (4, 2)


def test_a_built_pregen_carries_its_class_kit_once(server: TestClient, world: dict[str, Any]) -> None:
    """Option A of the class's starting equipment, given through the wiki's give_item (wiki
    185316e+): matched by name among the campaign's items; a rebuild gives nothing twice; what the
    wiki has no item for is a gap (Zephyrex RPG, 2026-11-28: the suite's pregens carried nothing)."""
    import asyncio

    from zephyrex.extensions.AbstractExtensionProvider import loaded_ability

    owner, registry = world["owner"], world["registry"]
    fifth = next(one for one in GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry).list(slug="srd-5e"))
    ford = _create(server, owner, "campaign", name="The Ford", user_id=owner.id, game_system_id=fifth.id)
    # The 2014 chain mail sits beside the 2024 one, as compendium_import keeps both editions.
    _create(server, owner, "item", name="Chain Mail", campaign_id=ford["id"], provenance="official", source="D&D 5e SRD 5.1 (CC-BY-4.0)")
    kept: dict[str, str] = {}
    for name, stack in (("Chain Mail", 1), ("Greatsword", 1), ("Flail", 1), ("Javelin", 20), ("Dungeoneer's Pack", 1)):
        made = _create(
            server, owner, "item", name=name, stack_size=stack, campaign_id=ford["id"], provenance="official", source="D&D 5e SRD 5.2.1 (CC-BY-4.0)",
        )
        kept[name] = made["id"]
    brann = _create(
        server, owner, "person", name="Brann", kind="pc", campaign_id=ford["id"],
        description="Level 1 Human Fighter, Acolyte background (SRD 5.2.1).",
    )
    kit = ["Chain Mail", "Greatsword", "Flail", "Javelin ×8", "Dungeoneer's Pack"]
    # A dry run reports what would be given, and what the wiki lacks, giving nothing.
    dry = _build(server, owner, brann["id"], dry_run=True).json()["pregen"]
    assert dry["granted"] == kit and dry["coins"] == {"gp": 4}
    assert "No item called 'Book' in the wiki: not given" in [gap["detail"] for gap in dry["gaps"]]
    built = _build(server, owner, brann["id"])
    assert built.status_code == 200, built.text
    got = built.json()["pregen"]
    assert got["granted"] == kit and got["coins"] == {"gp": 4}, "the coins are the sheet's, not items"
    details = [gap["detail"] for gap in got["gaps"] if gap["what"] == "equipment"]
    assert any("option A given; instead," in one for one in details)
    assert "No item called 'Book' in the wiki: not given" in details, "the Acolyte's book has no wiki item here"

    carried = loaded_ability(registry, "rpg_core", "items_carried")(registry, str(env("SYSTEM_ID")), person_ids=[brann["id"]])
    carried = asyncio.run(carried) if hasattr(carried, "__await__") else carried
    held = {one["name"]: one["quantity"] for one in carried["items"][brann["id"]]}
    assert {one["item_id"] for one in carried["items"][brann["id"]]} == set(kept.values()), "the 5.2.1 chain mail, the pregen's edition"
    assert held == {"Chain Mail": 1, "Greatsword": 1, "Flail": 1, "Javelin": 8, "Dungeoneer's Pack": 1}

    again = _build(server, owner, brann["id"], replace=True).json()["pregen"]
    assert again["granted"] == [], "nothing given twice"


def test_fill_keeps_an_authored_sheet_and_adds_only_its_level_and_kit(server: TestClient, world: dict[str, Any]) -> None:
    """Zephyrex RPG, 2026-11-28: the vault's pregens have their own scores and hit points (Pip 27/27),
    which replace would overwrite with the SRD build; fill keeps them and adds what's missing."""
    owner, registry = world["owner"], world["registry"]
    fifth = next(one for one in GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry).list(slug="srd-5e"))
    mill = _create(server, owner, "campaign", name="The Mill", user_id=owner.id, game_system_id=fifth.id, starting_level=3)
    _create(server, owner, "item", name="Chain Mail", campaign_id=mill["id"])
    pip = _create(
        server, owner, "person", name="Pip", kind="pc", campaign_id=mill["id"],
        description="Level 1 Human Fighter, Acolyte background (SRD 5.2.1).",
    )
    traits = TraitManager(requester_id=env("ROOT_ID"), model_registry=registry)

    def template(kind: str, slug: str) -> str:
        return str(next(one for one in traits.list(game_system_id=fifth.id, kind=kind, slug=slug) if one.campaign_id is None).id)

    _create(server, owner, "person_trait", person_id=pip["id"], trait_id=template("resource", "hit-points"), value=27)
    _create(server, owner, "person_trait", person_id=pip["id"], trait_id=template("characteristic", "strength"), value=18)

    dry = _build(server, owner, pip["id"], fill=True, dry_run=True).json()["pregen"]
    assert dry["written"] == 5 and dry["granted"] == ["Chain Mail"], "Level, Proficiency Bonus, the two saves and the tool, and the kit, would be added"
    got = _build(server, owner, pip["id"], fill=True)
    assert got.status_code == 200, got.text
    assert got.json()["pregen"]["granted"] == ["Chain Mail"]
    rows = PersonTraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    held = {str(row.trait_id): row.value for row in rows.list(filters=[rows.DB.deleted_at.is_(None)], person_id=pip["id"])}
    assert held[template("resource", "hit-points")] == 27 and held[template("characteristic", "strength")] == 18, "authored values kept"
    assert held[template("resource", "level")] == 3, "the campaign's starting level"
    again = _build(server, owner, pip["id"], fill=True).json()["pregen"]
    assert (again["written"], again["granted"]) == (0, []), "nothing twice"


def _origins(registry: Any, system_id: str, person_id: str, *names: str) -> None:
    """The creation choices as choose records them: one person_trait per chosen class, background, species."""
    traits = TraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    rows = PersonTraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    for kind, name in zip(("class", "background", "species"), names):
        trait = next(one for one in traits.list(game_system_id=system_id, kind=kind) if one.campaign_id is None and one.name == name)
        rows.create(person_id=person_id, trait_id=trait.id)


def _finish(server: TestClient, user: Any, person_id: str, **flags: Any) -> Any:
    return server.post("/v1/builder/finish", json={"finish": {"person_id": person_id, **flags}}, headers=_headers(user))


def test_a_character_made_step_by_step_is_finished_from_its_choices(server: TestClient, world: dict[str, Any]) -> None:
    """Zephyrex RPG, 2026-12-08: Garrow Venn, made through builder_choices and choose, had a class, a
    background and a species and nothing else, so he fought at no hit points with no weapon.
    finish_build gives such a character what build_pregen gives a pregen, adding only what it lacks."""
    owner, registry = world["owner"], world["registry"]
    player, stranger = create_user(server), create_user(server)
    fifth = next(one for one in GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry).list(slug="srd-5e"))
    tavern = _create(server, owner, "campaign", name="The Tavern", user_id=owner.id, game_system_id=fifth.id)
    _create(server, owner, "item", name="Chain Mail", campaign_id=tavern["id"])
    garrow = _create(server, owner, "person", name="Garrow Venn", kind="pc", campaign_id=tavern["id"], user_id=player.id)
    _origins(registry, fifth.id, garrow["id"], "Fighter", "Acolyte", "Human")

    dry = _finish(server, player, garrow["id"], dry_run=True)
    assert dry.status_code == 200, dry.text
    assert dry.json()["pregen"]["written"] == 2 + 6 + 2 + 2 + 1 + 3, "features, abilities, skills, saves, the tool, HP, PB and Level"
    got = _finish(server, player, garrow["id"])
    assert got.status_code == 200, got.text
    built = got.json()["pregen"]
    assert (built["class_name"], built["background"], built["species"], built["level"]) == ("Fighter", "Acolyte", "Human", 1)
    assert built["built"] and built["written"] == 16 and built["hp"] == 11 and built["granted"] == ["Chain Mail"]
    assert built["abilities"]["strength"] == 15 and sorted(built["features"]) == ["Magic Initiate", "Second Wind"]
    traits = TraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    rows = PersonTraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    held = {traits.get(id=row.trait_id).slug: row for row in rows.list(filters=[rows.DB.deleted_at.is_(None)], person_id=garrow["id"])}
    assert held["hit-points"].value == 11 and held["strength"].value == 15 and held["religion"].rank == 1 and "fighter" in held
    assert held["calligraphers-supplies"].rank == 1, "the background's tool, at rank 1"
    again = _finish(server, player, garrow["id"]).json()["pregen"]
    assert (again["written"], again["granted"]) == (0, []), "nothing twice"
    assert _finish(server, stranger, garrow["id"]).status_code == 404


def test_finishing_keeps_a_characters_own_scores_and_builds_nothing_half_chosen(server: TestClient, world: dict[str, Any]) -> None:
    owner, registry = world["owner"], world["registry"]
    fifth = next(one for one in GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry).list(slug="srd-5e"))
    tavern = _create(server, owner, "campaign", name="The Other Tavern", user_id=owner.id, game_system_id=fifth.id)
    traits = TraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    rows = PersonTraitManager(requester_id=env("ROOT_ID"), model_registry=registry)

    def score(slug: str) -> str:
        return str(next(one for one in traits.list(game_system_id=fifth.id, kind="characteristic", slug=slug) if one.campaign_id is None).id)

    # Rolled scores, a Constitution of 16: the hit points follow them and the standard array isn't written.
    rolled = {"strength": 17, "dexterity": 12, "constitution": 16, "intelligence": 9, "wisdom": 11, "charisma": 8}
    ida = _create(server, owner, "person", name="Ida", kind="pc", campaign_id=tavern["id"])
    for slug, value in rolled.items():
        rows.create(person_id=ida["id"], trait_id=score(slug), value=value)
    _origins(registry, fifth.id, ida["id"], "Fighter", "Acolyte", "Human")
    got = _finish(server, owner, ida["id"]).json()["pregen"]
    assert got["abilities"] == rolled and got["hp"] == 13 and got["written"] == 2 + 2 + 2 + 1 + 3
    live = [rows.DB.deleted_at.is_(None)]
    held = {str(row.trait_id): row.value for row in rows.list(filters=live, person_id=ida["id"])}
    assert held[score("strength")] == 17, "its own score kept"

    # Only a class chosen: the rest is reported, nothing written.
    half = _create(server, owner, "person", name="Half", kind="pc", campaign_id=tavern["id"])
    _origins(registry, fifth.id, half["id"], "Fighter")
    open_one = _finish(server, owner, half["id"]).json()["pregen"]
    assert not open_one["built"] and open_one["written"] == 0 and open_one["granted"] == []
    assert {"background", "species"} <= {gap["what"] for gap in open_one["gaps"]}
    assert len(list(rows.list(filters=live, person_id=half["id"]))) == 1


def test_a_kit_or_its_gold_is_chosen_and_the_gold_buys_a_proficient_weapon(server: TestClient, world: dict[str, Any]) -> None:
    """Zephyrex RPG, 2026-12-09: a described sellsword who "carries a longsword" came out with the
    class's option A and no longsword. builder_choices(equipment=True) offers each kit's options and,
    once one is gold, what it buys (the class's weapons and armor, the gold left narrowing them);
    finish_build gives the picks."""
    import asyncio

    from zephyrex.extensions.rpg_builder.EXT_RPGBuilder import RPGBuilderExtension

    owner, registry = world["owner"], world["registry"]
    fifth = next(one for one in GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry).list(slug="srd-5e"))
    road = _create(server, owner, "campaign", name="The Road", user_id=owner.id, game_system_id=fifth.id)
    _create(server, owner, "item", name="Longsword", campaign_id=road["id"])
    sell = _create(server, owner, "person", name="Sellsword", kind="pc", campaign_id=road["id"])
    _origins(registry, fifth.id, sell["id"], "Fighter", "Acolyte", "Human")

    def choices(**picks: Any) -> dict[str, Any]:
        out = asyncio.run(RPGBuilderExtension.builder_choices(str(owner.id), sell["id"], equipment=True, **picks))
        return {choice["kind"]: choice for step in out["steps"] for choice in step["choices"]}

    first = choices()
    assert [one["key"] for one in first["kit:class"]["options"]] == ["A", "B", "C"], "two kits, then the gold"
    assert first["kit:class"]["options"][2]["name"] == "Option C: 155 GP" and first["kit:class"]["chosen"] is None
    assert [one["key"] for one in first["kit:background"]["options"]] == ["A", "B"]
    assert "buy" not in first, "nothing to buy until a gold option is chosen"
    plain = asyncio.run(RPGBuilderExtension.builder_choices(str(owner.id), sell["id"]))
    assert {choice["kind"] for step in plain["steps"] for choice in step["choices"]} == {"class", "background", "species"}, "opt-in"

    gold = choices(kits={"class": "C"})
    assert gold["kit:class"]["chosen"]["key"] == "C" and gold["buy"]["note"] == "155 GP left"
    offered = [one["key"] for one in gold["buy"]["options"]]
    assert "Longsword" in offered and "Chain Mail" in offered and offered[-1] == "done"
    assert "Plate Armor" not in offered, "1,500 GP: past the gold"
    after = choices(kits={"class": "C"}, buy=["Longsword", "Chain Mail"])
    assert after["buy"]["note"] == "65 GP left"

    got = _finish(server, owner, sell["id"], kits={"class": "C"}, buy=["Longsword"])
    assert got.status_code == 200, got.text
    built = got.json()["pregen"]
    assert built["granted"] == ["Longsword"] and built["coins"] == {"gp": 140}
    assert not any("option A given" in gap["detail"] and "Fighter" in gap["detail"] for gap in built["gaps"])

    for picks in ({"kits": {"class": "Z"}}, {"buy": ["Longsword"]}, {"kits": {"class": "C"}, "buy": ["Plate Armor"]}, {"kits": {"species": "A"}}):
        refused = _finish(server, owner, sell["id"], dry_run=True, **picks)
        assert refused.status_code == 422, (picks, refused.text)


def _record_reads(call: Callable[[], Any]) -> int:
    """How many statements of ``call`` read module_records."""
    seen: list[str] = []

    def listen(conn: Any, cursor: Any, statement: str, *rest: Any) -> None:
        if "FROM module_records" in statement:
            seen.append(statement)

    event.listen(Engine, "before_cursor_execute", listen)
    try:
        call()
    finally:
        event.remove(Engine, "before_cursor_execute", listen)
    return len(seen)


def test_module_records_are_read_once_per_kind_not_once_per_trait(server: TestClient, world: dict[str, Any]) -> None:
    """Zephyrex RPG, 2026-12-24: on dev, module_records had been read whole 34,031 times. The builder
    read it once for each option it offered and each feature it granted."""
    owner, registry = world["owner"], world["registry"]
    fifth = next(one for one in GameSystemManager(requester_id=env("ROOT_ID"), model_registry=registry).list(slug="srd-5e"))
    traits = TraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    for number in range(6):
        traits.create(name=f"Read Test Class {number}", kind="class", game_system_id=fifth.id)
    campaign = _create(server, owner, "campaign", name="Counted Reads", user_id=owner.id, game_system_id=fifth.id)
    person = _create(server, owner, "person", name="Counted", kind="pc", campaign_id=campaign["id"], user_id=owner.id)
    offered: list[dict[str, Any]] = []
    reads = _record_reads(lambda: offered.append(asyncio.run(RPGBuilderExtension.builder_choices(str(owner.id), person["id"]))))
    choices = [choice for step in offered[0]["steps"] for choice in step["choices"]]
    names = {option["name"] for choice in choices for option in choice["options"]}
    assert {f"Read Test Class {number}" for number in range(6)} <= names
    assert 0 < reads <= len(choices), "one read for each kind, however many options it has"

    built: list[Any] = []
    reads = _record_reads(lambda: built.append(_build(server, owner, world["current"]["id"], dry_run=True)))
    assert built[0].status_code == 200 and len(built[0].json()["pregen"]["features"]) == 2
    assert 0 < reads <= 5, "class, background, species, spells, and one for all the features"
