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
from fastapi import HTTPException
from fastapi.testclient import TestClient
from zephyrex.extensions.rpg_builder.EXT_RPGBuilder import RPGBuilderExtension
from zephyrex.extensions.rpg_combat import BLL_RPGCombat
from zephyrex.extensions.rpg_combat.EXT_RPGCombat import RPGCombatExtension
from zephyrex.extensions.rpg_combat.Recovery import recovery_for
from zephyrex.extensions.rpg_modules.Install import install
from zephyrex.extensions.rpg_systems.EXT_RPGSystems import RPGSystemsExtension
from zephyrex.testing.factories import create_user

from vtt_app import create

KINDS = {
    "types": {"race": "species", "background": "background", "class": "class", "subclass": "subclass", "spell": "spell"},
    "fields": {"feat": {"path": ["type", "value"], "map": {"class": "class-feature", "race": "species-trait", "feat": "feat"}, "default": "feat"}},
}
WIZARD = "Compendium.dnd5e.classes24.Item.phbwzdWizard0000"
ARCANE_RECOVERY = "Compendium.dnd5e.classes24.Item.phbwzdArcaneReco"
MAGIC_MISSILE_TEXT = (
    "<p>You create three glowing darts of magical force. Each dart strikes a creature of your choice that you can see within range. "
    "A dart deals 1d4 + 1 Force damage to its target. The darts all strike simultaneously, and you can direct them to hit one "
    "creature or several.</p><p><strong>Using a Higher-Level Spell Slot.</strong> The spell creates one more dart for each spell "
    "slot level above 1.</p><p>[[2 + @item.level]]{Level [[lookup @item.level]] darts}</p>"
)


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
        _document(WIZARD, "Wizard", "class", {"identifier": "wizard", "hd": {"denomination": "d6"}, "advancement": [
            {"type": "ItemGrant", "level": 1, "title": "Class Features", "configuration": {"items": [{"uuid": ARCANE_RECOVERY, "optional": False}]}},
        ], "spellcasting": {"progression": "full", "ability": "int"}}),
        # As the public document states it: one use, back on a Long Rest.
        _document(ARCANE_RECOVERY, "Arcane Recovery", "feat", {
            "type": {"value": "class"}, "uses": {"max": "1", "spent": 0, "recovery": [{"period": "lr", "type": "recoverAll"}]},
        }),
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
        _document("Compendium.dnd5e.spells24.Item.phbsplBurningHan", "Burning Hands", "spell", {
            "level": 1, "range": {"units": "self"}, "activities": {"a1": {
                "type": "save", "save": {"ability": ["dex"]},
                "damage": {"onSave": "half", "parts": [{"number": 3, "denomination": 6, "types": ["fire"], "scaling": {"mode": "whole", "number": 1}}]},
            }},
        }, pack="spells24"),
        _document("Compendium.dnd5e.spells24.Item.phbsplHealingWor", "Healing Word", "spell", {
            "level": 1, "range": {"units": "ft", "value": "60"}, "activities": {"a1": {
                "type": "heal", "healing": {"number": 2, "denomination": 4, "bonus": "@mod", "types": ["healing"], "scaling": {"mode": "whole", "number": 2}},
            }},
        }, pack="spells24"),
        # As dev's module record holds it (Zephyrex RPG, 2026-12-08): the darts are counted in its text only.
        _document("Compendium.dnd5e.spells24.Item.phbsplMagicMissi", "Magic Missile", "spell", {
            "level": 1, "range": {"units": "ft", "value": "120"},
            "description": {"value": MAGIC_MISSILE_TEXT},
            "activities": {"a1": {
                "type": "damage", "damage": {"parts": [{"number": 1, "denomination": 4, "bonus": "1", "types": ["force"], "scaling": {"mode": "", "number": 1}}]},
            }},
        }, pack="spells24"),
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
        description="Level 1 Human Wizard, Sage background (SRD 5.2.1). Cantrips: Fire Bolt, Sacred Flame, Frost Fingers. Prepared: Burning Hands, Healing Word, Magic Missile. An academy dropout.",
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
    return {
        "gm": str(gm.id), "built": built, "corin": corin, "guard": guard, "encounter": encounter, "mirelle": mirelle, "intelligence": intelligence,
        "campaign": campaign, "gm_user": gm, "registry": registry,
    }


def _options(fight: dict[str, Any], person: dict[str, Any]) -> dict[str, Any]:
    return _run(RPGCombatExtension.combat_options(fight["gm"], fight["encounter"], person["id"]))


def test_a_pregens_note_names_its_spells_and_the_builder_grants_them(fight: dict[str, Any]) -> None:
    built = fight["built"]
    assert built["built"], built
    assert {"Fire Bolt", "Sacred Flame"} <= set(built["features"])
    details = [gap["detail"] for gap in built["gaps"]]
    assert "No spell called 'Frost Fingers' in the srd5e module" in details, "a name the module lacks is a gap, not a guess"
    assert not any("spell slots" in detail for detail in details), "slots follow from the class and level now"


def test_the_wizard_is_offered_his_cantrips_with_his_weapons(fight: dict[str, Any]) -> None:
    offered = {one["name"]: one for one in _options(fight, fight["corin"])["actions"]}
    bolt, flame = offered["Fire Bolt"], offered["Sacred Flame"]
    assert (bolt["kind"], bolt["needs_target"], bolt["targets"]) == ("spell", True, [fight["guard"]["id"]])
    # The SRD's Standard Array for a Wizard: Intelligence 15 (+2), and a level 1 Proficiency Bonus of 2.
    assert bolt["summary"] == "spell attack +4, 1d10 fire; range 120 ft"
    assert flame["summary"] == "dexterity save DC 12, 1d8 radiant; range 60 ft"
    # And what each can bring before it is cast (Zephyrex RPG, 2026-12-13): Fire Bolt rolls against the
    # Guard's AC 16; Sacred Flame is the Guard's Dexterity save (+1) against DC 12.
    guard = fight["guard"]["id"]
    assert bolt["outcomes"][guard]["hit_at"] == "AC 16: a total of 16 or more hits (+4 to hit: a d20 of 12 or more)"
    assert bolt["outcomes"][guard]["on_crit"] == "A natural 20 hits whatever the total, and the damage dice roll 2 times: 2d10 fire damage"
    assert flame["outcomes"][guard] == {
        "target_ac": None,
        "hit_at": "DC 12 Dexterity saving throw: the target saves on a total of 12 or more (+1: a d20 of 11 or more)",
        "on_hit": "On a failed save: 1d8 radiant damage",
        "on_miss": "On a successful save: no damage",
        "on_crit": None,
        "on_fumble": None,
        "save_dc": 12,
    }


def test_each_action_says_whether_it_heals_or_harms(fight: dict[str, Any]) -> None:
    """Zephyrex RPG, scen208: an AI-run cleric cast Cure Wounds on the party's foe, since a heal and a
    harmful spell both came as kind "spell". Each action now says what it does when it resolves."""
    offered = {one["name"]: one for one in _options(fight, fight["corin"])["actions"]}
    assert offered["Healing Word"]["resolves"] == "heal"
    assert {offered[name]["resolves"] for name in ("Fire Bolt", "Sacred Flame", "Burning Hands", "Magic Missile")} == {"damage"}
    assert {one["resolves"] for one in offered.values() if one["kind"] == "attack"} == {"damage"}, "weapons harm"
    unarmed = [one for one in offered.values() if one["kind"] == "unarmed"]
    assert unarmed and all(one["resolves"] is None for one in unarmed), "a grapple or a shove does neither"


def test_combat_options_reads_only_the_traits_a_sheet_holds(fight: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """The operator, 2026-12-14: "Fix the trait table problem". combat_options read the system's whole
    trait table (every template and every installed spell; about 4.7K rows on dev) and dice's sheet
    reads listed a person's rows once per trait. Now each read names its traits: the sheet's own, by id."""
    from zephyrex.extensions.rpg_traits.BLL_RPGTraits import PersonTraitManager, TraitManager

    registry = fight["registry"]
    whole = len(list(TraitManager.trusted(registry).list(game_system_id=fight["campaign"]["game_system_id"])))
    held = len(list(PersonTraitManager.trusted(registry).list(person_id=fight["corin"]["id"])))
    seen: dict[str, list[Any]] = {"traits": [], "rows": []}
    for manager, key in ((TraitManager, "traits"), (PersonTraitManager, "rows")):

        def listed(self: Any, *args: Any, _original: Any = manager.list, _key: str = key, **kwargs: Any) -> Any:
            found = list(_original(self, *args, **kwargs) or [])
            seen[_key].append(len(found) if _key == "traits" else sorted(kwargs))
            return found

        monkeypatch.setattr(manager, "list", listed)
    offered = {one["name"] for one in _options(fight, fight["corin"])["actions"]}
    assert {"Fire Bolt", "Sacred Flame"} <= offered, "the same actions"
    assert whole > held + 3 and max(seen["traits"]) <= held + 3, (max(seen["traits"]), held, whole)
    assert not any("trait_id" in one for one in seen["rows"]), "no sheet read per trait"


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



def test_out_of_a_fight_a_character_lists_its_spells_slots_features_and_tools(server: TestClient, fight: dict[str, Any]) -> None:
    """The operator, 2026-12-14: "I used "healing touch" which doesn't exist. I think we need an actual
    spell and ability menus in the actions bar." person_actions lists what the sheet holds, and only
    that: every spell (castable now or not, what the server would apply), the slots left, the features
    and the tools."""
    got = _run(RPGCombatExtension.person_actions(fight["gm"], fight["corin"]["id"]))
    spells = {one["name"]: one for one in got["spells"]}
    assert set(spells) == {"Fire Bolt", "Sacred Flame", "Burning Hands", "Healing Word", "Magic Missile"}, "on the sheet; no Healing Touch"
    assert [one["level"] for one in got["spells"]] == sorted(one["level"] for one in got["spells"]), "cantrips first"
    bolt, word = spells["Fire Bolt"], spells["Healing Word"]
    assert (bolt["level"], bolt["castable"], bolt["resolves"], bolt["range"]) == (0, True, "damage", "120 ft")
    assert (word["level"], word["castable"], word["slot_levels"], word["resolves"]) == (1, True, [1], "heal")
    # A level 1 Wizard: two 1st-level slots, none spent yet in this fight's tests.
    assert got["slots"] == {"1": {"max": 2, "left": 2}} and got["pact"] is None
    # The fight they're in, if it isn't over (an earlier test's cantrip may have ended the fixture's).
    current = _run(RPGCombatExtension.current_encounter(fight["gm"], fight["campaign"]["id"]))
    assert got["encounter_id"] == (None if current is None else current["id"]), "its turn's choices are combat_options'"
    tools = {one["slug"]: one for one in got["tools"]}
    assert tools["thieves-tools"] == {"slug": "thieves-tools", "name": "Thieves' Tools", "ability": "dexterity", "proficient": False}
    assert {one["name"]: one["uses"] for one in got["features"]} == {"Arcane Recovery": {"max": 1, "left": 1, "recovers": {"long": "all"}}}
    stranger = create_user(server)
    with pytest.raises(HTTPException) as refused:
        _run(RPGCombatExtension.person_actions(str(stranger.id), fight["corin"]["id"]))
    assert refused.value.status_code == 404, "someone else's character answers as one that isn't there"


def test_a_limited_feature_is_spent_and_comes_back_on_its_rest(server: TestClient, fight: dict[str, Any]) -> None:
    """The operator, 2026-12-22: features_spent, refilled by rests per recharge."""
    gm, campaign = fight["gm"], fight["campaign"]
    ilse = _create(
        server, fight["gm_user"], "person", name="Ilse Marrow", kind="pc", campaign_id=campaign["id"],
        description="Level 1 Human Wizard, Sage background (SRD 5.2.1). Cantrips: Fire Bolt, Sacred Flame.",
    )
    assert _run(RPGBuilderExtension.build_pregen(gm, ilse["id"]))["pregen"]["built"]

    def left() -> int:
        listed = {one["slug"]: one["uses"] for one in _run(RPGCombatExtension.person_actions(gm, ilse["id"]))["features"]}
        return int(listed["arcane-recovery"]["left"])

    used = _run(RPGCombatExtension.use_feature(gm, ilse["id"], "arcane-recovery"))
    assert (used["used"], used["uses"]["left"], left()) == (1, 0, 0)
    for who, feature, status in ((gm, "arcane-recovery", 422), (gm, "second-wind", 422), (str(create_user(server).id), "arcane-recovery", 404)):
        with pytest.raises(HTTPException) as refused:
            _run(RPGCombatExtension.use_feature(who, ilse["id"], feature))
        assert refused.value.status_code == status
    # A chat fork's blob keeps it: used, exported, rested, restored to used.
    saved = _run(RPGCombatExtension.export_state(gm, campaign["id"]))
    recovery = recovery_for(fight["registry"], gm, campaign["id"])
    recovery.rest(ilse["id"], "short")
    assert left() == 0, "a Short Rest gives this one nothing"
    recovery.rest(ilse["id"], "long")
    assert left() == 1
    _run(RPGCombatExtension.restore_state(gm, campaign["id"], saved))
    assert left() == 0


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


def test_levelled_spells_spend_slots_heal_and_come_back_on_a_long_rest(server: TestClient, fight: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """A level 1 Wizard has two 1st-level slots (the pack's full-caster table): each levelled spell
    cast spends one; with none left they aren't offered; a Long Rest gives them back."""
    gm, corin, campaign = fight["gm"], fight["corin"], fight["campaign"]
    guard = _create(server, fight["gm_user"], "person", name="Dockhand", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(gm, guard["id"], "guard"))
    _create(server, fight["gm_user"], "disposition", person_id=guard["id"], target_kind="party", attitude="hostile", is_default=True)
    # The guard is proficient in Dexterity saving throws (rpg_traits 008), with a Proficiency Bonus of 2.
    from zephyrex.extensions.rpg_traits.BLL_RPGTraits import PersonTraitManager, TraitManager
    from zephyrex.lib.Environment import env

    registry = server.app.state.model_registry  # type: ignore[attr-defined]
    templates = TraitManager(requester_id=env("ROOT_ID"), model_registry=registry)

    def template(kind: str, slug: str) -> str:
        return str(next(one for one in templates.list(kind=kind, slug=slug) if one.campaign_id is None).id)

    sheet = PersonTraitManager(requester_id=env("ROOT_ID"), model_registry=registry)
    sheet.create(person_id=guard["id"], trait_id=template("save", "dexterity-save"), rank=1)
    if not any(str(row.trait_id) == template("resource", "proficiency-bonus") for row in sheet.list(person_id=guard["id"])):
        sheet.create(person_id=guard["id"], trait_id=template("resource", "proficiency-bonus"), value=2.0)
    encounter = _run(RPGCombatExtension.start_encounter(gm, campaign["id"], person_ids=[corin["id"], guard["id"]]))["id"]

    def options() -> dict[str, Any]:
        return {one["name"]: one for one in _run(RPGCombatExtension.combat_options(gm, encounter, corin["id"]))["actions"]}

    def corins_turn() -> None:
        while not _run(RPGCombatExtension.combat_options(gm, encounter, corin["id"]))["action_available"]:
            _run(RPGCombatExtension.next_turn(gm, encounter))

    offered = options()
    assert offered["Magic Missile"]["summary"] == "never misses, 3d4+3 force; range 120 ft (level 1, slot 1)", "three darts, by its text"
    hands, word = offered["Burning Hands"], offered["Healing Word"]
    assert (hands["slot_levels"], word["slot_levels"]) == ([1], [1])
    assert corin["id"] in word["targets"], "healing may be cast on oneself"
    corins_turn()
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 2)
    burnt = _run(RPGCombatExtension.take_combat_action(gm, encounter, corin["id"], hands["id"], target_ids=[guard["id"]]))
    assert (burnt["slot_level"], burnt["saved"], burnt["damage"]) == (1, False, 6), "3d6 at 2 each; the guard's save of 2 + 1 + 2 misses DC 12"
    assert {"step": "save_proficiency", "value": 2} in burnt["steps"], "proficient in Dexterity saves: the Proficiency Bonus is added"
    assert burnt["total"] == 2 + 1 + 2
    corins_turn()
    sheet = _run(RPGCombatExtension.combat_options(gm, encounter, corin["id"]))
    healed = _run(RPGCombatExtension.take_combat_action(gm, encounter, corin["id"], word["id"], target_ids=[corin["id"]]))
    assert healed["slot_level"] == 1 and healed["damage_roll"]["total"] == 6, "2d4 at 2 each, plus Int +2"
    assert healed["target_hp"] == sheet["hp_max"], "never above the maximum"
    # Zephyrex RPG's scen301: healed is what was restored, not the roll.
    assert healed["healed"] == min(6, sheet["hp_max"] - sheet["hp"])
    corins_turn()
    spent = options()
    assert not {"Burning Hands", "Healing Word", "Magic Missile"} & set(spent) and "Fire Bolt" in spent, "both slots spent: cantrips only"
    with pytest.raises(HTTPException) as refused:
        _run(RPGCombatExtension.take_combat_action(gm, encounter, corin["id"], hands["id"], target_ids=[guard["id"]]))
    assert refused.value.status_code == 422
    _run(RPGCombatExtension.end_encounter(gm, encounter))
    _run(RPGCombatExtension.rest(gm, campaign["id"], [corin["id"]], "long"))
    again = _run(RPGCombatExtension.start_encounter(gm, campaign["id"], person_ids=[corin["id"], guard["id"]]))["id"]
    back = {one["name"]: one for one in _run(RPGCombatExtension.combat_options(gm, again, corin["id"]))["actions"]}
    assert {"Burning Hands", "Healing Word"} <= set(back), "a Long Rest restores the slots"
    # Magic Missile never misses: three darts of 1d4 + 1, no attack roll and no save.
    while not _run(RPGCombatExtension.combat_options(gm, again, corin["id"]))["action_available"]:
        _run(RPGCombatExtension.next_turn(gm, again))
    darts = _run(RPGCombatExtension.take_combat_action(gm, again, corin["id"], back["Magic Missile"]["id"], target_ids=[guard["id"]]))
    assert (darts["hit"], darts["slot_level"], darts["damage"], darts["saved"], darts["save_dc"]) == (True, 1, 9, None, None), "3 × (2 + 1)"


def test_out_of_a_fight_a_spell_on_the_sheet_is_cast_its_slot_spent_and_its_effect_kept(fight: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """The operator, 2026-12-14: "Both recommended options. Same for a spell I don't have, unless in
    dynamic character mode." cast_spell casts a spell the sheet holds outside a fight: the slot is
    spent, a save spell's damage and a heal land on the target's lasting hit points, a spell the
    sheet lacks is refused (nothing rolled), and the result is take_combat_action's shape."""
    gm, corin, campaign = fight["gm"], fight["corin"], fight["campaign"]
    current = _run(RPGCombatExtension.current_encounter(gm, campaign["id"]))
    if current is not None:
        _run(RPGCombatExtension.end_encounter(gm, current["id"]))
    # Up and rested first: the fights before may have left him at 0, and a rest needs 1 hit point.
    from zephyrex.extensions.rpg_combat.Recovery import recovery_for

    recovery_for(fight["registry"], gm, campaign["id"]).set_hp(corin["id"], 999)
    rested = _run(RPGCombatExtension.rest(gm, campaign["id"], [corin["id"]], "long"))
    assert not rested["rested"][0].get("refused"), rested
    menu = _run(RPGCombatExtension.person_actions(gm, corin["id"]))
    slug = {one["name"]: one["slug"] for one in menu["spells"]}
    assert menu["encounter_id"] is None and menu["slots"]["1"]["left"] == 2, menu["slots"]

    with pytest.raises(HTTPException) as refused:
        _run(RPGCombatExtension.cast_spell(gm, corin["id"], "healing-touch", target_ids=[corin["id"]]))
    assert refused.value.status_code == 422 and "person_actions" in str(refused.value.detail)
    with pytest.raises(HTTPException) as refused:
        _run(RPGCombatExtension.cast_spell(gm, corin["id"], slug["Fire Bolt"], slot_level=1, target_ids=[fight["guard"]["id"]]))
    assert refused.value.status_code == 422, "a cantrip takes no slot"

    # Sacred Flame on himself, every die at 1: the Dexterity save fails, 1 radiant damage stays.
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 1)
    before = _run(RPGCombatExtension.person_actions(gm, corin["id"]))
    flame = _run(RPGCombatExtension.cast_spell(gm, corin["id"], slug["Sacred Flame"], target_ids=[corin["id"]]))
    assert (flame["encounter_id"], flame["action_id"], flame["slot_level"], flame["saved"], flame["damage"]) == (None, f"spell:{slug['Sacred Flame']}", None, False, 1)
    assert flame["save_dc"] == 12 and flame["steps"][0] == {"step": "cast", "spell": slug["Sacred Flame"], "slot": None, "applied": "save"}
    hurt = flame["target_hp"]
    # Healing Word on himself: a 1st-level slot spent, the heal kept, never above his maximum.
    word = _run(RPGCombatExtension.cast_spell(gm, corin["id"], slug["Healing Word"], target_ids=[corin["id"]]))
    assert (word["slot_level"], word["hit"], word["damage"]) == (1, True, 0) and word["healed"] >= 1
    assert word["target_hp"] == min(hurt + word["healed"], hurt + 1), "back to his maximum at most"
    after = _run(RPGCombatExtension.person_actions(gm, corin["id"]))
    assert after["slots"]["1"]["left"] == before["slots"]["1"]["left"] - 1

    # In a running fight the menu names it, and a spell is cast there (take_combat_action), not here.
    started = _run(RPGCombatExtension.start_encounter(gm, campaign["id"], person_ids=[corin["id"], fight["guard"]["id"]]))
    assert _run(RPGCombatExtension.person_actions(gm, corin["id"]))["encounter_id"] == started["id"]
    with pytest.raises(HTTPException) as refused:
        _run(RPGCombatExtension.cast_spell(gm, corin["id"], slug["Healing Word"], target_ids=[corin["id"]]))
    assert refused.value.status_code == 422 and "take_combat_action" in str(refused.value.detail)
    _run(RPGCombatExtension.end_encounter(gm, started["id"]))
    _run(RPGCombatExtension.rest(gm, campaign["id"], [corin["id"]], "long"))
