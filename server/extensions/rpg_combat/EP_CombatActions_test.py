# SPDX-License-Identifier: AGPL-3.0-or-later
"""combat_options and take_combat_action against a real server under the srd-5e pack: a fighter with a
longsword and a Guard built by npc_sheet (its Spear, hit points, AC and Proficiency Bonus) fight;
each is offered only its own attacks and the other as a hostile target, an attack resolves on the
server and takes the damage from the target's hit points, a second action in a turn and a second
reaction in a round are refused, as is anything not offered, and only the GM may ask."""

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from zephyrex.extensions.rpg_builder.EXT_RPGBuilder import RPGBuilderExtension
from zephyrex.extensions.rpg_combat.EXT_RPGCombat import RPGCombatExtension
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


def _template(server: TestClient, user: Any, system_id: str, slug: str) -> str:
    response = server.get("/v1/trait", params={"slug": slug, "game_system_id": system_id}, headers=_headers(user))
    assert response.status_code == 200, response.text
    found = response.json()["traits"]
    assert len(found) == 1, found
    return str(found[0]["id"])


def _run(call: Any) -> Any:
    return asyncio.run(call)


@pytest.fixture(scope="module")
def fight(server: TestClient) -> dict[str, Any]:
    return _new_fight(server)


def _new_fight(server: TestClient) -> dict[str, Any]:
    gm, player = create_user(server), create_user(server)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    system_id = systems["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="Split Antler", user_id=gm.id, game_system_id=system_id)
    brann = _create(server, gm, "person", name="Brann", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, field, value in (
        ("strength", "value", 16), ("dexterity", "value", 14), ("hit-points", "value", 12),
        ("proficiency-bonus", "value", 2), ("longsword", None, None),
    ):
        fields = {field: value} if field else {}
        _create(server, gm, "person_trait", person_id=brann["id"], trait_id=_template(server, gm, system_id, slug), **fields)
    guard = _create(server, gm, "person", name="Holt", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), guard["id"], "guard"))
    # The guard's stance is the wiki's: a default disposition, hostile toward the party.
    _create(server, gm, "disposition", person_id=guard["id"], target_kind="party", attitude="hostile", is_default=True)
    started = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[brann["id"], guard["id"]]))
    assert started["status"] == "running", started
    return {"gm": gm, "player": player, "encounter": started, "brann": brann, "guard": guard}


def _options(fight: dict[str, Any], person: dict[str, Any]) -> dict[str, Any]:
    return _run(RPGCombatExtension.combat_options(str(fight["gm"].id), fight["encounter"]["id"], person["id"]))


def test_each_is_offered_its_own_attacks_and_the_other_as_a_hostile_target(fight: dict[str, Any]) -> None:
    brann, guard = _options(fight, fight["brann"]), _options(fight, fight["guard"])
    assert [(one["id"], one["kind"], one["needs_target"]) for one in brann["actions"]] == [
        ("attack:longsword", "attack", True),
        ("attack:unarmed-strike", "attack", True),
        ("attack:improvised-weapon", "attack", True),
        ("unarmed:grapple", "unarmed", True),
        ("unarmed:shove-prone", "unarmed", True),
        ("unarmed:shove-push", "unarmed", True),
    ]
    assert brann["actions"][0]["summary"].startswith("+5 to hit, 1d8+3 slashing")
    assert [(one["person_id"], one["hostile"]) for one in brann["targets"]] == [(fight["guard"]["id"], True)]
    assert [one["id"] for one in guard["actions"] if one["kind"] == "attack"] == ["attack:spear", "attack:unarmed-strike", "attack:improvised-weapon"] and guard["hp_max"] == 11
    assert guard["actions"][0]["summary"].startswith("+3 to hit, 1d6+1 piercing"), "the Guard: STR 13, PB 2 at CR 1/8"
    # Any creature can make an Unarmed Strike (Rules Glossary): 1 + Strength modifier bludgeoning,
    # proficient (Zephyrex RPG's run101, 2026-12-05: "punches the stranger" had nothing to match).
    assert brann["actions"][1]["name"] == "Unarmed Strike"
    assert brann["actions"][1]["summary"].startswith("+5 to hit, 1+3 bludgeoning")
    assert guard["actions"][1]["summary"].startswith("+3 to hit, 1+1 bludgeoning")
    # And an Improvised Weapon (Rules Glossary): 1d4 plus the modifier, thrown 20/60 ft, never the
    # Proficiency Bonus (Zephyrex RPG, scen292: a hurled stool resolved as a Mace).
    assert brann["actions"][2]["name"] == "Improvised Weapon"
    assert brann["actions"][2]["summary"] == "+3 to hit, 1d4+3; melee, or thrown 20/60 ft", brann["actions"][2]["summary"]
    assert brann["reach"] == "unchecked" and brann["reaction"] == {"available": True, "trigger": None}
    assert [brann["turn"], guard["turn"]].count(True) == 1


def test_an_attack_resolves_and_its_damage_comes_off_the_targets_hit_points(fight: dict[str, Any]) -> None:
    gm, encounter = str(fight["gm"].id), fight["encounter"]["id"]
    acting, other = (fight["brann"], fight["guard"]) if _options(fight, fight["brann"])["turn"] else (fight["guard"], fight["brann"])
    action = _options(fight, acting)["actions"][0]["id"]
    before = _options(fight, other)["hp_max"]
    result = _run(RPGCombatExtension.take_combat_action(gm, encounter, acting["id"], action, target_ids=[other["id"]]))
    assert result["target_ac"] == (16 if other is fight["guard"] else 12)
    assert result["hit"] == (result["critical"] or (result["roll"] != 1 and result["total"] >= result["target_ac"]))
    if result["hit"]:
        assert result["target_hp"] == max(0, before - result["damage"])
    else:
        assert (result["damage"], result["target_hp"]) == (0, before)
    assert _options(fight, acting)["action_available"] is False
    with pytest.raises(HTTPException) as again:
        _run(RPGCombatExtension.take_combat_action(gm, encounter, acting["id"], action, target_ids=[other["id"]]))
    assert again.value.status_code == 422 and "already taken" in again.value.detail["message"]
    # Off its turn, the other may answer with its reaction, once a round.
    answer = _options(fight, other)["actions"][0]["id"]
    if not _options(fight, other)["hp"] == 0:
        _run(RPGCombatExtension.take_combat_action(gm, encounter, other["id"], answer, target_ids=[acting["id"]], use_reaction=True))
        assert _options(fight, other)["reaction"]["available"] is False
        with pytest.raises(HTTPException) as twice:
            _run(RPGCombatExtension.take_combat_action(gm, encounter, other["id"], answer, target_ids=[acting["id"]], use_reaction=True))
        assert "reaction is already used" in twice.value.detail["message"]


def test_anything_not_offered_is_refused_and_only_the_gm_asks(fight: dict[str, Any]) -> None:
    gm, encounter = str(fight["gm"].id), fight["encounter"]["id"]
    with pytest.raises(HTTPException) as unknown:
        _run(RPGCombatExtension.take_combat_action(gm, encounter, fight["brann"]["id"], "attack:greataxe", target_ids=[fight["guard"]["id"]], use_reaction=True))
    assert unknown.value.status_code == 422 and "combat_options lists them" in unknown.value.detail["message"]
    with pytest.raises(HTTPException) as player:
        _run(RPGCombatExtension.combat_options(str(fight["player"].id), encounter, fight["brann"]["id"]))
    assert player.value.status_code == 404


def test_stances_come_from_each_ones_dispositions_and_change_mid_fight(server: TestClient, fight: dict[str, Any]) -> None:
    """The operator: "Combat sides should be based on character disposition not blanket red team and
    blue team". A foe hostile to the party on record is an enemy, and hostility runs both ways; a
    bystander with nothing on record stays neutral, not an enemy, and is an open choice; a betrayal
    and a surrender change it mid-fight."""
    gm = str(fight["gm"].id)
    campaign_id = fight["brann"]["campaign_id"]
    hesk = _create(server, fight["gm"], "person", name="Old Hesk", kind="npc", campaign_id=campaign_id)
    drowned = _create(server, fight["gm"], "person", name="The drowned thing", kind="npc", campaign_id=campaign_id)
    _create(server, fight["gm"], "disposition", person_id=drowned["id"], target_kind="party", attitude="enraged", is_default=True)
    started = _run(RPGCombatExtension.start_encounter(gm, campaign_id, person_ids=[fight["brann"]["id"], hesk["id"], drowned["id"]]))
    stances = {one["name"]: (one["disposition"], one["hostile_to"]) for one in started["combatants"]}
    assert stances["The drowned thing"] == ("hostile", [fight["brann"]["id"]])
    assert stances["Old Hesk"] == ("neutral", []) and stances["Brann"][0] == "friendly"
    assert {one["name"] for one in started["open_choices"]} == {"Old Hesk"}
    assert started["open_choices"][0]["options"] == ["friendly", "neutral", "hostile"]

    def targets() -> dict[str, bool]:
        seen = _run(RPGCombatExtension.combat_options(gm, started["id"], fight["brann"]["id"]))
        return {one["name"]: one["hostile"] for one in seen["targets"]}

    assert targets() == {"Old Hesk": False, "The drowned thing": True}
    # Hesk turns on Brann; the drowned thing yields.
    turned = _run(RPGCombatExtension.set_disposition(gm, started["id"], hesk["id"], disposition="hostile", hostile_to=[fight["brann"]["id"]]))
    assert {one["name"]: one["disposition"] for one in turned["combatants"]}["Old Hesk"] == "hostile"
    _run(RPGCombatExtension.set_disposition(gm, started["id"], drowned["id"], disposition="neutral", hostile_to=[]))
    assert targets() == {"Old Hesk": True, "The drowned thing": False}
    with pytest.raises(HTTPException) as wrong:
        _run(RPGCombatExtension.set_disposition(gm, started["id"], hesk["id"], disposition="red team"))
    assert wrong.value.status_code == 422 and "friendly, neutral or hostile" in wrong.value.detail["message"]
    with pytest.raises(HTTPException) as player:
        _run(RPGCombatExtension.set_disposition(str(fight["player"].id), started["id"], hesk["id"], disposition="hostile"))
    assert player.value.status_code == 404


def test_attacking_someone_who_isnt_an_enemy_makes_them_enemies_both_ways(server: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Zephyrex RPG, scen199: a player character stabbed a neutral NPC, and on the NPC's turns its
    combat_options never named the attacker as a hostile target, so it never fought back. The first
    blow makes the two enemies, both ways, and says so; a blow between enemies changes nothing."""
    fight = _new_fight(server)
    gm = str(fight["gm"].id)
    brann, guard = fight["brann"], fight["guard"]
    brakka = _create(server, fight["gm"], "person", name="Brakka", kind="npc", campaign_id=brann["campaign_id"])
    _run(RPGBuilderExtension.npc_sheet(gm, brakka["id"], "guard"))
    _run(RPGCombatExtension.end_encounter(gm, fight["encounter"]["id"]))
    started = _run(RPGCombatExtension.start_encounter(gm, brann["campaign_id"], person_ids=[brann["id"], guard["id"], brakka["id"]]))
    encounter = started["id"]

    def options(person: dict[str, Any]) -> dict[str, Any]:
        return _run(RPGCombatExtension.combat_options(gm, encounter, person["id"]))

    def hostile(person: dict[str, Any]) -> dict[str, bool]:
        return {one["name"]: one["hostile"] for one in options(person)["targets"]}

    assert hostile(brakka) == {"Brann": False, "Holt": False}
    assert hostile(brann)["Brakka"] is False
    while not options(brann)["turn"]:
        _run(RPGCombatExtension.next_turn(gm, encounter))
    # A hit for 4 of the guard's 11: by real dice 1d8+3 or a critical can down Brakka, and a downed
    # combatant is nobody's target, so the stance asked for below would have no row (lq17).
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 15 if sides == 20 else 1)
    blow = _run(RPGCombatExtension.take_combat_action(gm, encounter, brann["id"], "attack:longsword", target_ids=[brakka["id"]]))
    assert blow["hit"] is True and blow["target_hp"] == 7, blow
    assert blow["provoked"] is True
    assert hostile(brakka) == {"Brann": True, "Holt": False}
    assert hostile(brann)["Brakka"] is True
    stances = {one["name"]: one["hostile_to"] for one in _run(RPGCombatExtension.encounter_order(gm, encounter))["combatants"]}
    assert brakka["id"] in stances["Brann"]
    if options(brakka)["hp"]:
        answer = _run(RPGCombatExtension.take_combat_action(gm, encounter, brakka["id"], "attack:spear", target_ids=[brann["id"]], use_reaction=True))
        assert answer["provoked"] is False


def test_a_natural_20_always_hits_and_crits_and_a_natural_1_always_misses(server: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The operator, 2026-11-26: "There's also no natural 20 mechanic implemented for DnD". The SRD's
    attack roll: a natural 20 hits whatever the AC, a Critical Hit; a natural 1 misses whatever the
    total; the result reports the natural die."""
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    fight = _new_fight(server)
    gm, encounter = str(fight["gm"].id), fight["encounter"]["id"]
    acting, other = (fight["brann"], fight["guard"]) if _options(fight, fight["brann"])["turn"] else (fight["guard"], fight["brann"])
    action = _options(fight, acting)["actions"][0]["id"]
    faces = iter([20, 1, 1, 1, 1, 1, 1, 1, 1, 1])
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: next(faces) if sides == 20 else 1)
    hit = _run(RPGCombatExtension.take_combat_action(gm, encounter, acting["id"], action, target_ids=[other["id"]]))
    assert (hit["roll"], hit["natural_roll"], hit["hit"], hit["critical"]) == (20, 20, True, True)
    answer = _options(fight, other)["actions"][0]["id"]
    if _options(fight, other)["hp"] != 0:
        miss = _run(RPGCombatExtension.take_combat_action(gm, encounter, other["id"], answer, target_ids=[acting["id"]], use_reaction=True))
        assert (miss["roll"], miss["natural_roll"], miss["hit"], miss["damage"]) == (1, 1, False, 0)


def test_a_named_story_weapon_attacks_as_its_srd_base(server: TestClient) -> None:
    """Vault Author Atomic DnD, 2026-12-07: Grull's Morningstar is a story item with its own note,
    whose base_item is the SRD Morningstar. Its name matches no pack weapon, so it fights as its base
    (the wiki's base_name); an item with neither a matching name nor a base gives no attack."""
    gm = create_user(server)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    system_id = systems["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="Bugbear Den", user_id=gm.id, game_system_id=system_id)
    grull = _create(server, gm, "person", name="Grull", kind="npc", campaign_id=campaign["id"])
    for slug, value in (("strength", 15), ("hit-points", 20), ("proficiency-bonus", 2)):
        _create(server, gm, "person_trait", person_id=grull["id"], trait_id=_template(server, gm, system_id, slug), value=value)
    base = _create(server, gm, "item", name="Morningstar", kind="weapon", campaign_id=campaign["id"])
    named = _create(server, gm, "item", name="Grull's Morningstar", kind="weapon", campaign_id=campaign["id"], base_item_id=base["id"])
    trinket = _create(server, gm, "item", name="Grull's Lucky Tooth", kind="weapon", campaign_id=campaign["id"])
    for item in (named, trinket):
        _create(server, gm, "item_instance", item_id=item["id"], owner_person_id=grull["id"])
    other = _create(server, gm, "person", name="Holt", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), other["id"], "guard"))
    started = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[grull["id"], other["id"]]))
    options = _run(RPGCombatExtension.combat_options(str(gm.id), started["id"], grull["id"]))
    assert [one["id"] for one in options["actions"] if one["kind"] == "attack"] == ["attack:morningstar", "attack:unarmed-strike", "attack:improvised-weapon"], "the named morningstar fights as one"


def test_quiet_rounds_count_full_rounds_since_the_last_attack(server: TestClient) -> None:
    """Zephyrex RPG, 2026-12-07: reading a fight's end from its story lines ended fights early (most
    lines in a fight still on are talk). The order reports quiet_rounds instead: full rounds since
    the last in which anyone attacked. Turns passed without a blow count up; an attack resets it."""
    gm, player = create_user(server), create_user(server)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    system_id = systems["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="Tavern Standoff", user_id=gm.id, game_system_id=system_id)
    pip = _create(server, gm, "person", name="Pip", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, value in (("strength", 16), ("dexterity", 14), ("hit-points", 60), ("proficiency-bonus", 2)):
        _create(server, gm, "person_trait", person_id=pip["id"], trait_id=_template(server, gm, system_id, slug), value=value)
    guard = _create(server, gm, "person", name="Holt", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), guard["id"], "guard"))
    _create(server, gm, "disposition", person_id=guard["id"], target_kind="party", attitude="hostile", is_default=True)
    encounter = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[pip["id"], guard["id"]]))["id"]

    def order() -> dict[str, Any]:
        return _run(RPGCombatExtension.encounter_order(str(gm.id), encounter))

    assert (order()["round"], order()["quiet_rounds"]) == (1, 0), "nothing finished yet"
    for _ in range(4):  # two whole rounds of held turns
        _run(RPGCombatExtension.next_turn(str(gm.id), encounter))
    assert (order()["round"], order()["quiet_rounds"]) == (3, 2)
    assert _run(RPGCombatExtension.current_encounter(str(gm.id), campaign["id"]))["quiet_rounds"] == 2

    # The guard swings at Pip in round 3 (hit or miss): no quiet round, this one or the next.
    if order()["current_combatant_id"] != next(one["id"] for one in order()["combatants"] if one["person_id"] == guard["id"]):
        _run(RPGCombatExtension.next_turn(str(gm.id), encounter))
    offered = _run(RPGCombatExtension.combat_options(str(gm.id), encounter, guard["id"]))
    _run(RPGCombatExtension.take_combat_action(str(gm.id), encounter, guard["id"], offered["actions"][0]["id"], target_ids=[pip["id"]]))
    assert (order()["round"], order()["quiet_rounds"]) == (3, 0)
    while order()["round"] < 5:
        _run(RPGCombatExtension.next_turn(str(gm.id), encounter))
    assert (order()["round"], order()["quiet_rounds"]) == (5, 1), "round 4 went by without a blow"


def test_a_fight_runs_to_its_end_on_abilities_alone_with_a_carried_weapon(server: TestClient) -> None:
    """Zephyrex RPG, 2026-11-29: the suite drives one whole fight per scenario through the VTT. A
    fighter whose only weapon is the greatsword he carries (a wiki item, a built pregen's kit, no
    weapon trait) and a Guard take turns (combat_options, take_combat_action, next_turn) until one
    is down; then end_encounter. The hit points moved and the fight ended."""
    gm, player = create_user(server), create_user(server)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    system_id = systems["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="Goblin Ambush", user_id=gm.id, game_system_id=system_id)
    pip = _create(server, gm, "person", name="Pip", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, value in (("strength", 16), ("dexterity", 14), ("hit-points", 13), ("proficiency-bonus", 2)):
        _create(server, gm, "person_trait", person_id=pip["id"], trait_id=_template(server, gm, system_id, slug), value=value)
    greatsword = _create(server, gm, "item", name="Greatsword", kind="weapon", campaign_id=campaign["id"])
    _create(server, gm, "item_instance", item_id=greatsword["id"], owner_person_id=pip["id"])
    guard = _create(server, gm, "person", name="Holt", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), guard["id"], "guard"))
    _create(server, gm, "disposition", person_id=guard["id"], target_kind="party", attitude="hostile", is_default=True)
    started = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[pip["id"], guard["id"]]))
    encounter = started["id"]
    options = _run(RPGCombatExtension.combat_options(str(gm.id), encounter, pip["id"]))
    assert [one["id"] for one in options["actions"] if one["kind"] == "attack"] == ["attack:greatsword", "attack:unarmed-strike", "attack:improvised-weapon"], "the carried greatsword is his attack"
    start_hp = {pip["id"]: options["hp_max"], guard["id"]: _run(RPGCombatExtension.combat_options(str(gm.id), encounter, guard["id"]))["hp_max"]}

    for _ in range(200):
        order = _run(RPGCombatExtension.encounter_order(str(gm.id), encounter))
        standing = [one for one in order["combatants"] if not one["is_defeated"]]
        if len(standing) < 2:
            break
        acting = next(one["person_id"] for one in order["combatants"] if one["id"] == order["current_combatant_id"])
        offered = _run(RPGCombatExtension.combat_options(str(gm.id), encounter, acting))
        if offered["action_available"] and offered["actions"] and offered["targets"]:
            blow = _run(RPGCombatExtension.take_combat_action(
                str(gm.id), encounter, acting, offered["actions"][0]["id"], target_ids=[offered["targets"][0]["person_id"]],
            ))
            # Zephyrex RPG, 2026-12-02: the last enemy down ends the fight itself.
            assert blow["encounter_ended"] == blow["target_defeated"]
        _run(RPGCombatExtension.next_turn(str(gm.id), encounter))
    else:
        raise AssertionError("no one fell in 200 turns")
    ended = _run(RPGCombatExtension.encounter_order(str(gm.id), encounter))
    assert (ended["status"], ended["current_combatant_id"]) == ("ended", None), "ended by the blow, and next_turn after it is a no-op"
    after = {pid: _run(RPGCombatExtension.combat_options(str(gm.id), encounter, pid))["hp"] for pid in start_hp}
    assert any(after[pid] < start_hp[pid] for pid in start_hp) and 0 in after.values(), "hit points moved, and one side is down"


def test_a_monster_built_from_its_srd_block_by_name_fights_with_its_own_attacks_and_falls(server: TestClient) -> None:
    """Zephyrex RPG, 2026-12-01: a scenario's monsters had no sheets, so a fight against one never
    ended. npc_sheet builds one from any SRD creature's block, named as a note names it ("Stat block:
    SRD Animated Armor"): its scores, hit points and AC, and its natural Slam as its attack."""
    gm, player = create_user(server), create_user(server)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    system_id = systems["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="The Haunted Manor", user_id=gm.id, game_system_id=system_id)
    pip = _create(server, gm, "person", name="Pip", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, value in (("strength", 16), ("dexterity", 14), ("hit-points", 40), ("proficiency-bonus", 2)):
        _create(server, gm, "person_trait", person_id=pip["id"], trait_id=_template(server, gm, system_id, slug), value=value)
    _create(server, gm, "person_trait", person_id=pip["id"], trait_id=_template(server, gm, system_id, "greatsword"))
    suit = _create(server, gm, "person", name="The Watchful Suit", kind="monster", campaign_id=campaign["id"])
    built = _run(RPGBuilderExtension.npc_sheet(str(gm.id), suit["id"], "monster", option_id="Animated Armor"))
    assert (built["source_name"], built["sheet"]["hp"], built["sheet"]["ac"], built["sheet"]["cr"]) == ("Animated Armor", 33, 18, 1)
    options = _run(RPGBuilderExtension.npc_sheet_options(str(gm.id), campaign["id"]))["options"]
    assert {"animated-armor", "ghoul", "ghost", "commoner"} <= {one["id"] for one in options}
    wisp = _create(server, gm, "person", name="Wisp-Light", kind="monster", campaign_id=campaign["id"])
    assert _run(RPGBuilderExtension.npc_sheet(str(gm.id), wisp["id"], "monster", option_id="Will-o\u2019-Wisp"))["source_name"] == "Will-o'-Wisp"
    _create(server, gm, "disposition", person_id=suit["id"], target_kind="party", attitude="hostile", is_default=True)
    encounter = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[pip["id"], suit["id"]]))["id"]
    offered = _run(RPGCombatExtension.combat_options(str(gm.id), encounter, suit["id"]))
    assert offered["hp_max"] == 33 and [one["name"] for one in offered["actions"] if one["kind"] == "attack"] == ["Multiattack", "Slam", "Unarmed Strike", "Improvised Weapon"]
    assert offered["actions"][0]["summary"] == "2 Slam attacks", "its block: \"makes two Slam attacks\""
    assert offered["actions"][1]["summary"].startswith("+4 to hit, 1d6+2 bludgeoning"), "STR 14, PB 2 at CR 1"

    for _ in range(300):
        order = _run(RPGCombatExtension.encounter_order(str(gm.id), encounter))
        if len([one for one in order["combatants"] if not one["is_defeated"]]) < 2:
            break
        acting = next(one["person_id"] for one in order["combatants"] if one["id"] == order["current_combatant_id"])
        offered = _run(RPGCombatExtension.combat_options(str(gm.id), encounter, acting))
        if offered["action_available"] and offered["actions"] and offered["targets"]:
            _run(RPGCombatExtension.take_combat_action(
                str(gm.id), encounter, acting, offered["actions"][0]["id"], target_ids=[offered["targets"][0]["person_id"]],
            ))
        _run(RPGCombatExtension.next_turn(str(gm.id), encounter))
    else:
        raise AssertionError("no one fell in 300 turns")
    assert _run(RPGCombatExtension.end_encounter(str(gm.id), encounter))["status"] == "ended"


def test_a_fight_ends_when_no_enemies_are_left_standing_and_not_before(server: TestClient) -> None:
    """Zephyrex RPG, 2026-12-02 (Down the Silverrun): everyone but Ansel was down and the fight ran
    to round 9 with no one to target. Passing the turn ends a fight with no two hostile combatants
    standing; a fight whose stances aren't set (no hostility at all) runs on."""
    gm = create_user(server)
    campaign = _create(server, gm, "campaign", name="Down the Silverrun", user_id=gm.id)
    ansel = _create(server, gm, "person", name="Ansel Brook", kind="npc", campaign_id=campaign["id"])
    tibb = _create(server, gm, "person", name="Old Tibb", kind="npc", campaign_id=campaign["id"])
    moll = _create(server, gm, "person", name="Moll Briggs", kind="npc", campaign_id=campaign["id"])

    calm = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[ansel["id"], tibb["id"]]))["id"]
    _run(RPGCombatExtension.start_combat(str(gm.id), calm))
    assert _run(RPGCombatExtension.next_turn(str(gm.id), calm))["status"] == "running", "no stances set: it runs on"
    _run(RPGCombatExtension.end_encounter(str(gm.id), calm))

    fight = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[ansel["id"], tibb["id"], moll["id"]]))
    for one in (tibb, moll):
        _run(RPGCombatExtension.set_disposition(str(gm.id), fight["id"], one["id"], hostile_to=[ansel["id"]]))
    stances = {one["person_id"]: one["hostile_to"] for one in _run(RPGCombatExtension.encounter_order(str(gm.id), fight["id"]))["combatants"]}
    assert stances[tibb["id"]] == [ansel["id"]] and stances[moll["id"]] == [ansel["id"]], stances
    _run(RPGCombatExtension.start_combat(str(gm.id), fight["id"]))
    by_person = {one["person_id"]: one["id"] for one in fight["combatants"]}

    def down(person_id: str) -> None:
        current = server.get(f"/v1/combatant/{by_person[person_id]}", headers=_headers(gm))
        assert server.put(
            f"/v1/combatant/{by_person[person_id]}",
            json={"combatant": {"is_defeated": True}},
            headers={**_headers(gm), "If-Match": current.headers["ETag"]},
        ).status_code == 200

    down(tibb["id"])
    assert _run(RPGCombatExtension.next_turn(str(gm.id), fight["id"]))["status"] == "running", "Moll still stands against Ansel"
    down(moll["id"])
    ended = _run(RPGCombatExtension.next_turn(str(gm.id), fight["id"]))
    assert (ended["status"], ended["current_combatant_id"]) == ("ended", None), "only Ansel stands: the fight is over"
    assert _run(RPGCombatExtension.current_encounter(str(gm.id), campaign["id"])) is None


def test_the_gm_takes_someone_out_of_a_fight_by_the_tables_word(server: TestClient) -> None:
    """Zephyrex RPG, 2026-12-19: a death the story kept stayed standing in the fight. defeat_combatant
    takes them out at once (combat_options already lists no one defeated as a target): the turn passed on, and the fight over
    when no foe is left."""
    gm = create_user(server)
    campaign = _create(server, gm, "campaign", name="The Cold Ford", user_id=gm.id)
    ansel = _create(server, gm, "person", name="Ansel Brook", kind="npc", campaign_id=campaign["id"])
    tibb = _create(server, gm, "person", name="Old Tibb", kind="npc", campaign_id=campaign["id"])
    moll = _create(server, gm, "person", name="Moll Briggs", kind="npc", campaign_id=campaign["id"])
    fight = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[ansel["id"], tibb["id"], moll["id"]]))
    for one in (tibb, moll):
        _run(RPGCombatExtension.set_disposition(str(gm.id), fight["id"], one["id"], hostile_to=[ansel["id"]]))
    _run(RPGCombatExtension.start_combat(str(gm.id), fight["id"]))
    order = _run(RPGCombatExtension.encounter_order(str(gm.id), fight["id"]))
    by_id = {one["id"]: one["person_id"] for one in order["combatants"]}
    while by_id[order["current_combatant_id"]] == ansel["id"]:
        order = _run(RPGCombatExtension.next_turn(str(gm.id), fight["id"]))
    turn = by_id[order["current_combatant_id"]]

    with pytest.raises(HTTPException):
        _run(RPGCombatExtension.defeat_combatant(str(create_user(server).id), fight["id"], tibb["id"]))
    # A foe whose turn it is falls: the turn passes on, and the fight runs on (the other foe stands).
    after = _run(RPGCombatExtension.defeat_combatant(str(gm.id), fight["id"], turn))
    assert after["status"] == "running" and by_id[after["current_combatant_id"]] != turn, after
    assert {one["person_id"]: one["is_defeated"] for one in after["combatants"]}[turn] is True
    standing = moll["id"] if turn == tibb["id"] else tibb["id"]
    ended = _run(RPGCombatExtension.defeat_combatant(str(gm.id), fight["id"], standing))
    assert (ended["status"], ended["current_combatant_id"]) == ("ended", None), "no foe left: over at once"
    with pytest.raises(HTTPException):
        _run(RPGCombatExtension.defeat_combatant(str(gm.id), fight["id"], tibb["id"]))


def test_the_last_one_on_a_side_taken_out_ends_the_fight_at_once(server: TestClient) -> None:
    """The lone member of one side taken out by the table's word leaves the other side no one to
    fight: the fight ends then, not on the next turn, whoever holds the turn."""
    gm = create_user(server)
    campaign = _create(server, gm, "campaign", name="The Cold Ford", user_id=gm.id)
    ansel = _create(server, gm, "person", name="Ansel Brook", kind="npc", campaign_id=campaign["id"])
    tibb = _create(server, gm, "person", name="Old Tibb", kind="npc", campaign_id=campaign["id"])
    moll = _create(server, gm, "person", name="Moll Briggs", kind="npc", campaign_id=campaign["id"])
    fight = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[ansel["id"], tibb["id"], moll["id"]]))
    for one in (tibb, moll):
        _run(RPGCombatExtension.set_disposition(str(gm.id), fight["id"], one["id"], hostile_to=[ansel["id"]]))
    _run(RPGCombatExtension.start_combat(str(gm.id), fight["id"]))
    ended = _run(RPGCombatExtension.defeat_combatant(str(gm.id), fight["id"], ansel["id"]))
    assert (ended["status"], ended["current_combatant_id"]) == ("ended", None), ended
    assert {one["person_id"]: one["is_defeated"] for one in ended["combatants"]}[ansel["id"]] is True
    assert _run(RPGCombatExtension.current_encounter(str(gm.id), campaign["id"])) is None


def test_a_side_that_loses_half_its_number_may_break_and_end_the_fight(server: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The operator, 2026-12-16: a side that loses its leader or half its number makes a Wisdom save, and
    on a failure flees or surrenders. One cause tests a fighter once; the party is never tested."""
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    gm = create_user(server)
    g = str(gm.id)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(g))}
    campaign = _create(server, gm, "campaign", name="The Cold Ford", user_id=gm.id, game_system_id=systems["srd-5e"]["id"])
    wren = _create(server, gm, "person", name="Wren", kind="pc", campaign_id=campaign["id"])
    mates = [_create(server, gm, "person", name=name, kind="npc", campaign_id=campaign["id"]) for name in ("Brannoc", "Tibb", "Moll", "Garr")]
    for mate in mates:
        _run(RPGBuilderExtension.npc_sheet(g, mate["id"], "guard"))
    brannoc, tibb, moll, garr = [one["id"] for one in mates]
    started = _run(RPGCombatExtension.start_encounter(g, campaign["id"], person_ids=[wren["id"], brannoc, tibb, moll, garr]))
    fight = started["id"]
    if started["status"] != "running":  # Wren has no sheet to roll from
        _run(RPGCombatExtension.start_combat(g, fight))
    for mate in (brannoc, tibb, moll, garr):
        _run(RPGCombatExtension.set_disposition(g, fight, mate, disposition="hostile", hostile_to=[wren["id"]]))

    def check(leader: Any = None) -> dict[str, Any]:
        found: dict[str, Any] = _run(RPGCombatExtension.check_morale(g, fight, leader))
        return found

    assert check() == {"encounter_id": fight, "checks": [], "broke": [], "encounter_ended": False}, "no cause yet"
    _run(RPGCombatExtension.defeat_combatant(g, fight, brannoc))
    assert check()["checks"] == [], "one of four"
    # Their leader is down: a guard's Wisdom is 11 (+0), so a 10 holds against DC 10.
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 10)
    held = check(brannoc)
    assert {(one["person_id"], one["cause"], one["dc"], one["held"]) for one in held["checks"]} == {(one, "leader_lost", 10, True) for one in (tibb, moll, garr)}
    assert held["broke"] == [] and check(brannoc)["checks"] == [], "tested once for it"
    # Two of four are down: the two left are tested again, for that, and break on a 9.
    _run(RPGCombatExtension.defeat_combatant(g, fight, tibb))
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 9)
    broken = check(brannoc)
    assert {(one["person_id"], one["cause"], one["held"]) for one in broken["checks"]} == {(moll, "half_lost", False), (garr, "half_lost", False)}
    assert set(broken["broke"]) == {moll, garr} and broken["encounter_ended"] is True, broken
    order = _run(RPGCombatExtension.encounter_order(g, fight))
    assert order["status"] == "ended" and {one["person_id"]: one["disposition"] for one in order["combatants"]}[moll] == "neutral"
    with pytest.raises(HTTPException):
        check()


def test_an_animated_armor_never_loses_its_nerve(server: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Zephyrex RPG, 2026-12-22 (The Masquerade Job): The Iron Steward, an animated suit of armour,
    failed the save and turned neutral. Its block can't be frightened, so it isn't tested; the guard is."""
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    gm = create_user(server)
    g = str(gm.id)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(g))}
    campaign = _create(server, gm, "campaign", name="The Masquerade", user_id=gm.id, game_system_id=systems["srd-5e"]["id"])
    wren = _create(server, gm, "person", name="Wren", kind="pc", campaign_id=campaign["id"])
    host, garr, steward = [
        _create(server, gm, "person", name=name, kind="npc", campaign_id=campaign["id"])["id"] for name in ("Host", "Garr", "The Iron Steward")
    ]
    for person_id, block in ((host, "guard"), (garr, "guard"), (steward, "Animated Armor")):
        _run(RPGBuilderExtension.npc_sheet(g, person_id, "guest", option_id=block))
    started = _run(RPGCombatExtension.start_encounter(g, campaign["id"], person_ids=[wren["id"], host, garr, steward]))
    if started["status"] != "running":
        _run(RPGCombatExtension.start_combat(g, started["id"]))
    for one in (host, garr, steward):
        _run(RPGCombatExtension.set_disposition(g, started["id"], one, disposition="hostile", hostile_to=[wren["id"]]))
    _run(RPGCombatExtension.defeat_combatant(g, started["id"], host))
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 1)
    found = _run(RPGCombatExtension.check_morale(g, started["id"], host))
    assert [(one["person_id"], one["cause"], one["held"]) for one in found["checks"]] == [(garr, "leader_lost", False)], found
    order = _run(RPGCombatExtension.encounter_order(g, started["id"]))
    assert order["status"] == "running" and {one["person_id"]: one["disposition"] for one in order["combatants"]}[steward] == "hostile"


def test_a_lone_foe_beaten_two_to_one_breaks_and_the_fight_ends_in_round_one(server: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """No one is down, so no one is left hostile at all: the fight still ends when their nerve breaks."""
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat
    from zephyrex.extensions.rpg_combat.Recovery import recovery_for

    gm = create_user(server)
    g = str(gm.id)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(g))}
    campaign = _create(server, gm, "campaign", name="The Cold Ford", user_id=gm.id, game_system_id=systems["srd-5e"]["id"])
    wren = _create(server, gm, "person", name="Wren", kind="pc", campaign_id=campaign["id"])
    pell = _create(server, gm, "person", name="Pell", kind="pc", campaign_id=campaign["id"])
    garr = _create(server, gm, "person", name="Garr", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(g, garr["id"], "guard"))
    recovery_for(server.app.state.model_registry, g, campaign["id"]).set_hp(garr["id"], 5)  # type: ignore[attr-defined]
    started = _run(RPGCombatExtension.start_encounter(g, campaign["id"], person_ids=[wren["id"], pell["id"], garr["id"]]))
    if started["status"] != "running":
        _run(RPGCombatExtension.start_combat(g, started["id"]))
    _run(RPGCombatExtension.set_disposition(g, started["id"], garr["id"], disposition="hostile", hostile_to=[wren["id"], pell["id"]]))
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 9)
    broken = _run(RPGCombatExtension.check_morale(g, started["id"]))
    assert [(one["person_id"], one["cause"], one["held"]) for one in broken["checks"]] == [(garr["id"], "beaten", False)], "5 of 11 hit points, two foes to one"
    assert broken["encounter_ended"] is True and _run(RPGCombatExtension.encounter_order(g, started["id"]))["status"] == "ended"


def test_the_order_says_when_a_fight_is_over_by_its_sides(server: TestClient) -> None:
    """Zephyrex RPG, 2026-12-08, moving rpg-ai's foes_down into the VTT. run105e's pell: the rivermen,
    hostile by disposition alone (no one named in hostile_to), went down in round 1 and the raid ran
    nine more rounds; the last of them down now ends it. run105e's chaos: a fight of only neutral and
    friendly combatants ran 7 rounds; from round 2 the order says so (no_hostiles) and the fight
    stays the GM's or the host's to end. A player's order never says (it would tell of hidden foes)."""
    gm, player = create_user(server), create_user(server)
    campaign = _create(server, gm, "campaign", name="Pell", user_id=gm.id)
    wren = _create(server, gm, "person", name="Wren", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    riverman = _create(server, gm, "person", name="Riverman", kind="npc", campaign_id=campaign["id"])
    ferryman = _create(server, gm, "person", name="Ferryman", kind="npc", campaign_id=campaign["id"])

    def order(encounter: str, who: Any = gm) -> dict[str, Any]:
        found: dict[str, Any] = _run(RPGCombatExtension.encounter_order(str(who.id), encounter))
        return found

    calm = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[wren["id"], ferryman["id"]]))["id"]
    _run(RPGCombatExtension.set_disposition(str(gm.id), calm, ferryman["id"], disposition="neutral", hostile_to=[]))
    _run(RPGCombatExtension.start_combat(str(gm.id), calm))
    assert (order(calm)["over_by_sides"], order(calm)["over_reason"]) == (False, None), "round 1: the sides may be unsettled"
    while order(calm)["round"] < 2:
        assert _run(RPGCombatExtension.next_turn(str(gm.id), calm))["status"] == "running"
    assert (order(calm)["status"], order(calm)["over_by_sides"], order(calm)["over_reason"]) == ("running", True, "no_hostiles")
    assert (order(calm, player)["over_by_sides"], order(calm, player)["over_reason"]) == (False, None)
    assert _run(RPGCombatExtension.current_encounter(str(gm.id), campaign["id"]))["over_reason"] == "no_hostiles"
    _run(RPGCombatExtension.end_encounter(str(gm.id), calm))

    raid = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[wren["id"], riverman["id"]]))
    _run(RPGCombatExtension.set_disposition(str(gm.id), raid["id"], riverman["id"], disposition="hostile", hostile_to=[]))
    _run(RPGCombatExtension.start_combat(str(gm.id), raid["id"]))
    assert (order(raid["id"])["over_by_sides"], order(raid["id"])["over_reason"]) == (False, None), "the riverman stands"
    by_person = {one["person_id"]: one["id"] for one in raid["combatants"]}
    current = server.get(f"/v1/combatant/{by_person[riverman['id']]}", headers=_headers(gm))
    assert server.put(
        f"/v1/combatant/{by_person[riverman['id']]}",
        json={"combatant": {"is_defeated": True}},
        headers={**_headers(gm), "If-Match": current.headers["ETag"]},
    ).status_code == 200
    assert (order(raid["id"])["over_by_sides"], order(raid["id"])["over_reason"]) == (True, "foes_down")
    ended = _run(RPGCombatExtension.next_turn(str(gm.id), raid["id"]))
    assert (ended["status"], ended["current_combatant_id"]) == ("ended", None), "the last riverman down ends the raid"


def test_a_monsters_multiattack_makes_each_of_its_attacks_and_stops_once_its_target_falls(server: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """The operator's backlog (multiattack): a creature's block says how many attacks its action makes
    ("The animated armor makes two Slam attacks"); combat offers that Multiattack and rolls each attack,
    reporting every one, and spends no more once the target is down."""
    from zephyrex.extensions.rpg_combat import BLL_RPGCombat

    gm, player = create_user(server), create_user(server)
    system_id = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="The Armoury", user_id=gm.id, game_system_id=system_id)
    people = {}
    for name, hp in (("Pip", 40), ("Tibb", 4)):
        people[name] = _create(server, gm, "person", name=name, kind="pc", user_id=player.id, campaign_id=campaign["id"])
        for slug, value in (("strength", 10), ("dexterity", 14), ("hit-points", hp), ("proficiency-bonus", 2)):
            _create(server, gm, "person_trait", person_id=people[name]["id"], trait_id=_template(server, gm, system_id, slug), value=value)
    suit = _create(server, gm, "person", name="The Watchful Suit", kind="monster", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), suit["id"], "monster", option_id="Animated Armor"))
    _create(server, gm, "disposition", person_id=suit["id"], target_kind="party", attitude="hostile", is_default=True)
    ids = [people["Pip"]["id"], people["Tibb"]["id"], suit["id"]]
    encounter = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=ids))["id"]

    def suits_turn() -> dict[str, Any]:
        for _ in range(10):
            offered = _run(RPGCombatExtension.combat_options(str(gm.id), encounter, suit["id"]))
            if offered["action_available"]:
                return offered
            _run(RPGCombatExtension.next_turn(str(gm.id), encounter))
        raise AssertionError("the suit never got its turn")

    first = _run(RPGCombatExtension.combat_options(str(gm.id), encounter, suit["id"]))
    assert {one["name"]: one["hp"] for one in first["targets"]} == {"Pip": 40, "Tibb": 4}, "every combatant's hit points from the start, not its first turn"
    multiattack = next(one for one in suits_turn()["actions"] if one["name"] == "Multiattack")
    assert multiattack["outcomes"][people["Pip"]["id"]] == {
        "target_ac": 12,
        "hit_at": "AC 12, each attack rolled on its own: Slam ×2: +4 to hit, a d20 of 8 or more",
        "on_hit": "Each attack that hits deals its own damage: Slam ×2: 1d6+2 bludgeoning damage",
        "on_crit": "On any one attack, a natural 20 hits whatever the total, and that attack's damage dice roll 2 times: Slam ×2: 2d6+2 bludgeoning damage",
        "on_fumble": "On any one attack, a natural 1 misses whatever the total",
        "on_miss": "No damage",
        "save_dc": None,
    }, "before it is rolled: what the Multiattack can bring"
    monkeypatch.setattr(BLL_RPGCombat, "live_draw", lambda sides: 15 if sides == 20 else 3)
    both = _run(RPGCombatExtension.take_combat_action(str(gm.id), encounter, suit["id"], multiattack["id"], target_ids=[people["Pip"]["id"]]))
    assert [(one["name"], one["hit"], one["damage"]) for one in both["strikes"]] == [("Slam", True, 5), ("Slam", True, 5)], "15 + 4 hits AC 12; 3 + 2 each"
    assert (both["hit"], both["damage"], both["target_hp"], both["roll"]) == (True, 10, 30, 15)
    _run(RPGCombatExtension.next_turn(str(gm.id), encounter))
    multiattack = next(one for one in suits_turn()["actions"] if one["name"] == "Multiattack")
    felled = _run(RPGCombatExtension.take_combat_action(str(gm.id), encounter, suit["id"], multiattack["id"], target_ids=[people["Tibb"]["id"]]))
    assert (len(felled["strikes"]), felled["damage"], felled["target_hp"], felled["target_defeated"]) == (1, 5, 0, True), "down after the first: no second Slam"


def test_the_armor_a_character_carries_sets_the_ac_attacks_roll_against(server: TestClient) -> None:
    """Zephyrex RPG, scen203: Brakka, a dwarf fighter in Chain Mail, read AC 12 (10 + Dexterity).
    Carried armor (a built pregen's kit, a wiki item) is worn: Chain Mail's 16, no Dexterity, and a
    Shield's 2."""
    gm, player = create_user(server), create_user(server)
    systems = {one["slug"]: one for one in _run(RPGSystemsExtension.game_systems(str(gm.id)))}
    system_id = systems["srd-5e"]["id"]
    campaign = _create(server, gm, "campaign", name="Tavern", user_id=gm.id, game_system_id=system_id)
    brakka = _create(server, gm, "person", name="Brakka", kind="pc", user_id=player.id, campaign_id=campaign["id"])
    for slug, value in (("strength", 16), ("dexterity", 14), ("hit-points", 13), ("proficiency-bonus", 2)):
        _create(server, gm, "person_trait", person_id=brakka["id"], trait_id=_template(server, gm, system_id, slug), value=value)
    guard = _create(server, gm, "person", name="Holt", kind="npc", campaign_id=campaign["id"])
    _run(RPGBuilderExtension.npc_sheet(str(gm.id), guard["id"], "guard"))
    _create(server, gm, "disposition", person_id=guard["id"], target_kind="party", attitude="hostile", is_default=True)
    encounter = _run(RPGCombatExtension.start_encounter(str(gm.id), campaign["id"], person_ids=[brakka["id"], guard["id"]]))["id"]

    def ac() -> int:
        options = _run(RPGCombatExtension.combat_options(str(gm.id), encounter, guard["id"]))
        action = next(one for one in options["actions"] if one["kind"] == "attack")
        return int(action["outcomes"][brakka["id"]]["target_ac"])

    assert ac() == 12, "unarmored: 10 + Dexterity"
    for name in ("Chain Mail", "Shield"):
        item = _create(server, gm, "item", name=name, kind="armour", campaign_id=campaign["id"])
        _create(server, gm, "item_instance", item_id=item["id"], owner_person_id=brakka["id"])
    assert ac() == 18, "Chain Mail 16, no Dexterity, and a Shield's 2"
