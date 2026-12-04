# SPDX-License-Identifier: AGPL-3.0-or-later
"""A caster's cantrips in a fight (Zephyrex RPG's run99, 2026-12-04: the wizard's "casts fire bolt at
the half-orc" had only Dagger and Quarterstaff to choose from). A pregen's note names its spells
("Cantrips: Fire Bolt, Sacred Flame."); the builder grants them from the srd5e module; combat offers
the damaging ones, built from the module's own spell documents: a spell attack against AC, a
saving-throw spell against the caster's DC."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from zephyrex.extensions.rpg_builder.EXT_RPGBuilder import RPGBuilderExtension
from zephyrex.extensions.rpg_combat import BLL_RPGCombat
from zephyrex.extensions.rpg_combat.EXT_RPGCombat import RPGCombatExtension
from zephyrex.extensions.rpg_modules.Install import install
from zephyrex.extensions.rpg_systems.EXT_RPGSystems import RPGSystemsExtension
from zephyrex.testing.factories import create_user

from vtt_app import create

KINDS = {
    "types": {"race": "species", "background": "background", "class": "class", "subclass": "subclass", "spell": "spell"},
    "fields": {"feat": {"path": ["type", "value"], "map": {"class": "class-feature", "race": "species-trait", "feat": "feat"}, "default": "feat"}},
}
WIZARD = "Compendium.dnd5e.classes24.Item.phbwzdWizard0000"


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


def _run(call: Any) -> Any:
    return asyncio.run(call)


def _document(uuid: str, name: str, kind: str, system: dict[str, Any], pack: str = "classes24") -> dict[str, Any]:
    return {
        "line": "srd5e", "id": uuid, "foundry_id": uuid.rsplit(".", 1)[-1], "name": name, "foundry_class": "Item",
        "type": kind, "pack": pack, "category": pack, "homebrew": False, "conversion": False, "img": None,
        "source": {"provenance": "srd", "book": "SRD 5.2.1", "page": None}, "system": system, "items": [], "hash": f"h-{uuid}",
    }


def _bundle() -> dict[str, Any]:
    cantrip = lambda uuid, name, activity, reach: _document(  # noqa: E731
        uuid, name, "spell", {"level": 0, "range": {"units": "ft", "value": reach}, "activities": {"a1": activity}}, pack="spells24"
    )
    documents = [
        _document(WIZARD, "Wizard", "class", {"hd": {"denomination": "d6"}, "advancement": [], "spellcasting": {"progression": "full", "ability": "int"}}),
        _document("Compendium.dnd5e.origins24.Item.phbbgSage0000000", "Sage", "background", {"advancement": []}, pack="origins24"),
        _document("Compendium.dnd5e.origins24.Item.phbspHumanSpells", "Human", "race", {"advancement": []}, pack="origins24"),
        cantrip("Compendium.dnd5e.spells24.Item.phbsplFireBolt00", "Fire Bolt", {
            "type": "attack", "attack": {"type": {"value": "ranged"}},
            "damage": {"parts": [{"number": 1, "denomination": "10", "bonus": "", "types": ["fire"], "scaling": {"mode": "whole"}}]},
        }, "120"),
        cantrip("Compendium.dnd5e.spells24.Item.phbsplSacredFlam", "Sacred Flame", {
            "type": "save", "save": {"ability": "dex", "dc": {"calculation": "spellcasting"}},
            "damage": {"onSave": "none", "parts": [{"number": 1, "denomination": "8", "types": ["radiant"], "scaling": {"mode": "whole"}}]},
        }, "60"),
    ]
    return {"line": "srd5e", "system": "srd-5e", "name": "SRD 5.2 spells", "slug": "srd5e", "kinds": KINDS, "documents": documents, "problems": []}


@pytest.fixture(scope="module")
def fight(server: TestClient) -> dict[str, Any]:
    gm = create_user(server)
    registry = server.app.state.model_registry  # type: ignore[attr-defined]
    install(registry, str(gm.id), _bundle())
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    campaign = _create(server, gm, "campaign", name="The Tavern Start", user_id=gm.id, game_system_id=systems["srd-5e"]["id"])
    corin = _create(
        server, gm, "person", name="Corin Ashvale", kind="pc", campaign_id=campaign["id"],
        description="Level 1 Human Wizard, Sage background (SRD 5.2.1). Cantrips: Fire Bolt, Sacred Flame, Frost Fingers. An academy dropout.",
    )
    built = _run(RPGBuilderExtension.build_pregen(str(gm.id), corin["id"]))["pregen"]
    mirelle = _create(
        server, gm, "person", name="Mirelle Vane", kind="pc", campaign_id=campaign["id"],
        description="Level 1 Human Wizard, Sage background (SRD 5.2.1). Cantrips: Fire Bolt, Sacred Flame.",
    )
    found = server.get("/v1/trait", params={"slug": "intelligence", "game_system_id": systems["srd-5e"]["id"]}, headers=_headers(gm)).json()["traits"]
    intelligence = next(one["id"] for one in found if one.get("campaign_id") is None)
    guard = _create(server, gm, "person", name="Brannoc", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), guard["id"], "guard"))
    _create(server, gm, "disposition", person_id=guard["id"], target_kind="party", attitude="hostile", is_default=True)
    started = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[corin["id"], guard["id"]]))
    assert started["status"] == "running", started
    encounter = started["id"]
    while not _run(RPGCombatExtension.combat_options(str(gm.id), encounter, corin["id"]))["turn"]:
        _run(RPGCombatExtension.next_turn(str(gm.id), encounter))
    return {"gm": str(gm.id), "built": built, "corin": corin, "guard": guard, "encounter": encounter, "mirelle": mirelle, "intelligence": intelligence}


def _options(fight: dict[str, Any], person: dict[str, Any]) -> dict[str, Any]:
    return _run(RPGCombatExtension.combat_options(fight["gm"], fight["encounter"], person["id"]))


def test_a_pregens_note_names_its_spells_and_the_builder_grants_them(fight: dict[str, Any]) -> None:
    built = fight["built"]
    assert built["built"], built
    assert {"Fire Bolt", "Sacred Flame"} <= set(built["features"])
    details = [gap["detail"] for gap in built["gaps"]]
    assert "No spell called 'Frost Fingers' in the srd5e module" in details, "a name the module lacks is a gap, not a guess"
    assert "Wizard's spell slots by level: not tracked yet" in details


def test_the_wizard_is_offered_his_cantrips_with_his_weapons(fight: dict[str, Any]) -> None:
    offered = {one["name"]: one for one in _options(fight, fight["corin"])["actions"]}
    bolt, flame = offered["Fire Bolt"], offered["Sacred Flame"]
    assert (bolt["kind"], bolt["needs_target"], bolt["targets"]) == ("spell", True, [fight["guard"]["id"]])
    # The SRD's Standard Array for a Wizard: Intelligence 15 (+2), and a level 1 Proficiency Bonus of 2.
    assert bolt["summary"] == "spell attack +4, 1d10 fire; range 120 ft"
    assert flame["summary"] == "dexterity save DC 12, 1d8 radiant; range 60 ft"


def test_a_cast_cantrip_resolves_by_attack_or_by_save(fight: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    gm, encounter, corin, guard = fight["gm"], fight["encounter"], fight["corin"], fight["guard"]
    offered = {one["name"]: one["id"] for one in _options(fight, corin)["actions"]}
    # The Guard's Dexterity is 12 (+1): a 3 on its save totals 4, under the DC; the d8 rolls 5.
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 3 if sides == 20 else 5)
    flame = _run(RPGCombatExtension.take_combat_action(gm, encounter, corin["id"], offered["Sacred Flame"], target_ids=[guard["id"]]))
    assert (flame["save_ability"], flame["save_dc"], flame["saved"]) == ("dexterity", 12, False)
    assert (flame["roll"], flame["total"], flame["damage"], flame["hit"]) == (3, 4, 5, True)
    assert flame["target_hp"] == _options(fight, guard)["hp_max"] - 5
    # Next round: Fire Bolt, a natural 20, a Critical Hit (2d10 at 10 each) that drops the guard.
    while not _options(fight, corin)["action_available"]:
        _run(RPGCombatExtension.next_turn(gm, encounter))
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 20 if sides == 20 else 10)
    bolt = _run(RPGCombatExtension.take_combat_action(gm, encounter, corin["id"], offered["Fire Bolt"], target_ids=[guard["id"]]))
    assert (bolt["hit"], bolt["critical"], bolt["damage"], bolt["saved"]) == (True, True, 20, None)
    assert bolt["target_defeated"] is True and bolt["encounter_ended"] is True



def test_filling_an_authored_sheet_adds_the_spells_its_note_names(server: TestClient, fight: dict[str, Any]) -> None:
    """A vault pregen keeps its own scores (fill); the spells its note names, which it lacks, are added."""
    from zephyrex.extensions.rpg_traits.BLL_RPGTraits import PersonTraitManager, TraitManager
    from zephyrex.lib.Environment import env

    registry = server.app.state.model_registry  # type: ignore[attr-defined]
    traits = TraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    rows = PersonTraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    # Another wizard, her sheet authored by hand: Intelligence 17, and no spells.
    mirelle = rows.create(person_id=fight["mirelle"]["id"], trait_id=fight["intelligence"], value=17.0)
    filled = _run(RPGBuilderExtension.build_pregen(fight["gm"], fight["mirelle"]["id"], fill=True))["pregen"]
    assert filled["built"], filled
    held = {str(row.trait_id): row for row in rows.list(person_id=fight["mirelle"]["id"])}
    names = {one.name for one in traits.list() if str(one.id) in held}
    assert {"Fire Bolt", "Sacred Flame"} <= names, "the spells it lacked are added"
    assert held[str(mirelle.trait_id)].value == 17.0, "its authored score is kept"
